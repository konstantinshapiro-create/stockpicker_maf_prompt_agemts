import logging
import warnings
from typing import Annotated

import yfinance as yf
from pydantic import Field

logging.getLogger("yfinance").setLevel(logging.CRITICAL)  # errors are returned to the agent instead
logger = logging.getLogger(__name__)
warnings.filterwarnings("ignore", message=r".*inplace keyword.*")  # pandas deprecation noise from inside yfinance

# Yahoo exchange codes -> readable names, so the agent can tell NYSE from Nasdaq.
EXCHANGES = {"NYQ": "NYSE", "NMS": "Nasdaq", "NGM": "Nasdaq", "NCM": "Nasdaq", "NAS": "Nasdaq", "ASE": "NYSE American"}


def get_stock_price(
    ticker: Annotated[str, Field(description="The stock ticker symbol to query (e.g., AAPL, MSFT).")],
) -> str:
    """Retrieve the latest stock price, previous close and listing exchange for a given stock ticker symbol."""
    try:
        stock = yf.Ticker(ticker)
        todays_data = stock.history(period="1d")

        if todays_data.empty:
            logger.warning("Yahoo returned no price data for %s", ticker)
            return f"No data found for symbol {ticker}. Please check the ticker."

        current_price = todays_data["Close"].iloc[-1]
        # Take the exchange and previous close from the chart call we just made. stock.info is a second endpoint
        # that Yahoo often blocks or rate-limits from cloud hosts (e.g. Render), which made every ticker fail.
        meta = stock.history_metadata or {}
        previous_close = meta.get("chartPreviousClose", "N/A")
        code = meta.get("exchangeName")
        exchange = EXCHANGES.get(code) or meta.get("fullExchangeName") or code or "unknown"

        return (
            f"The current price for {ticker} is ${current_price:.2f} USD. Previous close was ${previous_close} USD. "
            f"Exchange: {exchange}."
        )
    except Exception as e:
        logger.warning("Yahoo lookup failed for %s: %r", ticker, e)
        return f"Error retrieving data for {ticker}: {e}"
