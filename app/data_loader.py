"""Loads reference CSVs (instrument master, fund look-through, valuation history, quality)."""
from __future__ import annotations

import csv
from collections import defaultdict
from datetime import date
from pathlib import Path

from app.config import DATA_DIR, load_config
from app.models import Instrument, ReferenceData


def _rows(path: Path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        yield from csv.DictReader(f)


def load_reference_data(data_dir: Path | None = None) -> ReferenceData:
    d = Path(data_dir) if data_dir else DATA_DIR
    config = load_config(d)

    instruments: dict[str, Instrument] = {}
    for fname in ("instrument_master.csv", "instrument_master_nse.csv"):
        if not (d / fname).exists():
            continue
        for r in _rows(d / fname):
            instruments[r["symbol"].strip()] = Instrument(
                symbol=r["symbol"].strip(),
                name=r["name"].strip(),
                asset_class=r["asset_class"].strip(),
                sector=r["sector"].strip(),
                equity_like=r["equity_like"].strip() == "1",
            )

    lookthrough: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for lt_name in ("fund_lookthrough.csv", "fund_lookthrough_nse.csv"):
        lt_path = d / lt_name
        if lt_path.exists():
            for r in _rows(lt_path):
                lookthrough[r["symbol"].strip()].append((r["sector"].strip(), float(r["weight_pct"])))

    history: dict[str, list[tuple[date, float]]] = defaultdict(list)
    sources: set[str] = set()
    for r in _rows(d / "valuation_history.csv"):
        history[r["sector"].strip()].append((date.fromisoformat(r["date"]), float(r["pe"])))
        sources.add(r.get("source", "").strip())
    for series in history.values():
        series.sort()

    quality: dict[str, str] = {}
    q_path = d / "sector_quality.csv"
    if q_path.exists():
        for r in _rows(q_path):
            quality[r["sector"].strip()] = r["quality"].strip()
            sources.add(r.get("source", "").strip())

    is_demo = any("SYNTHETIC" in s.upper() for s in sources)
    label = "SYNTHETIC_DEMO" if is_demo else ", ".join(sorted(s for s in sources if s)) or "unspecified"
    return ReferenceData(config, instruments, dict(lookthrough), dict(history), quality, label, is_demo)
