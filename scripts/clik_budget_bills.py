"""지방의회에 낸 '2027년도 예산안' 의안 목록 — 국회도서관 지방의정포털(CLIK) Open API (2026-12-02, 시험판).

서버 PC에서: py scripts\\clik_budget_bills.py [저장 폴더] [--year 2027] [--from 20261001]
  .env의 CLIK_API_KEY로 의안 목록(bill.do, displayType=list)을 '{연도}년도' + '예산안' 제목으로 찾고
  의안마다 상세(displayType=detail)를 받아 → 저장 폴더 '지방의회_{연도}예산안.xlsx'(의회·제목·제안일·상태·파일 칸)
  + '지방의회_{연도}예산안_원본.json'(받은 그대로 — 응답 칸 이름을 아직 모르는 시험판이라 남김).
응답 칸 이름(의회 이름·파일 이름 등)은 명세의 출력 표를 못 봐서, 모든 칸을 그대로 열로 씀.
  --download: 위에서 만든 원본 json의 의안마다 포털 화면(searchView)을 열어 첨부 링크를 찾아 받음
  → 저장 폴더 '첨부/{의회}_{제목}/', 받은 목록 '지방의회_{연도}예산안_첨부.xlsx', 화면 원문 '_화면/{DOCID}.html'(링크를 못 찾았을 때 고칠 근거).
결과 파일은 회사 영업 자료 — 저장소에 올리지 않음.
"""

from __future__ import annotations

import argparse
import html as htmllib
import http.cookiejar
import json
import re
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


VIEW = "https://clik.nanet.go.kr/potal/search/searchView.do?collection=bill&DOCID={}"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
_SKIP = re.compile(r"\.(?:gif|png|jpe?g|css|js|ico|svg)(?:\?|$)|^#|^mailto:|^tel:", re.I)


def opener():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def get(op, url: str, timeout: int = 120, referer: str = ""):
    req = urllib.request.Request(url, headers={**UA, **({"Referer": referer} if referer else {})})
    return op.open(req, timeout=timeout)


def page_info(page: str) -> dict:
    """포털 의안 화면에서 제공기관(의회 이름)과 첨부 링크 후보."""
    m = re.search(r"제공기관.*?<td[^>]*>\s*(?:<[^>]+>\s*)*([^<]+?)\s*<", page, re.S)
    org = htmllib.unescape(m.group(1)).strip() if m else ""
    part = page[page.find("첨부파일"):] if "첨부파일" in page else page
    links = []
    for href in re.findall(r"""href\s*=\s*["']([^"']+)["']""", part):
        href = htmllib.unescape(href)
        if href.lower().startswith("javascript"):
            continue
        if not _SKIP.search(href) and re.search(r"down|file|attach", href, re.I):
            links.append(href)
    calls = re.findall(r"""(?:onclick|href)\s*=\s*"(?:javascript:)?\s*([A-Za-z_]\w*\s*\([^"]*\))""", part)
    calls += re.findall(r"""(?:onclick|href)\s*=\s*'(?:javascript:)?\s*([A-Za-z_]\w*\s*\([^']*\))""", part)
    for call_ in calls:
        if re.search(r"down|file", call_, re.I):
            links.append("JS:" + htmllib.unescape(call_))
    seen, out = set(), []
    for x in links:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return {"org": org, "links": out}


BASE = "https://clik.nanet.go.kr"


def _js_escape(t: str) -> str:
    return urllib.parse.quote(t, safe="@*_+-./")


def _js_uri_component(t: str) -> str:
    return urllib.parse.quote(t, safe="-_.!~*'()")


def drm_params(call_: str) -> str | None:
    """화면 함수 fn_drm_file_download('cn','collection','doctype','title','query','rasmblyId','vol','filePath')와 같은 요청 글."""
    if not call_.startswith("JS:fn_drm_file_download"):
        return None
    a = re.findall(r"'((?:[^'\\]|\\.)*)'", call_)
    if len(a) < 8:
        return None
    cn, coll, dtype, title, query, rid, _vol, path = a[:8]
    return (f"cn={cn}&collection={coll}&doctype={dtype}&title={_js_escape(_js_uri_component(title))}"
            f"&query={_js_escape(_js_uri_component(query))}&rasmbly_id={rid}&filepath={_js_uri_component(path)}")


def drm_url(op, call_: str, referer: str) -> str | None:
    params = drm_params(call_)
    if params is None:
        return None
    try:  # 화면처럼 먼저 확인(errorCode 0이면 받을 수 있음) — 실패해도 내려받기는 해 봄
        req = urllib.request.Request(BASE + "/cmm/fms/FileDownloadCheck.do", data=params.encode("ascii"),
                                     headers={**UA, "Referer": referer, "X-Requested-With": "XMLHttpRequest",
                                              "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
        op.open(req, timeout=60).read()
    except Exception:  # noqa: BLE001
        pass
    return BASE + "/cmm/fms/FileDownload.do?" + urllib.parse.quote(params, safe=";,/?:@&=+$-_.!~*'()#")


def _safe(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name).strip(" ._")[:80] or "의안"


def _filename(resp, n: int) -> str:
    cd = resp.headers.get("Content-Disposition", "")
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd, re.I) or re.search(r'filename="?([^";]+)"?', cd, re.I)
    if m:
        raw = urllib.parse.unquote(m.group(1))
        try:
            raw = raw.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            try:
                raw = raw.encode("latin-1").decode("cp949")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
        return _safe(raw)
    ext = {"application/pdf": ".pdf", "application/zip": ".zip"}.get(resp.headers.get_content_type(), "")
    return f"첨부{n}{ext}"


def download(items: list[dict], out: Path, wait: float = 0.5) -> list[dict]:
    op = opener()
    (out / "_화면").mkdir(parents=True, exist_ok=True)
    rows = []
    for i, it in enumerate(items, 1):
        doc = field(it["list"], "DOCID")
        title = field(it["list"], "BI_SJ")
        url = VIEW.format(doc)
        row = {"의회": "", "제목": title, "제안일": field(it["list"], "ITNC_DE"), "DOCID": doc, "받은 파일": "",
               "크기(MB)": 0, "못 받은 링크": "", "화면": url}
        try:
            page = get(op, url).read().decode("utf-8", errors="replace")
        except Exception as e:  # noqa: BLE001
            row["못 받은 링크"] = f"화면 열기 실패: {e}"
            rows.append(row)
            continue
        (out / "_화면" / f"{doc}.html").write_text(page, "utf-8")
        info = page_info(page)
        row["의회"] = info["org"]
        folder = out / "첨부" / _safe(f"{info['org'] or field(it['list'], 'RASMBLY_ID')}_{title}")
        got, bad, size = [], [], 0
        for n, link in enumerate(info["links"], 1):
            target = drm_url(op, link, url) if link.startswith("JS:") else urllib.parse.urljoin(url, link)
            if not target:
                bad.append(link)
                continue
            try:
                resp = get(op, target, referer=url)
                if resp.headers.get_content_type() == "text/html":
                    bad.append(link)
                    continue
                data = resp.read()
                folder.mkdir(parents=True, exist_ok=True)
                name = _filename(resp, n)
                if name.startswith("첨부") and "." not in name:
                    m = re.search(r"\.(\w{2,5})'\s*\)\s*;?$", link)
                    name += f".{m.group(1)}" if m else ""
                (folder / name).write_bytes(data)
                got.append(name)
                size += len(data)
            except Exception as e:  # noqa: BLE001
                bad.append(f"{link} ({e})")
            time.sleep(wait)
        row.update({"받은 파일": "\n".join(got), "크기(MB)": round(size / 1e6, 1), "못 받은 링크": "\n".join(bad)})
        if not info["links"]:
            row["못 받은 링크"] = "첨부 링크를 못 찾음"
        print(f"[{i}/{len(items)}] {info['org']} {title} — 받음 {len(got)}개 {row['크기(MB)']}MB" + (f", 못 받음 {len(bad)}" if bad else ""))
        rows.append(row)
    return rows


def write_rows(rows: list[dict], path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    wb = Workbook()
    ws = wb.active
    ws.title = "첨부"
    cols = list(rows[0]) if rows else ["의회"]
    ws.append(cols)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([r.get(c, "") for c in cols])
    for col, w in zip("ABCDEFGH", (20, 40, 10, 24, 50, 9, 40, 60)):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"
    wb.save(path)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default="output")
    ap.add_argument("--year", default=str(date.today().year + 1))
    ap.add_argument("--from", dest="start", default=f"{date.today().year}1001")
    ap.add_argument("--to", dest="end", default=date.today().strftime("%Y%m%d"))
    ap.add_argument("--keyword", default="예산안")
    ap.add_argument("--download", action="store_true")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    if a.download:
        src = out / f"지방의회_{a.year}예산안_원본.json"
        if not src.exists():
            sys.exit(f"{src}가 없습니다 — 먼저 --download 없이 한 번 돌리세요")
        rows = download(json.loads(src.read_text("utf-8")), out)
        write_rows(rows, out / f"지방의회_{a.year}예산안_첨부.xlsx")
        print(f"완료 — 의안 {len(rows)}건, 파일 받은 의안 {sum(1 for r in rows if r['받은 파일'])}건 → {out / '첨부'}")
        return
    items = fetch(_key(), a.year, a.start, a.end, a.keyword)
    (out / f"지방의회_{a.year}예산안_원본.json").write_text(json.dumps(items, ensure_ascii=False, indent=1), "utf-8")
    write_xlsx(items, out / f"지방의회_{a.year}예산안.xlsx")
    print(f"완료 — {a.year}년도 예산안 의안 {len(items)}건 → {out / f'지방의회_{a.year}예산안.xlsx'}")


if __name__ == "__main__":
    main()
