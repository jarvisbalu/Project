"""Plain data containers shared by the adapters and engines."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Holding:
    """One line from a broker/CSV: what you own and its latest price."""
    symbol: str
    quantity: float
    avg_price: float
    last_price: float
    name: str = ""        # broker-reported display name, when the broker supplies one
    category: str = ""    # broker-reported asset type (e.g. IND_STOCK, US_STOCK, MF), when supplied


@dataclass(frozen=True)
class Instrument:
    """Reference data about a symbol (asset class, sector, whether it is equity-like)."""
    symbol: str
    name: str
    asset_class: str
    sector: str          # "" when not applicable (gold, debt, funds with look-through ...)
    equity_like: bool


@dataclass(frozen=True)
class ClassifiedHolding:
    symbol: str
    name: str
    asset_class: str
    sector: str
    equity_like: bool
    quantity: float
    avg_price: float
    last_price: float

    @property
    def market_value(self) -> float:
        return self.quantity * self.last_price

    @property
    def invested_value(self) -> float:
        return self.quantity * self.avg_price


@dataclass
class ReferenceData:
    """Everything the engines need besides the holdings themselves."""
    config: dict
    instruments: dict[str, Instrument]
    lookthrough: dict[str, list[tuple[str, float]]]          # fund symbol -> [(sector, weight %)]
    valuation_history: dict[str, list[tuple[date, float]]]   # sector -> [(month, P/E)] sorted
    quality: dict[str, str]                                   # sector -> Strong/Moderate/Weak
    label: str                                                # e.g. "SYNTHETIC_DEMO"
    is_demo: bool
