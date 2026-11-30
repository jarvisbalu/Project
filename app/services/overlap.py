"""Removes double counting between an aggregator and a broker that are both included.

INDmoney (the aggregator) lists holdings that live at other brokers and says which one in its "held at"
field. When that broker is ALSO an included connection, the broker's own data is the authority, so the
aggregator's copy of that holding is left out. Matching is deterministic and visible:

  1. same symbol (case-insensitive). Neither source returns an exchange today, so symbol is all there is;
  2. else the aggregator's holding NAME equals an instrument-master name whose symbol the broker holds.

A holding with no match is KEPT and reported (it may be counted twice). A quantity that differs between
the two sources is reported, and the authoritative broker's number is the one used. Nothing is guessed.
"""
from __future__ import annotations

from app.engine.classification import _norm
from app.models import Instrument

# What each provider calls itself inside an aggregator's "held at" field.
VIA_KEYS = {"zerodha_kite": ("zerodha", "kite"), "indmoney": ("indmoney", "ind money")}
_EPS = 1e-6


def _authority(via: str, others: list[dict]) -> dict | None:
    v = (via or "").lower()
    return next((o for o in others if any(k in v for k in VIA_KEYS.get(o["provider"], ()))), None)


def plan(sources: list[dict], rows: dict[int, list[dict]], instruments: dict[str, Instrument] | None = None
         ) -> tuple[dict[int, list[dict]], dict]:
    """sources: [{connection_id, provider, label, dedupe}] (the included connections).
    rows: connection_id -> that connection's cached holding rows (dicts with id, symbol, name, quantity, via).
    Returns (rows to use per connection, report)."""
    by_name = {}
    for inst in (instruments or {}).values():
        by_name.setdefault(_norm(inst.name), inst.symbol)
    excluded: list[dict] = []
    unmatched: list[dict] = []
    mismatch: list[dict] = []
    rule_off: list[dict] = []
    drop: set[tuple[int, int]] = set()
    for s in sources:
        others = [o for o in sources if o["connection_id"] != s["connection_id"]]
        for r in rows.get(s["connection_id"], []):
            auth = _authority(r.get("via") or "", others)
            if auth is None:
                continue                                    # held only through this source: stays included
            auth_rows = {(a["symbol"] or "").upper(): a for a in rows.get(auth["connection_id"], [])}
            hit, how = auth_rows.get((r["symbol"] or "").upper()), "same symbol"
            if hit is None and r.get("name"):
                sym = by_name.get(_norm(r["name"]))
                hit, how = (auth_rows.get(sym.upper()), "same company name in the instrument master") if sym else (None, "")
            base = {"connection_id": s["connection_id"], "label": s["label"], "symbol": r["symbol"],
                    "name": r.get("name") or "", "held_at": r.get("via") or "", "authority": auth["label"]}
            if hit is None:
                unmatched.append({**base, "reason": f"No holding with the same symbol in {auth['label']}, so it was kept "
                                                    "and may be counted twice."})
                continue
            if not s.get("dedupe", True):
                rule_off.append({**base, "reason": f"The duplicate rule is OFF, so this {auth['label']} holding is counted "
                                                   "in both sources."})
                continue
            drop.add((s["connection_id"], r["id"]))
            excluded.append({**base, "authority_symbol": hit["symbol"], "match": how,
                             "reason": f"Held at {auth['label']}, which is also included: its own data is used instead "
                                       f"(matched on {how})."})
            if abs(float(r["quantity"]) - float(hit["quantity"])) > _EPS:
                mismatch.append({**base, "quantity": r["quantity"], "authority_quantity": hit["quantity"],
                                 "reason": f"Quantity differs: {s['label']} {r['quantity']:g} vs {auth['label']} "
                                           f"{hit['quantity']:g}. {auth['label']}'s number is used."})
    kept = {cid: [r for r in rs if (cid, r["id"]) not in drop] for cid, rs in rows.items()}
    counts = {"excluded": len(excluded), "unmatched": len(unmatched), "quantity_differs": len(mismatch),
              "rule_off": len(rule_off)}
    return kept, {"excluded": excluded, "unmatched": unmatched, "quantity_differs": mismatch, "rule_off": rule_off,
                  "counts": counts}
