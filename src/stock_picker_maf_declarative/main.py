#!/usr/bin/env python
import argparse
import asyncio
import sys
import warnings

warnings.filterwarnings("ignore", message=r".*experimental.*")  # declarative agents are marked experimental
from dotenv import load_dotenv  # noqa: E402

from stock_picker_maf_declarative.brokerage import OrderError  # noqa: E402
from stock_picker_maf_declarative.pipeline import (  # noqa: E402
    cancel_order,
    change_quantity,
    execute_order,
    run_pipeline,
)

load_dotenv(override=True)


def print_ticket(preview) -> None:
    p = preview.to_dict()
    print("\n=== SIMULATED ORDER TICKET ===")
    print(f"  Buy {p['quantity']} {p['ticker']} ({p['order_type']})")
    print(f"  Estimated price:  ${p['est_price']:,.2f}  (last ${p['last_price']:,.2f}, ask ${p['ask']:,.2f})")
    print(f"  Estimated total:  ${p['est_total']:,.2f}  (commission ${p['commission']:,.2f})")
    print(f"  Cash after:       ${p['cash_after']:,.2f}")
    print(f"  Market open:      {'yes' if p['market_open'] else 'no (fills at last price, after-hours simulated)'}")
    print(f"  Preview expires:  {p['expires_at']}")


async def main(sector: str, buy: bool, yes: bool) -> None:
    result = await run_pipeline(sector, buy=buy)
    print("\n\n=== FINAL DECISION ===\n\n")
    print(result.decision)

    ctx = result.order
    if not ctx:
        return
    if not ctx.preview:
        print("\nNo valid order preview, nothing to confirm.\n")
        print(ctx.ticket)
        return

    print_ticket(ctx.preview)
    while True:
        prompt = "\nPlace this SIMULATED order? [y/N, or type a number of shares to change it] "
        answer = "y" if yes else input(prompt).strip().lower()
        if not answer.isdigit():
            break
        try:
            change_quantity(ctx, int(answer))
        except OrderError as e:
            print(f"\nCan't buy {answer} shares: {e}")
            continue
        print_ticket(ctx.preview)
    if answer not in ("y", "yes"):
        cancel_order(ctx)
        return
    try:
        order = await execute_order(ctx)
    except OrderError as e:
        print(f"\nOrder not placed: {e}")
        return
    print("\n=== SIMULATED ORDER CONFIRMATION ===\n")
    print(order["agent_confirmation"])


def run():
    """
    Run the stock picker. Usage: stock_picker [sector] [--no-buy] [--yes]   (default sector: Technology)
    """
    parser = argparse.ArgumentParser(description="Pick a stock, then simulate buying it.")
    parser.add_argument("sector", nargs="*", help="Sector name (default: Technology)")
    parser.add_argument("--no-buy", action="store_true", help="Skip the simulated buy step")
    parser.add_argument("--yes", action="store_true", help="Confirm the simulated order without asking")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(main(" ".join(args.sector) or "Technology", buy=not args.no_buy, yes=args.yes))


if __name__ == "__main__":
    run()
