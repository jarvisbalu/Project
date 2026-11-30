"""Workflow steps: Asset allocation / sector migration decisions + data confidence.

Rule-based and transparent: every recommendation carries the numbers it used. Nothing here
calls an LLM, and nothing is a trade instruction.
Actions: Reduce, Accumulate, Hold, Review.
"""
from __future__ import annotations

from app.engine.allocation import migration_amount
from app.engine.valuation import NO_DATA


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _ordinal(p: float) -> str:
    n = int(round(p))
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def asset_recommendations(asset_rows: list[dict], total: float, cfg: dict) -> list[dict]:
    targets = cfg["asset_targets"]
    current = {r["asset_class"]: r["pct"] for r in asset_rows}
    recs: list[dict] = []
    for name in list(targets) + [c for c in current if c not in targets]:
        cur = current.get(name, 0.0)
        t = targets.get(name)
        if t is None:
            recs.append({"scope": "asset_class", "name": name, "current_pct": cur,
                         "target_text": "no target set", "action": "Review", "amount": None,
                         "rationale": f"{name} is {cur:.1f}% of the portfolio but has no target range in config.json."})
            continue
        lo, hi = t["min"], t["max"]
        mid = (lo + hi) / 2.0
        target_text = f"{lo:g}–{hi:g}%"
        if cur > hi:
            action = "Reduce"
            why = f"{cur:.1f}% is above the upper limit of the {target_text} target range."
        elif cur < lo:
            action = "Accumulate"
            why = f"{cur:.1f}% is below the lower limit of the {target_text} target range."
        else:
            action = "Hold"
            why = f"{cur:.1f}% is within the {target_text} target range."
        amount = migration_amount(total, cur, mid) if action != "Hold" else None
        if amount is not None:
            why += f" Moving to the range midpoint ({mid:g}%) is an indicative {abs(amount):,.0f} change (before tax and costs)."
        recs.append({"scope": "asset_class", "name": name, "current_pct": cur,
                     "target_text": target_text, "action": action, "amount": amount, "rationale": why})
    return recs


def sector_recommendations(
    sector_rows: list[dict],
    classified_value: float,
    valuation: dict[str, dict],
    quality: dict[str, str],
    cfg: dict,
) -> list[dict]:
    cap = cfg["sector_max_pct"]
    exposure = {r["sector"]: r["pct"] for r in sector_rows}
    recs: list[dict] = []
    for sector in sorted(set(exposure) | set(valuation)):
        cur = exposure.get(sector, 0.0)
        val = valuation.get(sector, {"status": NO_DATA, "percentile": None})
        status, pctl = val["status"], val["percentile"]
        q = quality.get(sector)
        val_txt = (f"P/E is at the {_ordinal(pctl)} percentile of its own history ({status.lower()})"
                   if pctl is not None else "no valuation history available")
        amount = None
        if cur > cap and status == "Expensive":
            action = "Reduce"
            why = f"Exposure {cur:.1f}% exceeds the {cap:g}% cap and {val_txt}."
            amount = -(cur - cap) / 100.0 * classified_value
        elif cur > cap:
            action = "Reduce"
            why = f"Exposure {cur:.1f}% exceeds the {cap:g}% concentration cap ({val_txt}); consider gradual rebalancing."
            amount = -(cur - cap) / 100.0 * classified_value
        elif status == "Expensive":
            action = "Review"
            why = (f"{_cap(val_txt)}. Exposure {cur:.1f}% is within the cap, so there is no "
                   "need to sell on valuation alone; review position size and thesis.")
        elif status == "Cheap" and q == "Weak":
            action = "Review"
            why = f"{_cap(val_txt)} but sector quality is rated Weak: possible value trap, do not add automatically."
        elif status == "Cheap" and q in ("Strong", "Moderate"):
            action = "Accumulate"
            why = f"{_cap(val_txt)} with {q} quality; exposure {cur:.1f}% is below the {cap:g}% cap."
        elif status == "Cheap":
            action = "Review"
            why = f"{_cap(val_txt)} but no quality rating is available, so a fundamentals check is needed first."
        elif status == NO_DATA:
            action = "Review" if cur > 0 else "Hold"
            why = f"Exposure {cur:.1f}%; {val_txt}."
        else:
            action = "Hold"
            why = f"{_cap(val_txt)}; exposure {cur:.1f}% is within the {cap:g}% cap."
        recs.append({"scope": "sector", "name": sector, "current_pct": cur,
                     "target_text": f"≤ {cap:g}%", "action": action, "amount": amount, "rationale": why})
    order = {"Reduce": 0, "Accumulate": 1, "Review": 2, "Hold": 3}
    recs.sort(key=lambda r: (order[r["action"]], -r["current_pct"]))
    return recs


def data_confidence(total: float, unclassified_symbols_value: float, sector: dict, valuation: dict[str, dict]) -> float:
    """Data completeness score 0-100 (NOT a statement about prediction accuracy).

    0.5 x share of sector-classified equity value that has a valuation signal
    0.3 x share of portfolio value whose symbol is in the instrument master
    0.2 x share of equity-like value that has sector information
    """
    classified = sector["classified_value"]
    equity_like = sector["equity_like_value"]
    if classified > 0:
        covered = sum(r["value"] for r in sector["rows"]
                      if valuation.get(r["sector"], {}).get("status", NO_DATA) != NO_DATA)
        v = covered / classified
    else:
        v = 1.0
    c = 1.0 - (unclassified_symbols_value / total) if total else 0.0
    l = (classified / equity_like) if equity_like > 0 else 1.0
    return round(100.0 * (0.5 * v + 0.3 * c + 0.2 * l), 1)
