"""원문 찾기 도구 — 공고문 표는 '사 업 명'·'기  초  금  액'처럼 글자를 띄워 적는 일이 많아 이름표는 늘 글자 사이 빈칸·줄바꿈을 허용(CLAUDE.md 11/20)."""

from __future__ import annotations

import re

from .model import Fact


def sp(word: str) -> str:
    """'사업명' → '사\\s*업\\s*명'."""
    return r"\s*".join(re.escape(c) for c in word if not c.isspace())


def alt(*words: str) -> str:
    return "(?:" + "|".join(sp(w) for w in words) + ")"


_BLANK_SLOT = re.compile(r"\d{4}\s*\.\s+\.|[○◯]{2,}|^\(?\s*\)?$")  # 서식의 빈 자리 '2026.  .  .'·'○○○'


def labeled(texts: dict[str, str], labels: tuple[str, ...], max_len: int = 120, skip: str = "") -> Fact:
    """'이름표 : 값'(쌍점 또는 표 칸 사이 빈칸·'|'). 앞 이름표부터 모든 파일에서 찾음(구체적인 이름표 먼저).
    이름표와 값 사이엔 쌍점·'|' 또는 빈칸 두 칸 이상('3. 사업대상지 공간현황' 같은 제목 줄은 안 잡게). 값은 그 줄 끝까지, skip(정규식)이 든 줄은 건너뜀('장소'가 발표·접수 장소일 때)."""
    for label in labels:
        pat = re.compile(r"(?m)^[^\n\S]*(?:[\dIVX가-하]{1,2}[.)]\s*|[□■○●◦ㅇ\-·※]\s*)?" + sp(label)
                         + r"[^\S\n]*(?:\([^)\n]{0,15}\))?(?:[^\S\n]*[:：|][^\S\n]*|[^\S\n]{2,})([^\n]{2," + str(max_len) + r"})")
        for name, t in texts.items():
            for m in pat.finditer(t or ""):
                v = m.group(1).strip(" :：|")
                if len(re.sub(r"\W", "", v)) < 2 or _BLANK_SLOT.search(v) or (skip and re.search(skip, m.group(0))):
                    continue
                return Fact(v, m.group(0).strip(), name)
    return Fact()


def first(texts: dict[str, str], pattern: str, group: int = 1, flags: int = 0) -> Fact:
    pat = re.compile(pattern, flags)
    for name, t in texts.items():
        m = pat.search(t or "")
        if m:
            return Fact(m.group(group).strip(), line_of(t, m.start()), name)
    return Fact()


def line_of(text: str, pos: int) -> str:
    a = text.rfind("\n", 0, pos) + 1
    b = text.find("\n", pos)
    return text[a: b if b >= 0 else len(text)].strip()[:300]
