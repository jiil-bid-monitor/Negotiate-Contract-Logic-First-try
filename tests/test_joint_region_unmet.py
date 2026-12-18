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
