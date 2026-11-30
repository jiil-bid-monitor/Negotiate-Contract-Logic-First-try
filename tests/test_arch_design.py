"""건축 설계용역 → 웹앱 '건축 설계' 탭 (2026-11-30 사용자 결정)."""
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures  # noqa: E402
from nego import screen  # noqa: E402
from nego.config import load_config  # noqa: E402
from nego.models import notice_from_raw  # noqa: E402
from nego.pipeline import RunStats, drop_region_unmet  # noqa: E402
from webapp import mview  # noqa: E402


def _n(title):
    return notice_from_raw(fixtures.notice("R26ARCH00001", title=title), "용역")


class ArchDesignScreenTest(unittest.TestCase):
    def setUp(self):
        self.web = replace(load_config().screen, review_conflicts=True, arch_design=True)
        self.cli = load_config().screen

    def test_interest_keyword_goes_to_arch_tab(self):
        r = screen.screen(_n("○○박물관 건립 건축설계용역"), self.web)
        self.assertTrue(r.matched)
        self.assertTrue(r.arch_design)
        self.assertIn("박물관", r.matched_keywords)

    def test_spaced_title(self):
        self.assertTrue(screen.screen(_n("○○체험관 리모델링 건축 기본 및 실시 설계 용역"), self.web).arch_design)

    def test_no_interest_keyword_also_in_arch_tab(self):
        for title in ("통영시 도동항 어촌신활력증진사업 건축설계용역", "판소리고법 무형유산 전수관 건립사업 건축 설계 용역(제안공모)"):
            r = screen.screen(_n(title), self.web)
            self.assertTrue(r.matched, title)
            self.assertTrue(r.arch_design, title)

    def test_no_interest_keyword_cli_still_out(self):
        r = screen.screen(_n("○○아파트 건축설계용역"), self.cli)
        self.assertFalse(r.matched)

    def test_other_exclude_word_still_applies(self):
        r = screen.screen(_n("○○박물관 건축설계용역 유지보수"), self.web)
        self.assertFalse(r.arch_design)

    def test_construction_not_design_unchanged(self):
        r = screen.screen(_n("○○박물관 건축공사"), self.web)
        self.assertFalse(r.arch_design)
        self.assertEqual(r.confidence, "검토필요")

    def test_cli_unchanged(self):
        r = screen.screen(_n("○○박물관 건립 건축설계용역"), self.cli)
        self.assertFalse(r.matched)


class ArchDesignKeepTest(unittest.TestCase):
    def test_region_unmet_kept(self):
        c = SimpleNamespace(region_check=SimpleNamespace(status="미달", required=["서울"], company="강원", source="api"),
                            screen_result=SimpleNamespace(arch_design=True), is_candidate=True, excluded_reason=None)
        stats = RunStats(screened_in=1)
        self.assertEqual(drop_region_unmet([c], stats), [c])

    def test_mview_separates_arch_items(self):
        run = {"candidates": [{"notice_no": "R1", "arch_design": True, "title": "a"},
                              {"notice_no": "R2", "title": "b"}], "params": {"days": 7}}
        out = mview.notices(run, {}, {})
        self.assertEqual([x["noticeNo"] for x in out["archItems"]], ["R1"])
        self.assertEqual([x["noticeNo"] for x in out["items"]], ["R2"])

    def test_unfit_facility_dropped_fit_kept(self):
        from nego.pipeline import drop_arch_unfit
        words = load_config().screen.arch_facility_words

        def cand(title, text=""):
            return SimpleNamespace(notice=SimpleNamespace(title=title), screen_result=SimpleNamespace(arch_design=True),
                                   task_text=text, attachment_text="", is_candidate=True, excluded_reason=None)
        museum = cand("○○박물관 건립 건축설계용역")
        by_doc = cand("○○복합개발사업 건축설계용역", "1. 사업개요\n- 시설 용도: 어린이 실내놀이 체험관")
        apt = cand("통영시 도동항 어촌신활력증진사업 건축설계용역", "1. 사업개요\n- 용도: 공동주택")
        other = SimpleNamespace(notice=SimpleNamespace(title="x"), screen_result=SimpleNamespace(arch_design=False))
        stats = RunStats(screened_in=4)
        kept = drop_arch_unfit([museum, by_doc, apt, other], stats, words)
        self.assertEqual(kept, [museum, by_doc, other])
        self.assertEqual(museum.arch_facility, "박물관")
        self.assertEqual(by_doc.arch_facility, "체험관")
        self.assertEqual(apt.excluded_reason, "제외키워드 (건축)")
        self.assertEqual(stats.rejected, [apt])


if __name__ == "__main__":
    unittest.main()
