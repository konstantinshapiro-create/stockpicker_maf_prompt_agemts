"""Loads the declarative prompt agents from agents/*.yaml and runs them in order: find -> research -> pick -> buy.

The buy step is SIMULATED and split in two around a user confirmation:
run_pipeline() ends with an order preview (OrderContext); execute_order() / cancel_order() finish it.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from agent_framework import Agent
from agent_framework_declarative import AgentFactory

from .brokerage import OrderError, Preview
from .memory import load_history, save_history, sector_history
from .tools import (
    get_account_summary,
    get_quote,
    get_stock_price,
    place_order,
    preview_order,
    search_web,
    send_push_notification,
)
from .tools.brokerage_tools import cancel_preview, confirm_preview, get_broker, start_order_session

AGENTS_DIR = Path(__file__).parent / "agents"

# YAML `bindings` refer to these names.
BINDINGS = {
    "search_web": search_web,
    "get_stock_price": get_stock_price,
    "send_push_notification": send_push_notification,
    "get_account_summary": get_account_summary,
    "get_quote": get_quote,
    "preview_order": preview_order,
    "place_order": place_order,
}


def load_agents() -> dict[str, Agent]:
    factory = AgentFactory(bindings=BINDINGS)
    return {path.stem: factory.create_agent_from_yaml_path(path) for path in sorted(AGENTS_DIR.glob("*.yaml"))}


MAX_FINDER_RETRIES = 2
REQUIRED_COMPANY_COUNT = 3


ALLOWED_EXCHANGES = ("NYSE", "Nasdaq")


def _exchange_check(ticker: str) -> tuple[bool | None, str]:
    """(allowed, reply): True if listed on the NYSE or Nasdaq, False if listed elsewhere (e.g. NYSE American),
    None if the lookup itself failed. `reply` is what get_stock_price said, for error messages."""
    reply = get_stock_price(ticker)
    if "Exchange:" not in reply:
        return None, reply
    return any(f"Exchange: {name}." in reply for name in ALLOWED_EXCHANGES), reply


def _current_price(ticker: str) -> str | None:
    """Latest price from Yahoo Finance as "$123.45", or None if it can't be fetched."""
    match = re.search(r"current price for \S+ is \$([\d.]+)", get_stock_price(ticker))
    return f"${match.group(1)}" if match else None


def validate_selected_companies(companies: dict) -> list[str]:
    """Return the guardrail violations in the finder's output (empty list = valid).

    Checks: exactly REQUIRED_COMPANY_COUNT companies, no duplicate tickers, every ticker listed on the NYSE or Nasdaq.
    """
    items = companies.get("companies") or []
    tickers = [str(c.get("ticker", "")).strip().upper() for c in items]
    problems = []
    if len(items) != REQUIRED_COMPANY_COUNT:
        problems.append(f"You returned {len(items)} companies; return exactly {REQUIRED_COMPANY_COUNT}.")
    duplicates = sorted({t for t in tickers if tickers.count(t) > 1})
    if duplicates:
        problems.append(f"Duplicate tickers: {', '.join(duplicates)}. Each company must be different.")
    rejected, failed = [], []
    for t in dict.fromkeys(tickers):
        allowed, reply = _exchange_check(t) if t else (False, "")
        if allowed is None:
            failed.append(f"{t} ({reply})")
        elif not allowed:
            rejected.append(t)
    if failed:
        problems.append(f"Could not look up the exchange for: {'; '.join(failed)}.")
    if rejected:
        problems.append(
            f"These tickers are not listed on the NYSE or Nasdaq: {', '.join(rejected)}. "
            "Replace them with companies listed on one of those exchanges."
        )
    return problems


def picked_ticker(first_line: str, tickers: list[str]) -> str | None:
    """Which of `tickers` the decision's first line names, e.g. "## Pick: Acme Corp (ACME)".

    The model doesn't always use that format ("## Pick: NET (Cloudflare, Inc.)" happened), so accept the ticker
    in parentheses first, else as a whole uppercase word. If several appear, the earliest one wins.
    """
    for pattern in (r"\(\s*{}\s*\)", r"(?<![A-Za-z0-9.]){}(?![A-Za-z0-9])"):
        found = [(m.start(), t) for t in tickers if (m := re.search(pattern.format(re.escape(t)), first_line))]
        if found:
            return min(found)[1]
    return None


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    print(f"Saved {path}")


def _json(text: str, step: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"{step} did not return valid JSON ({e}):\n{text}") from e


@dataclass
class OrderContext:
    """A prepared (previewed) SIMULATED order waiting for the user to confirm or cancel it."""

    sector: str
    ticker: str
    output_dir: Path
    agent: Agent
    session: object
    ticket: str  # the agent's markdown order ticket
    preview: Preview | None  # None if the agent could not produce a valid preview


@dataclass
class PipelineResult:
    decision: str
    order: OrderContext | None = None


async def run_pipeline(
    sector: str,
    log: Callable[[str], None] = print,
    on_companies: Callable[[list[dict]], None] | None = None,
    buy: bool = True,
    on_decision: Callable[[str], None] | None = None,
) -> PipelineResult:
    """Run find -> research -> pick, then (if `buy`) prepare a SIMULATED order preview.

    `log` receives progress lines, `on_companies` the selected companies once they pass the guardrails and
    `on_decision` the pick report as soon as step 3 finishes (the Gradio app streams all three).
    The order is only placed later, by execute_order(), after the user confirms.
    """
    agents = load_agents()
    history = load_history()
    seen = sector_history(history, sector)
    output_dir = Path("output") / sector.lower()
    today = datetime.now().strftime("%Y-%m-%d")

    log(f"\n[1/4] Finding trending companies in {sector}...")
    prompt = (
        f"Today is {today}. Find the top trending companies publicly traded on the NYSE or Nasdaq in {sector} "
        "by searching the latest news, and get the current stock price for each."
    )
    if seen["found"]:
        prompt += f"\nAlready covered in earlier runs, do not choose: {', '.join(seen['found'])}."
    finder = agents["trending_company_finder"]
    session = finder.create_session()
    found = await finder.run(prompt, session=session)
    companies = _json(found.text, "trending_company_finder")
    # The model doesn't reliably follow the count / exchange rules, so check them in code and send it back.
    for _ in range(MAX_FINDER_RETRIES):
        problems = validate_selected_companies(companies)
        if not problems:
              log(f"      Guardrail passed.")
              break
        log(f"      Guardrail failed, asking for a corrected list: {' '.join(problems)}")
        found = await finder.run(
            " ".join(problems) + " Return the full corrected list again.",
            session=session,
        )
        companies = _json(found.text, "trending_company_finder")
    else:
        problems = validate_selected_companies(companies)
    if problems:
        raise RuntimeError(
            f"trending_company_finder failed the guardrails after {MAX_FINDER_RETRIES} retries: {' '.join(problems)}"
        )
    # Replace the model-written prices with ones fetched in code, so they are current and consistently formatted.
    for c in companies["companies"]:
        c["price"] = _current_price(c["ticker"]) or c.get("price", "N/A")
    log("      Selected: " + ", ".join(f"{c['ticker']} {c['price']}" for c in companies["companies"]))
    if on_companies:
        on_companies(companies["companies"])
    _write(output_dir / "trending_companies.json", json.dumps(companies, indent=2))

    log("\n[2/4] Researching companies...")
    research = await agents["financial_researcher"].run(
        f"Provide detailed analysis of each of these trending {sector} companies by searching online.\n\n"
        f"{json.dumps(companies, indent=2)}"
    )
    report = _json(research.text, "financial_researcher")
    _write(output_dir / "research_report.json", json.dumps(report, indent=2))

    log("\n[3/4] Picking the best company...")
    tickers = [c["ticker"] for c in companies["companies"]]
    prompt = (
        "Analyze the research findings and pick the best company for investment. "
        "Explain why you chose it, and which companies were not selected and why.\n\n"
        f"Companies: {json.dumps(companies['companies'])}\n\nResearch: {json.dumps(report)}"
    )
    if seen["picked"]:
        prompt += f"\nAlready picked in earlier runs, do not pick: {', '.join(seen['picked'])}."
    decision = await agents["stock_picker"].run(prompt)
    _write(output_dir / "decision.md", decision.text)
    if on_decision:
        on_decision(decision.text)

    first_line = decision.text.strip().splitlines()[0] if decision.text.strip() else ""
    picked = picked_ticker(first_line, tickers)
    save_history(history, sector, tickers, picked)

    if not buy:
        return PipelineResult(decision.text)
    if not picked:
        log("\n[4/4] Skipping the simulated buy: could not read the picked ticker from the decision.")
        return PipelineResult(decision.text)
    name = next((c.get("name", picked) for c in companies["companies"] if c["ticker"] == picked), picked)
    order = await prepare_order(agents["buy_stock_agent"], sector, picked, name, output_dir, log)
    return PipelineResult(decision.text, order)


async def prepare_order(
    agent: Agent, sector: str, ticker: str, name: str, output_dir: Path, log: Callable[[str], None] = print
) -> OrderContext:
    """Step 4a: the agent checks the account, gets a quote, sizes the position and previews the order."""
    log(f"\n[4/4] Preparing a SIMULATED buy order for {ticker}...")
    start_order_session(ticker, sector)
    broker = get_broker()
    before = set(broker.previews)
    session = agent.create_session()
    result = await agent.run(
        f"Prepare a market buy order for {name} ({ticker}). Follow phase 1 and stop at the preview.",
        session=session,
    )
    # Read the preview from the broker, not from the model's text, so the numbers shown are the real ones.
    new = [p for pid, p in broker.previews.items() if pid not in before and p.status == "pending"]
    preview = new[-1] if new else None
    for stale in new[:-1]:  # the agent previewed more than once: only the last one stays confirmable
        cancel_preview(stale.preview_id)
    if preview:
        log(
            f"      Order preview ready: {preview.quantity} {ticker} at about ${preview.est_price:,.2f}. "
            "Waiting for your confirmation."
        )
    else:
        log("      The order desk could not produce a valid preview.")
    return OrderContext(sector, ticker, output_dir, agent, session, result.text, preview)


def change_quantity(ctx: OrderContext, quantity: int, log: Callable[[str], None] = print) -> Preview:
    """The user wants a different number of shares: preview again in code (same checks), replacing the old preview.

    Raises OrderError if the new quantity breaks a rule; the old preview then stays as it was.
    """
    if not ctx.preview:
        raise OrderError("There is no order preview to change.")
    old = ctx.preview
    if quantity == old.quantity:
        return old
    new = get_broker().preview(
        ctx.ticker, quantity, old.order_type, old.limit_price, allowed_ticker=ctx.ticker, sector=ctx.sector
    )
    cancel_preview(old.preview_id, f"replaced by a preview for {quantity} shares")
    ctx.preview = new
    log(f"      Order changed to {quantity} {ctx.ticker} at about ${new.est_price:,.2f} ({new.preview_id}).")
    return new


async def execute_order(ctx: OrderContext, log: Callable[[str], None] = print) -> dict:
    """Step 4b, after the user confirmed: the agent places the previewed order. Returns the order record."""
    if not ctx.preview:
        raise OrderError("There is no order preview to confirm.")
    preview_id = ctx.preview.preview_id
    confirm_preview(preview_id)  # raises OrderError if expired or already handled
    log(f"\n      You confirmed {preview_id}. Placing the SIMULATED order...")
    result = await ctx.agent.run(
        f"The customer confirmed preview_id {preview_id}. Follow phase 2: place it now.",
        session=ctx.session,
    )
    preview = get_broker().previews[preview_id]
    if preview.status == "confirmed":  # the model didn't call place_order; the user did confirm, so place it
        log("      The order desk did not place the order; placing it directly.")
        get_broker().place(preview_id)
    if not preview.order:
        raise OrderError(f"Order not placed ({preview.status}). {result.text}")
    order = {**preview.order, "agent_confirmation": result.text}
    _write(ctx.output_dir / "order_confirmation.json", json.dumps(order, indent=2))
    log(f"      Order {order['order_id']}: {order['status']}.")
    return order


def cancel_order(ctx: OrderContext, log: Callable[[str], None] = print) -> None:
    if ctx.preview:
        cancel_preview(ctx.preview.preview_id)
    log("\n      Order cancelled. Nothing was bought.")
