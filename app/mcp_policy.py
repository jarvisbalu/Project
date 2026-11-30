"""Read-only safety policy for MCP tools + holdings normalisation.

The app only ever calls tools this policy marks allowed. Anything that could place, change or
cancel an order, move money or alter an account is blocked, and anything the policy cannot
positively recognise as read-only is DISABLED BY DEFAULT (fail closed).
"""
from __future__ import annotations

import json
import re
from typing import Any

# Words that make a tool name unsafe, matched on whole name tokens (split on _ - and camelCase).
_DENY_TOKENS = {
    "order", "orders", "place", "modify", "cancel", "exit", "buy", "sell", "trade", "trades",
    "execute", "square", "squareoff", "convert", "transfer", "withdraw", "payment", "pay",
    "delete", "remove", "create", "update", "set", "write", "send", "submit", "gtt", "basket",
    "sip", "mutate", "revoke", "close", "invest", "redeem", "purchase", "subscribe",
}
# Tool name prefixes / tokens that are clearly read-only.
_READ_PREFIXES = ("get", "list", "fetch", "view", "read", "show", "search", "find", "describe", "check")
_READ_WORDS = {"holdings", "portfolio", "profile", "margins", "positions", "quote", "quotes", "ltp", "ohlc",
               "instruments", "balance", "summary", "mf",
               "networth", "snapshot", "breakdown"}
_AUTH_TOOLS = {"login"}   # returns a login link; used only by the connect flow

_DENY_DESC = re.compile(r"\b(places?|modif(?:y|ies)|cancels?|executes?|submits?|transfers?|withdraws?)\b[^.]{0,40}\border", re.I)


def _tokens(name: str) -> list[str]:
    s = re.sub(r"([a-z])([A-Z])", r"\1_\2", name)
    return [t for t in re.split(r"[^a-zA-Z0-9]+", s.lower()) if t]


def classify_tool(name: str, description: str = "") -> dict:
    """Returns {name, description, allowed, category, reason}."""
    toks = _tokens(name)
    base = {"name": name, "description": (description or "")[:300]}
    if name.lower() in _AUTH_TOOLS:
        return {**base, "allowed": True, "category": "auth",
                "reason": "Returns a login link only. Used by the connect flow."}
    bad = [t for t in toks if t in _DENY_TOKENS]
    if bad:
        return {**base, "allowed": False, "category": "write",
                "reason": f"Blocked: name contains '{bad[0]}'. The app never places or changes orders."}
    if _DENY_DESC.search(description or ""):
        return {**base, "allowed": False, "category": "write",
                "reason": "Blocked: description suggests it can place or change orders."}
    if toks and (toks[0] in _READ_PREFIXES or any(t in _READ_WORDS for t in toks)):
        return {**base, "allowed": True, "category": "read", "reason": "Recognised as read-only."}
    return {**base, "allowed": False, "category": "unknown",
            "reason": "Disabled by default: not recognised as read-only."}


def classify_tools(tools: list[tuple[str, str]]) -> list[dict]:
    return [classify_tool(n, d) for n, d in tools]


def _holding_params(tool: dict) -> dict[str, list]:
    """Parameters whose allowed values include a 'holdings' choice (e.g. portfolio(action=holdings)).
    Only those values are ever used, so other choices of the same tool are never called."""
    schema = tool.get("input_schema") or {}
    found: dict[str, list] = {}
    for pname, p in (schema.get("properties") or {}).items():
        p = _resolve(p, schema)
        vals = p.get("enum") or ([p["const"]] if p.get("const") is not None else [])
        for alt in p.get("anyOf") or p.get("oneOf") or []:
            vals = vals or _resolve(alt, schema).get("enum") or []
        pick = [v for v in vals if isinstance(v, str) and "holding" in v.lower()]
        if pick:
            found[pname] = pick
    return found


def holdings_tools(classified: list[dict]) -> list[str]:
    """Allowed read-only tools that return the user's own holdings: either the tool name says so
    (networth_holdings), or one of its parameters has a 'holdings' choice (portfolio(action=...)).
    Family/other-person tools are excluded so someone else's holdings never enter the portfolio."""
    return [t["name"] for t in classified
            if t["allowed"] and t["category"] == "read" and "family" not in t["name"].lower()
            and ("holding" in t["name"].lower() or _holding_params(t))]


def describe_tools(classified: list[dict]) -> str:
    """Compact 'name(param: a|b|c)' list for error messages. Names and allowed values only."""
    parts = []
    for t in classified:
        schema = t.get("input_schema") or {}
        ps = []
        for pname, p in (schema.get("properties") or {}).items():
            vals = _resolve(p, schema).get("enum") or []
            ps.append(pname + (": " + "|".join(str(v) for v in vals[:10]) if vals else ""))
        parts.append(f"{t['name']}[{'on' if t['allowed'] else 'blocked'}]({'; '.join(ps)})")
    return ", ".join(parts)


def _resolve(prop: dict, schema: dict) -> dict:
    ref = prop.get("$ref")
    if ref and ref.startswith("#/$defs/"):
        return schema.get("$defs", {}).get(ref.split("/")[-1], prop)
    return prop


def argument_sets(tool: dict, limit: int = 12) -> list[dict]:
    """Argument dicts to call a read-only tool with, built from the tool's own input schema:
    every required parameter must have an enum of allowed values (we call once per value).
    Raises ValueError (naming the parameter) when a required value cannot be known."""
    schema = tool.get("input_schema") or {}
    props = schema.get("properties") or {}
    sets: list[dict] = [{}]
    chosen: dict[str, list] = {} if "holding" in tool.get("name", "").lower() else _holding_params(tool)
    for pname, vals in chosen.items():
        sets = [{**s, pname: v} for s in sets for v in vals]
    for name in schema.get("required") or []:
        if name in chosen:
            continue
        p = _resolve(props.get(name, {}), schema)
        values = p.get("enum")
        if not values and p.get("const") is not None:
            values = [p["const"]]
        if not values:
            for alt in p.get("anyOf") or p.get("oneOf") or []:
                values = _resolve(alt, schema).get("enum") or values
        if not values:
            hint = re.findall(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", f"{p.get('description', '')} {tool.get('description', '')}")
            values = sorted(set(hint))
        if not values:
            raise ValueError(f"requires '{name}' ({p.get('type', 'value')}) and the server does not list its allowed values")
        sets = [{**s, name: v} for s in sets for v in values][:limit]
    return sets


# ---------- normalisation ----------
_SYM = ("tradingsymbol", "symbol", "ticker", "trading_symbol", "scheme_name", "investment_code", "name", "investment")
_QTY = ("quantity", "qty", "units", "net_quantity", "total_units")
_INVESTED = ("invested_amount", "invested_value", "total_invested", "cost_value")
_MKT_VALUE = ("market_value", "current_value", "present_value")
_AVG = ("average_price", "avg_price", "average_cost", "avg_cost", "buy_price", "cost_price")
_LAST = ("last_price", "ltp", "current_price", "nav", "close_price")


def _first(d: dict, keys: tuple[str, ...]):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


def _json_blocks(result: Any) -> list[Any]:
    """Extract parsed JSON values from an MCP CallToolResult (structured content, else text blocks)."""
    sc = getattr(result, "structured_content", None)
    if sc not in (None, {}, []):
        return [sc]
    out: list[Any] = []
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if text is None:
            continue
        try:
            out.append(json.loads(text))
        except (TypeError, ValueError):
            out.append(text)
    return out


_WRAPPERS = ("result", "results", "data", "holdings", "items", "payload", "response")


def _flatten(values: list[Any], depth: int = 0) -> list[dict]:
    """Find the holding rows inside wrapper objects such as {"result": {"holdings": [...]}}
    or a JSON string. A dict with no list inside is treated as a single row."""
    rows: list[dict] = []
    for v in values:
        if isinstance(v, str) and depth < 6 and v.strip()[:1] in ("[", "{"):
            try:
                v = json.loads(v)
            except ValueError:
                continue
        if isinstance(v, list):
            rows.extend(_flatten(v, depth + 1))
        elif isinstance(v, dict):
            # A wrapper holding an EMPTY list means "no holdings of this type", not a holding row.
            inner = next((v[k] for k in _WRAPPERS if isinstance(v.get(k), list)), None)
            if inner is None:
                inner = next((v[k] for k in _WRAPPERS if isinstance(v.get(k), (dict, str)) and v.get(k)), None)
            if inner is None:   # any list of objects inside, e.g. {"stocks": [...]}
                inner = next((x for x in v.values() if isinstance(x, list) and x and isinstance(x[0], dict)), None)
            if inner is not None and depth < 6:
                rows.extend(_flatten([inner], depth + 1))
            else:
                rows.append(v)
    return rows


def describe_shape(values: list[Any], depth: int = 0) -> str:
    """Structure only (field names and types, never values) for error messages."""
    if depth > 3:
        return "..."
    parts = []
    for v in values[:1]:
        if isinstance(v, str) and v.strip()[:1] in ("[", "{"):
            try:
                v = json.loads(v)
            except ValueError:
                pass
        if isinstance(v, dict):
            parts.append("{" + ", ".join(f"{k}: {describe_shape([x], depth + 1)}" for k, x in list(v.items())[:12]) + "}")
        elif isinstance(v, list):
            parts.append(f"list[{len(v)}]" + (" of " + describe_shape(v[:1], depth + 1) if v else ""))
        else:
            parts.append(type(v).__name__)
    return " ".join(parts) or "empty"


def raw_field_names(result: Any) -> list[str]:
    """Field NAMES present in the holding rows of a tool result (never values), for diagnostics."""
    names: set[str] = set()
    for row in _flatten(_json_blocks(result)):
        names.update(str(k) for k in row)
    return sorted(names)


def parse_holdings(result: Any) -> tuple[list[dict], list[str]]:
    """Turn a tool result into [{symbol, quantity, avg_price, last_price}] + warnings.
    Rows with missing fields are skipped and reported; values are never guessed."""
    values = _json_blocks(result)
    warnings: list[str] = []
    if values and all(isinstance(v, str) for v in values):
        warnings.append("Tool returned text that is not JSON: " + values[0][:160])
        return [], warnings
    out: list[dict] = []
    rows = _flatten(values)
    if not rows:
        warnings.append("No holding rows found. Response structure: " + describe_shape(values))
    for i, row in enumerate(rows):
        sym, qty, avg, last = _first(row, _SYM), _first(row, _QTY), _first(row, _AVG), _first(row, _LAST)
        try:
            if sym is None or qty is None:
                raise ValueError("missing field")
            q = float(qty) + float(row.get("t1_quantity") or 0)
            # Some brokers report totals only. Per-unit prices are then total / units (plain arithmetic on
            # the broker's own numbers), and only when the per-unit field is absent.
            if avg is None and _first(row, _INVESTED) is not None and q > 0:
                avg = float(_first(row, _INVESTED)) / q
            if last is None and _first(row, _MKT_VALUE) is not None and q > 0:
                last = float(_first(row, _MKT_VALUE)) / q
            if avg is None or last is None:
                raise ValueError("missing field")
            rec = {"symbol": str(sym).strip(), "quantity": q, "avg_price": float(avg), "last_price": float(last)}
            nm, cat = _first(row, ("investment", "scheme_name", "name")), _first(row, ("asset_type",))
            if nm is not None and str(nm).strip() != rec["symbol"]:
                rec["name"] = str(nm).strip()[:120]
            if cat is not None:
                rec["category"] = str(cat).strip()[:30]
            via = row.get("broker")     # aggregators (INDmoney) say which broker a holding is held at
            if isinstance(via, str) and via.strip():
                rec["via"] = via.strip()[:40]
            if rec["quantity"] < 0 or rec["avg_price"] < 0 or rec["last_price"] < 0 or not rec["symbol"]:
                raise ValueError("negative or empty")
            if rec["quantity"] > 0:
                out.append(rec)
        except (TypeError, ValueError):
            keys = ", ".join(sorted(str(k) for k in row)[:14])
            warnings.append(f"Skipped holding #{i + 1} ({str(sym or '?')[:30]}): missing or invalid fields (fields seen: {keys})")
    return out, warnings
