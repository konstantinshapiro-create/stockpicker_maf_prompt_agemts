"""Unit tests for the simulated broker. No network: prices and the clock are injected."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from stock_picker_maf_declarative.brokerage import BrokerConfig, OrderError, SimulatedBroker

# Wednesday 2026-11-25 15:00 UTC = 10:00 New York, market open.
OPEN = datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc)
# Saturday.
CLOSED = datetime(2026, 11, 28, 15, 0, tzinfo=timezone.utc)

CONFIG = BrokerConfig(
    starting_cash=100_000,
    max_position_pct=10,
    spread_bps=0,
    slippage_bps=0,
    commission=0,
    preview_ttl_min=15,
    max_price_move_pct=2,
)


class Clock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def prices():
    return {"ACME": 100.0, "BETA": 50.0}


@pytest.fixture
def clock():
    return Clock(OPEN)


@pytest.fixture
def broker(tmp_path, prices, clock):
    return SimulatedBroker(tmp_path / "portfolio.json", CONFIG, price_fn=prices.get, clock=clock)


def confirmed(broker, ticker="ACME", quantity=10, **kwargs):
    preview = broker.preview(ticker, quantity, **kwargs)
    broker.confirm(preview.preview_id)
    return preview


def test_new_account_starts_with_starting_cash(broker):
    summary = broker.account_summary()
    assert summary["cash"] == 100_000
    assert summary["positions"] == []
    assert summary["max_position_value"] == 10_000


def test_place_without_confirmation_is_rejected(broker):
    preview = broker.preview("ACME", 10)
    with pytest.raises(OrderError, match="not confirmed"):
        broker.place(preview.preview_id)
    assert broker.load()["cash"] == 100_000


def test_confirmed_order_fills_and_updates_portfolio(broker):
    preview = confirmed(broker)
    order = broker.place(preview.preview_id)
    assert order["status"] == "filled"
    assert order["fill_price"] == 100
    assert order["total_cost"] == 1_000
    portfolio = broker.load()
    assert portfolio["cash"] == 99_000
    assert portfolio["positions"]["ACME"]["shares"] == 10


def test_placing_same_preview_twice_fills_once(broker):
    preview = confirmed(broker)
    first = broker.place(preview.preview_id)
    second = broker.place(preview.preview_id)
    assert first["order_id"] == second["order_id"]
    assert broker.load()["cash"] == 99_000


def test_confirm_twice_is_rejected(broker):
    preview = confirmed(broker)
    with pytest.raises(OrderError, match="already"):
        broker.confirm(preview.preview_id)


def test_expired_preview_cannot_be_confirmed_or_placed(broker, clock):
    preview = broker.preview("ACME", 10)
    clock.now += timedelta(minutes=16)
    with pytest.raises(OrderError, match="expired"):
        broker.confirm(preview.preview_id)
    with pytest.raises(OrderError, match="expired"):
        broker.place(preview.preview_id)
    assert broker.load()["orders"][-1]["status"] == "expired"


def test_price_move_above_limit_rejects_order(broker, prices):
    preview = confirmed(broker)
    prices["ACME"] = 103.0  # +3%, limit is 2%
    with pytest.raises(OrderError, match="Price moved"):
        broker.place(preview.preview_id)
    portfolio = broker.load()
    assert portfolio["cash"] == 100_000
    assert portfolio["orders"][-1]["status"] == "rejected"


def test_small_price_move_fills_at_new_price(broker, prices):
    preview = confirmed(broker)
    prices["ACME"] = 101.0
    assert broker.place(preview.preview_id)["fill_price"] == 101


def test_insufficient_cash(tmp_path, prices, clock):
    config = BrokerConfig(**{**CONFIG.__dict__, "starting_cash": 500, "max_position_pct": 100})
    broker = SimulatedBroker(tmp_path / "p.json", config, price_fn=prices.get, clock=clock)
    with pytest.raises(OrderError, match="Insufficient cash"):
        broker.preview("ACME", 10)


def test_position_limit(broker):
    with pytest.raises(OrderError, match="Position limit.*Maximum additional shares: 100"):
        broker.preview("ACME", 101)
    broker.preview("ACME", 100)  # exactly at the limit is fine


def test_position_limit_counts_shares_already_held(broker):
    broker.place(confirmed(broker, quantity=60).preview_id)
    # Total value is still $100,000 (cash 94,000 + 60 shares at $100), so the limit is $10,000 = 100 shares.
    with pytest.raises(OrderError, match="Maximum additional shares: 40"):
        broker.preview("ACME", 50)


def test_wrong_ticker_guard(broker):
    with pytest.raises(OrderError, match="only buy ACME"):
        broker.preview("BETA", 10, allowed_ticker="ACME")


def test_quantity_must_be_positive_whole_number(broker):
    with pytest.raises(OrderError, match="positive"):
        broker.preview("ACME", 0)
    with pytest.raises(OrderError, match="whole"):
        broker.preview("ACME", 1.5)


def test_limit_below_ask_is_open_not_filled(broker):
    preview = confirmed(broker, order_type="limit", limit_price=95.0)
    order = broker.place(preview.preview_id)
    assert order["status"] == "open"
    assert broker.load()["cash"] == 100_000


def test_after_hours_fill_is_marked(broker, clock):
    clock.now = CLOSED
    order = broker.place(confirmed(broker).preview_id)
    assert order["status"] == "filled_after_hours_simulated"


def test_cancel_is_logged_and_blocks_placement(broker):
    preview = broker.preview("ACME", 10)
    broker.cancel(preview.preview_id)
    with pytest.raises(OrderError, match="cancelled"):
        broker.place(preview.preview_id)
    assert broker.load()["orders"][-1]["status"] == "cancelled"


def test_portfolio_carries_over_between_broker_instances(tmp_path, prices, clock):
    path = tmp_path / "portfolio.json"
    first = SimulatedBroker(path, CONFIG, price_fn=prices.get, clock=clock)
    first.place(confirmed(first).preview_id)
    first.place(confirmed(first, quantity=5).preview_id)

    second = SimulatedBroker(path, CONFIG, price_fn=prices.get, clock=clock)
    second.place(confirmed(second, ticker="BETA", quantity=20).preview_id)

    portfolio = json.loads(path.read_text(encoding="utf-8"))
    assert portfolio["positions"]["ACME"]["shares"] == 15
    assert portfolio["positions"]["BETA"]["shares"] == 20
    assert portfolio["cash"] == 100_000 - 1_500 - 1_000
    assert [o["status"] for o in portfolio["orders"]] == ["filled"] * 3


def test_spread_and_slippage_raise_the_price(tmp_path, prices, clock):
    config = BrokerConfig(**{**CONFIG.__dict__, "spread_bps": 10, "slippage_bps": 5})
    broker = SimulatedBroker(tmp_path / "p.json", config, price_fn=prices.get, clock=clock)
    quote = broker.quote("ACME")
    assert (quote["bid"], quote["ask"]) == (99.95, 100.05)
    assert broker.preview("ACME", 1).est_price == 100.1  # 100.05 * 1.0005


def test_reset_empties_portfolio_and_restores_starting_cash(broker):
    broker.place(confirmed(broker).preview_id)
    pending = broker.preview("BETA", 5)
    broker.reset()

    summary = broker.account_summary()
    assert summary["cash"] == 100_000
    assert summary["positions"] == []
    assert broker.load()["orders"] == []
    with pytest.raises(OrderError):
        broker.confirm(pending.preview_id)
