"""Workflow step: Asset classification. Maps each holding to an asset class using the
instrument master. Unknown symbols are kept (never silently dropped) and flagged.

Order of evidence (strongest first, nothing is guessed):
1. the symbol is in the instrument master;
2. the broker-supplied name equals a master name (case/punctuation/"Ltd" ignored);
3. the broker itself labelled it a US stock -> Global Equity (outside the Indian sector view).
Anything else stays Unclassified and is reported with the broker's name so it can be added.
"""
from __future__ import annotations

import re

from app.models import ClassifiedHolding, Holding, Instrument

UNCLASSIFIED = "Unclassified"
_NOISE = {"ltd", "limited", "corp", "corporation", "inc", "co", "company", "industries", "plc", "the"}
_BROKER_US = {"US_STOCK", "US_STOCKS", "US_ETF"}


def _norm(name: str) -> str:
    return " ".join(w for w in re.sub(r"[^a-z0-9 ]+", " ", name.lower()).split() if w not in _NOISE)


def classify(holdings: list[Holding], instruments: dict[str, Instrument]) -> tuple[list[ClassifiedHolding], list[str]]:
    by_name = {}
    for inst in instruments.values():
        by_name.setdefault(_norm(inst.name), inst)
    out: list[ClassifiedHolding] = []
    unknown: list[str] = []
    for h in holdings:
        inst = instruments.get(h.symbol) or (by_name.get(_norm(h.name)) if h.name else None)
        shown = h.name or h.symbol
        if inst is not None:
            out.append(ClassifiedHolding(h.symbol, h.name or inst.name, inst.asset_class, inst.sector,
                                         inst.equity_like, h.quantity, h.avg_price, h.last_price))
        elif h.category.upper() in _BROKER_US:
            out.append(ClassifiedHolding(h.symbol, shown, "Global Equity", "", False,
                                         h.quantity, h.avg_price, h.last_price))
        else:
            unknown.append(f"{h.symbol} ({h.name})" if h.name else h.symbol)
            out.append(ClassifiedHolding(h.symbol, shown, UNCLASSIFIED, "", False,
                                         h.quantity, h.avg_price, h.last_price))
    return out, unknown
