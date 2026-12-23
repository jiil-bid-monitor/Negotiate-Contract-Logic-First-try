"""최저가낙찰제 모의 순위(12/23) — 하한선이 없고 예정가격 이하면 통과."""

from __future__ import annotations

from nego.bidcalc import is_lowest
from webapp.bidlog import clean_entry
from webapp.bidresult import effective_own, simulate

BIDDERS = [{"rank": 1, "amount": 160_000_000}, {"rank": 2, "amount": 165_000_000}]
RES = {"plannedPrice": 172_000_000}
ENTRY = {"awardMethod": "최저가낙찰제", "lowerRate": None}


def test_cheaper_than_winner_is_first_not_under_floor():
    out = simulate(BIDDERS, ENTRY, RES, 150_000_000)
    assert out["rank"] == 1 and out["floor"] is None


def test_over_planned_price():
    out = simulate(BIDDERS, ENTRY, RES, 173_000_000)
    assert out["rank"] is None and out["over"]
    assert effective_own({"recorded": out})["remark"] == "예가초과"


def test_rank_by_price():
    assert simulate(BIDDERS, ENTRY, RES, 162_000_000)["rank"] == 2


def test_other_methods_unchanged():
    out = simulate(BIDDERS, {"lowerRate": None}, RES, 150_000_000)
    assert out["rank"] < 0


def test_award_method_is_stored():
    assert clean_entry({"noticeNo": "R26BK01913835", "bid": 1, "awardMethod": "최저가낙찰제"})["awardMethod"] == "최저가낙찰제"


def test_limited_lowest_price_is_not_lowest():
    assert is_lowest("최저가낙찰제") and is_lowest("최 저 가 낙찰제-최저가낙찰자")
    assert not is_lowest("제한적 최저가 낙찰제") and not is_lowest("적격심사제")
    assert simulate(BIDDERS, {"awardMethod": "제한적최저가", "lowerRate": None}, RES, 150_000_000)["rank"] < 0
