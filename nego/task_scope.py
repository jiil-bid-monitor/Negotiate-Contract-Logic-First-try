"""과업 문서의 '과업 범위·내용' 절로 지일 사업인지 본다 (2026-12-01 대표님 지시).

① 공고명에 관심 키워드가 없어 빠진 공고('~꿈둥지 조성사업' 같은 것) — 보유 면허·지역·마감은 통과한 공고만
   (`Candidate.only_keyword_miss`) 웹앱이 수집 뒤에 과업 문서를 읽어(`webapp/docscan.py`) 이 낱말이 있으면 수집 공고 목록에 싣는다.
② 설계 용역(웹앱 '설계 용역' 칸) — 수집 때 읽은 과업 문서(`Candidate.task_text`, 싱크로율과 같은 문서)로 같은 검사(`pipeline.drop_arch_unfit`).

낱말은 `keywords.json` taskScopeWords(건축·실내·인테리어). 문서 전체가 아니라 '과업(사업) 범위·내용' 절만 본다(사용자 결정 —
'건축'은 거의 모든 공사 문서의 법령·일반 조항에 나와서). 절은 `business_scope.extract_scope_items`가 찾는 것과 같다.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .business_scope import extract_scope_items

if TYPE_CHECKING:
    import requests

    from .models import Notice

# 과업 범위 절이 나오는 문서까지 읽을 첨부 수 — 과업 문서가 앞에 오게 정렬해 둔다(attachment_sources.order_attachments)
MAX_FILES = 4


def _squash(text: str | None) -> str:
    return re.sub(r"\s+", "", text or "")


# 절차·자격 낱말 속 '건축'은 지일 사업으로 안 셈(2026-12-01 사용자 — 울릉 양식장 설계 '건축협의에 필요한 도면', '건축사 면허소지자'가 걸렸음).
# 띄어쓰기를 지운 항목에서 이 낱말을 지운 뒤 비교한다. '건축사업'은 건축사가 아니라 그대로 둠.
IGNORE_PHRASES = ("건축협의", "건축허가", "건축신고", "건축심의", "건축위원회", "건축법", "건축물대장", "건축사")
_IGNORE_RE = re.compile("|".join(f"{p}(?!업)" if p == "건축사" else p for p in IGNORE_PHRASES))


def line_hit(line: str, words: list[str]) -> str | None:
    """항목 한 줄에서 처음 맞은 낱말 — 절차·자격 낱말(IGNORE_PHRASES) 속 글자는 빼고 본다."""
    flat = _IGNORE_RE.sub("", _squash(line))
    for word in words:
        key = _squash(word)
        if key and key in flat:
            return word
    return None


def scope_hit(text: str, words: list[str]) -> tuple[str, str] | None:
    """과업 범위·내용 절에서 처음 맞은 (낱말, 그 항목). 절을 못 찾거나 낱말이 없으면 None."""
    for line in extract_scope_items(text or ""):
        word = line_hit(line, words)
        if word:
            return word, line
    return None


def find_task_scope(notice: "Notice", words: list[str], session: "requests.Session",
                    timeout: float = 30.0) -> dict[str, str] | None:
    """공고 첨부를 과업 문서 순서로 읽어 과업 범위 절에 낱말이 있으면 {'word', 'line', 'file'}.
    과업 범위 절을 찾았는데 낱말이 없으면 그 자리에서 None(다른 문서의 다른 절까지 뒤지지 않음). 연결 사전규격은 부르지 않는다(가볍게)."""
    from .attachment_sources import attachments_for
    from .attachments import fetch_attachment_text

    tried = 0
    for att in attachments_for(notice, session, None):
        result = fetch_attachment_text(session, att, timeout=timeout)
        if result.skipped:
            continue
        tried += 1
        if result.ok and extract_scope_items(result.text):
            hit = scope_hit(result.text, words)
            return {"word": hit[0], "line": hit[1][:200], "file": result.file_name} if hit else None
        if tried >= MAX_FILES:
            break
    return None
