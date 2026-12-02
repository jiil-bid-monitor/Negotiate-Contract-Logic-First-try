"""지자체 예산서 게시판에 다음 해(2027) 예산서가 올라왔는지 확인 (2026-12-02, 시험판).

서버 PC에서: py scripts\\budget_watch.py [저장 폴더] [--year 2027] [--only 강원]
  config/budget_boards.csv(지방재정365 '우리 지자체 예산서' — 243곳 게시판 주소, 2026년 기준)의 주소마다
  페이지를 열어, 글이나 링크에 '{연도}'와 '예산'이 함께 나오는지 봄. 주소에 2026이 들어 있으면 2027로 바꾼 주소도 열어 봄.
  → 저장 폴더 '예산서_{연도}_게시확인.xlsx'(상태: 있음 / 없음 / 접속 실패 / 화면 비어 있음) + '_게시확인_기록.json'(처음 본 날).
게시판 모양은 곳마다 달라서 글을 읽어 내려받진 않음 — '있음'인 곳만 사람이 열어 받거나, 다음 단계에서 맞춤.
페이지를 자바스크립트로 그리는 곳은 '화면 비어 있음'으로 나옴.
"""

from __future__ import annotations

import argparse
import csv
import html as htmllib
import json
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOARDS = ROOT / "config" / "budget_boards.csv"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept-Language": "ko-KR,ko;q=0.9"}
_CTX = ssl.create_default_context()
_LOOSE = ssl.create_default_context()  # 관공서 인증서 사슬이 빠진 곳이 있어 두 번째 시도는 검증 없이(읽기만)
_LOOSE.check_hostname = False
_LOOSE.verify_mode = ssl.CERT_NONE
try:  # 오래된 보안 연결만 받는 곳(12/02 강원 고성·동해·속초·성남·용인·영동 — handshake failure)
    _LOOSE.set_ciphers("DEFAULT:@SECLEVEL=0")
except ssl.SSLError:
    pass
_LOOSE.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)


def load_boards(path: Path = BOARDS) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)]


def urls_for(url: str, year: str) -> list[str]:
    prev = str(int(year) - 1)
    out = [url]
    if prev in url:
        out.insert(0, url.replace(prev, year))
    return out


def fetch(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(url, headers=UA)
    last = None
    for ctx in (_CTX, _LOOSE):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                raw = r.read(4_000_000)
                cs = r.headers.get_content_charset()
            break
        except (ssl.SSLError, ConnectionResetError) as e:
            last = e
        except urllib.error.URLError as e:
            if isinstance(e.reason, ssl.SSLError):
                last = e
                continue
            raise
    else:
        raise last  # type: ignore[misc]
    for enc in [cs, "utf-8", "cp949"]:
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            pass
    return raw.decode("utf-8", errors="replace")


def _text(fragment: str) -> str:
    t = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", htmllib.unescape(t)).strip()


def find_year(page: str, year: str, base: str) -> dict:
    """페이지에서 '{연도}'(앞뒤가 숫자가 아니고 '2023-2027' 같은 기간 끝이 아닌 것) 바로 뒤 20자 안에 '예산'이 나오는 글·링크,
    그리고 연도 고르기 목록('2027 2026 2025 …')에 연도가 있는지. (12/02 — 배너 '2027 딸기엑스포'·파일 번호 속 2027·중기재정계획을 잘못 찾았음)"""
    body = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", page)
    plain = _text(body)
    prev = str(int(year) - 1)
    yr = re.compile(rf"(?<![\d\-~∼])(?<!\d[\-~∼] )(?<!\d\s[\-~∼] ){year}(?!\d)")
    near = re.compile(rf"(?<![\d\-~∼]){year}(?!\d)\s*(?:년도|년|회계연도)?[^0-9]{{0,20}}?예산")
    hits, links = [], []
    for m in re.finditer(r"(?is)<a\b([^>]*)>(.*?)</a>", body):
        txt = _text(m.group(2))
        href = re.search(r"""href\s*=\s*["']([^"']+)["']""", m.group(1))
        h = htmllib.unescape(href.group(1)) if href else ""
        file_ok = re.search(rf"(?<!\d){year}(?!\d)[^/]*\.(?:pdf|hwp|hwpx|zip)\b", urllib.parse.unquote(h), re.I) and "예산" in (txt + h + "budget")
        if near.search(txt) or (yr.search(txt) and re.search(r"\.(pdf|hwp|hwpx|zip)\b", txt, re.I)) or file_ok:
            if "추가경정" in txt or "추경" in txt:
                continue
            links.append((txt[:80], urllib.parse.urljoin(base, h) if h and not h.lower().startswith("javascript") else h[:120]))
    tight = re.compile(rf"(?<![\d\-~∼]){year}(?!\d)(?:\s*(?:년도|년|회계연도)[^0-9]{{0,12}}?|\s*[^0-9\s]{{0,3}})예산")
    for m in tight.finditer(plain):  # 화면 글은 '2027년 본예산'처럼 바로 붙은 것만 — 배너 '2027 ○○엑스포 … 예산현황' 빼려고
        ctx = plain[max(0, m.start() - 20): m.end() + 40]
        if "추가경정" not in ctx and "추경" not in ctx:
            hits.append(ctx)
    select = bool(re.search(rf"(?<!\d){year}(?:\s*년)?\s+{prev}(?:\s*년)?\s+{int(prev) - 1}(?!\d)", plain))
    return {"chars": len(plain), "hits": hits[:5], "links": links[:10], "select": select}


def check(board: dict, year: str) -> dict:
    row = {"지역": board.get("지역명", ""), "자치단체": board.get("자치단체명", ""), "상태": "", "근거": "",
           "링크": "", "확인한 주소": ""}
    errs = []
    for u in urls_for(board.get("URL", ""), year):
        try:
            page = fetch(u)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{type(e).__name__}: {e}"[:120])
            continue
        r = find_year(page, year, u)
        row["확인한 주소"] = u
        if r["links"] or r["hits"]:
            row.update({"상태": "있음", "근거": " / ".join(r["hits"][:2]),
                        "링크": "\n".join(f"{t} — {h}" for t, h in r["links"][:5])})
            return row
        if r["select"]:
            row.update({"상태": "연도 목록에 있음", "근거": f"연도 고르기 목록에 {year}이 있음 — 골라 보면 자료가 있을 수 있음"})
            return row
        row["상태"] = "화면 비어 있음" if r["chars"] < 300 else "없음"
    if not row["상태"]:
        row.update({"상태": "접속 실패", "근거": " / ".join(errs)})
    return row


def write_xlsx(rows: list[dict], path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "게시 확인"
    cols = ["지역", "자치단체", "상태", "처음 본 날", "근거", "링크", "확인한 주소"]
    ws.append(cols)
    for c in ws[1]:
        c.font = Font(bold=True)
    order = {"있음": 0, "연도 목록에 있음": 1, "없음": 2, "화면 비어 있음": 3, "접속 실패": 4}
    for r in sorted(rows, key=lambda r: (order.get(r["상태"], 9), r["지역"], r["자치단체"])):
        ws.append([r.get(c, "") for c in cols])
        if r["상태"] == "있음":
            for c in ws[ws.max_row]:
                c.fill = PatternFill("solid", fgColor="E2EFDA")
    for col, w in zip("ABCDEFG", (6, 14, 12, 11, 60, 70, 60)):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"
    wb.save(path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default="output")
    ap.add_argument("--year", default=str(date.today().year + 1))
    ap.add_argument("--only", default="", help="지역명(서울·강원 …)이나 자치단체 이름 일부")
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    boards = [b for b in load_boards() if not a.only or a.only in b.get("지역명", "") + b.get("자치단체명", "")]
    log_path = out / "_게시확인_기록.json"
    try:
        seen = json.loads(log_path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        seen = {}
    print(f"게시판 {len(boards)}곳 — {a.year}년도 예산서 확인")
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        rows = list(ex.map(lambda b: check(b, a.year), boards))
    today = date.today().isoformat()
    new = []
    for r in rows:
        k = f"{a.year}|{r['자치단체']}"
        if r["상태"] == "있음":
            if k not in seen:
                seen[k] = today
                new.append(r["자치단체"])
            r["처음 본 날"] = seen[k]
    log_path.write_text(json.dumps(seen, ensure_ascii=False, indent=1), "utf-8")
    path = out / f"예산서_{a.year}_게시확인.xlsx"
    try:
        write_xlsx(rows, path)
    except PermissionError:
        path = path.with_name(path.stem + time.strftime("_%H%M%S") + path.suffix)
        write_xlsx(rows, path)
    cnt = {s: sum(1 for r in rows if r["상태"] == s) for s in ("있음", "연도 목록에 있음", "없음", "화면 비어 있음", "접속 실패")}
    print("완료 — " + " · ".join(f"{k} {v}" for k, v in cnt.items()) + f" → {path}")
    if new:
        print("오늘 새로 보임: " + ", ".join(new))
    return 0


if __name__ == "__main__":
    sys.exit(main())
