"""CSV and in-memory holdings sources."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

from app.adapters.base import HoldingsAdapter
from app.models import Holding

REQUIRED = ("symbol", "quantity", "avg_price", "last_price")


class CsvAdapter(HoldingsAdapter):
    """Reads holdings from a CSV with columns: symbol, quantity, avg_price, last_price.

    Prices are only as fresh as the file, so 'market data as of' is the file's modified time.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.name = f"CSV: {self.path.name}"

    def fetch_holdings(self) -> list[Holding]:
        if not self.path.exists():
            raise FileNotFoundError(f"Holdings file not found: {self.path}")
        with open(self.path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
            if missing:
                raise ValueError(f"Holdings CSV is missing column(s): {', '.join(missing)}")
            out: list[Holding] = []
            for line_no, row in enumerate(reader, start=2):
                try:
                    h = Holding(
                        symbol=row["symbol"].strip(),
                        quantity=float(row["quantity"]),
                        avg_price=float(row["avg_price"]),
                        last_price=float(row["last_price"]),
                    )
                except (ValueError, AttributeError) as e:
                    raise ValueError(f"Holdings CSV line {line_no}: invalid number ({e})") from e
                if not h.symbol:
                    raise ValueError(f"Holdings CSV line {line_no}: empty symbol")
                if h.quantity < 0 or h.avg_price < 0 or h.last_price < 0:
                    raise ValueError(f"Holdings CSV line {line_no}: negative value")
                out.append(h)
        if not out:
            raise ValueError("Holdings CSV has no rows")
        return out

    def data_as_of(self) -> datetime:
        return datetime.fromtimestamp(self.path.stat().st_mtime, tz=timezone.utc)


class ListAdapter(HoldingsAdapter):
    """In-memory source (used by the demo seeder and by tests)."""

    def __init__(self, holdings: list[Holding], as_of: datetime, name: str = "In-memory"):
        self._holdings = holdings
        self._as_of = as_of
        self.name = name

    def fetch_holdings(self) -> list[Holding]:
        return list(self._holdings)

    def data_as_of(self) -> datetime:
        return self._as_of
