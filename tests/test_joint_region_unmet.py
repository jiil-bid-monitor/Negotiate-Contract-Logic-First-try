"""2026-12-18 사용자 결정 — 지역의무공동도급(강원이 아니면 제외)과 공동수급 불허 + 자격 미달(첨부 판정 포함) 제외."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nego import qualify, region  # noqa: E402
from nego.pipeline import Candidate, RunStats, drop_joint_forbidden_unmet, drop_region_unmet  # noqa: E402
from nego.text_requirements import supplement_joint_region  # noqa: E402
from webapp.collect import drop_joint_region_cards  # noqa: E402

COMPANY = "강원특별자치도 정선군"
SEOUL = ("본 공사는 지역의무공동도급이 적용되는 공사로서 서울특별시에 주된 영업소(본점) 소재지를 둔 지역업체의 시공참여비율이 "
         "전체 공사금액의 49% 이상 …공동계약을 체결하여야 한다. 다만 지역업체는 단독으로 입찰에 참여할 수 있다.")
GANGWON = SEOUL.replace("서울특별시", "강원특별자치도")


def cand(flag_text=None, joint=None, missing=0):
    c = Candidate.__new__(Candidate)
    c.region_check = region.from_api([], COMPANY)
    c.region_text = None
    c.text_flags = [{"kind": "지역공동도급", "text": flag_text}] if flag_text else []
    c.joint = qualify.parse_joint_supply(joint)
    groups = [qualify.LicenseGroup(group_no="1", allowed_names=["정보통신공사업(0036)"])] * missing
    c.qualification = qualify.QualificationResult(total_groups=1, missing_groups=groups, passes=not missing, checked=True)
    c.is_candidate, c.excluded_reason = True, None
    return c


class JointRegionTest(unittest.TestCase):
    def test_non_gangwon_joint_region_excluded(self):
        other, own, unknown, plain = cand(SEOUL), cand(GANGWON), cand("지역의무공동도급이 적용되는 공사로서 지역업체 49% 이상"), cand()
        stats = RunStats(screened_in=4, candidates=4)
        self.assertEqual(drop_region_unmet([other, own, unknown, plain], stats), [own, unknown, plain])
        self.assertFalse(other.is_candidate)
        self.assertTrue(other.excluded_reason.startswith("지역제한 (지역의무공동도급 — 서울특별시 지역업체 49% 이상 참여 필요, 본점 "))
        self.assertEqual(stats.screened_out["지역제한"], 1)

    def test_joint_forbidden_and_unmet_excluded(self):
        forbidden, allowed, unknown, ok = cand(joint="공동수급불허", missing=1), cand(joint="공동이행(전자)", missing=1), \
            cand(joint=None, missing=1), cand(joint="공동수급불허")
        stats = RunStats(screened_in=4, candidates=4)
        self.assertEqual(drop_joint_forbidden_unmet([forbidden, allowed, unknown, ok], stats), [allowed, unknown, ok])
        self.assertTrue(forbidden.excluded_reason.startswith("공동수급불가 자격미달 (요구 자격 "))
        self.assertEqual(stats.screened_out["공동수급불가 자격미달"], 1)


# R26BK01866090 — 참가자격 칩 문장엔 지역이 없고 "2. 입찰 및 계약방법"에만 적힘(2026-12-22)
CUT = "지역의무공동도급 대상공사이며, 상세내용은 아래 '4."
BODY = "2. 입찰 및 계약방법\n다. 인천광역시 지역의무공동도급 대상공사입니다.\n라. 적격심사 대상공사입니다."


class RegionOutsideFlagTest(unittest.TestCase):
    def test_region_read_from_notice_body(self):
        for body in (BODY, "인 천 광 역 시  지역의무\n공동도급 대상", "인천 지역의무공동도급 대상공사"):
            c = cand(CUT)
            self.assertTrue(supplement_joint_region(c.text_flags, [body]), body)
            self.assertEqual(drop_region_unmet([c], RunStats(screened_in=1, candidates=1)), [], body)
            self.assertIn("인천광역시", c.excluded_reason)
            self.assertIn(["지역", "인천광역시"], c.text_flags[0]["summary"])

    def test_address_negation_and_gangwon_kept(self):
        for body in ("발주기관 주소: 인천광역시 중구 공항로 272", "인천광역시 지역의무공동도급 대상 아님",
                     BODY.replace("인천광역시", "강원특별자치도")):
            c = cand(CUT)
            supplement_joint_region(c.text_flags, [body])
            self.assertEqual(drop_region_unmet([c], RunStats(screened_in=1, candidates=1)), [c], body)

    def test_carried_cards(self):
        card = lambda no, text: {"notice_no": no, "region_check": {"company": COMPANY},
                                 "text_flags": [{"kind": "지역공동도급", "text": text}]}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "attachment_text").mkdir()
            (Path(tmp) / "attachment_text" / "R1_000_1_공고문.txt").write_text(BODY, encoding="utf-8")
            kept, dropped = drop_joint_region_cards(
                [card("R1", CUT), card("R2", CUT), card("R3", SEOUL), card("R4", GANGWON)], tmp)
        self.assertEqual([c["notice_no"] for c in kept], ["R2", "R4"])
        self.assertEqual([c["notice_no"] for c in dropped], ["R1", "R3"])
        self.assertTrue(dropped[0]["excluded_reason"].startswith("지역제한 (지역의무공동도급 — 인천광역시"))


if __name__ == "__main__":
    unittest.main()


D2B_NOTICE = ("2. 입찰에 부치는 사항\n  가. 공 사 명 : 26-A-00부대 통신공사\n3. 입찰참가자격 / 제한\n"
              "  가. 「정보통신공사업법」에 의거 정보통신공사업을 등록한 업체에 한합니다.\n"
              "  나. 입찰공고일 전일 기준으로 계약체결일까지 주 대표업체의 법인등기부상 본점 소재지가 서울특별시 또는 경기도인 업체에 한합니다.\n"
              "4. 입찰 및 계약방식\n  가. 총액입찰 대상공사입니다.\n5. 공동계약 : 미허용\n6. 입찰무효\n")


class D2bJointFromNoticeTest(unittest.TestCase):
    """2026-12-21 사용자 — 국방 공고는 공동수급 칸이 없어 공고문 '공동계약 : 미허용'으로 채워 지역·자격 미달 제외에 씀."""

    def test_joint_line_forms(self):
        for line, allowed in [("5. 공동계약 : 미허용", False), ("4. 공동도급: 미허용", False), ("자. 공동계약허용범위 : 미허용", False),
                              ("다. 공동계약 및 하도급 : 미허용", False), ("4. 공동계약 : 허용", True),
                              ("4. 「국가계약법」 제25조(공동계약) : 허용.", True), ("  다. 공동도급계약에 관한 사항 : 해당없음", False),
                              (" 마. 공동도급계약에 관한 사항 : 해당사항 없음", False), ("※ 공동도급에 관한 사항 : 공동도급 불가", False)]:
            with self.subTest(line=line):
                self.assertEqual(qualify.joint_from_text(f"1. 개요\n{line}\n").allowed, allowed)
        # 본문 문장 속 '공동계약'은 안 읽음
        self.assertIsNone(qualify.joint_from_text("  라) 공동수급체를 구성하고 있는 경우 공동계약운용요령: 미허용 시 …"))

    def test_d2b_region_unmet_and_joint_forbidden_excluded(self):
        import json
        import tempfile
        from unittest import mock

        from nego import attachments
        from nego.models import Notice

        c = cand()
        c.notice = Notice(work_type="공사", notice_no="2026UMM20182026-21952", notice_ord="001", title="26-A-00부대 통신공사(1466)",
                          source="국방전자조달")
        c.qualification = qualify.QualificationResult(total_groups=0, missing_groups=[], passes=True, checked=False)
        doc = attachments.AttachmentText(seq="d2b1", file_name="입찰공고문(26-1466)통신.hwpx", url="", ext="hwpx", text=D2B_NOTICE)
        held = json.loads((Path(__file__).resolve().parent.parent / "config/held_qualifications.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(attachments, "collect_notice_attachment_texts", return_value=[doc]):
            attachments.save_attachment_texts([c], Path(tmp), held_codes=qualify.load_held_codes(held), held_raw=held)
        self.assertFalse(c.joint.allowed)
        self.assertEqual(c.region_text.status, "미달")
        stats = RunStats(screened_in=1, candidates=1)
        self.assertEqual(drop_region_unmet([c], stats), [])
        self.assertIn("공동수급 불허", c.excluded_reason)

    def test_task_scope_outside_notice_judged_like_collection(self):
        """(12/23) 과업 범위로 올라온 국방 공고도 본 수집과 같은 판정 — 공고문을 읽어 빠질 사유까지(webapp.collect.task_judge)."""
        import json
        from types import SimpleNamespace
        from unittest import mock

        from nego import attachments
        from nego.models import Notice
        from webapp import collect

        c = cand()
        c.notice = Notice(work_type="공사", notice_no="2026UMM20182026-21952", notice_ord="001", title="26-A-00부대 통신공사(1466)",
                          source="국방전자조달")
        c.qualification = qualify.QualificationResult(total_groups=0, missing_groups=[], passes=True, checked=False)
        c.is_candidate, c.excluded_reason = False, "미매칭 (키워드·품명코드 모두 불일치)"
        doc = attachments.AttachmentText(seq="d2b1", file_name="입찰공고문.hwpx", url="", ext="hwpx", text=D2B_NOTICE)
        held = json.loads((Path(__file__).resolve().parent.parent / "config/held_qualifications.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            config = SimpleNamespace(output_dir=Path(tmp), held_raw=held, code_names={})
            judge = collect.task_judge(config, {c.notice.notice_no: c}, None, None, None)
            with mock.patch.object(attachments, "collect_notice_attachment_texts", return_value=[doc]), \
                    mock.patch.object(collect, "serialize", side_effect=lambda cand, *a: {"qualification": {"checked": True}}):
                out = judge(c.notice, None)
            self.assertIsNone(judge(Notice(work_type="공사", notice_no="X", notice_ord="000", title=""), None))
        self.assertEqual(out["qualification"], {"checked": True})
        self.assertIn("공동수급 불허", out["excluded_reason"])


def test_license_limit_or_is_not_undone_by_attachment():
    """2026-12-29 보성고 외부창호 — 전문건설 4991로 채웠는데 첨부가 종합건설 0002·0003을 따로 읽어도 빠지지 않는다."""
    held = ({"금속창호·지붕건축물조립공사업"}, {"4991"})
    api = qualify.evaluate(
        [qualify.LicenseGroup("1", ["금속창호·지붕건축물조립공사업/4991"]),
         qualify.LicenseGroup("2", ["건축공사업/0002"]),
         qualify.LicenseGroup("3", ["토목건축공사업/0003"])], *held)
    other = qualify.LicenseGroup("가", ["토목건축공사업(0003)", "건축공사업(0002)"])
    product = qualify.LicenseGroup("나", ["조명용제어장치(3912110702)"])
    att = qualify.QualificationResult(2, [other, product], passes=False, checked=True)
    merged = qualify.merge_results(api, att)
    assert merged.missing_groups == [product]


def test_attachment_still_wins_over_alternative_license():
    """공고문이 대표 면허를 요구하면, 대신 인정 업종으로 면허제한을 채웠어도 미달 그대로."""
    api = qualify.evaluate(
        [qualify.LicenseGroup("1", ["폐기물수집운반업/1227", "종합처분업/6786"],
                              rows=[["폐기물수집운반업/1227", "종합처분업/6786"]])], set(), {"6786"})
    att = qualify.QualificationResult(
        1, [qualify.LicenseGroup("가", ["폐기물수집운반업(1227)"])], passes=True, checked=True)
    assert len(qualify.merge_results(api, att).missing_groups) == 1


def test_or_marker_broken_by_pdf_line_wrap():
    item = ("가. 다음 각 호의 어\n느 하나에 해당하는 업체이어야 합니다.\n    1) 전문건설업 중 금속창호공사업(업종코드 4991)을 등록한 업체\n"
            "    2) 종합건설업 중 건축공사업(업종코드 0002) 또는 토목건축공사업(업종코드 0003)을 등록한 업체")
    result = qualify.evaluate_attachment_text([item], {"4991"}, {}, {}, {})
    assert result.checked and not result.missing_groups
