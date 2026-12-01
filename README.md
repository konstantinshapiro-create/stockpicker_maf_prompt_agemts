# stock_picker_maf_declarative

The `stock_picker 2` CrewAI crew rebuilt with **Microsoft Agent Framework declarative prompt agents**.

Each agent is defined entirely in YAML (`kind: Prompt`): model, instructions, function tools and output schema.
`AgentFactory` from `agent-framework-declarative` turns each file into an `Agent`.

```
src/stock_picker_maf_declarative/
  agents/
    trending_company_finder.yaml   # tools: search_web, get_stock_price; outputSchema: companies[]
    financial_researcher.yaml      # tools: search_web;                  outputSchema: research_list[]
    stock_picker.yaml              # tools: send_push_notification;      output: markdown report
    buy_stock_agent.yaml           # tools: get_account_summary, get_quote, preview_order, place_order,
                                   #        send_push_notification;      output: markdown order ticket / confirmation
  tools/                           # Python functions the YAML `bindings` point to
  brokerage.py                     # SimulatedBroker: paper portfolio, quotes, order checks, fills
  pipeline.py                      # loads the YAML agents, runs find -> research -> pick -> buy (simulated)
  memory.py                        # memory/picked_companies.json: tickers already found / picked per sector
  main.py
tests/test_brokerage.py            # broker unit tests (no network)
```

The YAML function tools name a Python function through `bindings`:

```yaml
tools:
  - kind: function
    name: get_stock_price
    bindings:
      get_stock_price: get_stock_price   # key in AgentFactory(bindings={...})
    parameters:
      properties:
        ticker: { type: string, required: true }
```

To change an agent's prompt, model or output shape, edit its YAML file. No code changes are needed.
To change the model provider, set `model.provider` (`OpenAI`, `AzureOpenAI`, `Foundry`, `Anthropic` + `apiType`).

`pipeline.py` adds one guardrail in code. It checks each ticker's exchange and sends picks that aren't on the
NYSE or Nasdaq back to the finder, because the model doesn't reliably follow that rule from the prompt alone.

## Simulated buy (step 4)

> **Simulation only.** Orders go to a local paper-trading portfolio. No broker API is called and nothing is
> ever bought.

After the pick, `buy_stock_agent` works like a broker's order desk:

1. **4a, prepare:** checks the account, gets a quote, sizes the position and previews the order.
2. **You confirm:** the order ticket waits for **Confirm order** / **Cancel** in the UI, or a `y/N` prompt in the CLI.
3. **4b, place:** only after you confirm, the agent places the order and you get the fill.

`brokerage.py` enforces these rules in code, whatever the model does:

- `place_order` fails unless you confirmed that preview. The agent has no tool to confirm.
- A preview expires after 15 minutes.
- The order is rejected if the ask rose more than 2% since the preview.
- Each preview fills at most once.
- Buy only, whole shares only, and only the picked ticker.
- Cash must cover the order.
- One stock can be at most 10% of the account value, counting shares already held.
- Outside market hours the order fills at the last price, with status `filled_after_hours_simulated`.

The portfolio carries over between runs in `memory/portfolio.json`: cash, positions with average cost, and
every order, including cancelled, expired and rejected ones. **Delete the file to reset** to the starting cash.
Each fill is also saved to `output/<sector>/order_confirmation.json`.

Optional `.env` settings (defaults shown):

```
SIM_STARTING_CASH=100000
SIM_MAX_POSITION_PCT=10
SIM_SPREAD_BPS=10
SIM_SLIPPAGE_BPS=5
SIM_COMMISSION=0
SIM_PREVIEW_TTL_MIN=15
SIM_MAX_PRICE_MOVE_PCT=2
```

## Setup

`.env` (here or in a parent folder):

```
OPENAI_API_KEY=...
SERPER_API_KEY=...
PUSHOVER_USER=...     # optional; push is skipped if missing
PUSHOVER_TOKEN=...
```

## Run

```
uv sync
uv run stock_picker Technology            # asks "Place this SIMULATED order? [y/N]" at the end
uv run stock_picker Technology --no-buy   # stop after the pick
uv run stock_picker Technology --yes      # confirm the simulated order without asking
uv run pytest                             # broker unit tests
```

Outputs: `output/<sector>/trending_companies.json`, `research_report.json`, `decision.md`,
and `order_confirmation.json` after a confirmed buy.

## Web UI (Gradio)

```
uv run app.py
```

## Deploy to Render

`render.yaml` is a Render Blueprint (free web service, `pip install -r requirements.txt`, `python app.py`).
`requirements.txt` is pinned to the versions in `uv.lock`.

1. Push this folder to a GitHub repo.
2. In the Render dashboard: **New -> Blueprint**, connect the repo, and fill in the env vars it asks for:
   `OPENAI_API_KEY`, `SERPER_API_KEY`, and `APP_USERNAME` + `APP_PASSWORD` to put the app behind a login
   (recommended, since every run spends your API credits; leave both empty for an open app).
   Add `PUSHOVER_USER` + `PUSHOVER_TOKEN` only if you want a push to your phone on every public run.

The free instance sleeps after 15 minutes idle, so the first visit after that takes about a minute.
The app runs one pipeline at a time (up to 10 queued). `output/` and `memory/` live on the instance's disk,
which is reset on every deploy and restart. That includes the paper portfolio, and everyone using the
deployed app shares one portfolio.
