"""Evergreen + discovered categories (pure logic: no database, no web, no LLM).

data/categories.csv lists the categories and their aliases:
  * evergreen = 1  -> always shown, "Not held" while nothing is held.
  * evergreen = 0  -> known name (so aliases work) but shown only while something is held ("Discovered").
  * a name that is not in the file at all -> also shown only while held, and put on a "needs review" list
    so the user can add it (or an alias) to the file.
Every name is normalised through the aliases first, so "IT", "Nifty IT" and "Information Technology"
become one sector. Nothing here guesses a category: an unknown name stays what it was, visibly.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

ASSET_CLASS, SECTOR = "asset_class", "sector"
KINDS = (ASSET_CLASS, SECTOR)
UNCLASSIFIED = "Unclassified"        # reserved: value we could not place; never a real category
_EPS = 1e-9


@dataclass(frozen=True)
class Category:
    name: str
    kind: str
    evergreen: bool
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class CategoryRow:
    name: str
    kind: str
    evergreen: bool
    discovered: bool          # shown only because it is held (not evergreen)
    needs_review: bool        # discovered AND not in categories.csv at all
    unclassified: bool        # the reserved "Unclassified" bucket
    held: bool
    value: float
    pct: float
    status: str               # "Held" | "Not held"


def normalize_key(text: str) -> str:
    """Case, punctuation and spacing insensitive key: 'Oil & Gas' == 'oil and gas' == 'OIL-GAS'."""
    s = text.lower().replace("&", " and ")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def _display(name: str) -> str:
    """Tidy a name we have no entry for. Only all-lowercase names are title-cased, so 'ETF' stays 'ETF'."""
    s = " ".join(name.split())
    return s.title() if s and s == s.lower() else s


def load_categories(path: Path | str) -> list[Category]:
    out: list[Category] = []
    seen: dict[tuple[str, str], str] = {}    # (kind, normalised key) -> canonical name that owns it
    with open(path, newline="", encoding="utf-8-sig") as f:
        for n, r in enumerate(csv.DictReader(f), start=2):
            name, kind = (r.get("name") or "").strip(), (r.get("kind") or "").strip()
            if not name or kind not in KINDS:
                raise ValueError(f"{path} line {n}: need a name and kind of {' or '.join(KINDS)}")
            if normalize_key(name) == normalize_key(UNCLASSIFIED):
                raise ValueError(f"{path} line {n}: '{UNCLASSIFIED}' is reserved")
            ev = (r.get("evergreen") or "").strip().lower() in ("1", "true", "yes")
            aliases = tuple(a.strip() for a in (r.get("aliases") or "").split("|") if a.strip())
            for label in (name, *aliases):
                key = (kind, normalize_key(label))
                if key in seen and seen[key] != name:
                    raise ValueError(f"{path} line {n}: '{label}' is already used by '{seen[key]}'")
                seen[key] = name
            out.append(Category(name, kind, ev, aliases))
    return out


class CategoryIndex:
    """Resolves any spelling to its canonical category name."""

    def __init__(self, categories: list[Category]):
        self.categories = list(categories)
        self._by_name = {(c.kind, c.name): c for c in self.categories}
        self._lookup = {(c.kind, normalize_key(label)): c.name
                        for c in self.categories for label in (c.name, *c.aliases)}

    def resolve(self, raw: str, kind: str) -> tuple[str, bool]:
        """Returns (canonical name, known). Unknown names come back tidied, with known=False."""
        key = normalize_key(raw or "")
        if not key:
            return UNCLASSIFIED, True
        if key == normalize_key(UNCLASSIFIED):
            return UNCLASSIFIED, True
        hit = self._lookup.get((kind, key))
        return (hit, True) if hit else (_display(raw), False)

    def get(self, name: str, kind: str) -> Category | None:
        return self._by_name.get((kind, name))


def build_category_list(kind: str, values: list[tuple[str, float]], index: CategoryIndex,
                        total: float | None = None) -> list[CategoryRow]:
    """The category list for one analysis: every evergreen category (even at 0), plus every other
    category that is actually held. `values` is [(name as classified, market value)]; names that are
    aliases of the same category are added together. `total` defaults to the sum of `values`, so the
    percentages of a complete list add up to 100."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    sums: dict[str, float] = {}
    unknown_first_seen: dict[str, str] = {}      # normalised key -> first tidy spelling (so case variants merge)
    known: dict[str, bool] = {}
    for raw, v in values:
        if v is None or v <= _EPS:
            continue
        name, is_known = index.resolve(raw, kind)
        if not is_known:
            name = unknown_first_seen.setdefault(normalize_key(name), name)
        sums[name] = sums.get(name, 0.0) + v
        known[name] = is_known
    denom = total if total is not None else sum(sums.values())

    def row(name: str, ev: bool, is_known: bool) -> CategoryRow:
        v = sums.get(name, 0.0)
        unc = name == UNCLASSIFIED
        return CategoryRow(
            name=name, kind=kind, evergreen=ev,
            discovered=(not ev) and not unc, needs_review=(not ev) and not unc and not is_known,
            unclassified=unc, held=v > _EPS, value=v, pct=(v / denom * 100.0) if denom else 0.0,
            status="Held" if v > _EPS else "Not held")

    rows = [row(c.name, True, True) for c in index.categories if c.kind == kind and c.evergreen]
    extra = [n for n in sums if n not in {r.name for r in rows}]
    extra.sort(key=lambda n: (n == UNCLASSIFIED, -sums[n], n))     # Unclassified last, rest largest first
    rows += [row(n, False, known[n]) for n in extra]
    return rows
