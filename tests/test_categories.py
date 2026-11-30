"""Step (a): the category file, alias normalisation and the evergreen + discovered list builder."""
from pathlib import Path

import pytest

from app.engine.categories import (ASSET_CLASS, SECTOR, UNCLASSIFIED, CategoryIndex, build_category_list,
                                   load_categories, normalize_key)

DATA = Path(__file__).resolve().parent.parent / "data"
EVERGREEN_CLASSES = ["Equity", "Mutual Funds", "Debt/Fixed Income", "Gold", "Cash/Liquid"]
EVERGREEN_SECTORS = ["Financials", "Information Technology", "Health Care", "Consumer Staples", "Energy"]


@pytest.fixture(scope="module")
def index():
    return CategoryIndex(load_categories(DATA / "categories.csv"))


def names(rows):
    return [r.name for r in rows]


# ---------- the shipped file ----------
def test_shipped_file_has_exactly_the_five_and_five_evergreen(index):
    ev = lambda kind: [c.name for c in index.categories if c.kind == kind and c.evergreen]
    assert ev(ASSET_CLASS) == EVERGREEN_CLASSES
    assert ev(SECTOR) == EVERGREEN_SECTORS


# ---------- alias normalisation ----------
@pytest.mark.parametrize("raw", ["IT", "Nifty IT", "information technology", "  Information   Technology ", "INFO TECH"])
def test_it_spellings_become_one_sector(index, raw):
    assert index.resolve(raw, SECTOR) == ("Information Technology", True)


def test_other_aliases_and_punctuation(index):
    assert index.resolve("Debt/FD", ASSET_CLASS) == ("Debt/Fixed Income", True)    # the old name still works
    assert index.resolve("Oil & Gas", SECTOR) == ("Energy", True)                  # '&' and 'and' are the same
    assert index.resolve("oil and gas", SECTOR) == ("Energy", True)
    assert index.resolve("Metals & Mining", SECTOR)[0] == "Materials"
    assert normalize_key("Oil & Gas") == normalize_key("oil  AND gas") == "oil and gas"


def test_alias_is_kind_specific(index):
    assert index.resolve("Gold", SECTOR) == ("Gold", False)        # 'Gold' is an asset class, not a sector


def test_unknown_names_are_tidied_but_never_remapped(index):
    assert index.resolve("robotics", SECTOR) == ("Robotics", False)
    assert index.resolve("ETF", ASSET_CLASS) == ("ETF", False)     # acronyms keep their case
    assert index.resolve("", SECTOR) == (UNCLASSIFIED, True)


def test_file_errors_are_caught(tmp_path):
    def write(text):
        p = tmp_path / "c.csv"
        p.write_text(text, encoding="utf-8")
        return p
    with pytest.raises(ValueError, match="already used"):                       # one alias, two categories
        load_categories(write("name,kind,evergreen,aliases\nA,sector,1,X\nB,sector,1,x\n"))
    with pytest.raises(ValueError, match="kind"):
        load_categories(write("name,kind,evergreen,aliases\nA,thing,1,\n"))
    with pytest.raises(ValueError, match="reserved"):
        load_categories(write("name,kind,evergreen,aliases\nUnclassified,sector,1,\n"))
    # the same alias in two different KINDS is fine
    assert len(load_categories(write("name,kind,evergreen,aliases\nA,sector,1,X\nB,asset_class,1,X\n"))) == 2


# ---------- the list builder ----------
def test_a_single_stock_still_shows_all_five_classes_and_all_five_sectors(index):
    classes = build_category_list(ASSET_CLASS, [("Equity", 1000.0)], index)
    sectors = build_category_list(SECTOR, [("Information Technology", 1000.0)], index)
    assert names(classes) == EVERGREEN_CLASSES and names(sectors) == EVERGREEN_SECTORS
    by = {r.name: r for r in classes}
    assert by["Equity"].status == "Held" and by["Equity"].pct == 100.0
    assert all(by[n].status == "Not held" and by[n].pct == 0.0 and not by[n].held for n in EVERGREEN_CLASSES[1:])
    assert not any(r.discovered or r.needs_review for r in classes + sectors)


def test_unknown_etf_class_is_discovered_only_while_held(index):
    held = build_category_list(ASSET_CLASS, [("Equity", 600.0), ("ETF", 400.0)], index)
    etf = next(r for r in held if r.name == "ETF")
    assert etf.discovered and etf.needs_review and not etf.evergreen and etf.pct == 40.0
    gone = build_category_list(ASSET_CLASS, [("Equity", 1000.0), ("ETF", 0.0)], index)
    assert "ETF" not in names(gone) and names(gone) == EVERGREEN_CLASSES


def test_robotics_sector_appears_only_while_held_and_merges_spellings(index):
    rows = build_category_list(SECTOR, [("Robotics", 30.0), ("robotics", 20.0), ("Financials", 50.0)], index)
    rob = [r for r in rows if r.name == "Robotics"]
    assert len(rob) == 1 and rob[0].value == 50.0 and rob[0].pct == 50.0 and rob[0].needs_review
    assert "Robotics" not in names(build_category_list(SECTOR, [("Financials", 50.0)], index))


def test_known_but_not_evergreen_is_discovered_without_needing_review(index):
    rows = build_category_list(ASSET_CLASS, [("Equity", 90.0), ("Silver ETF", 10.0)], index)
    silver = next(r for r in rows if r.name == "Silver")                         # alias resolved to Silver
    assert silver.discovered and not silver.needs_review and silver.pct == 10.0


def test_aliases_are_added_together(index):
    rows = build_category_list(SECTOR, [("IT", 100.0), ("Nifty IT", 50.0), ("information technology", 50.0)], index)
    it = next(r for r in rows if r.name == "Information Technology")
    assert it.value == 200.0 and it.pct == 100.0


def test_percentages_total_100_with_unclassified_discovered_and_not_held(index):
    values = [("Equity", 500.0), ("Mutual Funds", 200.0), ("Gold", 100.0), ("ETF", 150.0), ("Silver", 25.0),
              ("", 25.0)]                                                         # '' = nothing known -> Unclassified
    rows = build_category_list(ASSET_CLASS, values, index)
    assert sum(r.pct for r in rows) == pytest.approx(100.0)
    assert sum(r.value for r in rows) == 1000.0
    unc = rows[-1]
    assert unc.name == UNCLASSIFIED and unc.unclassified and unc.pct == 2.5 and not unc.discovered and not unc.needs_review
    assert names(rows) == EVERGREEN_CLASSES + ["ETF", "Silver", UNCLASSIFIED]     # evergreen, then by value, then Unclassified


def test_zero_negative_and_empty_inputs_are_safe_and_inputs_are_not_changed(index):
    values = [("Equity", -5.0), ("ETF", 0.0)]
    before = list(values)
    rows = build_category_list(ASSET_CLASS, values, index)
    assert values == before and names(rows) == EVERGREEN_CLASSES and all(r.pct == 0.0 for r in rows)
    assert names(build_category_list(SECTOR, [], index)) == EVERGREEN_SECTORS
    with pytest.raises(ValueError):
        build_category_list("country", [], index)


def test_editing_the_file_changes_only_future_lists(tmp_path):
    p = tmp_path / "c.csv"
    p.write_text("name,kind,evergreen,aliases\nEquity,asset_class,1,\n", encoding="utf-8")
    first = build_category_list(ASSET_CLASS, [("Equity", 1.0)], CategoryIndex(load_categories(p)))
    p.write_text("name,kind,evergreen,aliases\nEquity,asset_class,1,\nGold,asset_class,1,\n", encoding="utf-8")
    second = build_category_list(ASSET_CLASS, [("Equity", 1.0)], CategoryIndex(load_categories(p)))
    assert names(first) == ["Equity"] and names(second) == ["Equity", "Gold"]     # a list already built never changes
