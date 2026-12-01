from stock_picker_maf_declarative import pipeline

EXCHANGE_BY_TICKER = {"IBM": "NYSE", "AAPL": "Nasdaq", "MSFT": "Nasdaq", "XYZ": "NYSE American"}


def fake_price(ticker: str) -> str:
    if ticker == "DOWN":
        return "Error retrieving data for DOWN: Too Many Requests"
    return f"The current price for {ticker} is $100.00 USD. Exchange: {EXCHANGE_BY_TICKER[ticker]}."


def companies(*tickers):
    return {"companies": [{"ticker": t} for t in tickers]}


def test_nyse_and_nasdaq_pass(monkeypatch):
    monkeypatch.setattr(pipeline, "get_stock_price", fake_price)
    assert pipeline.validate_selected_companies(companies("IBM", "AAPL", "MSFT")) == []


def test_other_exchanges_are_rejected(monkeypatch):
    monkeypatch.setattr(pipeline, "get_stock_price", fake_price)
    problems = pipeline.validate_selected_companies(companies("IBM", "AAPL", "XYZ"))
    assert len(problems) == 1 and "XYZ" in problems[0] and "AAPL" not in problems[0]


def test_lookup_failure_is_not_reported_as_wrong_exchange(monkeypatch):
    monkeypatch.setattr(pipeline, "get_stock_price", fake_price)
    problems = pipeline.validate_selected_companies(companies("IBM", "AAPL", "DOWN"))
    assert problems == ["Could not look up the exchange for: DOWN (Error retrieving data for DOWN: Too Many Requests)."]
