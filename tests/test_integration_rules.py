"""2026-10-16·19 수집기 통합 결정(N·M)으로 바뀐 판정 규칙."""

import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures  # noqa: E402
from nego import region, scope, screen  # noqa: E402
from nego.config import load_config  # noqa: E402
from nego.models import notice_from_raw  # noqa: E402
from nego.pipeline import RunStats, drop_expired, drop_region_unmet  # noqa: E402


def _notice(title="OO박물관 전시물 제작 설치", work_type="용역", **raw):
    return notice_from_raw(fixtures.notice("R26TEST20000", title=title, **raw), work_type)


def _screen_config():
    config = load_config().screen
    return config


class TestBudget(unittest.TestCase):
    """결정 2번 — 추정가격, 없으면 배정예산 그대로(÷1.1 없음). 0·빈 값은 금액 모름."""

    def test_assigned_budget_used_as_is(self):
        n = _notice(presmptPrce="", asignBdgtAmt="105000000")
        self.assertEqual(n.budget, 105000000)
        self.assertEqual(n.budget_kind, "배정예산")

    def test_estimated_price_first(self):
        n = _notice(presmptPrce="90000000", asignBdgtAmt="99000000")
        self.assertEqual((n.budget, n.budget_kind), (90000000, "추정가격"))

    def test_zero_is_unknown_and_passes_min_budget(self):
        n = _notice(presmptPrce="0", asignBdgtAmt="0")
        self.assertIsNone(n.budget)
        self.assertIsNone(n.budget_kind)
        self.assertTrue(screen.screen(n, _screen_config()).matched, "금액 모름도 수집")

    def test_placeholder_one_won_is_unknown(self):
        """2026-10-20 제보 — 배정금액 1원은 자리 표시 값이라 금액 모름."""
        for est, asg in (("", "1"), ("1", "1"), ("0", "999")):
            n = _notice(presmptPrce=est, asignBdgtAmt=asg)
            self.assertIsNone(n.budget)
            self.assertTrue(screen.screen(n, _screen_config()).matched)
        n = _notice(presmptPrce="1", asignBdgtAmt="150000000")
        self.assertEqual((n.budget, n.budget_kind), (150000000, "배정예산"))


class TestDesignServiceVariants(unittest.TestCase):
    """결정 3번 — '공사 설계 용역'의 기본·실시·기본 및 실시설계 변형도 관심 키워드."""

    def test_variants_match(self):
        for title in (
            "OO도서관 리모델링 공사 설계 용역",
            "OO공원 조성공사 설계용역",
            "OO체험관 증축공사 기본설계 용역",
            "OO센터 리모델링공사 실시설계용역",
            "OO기념관 개선공사 기본 및 실시설계 용역",
            "OO관 정비공사 기본·실시설계 용역",
        ):
            with self.subTest(title=title):
                n = _notice(title=title, presmptPrce="30000000", asignBdgtAmt="33000000")
                result = screen.screen(n, _screen_config())
                if result.excluded_by == "제외키워드":
                    continue  # '정비' 같은 제외 키워드는 그대로 먼저 적용된다
                self.assertTrue(result.matched, result.excluded_reason)
                self.assertIn("공사 설계 용역", result.matched_keywords)

    def test_design_service_keyword(self):
        """2026-12-01 사용자 요청 — '디자인 용역'(띄어쓰기 무시)도 관심 키워드."""
        for title in ("OO시 공공디자인 용역", "OO군 캐릭터 디자인용역", "OO 브랜드 디자인 개발 용역"):
            with self.subTest(title=title):
                result = screen.screen(_notice(title=title, presmptPrce="30000000", asignBdgtAmt="33000000"), _screen_config())
                self.assertTrue(result.matched, result.excluded_reason)
                self.assertIn("디자인 용역", result.matched_keywords)

    def test_sculpture_keyword(self):
        """2026-12-01 사용자 요청 — '조형물' 관심 키워드(대구 들안길 미디어 조형물 디자인 및 실시설계 용역)."""
        title = "들안예술마을인(IN)미식거리 들안길 미디어 조형물 디자인 및 실시설계 용역(긴급)(재공고)"
        result = screen.screen(_notice(title=title, presmptPrce="87715455", asignBdgtAmt="96487000"), _screen_config())
        self.assertTrue(result.matched, result.excluded_reason)
        self.assertEqual(sorted(result.matched_keywords), ["디자인 용역", "조형물"])

    def test_small_budget_is_collected(self):
        """2026-10-27 회의 결정 — 최소 예산 없음(설계 용역 예외도 같이 없앰)."""
        n = _notice(title="OO전시관 전시물 제작", presmptPrce="30000000", asignBdgtAmt="33000000")
        self.assertTrue(screen.screen(n, _screen_config()).matched)
        n = _notice(title="OO본부 청사 실시설계 용역", presmptPrce="30000000", asignBdgtAmt="33000000")
        self.assertEqual(screen.screen(n, _screen_config()).excluded_by, "미매칭")

    def test_design_service_with_interest_keyword_is_collected(self):
        """10/19 결정 — 관심 키워드가 있으면 제작·설치 없는 설계 용역도 수집(울란바토르 공간기획·인테리어 설계 용역)."""
        for title in ("OO박물관 리모델링 기본 및 실시설계 용역", "OO 스타트업 타운 조성을 위한 공간기획 및 인테리어 설계 용역"):
            with self.subTest(title=title):
                n = _notice(title=title, presmptPrce="300000000", asignBdgtAmt="330000000")
                result = screen.screen(n, _screen_config())
                self.assertTrue(result.matched, result.excluded_reason)


class TestDesignatedPrespecOnly(unittest.TestCase):
    """2026-11-18 사용자 결정 — 지명경쟁은 사전규격 단계에서만 수집. 본공고 땐 업체가 이미 지명돼 필요 없음."""

    def test_designated_notice_dropped(self):
        n = _notice(title="OO박물관 전시물 제작 설치")
        n.contract_method = "지명경쟁"
        self.assertIsNone(scope.bid_category(n))
        result = scope.apply_scope([n])
        self.assertEqual((len(result.kept), result.dropped_designated, result.dropped_private), (0, 1, 0))

    def test_designated_prespec_kept(self):
        n = _notice(title="OO박물관 전시물 제작 설치")
        n.kind, n.contract_method = "사전규격", "지명경쟁"
        self.assertEqual(scope.bid_category(n), "사전규격")
        result = scope.apply_scope([n])
        self.assertEqual((len(result.kept), result.dropped_designated), (1, 0))

    def test_general_and_limited_competition_kept(self):
        for method in ("일반경쟁", "제한경쟁", "제한(총액)경쟁"):
            with self.subTest(method=method):
                n = _notice(title="OO박물관 전시물 제작 설치")
                n.contract_method = method
                self.assertEqual(len(scope.apply_scope([n]).kept), 1)


class TestDesignContest(unittest.TestCase):
    """2026-12-01 사용자 결정 — 설계공모도 '입찰' 유형으로 수집(10/16 결정 5번 '수집 안 함'을 대체)."""

    def test_award_method_design_contest_kept_as_bid(self):
        n = _notice(title="신안갯벌박물관 리모델링 기본 및 실시설계 용역", award="설계공모-일반설계공모")
        self.assertEqual(scope.bid_category(n), "입찰")
        self.assertEqual(len(scope.apply_scope([n]).kept), 1)

    def test_design_contest_with_private_contract_is_bid(self):
        """설계공모는 당선자와 수의계약이라 계약방법이 '수의계약'이어도 수의계약이 아니라 '입찰'로 센다."""
        n = _notice(title="OO도서관 건립 설계공모", award="설계공모-일반설계공모")
        n.contract_method = "수의계약"
        self.assertEqual(scope.bid_category(n), "입찰")

    def test_designated_design_contest_still_dropped(self):
        n = _notice(title="OO도서관 건립 설계공모", award="설계공모-일반설계공모")
        n.contract_method = "지명경쟁"
        self.assertIsNone(scope.bid_category(n))
        self.assertEqual(scope.apply_scope([n]).dropped_designated, 1)

    def test_proposal_contest_by_negotiation_kept(self):
        n = _notice(title="거제 지심도 산마루문화놀이터 명소화 사업 제안공모")
        self.assertEqual(scope.bid_category(n), "협상")


class TestMongoliaLikely(unittest.TestCase):
    """2026-10-19 사용자 요청: 공고명·첨부 장소에 몽골·몽골 지명이 있으면 "해외의심 몽골" 대신 "몽골 공고 유력"."""

    def _screen(self, title):
        return screen.screen(_notice(title=title), _screen_config())

    def test_title_mention(self):
        r = self._screen("몽골 울란바토르 스타트업 타운 조성을 위한 공간기획 및 인테리어 설계 용역")
        self.assertTrue(r.matched)
        self.assertEqual(r.mongolia, "공고명에 '몽골'")
        self.assertIsNone(r.overseas_suspect)
        self.assertEqual(self._screen("울란바토르 한국문화원 전시관 리모델링").mongolia, "공고명에 '울란바토르'")
        # 다른 표기도 잡는다
        self.assertEqual(self._screen("울란바타르 한국문화원 전시관 리모델링").mongolia, "공고명에 '울란바타르'")

    def test_mureung_needs_mongolia(self):
        self.assertIsNone(self._screen("동해 무릉계곡 체험관 전시물 제작 설치").mongolia)

    def test_attachment_venue(self):
        c = SimpleNamespace(screen_result=self._screen("OO 전시관 전시물 제작 설치"), overseas_attachment="몽골 울란바토르 시내")
        from nego.pipeline import Candidate
        self.assertEqual(Candidate.mongolia.fget(c), "첨부 장소: 몽골 울란바토르 시내")


class TestOverseas(unittest.TestCase):
    """결정 8번 — 팀원 수집기 규칙: 한국관 단독, 전시회류·해외 지명 + 단체관, 영문 국가 약자."""

    def _excluded(self, title):
        return screen.screen(_notice(title=title), _screen_config()).excluded_by == "해외개최"

    def test_excluded_titles(self):
        for title in (
            "CES 2027 통합한국관 조성운영 위탁용역",
            "NANO TECH 2027 한국관 장치/조성",
            "2026 홍콩 국제 전시회 단체관 전시디자인 및 설치용역",
            "2026 하노이 단체관 부스 조성",
            "2027 관계부처 해외홍보관 미국(KOREA360 USA) 총괄 운영 위탁용역",
        ):
            with self.subTest(title=title):
                self.assertTrue(self._excluded(title))

    def test_not_excluded_titles(self):
        for title in (
            "한국관광공사 홍보관 전시물 제작",
            "박람회 단체관람 버스 임차 및 체험관 운영",
            "부산 BUSAN 박물관 전시물 제작",
        ):
            with self.subTest(title=title):
                self.assertFalse(self._excluded(title))

    def test_korea_pavilion_needs_event_sign(self):
        """2026-10-20 — 국내 지명·전시실 '한국관'은 빼지 않고 의심 표시만(옥동 한국관~송현동 교통 개선공사가 해외로 빠졌음)."""
        self.assertFalse(self._excluded("옥동 한국관~송현동 교통사고 잦은곳 개선공사"))
        r = screen.screen(_notice(title="울산박물관 한국관 전시물 제작 설치"), _screen_config())
        self.assertTrue(r.matched)
        self.assertEqual(r.overseas_suspect, "제목에 '한국관' (해외 행사 표시 없음)")
        self.assertFalse(self._excluded("2026년 울산 한국관 체험관 리모델링"))
        self.assertFalse(self._excluded("울산 KTX역 한국관 안내시설 개선"), "국가 약자가 아닌 대문자 약어는 안 봄")
        self.assertTrue(self._excluded("KOR 한국관 부스 디자인"))
        for title in ("2027 UAE 두바이 의료기기전시회 한국관 전시디자인설치공사 입찰", "베트남 하노이 한국관 부스 조성",
                      "Interior Expo 한국관 조성"):
            with self.subTest(title=title):
                self.assertTrue(self._excluded(title))

    def test_mongolia_flag(self):
        r = screen.screen(_notice(title="울란바토르 박람회 한국관 조성"), _screen_config())
        self.assertTrue(r.matched)
        self.assertTrue(r.overseas_flag)

    def test_suspect_flag_only(self):
        r = screen.screen(_notice(title="두바이 홍보 전시관 콘텐츠 제작"), _screen_config())
        self.assertTrue(r.matched)
        self.assertEqual(r.overseas_suspect, "제목에 해외 지명 '두바이'")
        r = screen.screen(_notice(title="보행자 인도 정비 전시관 안내"), _screen_config())
        self.assertIsNone(r.overseas_suspect, "'인도'는 표시에서 뺀다")
        r = screen.screen(_notice(title="중앙선 영주~옹천 노후 연선전화기 개량공사 전시관"), _screen_config())
        self.assertIsNone(r.overseas_suspect, "'연선전화기'의 '선전'은 중국 선전이 아님(11/24)")


class TestSection(unittest.TestCase):
    """결정 9·10번 — 등록 품목(세부품명)만 맞아도 수집, 구역은 '세부품명'."""

    def test_held_product_without_keyword(self):
        n = _notice(title="OO청사 안내판 제작 설치", work_type="물품", dtilPrdctClsfcNo="5512171801",
                    dtilPrdctClsfcNoNm="안내판")
        r = screen.screen(n, _screen_config())
        self.assertTrue(r.matched)
        self.assertEqual(r.section, "세부품명")

    def test_keyword_section(self):
        r = screen.screen(_notice(title="OO박물관 전시물 제작"), _screen_config())
        self.assertEqual(r.section, "관심")

    def test_collection_codes_follow_held_file(self):
        config = load_config()
        held = {e["code"] for e in config.held_raw["heldProducts"]}
        self.assertEqual({e["code"] for e in config.screen.product_codes}, held)
        self.assertIn("7215409902", held)

    def test_bosu_construction_excluded(self):
        """결정 11번으로 뺐다가 10/19 점검 중 사용자 결정으로 무조건 제외로 — 띄어 써도, 관심 키워드가 있어도 뺀다."""
        for title in ("OO과학관 보수공사", "OO과학관 보수 공사"):
            r = screen.screen(_notice(title=title), _screen_config())
            self.assertFalse(r.matched, title)
            self.assertEqual(r.excluded_reason, "보수공사")


class TestSubitemOr(unittest.TestCase):
    """2026-10-20 제보(울산안전체험관) — "가) A 또는 B / 나) C"에서 "또는"은 가) 안에서만, 나)는 단독 요건."""

    ITEM = (
        "7) 직접생산확인증명서를 모두 소지한 자\n"
        "가) 세부품명번호 : 8111159901(정보시스템개발서비스) 또는 {b}(패키지소프트\n웨어개발 및 도입서비스)\n"
        "나) 세부품명번호 : 6010989901(실물모형 및 전시물)"
    )

    def test_or_stays_in_subitem(self):
        from nego import qualify

        for b in ("8111159801", "811159801"):  # 원문은 9자리 오기
            with self.subTest(b=b):
                groups = [[code for code, _ in g] for g in qualify._or_groups(self.ITEM.format(b=b))]
                self.assertEqual(groups, [["8111159901", b], ["6010989901"]])

    def test_disqualification_note_is_not_or_marker(self):
        """항목 끝 ※ "다음 중 어느 하나에 해당하는 경우에는 입찰참가자격이 없습니다"는 OR 표시가 아니다(실제 원인)."""
        from nego import qualify

        item = ("가. 다음 각 호의 조건을 모두 갖추어야 합니다.\n1) 비디오물제작업(업종코드 : 3244)으로 입찰참가 등록한 자\n"
                + self.ITEM.format(b="811159801")
                + "\n※ 확인서를 신청한 업체는 입찰참가가 가능하나 다음 중 어느 하나에 해당하는 경우에는 입찰참가자격이 없습니다.")
        groups = [[code for code, _ in g] for g in qualify._or_groups(item)]
        self.assertEqual(groups, [["3244"], ["8111159901", "811159801"], ["6010989901"]])
        # 9자리 오기는 이름이 같은 10자리 품목 번호로 바로잡는다
        r = qualify.evaluate_attachment_text([item], {"8111159801"}, {"8111159801": "패키지소프트웨어개발및도입서비스"})
        self.assertIn("패키지소프트웨어개발및도입서비스(8111159801)", [n for g in r.satisfied_groups for n in g.allowed_names])


class TestRegion(unittest.TestCase):
    """결정 7번 — 제외는 API로만, 시·군 단위까지. 첨부는 의심 표시."""

    COMPANY = "강원특별자치도 정선군"

    def test_city_level(self):
        self.assertEqual(region.from_api(["강원특별자치도 춘천시"], self.COMPANY).status, "미달")
        self.assertEqual(region.from_api(["강원특별자치도 정선군"], self.COMPANY).status, "충족")
        self.assertEqual(region.from_api(["강원특별자치도"], self.COMPANY).status, "충족")
        self.assertEqual(region.from_api(["강원특별자치도 춘천시", "강원특별자치도 정선군"], self.COMPANY).status, "충족")
        self.assertEqual(region.split_location(self.COMPANY), ("강원", "정선군"))

    def test_text_only_is_suspect_not_excluded(self):
        api = region.from_api([], self.COMPANY)
        text = region.from_text(["주된 영업소의 소재지가 경기도에 있는 업체"], self.COMPANY)
        from nego.pipeline import Candidate

        c = Candidate.__new__(Candidate)
        c.region_check, c.region_text = api, text
        self.assertEqual(c.region_suspect, "지역 제한 의심: 경기")
        stats = RunStats(screened_in=1)
        self.assertEqual(drop_region_unmet([c], stats), [c])

    def test_text_unmet_and_joint_forbidden_excluded(self):
        """2026-12-01 사용자 결정 — 첨부 공고문 지역 미달 + 공동수급 불허면 제외, 허용·정보 없음이면 표시만."""
        from nego import qualify
        from nego.pipeline import Candidate

        def cand(joint_name):
            c = Candidate.__new__(Candidate)
            c.region_check = region.from_api([], self.COMPANY)
            c.region_text = region.from_text(["주된 영업소의 소재지가 경기도에 있는 업체"], self.COMPANY)
            c.joint = qualify.parse_joint_supply(joint_name)
            c.is_candidate, c.excluded_reason = True, None
            return c

        forbidden, allowed, unknown = cand("공동수급불허"), cand("공동이행(전자)"), cand(None)
        self.assertFalse(forbidden.joint.allowed)
        self.assertTrue(allowed.joint.allowed)
        stats = RunStats(screened_in=3, candidates=3)
        self.assertEqual(drop_region_unmet([forbidden, allowed, unknown], stats), [allowed, unknown])
        self.assertEqual(forbidden.excluded_reason,
                         f"지역제한 (경기만 참가 — 지일 {forbidden.region_text.company}, 근거: 첨부 공고문, 공동수급 불허)")


class TestExpired(unittest.TestCase):
    """결정 4번 — 기준 마감이 지나면 수집에서 뺀다."""

    def test_drop_expired(self):
        def cand(deadline):
            return SimpleNamespace(schedule=screen.Schedule(deadline, None, None), is_candidate=True, excluded_reason=None)

        past, future, none = cand(datetime(2026, 9, 1)), cand(datetime(2026, 12, 1)), cand(None)
        stats = RunStats(screened_in=3)
        kept = drop_expired([past, future, none], datetime(2026, 10, 19), stats)
        self.assertEqual(kept, [future, none])
        self.assertEqual(stats.screened_out.get("마감 지남"), 1)


if __name__ == "__main__":
    unittest.main()
