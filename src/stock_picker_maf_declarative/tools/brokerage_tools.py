"""Agent tools for the SIMULATED brokerage. They return JSON strings the model can read.

The pipeline calls start_order_session() before the buy step, which fixes the one ticker the agent may buy.
confirm_preview() is deliberately NOT bound as a tool: only the user (via the app or CLI) can confirm an order.
"""

import json
from typing import Annotated

from pydantic import Field

from ..brokerage import OrderError, SimulatedBroker

_broker: SimulatedBroker | None = None
_session: dict = {"allowed_ticker": None, "sector": ""}


def get_broker() -> SimulatedBroker:
    global _broker
    if _broker is None:
        _broker = SimulatedBroker()
    return _broker


def start_order_session(allowed_ticker: str, sector: str) -> None:
    """Begin a buy step: only `allowed_ticker` may be bought, and older pending previews are cancelled."""
    get_broker().cancel_pending()
    _session.update(allowed_ticker=allowed_ticker.upper(), sector=sector.lower())


def _result(fn, *args, **kwargs) -> str:
    try:
        return json.dumps(fn(*args, **kwargs))
    except OrderError as e:
        return json.dumps({"ok": False, "error": str(e), "simulated": True})


def get_account_summary() -> str:
    """Show the SIMULATED account: cash, buying power, positions, total value and the per-stock position limit."""
    return _result(get_broker().account_summary)


def get_quote(
    ticker: Annotated[str, Field(description="Stock ticker symbol, e.g. ACME.")],
) -> str:
    """Get a SIMULATED quote: last price, bid, ask and whether the market is open."""
    return _result(get_broker().quote, ticker)


def preview_order(
    ticker: Annotated[str, Field(description="Stock ticker symbol to buy.")],
    quantity: Annotated[int, Field(description="Whole number of shares to buy.")],
    order_type: Annotated[str, Field(description="'market' or 'limit'.")] = "market",
    limit_price: Annotated[float | None, Field(description="Limit price per share, only for limit orders.")] = None,
) -> str:
    """Preview a SIMULATED buy order. Runs all checks and returns a preview_id. Places nothing."""

    def run():
        preview = get_broker().preview(
            ticker,
            quantity,
            order_type,
            limit_price,
            allowed_ticker=_session["allowed_ticker"],
            sector=_session["sector"],
        )
        return {"ok": True, **preview.to_dict(), "next_step": "Wait for the customer to confirm. Do not place yet."}

    return _result(run)


def place_order(
    preview_id: Annotated[str, Field(description="The preview_id the customer confirmed.")],
) -> str:
    """Place a SIMULATED order for a preview the customer has confirmed. Fails if they have not confirmed it."""
    return _result(lambda: {"ok": True, **get_broker().place(preview_id)})


def confirm_preview(preview_id: str):
    """User confirmation. Called by app/CLI code only."""
    return get_broker().confirm(preview_id)


def cancel_preview(preview_id: str, reason: str = ""):
    return get_broker().cancel(preview_id, reason)
