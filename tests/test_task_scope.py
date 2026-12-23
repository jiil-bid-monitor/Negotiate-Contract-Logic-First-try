"""과업 범위 절로 지일 사업 찾기 (2026-12-01 대표님 지시) — 무조건 제외 키워드 바뀐 것, 뒤에서 읽기·목록에 싣기."""
import json
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures  # noqa: E402
from nego import screen  # noqa: E402
from nego.config import load_config  # noqa: E402
from nego.models import notice_from_raw  # noqa: E402
from nego.task_scope import find_task_scope, scope_hit  # noqa: E402
from webapp import mview  # noqa: E402
from webapp.docscan import DocScan  # noqa: E402

WORDS = ["건축", "실내", "인테리어"]
DOC = """1. 사업개요
가. 사업명 : 꿈둥지 조성사업
나. 과업 범위
 1) {item}
 2) 체험시설 제작·설치
다. 사업기간 : 착수일로부터 120일
2. 입찰참가자격
 가. 건축공사업 등록 업체
"""


def _n(title, work="용역"):
    return notice_from_raw(fixtures.notice("R26TS00001", title=title), work)


class HardExcludeTest(unittest.TestCase):
    def setUp(self):
        self.cfg = replace(load_config().screen, review_conflicts=True)

    def test_cleaning_waste_out_even_with_keyword(self):
        for title in ("○○박물관 청소 용역", "○○과학관 환경미화 용역", "○○체험관 폐기물 처리용역"):
            r = screen.screen(_n(title), self.cfg)
            self.assertEqual((r.matched, r.excluded_by), (False, "제외키워드"), title)

    def test_exceptions(self):
        for title in ("○○청소년수련관 체험관 조성", "○○ 경관미화 전시관 조성"):
            self.assertTrue(screen.screen(_n(title), self.cfg).matched, title)

    def test_special_exhibition_not_hard_excluded(self):
        cfg = load_config().screen
        self.assertFalse({"특별전", "순회전"} & set(cfg.hard_exclude_keywords))
        self.assertTrue(screen.screen(_n("국립○○박물관 특별전 전시물 제작설치"), self.cfg).matched)


class ScopeHitTest(unittest.TestCase):
    def test_hit_in_scope_only(self):
        self.assertEqual(scope_hit(DOC.format(item="실내 인테리어 공사 및 놀이공간 조성"), WORDS)[0], "실내")
        self.assertIsNone(scope_hit(DOC.format(item="도로 포장 및 보도 조성"), WORDS), "참가자격 절의 '건축'은 안 셈")
        self.assertIsNone(scope_hit("이 과업은 건축법을 따른다", WORDS), "과업 범위 절이 없으면 없음")

    def test_design_scope_numbered_heading(self):
        """영동 청소년 꿈둥지 조성사업 설계용역 과업지시서 모양 — '1.6 설계의 범위' 제목(2026-12-01)."""
        doc = """ 1.5 공사예정금액 : 금2,273,700,000원
  가. 제시된 공사비는 건축, 실내 인테리어 등에 소요되는 총공사비를 의미한다.
 1.6 설계의 범위
  가. 기본사항
   1) 건축분야
    가) 외부
      - 장애인 등 교통약자를 위한 엘리베이터 신설
    나) 내부
      - 지하1층 청소년 플레이존 및 개인연습실 조성
 1.7 내용적 범위
"""
        self.assertEqual(scope_hit(doc, WORDS), ("건축", "건축분야"))

    def test_find_reads_task_docs_first(self):
        files = {"공고문.hwp": "입찰 공고", "과업지시서.hwp": DOC.format(item="실내 인테리어 공사 및 놀이공간 조성")}
        notice = SimpleNamespace(attachments=[{"file_name": "공고문.hwp", "url": "a"}, {"file_name": "과업지시서.hwp", "url": "b"}],
                                 kind="본공고", raw={})
        read = []

        def fake(session, att, timeout=30.0):
            read.append(att["file_name"])
            return SimpleNamespace(ok=True, skipped=False, text=files[att["file_name"]], file_name=att["file_name"])
        with mock.patch("nego.attachments.fetch_attachment_text", fake):
            hit = find_task_scope(notice, WORDS, None)
        self.assertEqual(read, ["과업지시서.hwp"])
        self.assertEqual((hit["word"], hit["file"]), ("실내", "과업지시서.hwp"))


class IgnorePhraseTest(unittest.TestCase):
    """2026-12-01 사용자 — 건축협의·건축사 같은 절차·자격 낱말 속 '건축'은 안 셈(울릉 양식장 설계용역)."""

    def test_line_hit_ignores_procedure_words(self):
        from nego.task_scope import line_hit

        self.assertIsNone(line_hit("관련조사 및 건축협의에 필요한 도면과 구비서류", WORDS))
        self.assertIsNone(line_hit("건축사법에 의한 건축사 면허소지자", WORDS))
        self.assertIsNone(line_hit("건축허가·건축신고 대행", WORDS))
        self.assertEqual(line_hit("건축분야 설계", WORDS), "건축")
        self.assertEqual(line_hit("건축사업 추진 및 건축협의", WORDS), "건축")
        self.assertEqual(line_hit("건축협의 및 실내 공간 디자인", WORDS), "실내")

    def test_stale_saved_hit_dropped_and_reread(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "doc_products.json"
            path.write_text(json.dumps({"B": {"task": {"word": "건축", "line": "건축협의에 필요한 도면", "file": "x"}}}),
                            encoding="utf-8")
            calls = []

            def task_finder(n, words, session):
                calls.append(n.notice_no)
                return None

            scan = DocScan(path, finder=lambda *a: ([], None), task_finder=task_finder)
            self.assertEqual(scan.tasks(), {})
            with mock.patch("webapp.docscan.PAUSE_SECONDS", 0):
                scan.start([SimpleNamespace(notice_no="B", work_type="공사")], set(), WORDS)
                for _ in range(200):
                    if not scan.state["running"]:
                        break
                    time.sleep(0.02)
        self.assertEqual(calls, ["B"], "예전 규칙으로 찾은 결과는 다시 읽음")


class DocScanTaskTest(unittest.TestCase):
    def test_task_scan_all_work_types_codes_only_service(self):
        path = Path(tempfile.mkdtemp()) / "doc_products.json"
        calls = []

        def finder(n, held, session):
            calls.append(("codes", n.notice_no))
            return [], None

        def task_finder(n, words, session):
            calls.append(("task", n.notice_no))
            return {"word": "실내", "line": "실내 공사", "file": "과업.hwp"} if n.notice_no == "B" else None
        with mock.patch("webapp.docscan.PAUSE_SECONDS", 0):
            scan = DocScan(path, finder=finder, task_finder=task_finder)
            scan.start([SimpleNamespace(notice_no="A", work_type="용역"), SimpleNamespace(notice_no="B", work_type="공사")], set(), WORDS)
            for _ in range(200):
                if not scan.state["running"]:
                    break
                time.sleep(0.02)
        self.assertEqual(calls, [("codes", "A"), ("task", "A"), ("task", "B")])
        self.assertEqual(list(scan.tasks()), ["B"])
        again = DocScan(path, finder=finder, task_finder=task_finder)
        again.start([SimpleNamespace(notice_no="A", work_type="용역"), SimpleNamespace(notice_no="B", work_type="공사")], set(), WORDS)
        self.assertFalse(again.state["running"], "한 번 읽은 공고는 다시 안 읽음")


class OutsideTaskJudgeTest(unittest.TestCase):
    """(12/23) 과업 범위로 올라온 나라장터 밖 공고 — 공고문 자격 판정, 예전 결과는 다시 받기 대상, 다시 받아 대상이 아니면 그만."""
    D2B, NARA, GONE = "2026UMM19942026-21416", "R26BK01896018", "2026UMM20642026-19639"
    TASK = {"word": "건축", "line": "건축 공사 관리", "file": "과업.hwp"}

    def wait(self, scan):
        for _ in range(200):
            if not scan.state["running"]:
                return
            time.sleep(0.02)

    def test_outside_notice_judged_and_old_ones_rechecked(self):
        path = Path(tempfile.mkdtemp()) / "doc_products.json"
        # 12/22 결과 모양(source 칸 없음) — 번호로 나라장터 밖인지 가림
        path.write_text(json.dumps({no: {"task": self.TASK} for no in (self.D2B, self.NARA, self.GONE)}), encoding="utf-8")
        scan = DocScan(path, finder=lambda *a: ([], None), task_finder=lambda *a: None)
        self.assertEqual(scan.unjudged_external(), {self.D2B: "", self.GONE: ""})
        judged = []

        def judge(n, session):
            judged.append(n.notice_no)
            return {"qualification": {"missing": ["설계업(1106)"]}}
        notice = SimpleNamespace(notice_no=self.D2B, work_type="용역", source="국방전자조달", posted_at="2026-12-14 00:00:00")
        with mock.patch("webapp.docscan.PAUSE_SECONDS", 0):
            scan.start([notice], set(), WORDS, judge=judge, seen={self.D2B, self.GONE})
            self.wait(scan)
        self.assertEqual(judged, [self.D2B])
        self.assertEqual(scan.tasks()[self.D2B]["judged"], {"qualification": {"missing": ["설계업(1106)"]}})
        self.assertEqual(scan.unjudged_external(), {}, "판정했거나, 다시 받았는데 과업 범위 대상이 아니면 그만")
        self.assertNotIn("judged", scan.tasks()[self.NARA], "나라장터 공고는 판정 안 함")


class MviewTaskTest(unittest.TestCase):
    RUN = {"params": {"days": 7}, "candidates": [],
           "rejected": [{"notice_no": "B", "title": "꿈둥지 조성사업", "only_keyword_miss": True, "is_candidate": False,
                         "excluded_reason": "미매칭 (키워드·품명코드 모두 불일치)"}]}

    def test_task_notice_in_items_not_excluded(self):
        task = {"B": {"word": "실내", "line": "실내 공사", "file": "과업.hwp"}}
        out = mview.notices(self.RUN, {}, {}, None, task)
        self.assertEqual([(i["noticeNo"], i["fromTask"]["word"]) for i in out["items"]], [("B", "실내")])
        self.assertEqual(mview.excluded(self.RUN, {}, {}, task)["items"], [])
        self.assertEqual(mview.notices(self.RUN, {}, {})["items"], [])

    def test_judged_outside_notice_shown_or_moved_to_excluded(self):
        qual = {"checked": True, "passes": True, "summary": "", "missing": [], "held": ["정보통신공사업"],
                "parts": [{"key": "industry", "name": "자격요건", "status": "충족", "need": 0, "missing": [], "satisfied": [], "held": []}]}
        task = {"B": {"word": "실내", "line": "실내 공사", "file": "과업.hwp", "judged": {"qualification": qual}}}
        row = mview.notices(self.RUN, {}, {}, None, task)["items"][0]
        self.assertEqual(row["qual"]["parts"][0]["status"], "충족")
        self.assertNotIn("judged", row["fromTask"])
        reason = "공동수급불가 자격미달 (요구 자격 설계업(1106) 미보유 — 공동수급 불허, 근거: 첨부 공고문 포함)"
        task["B"]["judged"]["excluded_reason"] = reason
        self.assertEqual(mview.notices(self.RUN, {}, {}, None, task)["items"], [])
        rows = mview.excluded(self.RUN, {}, {}, task)["items"]
        self.assertEqual([(r["noticeNo"], r["excludedAt"]) for r in rows], [("B", "참가자격")])


if __name__ == "__main__":
    unittest.main()
