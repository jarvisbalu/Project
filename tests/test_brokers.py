"""Auth, user isolation, MCP read-only policy, and the full connect -> sync -> analyse flow
against a real local MCP server (scripts/mock_broker_mcp.py, started as a subprocess)."""
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import DEMO_EMAIL, DEMO_PASSWORD
from app.main import create_app
from app.mcp_hub import HubError, hub
from app.mcp_policy import classify_tool, parse_holdings

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def mock_mcp_url():
    port = _free_port()
    p = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "mock_broker_mcp.py"), str(port)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            break
        except OSError:
            time.sleep(0.2)
    yield f"http://127.0.0.1:{port}/mcp"
    p.terminate()


@pytest.fixture()
def client(tmp_path):
    app = create_app(db_path=tmp_path / "t.db", data_dir=DATA, holdings_path=DATA / "sample_holdings.csv")
    return TestClient(app)


def login(c, email=DEMO_EMAIL, pw=DEMO_PASSWORD):
    return c.post("/api/auth/login", json={"email": email, "password": pw})


# ---------- auth ----------
def test_requires_login(client):
    assert client.get("/api/dashboard").status_code == 401
    assert client.get("/api/brokers").status_code == 401


def test_register_login_logout(client):
    r = client.post("/api/auth/register", json={"email": "a@b.co", "password": "longenough1"})
    assert r.status_code == 200 and client.get("/api/auth/me").json()["email"] == "a@b.co"
    client.post("/api/auth/logout")
    assert client.get("/api/auth/me").status_code == 401
    assert login(client, "a@b.co", "longenough1").status_code == 200
    assert login(client, "a@b.co", "wrong-pass").status_code == 401


def test_weak_password_and_duplicate_rejected(client):
    assert client.post("/api/auth/register", json={"email": "x@y.co", "password": "short"}).status_code == 400
    client.post("/api/auth/register", json={"email": "x@y.co", "password": "longenough1"})
    assert client.post("/api/auth/register", json={"email": "x@y.co", "password": "longenough1"}).status_code == 400


def test_login_throttled_after_repeated_failures(client):
    for _ in range(5):
        client.post("/api/auth/login", json={"email": DEMO_EMAIL, "password": "nope"})
    assert login(client).status_code == 429


def test_users_cannot_see_each_others_data(client):
    login(client)
    aid = client.post("/api/analysis/run").json()["analysis_id"]
    cid = client.post("/api/brokers", json={"provider": "mock"}).json()["id"]
    other = TestClient(client.app)
    other.post("/api/auth/register", json={"email": "o@t.co", "password": "longenough1"})
    assert other.get(f"/api/analysis/{aid}").status_code == 404
    assert other.get("/api/dashboard").json()["empty"] is True
    assert other.post(f"/api/brokers/{cid}/connect").status_code == 404
    assert other.get("/api/brokers").json()["connections"] == []


# ---------- policy ----------
@pytest.mark.parametrize("name,allowed", [
    ("get_holdings", True), ("get_profile", True), ("list_positions", True), ("login", True),
    ("place_order", False), ("modify_order", False), ("cancel_order", False), ("placeOrder", False),
    ("sell_holdings", False), ("create_gtt", False), ("delete_alert", False), ("do_something", False),
])
def test_tool_policy_fails_closed(name, allowed):
    assert classify_tool(name)["allowed"] is allowed


def test_required_enum_argument_is_filled_from_the_tool_schema():
    from app.mcp_policy import argument_sets
    tool = {"name": "networth_holdings", "description": "",
            "input_schema": {"properties": {"asset_type": {"enum": ["IND_STOCK", "MF"]}}, "required": ["asset_type"]}}
    assert argument_sets(tool) == [{"asset_type": "IND_STOCK"}, {"asset_type": "MF"}]
    assert argument_sets({"name": "get_holdings", "input_schema": {}}) == [{}]
    with pytest.raises(ValueError, match="asset_type"):
        argument_sets({"name": "x", "input_schema": {"properties": {"asset_type": {"type": "string"}}, "required": ["asset_type"]}})


@pytest.mark.parametrize("payload", [
    {"result": {"holdings": [{"symbol": "A", "quantity": 2, "avg_price": 10, "last_price": 12}]}},
    {"result": '[{"symbol": "A", "quantity": 2, "avg_price": 10, "last_price": 12}]'},
    {"result": [{"symbol": "A", "quantity": 2, "avg_price": 10, "last_price": 12}]},
    {"data": {"stocks": [{"symbol": "A", "quantity": 2, "avg_price": 10, "last_price": 12}]}},
])
def test_parse_holdings_unwraps_nested_results(payload):
    class R:
        structured_content = payload
        content = []
    rows, warns = parse_holdings(R())
    assert rows == [{"symbol": "A", "quantity": 2.0, "avg_price": 10.0, "last_price": 12.0}] and not warns


def test_totals_only_rows_derive_per_unit_prices():
    class R:
        structured_content = {"result": [{"investment": "Infosys Ltd", "investment_code": "INFY", "total_units": 10,
                                          "invested_amount": 1000, "market_value": 1500, "asset_type": "IND_STOCK"}]}
        content = []
    rows, warns = parse_holdings(R())
    assert rows == [{"symbol": "INFY", "quantity": 10.0, "avg_price": 100.0, "last_price": 150.0,
                     "name": "Infosys Ltd", "category": "IND_STOCK"}] and not warns


def test_raw_field_names_report_names_never_values():
    from app.mcp_policy import raw_field_names

    class R:
        structured_content = {"result": [{"symbol": "A", "quantity": 777, "isin": "INE000A01010"},
                                         {"symbol": "B", "exchange": "NSE"}]}
        content = []
    names = raw_field_names(R())
    assert names == ["exchange", "isin", "quantity", "symbol"] and "777" not in str(names) and "INE000A01010" not in str(names)


def test_sync_records_the_field_names_the_server_returned(client):
    login(client)
    cid = client.post("/api/brokers", json={"provider": "mock"}).json()["id"]
    client.post(f"/api/brokers/{cid}/connect")
    assert client.post(f"/api/brokers/{cid}/sync").json()["fields_seen"] == []     # built-in mock has no raw rows


def test_empty_wrapper_means_no_holdings_not_a_bad_row():
    class R:
        structured_content = {"asset_summary": {}, "holdings": [], "source_status": {}}
        content = []
    rows, warns = parse_holdings(R())
    assert rows == [] and not any("Skipped" in w for w in warns)


def test_classification_uses_name_then_broker_us_label_and_reports_names():
    from app.engine.classification import classify
    from app.models import Holding, Instrument
    master = {"INFY": Instrument("INFY", "Infosys", "Equity", "Information Technology", True)}
    held = [Holding("INDS1", 1, 1, 1, "Infosys Ltd", "IND_STOCK"),     # name match
            Holding("NVDA", 1, 1, 1, "NVIDIA Corp", "US_STOCK"),       # broker says US stock
            Holding("INDS2", 1, 1, 1, "Mystery Co", "IND_STOCK")]      # unknown: reported with name
    out, unknown = classify(held, master)
    assert [(c.asset_class, c.sector) for c in out] == [("Equity", "Information Technology"), ("Global Equity", ""),
                                                         ("Unclassified", "")]
    assert unknown == ["INDS2 (Mystery Co)"]


def test_unparseable_response_reports_structure_not_values():
    class R:
        structured_content = {"result": {"note": "SECRET-VALUE"}}
        content = []
    rows, warns = parse_holdings(R())
    assert rows == [] and "note" in " ".join(warns) and "SECRET-VALUE" not in " ".join(warns)


def test_single_portfolio_tool_is_called_only_with_its_holdings_choice():
    from app.mcp_policy import argument_sets, classify_tools, describe_tools, holdings_tools
    tools = classify_tools([("portfolio", ""), ("orders", ""), ("market", "")])
    tools[0]["input_schema"] = {"properties": {"action": {"enum": ["holdings", "positions", "margins"]},
                                               "limit": {"type": "integer"}}, "required": ["action"]}
    assert holdings_tools(tools) == ["portfolio"]
    assert argument_sets(tools[0]) == [{"action": "holdings"}]         # never positions / margins
    assert "portfolio[on](action: holdings|positions|margins; limit)" in describe_tools(tools)
    assert "orders[blocked]" in describe_tools(tools)


def test_family_holdings_are_never_synced_and_networth_tools_are_read_only():
    from app.mcp_policy import classify_tools, holdings_tools
    tools = classify_tools([("networth_holdings", ""), ("get_family_asset_holdings", ""), ("networth_snapshot", ""),
                            ("networth_allocation_breakdown", ""), ("indian_stocks_sips", "")])
    assert holdings_tools(tools) == ["networth_holdings"]
    assert {t["name"]: t["allowed"] for t in tools} == {
        "networth_holdings": True, "get_family_asset_holdings": True, "networth_snapshot": True,
        "networth_allocation_breakdown": True, "indian_stocks_sips": False}


class _Block:
    def __init__(self, t):
        self.text = t


class _Result:  # shaped like an MCP CallToolResult
    structured_content = None
    content = [_Block('{"tradingsymbol":"A","quantity":2,"average_price":10,"last_price":12,"t1_quantity":1}'),
               _Block('{"tradingsymbol":"B","quantity":2}'),
               _Block('{"tradingsymbol":"C","quantity":0,"average_price":1,"last_price":1}')]


def test_parse_holdings_skips_bad_rows_without_guessing():
    rows, warns = parse_holdings(_Result())
    assert rows == [{"symbol": "A", "quantity": 3.0, "avg_price": 10.0, "last_price": 12.0}]
    assert len(warns) == 1 and "B" in warns[0]


# ---------- end to end ----------
def test_mock_builtin_flow_and_analysis_uses_it(client):
    login(client)
    client.post("/api/analysis/run")                                           # first run uses the sample CSV
    cid = client.post("/api/brokers", json={"provider": "mock"}).json()["id"]
    assert client.post(f"/api/brokers/{cid}/sync").status_code == 400          # must connect first
    assert client.post(f"/api/brokers/{cid}/connect").json()["status"] == "connected"
    s = client.post(f"/api/brokers/{cid}/sync").json()
    assert s["holdings_count"] == 12 and s["is_active"]
    aid = client.post("/api/analysis/run").json()["analysis_id"]
    rep = client.get(f"/api/analysis/{aid}").json()
    assert "Mock brokerage" in rep["run"]["holdings_source"]
    assert not any("Unmapped" in w for w in rep["run"]["warnings"])           # NSE tickers all classified
    # Tata Steel -> Materials has no valuation history in the demo data: must be flagged, not hidden
    assert rep["run"]["status"] == "Partial"
    assert any("no valuation history" in w for w in rep["run"]["warnings"])
    assert {a["asset_class"] for a in rep["assets"]} >= {"Equity", "Gold", "Silver", "Mutual Funds"}
    dash = client.get("/api/dashboard").json()                                  # CSV -> broker: not comparable
    assert dash["source_changed"] is True and dash["value_change_pct"] is None
    d = client.post(f"/api/brokers/{cid}/disconnect").json()
    assert d["status"] == "disconnected" and not d["is_active"]


def test_real_mcp_flow_blocks_order_tools(client, mock_mcp_url):
    login(client)
    c = client.post("/api/brokers", json={"provider": "custom", "url": mock_mcp_url, "label": "Local mock MCP"}).json()
    r = client.post(f"/api/brokers/{c['id']}/connect").json()
    assert r["status"] == "connected", r
    tools = {t["name"]: t for t in r["tools"]}
    assert tools["get_holdings"]["allowed"] and not tools["place_order"]["allowed"]
    s = client.post(f"/api/brokers/{c['id']}/sync")
    assert s.status_code == 200 and s.json()["holdings_count"] == 12
    assert "tradingsymbol" in s.json()["fields_seen"] and "quantity" in s.json()["fields_seen"]   # names only, no values
    with pytest.raises(HubError):
        hub.call_tool(c["id"], "place_order", {"tradingsymbol": "X", "quantity": 1, "transaction_type": "BUY"})
    client.post(f"/api/brokers/{c['id']}/disconnect")


def test_two_brokers_are_combined_and_can_be_excluded(client, mock_mcp_url):
    login(client)
    a = client.post("/api/brokers", json={"provider": "custom", "url": mock_mcp_url, "label": "First broker"}).json()["id"]
    b = client.post("/api/brokers", json={"provider": "custom", "url": mock_mcp_url, "label": "Second broker"}).json()["id"]
    for cid in (a, b):
        assert client.post(f"/api/brokers/{cid}/connect").json()["status"] == "connected"
        assert client.post(f"/api/brokers/{cid}/sync").status_code == 200
    conns = {c["id"]: c for c in client.get("/api/brokers").json()["connections"]}
    assert conns[a]["is_active"] and conns[b]["is_active"]                 # syncing the 2nd did not switch off the 1st
    rep = client.get(f"/api/analysis/{client.post('/api/analysis/run').json()['analysis_id']}").json()
    assert "First broker" in rep["run"]["holdings_source"] and "Second broker" in rep["run"]["holdings_source"]
    lines = {h["symbol"]: h for h in rep["holdings"]}
    from app.adapters.mock_broker import MOCK_HOLDINGS
    one = next(q for s, q, _, _ in MOCK_HOLDINGS if s == "INFY")
    assert len(lines) == 12 and lines["INFY"]["quantity"] == 2 * one        # same symbol at both brokers is merged
    assert any("Combined from" in w for w in rep["run"]["warnings"])
    # excluding one source leaves the other
    assert client.post(f"/api/brokers/{b}/include", json={"include": False}).json()["is_active"] is False
    rep2 = client.get(f"/api/analysis/{client.post('/api/analysis/run').json()['analysis_id']}").json()
    assert "Second broker" not in rep2["run"]["holdings_source"]
    assert {h["symbol"]: h for h in rep2["holdings"]}["INFY"]["quantity"] == one
    c3 = client.post("/api/brokers", json={"provider": "custom", "url": mock_mcp_url}).json()["id"]
    assert client.post(f"/api/brokers/{c3}/include", json={"include": True}).status_code == 400   # never synced


# ---------- mock connections are demo-only ----------
def test_mock_connections_never_join_a_real_analysis(client, mock_mcp_url, tmp_path):
    login(client)
    mock = client.post("/api/brokers", json={"provider": "mock"}).json()["id"]
    client.post(f"/api/brokers/{mock}/connect")
    assert client.post(f"/api/brokers/{mock}/sync").json()["is_active"] is True        # alone = demo mode, allowed
    assert "Mock brokerage" in client.get(f"/api/analysis/{client.post('/api/analysis/run').json()['analysis_id']}").json()["run"]["holdings_source"]
    real = client.post("/api/brokers", json={"provider": "custom", "url": mock_mcp_url, "label": "Real one"}).json()["id"]
    client.post(f"/api/brokers/{real}/connect")
    assert client.post(f"/api/brokers/{real}/sync").status_code == 200
    conns = {c["id"]: c for c in client.get("/api/brokers").json()["connections"]}
    assert conns[mock]["is_active"] is False and conns[mock]["is_mock"] and conns[real]["is_active"]   # switched off by the sync
    assert client.post(f"/api/brokers/{mock}/include", json={"include": True}).status_code == 400       # and cannot come back
    src = client.get(f"/api/analysis/{client.post('/api/analysis/run').json()['analysis_id']}").json()["run"]["holdings_source"]
    assert "Mock brokerage" not in src and "Real one" in src
    # stored data that breaks the rule is repaired the next time the page loads
    db = sqlite3.connect(tmp_path / "t.db")
    db.execute("UPDATE broker_connections SET is_active=1 WHERE connection_id=?", (mock,))
    db.commit()
    assert {c["id"]: c for c in client.get("/api/brokers").json()["connections"]}[mock]["is_active"] is False
    # with the real broker excluded, demo mode is available again
    client.post(f"/api/brokers/{real}/include", json={"include": False})
    assert client.post(f"/api/brokers/{mock}/include", json={"include": True}).json()["is_active"] is True


# ---------- duplicate rule: aggregator rows held at another included broker ----------
def _insert(db, cid, rows):
    for symbol, qty, name, via in rows:
        db.execute("INSERT INTO broker_holdings(connection_id,user_id,symbol,quantity,avg_price,last_price,synced_at,name,category,via)"
                   " VALUES (?,?,?,?,?,?,?,?,?,?)", (cid, 1, symbol, qty, 100, 110, "2026-01-01T00:00:00Z", name, "", via))
    db.execute("UPDATE broker_connections SET is_active=1, last_sync_at='2026-01-01T00:00:00Z' WHERE connection_id=?", (cid,))
    db.commit()


@pytest.fixture()
def two_brokers(client, tmp_path):
    login(client)
    ind = client.post("/api/brokers", json={"provider": "indmoney"}).json()["id"]
    zer = client.post("/api/brokers", json={"provider": "zerodha_kite"}).json()["id"]
    db = sqlite3.connect(tmp_path / "t.db")
    _insert(db, zer, [("INFY", 10, "", ""), ("TCS", 5, "", ""), ("HDFCBANK", 3, "", "")])
    _insert(db, ind, [
        ("INFY", 10, "Infosys Ltd", "Zerodha"),           # same symbol, same quantity      -> dropped
        ("TCS", 7, "Tata Consultancy", "Zerodha"),        # same symbol, DIFFERENT quantity -> dropped, warned, Zerodha's 5 used
        ("INDS7", 3, "HDFC Bank Ltd", "Zerodha"),         # no symbol match; name = master name of HDFCBANK -> dropped
        ("INDS99", 4, "Mystery Co", "Zerodha"),           # held at Zerodha but not in Zerodha's data -> KEPT + warning
        ("AAPL", 2, "Apple Inc", "Alpaca"),               # held only through INDmoney -> kept
        ("INDS8", 6, "Other Co", "Aionion Capital Market"),   # held only through INDmoney -> kept
    ])
    return client, ind, zer


def _run(client):
    return client.get(f"/api/analysis/{client.post('/api/analysis/run').json()['analysis_id']}").json()


def test_duplicate_rule_drops_only_what_it_can_match_and_warns_about_the_rest(two_brokers):
    client, ind, zer = two_brokers
    rep = _run(client)
    q = {h["symbol"]: h["quantity"] for h in rep["holdings"]}
    assert q["INFY"] == 10 and q["TCS"] == 5 and q["HDFCBANK"] == 3          # counted once, from Zerodha
    assert "INDS7" not in q and q["INDS99"] == 4                              # name-matched dropped; unmatched kept
    assert q["AAPL"] == 2 and q["INDS8"] == 6                                 # Alpaca / Aionion stay
    warns = " | ".join(rep["run"]["warnings"])
    assert rep["run"]["status"] == "Partial"
    assert "1 holding(s) held at Zerodha (Kite MCP) could not be matched" in warns          # INDS99
    assert "TCS: Quantity differs" in warns and "Zerodha (Kite MCP)'s number is used" in warns
    assert "skipped 3 holding(s) held at Zerodha" in warns


def test_overlap_report_lists_excluded_rows_reasons_and_counts(two_brokers):
    client, ind, zer = two_brokers
    o = client.get("/api/brokers").json()["overlap"][str(ind)]
    assert o["enabled"] is True and o["counts"] == {"excluded": 3, "unmatched": 1, "quantity_differs": 1}
    assert {e["symbol"] for e in o["excluded"]} == {"INFY", "TCS", "INDS7"}
    by = {e["symbol"]: e for e in o["excluded"]}
    assert by["INDS7"]["match"] == "same company name in the instrument master" and by["INDS7"]["authority_symbol"] == "HDFCBANK"
    assert "which is also included" in by["INFY"]["reason"] and o["unmatched"][0]["symbol"] == "INDS99"
    assert str(zer) not in client.get("/api/brokers").json()["overlap"]      # Zerodha itself has nothing to skip


def test_duplicate_rule_is_reversible_with_one_toggle(two_brokers):
    client, ind, zer = two_brokers
    assert client.post(f"/api/brokers/{ind}/dedupe", json={"enabled": False}).json()["dedupe_held_at"] is False
    rep = _run(client)
    q = {h["symbol"]: h["quantity"] for h in rep["holdings"]}
    assert q["INFY"] == 20 and q["TCS"] == 12 and q["HDFCBANK"] == 3 and q["INDS7"] == 3        # everything counted again
    assert any("duplicate rule is turned off" in w for w in rep["run"]["warnings"]) and rep["run"]["status"] == "Partial"
    assert client.get("/api/brokers").json()["overlap"][str(ind)]["enabled"] is False           # page still shows what it would do
    client.post(f"/api/brokers/{ind}/dedupe", json={"enabled": True})
    assert {h["symbol"]: h["quantity"] for h in _run(client)["holdings"]}["INFY"] == 10


def test_nothing_is_dropped_when_the_authoritative_broker_is_not_included(two_brokers):
    client, ind, zer = two_brokers
    client.post(f"/api/brokers/{zer}/include", json={"include": False})
    rep = _run(client)
    q = {h["symbol"]: h["quantity"] for h in rep["holdings"]}
    assert q["INFY"] == 10 and q["TCS"] == 7 and q["INDS7"] == 3 and q["INDS99"] == 4
    assert not any("could not be matched" in w or "skipped" in w for w in rep["run"]["warnings"])
    assert client.get("/api/brokers").json()["overlap"] == {}


def test_overlap_plan_is_case_insensitive_and_needs_instruments_for_name_matching():
    from app.models import Instrument
    from app.services.overlap import plan
    src = [{"connection_id": 1, "provider": "indmoney", "label": "IND", "dedupe": True},
           {"connection_id": 2, "provider": "zerodha_kite", "label": "ZER", "dedupe": True}]
    rows = {1: [{"id": 1, "symbol": "infy", "name": "", "quantity": 1, "via": "ZERODHA BROKING"},
                {"id": 2, "symbol": "INDS1", "name": "HDFC Bank Ltd", "quantity": 1, "via": "Zerodha"}],
            2: [{"id": 9, "symbol": "INFY", "quantity": 1}, {"id": 10, "symbol": "HDFCBANK", "quantity": 1}]}
    kept, rep = plan(src, rows)                                           # no instrument master: name path unavailable
    assert [r["id"] for r in kept[1]] == [2] and rep["counts"]["unmatched"] == 1
    kept, rep = plan(src, rows, {"HDFCBANK": Instrument("HDFCBANK", "HDFC Bank", "Equity", "Financials", True)})
    assert kept[1] == [] and rep["counts"] == {"excluded": 2, "unmatched": 0, "quantity_differs": 0, "rule_off": 0}


def test_unreachable_server_reports_error_not_crash(client):
    login(client)
    cid = client.post("/api/brokers", json={"provider": "custom", "url": "http://127.0.0.1:9/mcp"}).json()["id"]
    r = client.post(f"/api/brokers/{cid}/connect").json()
    assert r["status"] == "error" and r["detail"]


def test_url_must_be_https_or_localhost(client):
    login(client)
    r = client.post("/api/brokers", json={"provider": "custom", "url": "http://evil.example.com/mcp"})
    assert r.status_code == 400


def test_bearer_token_is_encrypted_and_never_returned(client, tmp_path):
    login(client)
    r = client.post("/api/brokers", json={"provider": "custom", "url": "https://example.com/mcp",
                                          "auth_type": "bearer", "token": "SECRET-TOKEN-123"})
    assert "SECRET-TOKEN-123" not in r.text and r.json()["has_token"] is True
    raw = sqlite3.connect(tmp_path / "t.db").execute("SELECT secret_enc FROM broker_connections").fetchone()[0]
    assert "SECRET-TOKEN-123" not in raw
