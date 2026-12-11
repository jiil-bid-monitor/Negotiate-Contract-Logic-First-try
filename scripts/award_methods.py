"""웹앱 최신 수집 결과의 낙찰방법(나라장터 sucsfbidMthdNm)별 공고 수, 그리고 낱말이 든 공고 목록(2026-12-04: 2단계경쟁입찰 공고 추리기).

서버 PC 저장소 폴더에서:  py scripts/award_methods.py [낱말 …]   (기본 낱말: 2단계·규격적합)
  --db data/webapp.sqlite3(지일, 그리다는 data/grida/webapp.sqlite3)
나라장터를 부르지 않고 저장된 결과만 읽음. 후보(수집 공고)와 제외된 공고를 나눠 셈.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("words", nargs="*", default=["2단계", "규격적합"])
    ap.add_argument("--db", default="data/webapp.sqlite3")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    db = sqlite3.connect(a.db)
    row = db.execute("SELECT id, finished_at, payload FROM runs WHERE payload IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        print(f"{a.db}에 수집 결과가 없습니다")
        return 1
    payload = json.loads(row[2])
    print(f"수집 결과 {row[0]}번 ({row[1]})")
    for part, name in (("candidates", "수집 공고"), ("rejected", "제외된 공고")):
        items = payload.get(part) or []
        count = Counter((c.get("award_method") or "(없음)") for c in items)
        print(f"\n■ {name} {len(items)}건 — 낙찰방법별")
        for method, n in count.most_common():
            print(f"  {n:5d}  {method}")
        hits = [c for c in items if any(w in (c.get("award_method") or "") for w in a.words)]
        print(f"\n■ {name} 중 낙찰방법에 {'·'.join(a.words)} {len(hits)}건")
        for c in hits:
            print(f"  {c.get('notice_no')}  [{c.get('award_method')}]  {c.get('title')}  · {c.get('demand_institution') or ''}"
                  f"{'  · 제외: ' + str(c.get('excluded_reason')) if part == 'rejected' and c.get('excluded_reason') else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
