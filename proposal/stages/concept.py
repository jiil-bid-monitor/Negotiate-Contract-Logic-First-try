"""③ 기획(콘셉트) — 생성형 AI로 콘셉트 키워드·스토리 복수안·무드보드를 만들 자리.
AI를 연결하기 전 '규칙' 제공자는 과업 범위·요구조건에 자주 나온 낱말만 모아 둠(status '대기' — 콘셉트는 아직 없음)."""

from __future__ import annotations

import re
from collections import Counter

from .. import hub
from ..model import Workspace

_STOP = set("사업 과업 용역 제작 설치 설계 계획 수립 관련 내용 범위 일체 등 및 기타 운영 관리 위한 대한 따른 해당 필요 사항 경우 포함 "
            "제시 제출 수행 진행 구성 활용 기반 방안 검토 협의 발주 기관 업체 계약 요구 기준 이상 이하 공간 디자인 시설 "
            "발주기관 감독관 승인 지침 사업자 제안자 규정 법령 사유 비용 시행 규격 사양 일정 기간".split())


def keywords(lines: list[str], top: int = 20) -> list[dict]:
    words: Counter = Counter()
    try:
        from kiwipiepy import Kiwi

        kiwi = Kiwi()
        for ln in lines:
            for tok in kiwi.tokenize(ln):
                if tok.tag in ("NNG", "NNP") and len(tok.form) >= 2 and tok.form not in _STOP:
                    words[tok.form] += 1
    except ImportError:
        for ln in lines:
            for w in re.findall(r"[가-힣]{2,10}", ln):
                if re.search(r"(?:다|며|고|여|서|게|면|야)$", w):  # 용언(한다·고려하여·중심으로…)은 뺌
                    continue
                w = re.sub(r"(?:으로|에서|에게|은|는|을|를|의|에|로|와|과|도)$", "", w)
                if len(w) >= 2 and w not in _STOP:
                    words[w] += 1
    return [{"word": w, "count": n} for w, n in words.most_common(top)]


def run(ws: Workspace, prev: dict) -> dict:
    r1, r2 = prev.get("research") or {}, prev.get("analysis") or {}
    lines = list(r1.get("scope") or []) + [c["text"] for c in r2.get("checklist") or []]
    title = ((r1.get("facts") or {}).get("사업명") or {}).get("value", "")
    return {"status": "대기", "reason": "콘셉트 생성 AI 연결 전",
            "seed_keywords": keywords([title] * 3 + lines), "concepts": [], "story": [], "moodboard": []}


hub.register("concept", hub.RULE, run)
