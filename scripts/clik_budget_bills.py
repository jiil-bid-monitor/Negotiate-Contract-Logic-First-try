"""지방의회에 낸 '2027년도 예산안' 의안 목록 — 국회도서관 지방의정포털(CLIK) Open API (2026-12-02, 시험판).

서버 PC에서: py scripts\\clik_budget_bills.py [저장 폴더] [--year 2027] [--from 20261001]
  .env의 CLIK_API_KEY로 의안 목록(bill.do, displayType=list)을 '{연도}년도' + '예산안' 제목으로 찾고
  의안마다 상세(displayType=detail)를 받아 → 저장 폴더 '지방의회_{연도}예산안.xlsx'(의회·제목·제안일·상태·파일 칸)
  + '지방의회_{연도}예산안_원본.json'(받은 그대로 — 응답 칸 이름을 아직 모르는 시험판이라 남김).
응답 칸 이름(의회 이름·파일 이름 등)은 명세의 출력 표를 못 봐서, 모든 칸을 그대로 열로 씀.
결과 파일은 회사 영업 자료 — 저장소에 올리지 않음.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

URL = "https://clik.nanet.go.kr/openapi/bill.do"
PAGE = 100


def _key() -> str:
    from quantdocs.vault import read_env
    key = read_env("CLIK_API_KEY")
    if not key:
        sys.exit("CLIK_API_KEY가 .env에 없습니다")
    return key


def call(params: dict, key: str, timeout: int = 30) -> object:
    q = urllib.parse.urlencode({"key": key, "type": "json", **params})
    with urllib.request.urlopen(f"{URL}?{q}", timeout=timeout) as r:
        raw = r.read()
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"_raw": raw.decode("utf-8", errors="replace")[:2000]}


def records(data: object) -> list[dict]:
    """응답 어디에 있든 의안 줄(딕셔너리 묶음)을 찾음 — 칸 이름에 DOCID가 든 딕셔너리들."""
    found: list[dict] = []

    def walk(x):
        if isinstance(x, dict):
            if any("DOCID" in str(k).upper() for k in x):
                found.append(x)
                return
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(data)
    return found


def field(rec: dict, *names: str) -> str:
    up = {str(k).upper(): v for k, v in rec.items()}
    for n in names:
        if up.get(n.upper()) not in (None, ""):
            return str(up[n.upper()])
    return ""


def is_budget(title: str, year: str) -> bool:
    t = title.replace(" ", "")
    return f"{year}년" in t and "예산안" in t and "추가경정" not in t


def fetch(key: str, year: str, start: str, end: str, keyword: str, fetch_fn=call, wait: float = 0.2) -> list[dict]:
    out, seen, pos = [], set(), 0
    while True:
        data = fetch_fn({"displayType": "list", "startCount": pos, "listCount": PAGE, "searchType": "BI_SJ",
                         "searchKeyword": keyword, "itncStartDt": start, "itncEndDt": end,
                         "sort": "ITNC_DE/DESC"}, key)
        rows = records(data)
        if not rows:
            if pos == 0:
                print("목록이 비었습니다 — 응답:", json.dumps(data, ensure_ascii=False)[:500])
            break
        for r in rows:
            doc = field(r, "DOCID")
            title = field(r, "BI_SJ", "TITLE", "BILL_NM")
            if doc in seen or (title and not is_budget(title, year)):
                continue
            seen.add(doc)
            out.append({"list": r, "detail": records(fetch_fn({"displayType": "detail", "docid": doc}, key)) if doc else []})
            time.sleep(wait)
        print(f"  {pos + len(rows)}건 확인 — 예산안 {len(out)}건")
        if len(rows) < PAGE:
            break
        pos += PAGE
    return out


def write_xlsx(items: list[dict], path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    rows = []
    for it in items:
        rec = dict(it["list"])
        for d in it["detail"]:
            for k, v in d.items():
                rec.setdefault(k, v)
        rows.append(rec)
    cols: list[str] = []
    for r in rows:
        cols += [k for k in r if k not in cols]
    first = [c for c in cols if any(w in c.upper() for w in ("RASMBLY", "BI_SJ", "ITNC", "STTUS", "FILE", "URL"))]
    cols = first + [c for c in cols if c not in first]
    wb = Workbook()
    ws = wb.active
    ws.title = "예산안 의안"
    ws.append(cols)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([str(r.get(c, "")) if isinstance(r.get(c), (dict, list)) else r.get(c, "") for c in cols])
    ws.freeze_panes = "A2"
    wb.save(path)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default="output")
    ap.add_argument("--year", default=str(date.today().year + 1))
    ap.add_argument("--from", dest="start", default=f"{date.today().year}1001")
    ap.add_argument("--to", dest="end", default=date.today().strftime("%Y%m%d"))
    ap.add_argument("--keyword", default="예산안")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    items = fetch(_key(), a.year, a.start, a.end, a.keyword)
    (out / f"지방의회_{a.year}예산안_원본.json").write_text(json.dumps(items, ensure_ascii=False, indent=1), "utf-8")
    write_xlsx(items, out / f"지방의회_{a.year}예산안.xlsx")
    print(f"완료 — {a.year}년도 예산안 의안 {len(items)}건 → {out / f'지방의회_{a.year}예산안.xlsx'}")


if __name__ == "__main__":
    main()
