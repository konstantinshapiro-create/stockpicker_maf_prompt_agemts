"""Simulated brokerage: a paper-trading portfolio in memory/portfolio.json. No real orders are ever sent anywhere.

Flow: quote -> preview (checks, returns preview_id) -> confirm (user only, never the agent) -> place (fill).
All money rules live here in code, so they hold no matter what the model does.
"""

import json
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PORTFOLIO_FILE = Path("memory") / "portfolio.json"
NEW_YORK = ZoneInfo("America/New_York")
MARKET_OPEN, MARKET_CLOSE = time(9, 30), time(16, 0)
ORDER_TYPES = ("market", "limit")


class OrderError(Exception):
    """An order request that breaks a rule. The message is shown to the agent and the user."""


@dataclass(frozen=True)
class BrokerConfig:
    starting_cash: float = 100_000.0
    max_position_pct: float = 10.0
    spread_bps: float = 10.0
    slippage_bps: float = 5.0
    commission: float = 0.0
    preview_ttl_min: float = 15.0
    max_price_move_pct: float = 2.0

    @classmethod
    def from_env(cls) -> "BrokerConfig":
        def env(name: str, default: float) -> float:
            value = os.getenv(name)
            return float(value) if value not in (None, "") else default

        d = cls()
        return cls(
            starting_cash=env("SIM_STARTING_CASH", d.starting_cash),
            max_position_pct=env("SIM_MAX_POSITION_PCT", d.max_position_pct),
            spread_bps=env("SIM_SPREAD_BPS", d.spread_bps),
            slippage_bps=env("SIM_SLIPPAGE_BPS", d.slippage_bps),
            commission=env("SIM_COMMISSION", d.commission),
            preview_ttl_min=env("SIM_PREVIEW_TTL_MIN", d.preview_ttl_min),
            max_price_move_pct=env("SIM_MAX_PRICE_MOVE_PCT", d.max_price_move_pct),
        )


def yahoo_last_price(ticker: str) -> float | None:
    """Latest price from Yahoo Finance (via the existing get_stock_price tool), or None."""
    from .tools.stock_price_tool import get_stock_price

    match = re.search(r"current price for \S+ is \$([\d.]+)", get_stock_price(ticker))
    return float(match.group(1)) if match else None


def is_market_open(now: datetime) -> bool:
    local = now.astimezone(NEW_YORK)
    return local.weekday() < 5 and MARKET_OPEN <= local.time() < MARKET_CLOSE


def _cents(x: float) -> float:
    return round(x + 0.0, 2)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Preview:
    preview_id: str
    ticker: str
    quantity: int
    order_type: str
    limit_price: float | None
    last: float
    ask: float
    est_price: float
    est_total: float
    commission: float
    cash_after: float
    position_value_after: float
    max_position_value: float
    market_open: bool
    sector: str
    created_at: datetime
    expires_at: datetime
    status: str = "pending"  # pending -> confirmed -> placed | cancelled | expired | rejected
    confirmed_at: datetime | None = None
    order: dict | None = field(default=None)

    def to_dict(self) -> dict:
        return {
            "preview_id": self.preview_id,
            "ticker": self.ticker,
            "side": "buy",
            "order_type": self.order_type,
            "limit_price": self.limit_price,
            "quantity": self.quantity,
            "last_price": self.last,
            "ask": self.ask,
            "est_price": self.est_price,
            "commission": self.commission,
            "est_total": self.est_total,
            "cash_after": self.cash_after,
            "position_value_after": self.position_value_after,
            "max_position_value": self.max_position_value,
            "market_open": self.market_open,
            "status": self.status,
            "expires_at": _iso(self.expires_at),
            "simulated": True,
        }


class SimulatedBroker:
    def __init__(
        self,
        path: Path = PORTFOLIO_FILE,
        config: BrokerConfig | None = None,
        price_fn: Callable[[str], float | None] = yahoo_last_price,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.path = Path(path)
        self.config = config or BrokerConfig.from_env()
        self.price_fn = price_fn
        self.clock = clock
        self.previews: dict[str, Preview] = {}  # pending previews live in memory only

    # ---- portfolio file -------------------------------------------------------------------------

    def _new_portfolio(self) -> dict:
        return {
            "currency": "USD",
            "starting_cash": self.config.starting_cash,
            "cash": self.config.starting_cash,
            "positions": {},
            "orders": [],
        }

    def load(self) -> dict:
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))
        return self._new_portfolio()

    def reset(self) -> None:
        """Start over: no positions, no order history, cash back to starting_cash. Drops any open previews."""
        self.previews.clear()
        self._save(self._new_portfolio())

    def _save(self, portfolio: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(portfolio, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)  # atomic, so a crash mid-write can't corrupt the portfolio

    def _log_order(self, record: dict) -> None:
        portfolio = self.load()
        portfolio["orders"].append(record)
        self._save(portfolio)

    # ---- read-only ------------------------------------------------------------------------------

    def _price(self, ticker: str) -> float:
        price = self.price_fn(ticker)
        if not price or price <= 0:
            raise OrderError(f"No current price available for {ticker}.")
        return float(price)

    def quote(self, ticker: str) -> dict:
        ticker = ticker.strip().upper()
        last = self._price(ticker)
        half_spread = self.config.spread_bps / 2 / 10_000
        return {
            "ticker": ticker,
            "last": _cents(last),
            "bid": _cents(last * (1 - half_spread)),
            "ask": _cents(last * (1 + half_spread)),
            "market_open": is_market_open(self.clock()),
            "simulated": True,
        }

    def account_summary(self) -> dict:
        portfolio = self.load()
        positions = []
        market_value = 0.0
        for ticker, pos in portfolio["positions"].items():
            try:
                price = self._price(ticker)
            except OrderError:
                price = pos["avg_cost"]  # fall back to cost if the quote fails
            value = pos["shares"] * price
            market_value += value
            positions.append({**pos, "ticker": ticker, "last_price": _cents(price), "market_value": _cents(value)})
        total = portfolio["cash"] + market_value
        return {
            "currency": portfolio["currency"],
            "cash": _cents(portfolio["cash"]),
            "buying_power": _cents(portfolio["cash"]),
            "positions": positions,
            "total_value": _cents(total),
            "max_position_pct": self.config.max_position_pct,
            "max_position_value": _cents(total * self.config.max_position_pct / 100),
            "simulated": True,
        }

    # ---- checks ---------------------------------------------------------------------------------

    def _check(self, ticker: str, quantity: int, price: float, allowed_ticker: str | None) -> tuple[dict, list[str]]:
        """Return (numbers, problems) for buying `quantity` shares of `ticker` at `price` per share."""
        problems = []
        if allowed_ticker and ticker != allowed_ticker.upper():
            problems.append(f"This order desk may only buy {allowed_ticker.upper()} in this run, not {ticker}.")
        if quantity <= 0:
            problems.append("Quantity must be a positive whole number of shares.")
        summary = self.account_summary()
        held = next((p["shares"] for p in summary["positions"] if p["ticker"] == ticker), 0)
        total = _cents(quantity * price + self.config.commission)
        position_after = _cents((held + quantity) * price)
        if total > summary["cash"]:
            problems.append(f"Insufficient cash: order costs ${total:,.2f}, available ${summary['cash']:,.2f}.")
        if position_after > summary["max_position_value"]:
            max_qty = int(summary["max_position_value"] // price) - held
            problems.append(
                f"Position limit: {ticker} would be worth ${position_after:,.2f}, above the "
                f"{self.config.max_position_pct:g}% limit of ${summary['max_position_value']:,.2f}. "
                f"Maximum additional shares: {max(max_qty, 0)}."
            )
        numbers = {
            "total": total,
            "cash_after": _cents(summary["cash"] - total),
            "position_after": position_after,
            "max_position_value": summary["max_position_value"],
        }
        return numbers, problems

    def _fill_price(self, ask: float, order_type: str, limit_price: float | None) -> float:
        price = ask * (1 + self.config.slippage_bps / 10_000)
        if order_type == "limit" and limit_price is not None:
            price = min(price, limit_price)
        return _cents(price)

    # ---- order lifecycle ------------------------------------------------------------------------

    def preview(
        self,
        ticker: str,
        quantity: int,
        order_type: str = "market",
        limit_price: float | None = None,
        allowed_ticker: str | None = None,
        sector: str = "",
    ) -> Preview:
        ticker = ticker.strip().upper()
        order_type = (order_type or "market").lower()
        if order_type not in ORDER_TYPES:
            raise OrderError(f"Unsupported order type {order_type!r}; use 'market' or 'limit'.")
        if order_type == "limit" and (limit_price is None or limit_price <= 0):
            raise OrderError("A limit order needs a positive limit_price.")
        if int(quantity) != quantity:
            raise OrderError("Quantity must be a whole number of shares.")
        quantity = int(quantity)

        quote = self.quote(ticker)
        est_price = self._fill_price(quote["ask"], order_type, limit_price)
        numbers, problems = self._check(ticker, quantity, est_price, allowed_ticker)
        if problems:
            raise OrderError(" ".join(problems))

        now = self.clock()
        preview = Preview(
            preview_id=f"SIM-PRV-{uuid.uuid4().hex[:12]}",
            ticker=ticker,
            quantity=quantity,
            order_type=order_type,
            limit_price=limit_price,
            last=quote["last"],
            ask=quote["ask"],
            est_price=est_price,
            est_total=numbers["total"],
            commission=self.config.commission,
            cash_after=numbers["cash_after"],
            position_value_after=numbers["position_after"],
            max_position_value=numbers["max_position_value"],
            market_open=quote["market_open"],
            sector=sector,
            created_at=now,
            expires_at=now + timedelta(minutes=self.config.preview_ttl_min),
        )
        self.previews[preview.preview_id] = preview
        return preview

    def _get(self, preview_id: str) -> Preview:
        preview = self.previews.get(preview_id)
        if not preview:
            raise OrderError(f"Unknown preview_id {preview_id!r}. Create a preview first.")
        if preview.status in ("pending", "confirmed") and self.clock() >= preview.expires_at:
            self._close(preview, "expired")
        return preview

    def _close(self, preview: Preview, status: str, reason: str = "") -> None:
        """Mark a preview as finished without a fill, and keep it in the order history."""
        preview.status = status
        record = self._record(preview, status)
        if reason:
            record["reason"] = reason
        self._log_order(record)

    def _record(self, preview: Preview, status: str) -> dict:
        return {
            "preview_id": preview.preview_id,
            "ticker": preview.ticker,
            "side": "buy",
            "order_type": preview.order_type,
            "limit_price": preview.limit_price,
            "quantity": preview.quantity,
            "status": status,
            "sector": preview.sector,
            "previewed_at": _iso(preview.created_at),
            "confirmed_at": _iso(preview.confirmed_at) if preview.confirmed_at else None,
            "simulated": True,
        }

    def confirm(self, preview_id: str) -> Preview:
        """The user approved the preview. Only app/CLI code calls this; it is never an agent tool."""
        preview = self._get(preview_id)
        if preview.status == "expired":
            raise OrderError("This preview has expired. Run again to get a new preview.")
        if preview.status != "pending":
            raise OrderError(f"This preview is already {preview.status}.")
        preview.status = "confirmed"
        preview.confirmed_at = self.clock()
        return preview

    def cancel(self, preview_id: str, reason: str = "") -> Preview:
        preview = self._get(preview_id)
        if preview.status in ("pending", "confirmed"):
            self._close(preview, "cancelled", reason)
        return preview

    def cancel_pending(self) -> None:
        for preview in list(self.previews.values()):
            if preview.status in ("pending", "confirmed"):
                self._close(preview, "cancelled", "superseded by a new run")

    def place(self, preview_id: str) -> dict:
        preview = self._get(preview_id)
        if preview.order:  # placing the same preview twice returns the first result
            return preview.order
        if preview.status == "expired":
            raise OrderError("This preview has expired. Run again to get a new preview.")
        if preview.status == "pending":
            raise OrderError("The customer has not confirmed this order. Do not place it until they confirm.")
        if preview.status != "confirmed":
            raise OrderError(f"This preview is {preview.status} and cannot be placed.")

        quote = self.quote(preview.ticker)
        if quote["ask"] > preview.ask * (1 + self.config.max_price_move_pct / 100):
            reason = (
                f"Price moved: ask is now ${quote['ask']:,.2f}, more than {self.config.max_price_move_pct:g}% above "
                f"the previewed ${preview.ask:,.2f}. Please review a new preview."
            )
            self._close(preview, "rejected", reason)
            raise OrderError(reason)

        fill_price = self._fill_price(quote["ask"], preview.order_type, preview.limit_price)
        numbers, problems = self._check(preview.ticker, preview.quantity, fill_price, None)
        if problems:
            reason = " ".join(problems)
            self._close(preview, "rejected", reason)
            raise OrderError(reason)

        now = self.clock()
        record = self._record(preview, "filled")
        record["order_id"] = f"SIM-ORD-{uuid.uuid4().hex[:12]}"
        if preview.order_type == "limit" and preview.limit_price < quote["ask"]:
            record.update(status="open", note="Limit price is below the ask; order accepted but not filled.")
        else:
            portfolio = self.load()
            total = _cents(preview.quantity * fill_price + self.config.commission)
            portfolio["cash"] = _cents(portfolio["cash"] - total)
            pos = portfolio["positions"].get(preview.ticker)
            if pos:
                shares = pos["shares"] + preview.quantity
                pos["avg_cost"] = _cents((pos["shares"] * pos["avg_cost"] + preview.quantity * fill_price) / shares)
                pos["shares"] = shares
            else:
                portfolio["positions"][preview.ticker] = {
                    "shares": preview.quantity,
                    "avg_cost": fill_price,
                    "first_bought": now.astimezone(NEW_YORK).date().isoformat(),
                }
            record.update(
                fill_price=fill_price,
                commission=self.config.commission,
                total_cost=total,
                cash_after=portfolio["cash"],
                filled_at=_iso(now),
            )
            if not quote["market_open"]:
                record["status"] = "filled_after_hours_simulated"
            portfolio["orders"].append(record)
            self._save(portfolio)
            preview.status, preview.order = "placed", record
            return record

        self._log_order(record)
        preview.status, preview.order = "placed", record
        return record
