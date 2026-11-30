"""Hand-checkable tests for the financial calculations."""
from datetime import date

import pytest

from app.engine import allocation, migration, sectors, valuation
from app.models import ClassifiedHolding


def H(symbol, ac, qty, price, sector="", eq=False):
    return ClassifiedHolding(symbol, symbol, ac, sector, eq, qty, price, price)


def test_allocation_percentages_sum_to_100():
    hs = [H("A", "Equity", 1, 600), H("B", "Gold", 1, 300), H("C", "Debt/FD", 1, 100)]
    rows = allocation.asset_allocation(hs)
    assert [r["asset_class"] for r in rows] == ["Equity", "Gold", "Debt/FD"]
    assert [round(r["pct"], 6) for r in rows] == [60.0, 30.0, 10.0]
    assert sum(r["pct"] for r in rows) == pytest.approx(100.0)


def test_deviation_and_migration_amount():
    assert allocation.deviation(60, 45) == 15          # overweight
    assert allocation.deviation(10, 15) == -5          # underweight
    assert allocation.migration_amount(1000, 60, 45) == pytest.approx(-150)
    assert allocation.migration_amount(1000, 10, 15) == pytest.approx(50)


def test_fund_lookthrough_is_not_double_counted():
    hs = [H("DIRECT", "Equity", 1, 100, "Financials", True), H("FUND", "Mutual Funds", 1, 100, "", True)]
    lt = {"FUND": [("Financials", 50), ("Energy", 30)]}   # 20% unmapped
    s = sectors.sector_exposure(hs, lt)
    by = {r["sector"]: r["value"] for r in s["rows"]}
    assert by["Financials"] == pytest.approx(150)   # 100 direct + 50 via fund
    assert by["Energy"] == pytest.approx(30)
    assert s["unclassified_value"] == pytest.approx(20)
    # nothing counted twice: classified + unclassified == equity-like value
    assert s["classified_value"] + s["unclassified_value"] == pytest.approx(s["equity_like_value"])
    assert sum(r["pct"] for r in s["rows"]) == pytest.approx(100)


def test_non_equity_is_ignored_by_sector_engine():
    s = sectors.sector_exposure([H("G", "Gold", 1, 500)], {})
    assert s["rows"] == [] and s["equity_like_value"] == 0


def test_percentile_rank_known_values():
    hist = [10, 20, 30, 40]
    assert valuation.percentile_rank(40, hist) == pytest.approx(87.5)   # 3 below + half of 1 tie
    assert valuation.percentile_rank(5, hist) == 0.0
    assert valuation.percentile_rank(100, hist) == 100.0


CFG = {"valuation": {"expensive_percentile": 80, "cheap_percentile": 30,
                     "min_history_points": 3, "lookback_months": 120}}


def test_valuation_has_no_lookahead():
    series = [(date(2020, m, 1), pe) for m, pe in zip(range(1, 7), [10, 11, 12, 13, 14, 15])]
    base = valuation.sector_valuation({"S": series}, date(2020, 4, 15), CFG)["S"]
    # Adding wildly different FUTURE observations must not change an earlier date's result.
    future = series + [(date(2020, 7, 1), 1.0), (date(2020, 8, 1), 500.0)]
    again = valuation.sector_valuation({"S": future}, date(2020, 4, 15), CFG)["S"]
    assert base == again
    assert base["observed_on"] == "2020-04-01"


def test_valuation_needs_enough_history():
    out = valuation.sector_valuation({"S": [(date(2020, 1, 1), 10)]}, date(2020, 2, 1), CFG)["S"]
    assert out["status"] == valuation.NO_DATA


def _asset_cfg():
    return {"asset_targets": {"Equity": {"min": 40, "max": 50}}, "sector_max_pct": 25}


def test_asset_recommendation_actions():
    cfg = _asset_cfg()
    hi = migration.asset_recommendations([{"asset_class": "Equity", "pct": 60.0, "value": 600}], 1000, cfg)[0]
    assert hi["action"] == "Reduce" and hi["amount"] == pytest.approx(-150)   # midpoint 45
    lo = migration.asset_recommendations([{"asset_class": "Equity", "pct": 30.0, "value": 300}], 1000, cfg)[0]
    assert lo["action"] == "Accumulate" and lo["amount"] == pytest.approx(150)
    ok = migration.asset_recommendations([{"asset_class": "Equity", "pct": 45.0, "value": 450}], 1000, cfg)[0]
    assert ok["action"] == "Hold" and ok["amount"] is None


def test_sector_rules():
    cfg = _asset_cfg()
    rows = [{"sector": "IT", "pct": 40.0, "value": 400}, {"sector": "Bank", "pct": 10.0, "value": 100},
            {"sector": "Auto", "pct": 10.0, "value": 100}, {"sector": "Pharma", "pct": 40.0, "value": 400}]
    val = {"IT": {"status": "Expensive", "percentile": 95.0},
           "Bank": {"status": "Cheap", "percentile": 10.0},
           "Auto": {"status": "Cheap", "percentile": 12.0},
           "Pharma": {"status": "Fair", "percentile": 50.0}}
    quality = {"Bank": "Strong", "Auto": "Weak"}
    recs = {r["name"]: r for r in migration.sector_recommendations(rows, 1000, val, quality, cfg)}
    assert recs["IT"]["action"] == "Reduce" and recs["IT"]["amount"] == pytest.approx(-150)
    assert recs["Bank"]["action"] == "Accumulate"
    assert recs["Auto"]["action"] == "Review" and "value trap" in recs["Auto"]["rationale"]
    assert recs["Pharma"]["action"] == "Reduce"   # over the cap even though fairly valued


def test_expensive_but_within_cap_is_review_not_sell():
    cfg = _asset_cfg()
    rows = [{"sector": "IT", "pct": 20.0, "value": 200}]
    val = {"IT": {"status": "Expensive", "percentile": 90.0}}
    r = migration.sector_recommendations(rows, 1000, val, {}, cfg)[0]
    assert r["action"] == "Review"


def test_fully_mapped_fund_leaves_no_unclassified_dust():
    # 33.3 + 33.3 + 33.4 of a 0.1-priced fund: float arithmetic must not invent "unclassified" value
    hs = [H("FUND", "Mutual Funds", 3, 33.3, "", True)]
    lt = {"FUND": [("A", 33.3), ("B", 33.3), ("C", 33.4)]}
    assert sectors.sector_exposure(hs, lt)["unclassified_value"] == 0.0
