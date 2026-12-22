"""코드 없이 글로 적힌 참가자격 — 이름 판정(업종·직접생산)과 "확인 필요" 칩(실적·인력·건축사사무소).

예문은 과거 제안요청서·공고문 원문 그대로다(jiil-past-contracts, 2026-09-30 조사).
"""

import unittest

from nego import qualify
from nego.text_requirements import flag_requirements, name_bundles

HELD = {
    "4442": "산업디자인전문회사(환경디자인분야)",
    "4990": "실내건축공사업",
    "6010989901": "실물모형및전시물",
    "6012100201": "조형물",
}
LOOKUP = {**HELD, "0002": "건축공사업", "4440": "산업디자인전문회사(시각디자인분야)"}


def judged(item, held=HELD):
    return [[(r.label, r.held) for r in b] for b in name_bundles(item, held, {**LOOKUP, **held})]


class TestNameJudgement(unittest.TestCase):
    def test_design_field_list_is_one_or_requirement(self):
        item = ("③「산업디자인진흥법」제9조의 규정에 의한 산업디자인 전문회사(시각디자인, 제품디자인, 종합디자인 분야 중 "
                "하나 이상)로 신고를 필한 업체")
        b = judged(item)
        self.assertEqual(len(b), 1)
        self.assertEqual([l for l, _ in b[0]], ["산업디자인전문회사(시각디자인분야)", "산업디자인전문회사(제품디자인분야)",
                                                 "산업디자인전문회사(종합디자인분야)"])
        self.assertFalse(any(h for _, h in b[0]), "지일 보유 목록(테스트)엔 환경디자인만 있음")

    def test_design_field_held(self):
        b = judged("가. 산업디자인 전문회사(환경 또는 종합디자인 분야)로 신고를 필한 업체")
        self.assertTrue(any(h for _, h in b[0]))

    def test_direct_production_by_name(self):
        b = judged("1) 「중소기업진흥에 관한 법률」의 규정에 의한 중소기업자로서 직접생산증명서(실물모형)을 소지한 업체")
        self.assertEqual(b, [[("실물모형", True)]], "보유 '실물모형및전시물'이 '실물모형'으로 시작")

    def test_direct_production_by_8_digit_class(self):
        item = "2) … 직접 생산증명서[조각(조형물)<물품번호 : 60121002>]를 소지한 업체"
        self.assertEqual(judged(item), [[("조형물(60121002)", True)]], "보유 6012100201의 앞 8자리")

    def test_numbered_subitems_are_all_required(self):
        item = ("가. 다음 각 조건을 모두 갖춘 업체 1) 산업디자인 전문회사(환경디자인 또는 종합디자인 분야)로 신고를 필한 업체 "
                "2) 「건설산업기본법」에 의한 실내건축공사업을 등록한 업체")
        self.assertEqual(len(judged(item)), 2, "하위 1)·2)는 따로 — 모두 필요")

    def test_longest_name_wins(self):
        self.assertEqual(judged("실내건축공사업으로 등록한 업체"), [[("실내건축공사업(4990)", True)]], "건축공사업을 따로 세지 않음")

    def test_unknown_or_non_requirement_text_is_not_judged(self):
        self.assertEqual(judged("건축사사무소를 개설한 자"), [], "사전에 없는 이름은 판정하지 않음")
        self.assertEqual(judged("공동수급체 대표사는 산업디자인전문회사(환경디자인분야)로 한다"), [])
        self.assertEqual(judged("사. 적격심사 평가대상 업종 및 평가비율\n종합 건축공사업 680,362,000 100%"), [])

    def test_name_only_subitem_inside_coded_item(self):
        """2026-10-01 하남역사박물관: 코드 있는 하위 항목 옆 "4) …에 따른 소프트웨어사업자"가 빠졌었다.
        분야 없는 통칭은 분야 중 하나를 보유하면 충족."""
        held = {**HELD, "1469": "소프트웨어사업자(디지털콘텐츠개발서비스사업)"}
        lookup = {**LOOKUP, "1426": "소프트웨어사업자", "1469": "소프트웨어사업자"}
        item = ("나. 나라장터(G2B)에 아래 자격을 모두 갖춘 업체\n"
                "   1) 직접생산확인증명서[실물모형및전시물, 세부품명번호: 6010989901]를 소지한 업체\n"
                "   2) 산업디자인전문회사[업종코드 4442] 로 등록되어 있는 업체\n"
                "   3) ｢소프트웨어산업 진흥법｣ 제24조(소프트웨어사업자의 신고)에 따른 소프트웨어사업자")
        ok = qualify.evaluate_attachment_text([item], set(held), held, lookup)
        self.assertEqual(ok.missing_groups, [])
        self.assertIn("소프트웨어사업자", [n for g in ok.satisfied_groups for n in g.allowed_names])
        miss = qualify.evaluate_attachment_text([item], set(HELD), HELD, lookup)
        self.assertEqual([g.allowed_names for g in miss.missing_groups], [["소프트웨어사업자"]])

    def test_satisfied_or_bundle_is_kept(self):
        """'환경디자인(4442) 또는 종합디자인(4444)'을 둘 다 보유해도 충족 요건에 "또는" 묶음으로 남는다(2026-10-01)."""
        item = "다. 산업디자인전문회사로 환경디자인(업종코드: 4442) 또는 종합디자인(업종코드: 4444)으로 업종을 등록한 업체"
        held = {**HELD, "4444": "산업디자인전문회사(종합디자인분야)"}
        result = qualify.evaluate_attachment_text([item], set(held), held, LOOKUP)
        ors = [g.allowed_names for g in result.satisfied_groups if g.group_no == "또는"]
        self.assertEqual(ors, [["산업디자인전문회사(환경디자인분야)(4442)", "산업디자인전문회사(종합디자인분야)(4444)"]])

    def test_attachment_evaluation_uses_names(self):
        items = ["산업디자인 전문회사(시각디자인 분야)로 신고를 필한 업체", "실내건축공사업(업종코드 4990)을 등록한 업체"]
        result = qualify.evaluate_attachment_text(items, set(HELD), HELD, LOOKUP)
        self.assertEqual([g.allowed_names for g in result.missing_groups], [["산업디자인전문회사(시각디자인분야)"]])


class TestFlags(unittest.TestCase):
    def test_track_record_split_across_pdf_lines(self):
        """2026-10-01 영주 과수거점산지유통센터: PDF가 금액과 "실적"을 다른 줄로 갈라 칩이 빠졌었다."""
        item = ("나 . 입찰공고일 기준 최근 3 년 이내 정부 및 지방자치단체 , 공공기관 , 농 · 축협 ( 농협중앙회 \n"
                "     및 계열사 포함 ) 에서 발주한 실내건축공사로서 단일공사 5 억원 ( 부가세 포함 ) 이상 \n"
                "     준공실적을 보유한 업체 이어야  하며 , 하도급으로 \n     이행한 실적은 인정하지 않습니다 .")
        flags = flag_requirements([item])
        self.assertEqual([f["kind"] for f in flags], ["실적"])
        self.assertIn("5 억원", flags[0]["text"])
        self.assertIn("준공실적", flags[0]["text"])

    def test_submission_form_is_not_a_requirement(self):
        form = "서식 17-2 참여인력 경력사항\n성명 소속 자격증 분야 종류 기술자등급 취득일"
        self.assertEqual(flag_requirements([form]), [])

    def test_track_record(self):
        items = ["8) 입찰공고일 기준으로 최근 3년 이내에 … 전시장의 제작·설치 실적이 단일 건으로 10억원 이상 준공실적이 있는 업체"]
        self.assertEqual([f["kind"] for f in flag_requirements(items)], ["실적"])

    def test_track_record_not_restricted_or_scoring_is_ignored(self):
        """실적 제한이 없다는 안내·적격심사 평가(배점) 설명은 실적 요건이 아니다(2026-10-01 제보: 부산 50+복합지원센터)."""
        for s in ["1) 수행능력평가 중 시공경험평가는 시공실적으로 입찰참가자격을 제한하지 아니한 입찰이며, 평가대상 업종 및 "
                  "평가비율은 실내건축공사 100%, 849,560,000원 (추정가격)입니다.",
                  "최근 5년간 유사용역 수행실적 10억원 이상: 배점 5점"]:
            self.assertEqual(flag_requirements([s]), [], s)
        # "적격심사 세부기준에 따라" 단일실적을 요구하는 건 참가 요건 — 그대로 잡는다
        keep = "1) 최근 5년 이내에 '조달청 일반용역 적격심사 세부기준'에 따라 단일실적 334백만원 이상 실물모형을 제작·설치한 실적을 보유한 업체"
        self.assertEqual([f["kind"] for f in flag_requirements([keep])], ["실적"])

    def test_track_record_needs_amount_or_count_over(self):
        """"최근 N년간 … X원 이상"처럼 금액·건수 + 이상이 있어야 실적 요건(2026-10-14 제보: 부산광역시 공고 제2026-2813호 —
        기간만 있는 평가 방법 설명이 칩으로 잡혔음)."""
        busan = ("※ 해당공사 시공실적은 관련법령에 따라 매년 정기적으로 관련협회에서 신고한 실적 중 관련협회에서 연도말 단위로 "
                 "최종확정한 최근 3년간 업종별 실적에 그 최종연도의 다음연도 1월 1일부터 입찰공고일까지 준공이 완료된 공사실적을 "
                 "합한 실적금액으로 평가합니다.")
        self.assertEqual(flag_requirements([busan]), [])
        for keep in ["최근 5년간 유사 전시 제작·설치 실적이 단일 5억 이상인 업체", "최근 3년간 유사용역 수행실적 3건 이상 보유 업체"]:
            self.assertEqual([f["kind"] for f in flag_requirements([keep])], ["실적"], keep)

    def test_site_briefing_is_not_flagged(self):
        """현장설명회 참석 요건은 찾지 않는다(2026-10-14 사용자 결정)."""
        for s in ["5) 사업 현장 설명회에 참가한 업체(불참자는 입찰에 참여 할 수 없음)", "※ 현장설명회 미참석시 응모신청 불가"]:
            self.assertEqual(flag_requirements([s]), [], s)

    def test_law_title_is_not_a_staff_requirement(self):
        """2026-10-14 제보: 「소프트웨어기술자 경력 및 … 지침」의 "기술자" + 뒤쪽 "직접생산확인증명서를 소지한 자"가 기술인력 칩이 됐음."""
        sw = ("「소프트웨어 진흥법」에 의한 소프트웨어사업자 중 「소프트웨어기술자 경력 및 소프트웨어사업자 실적 관리 지침"
              "(과학기술정보통신부고시 제2020-91호)」제15조에 따른 “컴퓨터관련 서비스사업” 분야의 신고를 필하였으며, "
              "「중소기업제품 구매촉진 및 판로지원에 관한 법률」제9조에 따라 직접생산확인증명서(세부품명: 공간정보DB구축서비스, "
              "세부품명번호 : 8115169901)를소지한 자이어야 합니다.")
        self.assertEqual(flag_requirements([sw]), [])

    def test_architect_office_and_staff(self):
        self.assertEqual([f["kind"] for f in flag_requirements(
            ["5) 「건축사법」 제7조의 규정에 의한 건축사 면허를 소지하고 건축사사무소를 개설하여 업무신고를 필한 자"])], ["건축사사무소"])
        self.assertEqual([f["kind"] for f in flag_requirements(["6) 기본 및 실시설계를 담당하는 자는 건축사 자격증을 보유한 자"])], ["인력"])


if __name__ == "__main__":
    unittest.main()


def test_attach_sources_names_file_and_zip_member():
    from nego.text_requirements import attach_sources

    flags = [
        {"kind": "인력", "text": "건축사 자격을 보유한 기술자 1인 이상 재직"},
        {"kind": "실적", "text": "최근 3년 이내 단일 실적 5억원 이상"},
        {"kind": "건축사사무소", "text": "어디에도 없는 문장"},
    ]
    files = [
        ("제안요청서.hwp", "가. 건축사 자격을\n보유한 기술자 1인 이상\n재직 업체"),
        ("입찰서류.zip", "=== [압축 안] 공고문.pdf ===\n나. 최근 3년 이내 단일 실적\n5억원 이상"),
    ]
    out = attach_sources(flags, files)
    assert out[0]["source"] == "제안요청서.hwp"
    assert out[1]["source"] == "입찰서류.zip › 공고문.pdf"
    assert "source" not in out[2]


def test_staff_flag_skips_scoring_table():
    from nego.text_requirements import flag_requirements

    table = ("○ 평가항목별 배점 구 분 | 평 가 항 목 | 배 점 | 비 고 기술능력 평 가 (80점) | "
             "정량적 | - 기업신용평가 (5점) | - 전문인력 보유현황 (6점) | - 사업수행 실적 (6점) | 20점 |")
    assert [f for f in flag_requirements([table]) if f["kind"] == "인력"] == []
    real = "다. 건축사 자격을 보유한 기술자 1인 이상이 재직 중인 업체"
    assert [f["kind"] for f in flag_requirements([real])] == ["인력"]


def test_sub_line_flag_shows_head_and_siblings():
    """남원 어린이과학체험관 — "- 전시제작… 5억원 이상" 한 줄만 보여 기간·두 번째 실적 조건이 빠져 보였음."""
    from nego.text_requirements import flag_requirements

    item = ("9) 다음 사항에 해당되는 업체(공고일 기준 최근 3년간, 부가가치세 포함)\n"
            "  - 전시제작·설치 준공실적이 단일 건으로 5억원 이상\n"
            "  - 과학관 기초과학분야 전시제작·설치 준공실적이 단일건으로 3억원이상")
    text = flag_requirements([item])[0]["text"]
    assert text.splitlines() == [
        "9) 다음 사항에 해당되는 업체(공고일 기준 최근 3년간, 부가가치세 포함)",
        "- 전시제작·설치 준공실적이 단일 건으로 5억원 이상",
        "- 과학관 기초과학분야 전시제작·설치 준공실적이 단일건으로 3억원이상",
    ]


def test_sub_line_flag_with_many_siblings_keeps_only_head_and_match():
    from nego.text_requirements import flag_requirements

    item = ("○ 입찰참가자격: 각 호를 모두 충족하여야 함\n  - 시행령 제13조 자격\n  - 실내건축공사업(4990)\n"
            "  - 산업디자인 전문회사(4442)\n  - 최근 3년 이내 단일 용역 5천만원 이상 실적이 있는 업체\n  - 경기도 소재 업체")
    assert flag_requirements([item])[0]["text"].splitlines() == [
        "○ 입찰참가자격: 각 호를 모두 충족하여야 함", "- 최근 3년 이내 단일 용역 5천만원 이상 실적이 있는 업체"]


def test_flag_summaries_have_same_shape():
    """2026-10-02 사용자 요청 — 원문 표기가 제각각이라 칩 팝업에 핵심 항목 표를 먼저 보여준다."""
    from nego.text_requirements import summarize_flag

    assert summarize_flag({"kind": "실적", "text": "◦ 공고일로부터 최근 3년 이내(용역 완료일 기준, 완료된 건 限) 관급사업 단일(1건 이상) "
                                                  "실적이 100,000,000원(부가가치세 포함) 이상인자"}) == [
        ["기간", "최근 3년"], ["금액", "단일 1억원 이상"], ["대상", "관급사업"], ["비고", "부가세 포함 금액"]]
    assert summarize_flag({"kind": "실적", "text": "입찰공고일 기준 최근 3년 이내에 … 경관조명분야 (야간경관 기본계획 등, 단일건으로 "
                                                  "50백만원 이상) 실적(용역‧물품)이 있는 업체"})[1] == ["금액", "단일 5천만원 이상"]
    assert summarize_flag({"kind": "인력", "text": "6) 기본 및 실시설계를 담당하는 자는 건축사 자격증을 보유한 자"}) == [
        ["역할", "기본 및 실시설계"], ["자격", "건축사 자격증"]]
    assert summarize_flag({"kind": "건축사사무소", "text": "5) 「건축사법」 제7조의 규정에 의한 건축사 면허를 소지하고 건축사사무소를 개설"}) == [
        ["요건", "건축사사무소 개설 신고(등록)"], ["근거", "건축사법 제7조"]]


def test_large_company_restriction_is_not_a_requirement():
    """고흥분청문화박물관 실감콘텐츠 — "대기업 및 중견기업 소프트웨어 사업자는 본 입찰에 참여할 수 없으며"에서
    원문에 없는 소프트웨어사업자 요건이 생겼음(2026-10-02). 요건 항목 안 "※ … 대기업 참여는 불가" 주석도 그 문장만 뺀다."""
    from nego.text_requirements import name_bundles

    lookup = {"1468": "소프트웨어사업자", "1469": "소프트웨어사업자", "1470": "소프트웨어사업자"}
    held = {"1469": "소프트웨어사업자(디지털콘텐츠개발서비스사업)", "3244": "비디오물제작업"}
    clause = ("라. 본 과업은 소프트웨어분야 과업금액이 20억원 미만인 사업으로서,「대기업인 소프트웨어사업자가 참여할 수 있는 "
              "사업금액의 하한」에 의거 대기업 및 중견기업 소프트웨어 사업자는 본 입찰에 참여할 수 없으며")
    assert name_bundles(clause, held, lookup) == []
    item = ("3) 「소프트웨어 진흥법」에 의한 소프트웨어사업자(디지털콘텐츠개발서비스사업) 또는 비디오물제작업으로 등록한 자\n"
            "   ※ 소프트웨어 진흥법 제48조에 의한 중소 소프트웨어사업자의 사업 참여 지원에 따라 대기업 참여는 불가함.")
    labels = [r.label for b in name_bundles(item, held, lookup) for r in b]
    assert labels == ["소프트웨어사업자(디지털콘텐츠개발서비스사업)(1469)", "비디오물제작업(3244)"]


def test_prohibition_sentence_names_are_not_requirements():
    """대기업이라는 말 없이 금지·제한만 적은 문장도 이름 판정에서 뺀다 — 고흥 사례가 다른 표현으로 재발하지 않게."""
    from nego.text_requirements import name_bundles

    lookup = {"1469": "소프트웨어사업자", "1470": "소프트웨어사업자", "0006": "실내건축공사업"}
    held = {"1469": "소프트웨어사업자(디지털콘텐츠개발서비스사업)"}
    for clause in ["사. 본 사업은 정보시스템 구축사업으로 소프트웨어사업자의 하도급 참여를 금지한다",
                   "아. 실내건축공사업자는 본 입찰에 참가할 수 없음",
                   "자. 소프트웨어사업자 중 상호출자제한기업집단 소속 기업은 제외함"]:
        assert name_bundles(clause, held, lookup) == [], clause
    # 동사 없이 나열한 진짜 요건은 그대로 판정 (과거 문서: "1) 「산업디자인 진흥법」제9조에 따른 산업디자인 전문회사(…)")
    listed = "4)「소프트웨어산업진흥법」제24조에 의한 소프트웨어사업자(디지털콘텐츠개발서비스사업)"
    assert name_bundles(listed, held, lookup) != []


def test_track_summary_always_shows_period_and_amount():
    # 10/2 요청: 실적 칩 팝업엔 기간(연도)·금액이 늘 보이게 — "최근 3년(완료일자 기준) 내" 표기도 기간으로 읽는다
    from nego.text_requirements import _track_summary
    rows = dict(_track_summary("(실적건수) 입찰공고일 기준 최근 3년(완료일자 기준) 내 해당기관이 수행 완료한 10억원 이상의 유사용역 건수의 총합"))
    assert rows["기간"] == "최근 3년 (완료일자 기준)"
    assert rows["금액"] == "10억원 이상"
    assert dict(_track_summary("최근 5개년간 단일 1억원 이상"))["기간"] == "최근 5년"
    assert dict(_track_summary("2021년 이후 준공한 전시 실적 1억원 이상"))["기간"] == "2021년 이후"
    missing = dict(_track_summary("유사 실적을 보유한 자"))
    assert missing["기간"] == "원문에서 못 찾음" and missing["금액"] == "원문에서 못 찾음"


# ── "어느 하나"·"중 1개 이상"은 그 표시가 든 하위 항목에만 (10/19) ─────────────
YANGNAM = (
    "가. 아래 각 호의 요건을 모두 충족하는 업체이어야 한다.\n"
    "(1) 「지방자치단체를 당사자로 하는 계약에 관한 법률」 시행령 제13조 및 시행규칙 제14조에 따른 입찰참가자격을 갖추고, "
    "같은 법 시행령 제92조(부정당업자의 입찰참가자격 제한)에 해당하지 아니한 업체\n"
    "(2) 「중소기업기본법」 제2조에 따른 중소기업 또는 「소상공인 보호 및 지원에 관한 법률」 제2조에 따른 소상공인으로서, "
    "중소기업확인서 또는 소상공인확인서를 보유한 업체\n"
    "(3) 국가종합전자조달시스템(나라장터)에 입찰참가자격 등록마감일시까지 「산업디자인진흥법」 제9조에 따라 "
    "산업디자인전문회사로 등록된 업체로서 다음 중 어느 하나에 해당하는 자\n"
    "① 종합디자인 전문분야 (업종코드 4444)\n"
    "② 환경디자인 전문분야 (업종코드 4442)\n"
    "(4) 「중소기업제품 구매촉진 및 판로지원에 관한 법률」 제9조 및 같은 법 시행령 제10조에 따라 아래의 직접생산확인증명서를 보유한 업체\n"
    "① 세부품명 : 조형물\n"
    "② 세부품명번호 : 6012100201\n"
    "(5) 「건설산업기본법」에 따른 전문건설업 등록업체로서, 다음 업종 중 1개 이상 면허를 보유한 업체\n"
    "① 금속창호·지붕건축물조립공사업(4991)\n"
    "② 철강구조물공사업(4998)\n"
    "(6) 「지방자치단체를 당사자로 하는 계약에 관한 법률」 제31조의5 및 같은 법 시행령 제93조에 따라 조세포탈 등으로 "
    "유죄판결이 확정된 날부터 2년이 경과하지 아니한 자는 입찰에 참여할 수 없다."
)
HWAWON = (
    "가. 「지방자치단체를 당사자로 하는 계약에 관한 법률」 시행령 제13조, 제20조 및 같은 법 시행규칙 제14조에 의한 요건을 갖추고, "
    "아래 조건을 모두 충족한 업체 \n"
    "    1)「소프트웨어 진흥법」 제24조에 의한 소프트웨어사업자(디지털콘텐츠개발서비스사업)[업종코드 1469]로 입찰참가 등록한 자\n"
    "    2)「영화 및 비디오물의 진흥에 관한 법률」제57조에 의한 비디오물제작 [업종코드 3244](허용업종코드 : "
    "음반·음악영상물제작업[업종코드 3243] 또는 문화산업전문회사[업종코드 3276])로 신고한 업체\n"
    "    3)「산업디자인진흥법」 제9조제2항의 규정에 의한 산업디자인전문회사(시각 디자인분야, 환경디자인분야, "
    "종합디자인분야 중 1개 이상) 신고를 필한 업체\n"
    "    4)「건설산업기본법 시행령」제7조에 의한 실내건축공사업(업종코드 4990) 등록한 업체\n"
    "    5)「중소기업제품 구매촉진 및 판로지원에 관한 법률」에 의한 중소기업자로서제9조 및 같은 법 시행령 제10조 규정에 따라 "
    "“조형물(세부품명번호 : 6012100201)”직접생산확인증명서를 소지한 업체\n"
)


def _codes(item):
    return [[c for c, _ in b] for b in qualify._or_groups(item)]


def test_or_marker_scoped_to_its_sub_item():
    # 양남 물빛사랑교: (3)"어느 하나"·(5)"중 1개 이상"만 OR, (4) 조형물은 따로 필요
    assert _codes(YANGNAM) == [["4444", "4442"], ["6012100201"], ["4991", "4998"]]
    assert qualify.evaluate_attachment_text([YANGNAM], {"4442", "4991", "6012100201"}).passes
    no_metal = qualify.evaluate_attachment_text([YANGNAM], {"4442", "6012100201"})
    assert [g.allowed_names for g in no_metal.missing_groups] == [
        ["금속창호·지붕건축물조립공사업(4991)", "철강구조물공사업(4998)"]]
    # 예전엔 다섯 코드가 한 묶음이라 4442 하나만 있어도 충족으로 봤다
    assert not qualify.evaluate_attachment_text([YANGNAM], {"4442"}).passes


def test_scoped_or_marker_does_not_collapse_all_conditions():
    # 달성군 화원 역사문화체험관: "중 1개 이상"은 3)(이름 판정)에만 — 나머지 1)·2)·4)·5)는 그대로 모두 필요
    assert _codes(HWAWON) == [["1469"], ["3244", "3243", "3276"], ["4990"], ["6012100201"]]
    held_names = {"4990": "실내건축공사업", "1469": "소프트웨어사업자(디지털콘텐츠개발서비스사업)"}
    res = qualify.evaluate_attachment_text([HWAWON], {"1469", "3244", "4990"}, held_names)
    missing = [g.allowed_names for g in res.missing_groups]
    assert ["조형물(6012100201)"] in missing
    # 3)은 이름으로 판정: 디자인 분야 셋 중 하나(OR) — 하나도 없으니 그 묶음 하나가 미달
    design = [m for m in missing if any("산업디자인전문회사" in n for n in m)]
    assert len(design) == 1 and len(design[0]) == 3
    with_design = qualify.evaluate_attachment_text(
        [HWAWON], {"1469", "3244", "4990", "6012100201", "4442"},
        {**held_names, "4442": "산업디자인전문회사(환경디자인분야)"})
    assert with_design.passes


def test_or_marker_in_head_still_covers_whole_item():
    item = "바. 다음 중 어느 하나에 해당하는 자\n1) 종합디자인 전문분야(업종코드 4444)\n2) 환경디자인 전문분야(업종코드 4442)"
    assert _codes(item) == [["4444", "4442"]]
    # 하위 항목이 없으면 "중 1개 이상"은 항목 전체를 OR로 만들지 않는다
    flat = "실내건축공사업(업종코드 4990) 및 산업디자인전문회사(시각, 환경 중 1개 이상)[업종코드 4442] 모두 등록한 자"
    assert _codes(flat) == [["4990"], ["4442"]]


class TestUnknownIndustryFlag(unittest.TestCase):
    """2026-10-19 사용자 결정: 코드 없이 이름만 적은 업종 요건 중 이름 사전에 없는 것은 "업종 요건" 확인 필요 칩으로."""

    def industry(self, items):
        return [f for f in flag_requirements(items, HELD, LOOKUP) if f["kind"] == "업종"]

    def test_gumi_engineering_and_fire_design(self):
        """구미시 스타트업 필드 공용공간 리모델링 공사 설계용역 공고문(PDF라 글자 사이가 띄어짐)."""
        items = [
            "3.1.2. ｢ 엔지니어링산업진흥법령 ｣ 에 의한 정보통신부문 ( 정보통신분야 ) 에 엔지니 어링사업자 로 신고를 필한 자 "
            "또는 ｢ 기술사법령 ｣ 에 의한 정보통신부문 ( 정보통신분야 ) 에 기술사사무소 를 등록한 자",
            "3.1.3. ｢ 소방시설공사업법령 ｣ 에 의한 일반소방시설설계업 ( 기계 및 전기 ) 또는 전문소방시설설계업 으로 등록한 자",
        ]
        flags = self.industry(items)
        self.assertEqual(len(flags), 1)
        self.assertEqual(flags[0]["names"], ["엔지니어링사업자", "기술사사무소", "일반소방시설설계업", "전문소방시설설계업"])
        self.assertEqual(flags[0]["summary"], [["업종", "엔지니어링사업자 / 기술사사무소 / 일반소방시설설계업 / 전문소방시설설계업"]])

    def test_jecheon_long_field_bracket(self):
        item = ("나.「엔지니어링산업진흥법」제21조의 규정에 따라 건설부문 (도로‧공항, 토목구조)에 신고를 필한 업체 또는「기술사법」 "
                "제6조의 규정에 의거 동일분야 기술사사무소 등록을 필한 업체로 「건설기술진흥법」제 26조에 따른 "
                "건설기술용역업〔종합 또는 설계·사업관리(일반) 또는 설계·사업관리(설계 등 용역)〕을 등록한 업체이어야 합니다.")
        # 첫 조건은 업종 이름 없이 법 이름으로만 적혀 있다 — 엔지니어링사업자(건설부문)
        # 첫 조건은 법 이름으로만 적혔고, 건설기술용역업은 괄호 분야를 "또는"으로 나열 — 분야마다 따로(사용자 요청: 4가지)
        self.assertEqual(
            self.industry([item])[0]["names"],
            ["엔지니어링사업자(건설부문)", "기술사사무소", "건설기술용역업(종합)", "건설기술용역업(설계·사업관리)"],
        )

    def test_known_or_held_alternative_not_flagged(self):
        """사전에 있는 업종은 이름 판정이 보고, 지일 보유 업종과 "중 하나"로 나열되면 이미 채워진다."""
        self.assertEqual(self.industry(["1) 「건설산업기본법」에 의한 실내건축공사업을 등록한 업체"]), [])
        self.assertEqual(self.industry(["② 전문건설업(실내건축공사업, 도장공사업 중 하나 이상)으로 등록된 업체"]), [])
        self.assertEqual(self.industry(["2) 「산업디자인진흥법」에 의한 산업디자인 전문회사(환경디자인 분야) 신고를 필한 업체"]), [])

    def test_code_or_document_sentences_not_flagged(self):
        self.assertEqual(self.industry(["다. 공공측량업(5023) 또는 측지측량업(5021)에 등록된 업체"]), [])
        self.assertEqual(self.industry(["※ 최근 연도 결산 신고된 SW사업자 신고확인서, 정보통신공사업등록증 제출"]), [])


class TestParenOr(unittest.TestCase):
    """2026-10-21 제보: 하동군 군도 및 농어촌도로 전산화 용역 R26BK01775480 — "측지측량업(또는 공공측량업), 수치지도제작업의 등록을
    모두 필한"을 항목 전체 "또는"으로 봐서 팝업에 "수치지도제작업 또는 측지측량업"이 따로 생겼다."""

    ITEM = ("나. 공고일 현재「공간정보의 구축 및 관리 등에 관한 법률」제44조에 의한 측지측량업(또는 공공측량업), 수치지도제작업의 "
            "등록을 모두 필한 업체")

    def bundles(self, lookup):
        return [sorted(r.code for r in b) for b in name_bundles(self.ITEM, HELD, {**LOOKUP, **lookup})]

    def test_or_only_inside_parenthesis(self):
        got = self.bundles({"5021": "측지측량업", "5023": "공공측량업", "5029": "수치지도제작업"})
        self.assertEqual(sorted(got), [["5021", "5023"], ["5029"]])

    def test_unknown_alternative_is_not_judged(self):
        """괄호 속 대안을 사전에서 못 찾으면 앞 이름도 "필수"로 두지 않는다 — 대안 보유 업체가 미달이 된다."""
        self.assertEqual(self.bundles({"5021": "측지측량업", "5029": "수치지도제작업"}), [["5029"]])

    def test_or_outside_parenthesis_still_whole_item(self):
        item = "가. 측지측량업 또는 수치지도제작업을 등록한 업체"
        lookup = {**LOOKUP, "5021": "측지측량업", "5029": "수치지도제작업"}
        self.assertEqual([sorted(r.code for r in b) for b in name_bundles(item, HELD, lookup)], [["5021", "5029"]])


class TestJointRegionFlag20261125(unittest.TestCase):
    """(11/25 사용자 요청) 입찰참가자격의 지역의무공동도급 — '지역의무공동도급' 칩(요약: 지역·참여 비율·단독 참가)."""

    # PDF에서 읽힌 모양 그대로(글자 띄움·줄바꿈) — 올려 준 공고문 3.1.1
    PDF_ITEM = (
        " 3.1. 「 정보통신공사업법령 」 에 의한  정보통신공사업 을 등록한 자이어야 합니다 . \n"
        "  3.1.1.  본 공사는 지역의무공동도급 이 적용되는 공사로서 서울특별시 에 법인등 \n"
        "기사항증명서상 본점 소재지 ( 개인사업자인 경우에는 사업자등록증 또는 관 \n"
        "련 법령에 따른 허가 · 인가 · 면허 · 등록 · 신고 등에 관련된 서류에 기재된 \n"
        "사업장의 소재지 ) 를 둔 지역업체 [ 입찰공고일 현재 해당업체의 전입일 다음 \n"
        "날부터 기산하여 90 일 이상 소재하여야 하며 , 입찰일 ( 낙찰자는 계약체결일 ) \n"
        "까지 계속 유지하여야 함 ] 의 시공참여비율이 전체 공사금액의 49 % 이상 ( 대 \n"
        "표사가 지역업체인 경우에도 의무비율 이상이여야 함 ) 으로 공동계약을 하 \n"
        "여야 합니다 .  다만 , 입찰참가자격을 모두 갖춘 지역업체는 단독으로 입찰에 \n"
        "참여할 수 있습니다 .  \n"
        "  3.1.2. ｢ 국가계약법 시행령 ｣ 제 72 조 제 4 항 ( 공동계약 ) 에 따라 해당 지역업체와 \n"
        "그 외 지역업체 간에는 계열회사가 공동수급체를 구성할 수 없습니다 .")

    def flag(self, items):
        return next((f for f in flag_requirements(items) if f["kind"] == "지역공동도급"), None)

    def test_pdf_text_chip_with_summary(self):
        f = self.flag([self.PDF_ITEM])
        self.assertIsNotNone(f)
        self.assertEqual(dict(f["summary"]), {"지역": "서울특별시", "지역업체 참여 비율": "49% 이상",
                                               "대표사": "대표사가 지역업체여도 의무 비율 이상",
                                               "단독 참가": "입찰참가자격을 모두 갖춘 그 지역 업체만"})
        self.assertIn("단독으로 입찰에 참여할 수 있습니다", f["text"])
        self.assertNotIn("계열회사", f["text"])

    def test_plain_wording_without_term(self):
        item = "다. 경상북도에 본점을 둔 지역업체의 시공참여비율이 30% 이상이 되도록 공동도급하여야 합니다."
        f = self.flag([item])
        self.assertEqual(dict(f["summary"])["지역"], "경상북도")
        self.assertEqual(dict(f["summary"])["지역업체 참여 비율"], "30% 이상")

    def test_no_chip_for_plain_region_limit_or_affiliate_rule(self):
        self.assertIsNone(self.flag(["가. 강원특별자치도에 본점 소재지를 둔 업체"]))
        self.assertIsNone(self.flag(["해당 지역업체와 그 외 지역업체 간에는 계열회사가 공동수급체를 구성할 수 없습니다."]))

    def test_region_judgement_still_ignores_it(self):
        """지역 판정은 지역의무공동도급 문장을 참가 제한으로 보지 않는다 — 공고는 지역 미달로 빠지지 않고 칩만 붙음."""
        from nego import region
        self.assertIsNone(region.from_text([self.PDF_ITEM], "강원특별자치도 정선군"))


def test_law_named_industries_and_market_entry_notes():
    """국방·한전 공고문처럼 업종을 법 이름으로만 적은 요건도 판정, 상호시장 진출·분리발주 안내는 요건이 아님(2026-12-22)."""
    import json

    lookup = {**LOOKUP, **json.load(open("config/code_names.json", encoding="utf-8"))["names"]}

    def j(item):
        return [sorted((r.label, r.held) for r in b) for b in name_bundles(item, HELD, lookup)]

    # 인제 지중화 설계용역(E012608811) — 지일 미보유
    assert j("가. 「전력기술관리법」 제14조 및 동법 시행령 제27조에 의한 종합설계업 또는 전문설계업(1종) 등록 업체") == [
        [("설계업(전문설계1종)(1106)", False), ("설계업(종합설계)(1105)", False)]]
    assert j("가. 전력기술관리법 제14조에 의한 전문감리업 또는 종합감리업 등록을 필한 업체") == [
        [("감리업(전문감리)(1109)", False), ("감리업(종합감리)(1108)", False)]]
    # 국방 (26-신-21) — 1) 건축·토목건축 중 하나 2) 다섯 업종 모두
    got = j("가. 참가자격 : 아래의 자격을 갖춘 업체 1)「건설산업기본법」에 의거 건축공사업 또는 토목건축공사업을 등록한 업체 "
            "2) 지반조성·포장공사업, 실내건축공사업, 금속창호·지붕건축물 조립공사업, 도장·습식·방수·석공사업, 철근·콘크리트공사업을 모두 등록한 업체")
    assert [("건축공사업(0002)", False), ("토목건축공사업(0003)", False)] in got
    assert [("실내건축공사업(4990)", True)] in got and [("도장ㆍ습식ㆍ방수ㆍ석공사업(4992)", False)] in got
    # 종합건설업자용 안내·괄호 속 대안·"아래 항목 중 1개"·분리발주 — 지일(실내건축) 충족으로 남아야 함
    assert j("가. 본 입찰에 참가하는 종합건설사업자(건축공사업 또는 토목건축공사업)는 건설산업기본법 제16조 제3항에 따라 등록기준을 갖추어야 합니다.") == []
    assert j("가. 전문건설업 중 실내건축공사업(상호시장진출허용으로 건축공사업도 가능)을 등록한 자이어야 합니다.") == [
        [("건축공사업(0002)", False), ("실내건축공사업(4990)", True)]]
    assert j("가. 아래의 항목 중 1개를 충족하는 업체 1) 실내건축공사업 등록을 필한 업체 2) 건축공사업(토목건축공사업 허용) 등록을 필한 업체") == [
        [("건축공사업(0002)", False), ("실내건축공사업(4990)", True), ("토목건축공사업(0003)", False)]]
    assert j("마. 「건설산업기본법」에 의한 건축공사업 또는 토목건축공사업을 등록한 자로서, 같은 법 제16조에 따른 전문공사 상호시장 진출 관련 "
             "시공자격 및 등록기준을 충족한 자") == []
    # 견적 과업지시서 표(공사별 분리발주) — 칸마다 줄이 나뉨
    assert any(r[1] for b in j("라. 공사별 관련 법령에 따라 해당 공사의 자격을 갖춘 사업자\n(A)\n실내건축공사\n"
                                " - 「건설산업기본법」에 따른 “실내건축공사업”을 등록한 사업자\n공사별\n분리발주\n(B)\n전기공사\n"
                                " - 「전기공사업법」에 따른 “전기공사업”을 등록한 사업자") for r in b)
    # 글자를 띄워 쓴 "또 는"
    assert len(j("「건설산업기본법」제9조 에 따 른 종 합공 사업 중  건축 공 사업 또 는  토 목건축 공 사업을 등록한 업체")) == 1
