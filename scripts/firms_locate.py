"""자격 후보 업체 CSV(find_qualified_firms.py 결과)에 사업자번호로 소재지를 찾아 넣고 강원 업체를 앞에 둔다.

2026-12-11 사용자 요청(12/10 다음 할 일 ①) — 추암 3단계 자격 후보 업체를 강원 우선 최종 목록으로.
소재지·사업자 상태·기업규모·주요제품은 bizno.net 공개 화면에서 읽음(공공기관 자료를 모은 2차 자료 — 참고용).
결과는 output/(공개 금지), 저장소에 올리지 않음.

    py scripts/firms_locate.py output/추암_자격후보업체.csv
    py scripts/firms_locate.py 입력.csv --out output/결과.csv

정렬: 계속사업자 먼저(휴업·폐업은 맨 뒤) → 강원 → 그 밖 지역, 같은 묶음 안에서는 입력 CSV 순서(같은 요건 공고 참가 많은 순) 그대로.
조회한 화면은 output/bizno_cache.json에 남겨 다시 실행하면 다시 받지 않음.
"""

from __future__ import annotations

import argparse
import csv
import html
import io
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
URL = "https://bizno.net/article/{}"
NEW_COLS = ["시도", "소재지", "사업자 현재 상태", "기업규모", "주요제품", "업태", "종목", "전화번호"]
FIELDS = {"사업자 현재 상태": "사업자 현재 상태", "기업규모": "기업규모", "주요제품": "주요제품",
          "업 태": "업태", "종 목": "종목", "전화번호": "전화번호", "회사주소": "소재지"}
SIDO = [("서울", "서울"), ("부산", "부산"), ("대구", "대구"), ("인천", "인천"), ("광주", "광주"), ("대전", "대전"),
        ("울산", "울산"), ("세종", "세종"), ("경기", "경기"), ("강원", "강원"), ("충청북", "충북"), ("충북", "충북"),
        ("충청남", "충남"), ("충남", "충남"), ("전라북", "전북"), ("전북", "전북"), ("전라남", "전남"), ("전남", "전남"),
        ("경상북", "경북"), ("경북", "경북"), ("경상남", "경남"), ("경남", "경남"), ("제주", "제주")]
HANGUL = re.compile(r"[가-힣]")


def digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def _cell(raw: str) -> list[str]:
    parts = [html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", p))).strip()
             for p in re.split(r"</p>|<br\s*/?>", raw, flags=re.I)]
    return [p for p in parts if p]


def parse(page: str) -> dict[str, str]:
    """bizno.net 회사 화면 → {소재지, 사업자 현재 상태, …}. 빈 값은 빈 글자."""
    out = {c: "" for c in NEW_COLS}
    for m in re.finditer(r"<th>\s*([^<]+?)\s*</th>\s*<td[^>]*>(.*?)</td>", page, re.S):
        key = FIELDS.get(m.group(1).strip())
        if not key:
            continue
        parts = _cell(m.group(2))
        if key == "소재지":
            parts = [p for p in parts if HANGUL.search(p)]  # 영문 주소 뺌, 한글 첫 줄(도로명)
        elif key == "사업자 현재 상태":
            parts = [p.split("※")[0].strip() for p in parts]
        out[key] = parts[0] if parts else ""
    out["시도"] = sido(out["소재지"])
    return out


def sido(addr: str) -> str:
    head = addr.split(" ")[0] if addr else ""
    for k, v in SIDO:
        if head.startswith(k):
            return v
    return ""


def fetch(bizno: str, cache: dict, delay: float) -> dict[str, str]:
    if bizno in cache:
        return cache[bizno]
    req = urllib.request.Request(URL.format(bizno), headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            page = r.read().decode("utf-8", "ignore")
        info = parse(page)
    except Exception as err:  # noqa: BLE001 — 한 곳 실패해도 나머지 계속
        print(f"  {bizno}: 조회 실패 ({err})")
        return {c: "" for c in NEW_COLS}
    cache[bizno] = info
    time.sleep(delay)
    return info


def rank(row: dict) -> tuple[int, int]:
    state = row.get("사업자 현재 상태", "")
    closed = 1 if re.search(r"폐업|휴업", state) else 0
    return closed, 0 if row.get("시도") == "강원" else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("csv", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--delay", type=float, default=1.0)
    args = ap.parse_args(argv)

    raw = args.csv.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp949", errors="replace")  # 엑셀에서 다시 저장한 파일
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        print("업체가 없습니다")
        return 1
    bz_col = next((c for c in rows[0] if "사업자" in c and "번호" in c), None)
    if not bz_col:
        print("사업자등록번호 칸을 찾지 못함")
        return 1

    cache_path = ROOT / "output" / "bizno_cache.json"
    cache_path.parent.mkdir(exist_ok=True)
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    for i, row in enumerate(rows, 1):
        bz = digits(row[bz_col])
        if len(bz) != 10:
            row.update({c: "" for c in NEW_COLS})
            continue
        row.update(fetch(bz, cache, args.delay))
        if i % 20 == 0:
            cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            print(f"  {i}/{len(rows)}")
    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

    rows.sort(key=rank)  # 같은 묶음 안은 입력 순서 그대로(정렬이 안정적)
    old = [c for c in rows[0] if c not in NEW_COLS and not c.startswith("소재지(")]
    head = old[:3] + NEW_COLS + old[3:]
    out = args.out or args.csv.with_name(args.csv.stem + "_소재지.csv")
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=head, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    live = [r for r in rows if rank(r)[0] == 0]
    gw = sum(1 for r in live if r.get("시도") == "강원")
    print(f"업체 {len(rows)}곳 — 계속사업자 {len(live)}곳(강원 {gw}곳) → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
