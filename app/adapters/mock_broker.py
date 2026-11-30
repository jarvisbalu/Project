"""Built-in MOCK brokerage adapter: realistic-looking sample holdings, no network, no login.

Used to test the whole app without a real broker. Every number is made up (they are NOT
market quotes). Real NSE tickers are used only so the sector mapping has something to map."""
from __future__ import annotations

from datetime import datetime, timezone

from app.adapters.base import HoldingsAdapter
from app.models import Holding

# tradingsymbol, quantity, average_price, last_price
MOCK_HOLDINGS: list[tuple[str, float, float, float]] = [
    ("INFY", 80, 1380.0, 1620.0), ("TCS", 25, 3300.0, 3850.0),
    ("HDFCBANK", 120, 1450.0, 1710.0), ("ICICIBANK", 150, 920.0, 1240.0),
    ("SUNPHARMA", 60, 1100.0, 1580.0), ("HINDUNILVR", 40, 2450.0, 2380.0),
    ("MARUTI", 8, 9800.0, 12400.0), ("TATASTEEL", 400, 110.0, 148.0),
    ("RELIANCE", 50, 2350.0, 2900.0), ("NIFTYBEES", 600, 215.0, 262.0),
    ("GOLDBEES", 3000, 42.0, 66.0), ("SILVERBEES", 500, 70.0, 95.0),
]


class MockBrokerAdapter(HoldingsAdapter):
    name = "Mock brokerage (sample data, not real)"

    def fetch_holdings(self) -> list[Holding]:
        return [Holding(s, q, a, l) for s, q, a, l in MOCK_HOLDINGS]

    def data_as_of(self) -> datetime:
        return datetime.now(timezone.utc)
