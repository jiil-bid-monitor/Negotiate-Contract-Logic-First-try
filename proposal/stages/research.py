"""① 조사 — RFP·공고문에서 사업 개요·예산·면적·대상·과업 범위·평가 항목·제안서 작성 조건을 원문 근거와 함께 뽑음(규칙)."""

from __future__ import annotations

import re

from .. import hub
from ..model import Fact, Workspace
from ..sources import read_texts
from ..text import alt, first, labeled, line_of, sp

_AREA = re.compile(r"(\d{1,3}(?:,\d{3})*(?:\.\d+)?)\s*(㎡|m²|m2|제곱미터|평)(?![가-힣])")
_SCOPE_HEAD = re.compile(r"(?:사업|과업|용역|설계)(?:내용)?의?범위(?:및내용)?|(?:주요)?과업내용")
_PAGES = re.compile(sp("제안서") + r"[^\n]{0,40}?(\d{1,3}\s*(?:쪽|페이지|매|page)\s*(?:이내|내외|이하))")
_PAPER = re.compile(r"(A[34])\s*(?:규격|용지)(?:[^\n]{0,12}?(가로|세로)\s*방향)?")
_TALK = re.compile(sp("발표") + r"[^\n]{0,30}?(\d{1,3}\s*분)")
_EVAL_HEAD = re.compile(r"(?m)^.{0,20}" + alt("기술능력평가", "정성평가", "제안서평가", "평가항목", "평가기준", "기술평가") + r".{0,30}$")
_EVAL_ROW = re.compile(r"^\s*(?:[\dIVX가-하]{1,2}[.)]\s*|[□■○●◦ㅇ\-·]\s*)?([가-힣][가-힣A-Za-z·\s()/]{1,30}?)\s*[:：(|]?\s*(\d{1,2}(?:\.\d{1,2})?)\s*점?\s*\)?\s*$")


def _areas(texts: dict[str, str]) -> list[dict]:
    """면적 표기 — 같은 줄 앞 글(공간 이름)과 함께, 같은 줄은 한 번."""
    out, seen = [], set()
    for name, t in texts.items():
        for m in _AREA.finditer(t or ""):
            ln = line_of(t, m.start())
            if ln in seen:
                continue
            seen.add(ln)
            out.append({"value": m.group(1) + m.group(2), "quote": ln, "source": name})
            if len(out) >= 30:
                return out
    return out


def _eval_rows(texts: dict[str, str]) -> list[dict]:
    """평가 항목 절 아래 80줄 안에서 '항목 … N점' 모양 줄. 표가 깨져 읽히면 빈 목록 — 원문 확인."""
    for name, t in texts.items():
        lines = (t or "").splitlines()
        for i, ln in enumerate(lines):
            if not _EVAL_HEAD.match(ln):
                continue
            rows = []
            for row in lines[i + 1: i + 81]:
                m = _EVAL_ROW.match(row)
                if m and float(m.group(2)) <= 100:
                    rows.append({"item": re.sub(r"\s+", " ", m.group(1)).strip(), "points": m.group(2), "source": name})
            if len(rows) >= 2:
                return rows
    return []


def run(ws: Workspace, _prev: dict) -> dict:
    texts = read_texts(ws)
    if not any(texts.values()):
        return {"status": "실패", "reason": "읽을 수 있는 첨부(PDF·HWP·HWPX)가 없음", "files": list(texts)}
    from nego.business_scope import extract_scope_items

    meta = ws.meta
    title = Fact(meta["title"], "", "나라장터") if meta.get("no") and meta.get("title") else labeled(texts, ("사업명", "용역명", "과업명", "건명"))
    org = Fact(meta["institution"], "", "나라장터") if meta.get("institution") else labeled(texts, ("발주기관", "수요기관", "발주처"), 40)
    budget = first(texts, alt("사업예산", "사업비", "기초금액", "소요예산", "배정예산", "용역비", "사업금액")
                   + r"(?:\([^)]{0,12}\))?[^\d\n]{0,60}?(\d{1,3}(?:,\d{3}){2,})\s*원")
    if not budget.value and meta.get("budget"):
        budget = Fact(f"{int(meta['budget']):,}", "", "나라장터 배정예산")
    joined = "\n".join(texts.values())
    facts = {
        "사업명": title,
        "발주기관": org,
        "사업예산(원)": budget,
        "사업기간": labeled(texts, ("사업기간", "용역기간", "과업기간", "계약기간", "수행기간"), 80),
        "위치": labeled(texts, ("대지위치", "사업위치", "사업장소", "설치장소", "사업대상지", "대상지", "과업위치", "위치", "장소"), 80,
                      skip=r"제출|발표|접수|평가|설명회|심사|개찰|교부"),
        "면적": labeled(texts, ("전시면적", "사업면적", "연면적", "면적"), 80),
        "대상": labeled(texts, ("주요대상", "관람대상", "이용대상", "교육대상", "주이용층", "대상층"), 80),
        "제안서 분량": first(texts, _PAGES.pattern),
        "제안서 규격": first(texts, _PAPER.pattern, 0) or first(texts, r"A[34]", 0),
        "발표 시간": first(texts, _TALK.pattern),
    }
    return {
        "status": "완료",
        "files": [{"name": n, "chars": len(t)} for n, t in texts.items()],
        "facts": {k: v.as_dict() for k, v in facts.items()},
        "areas": _areas(texts),
        "scope": [x for x in extract_scope_items(joined) if not _SCOPE_HEAD.fullmatch(re.sub(r"\s+", "", x))],
        "evaluation": _eval_rows(texts),
    }


hub.register("research", hub.RULE, run)
