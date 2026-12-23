"""사전규격과 이어진 본공고는 키워드 사이에 정해 둔 낱말이 껴도 수집(2026-12-23)."""
import dataclasses

import pytest

from nego import screen
from nego.config import load_config
from nego.pipeline import prespec_from_raw

CONFIG = dataclasses.replace(load_config().screen, review_conflicts=True)
TITLE = "세종대왕역사문화관 상설전시실(세종실) 전시영상콘텐츠 제작"


def _notice(title, kind="사전규격", raw=None):
    n = prespec_from_raw({}, "용역")
    return dataclasses.replace(n, title=title, notice_no="x", kind=kind, raw=raw or {})


@pytest.mark.parametrize("title", [TITLE, "어린이 체험학습관 조성", "과학문화관 구축", "시립 역사·문화관 리모델링",
                                   "역사문화관리모델링", "역사문화관 제작", "전시 영상 콘텐츠 제작"])
def test_prespec_matches_with_words_between(title):
    assert screen.screen(_notice(title), CONFIG).matched_keywords


@pytest.mark.parametrize("title", ["역사문화관광 자원 개발", "체험교육 관리 용역", "전시교육 관련 자료 제작",
                                   "2027 볼로냐 코스모프로프 전시회 서울시 공동관 장치시공 용역"])
def test_other_words_not_matched(title):
    assert not screen.screen(_notice(title), CONFIG).matched


def test_main_notice_only_when_linked_to_prespec():
    assert not screen.screen(_notice(TITLE, "본공고"), CONFIG).matched
    assert screen.screen(_notice(TITLE, "본공고", {"bfSpecRgstNo": "R26BD00012345"}), CONFIG).matched


def test_exclude_words_still_apply():
    review = screen.screen(_notice("과학문화관 운영 용역"), CONFIG)
    assert review.confidence == "검토필요" and review.review_exclude == "운영 용역"
    assert not screen.screen(_notice("과학문화관 청소"), CONFIG).matched
