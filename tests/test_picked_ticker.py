"""Reading the picked ticker from the stock picker's first line. No network, no model."""

import pytest

from stock_picker_maf_declarative.pipeline import picked_ticker

TICKERS = ["DOCS", "NET", "ZWS"]


@pytest.mark.parametrize(
    "line, expected",
    [
        ("## Pick: Cloudflare, Inc. (NET)", "NET"),
        ("## Pick: NET (Cloudflare, Inc.)", "NET"),  # the format that made a real run skip the buy
        ("## Pick: Cloudflare (NYSE: NET)", "NET"),
        ("**Pick: ZWS** - Zurn Elkay", "ZWS"),
        ("## Pick: Doximity ( DOCS )", "DOCS"),
        ("## Pick: NET over DOCS", "NET"),  # earliest wins
        ("## Pick: Cloudflare (NET), not DOCS", "NET"),  # parenthesized beats bare
        ("## Pick: NETWORK effects at DOCS", "DOCS"),  # NET inside a longer word does not count
        ("## Pick: Cloudflare", None),
        ("", None),
    ],
)
def test_picked_ticker(line, expected):
    assert picked_ticker(line, TICKERS) == expected
