"""Workflow step: Asset allocation engine. Pure, deterministic functions."""
from __future__ import annotations

from app.models import ClassifiedHolding


def total_value(holdings: list[ClassifiedHolding]) -> float:
    return sum(h.market_value for h in holdings)


def asset_allocation(holdings: list[ClassifiedHolding]) -> list[dict]:
    """Allocation_i = AssetValue_i / TotalPortfolioValue * 100, largest first."""
    total = total_value(holdings)
    by_class: dict[str, float] = {}
    for h in holdings:
        by_class[h.asset_class] = by_class.get(h.asset_class, 0.0) + h.market_value
    rows = [
        {"asset_class": k, "value": v, "pct": (v / total * 100.0) if total else 0.0}
        for k, v in by_class.items()
    ]
    return sorted(rows, key=lambda r: r["value"], reverse=True)


def deviation(current_pct: float, target_pct: float) -> float:
    """Positive = overweight, negative = underweight."""
    return current_pct - target_pct


def migration_amount(total: float, current_pct: float, target_pct: float) -> float:
    """Theoretical amount to move to reach the target (negative = reduce).
    This is an allocation difference, NOT a trade instruction: taxes, costs and
    liquidity are not modelled."""
    return total * (target_pct - current_pct) / 100.0
