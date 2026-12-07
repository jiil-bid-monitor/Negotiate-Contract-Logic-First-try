"""④ 공간디자인 — 조닝 다이어그램 초안·동선·존별 요소 목록 자리.
'규칙' 제공자는 RFP에서 면적이 적힌 공간(실·존·관·홀) 이름만 모아 존 목록 뼈대를 만듦(요소는 비어 있음)."""

from __future__ import annotations

import re

from .. import hub
from ..model import Workspace

_ZONE = re.compile(r"([가-힣A-Za-z0-9·()\s]{0,20}?(?:실|존|관|홀|공간|라운지|로비|갤러리|센터|코너|zone|ZONE))\s*[:：(]?\s*$")


def zones(areas: list[dict]) -> list[dict]:
    out, seen = [], set()
    for a in areas:
        q = a.get("quote", "")
        head = q.split(a["value"].rstrip("㎡m²2제곱미터평"))[0] if a.get("value") else q
        head = re.sub(r"[\d,.\s]+$", "", head).strip(" -·:：|(")
        m = _ZONE.search(head)
        name = re.sub(r"^\W+|\s+", " ", m.group(1)).strip() if m else ""
        if not name or name in seen:
            continue
        seen.add(name)
        out.append({"zone": name, "area": a["value"], "quote": q, "source": a.get("source", ""), "elements": []})
    return out


def run(ws: Workspace, prev: dict) -> dict:
    zs = zones((prev.get("research") or {}).get("areas") or [])
    return {"status": "완료" if zs else "대기", "reason": "" if zs else "면적이 적힌 공간 이름을 원문에서 못 찾음",
            "zones": zs, "flow": [], "zoning_image": ""}


hub.register("space", hub.RULE, run)
