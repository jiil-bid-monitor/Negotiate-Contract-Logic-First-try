"""지자체 예산서 게시판에서 다음 해(2027) 예산안·예산서를 실제 브라우저로 찾아 받음 (2026-12-02, 범용판).

사이트마다 구조를 맞추지 않음(12/02 사용자 — 한 건씩 맞추는 건 의미 없음). 브라우저(Chromium)로 사람처럼:
  1. 게시판 화면을 열고, '예산안 공개' 같은 예산안 메뉴가 있으면 그쪽부터
  2. 연도 고르기(select)·연도 탭이 있으면 {연도}를 고르고 '본예산(안)'을 고른 뒤 검색·조회 버튼
  3. 화면에서 {연도}+예산 글·링크, 그리고 연도를 고른 화면이면 파일 모양 링크(pdf·hwp·zip, 파일 이름 속성, 다운로드 버튼)를 모아
  4. 하나씩 눌러 내려받기 — 받아지면 저장, 게시글로 넘어가면 그 글의 첨부를 눌러 받음
  → '받은 예산서/{번호}_{지역} {자치단체}_{연도}년/'(budget_watch.py와 같은 폴더), 결과 '예산서_{연도}_자동수집.xlsx'.

서버 PC 준비(한 번): py -m pip install playwright && py -m playwright install chromium
실행: py scripts\\budget_crawl.py "저장 폴더" [--year 2027] [--only 강원] [--workers 4] [--no-download]
--year 2026 --no-download 로 돌리면 이미 올라온 2026을 몇 곳에서 찾는지(놓치는 비율)를 잴 수 있음.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import budget_watch as bw  # noqa: E402

SITE_SECONDS = 600          # 한 곳에 쓰는 최대 시간(12/02 — 4분이면 울산본청이 과별 파일 1개만 받고 끝났음)
STABLE_SECONDS = 12         # 화면이 다 뜰 때까지 더 기다리는 최대 시간(_settle)
STABLE_POLL_MS = 700
CLICK_TRIES = 120           # 한 화면에서 눌러 보는 최대 개수
_EXT = re.compile(r"\.(pdf|hwp|hwpx|zip|xlsx?)(?![a-z0-9])", re.I)  # '….pdf(2 MB)'도(12/02 고양)
_DOWNWORD = re.compile(r"다운|내려받|download|첨부|원문|바로보기", re.I)
# 머리·바닥·메뉴의 흔한 링크(12/02 — '나의 민원보기'·'뷰어 다운로드'·'국가상징 알아보기'를 눌러 보느라 시간을 다 썼음)
_JUNK = re.compile(r"뷰어|민원|모아보기|국가상징|누리집|메뉴|전화번호|사이트맵|로그인|회원|개인정보|저작권|공유|인쇄|글자|만족도|오류신고|원문정보|신고|제안", re.I)
_SEARCH_BTN = re.compile(r"^(검색|조회|확인|보기|이동|go)$", re.I)


def _year_re(year: str) -> re.Pattern:
    return re.compile(rf"(?<![\d\-~∼]){year}(?!\d)")


def _chromium():
    exe = os.environ.get("PW_CHROMIUM") or ("/opt/pw-browsers/chromium" if Path("/opt/pw-browsers/chromium").exists() else None)
    return {"executable_path": exe} if exe else {}


# ---- 화면에서 할 일 ----------------------------------------------------------------------------------

_JS_ELEMENTS = r"""
() => {
  const out = [];
  const els = document.querySelectorAll('a, button, input[type=button], input[type=submit], [onclick], li[role=tab], span[onclick]');
  let i = 0;
  for (const e of els) {
    const r = e.getBoundingClientRect();
    const attrs = [];
    for (const a of e.attributes) { if (/^(href|title|onclick|filename|filenm|file_name|data-[\w-]*|value|download)$/i.test(a.name)) attrs.push(a.value); }
    e.setAttribute('data-bc-idx', String(i));
    const lab = [];
    for (const a of e.attributes) { if (/^(title|filename|filenm|file_name|download|aria-label)$/i.test(a.name)) lab.push(a.value); }
    for (const im of e.querySelectorAll('img')) { if (im.alt) lab.push(im.alt); }
    const nav = !!e.closest('header, nav, footer, [id*=header i], [id*=footer i], [id*=gnb i], [class*=gnb i], [id*=lnb i], [class*=lnb i], [class*=quick i], [id*=quick i], [class*=util i], [id*=util i], [class*=sitemap i], [class*=skip i], [id*=skip i]');
    out.push({idx: i, text: (e.innerText || e.value || '').trim().slice(0, 200), attrs: attrs.join(' ').slice(0, 600),
              href: e.getAttribute('href') || '', visible: r.width > 0 && r.height > 0, tag: e.tagName, nav: nav,
              label: lab.join(' ').slice(0, 300)});
    i++;
  }
  return out;
}
"""


def _elements(page) -> list[dict]:
    try:
        return page.evaluate(_JS_ELEMENTS)
    except Exception:  # noqa: BLE001
        return []


def _click(page, idx: int, timeout: int = 6000) -> None:
    """누르기 — 안 보이는 링크라 막히면 화면 스크립트로 바로 누름(12/02 과천 fn_egov_downFile 링크)."""
    loc = page.locator(f'[data-bc-idx="{idx}"]').first
    try:
        loc.click(timeout=3000, force=True)
    except Exception:  # noqa: BLE001
        loc.evaluate("e => e.click()", timeout=timeout)


def _settle(page, ms: int = 6000) -> None:
    """화면이 다 뜰 때까지 — 통신이 잠잠해진 뒤에도 글·링크 수가 두 번 연속 같을 때까지 더 기다림(최대 12초).
    12/03 진단: 당진(연도를 고른 뒤 파일 목록이 늦게 뜸)·울산 중구(화면이 빈 채로 링크를 읽음)·울산 동구(머리만 받은 채)
    모두 링크를 너무 일찍 읽어(진단 기록의 화면 원문엔 링크가 있는데 그 직전에 읽은 링크엔 없었음) '없음'·'받기 실패'였음."""
    try:
        page.wait_for_load_state("networkidle", timeout=ms)
    except Exception:  # noqa: BLE001
        pass
    last, same, end = None, 0, time.time() + STABLE_SECONDS
    while time.time() < end:
        try:
            page.wait_for_load_state("load", timeout=3000)
            now = page.evaluate("() => [document.readyState, (document.body ? document.body.innerText.length : 0),"
                                " document.querySelectorAll('a, button, [onclick]').length].join('|')")
        except Exception:  # noqa: BLE001
            now = None
        if now is not None and now == last and now.startswith("complete"):
            same += 1
            if same >= 3:  # 2초 넘게 그대로
                return
        else:
            same = 0
        last = now
        page.wait_for_timeout(STABLE_POLL_MS)


def _year_option(opts: list, year: str):
    """연도 select에서 고를 항목 — 글이 '2027'·'2027년'이거나, '2027년도 당초예산(안)'처럼 그 해로 시작(추경 아님, 본예산·당초 먼저)."""
    exact = [v for v, t in opts if re.fullmatch(rf"\s*{year}\s*(년도|년)?\s*", t or "") or (v or "").strip() == year]
    if exact:
        return exact[0]
    lead = [(v, t) for v, t in opts if re.match(rf"\s*{year}(?!\d)", t or "") and "추경" not in t and "추가경정" not in t]
    lead.sort(key=lambda x: not re.search(r"당초|본\s*예산|\(안\)", x[1]))
    return lead[0][0] if lead else None


def _fingerprint(page) -> str:
    """화면 내용 표시 — 목록 상자(select) 글은 빼고(연도를 고르면 구분 목록 글만 바뀌는 곳을 '화면 바뀜'으로 봤음, 12/02 대구)."""
    try:
        n = page.evaluate("() => { const c = document.body.cloneNode(true); c.querySelectorAll('select, option, script, style').forEach(x => x.remove()); return c.innerText.length; }")
        return f"{page.url}|{n}"
    except Exception:  # noqa: BLE001
        return page.url


def choose_year(page, year: str) -> bool:
    """연도 select·연도 탭을 {연도}로 — 고르면 True. 구분 select는 '본예산(안)'·'본예산'을 먼저.
    고른 뒤 화면이 그대로면: 검색·조회 버튼 → 없으면 select가 든 양식 제출 → 항목 값이 주소면 그 주소로(12/02 울산본청·울산 북구)."""
    picked = False
    sel_idx = -1
    url_value = ""
    before = _fingerprint(page)
    try:
        selects = page.locator("select")
        for i in range(min(selects.count(), 10)):
            sel = selects.nth(i)
            opts = sel.evaluate("s => Array.from(s.options).map(o => [o.value, (o.text||'').trim()])")
            v = _year_option(opts, year)
            if v is not None:
                sel.select_option(value=v)
                picked, sel_idx = True, i
                if re.match(r"^(https?:)?/|^\.\.?/|\.(do|jsp|html?|asp|php)\b", v or ""):
                    url_value = v
                _settle(page, 3000)
                break
        for i in range(min(selects.count(), 10)):  # 연도를 고르면 바뀌는 구분 select
            if i == sel_idx:
                continue
            sel = selects.nth(i)
            opts = sel.evaluate("s => Array.from(s.options).map(o => [o.value, (o.text||'').trim()])")
            best = [v for v, t in opts if re.search(r"본\s*예산\s*\(?안\)?|당초\s*예산\s*\(?안\)?|예산\s*\(안\)", t)] or \
                   [v for v, t in opts if re.search(r"본\s*예산|당초\s*예산", t) and "추경" not in t]
            if best and picked:
                sel.select_option(value=best[0])
    except Exception:  # noqa: BLE001
        pass
    if picked:
        if _fingerprint(page) != before:
            return True
        for e in _elements(page):  # 사람처럼 검색·조회 버튼부터
            if e["visible"] and _SEARCH_BTN.match(re.sub(r"\s+", "", e["text"] or "")):
                try:
                    _click(page, e["idx"])
                    _settle(page)
                    break
                except Exception:  # noqa: BLE001
                    continue
        if _fingerprint(page) == before and sel_idx >= 0:  # 검색 버튼이 없거나 그림 버튼 — select가 든 양식을 제출
            try:
                page.locator("select").nth(sel_idx).evaluate(
                    "s => { const f = s.form; if (f) { if (f.requestSubmit) f.requestSubmit(); else f.submit(); } }")
                _settle(page)
            except Exception:  # noqa: BLE001
                pass
        if _fingerprint(page) == before and url_value:  # 항목 값이 주소인 연도 목록(고르면 그 주소로 가는 방식)
            try:
                page.goto(urllib.parse.urljoin(page.url, url_value), wait_until="domcontentloaded", timeout=30000)
                _settle(page)
            except Exception:  # noqa: BLE001
                pass
        return True
    for e in _elements(page):  # 연도 탭('2027' 또는 '2027년' 한 낱말)
        if e["visible"] and re.fullmatch(rf"{year}\s*(년도|년)?", (e["text"] or "").strip()):
            try:
                _click(page, e["idx"])
                _settle(page)
                return True
            except Exception:  # noqa: BLE001
                continue
    return False


def candidates(els: list[dict], year: str, year_picked: bool) -> list[dict]:
    """누를 것: 글·설명(title·파일 이름·그림 설명)에 {연도}+예산이 든 것, 그리고 연도를 고른 화면이면 파일 모양 링크.
    추경·성인지 등·총칙·총괄표·세입·다른 해 파일은 뺌. 연도는 글·설명에서만 봄(주소 속 숫자로 잘못 고르지 않게 — 12/02 동래)."""
    yr = _year_re(year)
    out = []
    for e in els:
        text, label, href = e["text"] or "", e.get("label", ""), e.get("href", "") or ""
        blob = f"{text} {e['attrs']}"
        shown = f"{text} {label}"
        if not blob.strip() or e.get("nav") or _JUNK.search(text):
            continue
        if re.search(r"점자|\.brf\b|'brf'", f"{shown} {href} {e['attrs']}", re.I):  # 점자 내려받기(12/03 서울 중구 예산현황.brf)
            continue
        if bw.skip_name(shown) or bw.skip_part(shown):
            continue
        years = set(re.findall(r"(?<!\d)20[1-3]\d(?!\d)", f"{shown} {href}"))
        if years and year not in years:
            continue
        yearish = bool(yr.search(shown)) and "예산" in shown
        fileish = bool(_EXT.search(f"{shown} {href}")) or bool(re.search(r"file[_-]?n(?:a)?m", e["attrs"], re.I)) \
            or (bool(_DOWNWORD.search(text)) and len(text) <= 12) or bool(_DOWNWORD.search(label)) \
            or (bool(re.search(r"down|file|atch|attach", href, re.I)) and not re.search(r"list|view", href, re.I))  # 12/02 울산 남구 FileDown.do
        if yearish or (year_picked and fileish):
            out.append(dict(e, kind="file" if fileish else "post"))
    out.sort(key=lambda e: (e["kind"] != "file", "안" not in e["text"]))
    return out[:CLICK_TRIES]


_JS_OPTION_FILES = r"""
() => {
  const out = [];
  for (const s of document.querySelectorAll('select')) {
    const head = [s.title || '', s.getAttribute('aria-label') || '', (s.labels && s.labels[0] ? s.labels[0].innerText : ''),
                  (s.options[0] ? s.options[0].text : '')].join(' ').trim();
    for (const o of s.options) {
      const v = (o.value || '').trim();
      if (/down|file|atch|attach|\.(pdf|hwp|hwpx|zip)(?![a-z0-9])/i.test(v) && !/list|view/i.test(v)) out.push([head, (o.text || '').trim(), v]);
    }
  }
  return out;
}
"""


def option_files(page, year: str) -> list[tuple[str, str]]:
    """목록 상자 항목 값이 파일 주소인 것(12/02 울산 남구 — '─세출예산사업명세서─' 상자에 실국별 파일). (이름, 주소)
    세입·총칙·총괄 상자는 뺌, 다른 해 이름도 뺌."""
    try:
        rows = page.evaluate(_JS_OPTION_FILES)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for head, text, val in rows:
        name = f"{re.sub(r'[─━-]+', '', head).strip()}_{text}".strip("_")
        if bw.skip_name(name) or bw.skip_part(name):
            continue
        years = set(re.findall(r"(?<!\d)20[1-3]\d(?!\d)", name))
        if years and year not in years:
            continue
        out.append((name, urllib.parse.urljoin(page.url, val)))
    return out[:CLICK_TRIES]


# 홈페이지에서 시작하는 곳(교육청·중앙부처 — 예산 게시판 주소를 모름): 이름이 예산 메뉴인 링크를 두 단계까지 따라감
# 홈페이지에서 시작하는 곳(교육청·중앙부처 — 예산 게시판 주소를 모름): 예산·특별회계·재정·사업설명 메뉴를 두 단계까지 따라감.
# 이름을 하나하나 맞추지 않고 낱말로(12/03 진단 — '교육비특별회계자료실'·'교육청예산'·'예산 및 기금운용계획'·'재정정보(세부사업 설명자료)'를 놓쳤음)
_BUDGET_MENU = re.compile(r"예산|특별회계|재정|사업\s*설명")
_BUDGET_MENU_SKIP = re.compile(
    r"낭비|신고|참여|절감|제안|용어|사전|학교|업무\s*추진비|집행|계약|원가|성과|법령|지침|기준|공제회|감시|클린|대시보드|그래프|한눈에|알리미"
    r"|분석|심사|중기|운[용영]\s*(?:상황|현황)|세입\s*예산|결산$|토론|학교|위원|교육$|확충|환수|부정|청구|인재|성인지|추경|이전용|이월|계속비"
    r"|목재|평가|(?<!자료)(?:과|관|실|국|팀|부|청|원|처)$|\+|'")


def budget_menus(els: list[dict], base: str) -> list[str]:
    host = urllib.parse.urlparse(base).netloc.removeprefix("www.")
    out = []
    for e in els:
        t = re.sub(r"\s+", " ", (e["text"] or "")).strip()
        h = (e.get("href") or "").strip()
        if not t or len(t) > 25 or re.search(r"\d{4}", t) or not _BUDGET_MENU.search(t) or _BUDGET_MENU_SKIP.search(t):
            continue
        if not h or h.lower().startswith(("javascript", "#", "mailto")):
            continue
        u = urllib.parse.urljoin(base, h)
        if host in urllib.parse.urlparse(u).netloc and u not in out:
            out.append(u)
    return out[:8]


def draft_menus(els: list[dict]) -> list[str]:
    out = []
    for e in els:
        t = (e["text"] or "").strip()
        if t and len(t) <= 15 and bw._DRAFT_MENU.search(t) and not re.search(r"\d{4}", t) and e["href"].startswith(("http", "/")):
            out.append(e["href"])
    return out[:3]


# ---- 한 곳 처리 --------------------------------------------------------------------------------------

def _save(download, folder: Path, year: str, got: list[str], bad: list[str]) -> None:
    tmp = download.path()
    _save_bytes(download.suggested_filename or "첨부", Path(tmp).read_bytes() if tmp else b"", folder, year, got, bad)


def _fetch_file(ctx, url: str, folder: Path, year: str, got, bad, hint: str = "") -> bool:
    """새 창·같은 창에 PDF가 바로 열린 경우(12/02 과천·보성) — 그 주소를 브라우저 쿠키 그대로 받아 저장."""
    try:
        r = ctx.request.get(url, timeout=300000)
    except Exception:  # noqa: BLE001
        return False
    ct = (r.headers.get("content-type") or "").lower()
    if "html" in ct or not r.ok:
        return False
    body = r.body()
    name = bw._fname(_Hdr(r.headers), url, 1)
    if name.startswith("첨부"):  # 이름을 안 주는 곳 — 누른 글('1. 세출예산사업명세서(2027년 본예산안).pdf [4.1 MByte]')로
        h = re.sub(r"\s*\[[^\]]*\]\s*$", "", hint or "").strip()
        ext = Path(name).suffix or (".pdf" if "pdf" in ct else "")
        if h:
            name = h if Path(h).suffix.lower() == ext.lower() and ext else h + ext
        elif not Path(name).suffix and ext:
            name += ext
    _save_bytes(name, body, folder, year, got, bad)
    return True


class _Hdr(dict):
    def __init__(self, h):
        super().__init__({k.lower(): v for k, v in h.items()})

    def get(self, k, d=None):  # noqa: D401
        return super().get(k.lower(), d)

    def get_content_type(self):
        return (self.get("content-type") or "").split(";")[0].strip().lower()


def _save_bytes(name: str, raw: bytes, folder: Path, year: str, got: list[str], bad: list[str]) -> None:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name or "첨부")[:150]
    if bw.skip_name(name) or bw.skip_part(name):
        return
    years = set(re.findall(r"(?<!\d)20[1-3]\d(?!\d)", name))
    if years and year not in years:
        return
    if not bw._looks_ok(raw, name):
        if name.lower().endswith(".pdf") and b"%PDF" in raw[:1024] and len(raw) > 1_000_000:
            name = name[:-4] + "_끝표시없음.pdf"
        else:
            bad.append(f"{name} ({len(raw):,}바이트, 파일 모양 아님)")
            return
    if name.lower().endswith(".pdf") or raw[:5] == b"%PDF-":
        doc = bw.doc_years(raw)  # 이름에 연도 없는 '08.pdf'도 첫 쪽에 적힌 해로(12/03 보성 2026 본예산)
        if doc and year not in doc:
            bad.append(f"{name} (다른 연도 {', '.join(sorted(doc))})")
            return
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if path.exists() and path.stat().st_size == len(raw):
        return
    k = 2
    while path.exists():
        path = folder / f"{Path(name).stem}_{k}{Path(name).suffix}"
        k += 1
    path.write_bytes(raw)
    if path.suffix.lower() == ".zip":
        bw._unzip_pdfs(path)
    got.append(path.name)


def _dbg(dbg: Path | None, line: str, page=None, tag: str = "") -> None:
    """--debug: 사이트마다 '_진단/{폴더}/' 에 기록·화면 원문·화면 사진(실패 원인을 사이트별 맞춤 없이 찾으려고)."""
    if not dbg:
        return
    dbg.mkdir(parents=True, exist_ok=True)
    with open(dbg / "기록.txt", "a", encoding="utf-8") as f:
        f.write(line + "\n")
    if page is not None and tag:
        try:
            (dbg / f"{tag}.html").write_text(page.content(), "utf-8")
            page.screenshot(path=str(dbg / f"{tag}.png"), full_page=True)
        except Exception:  # noqa: BLE001
            pass


def _try_items(ctx, page, items: list[dict], folder: Path, year: str, got, bad, posts: list[str],
               deadline: float, download: bool, reopen, dbg: Path | None = None) -> None:
    for e in items:
        n_before = len(got)
        if time.time() > deadline:
            return
        if not download:
            return
        before = page.url
        label = f"{(e['text'] or '')[:50]!r} {e['attrs'][:80]!r}"
        try:
            with page.expect_download(timeout=6000) as dl:
                _click(page, e["idx"])
            _save(dl.value, folder, year, got, bad)
            _dbg(dbg, f"  눌러 받음 {label} → {dl.value.suggested_filename}")
            continue
        except Exception as err:  # noqa: BLE001 — 받아지지 않음: 새 창·같은 창에 파일이 열렸는지, 게시글로 넘어갔는지 봄
            why = f"{type(err).__name__}: {str(err).splitlines()[0][:80] if str(err) else ''}"
        if len(ctx.pages) > 1:  # 새 창
            for p in ctx.pages[1:]:
                try:
                    p.wait_for_load_state("domcontentloaded", timeout=8000)
                except Exception:  # noqa: BLE001
                    pass
                u = p.url or ""
                if u.startswith("http"):
                    if not _fetch_if_file(ctx, u, folder, year, got, bad, e["text"]) and u not in posts:
                        posts.append(u)
                try:
                    p.close()
                except Exception:  # noqa: BLE001
                    pass
        moved = page.url != before
        if moved:
            u = page.url
            if not _fetch_if_file(ctx, u, folder, year, got, bad, e["text"]) and u not in posts:
                posts.append(u)
        _dbg(dbg, f"  눌렀음 {label} → 내려받기 없음({why}), 새 창 {len(ctx.pages) - 1}, 화면 이동 {page.url if moved else '없음'}, 받은 파일 +{len(got) - n_before}")
        if moved:
            reopen()


def _fetch_if_file(ctx, url: str, folder: Path, year: str, got, bad, hint: str = "") -> bool:
    """열린 주소가 파일(pdf 등)이면 받음 — 확장자가 없어도 응답이 html이 아니면(HEAD를 안 받는 곳이 있어 바로 GET)."""
    return _fetch_file(ctx, url, folder, year, got, bad, hint)


def crawl_site(board: dict, year: str, out: str, download: bool = True, debug: bool = False) -> dict:
    from playwright.sync_api import sync_playwright
    row = {"지역": board.get("지역명", ""), "자치단체": board.get("자치단체명", ""), "상태": "", "어디서": "",
           "근거": "", "링크": "", "확인한 주소": "", "받은 파일": ""}
    folder = Path(out) / "받은 예산서" / bw.board_dir(board, year)
    dbg = Path(out) / "_진단" / bw.board_dir(board, year) if debug else None
    if dbg and (dbg / "기록.txt").exists():
        (dbg / "기록.txt").unlink()
    got: list[str] = []
    bad: list[str] = []
    deadline = time.time() + SITE_SECONDS
    url0 = board.get("URL", "")
    with sync_playwright() as p:
        browser = p.chromium.launch(**_chromium())
        ctx = browser.new_context(ignore_https_errors=True, accept_downloads=True, locale="ko-KR")
        page = ctx.new_page()
        page.set_default_timeout(20000)
        try:
            try:
                page.goto(url0, wait_until="domcontentloaded", timeout=30000)
            except Exception as e:  # noqa: BLE001
                row.update({"상태": "접속 실패", "근거": f"{type(e).__name__}: {e}"[:150]})
                return row
            _settle(page)
            starts = draft_menus(_elements(page))
            starts = [s if s.startswith("http") else page.url.split("/", 3)[0] + "//" + page.url.split("/")[2] + s for s in starts]
            if board.get("시작") == "홈":  # 예산 게시판 주소를 모르는 곳 — 홈페이지의 예산 메뉴를 두 단계까지
                menus = budget_menus(_elements(page), page.url)
                for m1 in list(menus)[:6]:
                    if time.time() > deadline:
                        break
                    try:
                        page.goto(m1, wait_until="domcontentloaded", timeout=30000)
                        _settle(page)
                        menus += [m for m in budget_menus(_elements(page), page.url) if m not in menus]
                    except Exception:  # noqa: BLE001
                        continue
                _dbg(dbg, f"[예산 메뉴] {len(menus)}개: " + " | ".join(menus[:10]))
                starts = [m for m in menus[:14] if m not in starts] + starts
            home = board.get("시작") == "홈"  # 홈페이지 첫 화면은 게시판이 아님 — 뉴스의 '2027… 예산'으로 '있음'이 됐음(12/03 교육부·농식품부)
            for u in starts + ([] if home else bw.urls_for(url0, year)[:1] + [url0]):
                if time.time() > deadline:
                    break
                where = "예산안 메뉴" if u in starts else "예산서 게시판"

                def reopen(u=u):
                    try:
                        page.goto(u, wait_until="domcontentloaded", timeout=30000)
                        _settle(page)
                        choose_year(page, year)
                        _elements(page)  # 다시 연 화면에 누를 표시(data-bc-idx)를 다시 붙임 — 없으면 뒤 클릭이 모두 헛돎(12/02 울산본청 1개만)
                    except Exception:  # noqa: BLE001
                        pass

                try:
                    page.goto(u, wait_until="domcontentloaded", timeout=30000)
                    _settle(page)
                except Exception:  # noqa: BLE001
                    continue
                picked = choose_year(page, year)
                els = _elements(page)
                _dbg(dbg, f"[화면] {where} {u} → {page.url} · 연도 고름 {picked} · 누를 수 있는 것 {len(els)}개", page,
                     "화면" + str((starts + [url0]).index(u) + 1 if u in starts + [url0] else 0))
                plain = page.inner_text("body")[:200000] if page.locator("body").count() else ""
                seen_year = bool(re.search(rf"(?<![\d\-~∼]){year}(?!\d)\s*(?:년도|년)?[^0-9]{{0,12}}?예산", plain))
                items = candidates(els, year, picked or seen_year)
                opt_files = option_files(page, year) if (picked or seen_year) else []
                if not items and not seen_year and not opt_files:
                    continue
                row.update({"상태": "있음", "어디서": where + (" · 연도 고름" if picked else ""), "확인한 주소": page.url,
                            "근거": "; ".join((e["text"] or e["attrs"])[:60] for e in items[:3])})
                posts: list[str] = []
                files = [e for e in items if e["kind"] == "file"]
                post_items = [e for e in items if e["kind"] == "post"]
                _dbg(dbg, f"  후보 파일 {len(files)} · 글 {len(post_items)} · 화면에 '{year}…예산' {seen_year}")
                for name, ou in opt_files:  # 목록 상자 속 파일 — 주소를 브라우저 쿠키 그대로 받음
                    if time.time() > deadline or not download:
                        break
                    ok = _fetch_file(ctx, ou, folder, year, got, bad, name)
                    _dbg(dbg, f"  목록 상자 파일 {name!r} {ou[:90]} → {'받음' if ok else '못 받음'}")
                _try_items(ctx, page, files + post_items, folder, year, got, bad, posts, deadline, download, reopen, dbg)
                for pu in posts[:10]:  # 게시글 — 그 안의 첨부
                    if time.time() > deadline or not download:
                        break
                    try:
                        page.goto(pu, wait_until="domcontentloaded", timeout=30000)
                        _settle(page)
                    except Exception:  # noqa: BLE001
                        continue
                    att = [e for e in candidates(_elements(page), year, True) if e["kind"] == "file"]
                    def reopen_post(pu=pu):
                        try:
                            page.goto(pu, wait_until="domcontentloaded", timeout=30000)
                            _settle(page)
                            _elements(page)
                        except Exception:  # noqa: BLE001
                            pass

                    _dbg(dbg, f"[게시글] {pu} — 첨부 후보 {len(att)}개", page, "글" + str(posts.index(pu) + 1))
                    _try_items(ctx, page, att, folder, year, got, bad, [], deadline, download, reopen_post, dbg)
                if got or not download:
                    break
            if not row["상태"]:
                row["상태"] = "없음"
        finally:
            browser.close()
    have = sorted(x.name for x in folder.iterdir()) if folder.exists() else []
    row["받은 파일"] = "\n".join(have) + ("\n[못 받음] " + "\n[못 받음] ".join(bad) if bad else "")
    if row["상태"] == "있음" and download and not have and bad and all("(다른 연도 " in b for b in bad):
        row["상태"] = "없음"  # 화면엔 예산 파일이 있었지만 모두 다른 해(첫 쪽 연도)
    if board.get("시작") == "홈" and row["상태"] == "있음" and download and not have:
        row["상태"] = "없음"  # 교육청·부처: 2027 글(지침·설문 등)만 있고 예산서 파일은 없음 — '있음'으로 두면 헷갈림(12/03)
        row["받은 파일"] = "[2027 글은 있으나 예산서 파일 없음]" + ("\n[못 받음] " + "\n[못 받음] ".join(bad) if bad else "")
    if row["상태"] == "있음" and download and not have and not bad:
        row["받은 파일"] = "[받기 실패 — 눌러도 파일이 안 나옴]"
    return row


def _run(board: dict, year: str, out: str, download: bool, debug: bool = False) -> dict:
    try:
        return crawl_site(board, year, out, download, debug)
    except Exception as e:  # noqa: BLE001
        return {"지역": board.get("지역명", ""), "자치단체": board.get("자치단체명", ""), "상태": "오류",
                "근거": f"{type(e).__name__}: {e}"[:200], "받은 파일": "", "링크": "", "확인한 주소": board.get("URL", ""), "어디서": ""}


def read_rows(path: Path) -> list[dict]:
    from openpyxl import load_workbook
    try:
        wb = load_workbook(path, read_only=True)
    except Exception:  # noqa: BLE001
        return []
    vals = list(wb.worksheets[0].iter_rows(values_only=True))
    wb.close()
    if not vals:
        return []
    head = [str(h or "") for h in vals[0]]
    return [{h: ("" if v is None else v) for h, v in zip(head, r)} for r in vals[1:]]


def merge_rows(old: list[dict], new: list[dict]) -> list[dict]:
    """예전 표 + 이번에 돌린 곳 — 같은 자치단체는 이번 줄로."""
    fresh = {r.get("자치단체"): r for r in new}
    return [fresh.pop(r.get("자치단체"), r) for r in old] + list(fresh.values())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default="", help="작업 폴더(받은 예산서·진단·결과 표) — --to만 주면 '{to}/_수집 작업'")
    ap.add_argument("--year", default=str(date.today().year + 1))
    ap.add_argument("--only", default="", help="지역·자치단체 이름 일부, 쉼표로 여럿(예: 고양,과천,청주)")
    ap.add_argument("--debug", action="store_true", help="'_진단' 폴더에 화면·클릭 기록")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--no-download", action="store_true")
    ap.add_argument("--to", default="", help="끝나면 바로 예산안 폴더로 — '{to}/시군구청·교육청·중앙부처/기관_연도 예산안'(budget_tidy --collect)")
    ap.add_argument("--boards", default="", help="게시판 목록 CSV(기본: 시·군·구 config/budget_boards.csv, 교육청·부처는 config/budget_boards_agency.csv)")
    a = ap.parse_args(argv)
    out = Path(a.out) if a.out else (Path(a.to) / "_수집 작업" if a.to else Path("output"))
    out.mkdir(parents=True, exist_ok=True)
    keys = [k.strip() for k in a.only.split(",") if k.strip()]
    boards = [b for b in (bw.load_boards(Path(a.boards)) if a.boards else bw.load_boards()) if not keys or any(k in b.get("지역명", "") + b.get("자치단체명", "") for k in keys)]
    print(f"게시판 {len(boards)}곳 — {a.year}년도 예산(안) 브라우저로 확인·받기 (동시에 {a.workers}곳)")
    rows = []
    with ProcessPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(_run, b, a.year, str(out), not a.no_download, a.debug): b for b in boards}
        for i, f in enumerate(as_completed(futs), 1):
            r = f.result()
            rows.append(r)
            files = [x for x in (r.get("받은 파일") or "").split("\n") if x and not x.startswith("[")]
            print(f"[{i}/{len(boards)}] {r['자치단체']} — {r['상태']}" + (f", 파일 {len(files)}개" if files else ""), flush=True)
    log = out / "_자동수집_기록.json"
    try:
        seen = json.loads(log.read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        seen = {}
    today = date.today().isoformat()
    for r in rows:
        if r["상태"] == "있음":
            r["처음 본 날"] = seen.setdefault(f"{a.year}|{r['자치단체']}", today)
    log.write_text(json.dumps(seen, ensure_ascii=False, indent=1), "utf-8")
    path = out / f"예산서_{a.year}_자동수집.xlsx"
    if keys and path.exists():  # 몇 곳만 다시 돌린 것 — 전체 표에서 그곳 줄만 바꿈(12/03 --only가 표를 6줄로 덮어썼음)
        rows = merge_rows(read_rows(path), rows)
    try:
        bw.write_xlsx(rows, path)
    except PermissionError:
        path = path.with_name(path.stem + time.strftime("_%H%M%S") + path.suffix)
        bw.write_xlsx(rows, path)
    cnt = {s: sum(1 for r in rows if r["상태"] == s) for s in ("있음", "없음", "접속 실패", "오류")}
    nfile = sum(1 for r in rows if r["상태"] == "있음" and r.get("받은 파일") and not r["받은 파일"].startswith("["))
    print("완료 — " + " · ".join(f"{k} {v}" for k, v in cnt.items()) + f" · 파일 받은 곳 {nfile} → {path}")
    if a.to:  # 받은 예산안을 바로 '예산안 폴더'로(12/03 사용자 — 수집하면 바로 들어가게)
        import budget_tidy
        print(f"예산안 폴더로 → {a.to}")
        return budget_tidy.collect(out, a.year, a.to)
    return 0


if __name__ == "__main__":
    sys.exit(main())
