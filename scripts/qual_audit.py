"""웹앱 최신 수집 결과의 자격 칩(업종·면허 / 세부품명) 이름표 점검 — 이상해 보이는 이름표를 공고별로 모아 보여 줌(2026-12-04 '자격칩 보정').

서버 PC 저장소 폴더에서:  py scripts/qual_audit.py [--db data/webapp.sqlite3] > qual_audit.txt
나라장터를 부르지 않고 저장된 결과만 읽음(수집 공고만). 결과를 보고 원문(output/attachment_text/공고번호_…)과 대조해 규칙을 고침.
걸러 내는 것: 이름 미확인 · 코드 없는 이름 · 앞에 기호·조사가 붙은 이름 · 문장 조각(또는·및·따른·등록·업체 …) · 너무 긴 이름 ·
같은 코드가 공고마다 다른 이름.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import defaultdict

CODE_RE = re.compile(r"\((\d{4}|\d{10})\)\s*$")
CHECKS = [
    ("이름 미확인", lambda n, c: n.startswith("이름 미확인")),
    ("코드 없음", lambda n, c: not c),
    ("이름이 짧음", lambda n, c: len(re.findall(r"[가-힣]", n)) < 2 and not n.startswith("이름 미확인")),
    ("앞에 기호·조사", lambda n, c: bool(re.match(r"^(?:[^\w가-힣(]|(?:은|는|이|가|을|를|및|또는|에|의|로|으로|와|과)\s)", n))),
    # '전시회기획및대행서비스'처럼 정식 이름에 든 '및'은 빼고(12/04 첫 점검에서 정상 이름이 걸렸음) — 낱말 사이 '및'·'또는'만
    ("문장 조각", lambda n, c: bool(re.search(r"\s(?:또는|및)\s|따른|따라|의한|등록한|업체|소지|자격|번호|코드|해당|이상|보유|신고|필한|제출", n))),
    ("앞뒤 찌꺼기", lambda n, c: bool(re.search(r"[【】‘’“”:：\-]\s*$|\s{2,}", n))),
]


def labels(part: dict):
    """부문(업종·면허 / 세부품명) 안 모든 요건 항목 이름표 — (충족/미달, 이름표)."""
    for side in ("missing", "satisfied"):
        for r in part.get(side) or []:
            for i in r.get("items") or []:
                yield side, i.get("label") or ""
            for c in r.get("combos") or []:
                for row in c.get("rows") or []:
                    yield side, row.get("label") or ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/webapp.sqlite3")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    row = sqlite3.connect(a.db).execute(
        "SELECT id, finished_at, payload FROM runs WHERE payload IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        print(f"{a.db}에 수집 결과가 없습니다")
        return 1
    cands = json.loads(row[2]).get("candidates") or []
    print(f"수집 결과 {row[0]}번 ({row[1]}) · 수집 공고 {len(cands)}건\n")
    found: dict[str, list[str]] = defaultdict(list)
    names_by_code: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for c in cands:
        no = f"{c.get('notice_no')}  {c.get('title', '')[:40]}"
        q = c.get("qualification") or {}
        seen = set()
        for part in q.get("parts") or []:
            for side, lab in labels(part):
                for one in lab.split(" 또는 "):  # 허용업종을 '또는'으로 이은 이름표는 하나씩
                    one = one.strip()
                    if not one or (one, side) in seen:
                        continue
                    seen.add((one, side))
                    m = CODE_RE.search(one)
                    code, name = (m.group(1), one[: m.start()].strip()) if m else ("", one)
                    if code:
                        names_by_code[code][name].append(c.get("notice_no"))
                    for title, test in CHECKS:
                        if test(name, code):
                            found[title].append(f"  {no}  [{'미달' if side == 'missing' else '충족'}] {one}")
    total = 0
    for title, _ in CHECKS:
        rows = found.get(title) or []
        total += len(rows)
        print(f"■ {title} {len(rows)}건")
        for r in rows:
            print(r)
        print()
    multi = {code: names for code, names in names_by_code.items() if len(names) > 1}
    print(f"■ 같은 코드가 공고마다 다른 이름 {len(multi)}개")
    for code, names in sorted(multi.items()):
        print(f"  {code}: " + " / ".join(f"{n or '(빈 이름)'} ×{len(v)}" for n, v in sorted(names.items(), key=lambda kv: -len(kv[1]))))
    print(f"\n점검 걸린 이름표 {total}건")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
