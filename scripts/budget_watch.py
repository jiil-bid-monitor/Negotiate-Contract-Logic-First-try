"""지자체 예산서 게시판에 다음 해(2027) 예산서가 올라왔는지 확인 (2026-12-02, 시험판).

서버 PC에서: py scripts\\budget_watch.py [저장 폴더] [--year 2027] [--only 강원]
  config/budget_boards.csv(지방재정365 '우리 지자체 예산서' — 243곳 게시판 주소, 2026년 기준)의 주소마다
  페이지를 열어, 글이나 링크에 '{연도}'와 '예산'이 함께 나오는지 봄. 주소에 2026이 들어 있으면 2027로 바꾼 주소도 열어 봄.
  → 저장 폴더 '예산서_{연도}_게시확인.xlsx'(상태: 있음 / 없음 / 접속 실패 / 화면 비어 있음) + '_게시확인_기록.json'(처음 본 날).
'있음'인 곳은 찾은 링크(파일이면 바로, 게시글이면 그 글의 첨부)를 받아 '받은 예산서/{번호}_{지역} {자치단체}_{연도}년/'에
  (zip은 풀고, 성인지·성과계획서·추경 파일은 건너뜀, 받은 주소는 '_받은파일_기록.json'에 남겨 다시 안 받음 — --no-download로 끔).
  받은 폴더는 scripts/budget_projects.py에 그대로 넣으면 됨.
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


def _open(url: str, timeout: int = 25, limit: int = 4_000_000, referer: str = ""):
    req = urllib.request.Request(url, headers={**UA, **({"Referer": referer} if referer else {})})
    last = None
    for ctx in (_CTX, _LOOSE):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                return r.read(limit), r.headers
        except (ssl.SSLError, ConnectionResetError) as e:
            last = e
        except urllib.error.URLError as e:
            if isinstance(e.reason, ssl.SSLError):
                last = e
                continue
            raise
    raise last  # type: ignore[misc]


def fetch(url: str, timeout: int = 25) -> str:
    raw, headers = _open(url, timeout)
    for enc in [headers.get_content_charset(), "utf-8", "cp949"]:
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
        title = re.search(r"""title\s*=\s*["']([^"']+)["']""", m.group(1))  # 아이콘만 있는 링크(12/02 고창 — 파일 이름이 title에만)
        fattr = re.search(r"""file[_-]?name\s*=\s*["']([^"']+)["']""", m.group(1), re.I)  # 12/02 대구 — <a href="#none" filename="2027_본예산안_…pdf">
        txt = (_text(m.group(2)) + " " + (htmllib.unescape(title.group(1)) if title else "")
               + " " + (htmllib.unescape(fattr.group(1)) if fattr else "")).strip()
        href = re.search(r"""href\s*=\s*["']([^"']+)["']""", m.group(1))
        h = htmllib.unescape(href.group(1)) if href else ""
        if fattr and (not h or h.startswith("#") or "#" in h or h.lower().startswith("javascript")):
            h = "FORMFILE:" + htmllib.unescape(fattr.group(1))  # 화면 안 숨은 양식으로 받는 파일
        file_ok = re.search(rf"(?<!\d){year}(?!\d)[^/]*\.(?:pdf|hwp|hwpx|zip)\b", urllib.parse.unquote(h), re.I) and "예산" in (txt + h + "budget")
        if near.search(txt) or (yr.search(txt) and re.search(r"\.(pdf|hwp|hwpx|zip)\b", txt, re.I)) or file_ok:
            if "추가경정" in txt or "추경" in txt:
                continue
            if h.startswith("FORMFILE:"):
                links.append((txt[:160], h))
                continue
            links.append((txt[:80], urllib.parse.urljoin(base, h) if h and not h.lower().startswith("javascript") else h[:120]))
    tight = re.compile(rf"(?<![\d\-~∼]){year}(?!\d)(?:\s*(?:년도|년|회계연도)[^0-9]{{0,12}}?|\s*[^0-9]{{0,8}}?)예산")
    back = re.compile(rf"(?:예산서|예산안|예산\(안\)|본예산|세출예산)[^0-9]{{0,6}}?(?<![\d\-~∼]){year}(?!\d)\s*(?:년도|년)")  # '예산서 > 2027년'(12/02 김제·완주·부안·음성)
    for rx in (tight, back):  # 화면 글은 '2027년 본예산'처럼 바로 붙은 것만 — 배너 '2027 ○○엑스포 … 예산현황' 빼려고
        for m in rx.finditer(plain):
            if "추가경정" in m.group(0) or "추경" in m.group(0):  # 그 글 안에서만 봄 — 앞뒤에 '1회 추경' 목록이 붙어 있어도(12/02 광주·대전·평택 등 놓침)
                continue
            hits.append(plain[max(0, m.start() - 20): m.end() + 40])
    p2 = str(int(prev) - 1)
    y = r"(?:\s*년도?)?"
    select = bool(re.search(rf"(?<!\d){year}{y}\s+{prev}{y}\s+{p2}(?!\d)", plain)  # '2027년도 2026년도 …'(12/02 유성·영동)
                  or re.search(rf"(?<!\d){p2}{y}\s+{prev}{y}\s+{year}(?!\d)", plain))  # 오름차순 '… 2025 2026'(옥천)
    links = [x for x in links if x[1].startswith("FORMFILE:")][:300] + [x for x in links if not x[1].startswith("FORMFILE:")][:20]
    return {"chars": len(plain), "hits": hits[:5], "links": links, "select": select}


SAVE_HTML: Path | None = None
_DRAFT_MENU = re.compile(r"예산\s*\(?안\)?\s*(?:공개|공시|게시|보기)?$|본예산\s*\(?안\)?")


def draft_menus(page: str, base: str) -> list[str]:
    """예산서 게시판 화면의 메뉴 중 '예산안 공개'처럼 확정 전 예산안을 따로 올리는 메뉴(12/02 원주 — 2027 본예산안이 '예산안 공개'에만)."""
    host = urllib.parse.urlparse(base).netloc
    out: list[str] = []
    for m in re.finditer(r"(?is)<a\b([^>]*)>(.*?)</a>", page):
        txt = _text(m.group(2))
        if not txt or len(txt) > 15 or not _DRAFT_MENU.search(txt) or re.search(r"\d{4}", txt):
            continue
        href = re.search(r"""href\s*=\s*["']([^"']+)["']""", m.group(1))
        if not href:
            continue
        h = htmllib.unescape(href.group(1)).strip()
        if h.lower().startswith(("javascript", "#", "mailto")):
            continue
        u = urllib.parse.urljoin(base, h)
        if urllib.parse.urlparse(u).netloc == host and u.split("#")[0] != base.split("#")[0] and u not in out:
            out.append(u)
    return out[:3]


def check(board: dict, year: str) -> dict:
    """예산안 먼저(12/02 사용자 — 확정 전엔 '예산안 공개'처럼 따로 올리는 곳이 있음): 예산서 게시판 화면에서 '예산안' 메뉴를 찾아
    그 메뉴부터 보고, 없으면 예산서 게시판을 봄."""
    row = {"지역": board.get("지역명", ""), "자치단체": board.get("자치단체명", ""), "상태": "", "어디서": "", "근거": "",
           "링크": "", "확인한 주소": ""}
    errs: list[str] = []
    pages: dict[str, str] = {}
    boards = urls_for(board.get("URL", ""), year)
    for u in boards:
        try:
            pages[u] = fetch(u)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{type(e).__name__}: {e}"[:120])
    menus: list[str] = []
    for u, page in pages.items():
        menus += [d for d in draft_menus(page, u) if d not in menus and d not in boards]
    select_at = ""
    for u in menus + list(pages):
        where = "예산안 메뉴" if u in menus else "예산서 게시판"
        if u not in pages:
            try:
                pages[u] = fetch(u)
            except Exception as e:  # noqa: BLE001
                errs.append(f"{type(e).__name__}: {e}"[:120])
                continue
        page = pages[u]
        r = find_year(page, year, u)
        if SAVE_HTML and not (r["links"] or r["hits"]):  # 못 찾은 곳의 화면 — 놓친 이유를 볼 근거
            SAVE_HTML.mkdir(parents=True, exist_ok=True)
            tag = "" if where == "예산서 게시판" else "_예산안메뉴"
            (SAVE_HTML / f"{board.get('No', '0').zfill(3)}_{board.get('자치단체명', '')}{tag}.html").write_text(page, "utf-8")
        if r["links"] or r["hits"]:
            links = sorted(r["links"], key=lambda x: "안" not in x[0])  # 예산안 글을 먼저
            row.update({"상태": "있음", "어디서": where, "근거": " / ".join(r["hits"][:2]), "확인한 주소": u,
                        "링크": "\n".join(f"{t} — {h}" for t, h in links[:5]), "_links": links, "_page": u})
            return row
        if r["select"]:
            select_at = select_at or u
        if row["상태"] in ("", "화면 비어 있음"):
            row.update({"상태": "화면 비어 있음" if r["chars"] < 300 else "없음", "확인한 주소": u})
    if menus:
        row["어디서"] = "예산안 메뉴도 봄"
    if select_at:
        row.update({"상태": "연도 목록에 있음", "근거": f"연도 고르기 목록에 {year}이 있음 — 골라 보면 자료가 있을 수 있음",
                    "확인한 주소": select_at})
    if not row["상태"]:
        row.update({"상태": "접속 실패", "근거": " / ".join(errs)})
    return row


_FILE = re.compile(r"\.(pdf|hwp|hwpx|zip)(?:\b|$)", re.I)
_DOWNISH = re.compile(r"down|file|atch|attach", re.I)
_SKIP_NAME = re.compile(r"성인지|성과계획|성과보고|추가경정|추경|기금운용|중기지방재정")


# 이름에 '2027·예산'이 있어도 예산서가 아닌 문서(12/03 교육청·부처 — 예산편성 지침·방침, 지출구조조정 목록, 예산성과금 안내, 보도자료)
_NOT_BUDGET = re.compile(r"지침|방침|구조\s*조정|성과금|보도\s*자료|^\d{6}\s*\(\d{1,2}\s*시\)")


def skip_name(name: str) -> bool:
    """예산서가 아닌 문서 — 단 중앙부처 '예산안 및 기금운용계획안 사업설명자료'는 받음(12/03).
    '편성 방향'·'편성 결과' 같은 예산안 요약본은 받음(12/03 사용자 — 제주)."""
    if _NOT_BUDGET.search(name.strip()):
        return True
    return bool(_SKIP_NAME.search(name)) and not re.search(r"사업\s*설명", name)


def _fname(headers, url: str, n: int) -> str:
    cd = headers.get("Content-Disposition", "") or ""
    m = re.search(r"filename\*=(?:UTF-8|utf-8)''([^;]+)", cd) or re.search(r'filename="?([^";]+)"?', cd, re.I)
    name = ""
    if m:
        name = urllib.parse.unquote(m.group(1))
        for enc in ("utf-8", "cp949"):
            try:
                name = name.encode("latin-1").decode(enc)
                break
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
    if not name:
        tail = urllib.parse.unquote(urllib.parse.urlparse(url).path.rsplit("/", 1)[-1])
        name = tail if _FILE.search(tail) else ""
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name).strip(" ._")[:120]
    if not name:
        ct = headers.get_content_type()
        name = f"첨부{n}" + {"application/pdf": ".pdf", "application/zip": ".zip", "application/x-zip-compressed": ".zip"}.get(ct, "")
    return name


def file_links(page: str, base: str) -> list[tuple[str, str]]:
    """게시글 화면의 첨부 링크(파일 확장자가 있거나 down·file·atch가 든 주소)."""
    out = []
    for m in re.finditer(r"(?is)<a\b([^>]*)>(.*?)</a>", page):
        href = re.search(r"""href\s*=\s*["']([^"']+)["']""", m.group(1))
        if not href:
            continue
        h = htmllib.unescape(href.group(1)).strip()
        if h.lower().startswith(("javascript", "#", "mailto")):
            continue
        txt = _text(m.group(2))
        if _FILE.search(h) or _FILE.search(txt) or (_DOWNISH.search(h) and not re.search(r"list|view", h, re.I)):
            out.append((txt[:100], urllib.parse.urljoin(base, h)))
    return out


def board_dir(board: dict, year: str) -> str:
    region = board.get("지역명", "")
    name = board.get("자치단체명", "")
    rest = name[len(region):] if name.startswith(region) else name
    no = int(board.get("No") or 0)
    return f"{no:03d}_{region} {rest or name}_{year}년"


def download_site(board: dict, row: dict, year: str, root: Path, done: dict) -> list[str]:
    """'있음'인 곳의 링크를 받음 — 파일 링크는 바로, 게시글 링크는 그 글의 첨부(한 단계만)."""
    folder = root / board_dir(board, year)
    got: list[str] = []
    targets: list[tuple[str, str]] = []
    for txt, url in row.get("_links", []):
        if url.startswith("FORMFILE:"):
            if not skip_part(url[9:]):
                targets.append((txt, url))
            continue
        if not url.lower().startswith("http"):
            continue
        if _FILE.search(url) or _FILE.search(txt) or _DOWNISH.search(url):
            targets.append((txt, url))
            continue
        if url.split("#")[0] == str(row.get("_page", "")).split("#")[0] or re.search(r"list", url, re.I):
            continue  # 목록 화면으로 가는 링크 — 펼치면 다른 해 파일까지 받게 됨
        try:
            targets += file_links(fetch(url), url)
        except Exception:  # noqa: BLE001
            continue
    seen_now = set()
    bad: list[str] = []
    row["_bad"] = bad
    for n, (txt, url) in enumerate(targets, 1):
        if url in done and (folder / done[url]).exists() and "_끝표시없음" not in done[url] \
                and not _looks_ok((folder / done[url]).read_bytes(), done[url]):
            (folder / done[url]).unlink()  # 예전에 깨진 채 받은 파일은 지우고 다시 받음
            done.pop(url)
        if url in seen_now or url in done or _SKIP_NAME.search(txt):
            continue
        seen_now.add(url)
        try:
            if url.startswith("FORMFILE:"):
                raw, headers = form_file(str(row.get("_page", "")), url[9:])
            else:
                raw, headers = _open(url, timeout=300, limit=600_000_000, referer=str(row.get("_page", "")))
        except Exception as e:  # noqa: BLE001
            bad.append(f"{url[:120]} ({type(e).__name__})")
            continue
        if headers.get_content_type() == "text/html":
            continue
        name = _fname(headers, url, n)
        if url.startswith("FORMFILE:") and name.startswith("첨부"):
            name = re.sub(r'[\\/:*?"<>|]+', "_", url[9:])[:150]
        if name.lower().endswith(".pdf") and b"%PDF" in raw[:1024] and not _looks_ok(raw, name) and len(raw) > 1_000_000:
            name = name[:-4] + "_끝표시없음.pdf"  # PDF 머리는 맞는 큰 파일(12/02 보성 21MB) — 읽기 도구가 열어 보게 남김
        elif not _looks_ok(raw, name):  # 오류 화면·끊긴 파일을 PDF 이름으로 저장하던 것(12/02 보성 budget_2027.pdf '손상된 문서')
            bad.append(f"{name} ({len(raw):,}바이트, 파일 모양 아님) — {url}")
            continue
        other = re.findall(r"20[1-3]\d", name)
        if _SKIP_NAME.search(name) or skip_part(name) or (other and year not in other):  # 이름에 다른 해만 있는 파일(2026 예산서 등)
            done[url] = name
            continue
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        k = 2
        while path.exists():
            path = folder / f"{Path(name).stem}_{k}{Path(name).suffix}"
            k += 1
        path.write_bytes(raw)
        if path.suffix.lower() == ".zip":
            _unzip_pdfs(path)
        done[url] = path.name
        got.append(path.name)
        time.sleep(0.3)
    return got


_PART_SKIP = re.compile(r"예산총칙|예산규모|총괄|인건비|계속비|명시이월|채무부담|기능별\s*세출|조직별\s*세출|성질별\s*세출")
_PART_IN = re.compile(r"_세입(?!세출)|세입예산|세입명세|세입사업|\(세입\)|세입\.|\s세입$")  # '(세입명세)'(12/02 울산 남구)


def skip_part(name: str) -> bool:
    """예산서를 장·부서별로 나눠 올린 곳(12/02 대구·울산 중구)에서 사업명세서와 상관없는 조각 — 총칙·총괄표·세입·인건비 등.
    '세입세출예산서'처럼 한 권짜리는 받음."""
    if _PART_SKIP.search(name):
        return True
    return bool(_PART_IN.search(name)) and "세출" not in name.replace("세입세출", "")


def form_file(page_url: str, fname: str):
    """화면 안 숨은 양식(fileName 칸)으로 받는 파일 — 그 화면을 다시 열어 세션·CSRF 값을 받고, 스크립트에 적힌 받는 주소로 보냄."""
    import http.cookiejar
    jar = http.cookiejar.CookieJar()
    last = None
    for ctx in (_CTX, _LOOSE):
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), urllib.request.HTTPSHandler(context=ctx))
        try:
            with op.open(urllib.request.Request(page_url, headers=UA), timeout=40) as r:
                page = r.read(4_000_000).decode(r.headers.get_content_charset() or "utf-8", errors="replace")
            break
        except Exception as e:  # noqa: BLE001
            last = e
    else:
        raise last  # type: ignore[misc]
    form = None
    for fm in re.finditer(r"(?is)<form\b([^>]*)>(.*?)</form>", page):
        if re.search(r"""name\s*=\s*["']fileName["']""", fm.group(2), re.I):
            form = fm
            break
    fields: dict[str, str] = {}
    action = ""
    if form:
        for inp in re.finditer(r"(?is)<input\b([^>]*)>", form.group(2)):
            nm = re.search(r"""name\s*=\s*["']([^"']+)["']""", inp.group(1))
            val = re.search(r"""value\s*=\s*["']([^"']*)["']""", inp.group(1))
            if nm:
                fields[nm.group(1)] = htmllib.unescape(val.group(1)) if val else ""
        a = re.search(r"""action\s*=\s*["']([^"']+)["']""", form.group(1))
        action = a.group(1) if a else ""
    js = re.search(r"""fileName.{0,400}?attr\(\s*['"]action['"]\s*,\s*['"]([^'"]+)['"]""", page, re.S)
    if js:
        action = js.group(1)
    fields["fileName"] = fname
    url = urllib.parse.urljoin(page_url, action or page_url)
    data = urllib.parse.urlencode(fields).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={**UA, "Referer": page_url,
                                                          "Content-Type": "application/x-www-form-urlencoded"})
    with op.open(req, timeout=300) as r:
        return r.read(600_000_000), r.headers


def _looks_ok(raw: bytes, name: str) -> bool:
    ext = Path(name).suffix.lower()
    head = raw[:1024]
    if ext == ".pdf":
        return b"%PDF" in head and b"%%EOF" in raw[-1_000_000:]  # 끝 뒤에 덧붙은 글이 있는 PDF도(12/02 보성 21MB를 깨진 것으로 봤음)
    if ext in (".zip", ".hwpx"):
        return raw[:2] == b"PK"
    if ext == ".hwp":
        return raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    if ext == ".xlsx":
        return raw[:2] == b"PK"
    if ext == ".xls":
        return raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" or not head.lstrip().lower().startswith((b"<!doctype", b"<html"))
    if not ext:  # 이름에 확장자가 없는 파일 — 내용이 PDF·압축일 때만
        return b"%PDF" in head or raw[:2] == b"PK"
    return False  # 예산서가 아닌 종류(점자 .brf 등, 12/03 서울 중구)


_DOC_YEAR = re.compile(r"(20[1-3]\d)(?:년도|회계연도)[가-힣()]{0,10}?(?:예산|세입|세출|일반회계|특별회계|기금)")


def doc_years(src) -> set[str]:
    """PDF 첫 두 쪽에 적힌 예산 연도('2026년도 본예산' → {'2026'}) — 파일 이름에 연도가 없어도 다른 해 예산서를 가리려고
    (12/03 보성: 2027 예산안으로 받은 52개가 '2026년도 본예산'). 글이 없는 그림 PDF·못 읽으면 빈 집합."""
    import io
    import logging
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else str(src))
        text = "".join((r.pages[i].extract_text() or "") for i in range(min(2, len(r.pages))))
    except Exception:
        return set()
    return years_in_text(text)


def years_in_text(text: str) -> set[str]:
    return set(_DOC_YEAR.findall(re.sub(r"\s", "", text)))


def _unzip_pdfs(path: Path) -> None:
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                raw_name = info.filename
                if not (info.flag_bits & 0x800):
                    try:
                        raw_name = raw_name.encode("cp437").decode("cp949")
                    except (UnicodeEncodeError, UnicodeDecodeError):
                        pass
                base = Path(raw_name).name
                if base.lower().endswith(".pdf") and not _SKIP_NAME.search(base):
                    (path.parent / base).write_bytes(z.read(info))
    except (zipfile.BadZipFile, OSError):
        pass


def write_xlsx(rows: list[dict], path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "게시 확인"
    cols = ["지역", "자치단체", "상태", "어디서", "처음 본 날", "받은 파일", "근거", "링크", "확인한 주소"]
    ws.append(cols)
    for c in ws[1]:
        c.font = Font(bold=True)
    order = {"있음": 0, "연도 목록에 있음": 1, "없음": 2, "화면 비어 있음": 3, "접속 실패": 4}
    for r in sorted(rows, key=lambda r: (order.get(r["상태"], 9), r["지역"], r["자치단체"])):
        ws.append([r.get(c, "") for c in cols])
        if r["상태"] == "있음":
            for c in ws[ws.max_row]:
                c.fill = PatternFill("solid", fgColor="E2EFDA")
    for col, w in zip("ABCDEFGHI", (6, 14, 12, 12, 11, 40, 60, 70, 60)):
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
    ap.add_argument("--no-download", action="store_true")
    ap.add_argument("--save-html", action="store_true", help="찾지 못한 곳의 화면을 '_못찾은화면' 폴더에 저장")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    global SAVE_HTML
    SAVE_HTML = out / "_못찾은화면" if a.save_html else None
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
    if not a.no_download:
        done_path = out / "_받은파일_기록.json"
        try:
            done = json.loads(done_path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            done = {}
        by_name = {b.get("자치단체명", ""): b for b in boards}
        got_total = 0
        for r in rows:
            if r["상태"] != "있음":
                continue
            got = download_site(by_name[r["자치단체"]], r, a.year, out / "받은 예산서", done)
            folder = out / "받은 예산서" / board_dir(by_name[r["자치단체"]], a.year)
            have = sorted(p.name for p in folder.iterdir()) if folder.exists() else []  # 예전에 받은 것까지
            r["받은 파일"] = "\n".join(have) + ("\n[못 받음] " + "\n[못 받음] ".join(r["_bad"]) if r.get("_bad") else "")
            if not have and not r.get("_bad"):
                r["받은 파일"] = "[첨부 링크 못 찾음]"
            got_total += len(got)
            if got:
                print(f"  {r['자치단체']} — {len(got)}개 받음")
            done_path.write_text(json.dumps(done, ensure_ascii=False, indent=1), "utf-8")
        print(f"새로 받은 파일 {got_total}개 → {out / '받은 예산서'}")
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
