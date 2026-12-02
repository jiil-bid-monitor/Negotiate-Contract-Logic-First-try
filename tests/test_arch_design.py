"""설계 용역 → 웹앱 '설계 용역' 탭 (2026-11-30 건축 설계, 12/01 대표님 지시로 설계 용역 전체 + 과업 범위 확인)."""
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

    def test_excluded_design_goes_to_tab(self):
        """제외 키워드('건축'·'연구' 등)로 빠지던 설계 용역은 탭 후보 — 원래 이유를 남김."""
        for title, origin in (("○○박물관 건립 건축설계용역", "제외키워드 (건축)"),
                              ("○○체험관 리모델링 건축 기본 및 실시 설계 용역", "제외키워드 (건축)"),
                              ("○○센터 정비 설계용역", "제외키워드 (정비)")):
            r = screen.screen(_n(title), self.web)
            self.assertTrue(r.matched and r.arch_design, title)
            self.assertEqual(r.design_origin, origin, title)

    def test_unmatched_design_goes_to_tab(self):
        r = screen.screen(_n("○○어린이집 꿈둥지 조성 실시설계용역"), self.web)
        self.assertTrue(r.matched and r.arch_design)
        self.assertTrue(r.design_origin.startswith("미매칭"))

    def test_keyword_design_stays_normal(self):
        """관심 키워드로 그냥 맞는 설계 용역은 예전처럼 일반 후보."""
        r = screen.screen(_n("○○과학관 전시물 설계 용역"), self.web)
        self.assertTrue(r.matched)
        self.assertFalse(r.arch_design)

    def test_hard_exclude_still_applies(self):
        r = screen.screen(_n("○○청사 청소 설계용역"), self.web)
        self.assertFalse(r.matched)

    def test_construction_not_design_unchanged(self):
        r = screen.screen(_n("○○박물관 건축공사"), self.web)
        self.assertFalse(r.arch_design)
        self.assertEqual(r.confidence, "검토필요")

    def test_cli_unchanged(self):
        for title in ("○○박물관 건립 건축설계용역", "○○아파트 실시설계용역"):
            self.assertFalse(screen.screen(_n(title), self.cli).matched, title)


class ArchDesignKeepTest(unittest.TestCase):
    def test_region_unmet_kept(self):
        c = SimpleNamespace(region_check=SimpleNamespace(status="미달", required=["서울"], company="강원", source="api"),
                            screen_result=SimpleNamespace(arch_design=True), is_candidate=True, excluded_reason=None)
        stats = RunStats(screened_in=1)
        self.assertEqual(drop_region_unmet([c], stats), [c])

    def test_region_unmet_and_joint_forbidden_dropped(self):
        """2026-12-01 사용자: 공동수급 불허면 설계 용역 탭도 지역 미달로 뺌."""
        c = SimpleNamespace(region_check=SimpleNamespace(status="미달", required=["충남"], company="강원", source="api"),
                            joint=SimpleNamespace(raw_value="(없음)공동수급불허", allowed=False), region_text=None,
                            screen_result=SimpleNamespace(arch_design=True), is_candidate=True, excluded_reason=None)
        stats = RunStats(screened_in=1)
        self.assertEqual(drop_region_unmet([c], stats), [])

    def test_joint_forbidden_unmet_license_dropped_allowed_kept(self):
        """2026-12-01 사용자: 공동수급 불허 + 자격 미달은 설계 용역 탭에서도 뺌, 공동수급 허용이면 건축사사무소 면허가 없어도 남김."""
        from dataclasses import replace as rep
        from nego import qualify
        from nego.pipeline import build_candidates
        from datetime import datetime
        cfg = load_config()
        cfg = rep(cfg, screen=rep(cfg.screen, review_conflicts=True, arch_design=True))

        def run(joint):
            n = notice_from_raw(fixtures.notice("R26ARCH00002", title="○○행정복지센터 신축 건축설계용역", cmmnSpldmdMethdNm=joint), "용역")
            stats = RunStats()
            got = build_candidates([n], cfg, {"R26ARCH00002": [qualify.LicenseGroup("1", rows=[["건축사사무소/4817"]])]}, {},
                                   datetime(2026, 9, 1), stats)
            return got, stats

        got, stats = run("(없음)공동수급불허")
        self.assertEqual(got, [])
        self.assertTrue(stats.rejected[0].excluded_reason.startswith("공동수급불가 자격미달"))
        got, _ = run("(전자)공동이행 또는 분담이행")
        self.assertEqual(len(got), 1)

    def test_mview_separates_arch_items(self):
        run = {"candidates": [{"notice_no": "R1", "arch_design": True, "title": "a"},
                              {"notice_no": "R2", "title": "b"}], "params": {"days": 7}}
        out = mview.notices(run, {}, {})
        self.assertEqual([x["noticeNo"] for x in out["archItems"]], ["R1"])
        self.assertEqual([x["noticeNo"] for x in out["items"]], ["R2"])

    def test_task_scope_decides(self):
        """과업 문서의 '과업 범위·내용' 절에 건축·실내·인테리어가 있어야 남음, 없으면 원래 이유로 제외."""
        from nego.pipeline import drop_arch_unfit
        words = load_config().screen.task_scope_words

        def cand(text, origin="제외키워드 (건축)"):
            return SimpleNamespace(notice=SimpleNamespace(title="t"), screen_result=SimpleNamespace(arch_design=True, design_origin=origin),
                                   task_text=text, attachment_text="", is_candidate=True, excluded_reason=None)
        fit = cand(SCOPE.format(item="실내 인테리어 공사 및 놀이공간 조성"))
        unfit = cand(SCOPE.format(item="도로 선형 개량 실시설계"), "미매칭 (키워드·품명코드 모두 불일치)")
        outside = cand("제1조 이 과업은 건축법을 따른다\n" + SCOPE.format(item="하천 정비 설계"))
        other = SimpleNamespace(notice=SimpleNamespace(title="x"), screen_result=SimpleNamespace(arch_design=False))
        stats = RunStats(screened_in=4)
        kept = drop_arch_unfit([fit, unfit, outside, other], stats, words)
        self.assertEqual(kept, [fit, other])
        self.assertEqual(fit.arch_facility, "실내")
        self.assertEqual(unfit.excluded_reason, "미매칭 (키워드·품명코드 모두 불일치)")
        self.assertEqual(outside.excluded_reason, "제외키워드 (건축)", "과업 범위 절 밖의 '건축'은 안 셈")
        self.assertEqual(stats.screened_out, {"미매칭": 1, "제외키워드": 1})


SCOPE = """1. 사업개요
가. 사업명 : ○○ 조성사업
나. 과업 범위
 1) {item}
 2) 시설물 제작·설치
다. 사업기간 : 착수일로부터 120일
2. 입찰참가자격
"""


if __name__ == "__main__":
    unittest.main()
