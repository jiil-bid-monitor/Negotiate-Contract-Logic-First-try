"""2026-12-04 — 글자마다 빈칸 하나·낱말 사이 빈칸 둘로 뽑히는 PDF(인천국제공항 안전체험교육장 공고문)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from nego.attachments import _unspace_letters  # noqa: E402


def test_letter_spaced_text_joined():
    spaced = ("마 .  입 찰 참 가 자 격 등 록  마 감 일 까 지  국 가 종 합 전 자 조 달 시 스 템 에 「 소 프 트 웨 어  진 흥 법 」  "
              "소 프 트 웨 어 사 업 자 ( 디 지 털 콘 텐 츠 개 발 서 비 스 사 업 ( 업 종 코 드  1 4 6 9 ) ) 로  등 록 한  업 체")
    out = _unspace_letters(spaced)
    assert "소프트웨어사업자(디지털콘텐츠개발서비스사업(업종코드 1469))로 등록한 업체" in out


def test_normal_text_unchanged():
    normal = "입찰참가자격등록 마감일까지 국가종합전자조달시스템에 실내건축공사업(업종코드 : 4990) 등록한 업체 " * 5
    assert _unspace_letters(normal) == normal
