"""Holdings sources. The analysis only ever talks to this interface, so a broker can be
plugged in later without touching any engine code. All adapters are READ-ONLY."""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from app.models import Holding


class HoldingsAdapter(ABC):
    name: str = "unknown"

    @abstractmethod
    def fetch_holdings(self) -> list[Holding]:
        """Return current holdings with latest prices."""

    @abstractmethod
    def data_as_of(self) -> datetime:
        """UTC time the prices in the holdings are valid for."""
