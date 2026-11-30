"""End-to-end: run an analysis through the API and check the snapshot rules."""
import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import DEMO_EMAIL, DEMO_PASSWORD
from app.main import create_app

DATA = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture()
def client(tmp_path):
    db = tmp_path / "t.db"
    app = create_app(db_path=db, data_dir=DATA, holdings_path=DATA / "sample_holdings.csv")
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD}).status_code == 200
    return c, db


def test_empty_dashboard(client):
    c, _ = client
    assert c.get("/api/dashboard").json()["empty"] is True


def test_run_and_report(client):
    c, _ = client
    r = c.post("/api/analysis/run")
    assert r.status_code == 200
    rep = c.get(f"/api/analysis/{r.json()['analysis_id']}").json()
    assert rep["run"]["status"] in ("Completed", "Partial")
    assert rep["run"]["is_demo"] == 1
    assert rep["portfolio"]["total_value"] == pytest.approx(550000)   # hand-summed from sample CSV
    assert sum(a["pct"] for a in rep["assets"]) == pytest.approx(100)
    assert sum(s["pct"] for s in rep["sectors"]) == pytest.approx(100)
    actions = {(x["scope"], x["name"]): x["action"] for x in rep["recommendations"]}
    assert actions[("asset_class", "Equity")] == "Reduce"
    assert actions[("sector", "Information Technology")] == "Reduce"
    assert actions[("sector", "Financials")] == "Accumulate"
    assert actions[("sector", "Consumer Discretionary")] == "Review"   # cheap but Weak quality


def test_second_run_keeps_first_and_compare_works(client):
    c, _ = client
    a = c.post("/api/analysis/run").json()["analysis_id"]
    b = c.post("/api/analysis/run").json()["analysis_id"]
    assert a != b
    d = c.get("/api/dashboard").json()
    assert d["total_analyses"] == 2 and d["previous"] is not None
    cmp = c.get(f"/api/compare?a={a}&b={b}").json()
    assert cmp["value_change"] == pytest.approx(0)
    assert c.get("/api/compare?a=1&b=999").status_code == 404


def test_snapshots_are_immutable(client):
    c, db = client
    aid = c.post("/api/analysis/run").json()["analysis_id"]
    conn = sqlite3.connect(db)
    for sql in (
        "UPDATE portfolio_snapshots SET total_value = 1",
        "DELETE FROM holdings_snapshots",
        "UPDATE analysis_runs SET status='Failed' WHERE analysis_id=%d" % aid,
        "DELETE FROM analysis_runs",
    ):
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(sql)
    conn.close()


def test_bad_csv_is_a_clean_400(tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("symbol,quantity\nX,1\n")
    app = create_app(db_path=tmp_path / "t.db", data_dir=DATA, holdings_path=bad)
    c = TestClient(app)
    c.post("/api/auth/login", json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD})
    r = c.post("/api/analysis/run")
    assert r.status_code == 400 and "missing column" in r.json()["detail"]


def test_unknown_symbol_is_flagged_not_dropped(tmp_path):
    h = tmp_path / "h.csv"
    shutil.copy(DATA / "sample_holdings.csv", h)
    with open(h, "a") as f:
        f.write("MYSTERY,10,100,100\n")
    c = TestClient(create_app(db_path=tmp_path / "t.db", data_dir=DATA, holdings_path=h))
    c.post("/api/auth/login", json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD})
    rep = c.get(f"/api/analysis/{c.post('/api/analysis/run').json()['analysis_id']}").json()
    assert rep["run"]["status"] == "Partial"
    assert any("MYSTERY" in w for w in rep["run"]["warnings"])
    assert any(a["asset_class"] == "Unclassified" for a in rep["assets"])
