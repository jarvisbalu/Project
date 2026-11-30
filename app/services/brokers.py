"""Broker / MCP connection management (READ-ONLY).

A connection is either the built-in mock brokerage or an MCP server reached over HTTP. Sync
pulls holdings through read-only tools only and caches them in `broker_holdings`; analysis
then reads that cache, so a saved report never depends on a live call.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app import security
from app.adapters.base import HoldingsAdapter
from app.adapters.mock_broker import MockBrokerAdapter
from app.mcp_hub import HubError, hub
from app.mcp_policy import argument_sets, describe_tools, holdings_tools, parse_holdings, raw_field_names
from app.models import Holding
from app.services import overlap

MOCK_PROVIDERS = frozenset({"mock", "mock_mcp"})    # fake data: demo mode / tests only, never combined with real brokers

PROVIDERS: dict[str, dict] = {
    "mock": {
        "label": "Mock brokerage (built-in)", "transport": "builtin", "url": None, "auth_type": "none",
        "verified": True,
        "note": "Sample portfolio generated inside the app. Needs no account. Use it to test everything."},
    "mock_mcp": {
        "label": "Mock broker MCP server (local)", "transport": "mcp_http", "url": "http://127.0.0.1:8765/mcp",
        "auth_type": "none", "verified": True,
        "note": "Real MCP protocol against a fake broker. Start it with: python scripts/mock_broker_mcp.py"},
    "zerodha_kite": {
        "label": "Zerodha (Kite MCP)", "transport": "mcp_http", "url": "https://mcp.kite.trade/mcp",
        "auth_type": "oauth", "verified": False,
        "note": "Hosted server published by Zerodha. It now requires OAuth (401 + resource_metadata without a "
                "token), so Connect returns an authorization link to approve. NOT yet verified from this app "
                "with a real account. Order tools exist on that server; this app blocks them."},
    "indmoney": {
        "label": "INDmoney (MCP)", "transport": "mcp_http", "url": "https://mcp.indmoney.com/mcp",
        "auth_type": "oauth", "verified": False,
        "note": "Hosted server published by INDmoney (described as read-only). Uses a browser consent screen. "
                "NOT yet verified from this app with a real account."},
    "custom": {
        "label": "Custom MCP server", "transport": "mcp_http", "url": "", "auth_type": "none", "verified": False,
        "note": "Any MCP server reachable over streamable HTTP. Only read-only tools are enabled."},
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def audit(conn: sqlite3.Connection, user_id: int | None, event: str, detail: str = "") -> None:
    conn.execute("INSERT INTO audit_logs(user_id,event,detail,created_at) VALUES (?,?,?,?)",
                 (user_id, event, detail[:500], _now()))
    conn.commit()


def _validate_url(url: str) -> str:
    url = (url or "").strip()
    if not (url.startswith("https://") or url.startswith("http://127.0.0.1") or url.startswith("http://localhost")):
        raise ValueError("MCP server URL must be https:// (plain http is only allowed for localhost).")
    return url


def _get(conn: sqlite3.Connection, user_id: int, connection_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM broker_connections WHERE connection_id=? AND user_id=?",
                       (connection_id, user_id)).fetchone()
    if row is None:
        raise LookupError("Connection not found")
    return row


def view(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    """What the browser may see. Never includes the stored secret."""
    d = dict(row)
    status, detail, tools, auth_url = d["status"], d["status_detail"], json.loads(d["tools_json"]), None
    if d["transport"] == "mcp_http":
        h = hub.snapshot(d["connection_id"])
        if h is None or h.status == "closed":
            status, detail = "disconnected", detail if d["status"] == "error" else ""
        else:
            live = h.tools or tools
            if h.status == "connected" and h.tools and h.tools != tools:   # keep the tool list after sign-in finishes
                conn.execute("UPDATE broker_connections SET tools_json=? WHERE connection_id=?",
                             (json.dumps(h.tools), d["connection_id"]))
                conn.commit()
            status, detail, tools = h.status, h.detail, live
            auth_url = h.auth_url if h.status == "awaiting_authorization" else None
    n = conn.execute("SELECT COUNT(*) FROM broker_holdings WHERE connection_id=?", (d["connection_id"],)).fetchone()[0]
    prov = PROVIDERS.get(d["provider"], {})
    return {
        "id": d["connection_id"], "provider": d["provider"], "label": d["label"], "transport": d["transport"],
        "url": d["url"], "auth_type": d["auth_type"], "has_token": bool(d["secret_enc"]),
        "status": status, "detail": detail, "tools": tools, "auth_url": auth_url,
        "is_active": bool(d["is_active"]), "last_connected_at": d["last_connected_at"],
        "last_sync_at": d["last_sync_at"], "holdings_count": n, "fields_seen": json.loads(d.get("fields_json") or "[]"),
        "is_mock": d["provider"] in MOCK_PROVIDERS, "dedupe_held_at": bool(d.get("dedupe_held_at", 1)), "verified": prov.get("verified", False),
        "note": prov.get("note", ""),
    }


def list_connections(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    enforce_mock_rule(conn, user_id)      # keeps stored data consistent with the demo-only rule for mock connections
    rows = conn.execute("SELECT * FROM broker_connections WHERE user_id=? ORDER BY connection_id", (user_id,)).fetchall()
    return [view(conn, r) for r in rows]


def create_connection(conn: sqlite3.Connection, user_id: int, provider: str, *, label: str | None = None,
                      url: str | None = None, auth_type: str | None = None, token: str | None = None,
                      key_file: Path) -> dict:
    prov = PROVIDERS.get(provider)
    if prov is None:
        raise ValueError("Unknown provider")
    transport = prov["transport"]
    use_url = None
    if transport == "mcp_http":
        use_url = _validate_url(url or prov["url"])
    auth = auth_type or prov["auth_type"]
    if auth not in ("none", "bearer", "oauth"):
        raise ValueError("auth_type must be none, bearer or oauth")
    if auth == "bearer" and not token:
        raise ValueError("A bearer token is required for bearer auth.")
    secret = security.encrypt(token, key_file) if (auth == "bearer" and token) else None
    cur = conn.execute(
        "INSERT INTO broker_connections(user_id,provider,label,transport,url,auth_type,secret_enc,created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (user_id, provider, (label or prov["label"])[:80], transport, use_url, auth, secret, _now()))
    conn.commit()
    audit(conn, user_id, "connection_created", f"{provider} {use_url or 'builtin'}")
    return view(conn, _get(conn, user_id, cur.lastrowid))


def connect(conn: sqlite3.Connection, user_id: int, connection_id: int, *, redirect_uri: str, key_file: Path) -> dict:
    row = _get(conn, user_id, connection_id)
    if row["transport"] == "builtin":
        conn.execute("UPDATE broker_connections SET status='connected', status_detail='Built-in mock; no network.',"
                     " last_connected_at=? WHERE connection_id=?", (_now(), connection_id))
        conn.commit()
    else:
        secret = security.decrypt(row["secret_enc"], key_file) if row["secret_enc"] else None
        auth_type = row["auth_type"]
        if auth_type == "none" and PROVIDERS.get(row["provider"], {}).get("auth_type") == "oauth":
            auth_type = "oauth"      # connections created before the provider required OAuth
            conn.execute("UPDATE broker_connections SET auth_type='oauth' WHERE connection_id=?", (connection_id,))
        conn.commit()      # release SQLite's write lock: the hub stores its own state in the same database
        h = hub.connect(connection_id, row["url"], auth_type=auth_type, secret=secret, redirect_uri=redirect_uri)
        tools = json.dumps(h.tools)
        conn.execute("UPDATE broker_connections SET status=?, status_detail=?, tools_json=?,"
                     " last_connected_at=COALESCE(?, last_connected_at) WHERE connection_id=?",
                     (h.status, _hint(h.status, h.detail, row["auth_type"]), tools,
                      _now() if h.status == "connected" else None, connection_id))
        conn.commit()
    audit(conn, user_id, "connect", f"conn {connection_id}")
    return view(conn, _get(conn, user_id, connection_id))


def _hint(status: str, detail: str, auth_type: str) -> str:
    if status == "error" and ("401" in detail or "Unauthorized" in detail) and auth_type == "none":
        return detail + " | The server wants authorization: recreate this connection with OAuth or a bearer token."
    return detail


def login_link(conn: sqlite3.Connection, user_id: int, connection_id: int) -> dict:
    """Calls the server's own `login` tool (if it has one) and returns its text, e.g. a sign-in URL."""
    _get(conn, user_id, connection_id)
    try:
        res = hub.call_tool(connection_id, "login", {})
    except HubError as e:
        raise ValueError(str(e)) from e
    text = "\n".join(getattr(b, "text", "") or "" for b in (getattr(res, "content", None) or []))
    return {"message": text.strip()[:1000] or "The server returned no text."}


def disconnect(conn: sqlite3.Connection, user_id: int, connection_id: int) -> dict:
    _get(conn, user_id, connection_id)
    hub.disconnect(connection_id)
    conn.execute("UPDATE broker_connections SET status='disconnected', status_detail='', is_active=0"
                 " WHERE connection_id=?", (connection_id,))
    conn.commit()
    audit(conn, user_id, "disconnect", f"conn {connection_id}")
    return view(conn, _get(conn, user_id, connection_id))


def delete_connection(conn: sqlite3.Connection, user_id: int, connection_id: int) -> None:
    _get(conn, user_id, connection_id)
    hub.disconnect(connection_id)
    conn.execute("DELETE FROM broker_holdings WHERE connection_id=?", (connection_id,))
    conn.execute("DELETE FROM broker_connections WHERE connection_id=?", (connection_id,))
    conn.commit()
    audit(conn, user_id, "connection_deleted", f"conn {connection_id}")


def _result_text(res) -> str:
    return " ".join(getattr(b, "text", "") or "" for b in (getattr(res, "content", None) or []))[:300]


def sync(conn: sqlite3.Connection, user_id: int, connection_id: int) -> dict:
    """Pull holdings (read-only tools only), replace this connection's cache, make it the active source."""
    row = _get(conn, user_id, connection_id)
    warnings: list[str] = []
    field_names: set[str] = set()
    if row["transport"] == "builtin":
        if row["status"] != "connected":
            raise ValueError("Connect first.")
        held = MockBrokerAdapter().fetch_holdings()
        rows = [{"symbol": h.symbol, "quantity": h.quantity, "avg_price": h.avg_price, "last_price": h.last_price} for h in held]
    else:
        v = view(conn, row)
        if v["status"] != "connected":
            raise ValueError("Not connected. Connect first.")
        h = hub.snapshot(connection_id)
        names = holdings_tools(h.tools)
        if not names:
            raise ValueError("This server exposes no read-only holdings tool, so nothing can be synced. "
                             "Tools seen: " + describe_tools(h.tools)[:900])
        rows = []
        tool_by_name = {t["name"]: t for t in h.tools}
        failures: list[str] = []
        for name in names:
            try:
                arg_sets = argument_sets(tool_by_name[name])
            except ValueError as e:
                failures.append(f"{name} {e}")
                continue
            for args in arg_sets:
                label = name + (" " + ", ".join(f"{k}={v}" for k, v in args.items()) if args else "")
                try:
                    res = hub.call_tool(connection_id, name, args)
                except (HubError, Exception) as e:  # noqa: BLE001 - one bad call must not hide the others
                    failures.append(f"{label}: {str(e)[:160]}")
                    continue
                if getattr(res, "is_error", False):
                    msg = _result_text(res)
                    hint = " Use 'Get login link' and sign in at your broker, then sync again." if "login" in msg.lower() else ""
                    failures.append(f"{label} failed: {msg[:160]}{hint}")
                    continue
                part, w = parse_holdings(res)
                field_names.update(raw_field_names(res))
                rows += part
                warnings += [f"[{label}] {x}" for x in w]
        if failures and not rows:
            raise ValueError("; ".join(failures))
        warnings += [f"Not fetched: {f}" for f in failures]
        if not rows:
            raise ValueError("The server returned no usable holdings. " + " ".join(warnings[:2]))
    now = _now()
    with conn:
        conn.execute("DELETE FROM broker_holdings WHERE connection_id=?", (connection_id,))
        conn.executemany(
            "INSERT INTO broker_holdings(connection_id,user_id,symbol,quantity,avg_price,last_price,synced_at,name,category,via)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(connection_id, user_id, r["symbol"], r["quantity"], r["avg_price"], r["last_price"], now,
              r.get("name") or "", r.get("category") or "", r.get("via") or "") for r in rows])
        # Several brokers can be included at once: a synced connection joins the analysis, the others stay as they were.
        is_mock = row["provider"] in MOCK_PROVIDERS
        join_now = 0 if (is_mock and _real_included(conn, user_id)) else 1      # fake data never joins a real analysis
        conn.execute("UPDATE broker_connections SET is_active=?, last_sync_at=?, fields_json=? WHERE connection_id=?",
                     (join_now, now, json.dumps(sorted(field_names)), connection_id))
    if not is_mock:
        enforce_mock_rule(conn, user_id)
    audit(conn, user_id, "sync", f"conn {connection_id}: {len(rows)} holdings")
    out = view(conn, _get(conn, user_id, connection_id))
    out["warnings"] = warnings
    return out


_MOCK_SQL = "provider IN ('mock','mock_mcp')"


def _real_included(conn: sqlite3.Connection, user_id: int) -> list:
    return conn.execute(f"SELECT connection_id FROM broker_connections WHERE user_id=? AND is_active=1 "
                        f"AND last_sync_at IS NOT NULL AND NOT ({_MOCK_SQL})", (user_id,)).fetchall()


def enforce_mock_rule(conn: sqlite3.Connection, user_id: int) -> list[int]:
    """Mock connections hold fake data, so they are demo-only: whenever a real broker is included they are
    switched off. Returns the ids switched off."""
    if not _real_included(conn, user_id):
        return []
    ids = [r[0] for r in conn.execute(f"SELECT connection_id FROM broker_connections WHERE user_id=? AND is_active=1 "
                                      f"AND {_MOCK_SQL}", (user_id,)).fetchall()]
    if ids:
        conn.execute(f"UPDATE broker_connections SET is_active=0 WHERE user_id=? AND {_MOCK_SQL}", (user_id,))
        conn.commit()
        audit(conn, user_id, "mock_excluded", f"mock connections {ids} switched off: a real broker is included")
    return ids


def set_included(conn: sqlite3.Connection, user_id: int, connection_id: int, include: bool) -> dict:
    """Include or exclude a synced connection from the combined analysis."""
    row = _get(conn, user_id, connection_id)
    if include and not row["last_sync_at"]:
        raise ValueError("Sync holdings first; there is nothing to include yet.")
    if include and row["provider"] in MOCK_PROVIDERS and _real_included(conn, user_id):
        raise ValueError("Mock connections hold fake data and are for demo mode only, so they can't be combined with "
                         "real brokers. Exclude the real brokers first if you want demo mode.")
    conn.execute("UPDATE broker_connections SET is_active=? WHERE connection_id=?", (int(include), connection_id))
    conn.commit()
    if include:
        enforce_mock_rule(conn, user_id)
    audit(conn, user_id, "include" if include else "exclude", f"conn {connection_id}")
    return view(conn, _get(conn, user_id, connection_id))


def set_dedupe(conn: sqlite3.Connection, user_id: int, connection_id: int, enabled: bool) -> dict:
    """One toggle for the duplicate rule (see app/services/overlap.py). Reversible at any time."""
    _get(conn, user_id, connection_id)
    conn.execute("UPDATE broker_connections SET dedupe_held_at=? WHERE connection_id=?", (int(enabled), connection_id))
    conn.commit()
    audit(conn, user_id, "dedupe_on" if enabled else "dedupe_off", f"conn {connection_id}")
    return view(conn, _get(conn, user_id, connection_id))


_SOURCE_SQL = ("SELECT connection_id,provider,label,last_sync_at,dedupe_held_at FROM broker_connections "
               "WHERE user_id=? AND is_active=1 AND last_sync_at IS NOT NULL ORDER BY connection_id")


def _source_rows(conn: sqlite3.Connection, sources) -> dict[int, list[dict]]:
    return {s["connection_id"]: [dict(r) for r in conn.execute(
        "SELECT id,symbol,quantity,avg_price,last_price,name,category,via FROM broker_holdings "
        "WHERE connection_id=? ORDER BY id", (s["connection_id"],))] for s in sources}


def _plan_sources(sources, dedupe_override: bool | None = None) -> list[dict]:
    return [{"connection_id": s["connection_id"], "provider": s["provider"], "label": s["label"],
             "dedupe": bool(s["dedupe_held_at"]) if dedupe_override is None else dedupe_override} for s in sources]


def overlap_report(conn: sqlite3.Connection, user_id: int, instruments=None) -> dict:
    """What the duplicate rule does (or would do) per connection, for the Broker Connections page."""
    sources = [s for s in conn.execute(_SOURCE_SQL, (user_id,)).fetchall() if s["provider"] not in MOCK_PROVIDERS]
    if len(sources) < 2:
        return {}
    _, rep = overlap.plan(_plan_sources(sources, True), _source_rows(conn, sources), instruments)   # always "as if on"
    enabled = {s["connection_id"]: bool(s["dedupe_held_at"]) for s in sources}
    out: dict[int, dict] = {}
    for key in ("excluded", "unmatched", "quantity_differs"):
        for item in rep[key]:
            e = out.setdefault(item["connection_id"], {"enabled": enabled[item["connection_id"]], "excluded": [],
                                                       "unmatched": [], "quantity_differs": []})
            e[key].append(item)
    for e in out.values():
        e["counts"] = {k: len(e[k]) for k in ("excluded", "unmatched", "quantity_differs")}
    return out


class CombinedHoldingsAdapter(HoldingsAdapter):
    """Merges the cached holdings of every included connection into one portfolio.
    Aggregator rows that duplicate an included broker's own holdings are dropped first (overlap.plan). The same
    symbol held at two brokers then becomes one line (quantities add up, average price is quantity-weighted,
    last price comes from the freshest sync). Reads only the local cache."""

    def __init__(self, conn: sqlite3.Connection, sources: list, instruments=None):
        self._sources = sources
        self.name = "Brokers: " + " + ".join(s["label"] for s in sources)
        self._as_of = min(datetime.strptime(s["last_sync_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                          for s in sources)          # the oldest source limits how current the whole report is
        self._rows = _source_rows(conn, sources)
        self._kept, self.overlap = overlap.plan(_plan_sources(sources), self._rows, instruments)
        self.notes: list[str] = []      # informational (does not change the report status)
        self.alerts: list[str] = []     # data-quality problems (report becomes "Partial")
        self._build_notes()

    def _build_notes(self) -> None:
        notes, alerts, rep = self.notes, self.alerts, self.overlap
        if len(self._sources) > 1:
            notes.append("Combined from " + "; ".join(f"{s['label']} (synced {s['last_sync_at']})" for s in self._sources)
                         + ". Data is as old as the oldest sync.")

        def group(items):
            g: dict[tuple[str, str], int] = {}
            for i in items:
                g[(i["label"], i["authority"])] = g.get((i["label"], i["authority"]), 0) + 1
            return g
        for (src, auth), n in group(rep["excluded"]).items():
            notes.append(f"{src}: skipped {n} holding(s) held at {auth}, which is also included; {auth}'s own data was used.")
        for (src, auth), n in group(rep["unmatched"]).items():
            alerts.append(f"{src}: {n} holding(s) held at {auth} could not be matched to a {auth} holding by symbol, so "
                          "they were kept and may be counted twice.")
        for (src, auth), n in group(rep["rule_off"]).items():
            alerts.append(f"{src}: {n} holding(s) are held at {auth} and counted in both sources, because the duplicate "
                          "rule is turned off.")
        for m in rep["quantity_differs"][:10]:
            alerts.append(f"{m['symbol']}: {m['reason']}")
        if len(rep["quantity_differs"]) > 10:
            alerts.append(f"...and {len(rep['quantity_differs']) - 10} more holdings with differing quantities.")

    def fetch_holdings(self) -> list[Holding]:
        merged: dict[str, dict] = {}
        for s in sorted(self._sources, key=lambda x: x["last_sync_at"]):     # oldest first: freshest price wins
            for r in self._kept[s["connection_id"]]:
                m = merged.get(r["symbol"])
                if m is None:
                    merged[r["symbol"]] = {"q": r["quantity"], "cost": r["quantity"] * r["avg_price"], "last": r["last_price"],
                                           "name": r["name"] or "", "cat": r["category"] or ""}
                else:
                    m["q"] += r["quantity"]
                    m["cost"] += r["quantity"] * r["avg_price"]
                    m["last"] = r["last_price"]
                    m["name"] = m["name"] or r["name"] or ""
                    m["cat"] = m["cat"] or r["category"] or ""
        return [Holding(sym, m["q"], m["cost"] / m["q"] if m["q"] else 0.0, m["last"], m["name"], m["cat"])
                for sym, m in merged.items()]

    def data_as_of(self) -> datetime:
        return self._as_of


def active_adapter(conn: sqlite3.Connection, user_id: int, instruments=None) -> HoldingsAdapter | None:
    rows = conn.execute(_SOURCE_SQL, (user_id,)).fetchall()
    real = [r for r in rows if r["provider"] not in MOCK_PROVIDERS]
    use = real or rows            # mock (fake) sources only ever run on their own: demo mode, never with real brokers
    return CombinedHoldingsAdapter(conn, use, instruments) if use else None
