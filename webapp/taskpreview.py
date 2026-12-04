"""과업 성격 미리 보기 — '지일 핵심 과업'이 적은 용역·물품 공고가 몇 건인가 (2026-12-04 사용자 요청).

판단 기록 '과업 성격 다름' 불참 50건과 지일 과거 실적 155건의 과업 태그를 견주니, 지일 실적에 거의 늘 있는 과업
(설계·조명·자문·보고회·사인·그래픽·조형물·체험실·전시실·음향·연출조명·영상·모형·콘텐츠 개발 — `CORE`)이
'과업 다름' 공고엔 거의 없었다(과거 실적 94%가 3개 이상, 과업 다름 78%가 2개 이하). 이 기준을 웹앱에 붙이기 전에
서버에 저장된 최근 수집 결과로, 지금 목록의 용역·물품 공고 중 몇 건이 '과업 다름 의심'으로 갈지 본다.
나라장터에 다시 묻지 않는다 — 수집 때 싱크로율을 내며 저장한 과업 태그(`sync.tags`)를 쓴다.
공사, 과업 원문 없이 공고명만으로 태그를 만든 공고, 태그가 없는 공고는 판단하지 않는다(지금 자리 그대로).

    py -m webapp.taskpreview
    py -m webapp.taskpreview --min 2 --run 12

결과: 화면에 요약, `output/과업미리보기_날짜.csv`(BOM — 용역·물품 후보 전부, 핵심 과업 개수 순) — 공고 정보와 판단 기록이
들어 있어 공개 저장소에 올리지 말 것. 웹앱·수집 규칙은 바꾸지 않는다.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from .rulepreview import _judged, _participation
from .store import Store

# 지일 과거 실적에 거의 늘 있고 '과업 성격 다름' 공고엔 드문 과업(칸, 표준어) — 12/04 판단 기록·과거 실적 대조
CORE: tuple[tuple[str, str], ...] = (
    ("과업유형", "설계"), ("과업유형", "콘텐츠 개발"),
    ("분야", "조명"), ("분야", "음향"), ("설비·장비", "경관·연출조명"),
    ("일정·절차", "자문위원회·전문가 자문"), ("일정·절차", "보고회"),
    ("콘텐츠·매체", "사인·안내물"), ("콘텐츠·매체", "조형물"), ("콘텐츠·매체", "그래픽·패널"),
    ("콘텐츠·매체", "모형·디오라마"), ("콘텐츠·매체", "영상 콘텐츠"),
    ("공간범위", "체험실"), ("공간범위", "전시실"),
)
WORK_TYPES = ("용역", "물품")
TASK_MIN = 3  # 이 개수 미만이면 과업 다름 의심 — 웹앱 칸과 미리 보기 기본값(12/04 사용자 결정)


def core_found(tags: dict[str, list[str]] | None) -> list[str]:
    """과업 태그(칸 → 표준어 목록) 중 지일 핵심 과업."""
    tags = tags or {}
    return [name for facet, name in CORE if name in (tags.get(facet) or [])]


def judge(c: dict[str, Any], minimum: int) -> tuple[str, list[str]]:
    """공고 한 줄 → (판정, 찾은 핵심 과업). 판정: '과업 다름 의심' / '그대로' / '판단 안 함(이유)'."""
    if c.get("work_type") not in WORK_TYPES:
        return f"판단 안 함({c.get('work_type') or '업무 모름'})", []
    sync = c.get("sync") or {}
    if sync.get("basis") != "과업 원문":
        return "판단 안 함(첨부 없음·못 읽음)", []
    if not sync.get("tags"):
        return "판단 안 함(과업 태그 없음)", []
    found = core_found(sync.get("tags"))
    return ("과업 다름 의심" if len(found) < minimum else "그대로"), found


def _where(c: dict[str, Any]) -> str:
    if c.get("arch_design"):
        return "설계 용역"
    if c.get("confidence") == "검토필요":
        return "검토 필요"
    if c.get("kind") == "사전규격":
        return "사전규격"
    return "세부품명" if c.get("section") == "세부품명" else "본공고"


HEAD = ["판정", "핵심 과업 수", "찾은 핵심 과업", "공고번호", "공고명", "구분", "업무", "칸", "수요기관", "사업금액(원)",
        "싱크로율", "판단 기록"]


def rows_of(payload: dict[str, Any], minimum: int, part: dict[str, dict[str, Any]]) -> list[list[Any]]:
    out = []
    for c in payload.get("candidates") or []:
        if not c.get("is_candidate", True):
            continue
        verdict, found = judge(c, minimum)
        if verdict.startswith("판단 안 함(공사") or verdict.startswith("판단 안 함(업무"):
            continue
        score = (c.get("sync") or {}).get("score")
        out.append([verdict, len(found) if not verdict.startswith("판단 안 함") else "", ", ".join(found),
                    c.get("notice_no"), c.get("title"), c.get("kind"), c.get("work_type"), _where(c),
                    c.get("demand_institution") or c.get("notice_institution") or "", c.get("budget"),
                    f"{round(score * 100)}%" if isinstance(score, (int, float)) else "",
                    _judged(part.get(c.get("notice_no") or ""))])
    order = {"과업 다름 의심": 0, "그대로": 1}
    return sorted(out, key=lambda r: (order.get(r[0], 2), r[1] if r[1] != "" else 99, r[3] or ""))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="py -m webapp.taskpreview",
                                 description="지일 핵심 과업이 적은 용역·물품 공고가 최근 수집 결과에 몇 건인가")
    ap.add_argument("--min", type=int, default=TASK_MIN, help="핵심 과업이 이 개수 미만이면 '과업 다름 의심' (기본 3)")
    ap.add_argument("--db", default=os.environ.get("WEBAPP_DB", "data/webapp.sqlite3"))
    ap.add_argument("--run", type=int, help="수집 결과 번호 (없으면 최신)")
    ap.add_argument("--out", default=os.environ.get("OUTPUT_DIR", "output"))
    a = ap.parse_args(argv)
    db = Path(a.db)
    if not db.exists():
        print(f"수집 결과 파일이 없습니다: {db}", file=sys.stderr)
        return 1
    store = Store(db)
    run = store.run(a.run) if a.run else store.latest_run()
    if not run:
        print("저장된 수집 결과가 없습니다 — 웹앱에서 '나라장터에서 불러오기'를 먼저 하세요.", file=sys.stderr)
        return 1
    part = _participation(db.parent)
    rows = rows_of(run, a.min, part)
    judged = [r for r in rows if not r[0].startswith("판단 안 함")]
    flagged = [r for r in rows if r[0] == "과업 다름 의심"]
    skipped = len(rows) - len(judged)
    print(f"수집 결과 #{run.get('id')} ({run.get('started_at')}) — 후보 {len(run.get('candidates') or [])}건 중 용역·물품 {len(rows)}건")
    print(f"기준: 지일 핵심 과업 {a.min}개 미만이면 '과업 다름 의심'")
    print(f"판단한 공고 {len(judged)}건 → 과업 다름 의심 {len(flagged)}건 · 그대로 {len(judged) - len(flagged)}건"
          f"  (첨부 못 읽음 등으로 판단 안 함 {skipped}건 — 지금 자리 그대로)")
    joined = [r for r in flagged if str(r[11]).startswith("참가")]
    if joined:
        print(f"  ⚠ 과업 다름 의심 중 참가로 판단한 공고 {len(joined)}건")
    by_where: dict[str, int] = {}
    for r in flagged:
        by_where[r[7]] = by_where.get(r[7], 0) + 1
    if by_where:
        print("  칸별: " + " · ".join(f"{k} {v}건" for k, v in by_where.items()))
    for r in flagged[:60]:
        print(f"  [{r[1]}개] {r[4]} ({r[6]}·{r[7]}){f' — {r[2]}' if r[2] else ''}{f' · 판단 {r[11]}' if r[11] else ''}")
    if len(flagged) > 60:
        print(f"  … 외 {len(flagged) - 60}건 (CSV에 전부)")
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"과업미리보기_{datetime.now():%Y%m%d_%H%M}.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([f"기준: 지일 핵심 과업 {a.min}개 미만이면 과업 다름 의심 — 핵심 과업: {', '.join(n for _, n in CORE)}"])
        w.writerow(HEAD)
        w.writerows(rows)
    print(f"CSV: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
