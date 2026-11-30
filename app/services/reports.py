"""Read side: builds the JSON the dashboard, history and compare views use."""
from __future__ import annotations

import json
import sqlite3


def _rows(conn, sql, *args):
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def list_runs(conn: sqlite3.Connection, user_id: int, limit: int = 50) -> list[dict]:
    return _rows(
        conn,
        "SELECT r.analysis_id, r.executed_at, r.market_data_as_of, r.completed_at, r.status, r.is_demo,"
        " p.total_value, p.data_confidence FROM analysis_runs r"
        " LEFT JOIN portfolio_snapshots p USING(analysis_id)"
        " WHERE r.user_id=? AND r.status IN ('Completed','Partial')"
        " ORDER BY r.executed_at DESC, r.analysis_id DESC LIMIT ?",
        user_id, limit,
    )


def get_report(conn: sqlite3.Connection, user_id: int, analysis_id: int) -> dict | None:
    run = conn.execute("SELECT * FROM analysis_runs WHERE analysis_id=? AND user_id=?", (analysis_id, user_id)).fetchone()
    if run is None:
        return None
    run = dict(run)
    run["warnings"] = json.loads(run.pop("warnings_json"))
    p = conn.execute("SELECT * FROM portfolio_snapshots WHERE analysis_id=?", (analysis_id,)).fetchone()
    portfolio = dict(p) if p else None
    insights = json.loads(portfolio.pop("insights_json")) if portfolio else []
    return {
        "run": run,
        "portfolio": portfolio,
        "insights": insights,
        "assets": _rows(conn, "SELECT asset_class, value, pct FROM asset_snapshots WHERE analysis_id=? ORDER BY value DESC", analysis_id),
        "sectors": _rows(conn, "SELECT sector, value, exposure_pct AS pct FROM sector_snapshots WHERE analysis_id=? ORDER BY value DESC", analysis_id),
        "valuations": _rows(conn, "SELECT sector, metric, current_value, observed_on, percentile, status, quality, n_obs FROM valuation_snapshots WHERE analysis_id=? ORDER BY sector", analysis_id),
        "recommendations": _rows(conn, "SELECT scope, name, current_pct, target_text, action, amount, rationale FROM migration_recommendations WHERE analysis_id=? ORDER BY recommendation_id", analysis_id),
        "holdings": _rows(conn, "SELECT symbol, name, asset_class, sector, quantity, avg_price, last_price, market_value FROM holdings_snapshots WHERE analysis_id=? ORDER BY market_value DESC", analysis_id),
    }


def dashboard(conn: sqlite3.Connection, user_id: int) -> dict:
    runs = list_runs(conn, user_id, 50)
    count = conn.execute("SELECT COUNT(*) FROM analysis_runs WHERE user_id=? AND status IN ('Completed','Partial')", (user_id,)).fetchone()[0]
    if not runs:
        return {"empty": True, "total_analyses": 0}
    latest = get_report(conn, user_id, runs[0]["analysis_id"])
    previous = get_report(conn, user_id, runs[1]["analysis_id"]) if len(runs) > 1 else None
    trend = [{"executed_at": r["executed_at"], "total_value": r["total_value"]} for r in reversed(runs[:12])]
    prev_value = previous["portfolio"]["total_value"] if previous else None
    # A different holdings source is a different portfolio: the % would not be a change in value.
    source_changed = bool(previous) and previous["run"]["holdings_source"] != latest["run"]["holdings_source"]
    change_pct = ((latest["portfolio"]["total_value"] / prev_value - 1) * 100.0) if prev_value and not source_changed else None
    return {
        "empty": False,
        "total_analyses": count,
        "latest": latest,
        "previous": {"run": previous["run"], "portfolio": previous["portfolio"], "assets": previous["assets"]} if previous else None,
        "value_change_pct": change_pct,
        "source_changed": source_changed,
        "trend": trend,
        "history": runs[:5],
    }


def compare(conn: sqlite3.Connection, user_id: int, a: int, b: int) -> dict | None:
    ra, rb = get_report(conn, user_id, a), get_report(conn, user_id, b)
    if ra is None or rb is None:
        return None

    def diff(key_a, key_b, name_key, val_key):
        ma = {r[name_key]: r[val_key] for r in key_a}
        mb = {r[name_key]: r[val_key] for r in key_b}
        return [{"name": n, "a": ma.get(n, 0.0), "b": mb.get(n, 0.0), "change": mb.get(n, 0.0) - ma.get(n, 0.0)}
                for n in sorted(set(ma) | set(mb))]

    act_a = {(r["scope"], r["name"]): r["action"] for r in ra["recommendations"]}
    act_b = {(r["scope"], r["name"]): r["action"] for r in rb["recommendations"]}
    actions = [{"scope": s, "name": n, "a": act_a.get((s, n)), "b": act_b.get((s, n))}
               for s, n in sorted(set(act_a) | set(act_b))]
    return {
        "a": {"id": a, "run": ra["run"], "total_value": ra["portfolio"]["total_value"]},
        "b": {"id": b, "run": rb["run"], "total_value": rb["portfolio"]["total_value"]},
        "value_change": rb["portfolio"]["total_value"] - ra["portfolio"]["total_value"],
        "assets": diff(ra["assets"], rb["assets"], "asset_class", "pct"),
        "sectors": diff(ra["sectors"], rb["sectors"], "sector", "pct"),
        "actions": actions,
        "caveat": ("Value changes include price moves AND any deposits, withdrawals or dividends. "
                   "They are not an investment return."),
    }
