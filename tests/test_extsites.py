"""나라장터 밖 입찰 사이트 공고 (2026-12-16) — nego/extsites.py. 사이트는 부르지 않는다(응답 모양은 12/16 실응답 그대로).

    python -m unittest tests.test_extsites -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nego import extsites, scope  # noqa: E402
from nego.attachment_sources import attachments_for  # noqa: E402
from nego.config import load_config  # noqa: E402
from nego.models import Notice  # noqa: E402
from nego.pipeline import RunStats, build_candidates  # noqa: E402
from nego.repository import JsonlRepository  # noqa: E402

D2B_FACILITY = {
    "baseAmnt": "298333000", "bidPartcptRegistClosDt": "202612151300", "bidStle": "전자입찰", "biddocPresentnClosDt": "202612161300",
    "busiDivs": "공사", "cntrctMth": "제한경쟁", "cntrwkNm": "00부대 안보교육관 신축(통신공사)", "cntrwkNo": "2026-20114",
    "g2bPblancNo": "2026LHQ02112026-20114", "g2bPblancOdr": "01", "opengDt": "202612161330", "ornt": "제2작전사령부",
    "orntCode": "LHQ", "pblancDate": "20261201", "pblancNo": "LHQ0211", "pblancOdr": "1", "pblancSe": "정상공고", "pblancYear": "2026",
}
D2B_DOMESTIC = {
    "bidNm": "체험관 전시물 제작 설치", "bsicExpt": "108363720", "busiDivs": "용역", "cntrctMth": "협상에의한계약(전자)",
    "dcsNo": "39791", "demandYear": "2026", "g2bPblancNo": "2026UMM006839791", "g2bPblancOdr": "02", "ornt": "국군재정관리단",
    "orntCode": "UMM", "pblancDate": "20261215", "pblancNo": "UMM0068", "pblancOdr": "2", "pblancSe": "재공고",
    "bidPartcptRegistClosDt": "202612221000", "biddocPresentnClosDt": "202612231000", "opengDt": "202612231030",
}
KEPCO_REC = {
    "announceNo": "E082600476", "announceName": "[당진발전본부] 2027년도 홍보관 전시물 제작", "departmentFullPath": "한국동서발전(주) 당진발전본부 계약부",
    "rfxType": "ServiceBid", "bidType": "Nego", "endRequestDate": "2026-12-23T10:00:00.000+09:00",
    "startProposalDate": "2026-12-23T10:00:00.000+09:00", "endProposalDate": "2026-12-28T10:00:00.000+09:00",
    "announceDate": "2026-12-16T00:00:00.000+09:00", "presumedprice": "152994000",
}
KWATER_ROW = {
    "tndrPblancDe": "20261216", "tndrPbanno": "B5202604426", "tndrPblancNm": "본관 화장실 위생배관 및 환기설비 개선 설계용역",
    "ctrmthdCdNm": "소액전자", "tndrStat": "참가신청", "cntrctDivNm": "용역", "tndrPblancEnddt": "20261223",
    "cntrctDeptNm": "재무관리처", "rqestAmt": 137470000,
}


class TestMapping(unittest.TestCase):
    def test_d2b_facility(self):
        n = extsites.d2b_notice(D2B_FACILITY, "cntrwkNm", "baseAmnt")
        self.assertEqual((n.work_type, n.notice_no, n.notice_ord), ("공사", "2026LHQ02112026-20114", "001"))
        self.assertEqual((n.posted_at, n.bid_deadline, n.opening_at), ("2026-12-01 00:00:00", "2026-12-16 13:00:00", "2026-12-16 13:30:00"))
        self.assertEqual(n.assigned_budget, 298333000)
        self.assertEqual(scope.bid_category(n), scope.CATEGORY_BID)
        self.assertEqual(n.linked_system["name"], "국방전자조달")
        self.assertTrue(n.linked_system["url"].startswith("https://www.d2b.go.kr/peb/"))

    def test_d2b_negotiation_and_re_notice(self):
        n = extsites.d2b_notice(D2B_DOMESTIC, "bidNm", "bsicExpt")
        self.assertEqual(scope.bid_category(n), scope.CATEGORY_NEGOTIATED)
        self.assertTrue(scope.is_re_notice(n))

    def test_d2b_cancelled_and_designated_follow_scope(self):
        cancelled = extsites.d2b_notice({**D2B_FACILITY, "pblancSe": "취소공고"}, "cntrwkNm", "baseAmnt")
        self.assertTrue(scope.is_cancelled(cancelled))
        designated = extsites.d2b_notice({**D2B_FACILITY, "cntrctMth": "지명경쟁"}, "cntrwkNm", "baseAmnt")
        self.assertIsNone(scope.bid_category(designated))

    def test_kepco(self):
        n = extsites.kepco_notice(KEPCO_REC)
        self.assertEqual((n.source, n.notice_institution, n.work_type), ("한국전력공사", "한국동서발전(주)", "공사"))
        self.assertEqual(scope.bid_category(n), scope.CATEGORY_NEGOTIATED)
        self.assertEqual((n.estimated_price, n.bid_deadline), (152994000, "2026-12-28 10:00:00"))
        self.assertEqual(extsites.kepco_notice({**KEPCO_REC, "rfxType": "ProductBid"}).work_type, "물품")

    def test_kwater_small_amount_is_private_and_deadline_end_of_day(self):
        n = extsites.kwater_notice(KWATER_ROW)
        self.assertEqual(scope.bid_category(n), scope.CATEGORY_PRIVATE)
        self.assertEqual(n.bid_deadline, "2026-12-23 23:59:00")
        self.assertIn("tndrPbanno=" + KWATER_ROW["tndrPbanno"], n.detail_url)
        self.assertEqual(n.linked_system["url"], n.detail_url)
        self.assertEqual(extsites.kwater_notice({**KWATER_ROW, "cntrctDivNm": "내자"}).work_type, "물품")



class TestD2bKey(unittest.TestCase):
    def test_encoded_and_decoded_keys_both_work(self):
        from nego.http_client import ApiConfig
        seen = []
        with mock.patch.object(extsites, "DataGoKrClient") as client:
            client.side_effect = lambda cfg: seen.append(cfg.service_key) or mock.Mock(fetch_all_pages=lambda *a: [])
            for key in ("ab%2Bc%3D", "ab+c="):
                with mock.patch.dict("os.environ", {"D2B_SERVICE_KEY": key}):
                    extsites.fetch_d2b(ApiConfig(service_key="nara"), datetime(2026, 12, 15), datetime(2026, 12, 16))
        self.assertEqual(seen, ["ab+c=", "ab+c="])

class TestCollect(unittest.TestCase):
    def test_one_site_failing_keeps_others_and_zero_rows_warns(self):
        good = [extsites.kwater_notice(KWATER_ROW)]
        with mock.patch.object(extsites, "fetch_d2b", side_effect=RuntimeError("사이트 바뀜")), \
                mock.patch.object(extsites, "fetch_kepco", return_value=[]), \
                mock.patch.object(extsites, "fetch_kwater", return_value=good):
            notices, counts, errors = extsites.collect(None, datetime(2026, 12, 14), datetime(2026, 12, 16, 9))
        self.assertEqual(notices, good)
        self.assertEqual(counts, {"한국전력공사": 0, "한국수자원공사": 1})
        self.assertIn("사이트 바뀜", errors["국방전자조달"])
        self.assertIn("0건", errors["한국전력공사"])

    def test_zero_rows_on_weekend_only_is_quiet(self):
        with mock.patch.object(extsites, "fetch_d2b", return_value=[]), \
                mock.patch.object(extsites, "fetch_kepco", return_value=[]), \
                mock.patch.object(extsites, "fetch_kwater", return_value=[]):
            _, _, errors = extsites.collect(None, datetime(2026, 12, 19), datetime(2026, 12, 20, 23))  # 토·일
        self.assertEqual(errors, {})

    def test_skipped_site_not_called_and_not_warned(self):
        with mock.patch.dict("os.environ", {"EXTSITES_SKIP": "한국전력공사"}), \
                mock.patch.object(extsites, "fetch_d2b", return_value=[]), \
                mock.patch.object(extsites, "fetch_kepco", side_effect=AssertionError("불리면 안 됨")), \
                mock.patch.object(extsites, "fetch_kwater", return_value=[extsites.kwater_notice(KWATER_ROW)]):
            _, counts, errors = extsites.collect(None, datetime(2026, 12, 19), datetime(2026, 12, 20, 23))
        self.assertNotIn("한국전력공사", counts)
        self.assertEqual(errors, {})

    def test_failure_reason_is_short_korean(self):
        """'조회 확인 필요'에 커서를 대면 보이는 사유 — 403이 '토큰 못 찾음'으로 보였음(12/28), 영어 오류는 짧은 한국어로."""
        import requests

        class Res:
            status_code, text = 403, "<h1>Forbidden</h1>"

            def raise_for_status(self):
                raise requests.HTTPError(response=self)

        class Session:
            def get(self, url, **kw):
                return Res()

        with mock.patch.object(extsites, "fetch_d2b", side_effect=requests.ConnectTimeout("HTTPSConnectionPool(...)")), \
                mock.patch.object(extsites, "fetch_kepco", side_effect=lambda b, e: extsites._kepco_headers(Session())), \
                mock.patch.object(extsites, "fetch_kwater", side_effect=requests.ConnectionError("Max retries")):
            _, _, errors = extsites.collect(None, datetime(2026, 12, 19), datetime(2026, 12, 20, 23))
        self.assertEqual(errors, {"국방전자조달": "조회 실패: 사이트 응답 시간 초과",
                                  "한국전력공사": "조회 실패: 사이트가 접속을 거부함 (HTTP 403)",
                                  "한국수자원공사": "조회 실패: 사이트에 연결하지 못함"})


def prespec(no: str, title: str, org: str, ref: str = "") -> Notice:
    return Notice(work_type="용역", notice_no=no, notice_ord="000", title=title, notice_institution=org,
                  demand_institution=org, kind="사전규격", raw={"refNo": ref})


class TestLinkPrespecs(unittest.TestCase):
    def test_links_d2b_by_ref_and_other_sites_by_title(self):
        d2b = extsites.d2b_notice(D2B_DOMESTIC, "bidNm", "bsicExpt")
        kw = extsites.kwater_notice(KWATER_ROW)
        p1 = prespec("R26BD1", "아무 이름", "국방부 국군재정관리단", "PS2026UMM39791")
        p2 = prespec("R26BD2", "본관 화장실 위생배관 및 환기설비  개선 설계용역", "한국수자원공사")
        p3 = prespec("R26BD3", "본관 화장실 위생배관 및 환기설비 개선 설계용역", "다른 기관")
        self.assertEqual(extsites.link_prespecs([d2b, kw, p1, p2, p3]), 2)
        self.assertEqual((p1.linked_bid_notices, p2.linked_bid_notices, p3.linked_bid_notices),
                         ([d2b.notice_no], [kw.notice_no], []))

    def test_linked_prespec_drops_as_posted(self):
        kw = extsites.kwater_notice({**KWATER_ROW, "ctrmthdCdNm": "제한경쟁"})
        p = prespec("R26BD2", KWATER_ROW["tndrPblancNm"], "한국수자원공사")
        extsites.link_prespecs([kw, p])
        stats = RunStats()
        build_candidates([kw, p], load_config(), {}, {}, datetime(2026, 12, 16), stats)
        dropped = [c for c in stats.rejected if c.notice is p]
        self.assertTrue(dropped and dropped[0].excluded_reason.startswith("본공고 게시됨"))


class TestAttachmentsAndStore(unittest.TestCase):
    def test_site_attachments_by_source(self):
        with mock.patch.object(extsites, "d2b_attachments", return_value=[{"seq": "d2b1", "file_name": "과업지시서.hwp", "url": "u"}]) as d2b, \
                mock.patch.object(extsites, "kepco_attachments", return_value=[{"seq": "kepco1", "file_name": "시방서.hwp", "url": "k"}]) as kp:
            self.assertEqual(attachments_for(extsites.kwater_notice(KWATER_ROW), None), [])
            got = attachments_for(extsites.d2b_notice(D2B_FACILITY, "cntrwkNm", "baseAmnt"), None)
            got_kp = attachments_for(extsites.kepco_notice(KEPCO_REC), None)
        self.assertEqual([a["file_name"] for a in got], ["과업지시서.hwp"])
        self.assertEqual([a["file_name"] for a in got_kp], ["시방서.hwp"])
        self.assertEqual((d2b.call_count, kp.call_count), (1, 1))

    def test_kepco_attachments_follow_group_id(self):
        """기본정보의 첨부 묶음 번호로 목록을 받고, 받기 주소는 번호(이미 %로 바뀐 글자)를 한 번 더 바꿔 넣는다(12/16 실측에서 받아짐)."""
        calls = []

        def fake_call(s, headers, action, method, arg, timeout=60):
            calls.append((method, arg))
            if method == "findBidBasicInfo":
                return {"attachFileGroupId": "G1"}
            return [{"id": "AB%2BC", "name": "1. 입찰공고문.hwp", "extension": "hwp"}, {"name": "번호 없음"}]

        with mock.patch.object(extsites, "_kepco_headers", return_value={}), mock.patch.object(extsites, "_kepco_call", fake_call):
            got = extsites.kepco_attachments(None, extsites.kepco_notice({**KEPCO_REC, "id": "R1"}))
        self.assertEqual(calls, [("findBidBasicInfo", "R1"), ("getAttachments", {"groupId": "G1"})])
        self.assertEqual(got[0]["url"], "https://srm.kepco.net/downloadAttachment.do?id=AB%252BC")
        self.assertEqual((len(got), got[0]["ext"], got[0]["file_name"]), (1, "hwp", "1. 입찰공고문.hwp"))

    def test_store_round_trip_keeps_site_notice(self):
        n = extsites.kepco_notice(KEPCO_REC)
        with tempfile.TemporaryDirectory() as tmp:
            repo = JsonlRepository(Path(tmp) / "n.jsonl")
            repo.upsert([n])
            back = repo.all()
        self.assertEqual((back[0].title, back[0].source, back[0].bid_deadline), (n.title, "한국전력공사", n.bid_deadline))



class TestD2bTab(unittest.TestCase):
    def test_source_reaches_card_and_tab(self):
        """수집 공고 탭의 '나라장터 외' 탭(2026-12-16 사용자 요청 — 세 사이트를 한 탭으로) — 카드 자료에 사이트가 실리고, 탭은 사이트가 있는 공고만."""
        from webapp import mview
        self.assertEqual(mview.item({"source": "국방전자조달", "notice_no": "X"}, {})["source"], "국방전자조달")
        html = (Path(__file__).resolve().parent.parent / "webapp" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('const EXT_CAT = "나라장터 외";', html)
        self.assertIn("filters.cat === EXT_CAT ? !!n.source", html)
        self.assertIn("[EXT_CAT, null, null]", html)
        self.assertIn('"source": getattr(n, "source", None)',
                      (Path(__file__).resolve().parent.parent / "webapp" / "collect.py").read_text(encoding="utf-8"))

class D2bViewUrlTest(unittest.TestCase):
    """국방전자조달 상세 화면 주소 — 12/17 실측으로 열림을 확인한 모양만, 나머지는 None(목록으로)."""
    ROW = {"dprtCode": "LMK", "anmtDivs": "J", "anmtNumb": "LMK0205", "rqstDegr": "1", "dcsnNumb": "2026-22001",
           "rqstYear": "2026", "anmtDate": "20261223", "contMthd": "E", "lv1Divs": "PEB", "lv2Divs": "1"}

    def test_bid_and_open_nego(self):
        self.assertIn("/peb/bid/announceView.do?dprt_code=LMK&anmt_divs=J&anmt_numb=LMK0205", extsites.d2b_view_url(self.ROW))
        self.assertIn("/pdb/bid/bidAnnounceView.do?", extsites.d2b_view_url({**self.ROW, "lv1Divs": "PDB"}))
        nego = extsites.d2b_view_url({**self.ROW, "lv2Divs": "2", "anmtDivs": "-"})
        self.assertIn("/peb/openNego/openNegoPlanView.do?csrt_numb=2026-22001", nego)

    def test_unverified_or_login_gets_none(self):
        self.assertIsNone(extsites.d2b_view_url({**self.ROW, "contMthd": "B"}))  # 지명경쟁 — 로그인 필요
        self.assertIsNone(extsites.d2b_view_url({**self.ROW, "lv2Divs": "2", "lv1Divs": "PDB"}))  # 물품 공개수의 미확인
        self.assertIsNone(extsites.d2b_view_url({**self.ROW, "dcsnNumb": None}))


if __name__ == "__main__":
    unittest.main()


class D2bViewForTest(unittest.TestCase):
    """링크를 누를 때 공고번호로 상세 주소 찾기(12/18) — 번호 모양, 업무 순서."""

    def test_number_and_work_order(self):
        from unittest import mock

        seen = []

        def fake_row(session, work, number, *a, **k):
            seen.append((work, number))
            return {"lv1Divs": "PEB", "lv2Divs": "1", "dprtCode": "HDP", "anmtDivs": "B", "anmtNumb": number,
                    "rqstDegr": "1", "dcsnNumb": "2026-22174", "rqstYear": "2026"} if work == "공사" else None

        with mock.patch.object(extsites, "_d2b_row", fake_row):
            url = extsites.d2b_view_for("2026HDP00682026-22174", "물품")
            self.assertIsNone(extsites.d2b_view_for("R26BK01234567"))
        self.assertIn("anmt_numb=HDP0068", url)
        self.assertEqual(seen, [("물품", "HDP0068"), ("용역", "HDP0068"), ("공사", "HDP0068")])


def test_kepco_file_passthrough(tmp_path):
    """한전 첨부를 웹앱이 대신 받아 줌(12/21 사용자) — 목록·파일, 로그인 없이 안 주는 파일은 오류, 이상한 번호는 거부."""
    import json
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from tests.test_webapp import FakePast, config_with_key
    from webapp.collect import Collector
    from webapp.server import App, make_handler
    from webapp.store import Store

    files = [{"file_name": "1. 입찰공고문.hwp", "url": "https://srm.kepco.net/downloadAttachment.do?id=a", "size": 3},
             {"file_name": "설계서.pdf", "url": "https://srm.kepco.net/downloadAttachment.do?id=b", "size": 9}]

    class Res:
        def __init__(self, url):
            self.ok, self.content = True, b"HWP" if url.endswith("a") else b"<html>not found</html>"
            self.headers = {"Content-Type": "application/unknown" if url.endswith("a") else "text/html; charset=utf-8"}

    store = Store(tmp_path / "w.sqlite3")
    app = App(store, FakePast(), Collector(store, FakePast(), config_loader=config_with_key), token="tk")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def get(path):
        req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}{path}", headers={"X-App-Token": "tk"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.headers.get("Content-Disposition"), r.read()
        except urllib.error.HTTPError as err:
            return err.code, None, err.read()

    try:
        with mock.patch.object(extsites, "kepco_files", lambda no, s: files if no == "E012608827" else []), \
                mock.patch("requests.Session.get", lambda self, url, **kw: Res(url)):
            status, _, body = get("/api/kepco-files?no=E012608827")
            assert status == 200 and json.loads(body)["files"] == [{"name": "1. 입찰공고문.hwp", "size": 3}, {"name": "설계서.pdf", "size": 9}]
            status, disp, body = get("/api/kepco-file?no=E012608827&i=0")
            assert status == 200 and body == b"HWP" and "filename*=UTF-8''1.%20" in disp
            status, _, body = get("/api/kepco-file?no=E012608827&i=1")
            assert status == 502 and "로그인 없이" in json.loads(body)["error"]  # 원전 등 로그인 필요한 공고
            assert get("/api/kepco-file?no=E012608827&i=5")[0] == 404
            assert get("/api/kepco-files?no=../etc")[0] == 400
            assert json.loads(get("/api/kepco-files?no=E000000001")[2])["files"] == []
        called = []
        with mock.patch.dict("os.environ", {"EXTSITES_SKIP": "한국전력공사"}), \
                mock.patch.object(extsites, "kepco_files", lambda no, s: called.append(no) or files):
            assert get("/api/kepco-files?no=E012608827")[0] == 503 and not called  # 한전이 회사 주소를 막은 동안(12/28) 접속 안 함
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_kepco_requests_keep_gap(monkeypatch):
    """한전 요청 사이 최소 간격 — 1초 간격으로 몰아 받다 회사 주소가 막힘(12/28). 화면·목록·파일 받기 모두."""
    import time

    from nego import attachments

    monkeypatch.setattr(extsites, "KEPCO_GAP", 0.2)
    sent = []

    class Res:
        status_code, content = 200, b"x"

    class Session:
        def get(self, url, **kw):
            sent.append(time.monotonic())
            return Res()

    extsites.kepco_pace()
    attachments.download_bytes(Session(), "https://srm.kepco.net/downloadAttachment.do?id=a")
    attachments.download_bytes(Session(), "https://srm.kepco.net/downloadAttachment.do?id=b")
    attachments.download_bytes(Session(), "https://www.d2b.go.kr/x")  # 다른 사이트는 안 기다림
    assert sent[1] - sent[0] >= 0.15 and sent[2] - sent[1] < 0.1
