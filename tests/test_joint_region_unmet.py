"""2026-12-18 사용자 결정 — 지역의무공동도급(강원이 아니면 제외)과 공동수급 불허 + 자격 미달(첨부 판정 포함) 제외."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nego import qualify, region  # noqa: E402
from nego.pipeline import Candidate, RunStats, drop_joint_forbidden_unmet, drop_region_unmet  # noqa: E402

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
        self.assertTrue(other.excluded_reason.startswith("지역제한 (지역의무공동도급 — 서울특별시 지역업체 49% 이상 참여 필요, 지일 "))
        self.assertEqual(stats.screened_out["지역제한"], 1)

    def test_joint_forbidden_and_unmet_excluded(self):
        forbidden, allowed, unknown, ok = cand(joint="공동수급불허", missing=1), cand(joint="공동이행(전자)", missing=1), \
            cand(joint=None, missing=1), cand(joint="공동수급불허")
        stats = RunStats(screened_in=4, candidates=4)
        self.assertEqual(drop_joint_forbidden_unmet([forbidden, allowed, unknown, ok], stats), [allowed, unknown, ok])
        self.assertTrue(forbidden.excluded_reason.startswith("공동수급불가 자격미달 (요구 자격 "))
        self.assertEqual(stats.screened_out["공동수급불가 자격미달"], 1)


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
