import logging
import warnings
from typing import Annotated

import yfinance as yf
from pydantic import Field

logging.getLogger("yfinance").setLevel(logging.CRITICAL)  # errors are returned to the agent instead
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
            return f"No data found for symbol {ticker}. Please check the ticker."

        current_price = todays_data["Close"].iloc[-1]
        info = stock.info
        previous_close = info.get("previousClose", "N/A")
        exchange = EXCHANGES.get(info.get("exchange"), info.get("exchange", "unknown"))

        return (
            f"The current price for {ticker} is ${current_price:.2f} USD. Previous close was ${previous_close} USD. "
            f"Exchange: {exchange}."
        )
    except Exception as e:
        return f"Error retrieving data for {ticker}: {e}"
