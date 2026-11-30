"""Workflow step: Sector classification. Sector exposure over the equity-like part of the
portfolio. Funds are looked through to their sector weights so nothing is counted twice."""
from __future__ import annotations

from app.models import ClassifiedHolding


def sector_exposure(
    holdings: list[ClassifiedHolding],
    lookthrough: dict[str, list[tuple[str, float]]],
) -> dict:
    """Returns {"rows": [{sector, value, pct}], "classified_value", "unclassified_value", "equity_like_value"}.

    SectorExposure_j = SectorValue_j / ClassifiedEquityValue * 100.
    Equity-like value with no sector information (e.g. a fund with no look-through data, or the
    unmapped remainder of a fund) is reported as unclassified instead of being guessed.
    """
    by_sector: dict[str, float] = {}
    unclassified = 0.0
    equity_like = 0.0
    for h in holdings:
        if not h.equity_like:
            continue
        v = h.market_value
        equity_like += v
        rows = lookthrough.get(h.symbol)
        if rows:
            mapped = 0.0
            for sector, weight in rows:
                part = v * weight / 100.0
                by_sector[sector] = by_sector.get(sector, 0.0) + part
                mapped += part
            remainder = v - mapped
            if remainder > 1e-6:          # ignore floating-point dust when weights sum to 100
                unclassified += remainder
        elif h.sector:
            by_sector[h.sector] = by_sector.get(h.sector, 0.0) + v
        else:
            unclassified += v
    classified = sum(by_sector.values())
    rows_out = [
        {"sector": s, "value": v, "pct": (v / classified * 100.0) if classified else 0.0}
        for s, v in by_sector.items()
    ]
    rows_out.sort(key=lambda r: r["value"], reverse=True)
    return {
        "rows": rows_out,
        "classified_value": classified,
        "unclassified_value": unclassified,
        "equity_like_value": equity_like,
    }
