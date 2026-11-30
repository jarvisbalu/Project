"""Runs the whole workflow once and saves an immutable snapshot:

holdings -> asset classification -> sector exposure -> valuation -> asset allocation ->
sector migration -> confidence + insights -> save snapshot
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from app.adapters.base import HoldingsAdapter
from app.engine import allocation, insights, migration, sectors, valuation
from app.engine.classification import UNCLASSIFIED, classify
from app.models import ReferenceData


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_analysis(conn: sqlite3.Connection, adapter: HoldingsAdapter, ref: ReferenceData,
                 *, executed_at: datetime | None = None, user_id: int = 1) -> int:
    executed_at = executed_at or datetime.now(timezone.utc)
    holdings = adapter.fetch_holdings()
    market_as_of = adapter.data_as_of()

    cur = conn.execute(
        "INSERT INTO analysis_runs(user_id, executed_at, market_data_as_of, status, holdings_source,"
        " reference_data_label, is_demo) VALUES (?,?,?,?,?,?,?)",
        (user_id, _iso(executed_at), _iso(market_as_of), "Running", adapter.name, ref.label, int(ref.is_demo)),
    )
    aid = cur.lastrowid
    conn.commit()

    try:
        cfg = ref.config
        classified, unknown = classify(holdings, ref.instruments)
        total = allocation.total_value(classified)
        invested = sum(h.invested_value for h in classified)
        if total <= 0:
            raise ValueError("Portfolio value is zero; check quantities and prices.")

        sec = sectors.sector_exposure(classified, ref.lookthrough)
        val = valuation.sector_valuation(ref.valuation_history, executed_at.date(), cfg)
        assets = allocation.asset_allocation(classified)
        asset_recs = migration.asset_recommendations(assets, total, cfg)
        sector_recs = migration.sector_recommendations(sec["rows"], sec["classified_value"], val, ref.quality, cfg)
        unknown_value = sum(h.market_value for h in classified if h.asset_class == UNCLASSIFIED)
        confidence = migration.data_confidence(total, unknown_value, sec, val)
        notes = insights.build_insights(asset_recs, sector_recs, val, sec, unknown, ref.is_demo)

        warnings: list[str] = list(getattr(adapter, "alerts", []) or [])   # data-quality alerts, e.g. possible double count
        if unknown:
            warnings.append("Unmapped symbols: " + ", ".join(unknown))
        if sec["unclassified_value"] > 0:
            warnings.append("Some equity-like value has no sector data")
        if any(val.get(r["sector"], {"status": valuation.NO_DATA})["status"] == valuation.NO_DATA for r in sec["rows"]):
            warnings.append("Some held sectors have no valuation history")
        status = "Partial" if warnings else "Completed"
        warnings = warnings + list(getattr(adapter, "notes", []) or [])   # informational: shown, but do not change the status
        equity_like_value = sum(h.market_value for h in classified if h.equity_like)

        with conn:
            conn.execute(
                "INSERT INTO portfolio_snapshots VALUES (?,?,?,?,?,?,?)",
                (aid, total, invested, total - invested, equity_like_value / total * 100.0,
                 confidence, json.dumps(notes)),
            )
            conn.executemany(
                "INSERT INTO holdings_snapshots(analysis_id,symbol,name,asset_class,sector,equity_like,"
                "quantity,avg_price,last_price,market_value) VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(aid, h.symbol, h.name, h.asset_class, h.sector, int(h.equity_like), h.quantity,
                  h.avg_price, h.last_price, h.market_value) for h in classified],
            )
            conn.executemany(
                "INSERT INTO asset_snapshots(analysis_id,asset_class,value,pct) VALUES (?,?,?,?)",
                [(aid, r["asset_class"], r["value"], r["pct"]) for r in assets],
            )
            conn.executemany(
                "INSERT INTO sector_snapshots(analysis_id,sector,value,exposure_pct) VALUES (?,?,?,?)",
                [(aid, r["sector"], r["value"], r["pct"]) for r in sec["rows"]],
            )
            conn.executemany(
                "INSERT INTO valuation_snapshots(analysis_id,sector,metric,current_value,observed_on,"
                "percentile,status,quality,n_obs) VALUES (?,?,?,?,?,?,?,?,?)",
                [(aid, s, "P/E", v["current_pe"], v["observed_on"], v["percentile"], v["status"],
                  ref.quality.get(s), v["n_obs"]) for s, v in sorted(val.items())],
            )
            conn.executemany(
                "INSERT INTO migration_recommendations(analysis_id,scope,name,current_pct,target_text,"
                "action,amount,rationale) VALUES (?,?,?,?,?,?,?,?)",
                [(aid, r["scope"], r["name"], r["current_pct"], r["target_text"], r["action"],
                  r["amount"], r["rationale"]) for r in asset_recs + sector_recs],
            )
            conn.execute(
                "UPDATE analysis_runs SET status=?, completed_at=?, warnings_json=? WHERE analysis_id=?",
                (status, _iso(datetime.now(timezone.utc)), json.dumps(warnings), aid),
            )
    except Exception as e:
        conn.rollback()
        conn.execute(
            "UPDATE analysis_runs SET status='Failed', completed_at=?, warnings_json=? "
            "WHERE analysis_id=? AND status='Running'",
            (_iso(datetime.now(timezone.utc)), json.dumps([f"{type(e).__name__}: {e}"]), aid),
        )
        conn.commit()
        raise
    return aid
