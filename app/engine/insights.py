"""Turns engine results into short, factual 'Key insights'. Deterministic text, no LLM."""
from __future__ import annotations

from app.engine.valuation import NO_DATA


def build_insights(asset_recs: list[dict], sector_recs: list[dict], valuation: dict[str, dict],
                   sector: dict, unknown_symbols: list[str], is_demo: bool) -> list[dict]:
    out: list[dict] = []
    if is_demo:
        out.append({"level": "warn", "text": "Valuation and quality inputs are SYNTHETIC demo data. Do not act on these results."})
    for r in sector_recs:
        val = valuation.get(r["name"], {})
        if r["action"] == "Accumulate":
            out.append({"level": "good", "text": f"{r['name']} looks cheap versus its own history and passes the quality check. Candidate to review for more exposure."})
        elif r["action"] == "Reduce":
            out.append({"level": "warn", "text": f"{r['name']} exposure is {r['current_pct']:.1f}%, above the cap. Consider reducing gradually."})
        elif r["action"] == "Review" and val.get("status") == "Expensive":
            out.append({"level": "warn", "text": f"{r['name']} is trading at a high point of its own valuation range. Review position size."})
        elif r["action"] == "Review" and val.get("status") == "Cheap":
            out.append({"level": "info", "text": f"{r['name']} looks cheap but needs a fundamentals check first (value-trap risk)."})
    off = [r for r in asset_recs if r["action"] in ("Reduce", "Accumulate")]
    for r in off:
        side = "above" if r["action"] == "Reduce" else "below"
        out.append({"level": "info", "text": f"{r['name']} is {r['current_pct']:.1f}%, {side} its {r['target_text']} target range."})
    if not off:
        out.append({"level": "good", "text": "All asset classes are within their target ranges."})
    if sector["unclassified_value"] > 0:
        out.append({"level": "info", "text": f"{sector['unclassified_value']:,.0f} of equity-like value has no sector data and is excluded from sector percentages."})
    if unknown_symbols:
        out.append({"level": "warn", "text": "Not in the instrument master: " + ", ".join(unknown_symbols) + ". Add them to data/instrument_master.csv."})
    missing = [r["name"] for r in sector_recs if valuation.get(r["name"], {}).get("status") == NO_DATA and r["current_pct"] > 0]
    if missing:
        out.append({"level": "warn", "text": "No valuation history for: " + ", ".join(missing) + "."})
    return out
