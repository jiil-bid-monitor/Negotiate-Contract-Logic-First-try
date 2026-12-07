"""② 분석 — 요구조건 체크리스트: 과업에 관한 '해야 한다·반드시·포함·제출' 문장을 원문 그대로 모아 분야별로 나눔(규칙).
공공데이터 연동(인구·관람객·관광 통계 등)은 자리만 — 어떤 데이터를 쓸지는 온보딩 뒤 정함."""

from __future__ import annotations

import re

from .. import hub
from ..model import Workspace
from ..sources import read_texts

_DEMAND = re.compile(r"하여야|해야\s*(?:함|한다|하며)|반드시|필수|포함하여|포함할\s*것|제시할\s*것|제시하여야|제출(?:할\s*것|하여야)|고려하여|준수")
_TASK = re.compile(r"제작|설치|설계|연출|전시|콘텐츠|영상|미디어|조명|공간|디자인|체험|그래픽|사인|조형|모형|음향|인터랙티브|시공|동선|안전")
_ADMIN = re.compile(r"입찰|보증|낙찰|계약\s*상대|하도급|대가|지체상금|청렴|개인정보|부정당|가산점|감점|평가위원|협상\s*적격|제안서\s*평가|"
                    r"공동수급|입찰참가|제출\s*서류|봉투|서식|위임|인감|사업자등록")
_GROUPS = [
    ("전시·연출", r"전시|연출|스토리|시나리오|동선|그래픽|사인"),
    ("영상·미디어", r"영상|미디어|콘텐츠|인터랙티브|음향|프로젝터|디스플레이|소프트웨어"),
    ("공간·시설", r"공간|시공|인테리어|조명|가구|마감|전기|설비|조형|모형"),
    ("안전·법규", r"안전|법규|소방|장애인|무장애|유니버설|인증|규정"),
    ("운영·유지관리", r"유지|관리|보수|하자|교육|매뉴얼|운영"),
    ("일정·산출물", r"일정|보고|착수|중간|완료|납품|산출물|도면|보고서|사진"),
]


def checklist(texts: dict[str, str], limit: int = 80) -> list[dict]:
    out, seen = [], set()
    for name, t in texts.items():
        for raw in (t or "").splitlines():
            ln = re.sub(r"\s+", " ", raw).strip()
            if not 12 <= len(ln) <= 260 or not _DEMAND.search(ln) or not _TASK.search(ln) or _ADMIN.search(ln):
                continue
            key = re.sub(r"\W", "", ln)
            if key in seen:
                continue
            seen.add(key)
            group = next((g for g, p in _GROUPS if re.search(p, ln)), "기타")
            out.append({"group": group, "text": ln, "source": name, "state": "미확인"})
            if len(out) >= limit:
                return out
    return out


def run(ws: Workspace, _prev: dict) -> dict:
    items = checklist(read_texts(ws))
    counts: dict[str, int] = {}
    for it in items:
        counts[it["group"]] = counts.get(it["group"], 0) + 1
    return {"status": "완료", "checklist": items, "groups": counts,
            "public_data": {"status": "연결 전", "items": []}}


hub.register("analysis", hub.RULE, run)
