import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from openpyxl import load_workbook

from webapp.bidlog import BidLog
from webapp.bidnightly import KST, LIVE_FILE, Nightly, watch_items_from_run

OWN = "206-86-36338"


def run_with(*cands):
    return {"candidates": list(cands), "rejected": []}


def cand(no, category="입찰", opening="2026-11-03T11:00:00", kind="본공고"):
    return {"notice_no": no, "notice_ord": "000", "category": category, "kind": kind, "work_type": "공사", "title": f"공고 {no}",
            "demand_institution": "강원도", "deadlines": [["입찰 마감", "2026-11-03T10:00:00"], ["개찰", opening]]}


def record(no, own=True):
    bidders = [{"opengRank": "1", "prcbdrNm": "1등건설", "prcbdrBizno": "111", "bidprcAmt": "88000000", "bidprcrt": "88.1"}]
    if own:
        bidders.append({"opengRank": "3", "prcbdrNm": "(주)지일", "prcbdrBizno": "2068636338", "bidprcAmt": "88100000", "bidprcrt": "88.2"})
    prices = [{"plnprc": "99900000", "bssamt": "100000000", "bsisPlnprc": "99800000", "drwtYn": "Y", "compnoRsrvtnPrceSno": "1"}]
    return {"input": f"{no}-000", "no": no, "ord": "000", "work": "공사", "fetched_at": "2026-11-06T22:00:00",
            "prices": prices, "bidders": bidders, "notice": {"title": f"공고 {no}", "lower_rate": 87.745, "opened_at": "2026-11-03 11:00"}}


class NightlyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.log = BidLog(self.tmp / "data")
        self.run = run_with(cand("R26BK00000001"), cand("R26BK00000002", opening="2026-12-01T11:00:00"),
                            cand("R26BK00000003", category="협상"))
        self.calls = []

        def fetch(client, base, no_input, work):
            self.calls.append(no_input)
            no = no_input.split("-")[0]
            return record(no) if no != "R26BK00000009" else {"input": no_input, "error": "나라장터에서 개찰결과를 찾지 못함"}

        self.night = Nightly(self.tmp / "data", self.log, lambda: self.run, lambda: (object(), "http://x"), OWN,
                             history_dir=self.tmp / "out", archive_dir=self.tmp / "arch", fetch_one=fetch,
                             fill_results=lambda *a, **k: {"fetched": 0, "left": 0})

    def test_watch_only_bid_notices(self):
        nos = [w["no"] for w in watch_items_from_run(self.run)]
        self.assertEqual(nos, ["R26BK00000001", "R26BK00000002"])
        self.assertEqual(watch_items_from_run(self.run)[0]["opening"], "2026-11-03T11:00:00")

    def test_run_collects_opened_only_and_writes_files(self):
        now = datetime(2026, 11, 9, 22, 0, tzinfo=KST)  # 월요일 → 성적표
        out = self.night.run_once(now)
        self.assertEqual(self.calls, ["R26BK00000001-000"])  # 개찰 전(12/01)·협상은 안 받음
        self.assertEqual(out["fetched"], 1)
        lines = (self.tmp / "out" / LIVE_FILE).read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(lines[0])["source"], "후보")
        wb = load_workbook(self.tmp / "arch" / "투찰이력.xlsx")
        self.assertEqual(wb.sheetnames, ["투찰내역", "개찰결과", "대기 중"])
        row = [c.value for c in wb["개찰결과"][2]]
        self.assertIn("1등건설", row)
        self.assertIn(3, row)  # 지일 순위
        self.assertTrue((self.tmp / "arch" / "성적표" / "성적표_2026-11-09.txt").exists())
        # 1시간 안엔 다시 안 돌고, 받은 공고는 다시 안 받음
        self.assertFalse(self.night.due(now + timedelta(minutes=59)))
        self.night.run_once(datetime(2026, 11, 10, 22, 0, tzinfo=KST))
        self.assertEqual(self.calls, ["R26BK00000001-000"])

    def test_gives_up_after_days(self):
        self.run = run_with(cand("R26BK00000009"))
        self.night.run_once(datetime(2026, 11, 6, 22, 0, tzinfo=KST))
        self.assertEqual(self.night.state()["watch"]["R26BK00000009-000"]["status"], "대기")
        self.night.run_once(datetime(2026, 11, 30, 22, 0, tzinfo=KST))
        self.assertEqual(self.night.state()["watch"]["R26BK00000009-000"]["status"], "결과 없음")

    def test_due(self):
        self.assertTrue(self.night.due(datetime(2026, 11, 6, 9, 0, tzinfo=KST)))  # 처음이면 바로
        self.night.run_once(datetime(2026, 11, 6, 9, 0, tzinfo=KST))
        self.assertFalse(self.night.due(datetime(2026, 11, 6, 9, 59, tzinfo=KST)))
        self.assertTrue(self.night.due(datetime(2026, 11, 6, 10, 0, tzinfo=KST)))  # 1시간마다

    def test_no_result_retried_once_a_day(self):
        self.run = run_with(cand("R26BK00000009"))
        self.night.run_once(datetime(2026, 11, 6, 9, 0, tzinfo=KST))
        self.night.run_once(datetime(2026, 11, 6, 10, 0, tzinfo=KST))  # 결과 없는 공고를 1시간 뒤 또 묻지 않음
        self.assertEqual(self.night.state()["watch"]["R26BK00000009-000"]["tries"], 1)
        self.night.run_once(datetime(2026, 11, 7, 9, 0, tzinfo=KST))
        self.assertEqual(self.night.state()["watch"]["R26BK00000009-000"]["tries"], 2)

    def test_bidlog_notices_watched(self):
        self.run = run_with()
        self.log.add({"noticeNo": "R26BK00000005", "bid": 100000000})
        self.night.run_once(datetime.now(KST) + timedelta(days=2))  # 기록 시각 = 지금(add가 정함), 개찰 = 다음 날
        self.assertEqual(self.calls, ["R26BK00000005-000"])
        self.assertEqual(json.loads((self.tmp / "out" / LIVE_FILE).read_text(encoding="utf-8"))["source"], "투찰")


class OffsetLinesTest(unittest.TestCase):
    """11/30 사용자 '조금 낮추라는 게 어느 정도야': 성적표 투찰 방향은 폭별 다시 순위 숫자(11/30 NAS 자료 모양)."""
    GRID = {-0.5: (0, 0, 12), -0.25: (0, 1, 14), -0.2: (2, 2, 16), -0.15: (1, 2, 16), -0.1: (1, 3, 17), 0.0: (1, 2, 17),
            0.2: (2, 3, 20), 0.25: (2, 3, 21), 0.3: (1, 2, 21)}

    def off(self, **kw):
        grid = [{"d": d, "wins": w, "top5": t, "pass": p, "n": 24} for d, (w, t, p) in sorted(self.GRID.items())]
        return {"n": 24, "min": 30, "best": 0.25, "grid": grid, "ok": False,
                "holdout": {"pick": 0.2, "trainN": 12, "testN": 12, "better": False}, **kw}

    def test_lines_show_numbers_not_guess(self):
        from webapp.bidnightly import offset_lines
        text = "\n".join(offset_lines(self.off()))
        self.assertIn("지금: 1순위 1 · 5위 안 2 · 하한선 통과 17", text)
        self.assertIn("−0.20%p 낮추기: 1순위 2 · 5위 안 2 · 하한선 통과 16", text)
        self.assertIn("+0.25%p 높이기: 1순위 2 · 5위 안 3 · 하한선 통과 21", text)
        self.assertIn("−0.25%p부터는 1순위 0건", text)
        self.assertIn("→ +0.25%p 후보, 확정 전 (개찰 24 / 30건 · 최근 12건에선 효과 없음)", text)
        self.assertEqual(offset_lines(None), [])
        self.assertIn("기준 사정률 +0.25%p 제안", offset_lines(self.off(ok=True, n=30))[-1])
        self.assertIn("지금 수준 유지", offset_lines(self.off(best=0.0))[-1])   # 후보는 rate_offsets가 고른 폭 하나로(화면과 같게)

    def test_weekly_report_uses_saved_bidder_lists(self):
        """연결 경로: Nightly.weekly_report → 기록의 업체 목록 → rate_offsets → 성적표 글(가짜 없이)."""
        tmp = Path(tempfile.mkdtemp())
        log = BidLog(tmp / "data")
        e = log.add({"noticeNo": "R26BK00000001", "bid": 89_550_000, "basis": 100_000_000, "rate": 100.0, "lowerRate": 90.0})
        log.set_result(e["id"], {"status": "완료", "plannedPrice": 99_500_000, "aValue": 0, "own": None,
                                 "bidders": [{"rank": 1, "amount": 89_000_000, "remark": ""}, {"rank": 2, "amount": 91_000_000, "remark": ""}]})
        night = Nightly(tmp / "data", log, lambda: run_with(), lambda: (object(), "http://x"), OWN,
                        history_dir=tmp / "out", archive_dir=tmp / "arch")
        text = night.weekly_report({}, datetime(2026, 11, 30, 22, 0, tzinfo=KST)).read_text(encoding="utf-8-sig")
        self.assertIn("기준 사정률 폭별 다시 순위 (업체 목록 있는 개찰 1건)", text)
        self.assertIn("지금: 1순위", text)

    def test_report_replaces_guess_keeps_fact(self):
        from unittest import mock

        from webapp import bidnightly
        with mock.patch("webapp.devanalysis.rate_offsets", return_value=self.off()), \
             mock.patch.object(bidnightly, "direction", return_value=["개찰 24건 중 하한선 통과 17건",
                                                                     "→ 기준 사정률을 조금 낮추는 쪽: 통과한 투찰 대부분이 1위보다 비쌈"]):
            text = bidnightly.build_report([], [], {}, datetime(2026, 11, 30, 22, 0, tzinfo=KST), bidders_of=lambda _id: [])
        self.assertNotIn("조금 낮추는 쪽", text)
        self.assertIn("통과한 투찰 대부분이 1위보다 비쌈", text)
        self.assertIn("+0.25%p 높이기", text)
        # 폭별 다시 순위가 실패해도 성적표는 예전 글로(실패하면 매시간 다시 실패하던 것 — 11/30 교차 검증)
        with mock.patch("webapp.devanalysis.rate_offsets", side_effect=ValueError("이상한 기록")), \
             self.assertLogs("webapp.bidnightly", level="ERROR"):
            text = bidnightly.build_report([], [], {}, datetime(2026, 11, 30, 22, 0, tzinfo=KST), bidders_of=lambda _id: [])
        self.assertIn("■ 투찰 경향 보정 방향", text)


if __name__ == "__main__":
    unittest.main()
