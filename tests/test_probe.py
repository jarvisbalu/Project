"""The keys-only lookup probe: what it sends, what it reports, and what it must never reveal."""
import sqlite3

import pytest

from app.mcp_hub import hub
from app.services.probe import PROBE_TOOLS, build_probe_args, field_paths, flag_paths
from tests.test_brokers import client, login, mock_mcp_url  # noqa: F401  (fixtures)


# ---------- argument builder (uses only the tool's own schema) ----------
def test_array_of_keys_gets_up_to_three_identifiers():
    schema = {"properties": {"keys": {"type": "array", "items": {"type": "string"}}}, "required": ["keys"]}
    assert build_probe_args(schema, ["A", "B", "C", "D"]) == ({"keys": ["A", "B", "C"]}, "")


def test_single_string_identifier_and_anyof_types():
    assert build_probe_args({"properties": {"scheme_code": {"type": "string"}}, "required": ["scheme_code"]}, ["X", "Y"])[0] == {"scheme_code": "X"}
    anyof = {"properties": {"symbol": {"anyOf": [{"type": "string"}, {"type": "null"}]}}, "required": ["symbol"]}
    assert build_probe_args(anyof, ["X"])[0] == {"symbol": "X"}


def test_required_value_it_cannot_fill_is_never_guessed():
    schema = {"properties": {"key": {"type": "string"}, "period": {"enum": ["1D", "1M"]}}, "required": ["key", "period"]}
    args, why = build_probe_args(schema, ["X"])
    assert args is None and "period" in why and "1D|1M" in why
    args, why = build_probe_args({"properties": {"limit": {"type": "integer"}}, "required": ["limit"]}, ["X"])
    assert args is None and "limit" in why


def test_optional_identifier_parameter_is_used_when_nothing_is_required():
    assert build_probe_args({"properties": {"isin": {"type": "string"}}}, ["X"])[0] == {"isin": "X"}
    assert build_probe_args({"properties": {}}, ["X"])[0] is None


# ---------- field names, never values ----------
def test_field_paths_and_flags_report_names_only():
    values = [{"result": [{"sector": "SECRET", "isin": "INE0SECRET", "nse_symbol": "S", "exchange": "NSE", "price": 4242.5,
                           "meta": {"category": "C"}}]}, '{"extra": {"deep": 1}}']
    paths = field_paths(values)
    assert "result[].sector" in paths and "result[].meta.category" in paths and "extra.deep" in paths
    assert not any("SECRET" in p or "4242" in p for p in paths)
    f = flag_paths(paths)
    assert f["sector / industry"] == ["result[].sector"] and f["ISIN"] == ["result[].isin"]
    assert f["ticker / symbol"] == ["result[].nse_symbol"] and f["exchange"] == ["result[].exchange"]
    assert f["category"] == ["result[].meta.category"]


# ---------- end to end against the local mock MCP server ----------
def _connected(client, mock_mcp_url, categories):
    login(client)
    cid = client.post("/api/brokers", json={"provider": "custom", "url": mock_mcp_url, "label": "Probe target"}).json()["id"]
    assert client.post(f"/api/brokers/{cid}/connect").json()["status"] == "connected"
    assert client.post(f"/api/brokers/{cid}/sync").status_code == 200
    return cid


def test_probe_reports_field_names_and_flags_without_any_values(client, mock_mcp_url, tmp_path):
    cid = _connected(client, mock_mcp_url, None)
    db = sqlite3.connect(tmp_path / "t.db")
    db.execute("UPDATE broker_holdings SET category='STOCK' WHERE connection_id=?", (cid,))
    db.execute("UPDATE broker_holdings SET category='MF' WHERE connection_id=? AND symbol='NIFTYBEES'", (cid,))
    db.commit()
    symbols = {r[0] for r in db.execute("SELECT symbol FROM broker_holdings WHERE connection_id=?", (cid,))}

    calls = []
    real = hub.call_tool

    def spy(connection_id, name, arguments=None):
        calls.append((name, arguments))
        return real(connection_id, name, arguments)
    hub.call_tool = spy
    try:
        out = client.post(f"/api/brokers/{cid}/probe")
    finally:
        hub.call_tool = real
    assert out.status_code == 200
    body = out.json()
    by = {r["tool"]: r for r in body["results"]}

    stocks, mf = by["get_indian_stocks_details"], by["get_mf_funds_details"]
    assert stocks["sent"]["parameters"] == ["keys"] and stocks["sent"]["identifiers_sent"] == 3
    assert {"result[].sector", "result[].isin", "result[].symbol", "result[].exchange"} <= set(stocks["fields"])
    assert set(stocks["contains"]) == {"sector / industry", "ISIN", "ticker / symbol", "exchange", "category"} - {"category"}
    assert mf["sent"]["parameters"] == ["scheme_code"] and "category" in mf["contains"] and "ISIN" not in mf["contains"]

    # values from the server never reach the report
    text = body["report"]
    for secret in ("SECRET-SECTOR-VALUE", "SECRET-CATEGORY-VALUE", "123456.789", "98765.4321", "INE000000000", "Mock Company"):
        assert secret not in text
    assert "Field names:" in text and "ISIN: result[].isin" in text and "category: NOT returned" in text

    # only the two probe tools were called, and only public identifiers (cached symbols) were sent
    assert {n for n, _ in calls} <= set(PROBE_TOOLS) and len(calls) == 2
    sent = [v for _, a in calls for v in (a.values() if a else [])]
    flat = [x for v in sent for x in (v if isinstance(v, list) else [v])]
    assert flat and all(isinstance(x, str) and x in symbols for x in flat)
    client.post(f"/api/brokers/{cid}/disconnect")


def test_probe_also_tries_plain_tickers_from_another_connection(client, mock_mcp_url, tmp_path):
    cid = _connected(client, mock_mcp_url, None)
    db = sqlite3.connect(tmp_path / "t.db")
    db.execute("UPDATE broker_holdings SET category='STOCK' WHERE connection_id=?", (cid,))
    db.commit()
    other = client.post("/api/brokers", json={"provider": "mock"}).json()["id"]          # its rows are plain NSE tickers
    client.post(f"/api/brokers/{other}/connect")
    client.post(f"/api/brokers/{other}/sync")
    other_syms = {r[0] for r in db.execute("SELECT symbol FROM broker_holdings WHERE connection_id=?", (other,))}
    calls = []
    real = hub.call_tool
    hub.call_tool = lambda c, n, a=None: calls.append((n, a)) or real(c, n, a)
    try:
        body = client.post(f"/api/brokers/{cid}/probe").json()
    finally:
        hub.call_tool = real
    t = {r["tool"]: r for r in body["results"]}["get_indian_stocks_details"]["ticker_probe"]
    assert t["sent"]["identifiers_sent"] == 2 and "result[].sector" in t["fields"]
    ticker_call = [a for n, a in calls if n == "get_indian_stocks_details"][1]
    assert len(ticker_call["keys"]) == 2 and set(ticker_call["keys"]) <= other_syms           # tickers only, nothing else
    assert "plain exchange tickers" in body["report"] and "SECRET-SECTOR-VALUE" not in body["report"]
    client.post(f"/api/brokers/{cid}/disconnect")


def test_probe_sends_nothing_when_there_is_no_matching_holding(client, mock_mcp_url):
    cid = _connected(client, mock_mcp_url, None)            # mock rows carry no asset_type, so nothing qualifies
    calls = []
    real = hub.call_tool
    hub.call_tool = lambda *a, **k: calls.append(a) or real(*a, **k)
    try:
        body = client.post(f"/api/brokers/{cid}/probe").json()
    finally:
        hub.call_tool = real
    assert calls == []
    assert all("No synced holding of the matching type" in r["note"] for r in body["results"])
    client.post(f"/api/brokers/{cid}/disconnect")


def test_probe_needs_a_live_connection_and_reports_missing_tools(client):
    login(client)
    cid = client.post("/api/brokers", json={"provider": "mock"}).json()["id"]
    assert client.post(f"/api/brokers/{cid}/probe").status_code == 400                 # not connected
    client.post(f"/api/brokers/{cid}/connect")
    body = client.post(f"/api/brokers/{cid}/probe").json()                             # built-in mock has no such tools
    assert all(not r["offered"] for r in body["results"]) and "does not offer" in body["report"]
