"""Workflow step: Valuation engine (version 1).

Idea in plain words: a sector is "cheap" or "expensive" relative to ITS OWN past. We take the
sector's P/E today and ask: in what share of the past observations was the P/E lower?
That share is the percentile (0 = cheapest ever seen, 100 = most expensive).

Only observations dated on or before the analysis date are used, so a backtest of an earlier
date can never peek at the future (no look-ahead bias).

Limits (shown to the user): a low P/E can be a value trap, a high P/E can persist, and this is
not Buffett's allocation rule. It is a transparent, rule-based valuation signal.
"""
from __future__ import annotations

from datetime import date

NO_DATA = "No data"


def percentile_rank(current: float, history: list[float]) -> float:
    """Share of history below `current` (ties count half), as 0-100."""
    n = len(history)
    if n == 0:
        raise ValueError("empty history")
    below = sum(1 for x in history if x < current)
    equal = sum(1 for x in history if x == current)
    return (below + 0.5 * equal) / n * 100.0


def _months_back(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + (d.month - 1) - months, 12)
    return date(y, m + 1, 1)


def sector_valuation(
    history: dict[str, list[tuple[date, float]]],
    as_of: date,
    cfg: dict,
) -> dict[str, dict]:
    """Per sector: {current_pe, observed_on, percentile, status, n_obs}."""
    v = cfg["valuation"]
    cutoff = _months_back(as_of, v["lookback_months"])
    out: dict[str, dict] = {}
    for sector, series in history.items():
        window = [(d, pe) for d, pe in series if cutoff <= d <= as_of]
        if len(window) < v["min_history_points"]:
            out[sector] = {"current_pe": None, "observed_on": None, "percentile": None,
                           "status": NO_DATA, "n_obs": len(window)}
            continue
        observed_on, current = window[-1]
        pct = percentile_rank(current, [pe for _, pe in window])
        if pct >= v["expensive_percentile"]:
            status = "Expensive"
        elif pct <= v["cheap_percentile"]:
            status = "Cheap"
        else:
            status = "Fair"
        out[sector] = {"current_pe": current, "observed_on": observed_on.isoformat(),
                       "percentile": pct, "status": status, "n_obs": len(window)}
    return out
