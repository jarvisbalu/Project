"""Keys-only probe of a broker's public reference-lookup tools.

Purpose: find out, BEFORE building a classification lookup, what a tool such as INDmoney's
`get_indian_stocks_details` returns: which field names, and whether a sector/category, ticker or ISIN is
among them. The report contains tool descriptions and parameter names (public documentation) and the NAMES
of returned fields. It never contains returned values.

What is sent: only public identifiers already in the synced holdings (an INDS key or ticker for stocks), at
most 3 per call, and never quantities, prices or any account data. Only tools the read-only policy enabled
can be called (hub.call_tool enforces it).
"""
from __future__ import annotations

import json
import re
import sqlite3

from app.mcp_hub import HubError, hub
from app.mcp_policy import _json_blocks, _resolve, describe_shape
from app.services import brokers

# tool -> which cached holdings' public identifiers it may be probed with (by broker asset_type)
PROBE_TOOLS = {
    "get_indian_stocks_details": {"STOCK", "IND_STOCK"},
    "get_mf_funds_details": {"MF", "MUTUAL_FUND", "MUTUAL FUND"},
}
MAX_IDS = 3
_TICKER = re.compile(r"[A-Z0-9&\-]{2,20}")
_ID_LIKE = re.compile(r"(key|id|code|symbol|ticker|isin|name|instrument)", re.I)
_FLAGS = {
    "sector / industry": ("sector", "industry"),
    "category": ("category", "assetclass", "asset_class"),
    "ticker / symbol": ("symbol", "ticker", "tradingsymbol", "trading_symbol", "nse_code", "bse_code"),
    "ISIN": ("isin",),
    "exchange": ("exchange",),
}


def build_probe_args(schema: dict, ids: list[str]) -> tuple[dict | None, str]:
    """Arguments for the probe call, using ONLY the tool's own schema and the public identifiers.
    Returns (args, why) with args=None when a required value can't be filled without guessing."""
    props = schema.get("properties") or {}
    args: dict = {}
    unresolved: list[str] = []

    def typ(p: dict) -> str | None:
        if p.get("type"):
            return p["type"]
        return next((a.get("type") for a in (p.get("anyOf") or p.get("oneOf") or []) if a.get("type") not in (None, "null")), None)

    def fill(name: str) -> bool:
        p = _resolve(props.get(name, {}), schema)
        t = typ(p)
        if not _ID_LIKE.search(name):
            return False
        if t == "array":
            args[name] = ids[:MAX_IDS]
            return True
        if t in ("string", None):
            args[name] = ids[0]
            return True
        return False

    for name in schema.get("required") or []:
        if not fill(name):
            p = _resolve(props.get(name, {}), schema)
            if "default" in p:
                continue
            unresolved.append(name + (f" (choices: {'|'.join(map(str, p['enum'][:8]))})" if p.get("enum") else ""))
    if unresolved:
        return None, "required parameter(s) I can't fill without guessing: " + ", ".join(unresolved)
    if not args:                                   # nothing required: try one optional identifier-like parameter
        for name in props:
            if fill(name):
                break
    if not args:
        return None, "the tool has no parameter that takes an identifier"
    return args, ""


def field_paths(values: list, limit: int = 120) -> list[str]:
    """Names (paths) of every field in a result, e.g. 'result[].sector'. Never values."""
    out: dict[str, None] = {}

    def walk(v, path: str, depth: int) -> None:
        if len(out) >= limit or depth > 6:
            return
        if isinstance(v, str) and v.strip()[:1] in ("{", "["):
            try:
                v = json.loads(v)
            except ValueError:
                return
        if isinstance(v, dict):
            for k, x in v.items():
                p = f"{path}.{k}" if path else str(k)
                out.setdefault(p)
                walk(x, p, depth + 1)
        elif isinstance(v, list):
            for x in v[:3]:
                walk(x, path + "[]", depth + 1)
    for v in values:
        walk(v, "", 0)
    return list(out)


def flag_paths(paths: list[str]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for p in paths:
        leaf = re.split(r"[.\[\]]+", p)[-1] if not p.endswith("[]") else p
        leaf = leaf.lower()
        for label, words in _FLAGS.items():
            if any(w in leaf for w in words):
                found.setdefault(label, []).append(p)
    return found


def _tool_report(conn: sqlite3.Connection, connection_id: int, name: str, tool: dict | None, cats: set[str]) -> dict:
    rep: dict = {"tool": name, "offered": tool is not None}
    if tool is None:
        rep["note"] = "The server does not offer this tool."
        return rep
    schema = tool.get("input_schema") or {}
    rep["allowed"] = tool["allowed"]
    rep["description"] = (tool.get("description") or "")[:600]
    rep["parameters"] = [{"name": n, "type": (_resolve(p, schema).get("type") or "?"),
                          "required": n in (schema.get("required") or []),
                          "choices": (_resolve(p, schema).get("enum") or [])[:10],
                          "description": (_resolve(p, schema).get("description") or "")[:200]}
                         for n, p in (schema.get("properties") or {}).items()]
    if not tool["allowed"]:
        rep["note"] = "Not enabled by the read-only policy, so it was not called."
        return rep
    ids = [r["symbol"] for r in conn.execute(
        "SELECT symbol, category FROM broker_holdings WHERE connection_id=? ORDER BY id", (connection_id,))
        if (r["category"] or "").upper() in cats][:MAX_IDS]
    if not ids:
        rep["note"] = ("No synced holding of the matching type, so there is no public identifier to send. "
                       "Nothing was called; the parameters above are the tool's own documentation.")
        return rep
    args, why = build_probe_args(schema, ids)
    if args is None:
        rep["note"] = "Not called: " + why
        return rep
    rep["sent"] = {"parameters": sorted(args), "identifiers_sent": len(ids), "identifier_kind": "public key/ticker only"}
    rep.update(_invoke(connection_id, name, args))
    if name == "get_indian_stocks_details":
        # Can a plain exchange ticker (e.g. from Zerodha) be looked up too? Send up to 2 tickers from another connection.
        tickers = [r["symbol"] for r in conn.execute(
            "SELECT symbol FROM broker_holdings WHERE user_id=(SELECT user_id FROM broker_connections WHERE connection_id=?)"
            " AND connection_id<>? ORDER BY id", (connection_id, connection_id))
            if _TICKER.fullmatch(r["symbol"] or "") and not r["symbol"].startswith("INDS")][:2]
        t_args, _ = build_probe_args(schema, tickers) if tickers else (None, "")
        if t_args:
            rep["ticker_probe"] = {"sent": {"parameters": sorted(t_args), "identifiers_sent": len(tickers),
                                            "identifier_kind": "plain exchange tickers from another connection"},
                                   **_invoke(connection_id, name, t_args)}
        else:
            rep["ticker_probe"] = {"note": "No plain ticker available from another connection, so it was not tried."}
    return rep


def _invoke(connection_id: int, name: str, args: dict) -> dict:
    """Calls one allowed read-only tool and describes the response by field NAMES only."""
    try:
        res = hub.call_tool(connection_id, name, args)
    except (HubError, Exception) as e:  # noqa: BLE001
        return {"error": str(e)[:200]}
    if getattr(res, "is_error", False):
        return {"error": " ".join(getattr(b, "text", "") or "" for b in (getattr(res, "content", None) or []))[:200]}
    values = _json_blocks(res)
    out: dict = {}
    if values and all(isinstance(v, str) and v.strip()[:1] not in ("{", "[") for v in values):
        out["shape"], out["fields"] = f"plain text, {sum(len(v) for v in values)} characters (not JSON)", []
    else:
        out["shape"], out["fields"] = describe_shape(values)[:700], field_paths(values)
    out["contains"] = flag_paths(out["fields"])
    return out


def probe(conn: sqlite3.Connection, user_id: int, connection_id: int) -> dict:
    row = brokers._get(conn, user_id, connection_id)
    v = brokers.view(conn, row)
    if v["status"] != "connected":
        raise ValueError("Connect first: the probe needs a live session.")
    tools = {t["name"]: t for t in v["tools"]}
    results = [_tool_report(conn, connection_id, n, tools.get(n), cats) for n, cats in PROBE_TOOLS.items()]
    brokers.audit(conn, user_id, "probe", f"conn {connection_id}: " + ", ".join(r["tool"] for r in results))
    return {"connection": v["label"], "results": results, "report": render(v["label"], results)}


def render(label: str, results: list[dict]) -> str:
    lines = [f"Lookup probe for {label}  (field NAMES only, no values)"]
    for r in results:
        lines += ["", f"== {r['tool']} =="]
        if not r["offered"]:
            lines.append(r["note"])
            continue
        if r.get("description"):
            lines.append("Server description: " + r["description"])
        for p in r.get("parameters", []):
            lines.append(f"  param {p['name']} ({p['type']}{', required' if p['required'] else ''})"
                         + (f" choices: {'|'.join(map(str, p['choices']))}" if p["choices"] else "")
                         + (f" - {p['description']}" if p["description"] else ""))
        if r.get("note"):
            lines.append(r["note"])
        if "sent" in r:
            lines.append(f"Sent: parameter(s) {', '.join(r['sent']['parameters'])} with {r['sent']['identifiers_sent']} public identifier(s).")
        lines += _describe(r)
        t = r.get("ticker_probe")
        if t:
            lines.append("-- Same tool, with plain exchange tickers instead of keys --")
            if t.get("note"):
                lines.append(t["note"])
            else:
                lines.append(f"Sent: parameter(s) {', '.join(t['sent']['parameters'])} with {t['sent']['identifiers_sent']} plain ticker(s).")
                lines += _describe(t)
    return "\n".join(lines)


def _describe(r: dict) -> list[str]:
    lines: list[str] = []
    if r.get("error"):
        lines.append("The server returned an error: " + r["error"])
    if "shape" in r:
        lines.append("Response structure: " + r["shape"])
        lines.append("Field names: " + (", ".join(r["fields"]) or "(none)"))
        c = r.get("contains", {})
        for label_ in _FLAGS:
            lines.append(f"  {label_}: " + (", ".join(c[label_]) if label_ in c else "NOT returned"))
    return lines
