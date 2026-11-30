"""Per-user asset-class target ranges (editable), layered over the defaults in data/config.json.

An edit only affects FUTURE analyses: every saved report keeps the target text it was produced with.
Every change is kept in target_history (what changed, when, old and new range).
"""
from __future__ import annotations

import math
import sqlite3
from datetime import datetime, timezone

UNCLASSIFIED = "Unclassified"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _custom(conn: sqlite3.Connection, user_id: int) -> dict[str, dict]:
    return {r["asset_class"]: {"min": r["min_pct"], "max": r["max_pct"]}
            for r in conn.execute("SELECT asset_class, min_pct, max_pct FROM user_targets WHERE user_id=?", (user_id,))}


def effective(conn: sqlite3.Connection, user_id: int, defaults: dict) -> tuple[dict, set[str]]:
    """(targets in force for this user, names of the classes with a custom range)."""
    custom = _custom(conn, user_id)
    merged = {k: dict(v) for k, v in defaults.items()}
    merged.update(custom)
    return merged, set(custom)


def known_classes(conn: sqlite3.Connection, user_id: int) -> set[str]:
    """Asset classes that appeared in this user's latest saved analysis (so a class with no default can get a target)."""
    row = conn.execute("SELECT analysis_id FROM analysis_runs WHERE user_id=? AND status IN ('Completed','Partial') "
                       "ORDER BY executed_at DESC, analysis_id DESC LIMIT 1", (user_id,)).fetchone()
    if row is None:
        return set()
    return {r["asset_class"] for r in conn.execute("SELECT asset_class FROM asset_snapshots WHERE analysis_id=?",
                                                   (row["analysis_id"],))} - {UNCLASSIFIED}


def snapshot(conn: sqlite3.Connection, user_id: int, defaults: dict) -> dict:
    targets, custom = effective(conn, user_id, defaults)
    names = list(defaults) + sorted(n for n in (set(targets) | known_classes(conn, user_id)) if n not in defaults)
    rows = []
    for n in names:
        t, d = targets.get(n), defaults.get(n)
        rows.append({"asset_class": n, "min": t["min"] if t else None, "max": t["max"] if t else None,
                     "default_min": d["min"] if d else None, "default_max": d["max"] if d else None,
                     "custom": n in custom})
    return {"targets": rows}


def _validate(lo, hi) -> tuple[float, float]:
    for v in (lo, hi):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ValueError("Min and max must be numbers.")
    lo, hi = round(float(lo), 2), round(float(hi), 2)
    if lo < 0 or hi > 100:
        raise ValueError("Targets must be between 0% and 100%.")
    if lo > hi:
        raise ValueError("Min cannot be higher than max.")
    return lo, hi


def set_target(conn: sqlite3.Connection, user_id: int, asset_class: str, lo, hi, defaults: dict) -> dict:
    name = (asset_class or "").strip()
    if name == UNCLASSIFIED or not (name in defaults or name in known_classes(conn, user_id)):
        raise ValueError(f"'{name}' is not one of your asset classes.")
    lo, hi = _validate(lo, hi)
    targets, _ = effective(conn, user_id, defaults)
    old = targets.get(name)
    targets[name] = {"min": lo, "max": hi}
    if sum(t["min"] for t in targets.values()) > 100 + 1e-9:
        raise ValueError("The minimums of all classes would add up to more than 100%, which no portfolio can satisfy.")
    with conn:
        conn.execute("INSERT INTO user_targets(user_id, asset_class, min_pct, max_pct, updated_at) VALUES (?,?,?,?,?) "
                     "ON CONFLICT(user_id, asset_class) DO UPDATE SET min_pct=excluded.min_pct, max_pct=excluded.max_pct, "
                     "updated_at=excluded.updated_at", (user_id, name, lo, hi, _now()))
        conn.execute("INSERT INTO target_history(user_id, asset_class, action, old_min, old_max, new_min, new_max, changed_at) "
                     "VALUES (?,?,?,?,?,?,?,?)", (user_id, name, "set", old["min"] if old else None,
                                                   old["max"] if old else None, lo, hi, _now()))
    return snapshot(conn, user_id, defaults)


def reset_target(conn: sqlite3.Connection, user_id: int, asset_class: str, defaults: dict) -> dict:
    name = (asset_class or "").strip()
    cur = _custom(conn, user_id).get(name)
    if cur is None:
        raise ValueError("That class already uses the default range.")
    d = defaults.get(name)
    with conn:
        conn.execute("DELETE FROM user_targets WHERE user_id=? AND asset_class=?", (user_id, name))
        conn.execute("INSERT INTO target_history(user_id, asset_class, action, old_min, old_max, new_min, new_max, changed_at) "
                     "VALUES (?,?,?,?,?,?,?,?)", (user_id, name, "reset", cur["min"], cur["max"],
                                                   d["min"] if d else None, d["max"] if d else None, _now()))
    return snapshot(conn, user_id, defaults)


def history(conn: sqlite3.Connection, user_id: int, limit: int = 50) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT asset_class, action, old_min, old_max, new_min, new_max, changed_at FROM target_history "
        "WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit))]
