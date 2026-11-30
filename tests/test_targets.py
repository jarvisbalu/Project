"""Editable per-user asset-class targets: validation, effect on the next analysis only, reset, history, isolation."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.db import DEMO_EMAIL, DEMO_PASSWORD, connect, init_db
from app.main import create_app
from app.services import targets as tg
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
DEFAULTS = {"Equity": {"min": 40, "max": 50}, "Gold": {"min": 10, "max": 15}, "Debt/FD": {"min": 18, "max": 25}}


@pytest.fixture()
def client(tmp_path):
    app = create_app(db_path=tmp_path / "t.db", data_dir=DATA, holdings_path=DATA / "sample_holdings.csv")
    c = TestClient(app)
    c.post("/api/auth/login", json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD})
    return c


def row(snap, name):
    return next(r for r in snap["targets"] if r["asset_class"] == name)


def test_defaults_are_listed_and_not_custom(client):
    t = client.get("/api/targets").json()
    eq = row(t, "Equity")
    assert (eq["min"], eq["max"], eq["custom"]) == (40, 50, False) and eq["default_min"] == 40


def test_edit_changes_the_next_analysis_only(client):
    first = client.post("/api/analysis/run").json()["analysis_id"]
    old_text = {r["name"]: r["target_text"] for r in client.get(f"/api/analysis/{first}").json()["recommendations"]}["Equity"]
    assert old_text == "40–50%"
    r = client.put("/api/targets", json={"asset_class": "Equity", "min": 10, "max": 20})
    assert r.status_code == 200 and row(r.json(), "Equity")["custom"] is True
    second = client.post("/api/analysis/run").json()["analysis_id"]
    new = {x["name"]: x["target_text"] for x in client.get(f"/api/analysis/{second}").json()["recommendations"]}
    assert new["Equity"] == "10–20%" and new["Gold"] == "10–15%"                         # only the edited class changed
    again = {x["name"]: x["target_text"] for x in client.get(f"/api/analysis/{first}").json()["recommendations"]}
    assert again["Equity"] == "40–50%"                                                   # the saved report is untouched


@pytest.mark.parametrize("lo,hi", [(30, 20), (-1, 10), (10, 101), (None, 5), ("a", 5)])
def test_invalid_ranges_are_rejected(client, lo, hi):
    r = client.put("/api/targets", json={"asset_class": "Equity", "min": lo, "max": hi})
    assert r.status_code in (400, 422)
    assert row(client.get("/api/targets").json(), "Equity")["custom"] is False          # nothing was saved


def test_unknown_class_and_unclassified_are_rejected(client):
    assert client.put("/api/targets", json={"asset_class": "Bitcoin", "min": 1, "max": 2}).status_code == 400
    assert client.put("/api/targets", json={"asset_class": "Unclassified", "min": 1, "max": 2}).status_code == 400


def test_minimums_that_add_up_past_100_are_rejected(client):
    # default minimums: Equity 40 + Mutual Funds 8 + Gold 10 + Silver 2 + Debt/FD 18 + Global Equity 3 = 81
    assert client.put("/api/targets", json={"asset_class": "Equity", "min": 70, "max": 80}).status_code == 400   # 111
    assert client.put("/api/targets", json={"asset_class": "Equity", "min": 55, "max": 80}).status_code == 200   # 96
    r = client.put("/api/targets", json={"asset_class": "Gold", "min": 20, "max": 30})                           # 106
    assert r.status_code == 400 and "100%" in r.json()["detail"]


def test_reset_restores_the_default_and_history_records_every_change(client):
    client.put("/api/targets", json={"asset_class": "Gold", "min": 12, "max": 18})
    client.put("/api/targets", json={"asset_class": "Gold", "min": 14, "max": 16})
    assert row(client.post("/api/targets/reset", json={"asset_class": "Gold"}).json(), "Gold")["custom"] is False
    assert client.post("/api/targets/reset", json={"asset_class": "Gold"}).status_code == 400   # already default
    h = client.get("/api/targets/history").json()                                              # newest first
    assert [(x["action"], x["old_min"], x["old_max"], x["new_min"], x["new_max"]) for x in h] == [
        ("reset", 14, 16, 10, 15), ("set", 12, 18, 14, 16), ("set", 10, 15, 12, 18)]


def test_targets_are_per_user_and_need_login(client):
    client.put("/api/targets", json={"asset_class": "Equity", "min": 10, "max": 20})
    other = TestClient(client.app)
    assert other.get("/api/targets").status_code == 401
    other.post("/api/auth/register", json={"email": "o@t.co", "password": "longenough1"})
    assert row(other.get("/api/targets").json(), "Equity")["custom"] is False
    assert other.post("/api/analysis/run").status_code == 200
    r = other.get(f"/api/analysis/{other.get('/api/analysis').json()[0]['analysis_id']}").json()
    assert {x["name"]: x["target_text"] for x in r["recommendations"]}["Equity"] == "40–50%"


def test_a_class_with_no_default_can_get_a_target_once_it_has_appeared(tmp_path):
    db = tmp_path / "u.db"
    init_db(db)
    conn = connect(db)
    with pytest.raises(ValueError):
        tg.set_target(conn, 1, "ETF", 1, 5, DEFAULTS)                                      # never seen: rejected
    conn.execute("INSERT INTO analysis_runs(user_id, executed_at, market_data_as_of, status, holdings_source,"
                 " reference_data_label, is_demo) VALUES (1,'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z','Completed','x','x',0)")
    conn.execute("INSERT INTO asset_snapshots(analysis_id,asset_class,value,pct) VALUES (1,'ETF',10,10)")
    conn.commit()
    snap = tg.set_target(conn, 1, "ETF", 1, 5, DEFAULTS)
    assert row(snap, "ETF") == {"asset_class": "ETF", "min": 1, "max": 5, "default_min": None, "default_max": None, "custom": True}
