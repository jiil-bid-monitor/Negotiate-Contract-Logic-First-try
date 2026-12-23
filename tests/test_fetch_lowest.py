"""최저가 공고 개찰 결과 모으기(scripts/fetch_lowest_bids.py) — 가짜 응답."""

import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import fetch_lowest_bids as flb  # noqa: E402

from nego.http_client import ApiConfig, ApiError, ApiResultError  # noqa: E402


def notice(no, method="최저가낙찰제", rate="", ord_="000", kind="등록공고", opened="2026-12-01 10:00:00"):
    return {"bidNtceNo": no, "bidNtceOrd": ord_, "bidNtceNm": "전시물 제작", "sucsfbidMthdNm": method,
            "sucsfbidLwltRate": rate, "opengDt": opened, "ntceKindNm": kind}


class Fake:
    def __init__(self, answers):
        self.answers, self.seen = answers, []

    def fetch_all_pages(self, base_url, operation, params, label):
        self.seen.append(label)
        answer = self.answers(operation, params)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def test_pick_lowest_only_and_latest_order():
    rows = [notice("A"), notice("B", method="제한적최저가(낙찰하한율)"), notice("C", method="적격심사제"),
            notice("D", rate="87.745"), notice("E"), notice("E", ord_="001", kind="취소공고")]
    picked = flb.pick(rows, "물품")
    assert [r["no"] for r in picked] == ["A", "E", "E"]
    assert [r["no"] for r in flb.latest_notices(picked)] == ["A"]
    amounts = flb.pick([{**notice("F"), "prearngPrceDcsnMthdNm": "비예가", "presmptPrce": "100", "bdgtAmt": "110"}], "공사")[0]
    assert (amounts["price_method"], amounts["est_price"], amounts["budget"]) == ("비예가", "100", "110")


def test_notice_weeks_resume_and_retry_failed(tmp_path):
    today = date(2026, 12, 23)  # 수요일 — 이번 주는 끝난 주로 안 적음

    def answers(op, params):
        if params["inqryBgnDt"].startswith("20261214"):
            return ApiError("공고", "끊김")
        return [notice("N" + params["inqryBgnDt"][:8])]

    first = Fake(answers)
    notes = flb.collect_notices(first, tmp_path, date(2026, 12, 9), today, ["물품"])
    assert len(first.seen) == 3 and any("실패" in n for n in notes)
    again = Fake(lambda op, params: [])
    flb.collect_notices(again, tmp_path, date(2026, 12, 9), today, ["물품"])
    assert [s.split()[-1] for s in again.seen] == ["2026-12-21", "2026-12-14"]  # 끝난 12/07 주는 안 봄
    assert {r["no"] for r in flb.read_jsonl(tmp_path / "lowest_notices.jsonl")} == {"N20261221", "N20261207"}


def test_stops_on_budget_and_quota(tmp_path):
    for error in (flb.Budget(), ApiResultError("공고", "22", "한도")):
        client = Fake(lambda op, params: error)
        notes = flb.collect_notices(client, tmp_path, date(2026, 12, 1), date(2026, 12, 23), ["물품"])
        assert len(client.seen) == 1 and notes
        assert not (tmp_path / "lowest_state.json").exists()


def test_counting_client_counts_retries(monkeypatch):
    def fail(self, *args, **kwargs):
        raise ApiError("공고", "끊김")

    monkeypatch.setattr(flb.DataGoKrClient, "_call_once", fail)
    client = flb.CountingClient(ApiConfig(service_key="k", max_retries=5, retry_delay_sec=0), limit=2)
    try:
        client.fetch_all_pages("u", "op", {}, "l")
    except flb.Budget:
        pass
    else:
        raise AssertionError("호출 수를 넘겨 부름")
    assert client.calls == 2


def test_results_wait_for_recent_empty_and_close_old(tmp_path):
    now = datetime(2026, 12, 23)
    notices = [flb.pick([notice("OLD", opened="2026-10-01 10:00:00")], "물품")[0],
               flb.pick([notice("NEW", opened="2026-12-20 10:00:00")], "물품")[0],
               flb.pick([notice("FUTURE", opened="2026-12-30 10:00:00")], "물품")[0]]
    todo = flb.waiting(notices, [], now)
    assert [n["no"] for n in todo] == ["NEW", "OLD"]
    flb.collect_results(Fake(lambda op, params: []), "u", tmp_path, todo, now)
    assert [r["no"] for r in flb.read_jsonl(tmp_path / "lowest_results.jsonl")] == ["OLD"]


def bidder(rank, amount, biz, clsfc="0", rbid="000", remark="정상"):
    return {"opengRank": str(rank), "bidprcAmt": str(amount), "prcbdrBizno": biz, "bidClsfcNo": clsfc,
            "rbidNo": rbid, "rmrk": remark}


def price(basis, planned, clsfc="0", rbid="000"):
    return {"bssamt": str(basis), "plnprc": str(planned), "bidClsfcNo": clsfc, "rbidNo": rbid}


def test_winners_split_by_class_and_rebid():
    record = {"prices": [price(1000, 990), price(1000, 995, rbid="001"), price(500, 500, clsfc="1")],
              "bidders": [bidder(1, 999, "a"), bidder(1, 900, "a", rbid="001"), bidder(2, 950, "b", rbid="001"),
                          bidder("", 100, "c", rbid="001", remark="규격서평가부적격"),
                          bidder(1, 400, "a", clsfc="1")]}
    first, second = flb.winners(record)
    assert (first["amount"], first["basis"], first["planned"], first["bidders"]) == (900, 1000, 995, 3)
    assert (second["amount"], second["basis"]) == (400, 500)
    assert flb.winners({"bidders": [bidder("", 1, "a", remark="낙찰하한선 미달")]}) == ["하한선 있음"]
    assert flb.winners({"bidders": [bidder(1, 9, "a"), bidder(2, 8, "b")]}) == ["1순위가 최저가 아님"]


def test_report_separates_two_stage():
    base = {"work": "물품", "prices": [price(1000, 1000)], "bidders": [bidder(1, 800, "a")]}
    text = flb.report([{**base, "notice": {"award_method": "최저가낙찰제"}},
                       {**base, "notice": {"award_method": "2단계경쟁 최저가"}}])
    assert "[최저가]" in text and "[규격·2단계]" in text and "80.0" in text
