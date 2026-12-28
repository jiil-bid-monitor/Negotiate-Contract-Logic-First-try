"""투찰내역 개찰 결과(2026-11-06) — 지일 순위·1순위 업체·실제 사정률 요약과 받기 규칙."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from nego.bidprice import Bidder, BidResult
from webapp.bidlog import BidLog
from webapp.bidresult import fill_results, needs_fetch, summarize

KST = timezone(timedelta(hours=9))
OWN = "206-86-36338"


def result(bidders, planned=192_950_000, basis=193_283_304, error=None):
    r = BidResult("R26BK01810177", "000", "태백", "공사", "태백시", None, 89.745, basis_amount=basis, planned_price=planned)
    r.bidders, r.error = bidders, error
    return r


BIDDERS = [Bidder(1, "가나건설", "111-11-11111", 173_200_000, 89.81, ""),
           Bidder(2, "다라전기", "222-22-22222", 173_210_000, 89.82, ""),
           Bidder(3, "(주)지일", "2068636338", 173_500_000, 89.95, ""),
           Bidder(None, "마바", "333-33-33333", 170_000_000, 88.0, "낙찰하한선미달")]


class TestSummarize(unittest.TestCase):
    def test_complete(self):
        s = summarize(result(BIDDERS), {"rate": 100.55}, OWN)
        self.assertEqual(s["status"], "완료")
        self.assertEqual((s["own"]["rank"], s["bidderCount"]), (3, 4))      # 사업자번호는 숫자만 맞춰 찾음
        self.assertEqual(s["winner"]["name"], "가나건설")
        self.assertEqual(s["gapToWinner"], 300_000)
        self.assertAlmostEqual(s["assessmentRate"], 99.8275, places=3)
        self.assertAlmostEqual(s["rateDiff"], 100.55 - 99.8275, places=3)

    def test_not_opened_error_and_no_own(self):
        self.assertEqual(summarize(result([]), {}, OWN)["status"], "개찰 전")
        self.assertEqual(summarize(result([], error="조회 실패"), {}, OWN)["status"], "오류")
        s = summarize(result(BIDDERS[:2]), {}, OWN)
        self.assertIsNone(s["own"])
        self.assertNotIn("rateDiff", s)

    def test_recorded_amount_differs_is_comparison(self):
        """11/13 사용자 요청: 외주 금액(미달)으로 투찰하고 계산기 추천 금액을 기록 → 비교 기록, 기록 금액이면 몇 등·하한가와 차이."""
        own_under = [Bidder(1, "가나건설", "111-11-11111", 173_200_000, 89.81, ""),
                     Bidder(2, "다라전기", "222-22-22222", 173_210_000, 89.82, ""),
                     Bidder(None, "(주)지일", "2068636338", 172_000_000, 89.0, "낙찰하한선미달"),
                     Bidder(None, "마바", "333-33-33333", 170_000_000, 88.0, "낙찰하한선미달")]
        entry = {"bid": 173_205_000, "lowerRate": 89.745, "aValue": 0}
        s = summarize(result(own_under), entry, OWN)
        sim = s["recorded"]
        floor = 173_162_978  # 192,950,000 × 89.745% = 173,162,977.5 → 올림
        self.assertEqual(sim["floor"], floor)
        self.assertEqual(sim["rank"], 2)                      # 가나건설(173,200,000)만 더 쌈
        self.assertEqual(sim["gapToFloor"], 173_205_000 - floor)
        self.assertEqual(sim["gapToWinner"], 5_000)
        self.assertEqual(sim["ownAmount"], 172_000_000)
        under = summarize(result(own_under), {**entry, "bid": 171_000_000}, OWN)["recorded"]
        self.assertEqual(under["rank"], -1)                   # 하한가 아래 — 지일 실제 줄은 빼고 마바(170,000,000)보다 위라 -1
        self.assertNotIn("recorded", summarize(result(own_under), {**entry, "bid": 172_000_000}, OWN))  # 같은 금액 = 실제 투찰 기록

    def test_outsource_amount_compared(self):
        """11/16 사용자 요청: 외주 추천 금액도 기록 — 그 금액이면 몇 등인지 웹앱 금액과 나란히."""
        bidders = [Bidder(1, "가나건설", "111-11-11111", 173_200_000, 89.81, ""),
                   Bidder(2, "다라전기", "222-22-22222", 173_210_000, 89.82, ""),
                   Bidder(None, "마바", "333-33-33333", 170_000_000, 88.0, "낙찰하한선미달")]
        entry = {"bid": 173_205_000, "outsource": 171_000_000, "lowerRate": 89.745, "aValue": 0}
        s = summarize(result(bidders), entry, OWN)
        self.assertEqual(s["recorded"]["rank"], 2)    # 웹앱 금액
        self.assertEqual(s["outsource"]["rank"], -1)  # 외주 금액은 하한가 아래 — 마바보다 위라 -1
        self.assertEqual(s["outsource"]["amount"], 171_000_000)
        self.assertNotIn("outsource", summarize(result(bidders), {**entry, "outsource": None}, OWN))

    def test_outsource_added_after_opening_recomputed(self):
        log = BidLog(Path(tempfile.mkdtemp()))
        e = log.add({"noticeNo": "R26BK01824015", "bid": 173_205_000, "lowerRate": 89.745})
        bidders = [Bidder(1, "가나건설", "111-11-11111", 173_200_000, 89.81, ""), Bidder(2, "다라전기", "222-22-22222", 173_210_000, 89.82, "")]
        fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result(bidders))
        self.assertNotIn("outsource", log.entries()[0]["result"])
        row = log.update(e["id"], {"outsource": "173,195,000"})   # 개찰 뒤에 '고치기'로 넣음
        self.assertEqual(row["outsource"], 173_195_000)
        self.assertEqual(row["result"]["outsource"]["rank"], 1)
        self.assertNotIn("outsource", log.update(e["id"], {"outsource": ""})["result"])
        head, rows = log.table()
        self.assertIn("외주 금액", head)

    def test_actual_amount_fills_empty_outsource(self):
        """11/20 사용자 요청: 외주 금액 칸이 빈 기록인데 지일 실제 투찰 금액이 웹앱 금액과 다르면 그 금액이 외주 추천 금액 —
        외주 금액 칸에 넣고 외주 순위도 셈. 같으면 그대로, 담당자가 지운 뒤엔 다시 안 넣음."""
        log = BidLog(Path(tempfile.mkdtemp()))
        e = log.add({"noticeNo": "R26BK01815406", "bid": 105_425_350, "lowerRate": 89.745})
        same = log.add({"noticeNo": "R26BK01824015", "bid": 173_200_000, "lowerRate": 89.745})
        bidders = lambda amt: [Bidder(1, "가나건설", "111-11-11111", 106_056_000, 90.49, ""),  # noqa: E731
                               Bidder(None, "지일", OWN, amt, 88.8, "낙찰하한선미달")]
        fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result(bidders(104_106_058 if n.notice_no == "R26BK01815406" else 173_200_000)))
        rows = {r["id"]: r for r in log.entries()}
        self.assertEqual(rows[e["id"]]["outsource"], 104_106_058)
        self.assertEqual(rows[e["id"]]["actual"], "out")
        self.assertIn("outsource", rows[e["id"]]["result"])
        self.assertIsNone(rows[same["id"]].get("outsource"))     # 웹앱 금액으로 냈으면 그대로
        log.update(e["id"], {"outsource": ""})                     # 담당자가 지우면
        fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result(bidders(104_106_058)))
        self.assertIsNone({r["id"]: r for r in log.entries()}[e["id"]].get("outsource"))  # 다시 안 넣음

    def test_actual_side(self):
        """11/16 사용자 요청: 개찰 결과의 지일 실제 금액으로 웹앱·외주 중 어느 금액으로 투찰했는지."""
        from webapp.bidlog import actual_side
        done = lambda amt: {"status": "완료", "own": {"amount": amt} if amt else None}  # noqa: E731
        e = {"bid": 100, "outsource": 90}
        self.assertIsNone(actual_side({**e, "result": {"status": "개찰 전"}}))
        self.assertEqual(actual_side({**e, "result": done(90)}), "외주 금액")
        self.assertEqual(actual_side({**e, "result": done(100)}), "웹앱 금액")
        self.assertEqual(actual_side({**e, "result": done(95)}), "다른 금액 (95원)")
        self.assertEqual(actual_side({**e, "result": done(None)}), "투찰 안 함")
        self.assertEqual(actual_side({**e, "actual": "out", "result": None}), "외주 금액(예정)")

    def test_actual_choice_recorded_and_edited(self):
        log = BidLog(Path(tempfile.mkdtemp()))
        e = log.add({"noticeNo": "R26BK01824934", "bid": 197_347_031, "outsource": 195_711_831, "actual": "out"})
        self.assertEqual(e["actual"], "out")
        self.assertEqual(log.add({"noticeNo": "R26BK01824934", "bid": 1})["actual"], "web")   # 고르지 않으면 투찰금액
        with self.assertRaises(ValueError):
            log.add({"noticeNo": "R26BK01824934", "bid": 1, "actual": "out"})               # 외주 금액 없이 외주는 못 고름
        self.assertEqual(log.update(e["id"], {"actual": "web"})["actual"], "web")
        log.update(e["id"], {"actual": "out"})
        self.assertEqual(log.update(e["id"], {"outsource": ""})["actual"], "web")       # 외주 금액을 지우면 투찰금액 쪽으로

    def test_needs_fetch(self):
        now = datetime(2026, 11, 6, 12, tzinfo=KST)
        self.assertTrue(needs_fetch({}, now))
        self.assertFalse(needs_fetch({"result": {"status": "완료", "fetchedAt": now.isoformat()}}, now))
        self.assertFalse(needs_fetch({"result": {"status": "개찰 전", "fetchedAt": (now - timedelta(minutes=30)).isoformat()}}, now))
        self.assertTrue(needs_fetch({"result": {"status": "개찰 전", "fetchedAt": (now - timedelta(hours=2)).isoformat()}}, now))


class TestFill(unittest.TestCase):
    def test_fill_saves_and_skips_done(self):
        log = BidLog(Path(tempfile.mkdtemp()))
        a = log.add({"noticeNo": "R26BK01810177", "bid": 173_500_000, "rate": 100.55, "workType": "공사"})
        b = log.add({"noticeNo": "R26BK01799159", "bid": 450_000_000})  # 업무 모름 — 공사·용역·물품 순으로
        calls = []

        def fake(client, base, notice):
            calls.append((notice.notice_no, notice.work_type))
            if notice.notice_no == "R26BK01799159" and notice.work_type != "용역":
                return result([])
            return result(BIDDERS)

        self.assertEqual(fill_results(log, None, "u", OWN, fetch=fake), {"fetched": 2, "left": 0})
        self.assertIn(("R26BK01799159", "공사"), calls)
        self.assertIn(("R26BK01799159", "용역"), calls)
        rows = {r["id"]: r for r in log.entries()}
        self.assertEqual(rows[a["id"]]["result"]["own"]["rank"], 3)
        calls.clear()
        self.assertEqual(fill_results(log, None, "u", OWN, fetch=fake)["fetched"], 0)   # 완료는 다시 안 받음
        self.assertEqual(fill_results(log, None, "u", OWN, ids=[a["id"]], force=True, fetch=fake)["fetched"], 1)
        self.assertIn("1순위 업체", log.csv())

    def test_completed_without_bidder_list_refetched_once(self):
        """11/27: 투찰 업체 목록 저장 전에 받은 '완료' 결과는 다시 받아 목록을 채움. 다시 받기가 실패해도 받아 둔 결과는
        안 지우고(지우면 다음에 '새 결과' 알림이 또 감), 3번 실패하면 그만."""
        log = BidLog(Path(tempfile.mkdtemp()))
        a = log.add({"noticeNo": "R26BK01810177", "title": "태백 통신공사", "bid": 173_500_000, "rate": 100.55, "workType": "공사"})
        sent = []
        fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result(BIDDERS), notify=sent.append)
        log._bidders_path(a["id"]).unlink()   # 예전(목록 저장 전) 결과처럼
        fail = lambda c, b, n: result([], error="하루 한도")  # noqa: E731
        for _ in range(3):
            self.assertEqual(fill_results(log, None, "u", OWN, fetch=fail, notify=sent.append)["fetched"], 1)
            self.assertEqual(log.entries()[0]["result"]["own"]["rank"], 3)       # 받아 둔 결과 그대로
        self.assertEqual(fill_results(log, None, "u", OWN, fetch=fail)["fetched"], 0)   # 3번 실패 — 그만
        self.assertEqual(len(sent), 1)                                            # 알림은 처음 한 번만
        log.set_result_field(a["id"], "biddersTries", 0)
        self.assertEqual(fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result(BIDDERS), notify=sent.append)["fetched"], 1)
        self.assertEqual(len(log.bidders(a["id"])), 4)
        self.assertEqual(len(sent), 1)
        self.assertEqual(fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result(BIDDERS))["fetched"], 0)   # 목록이 생기면 또 안 받음

    def test_nas_combined_log_fills_result_fields(self):
        """NAS(서버 PC 사본 + NAS 기록) — 결과 칸 채우기가 멈추지 않음, 사본 기록의 외주 금액은 서버 PC 값 그대로(11/27 교차 검증)."""
        from webapp.bidlogpull import CombinedLog, MirrorLog
        root = Path(tempfile.mkdtemp())
        mirror = MirrorLog(root / "mirror")
        mirror.replace_from([{"id": "m1", "noticeNo": "R26BK01810177", "title": "태백", "bid": 173_000_000, "rate": 100.55,
                              "lowerRate": 89.745, "workType": "공사", "recordedAt": "2026-11-20T10:00:00"}])
        log = CombinedLog(BidLog(root / "own"), mirror)
        fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result(BIDDERS))
        e = log.entries()[0]
        self.assertEqual(e["result"]["status"], "완료")
        self.assertFalse(e.get("outsource"))

    def test_new_result_notified_once(self):
        """11/24 사용자: 개찰 결과가 처음 '완료'가 될 때만 한 통 — 개찰 전·다시 받기는 안 보냄."""
        log = BidLog(Path(tempfile.mkdtemp()))
        a = log.add({"noticeNo": "R26BK01810177", "title": "태백 통신공사", "bid": 173_500_000, "workType": "공사"})
        sent, bidders = [], []
        fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result(bidders), notify=sent.append)
        self.assertEqual(sent, [])                                  # 개찰 전
        bidders[:] = BIDDERS
        fill_results(log, None, "u", OWN, ids=[a["id"]], force=True, fetch=lambda c, b, n: result(bidders), notify=sent.append)
        self.assertEqual(sent, [["• 태백 통신공사 — 3등 / 4곳 · 1위와 300,000원 차"]])
        fill_results(log, None, "u", OWN, ids=[a["id"]], force=True, fetch=lambda c, b, n: result(bidders), notify=sent.append)
        self.assertEqual(len(sent), 1)                              # 이미 완료 — 다시 안 보냄

    def test_times_saved_and_filled(self):
        """투찰 마감·개찰 일시(11/10) — 기록할 때 저장, 예전 기록은 '개찰 전'이면 공고에서 찾아 채움."""
        log = BidLog(Path(tempfile.mkdtemp()))
        new = log.add({"noticeNo": "R26BK01810177", "bid": 1, "workType": "공사",
                       "openingAt": "2026-11-10 11:00:00", "closingAt": "2026-11-10 10:00:00"})
        old = log.add({"noticeNo": "R26BK01799159", "bid": 1, "workType": "용역"})
        rows = log._read()
        for r in rows:   # 11/10 전 기록 흉내 — 두 칸이 아예 없음
            if r["id"] == old["id"]:
                r.pop("openingAt"); r.pop("closingAt")
        log._write(rows)
        asked = []

        def look(client, entry):
            asked.append(entry["noticeNo"])
            return {"openingAt": "2026-11-13 11:00:00", "closingAt": "2026-11-13 10:00:00"}

        fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result([]), times=look)
        got = {r["id"]: r for r in log.entries()}
        self.assertEqual(got[new["id"]]["closingAt"], "2026-11-10 10:00:00")   # 이미 있으면 안 찾음
        self.assertEqual((got[old["id"]]["openingAt"], got[old["id"]]["closingAt"]), ("2026-11-13 11:00:00", "2026-11-13 10:00:00"))
        self.assertEqual(asked, ["R26BK01799159"])
        fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result([]), times=look)
        self.assertEqual(asked, ["R26BK01799159"])   # 한 번 찾은 기록은 다시 안 찾음

    def test_times_filled_without_refetch(self):
        """결과를 다시 받을 때(1시간)가 아니어도 '개찰 전'인데 아직 안 찾아본 기록은 바로 채움(오늘 기록 — 개찰만 있음)."""
        log = BidLog(Path(tempfile.mkdtemp()))
        e = log.add({"noticeNo": "R26BK01799159", "bid": 1, "openingAt": "2026-11-13 11:00:00"})
        rows = log._read(); rows[0].pop("closingAt"); log._write(rows)
        log.set_result(e["id"], {"status": "개찰 전", "fetchedAt": datetime.now(KST).isoformat()})
        got = fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result([]),
                           times=lambda c, x: {"openingAt": "", "closingAt": "2026-11-13 10:00:00"})
        self.assertEqual(got["fetched"], 0)
        r = log.entries()[0]
        self.assertEqual((r["openingAt"], r["closingAt"]), ("2026-11-13 11:00:00", "2026-11-13 10:00:00"))  # 빈 값으로 안 덮음
    def test_contract_method_filled_for_old_records(self):
        """11/13 사용자 요청: 투찰내역에 계약방법(수의·지명 등) — 예전 기록은 공고에서 한 번 찾아 채움(결과 상태와 무관)."""
        log = BidLog(Path(tempfile.mkdtemp()))
        e = log.add({"noticeNo": "R26BK01803233", "bid": 1, "workType": "공사", "openingAt": "x", "closingAt": "y"})
        rows = log._read(); rows[0].pop("contractMethod", None); log._write(rows)
        log.set_result(e["id"], {"status": "완료", "fetchedAt": datetime.now(KST).isoformat()})
        asked = []

        def look(client, entry):
            asked.append(entry["noticeNo"])
            return {"openingAt": "", "closingAt": "", "contractMethod": "수의계약"}
        fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result([]), times=look)
        r = log.entries()[0]
        self.assertEqual((r["contractMethod"], r["openingAt"], r["closingAt"]), ("수의계약", "x", "y"))
        fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result([]), times=look)
        self.assertEqual(asked, ["R26BK01803233"])   # 한 번만
        self.assertIn("계약방법", log.csv())

    def test_bidders_saved_apart(self):
        """투찰 업체 전부(11/10) — 기록 파일 밖에 따로 저장, 지일 줄 표시, 지우면 같이 지움."""
        log = BidLog(Path(tempfile.mkdtemp()))
        a = log.add({"noticeNo": "R26BK01810177", "bid": 1, "workType": "공사"})
        self.assertIsNone(log.bidders(a["id"]))
        fill_results(log, None, "u", OWN, fetch=lambda c, b, n: result(BIDDERS))
        res = log.entries()[0]["result"]
        self.assertNotIn("bidders", res)                      # 목록 응답은 가볍게
        self.assertEqual(res["bidderListCount"], 4)
        got = log.bidders(a["id"])
        self.assertEqual([b["name"] for b in got], ["가나건설", "다라전기", "(주)지일", "마바"])
        self.assertEqual([b.get("own", False) for b in got], [False, False, True, False])
        self.assertNotIn("bidders", log.path.read_text(encoding="utf-8"))
        log.delete(a["id"])
        self.assertIsNone(log.bidders(a["id"]))

    def test_own_under_rank(self):
        """지일이 미달이면 미달 업체 중 금액이 큰 순서로 -N등(11/10)."""
        bidders = BIDDERS[:2] + [Bidder(None, "갑", "9", 171_000_000, 88.5, "낙찰하한선미달"),
                                 Bidder(None, "(주)지일", "2068636338", 170_500_000, 88.4, "낙찰하한선미달"),
                                 Bidder(None, "을", "8", 169_000_000, 88.0, "낙찰하한선미달")]
        s = summarize(result(bidders), {}, OWN)
        self.assertEqual((s["own"]["rank"], s["own"]["underRank"]), (None, -2))
        self.assertIsNone(summarize(result(BIDDERS), {}, OWN)["own"]["underRank"])   # 순위 있으면 없음

    def test_net_cost_under_rank(self):
        """순공사원가 98% 미만도 선 아래 — 하한선 미달과 함께 금액 큰 순 -N등, 예가초과는 안 셈(12/28)."""
        bidders = [Bidder(1, "가나건설", "1", 182_000_000, 94.8, ""),
                   Bidder(None, "넘", "2", 200_000_000, 104.0, "예가초과"),
                   Bidder(None, "갑", "3", 180_000_000, 93.3, "순공사원가98%미만"),
                   Bidder(None, "(주)지일", "2068636338", 176_000_000, 91.2, "순공사원가98%미만"),
                   Bidder(None, "을", "4", 169_000_000, 88.0, "낙찰하한선미달")]
        entry = {"bid": 176_000_000, "outsource": 176_000_000, "lowerRate": 88.745, "basis": 193_283_304}
        s = summarize(result(bidders), entry, OWN)
        self.assertEqual((s["own"]["rank"], s["own"]["underRank"]), (None, -2))
        self.assertEqual((s["outsource"]["rank"], s["outsource"]["net"]), (-2, True))   # 하한선은 넘어도 순위를 주지 않음
        other = summarize(result(bidders), {**entry, "bid": 181_000_000}, OWN)["recorded"]
        self.assertEqual(other["rank"], 1)
        low = summarize(result(bidders), {**entry, "bid": 165_000_000}, OWN)["recorded"]
        self.assertNotIn("net", low)   # 하한선 아래는 하한선 미달
        self.assertLess(low["rank"], 0)

    def test_saved_result_gets_net_cost_rank(self):
        """이미 저장된 결과(underRank 없음으로 남음)도 다시 세어 채움."""
        bidders = [Bidder(1, "가나건설", "1", 182_000_000, 94.8, ""),
                   Bidder(None, "(주)지일", "2068636338", 176_000_000, 91.2, "순공사원가98%미만")]
        log = BidLog(Path(tempfile.mkdtemp()) / "bid_log.json")
        e = log.add({"noticeNo": "R26BK00000001", "bid": 176_000_000, "lowerRate": 88.745, "workType": "공사"})
        res = summarize(result(bidders), e, OWN)
        res["own"]["underRank"] = None
        log.set_result(e["id"], res)
        fill_results(log, None, "u", OWN, fetch=lambda c, b, n: self.fail("다시 받지 않음"), times=lambda c, x: {})
        self.assertEqual(log.entries()[0]["result"]["own"]["underRank"], -1)


if __name__ == "__main__":
    unittest.main()


class RealFetchNoticeTest(unittest.TestCase):
    """11/11 서버 오류: 투찰내역 결과 받기가 넘기는 SimpleNamespace엔 contract_method가 없어 fetch_result가 멈췄음."""

    def test_fetch_result_accepts_minimal_notice(self):
        from types import SimpleNamespace

        from nego.bidprice import fetch_result

        class Client:
            def fetch_all_pages(self, *a, **k):
                return []

        notice = SimpleNamespace(notice_no="R26BK00000001", notice_ord="000", title="가상", work_type="공사",
                                 demand_institution="", notice_institution="", opening_at=None, raw={})
        res = fetch_result(Client(), "u", notice)
        self.assertEqual((res.notice_no, res.contract_method), ("R26BK00000001", ""))


class TestEffectiveOwn(unittest.TestCase):
    def test_comparison_record_uses_recorded_amount(self):
        """11/13 사용자 요청: 비교 기록은 등수·투찰률도 웹앱 기록 금액 기준(성적표 등수도)."""
        from webapp.bidnightly import _rank_text
        from webapp.bidresult import effective_own
        res = {"status": "완료", "bidderCount": 445, "own": {"rank": None, "underRank": -369, "amount": 104_106_058},
               "recorded": {"amount": 105_425_350, "rank": -12, "bidRate": 89.96, "gapToWinner": -630_650}}
        own = effective_own(res)
        self.assertEqual((own["rank"], own["underRank"], own["amount"]), (None, -12, 105_425_350))
        self.assertIn("웹앱 기록 금액 기준", _rank_text({"result": res}))
        res["recorded"]["rank"] = 3
        self.assertEqual(_rank_text({"result": res}), "3위 / 445곳 · 웹앱 기록 금액 기준")
        self.assertEqual(effective_own({"own": {"rank": 2}})["rank"], 2)   # 비교 기록이 아니면 실제 투찰
