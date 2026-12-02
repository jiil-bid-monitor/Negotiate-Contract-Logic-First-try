"""예산서 서식 정리 도구(scripts/budget_survey.py) — 쪽 종류 가리기 (2026-12-01)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import budget_survey as bs  # noqa: E402


def test_classify_page_forms():
    standard = ("실국ㆍ부서ㆍ정책ㆍ단위(회계)ㆍ세부사업ㆍ편성목 예산액\n전년도\n세 출 예 산 사 업 명 세 서\n"
                "실국: 문화체육관광국 부서 : 문화유산과\n정책: …\n○전통사찰 보수정비 2,520,000\n")
    county = ("부서ㆍ정책ㆍ단위(회계)ㆍ세부사업ㆍ편성목 예산액 전년도\n부서: 해양수산과\n정책: 어촌 소득 안정\n"
              "○황금은어축제 평가 용역\n10,000\n")
    seoul = ("부서·정책·단위·세부 2025 2026 증 감 예산과목 및 내역 (단위 : 천원)\n공연예술 창작활성화 3,000,000 3,000,000 0\n"
             "(100-308-13) 공기관등에대한경상적위탁사업비 3,000,000\n")
    choseo = "사 업 별 조 서 ( 수 익 적 , 자 본 적 지 출 )\n회계연도 : 2026 년도\n" + "정수시설 유지관리 136,620 137,700\n" * 3
    assert bs.classify_page(standard) == "표준"
    assert bs.classify_page(county) == "표준"
    assert bs.classify_page(seoul) == "서울식"
    assert bs.classify_page(choseo) == "조서"
    assert bs.classify_page("  - 174 -  ") == "빈 쪽"
    assert bs.classify_page("재정전망과 군정방향\nⅠ. 국가재정 전망\n ㅇ (세계경제) 관세영향 지속 등으로 글로벌 성장 둔화") == "기타"


def test_ranges():
    assert bs._ranges([1, 2, 3, 7, 9, 10]) == "1–3, 7, 9–10"
    assert bs._ranges([]) == ""
