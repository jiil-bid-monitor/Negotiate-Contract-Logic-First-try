"""2026-12-04 제보 — 첨부 지역 근거 문장이 PDF 줄바꿈에서 잘렸고, 지역의무공동도급의 단독 참가 예외를 지역 제한으로 봤음."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from nego import region  # noqa: E402


def test_joint_region_single_entry_exception_not_limit():
    item = ("  나. 본 공사는 지역의무공동도급이 적용되는 공사로서, 경기도에 법인등기사항증명서상 \n본점 소재지를 둔 지역업체와 "
            "그 시\n공참여비율이 49% 이상이 되도록 공동수급체를 구성하여 입찰에 \n참가하여야 합니다. 다만, 입찰참가\n"
            "자격을 모두 갖추고 경기도에 법인등기사항증명서상 본점 소재지(개인사업자는 위\n에서 정한 사업장 소재지)를 둔 "
            "지역업체는 단독으로 입찰에 참가할 수 있습니다 .")
    assert region.from_text([item], "강원특별자치도 정선군") is None


def test_evidence_not_cut_at_pdf_line_break():
    item = ("  가. 입찰공고일 전일부터 입찰일까지 법인등기부상 본점 소재지가 경기도에 있는 업체(개인사업자는 위\n"
            "에서 정한 사업장 소재지)여야 합니다.")
    r = region.from_text([item], "강원특별자치도 정선군")
    assert r is not None and r.evidence.endswith("사업장 소재지)여야 합니다.")
