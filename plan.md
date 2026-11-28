# Plan: `buy_stock_agent`, a simulated brokerage buy

## Goal

Add a fourth agent that takes the stock `stock_picker` chose and walks it through a realistic brokerage buy:
check the account, get a quote, size the position, and preview the order. **You confirm the order**
before it's placed, then the agent places it and confirms the fill.

**Everything is simulated.** It uses a local paper-trading portfolio and calls no real broker API, so no
real money is involved. Every message and file the agent writes says "SIMULATED" clearly.

Pipeline after the change:

```
[1/4] find  ->  [2/4] research  ->  [3/4] pick  ->  [4/4] buy (simulated)
                                                     4a  prepare order -> preview
                                                     --  YOU: Confirm / Cancel
                                                     4b  place order -> fill -> confirmation
```

## Decisions (agreed)

| Question | Decision |
|----------|----------|
| Starting cash / position limit | $100,000 starting cash, at most 10% of account value per stock |
| Portfolio between runs | Carries over, stored in `memory/portfolio.json` |
| Human confirmation | Yes. Nothing is placed until you confirm the previewed order |
| Agent name | `buy_stock_agent` (the request said `buyStockAgent`; snake_case matches the other agents) |

## Simulated brokerage workflow

The agent follows the same steps a retail broker's order ticket does:

| # | Phase | Step | Who / tool | What happens |
|---|-------|------|------------|--------------|
| 1 | 4a | Account check | agent: `get_account_summary` | Shows cash, buying power, positions, and whether the ticker is already held |
| 2 | 4a | Quote | agent: `get_quote` | Last price from Yahoo Finance, with a simulated bid/ask spread and a market open/closed flag |
| 3 | 4a | Position sizing | agent reasoning | Number of whole shares, up to the 10% position limit |
| 4 | 4a | Order preview | agent: `preview_order` | Estimated cost, commission, cash left afterwards, and check results. Returns a `preview_id`. Places nothing |
| 5 | -- | **Confirm** | **you** (UI button, or `y/N` prompt on the command line) | Confirm marks the preview as confirmed, in code. Cancel records it as cancelled and ends the run |
| 6 | 4b | Place order | agent: `place_order(preview_id)` | Gets a fresh quote, runs the checks again, fills with simulated slippage, and updates the portfolio |
| 7 | 4b | Confirmation | agent output + `send_push_notification` | Structured order confirmation, plus one push notification |

### Confirmation is enforced in code

Telling the model in its prompt to wait for confirmation isn't enough, so the rule lives in the broker:

- `place_order` refuses any `preview_id` that the user hasn't confirmed. Only pipeline/UI code calls
  `confirm_preview(preview_id)`; it's **not** exposed to the agent as a tool.
- A preview expires after **15 minutes**. After that, Confirm shows "preview expired, run again".
- **Price protection:** if the fresh quote at placement is more than **2%** above the previewed price, the
  order is rejected with "price moved, please review a new preview". It isn't filled at a price you didn't see.
- Each preview can be placed only once. A second `place_order` returns the existing confirmation.

### Order rules (checked in `preview_order` and again in `place_order`)

- Buy side only. The ticker must equal the one `stock_picker` chose (set per run, see below).
- `quantity` is a positive whole number.
- Estimated cost plus commission is no more than the available cash.
- Position value after the fill is no more than 10% of total account value. Shares you already hold count
  toward the limit.
- Order types: `market`, and `limit` with a `limit_price`. A limit buy below the simulated ask is
  "accepted, not filled" and kept as `open`.
- Market closed (outside 9:30–16:00 America/New_York, Mon–Fri): the order fills at the last price, marked
  `filled_after_hours_simulated`.

### Fill model

- `ask = last * (1 + spread_bps/2/10_000)`, with a default spread of 10 bps
- `fill_price = ask * (1 + slippage_bps/10_000)` for market orders, default slippage 5 bps; a limit order fills at `min(limit_price, fill_price)`
- `commission = 0` by default (configurable)
- Every number is rounded to cents. Ids are `uuid4` values with `SIM-PRV-` and `SIM-ORD-` prefixes.

## `memory/portfolio.json`

Created on the first run with $100,000 cash. It carries over between runs and between the UI and the command line.

```json
{
  "currency": "USD",
  "starting_cash": 100000.0,
  "cash": 91234.56,
  "positions": {
    "ACME": {"shares": 40, "avg_cost": 219.14, "first_bought": "2026-11-27"}
  },
  "orders": [
    {"order_id": "SIM-ORD-…", "preview_id": "SIM-PRV-…", "ticker": "ACME", "side": "buy",
     "order_type": "market", "quantity": 40, "fill_price": 219.14, "commission": 0.0,
     "total_cost": 8765.44, "status": "filled", "sector": "technology",
     "previewed_at": "…", "confirmed_at": "…", "filled_at": "…", "simulated": true}
  ]
}
```

- Cancelled and expired previews are logged in `orders` too, with `status: cancelled` or `expired`, so
  the history is complete.
- Writes are atomic: write `portfolio.json.tmp`, then rename it, so a crash mid-write can't corrupt the file.
- Pending (not yet confirmed) previews are kept in memory only. They're temporary by design.
- To reset the portfolio, delete the file (documented in the README).

## Files

### New

```
src/stock_picker_maf_declarative/
  agents/buy_stock_agent.yaml        # kind: Prompt; tools below; outputSchema for the preview and the confirmation
  brokerage.py                       # SimulatedBroker: portfolio.json, quotes, checks, previews, confirm, fills (pure Python, no LLM)
  tools/brokerage_tools.py           # tool functions the YAML bindings point to: get_account_summary, get_quote,
                                     #   preview_order, place_order (confirm_preview stays out of the agent's reach)
tests/
  test_brokerage.py                  # unit tests for SimulatedBroker (no network: quote function and clock are injected)
```

### Changed

- `tools/__init__.py`: export the four brokerage tools.
- `pipeline.py`:
  - add the brokerage tools to `BINDINGS`
  - rename the step labels to `[n/4]`
  - split step 4 into two functions:
    - `prepare_order(sector, ticker) -> OrderContext`: runs phase 4a and returns the agent session,
      `preview_id`, the preview details and `output_dir`
    - `execute_order(ctx) -> dict`: called after you confirm; calls `confirm_preview`, then resumes the
      **same agent session** with "The user confirmed preview X. Place it." and writes
      `output/<sector>/order_confirmation.json`
  - `cancel_order(ctx)` records the cancellation
  - `run_pipeline` stays the entry point for steps 1–3 + 4a and takes a `buy: bool = True` parameter.
    Step 4 is skipped with a log line when no ticker could be parsed from the decision
- `app.py`:
  - add a "Simulate buy" checkbox, on by default
  - after the decision, show an **Order ticket** section with the preview: ticker, shares, estimated price,
    estimated total, cash after, and check results
  - add **Confirm order** and **Cancel** buttons, shown only while a preview is pending
  - keep the `OrderContext` in `gr.State` between the "Pick a stock" click and the Confirm/Cancel click
  - Confirm runs `execute_order` and shows the fill. Cancel shows "Order cancelled"
  - Confirm and Cancel are disabled after one click, so one preview can't be confirmed twice
  - show a **Portfolio** table (positions, shares, avg cost, cash) read from `portfolio.json`
  - change the progress split from `startswith("[2/3]")` to `startswith("[2/")`
- `main.py`:
  - after the preview, print the order ticket and ask `Place this SIMULATED order? [y/N]`
  - add a `--no-buy` flag to skip step 4
  - add a `--yes` flag to confirm without asking, for scripted runs
- `README.md`: new agent in the tree, the simulation disclaimer, `portfolio.json` and how to reset it,
  the confirmation flow, and the new env vars.
- `pyproject.toml`: `pytest` as a dev dependency.

## Agent definition (sketch)

```yaml
kind: Prompt
name: buy_stock_agent
description: Simulated brokerage order desk that buys the chosen stock in a paper-trading portfolio.
instructions: |
  You are an order desk at a brokerage. This is a SIMULATION in a paper-trading portfolio; no real trades happen.

  Phase 1, when asked to prepare an order for a ticker:
  1. get_account_summary
  2. get_quote for the ticker
  3. choose a whole-share quantity within the position limit shown in the account summary
  4. preview_order; if any check fails, fix the quantity and preview again
  5. reply with the order preview and stop. Do NOT call place_order: the customer must confirm first.

  Phase 2, only when told the customer confirmed a preview_id:
  6. place_order with that preview_id exactly once
  7. send_push_notification once with the fill (ticker, shares, price, SIMULATED)
  8. reply with the order confirmation

  If place_order is rejected (for example, the price moved), report the reason; do not retry with a new preview.
  Never buy a different ticker than the one you are given. Never sell.
model:
  id: gpt-4o-mini
  provider: OpenAI
tools: [get_account_summary, get_quote, preview_order, place_order, send_push_notification]
```

The agent replies in two different shapes (the preview, then the confirmation), so it gets no
`outputSchema`. Instead the pipeline reads the structured data from the broker itself: the preview
by `preview_id`, the fill from `portfolio.json`. That way the numbers in the UI always come from code,
never from model-written text.

## Binding the chosen ticker

The YAML tools are plain functions with no access to pipeline state. Before phase 4a the pipeline calls
`brokerage_tools.start_order_session(run_id, allowed_ticker, sector)`, which sets module-level state the
tools read. The same pattern as `push_tool._sent`, but reset per run. The app already runs one
pipeline at a time (`default_concurrency_limit=1`), so this is safe. A new run cancels any preview that's
still pending.

## Configuration (`.env`, all optional)

```
SIM_STARTING_CASH=100000
SIM_MAX_POSITION_PCT=10
SIM_SPREAD_BPS=10
SIM_SLIPPAGE_BPS=5
SIM_COMMISSION=0
SIM_PREVIEW_TTL_MIN=15
SIM_MAX_PRICE_MOVE_PCT=2
```

## Implementation order

1. `brokerage.py` + `tests/test_brokerage.py`: the portfolio file, quote, checks, preview, confirm, fill,
   expiry, price protection, and one placement per preview.
2. `tools/brokerage_tools.py` + export.
3. `agents/buy_stock_agent.yaml`.
4. `pipeline.py`: `prepare_order` / `execute_order` / `cancel_order`, confirmation file.
5. `main.py` y/N confirmation, `--no-buy`, `--yes`; run the CLI end to end for one sector.
6. `app.py` order ticket, Confirm/Cancel, portfolio table, checkbox, progress split fix; run the UI end to end.
7. README.

## Verification

- `uv run pytest`: broker unit tests pass. They cover:
  - `place_order` rejected without confirmation
  - an expired preview
  - price moved more than 2%
  - a placement repeated for the same preview
  - insufficient cash
  - the 10% limit including shares already held
  - the wrong-ticker guard
  - an unfilled limit order
  - `portfolio.json` carrying over between broker instances
- `uv run stock_picker Technology`: the preview appears. Answering `n` records a cancellation and leaves
  cash unchanged. Answering `y` fills the order, writes `order_confirmation.json`, and lowers the cash in
  `portfolio.json`.
- A second run in another sector adds a second position to the same `portfolio.json`.
- `uv run stock_picker Technology --no-buy`: behaves as it does today.
- UI:
  - the table still sits between steps 1 and 2
  - the order ticket appears with Confirm/Cancel
  - Confirm shows the fill and updates the portfolio table
  - a second Confirm click does nothing
  - waiting more than 15 minutes shows "preview expired"

## Risks and notes

- **Render deploy:** `memory/` is reset on every deploy and restart, so `portfolio.json` starts over there.
  That's acceptable for a demo, and the README should say so. Locally it carries over as agreed.
- **Shared portfolio in the public app:** everyone who uses the deployed app shares one paper portfolio.
  That's fine for a demo. Per-user portfolios would need the logged-in username as a key.
- **Cost:** two extra short agent runs per buy (about 4 + 2 tool calls). The "Simulate buy" checkbox skips them.
- **Abandoned previews:** if you close the tab without clicking, the preview just expires. Nothing is placed.
- **The disclaimer stays visible.** The UI already says "not financial advice"; add "orders are simulated".
