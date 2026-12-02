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
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import budget_watch as bw  # noqa: E402

SITE_SECONDS = 240          # 한 곳에 쓰는 최대 시간
CLICK_TRIES = 120           # 한 화면에서 눌러 보는 최대 개수
_EXT = re.compile(r"\.(pdf|hwp|hwpx|zip|xlsx?)(?:$|[?#\s&])", re.I)
_DOWNWORD = re.compile(r"다운|내려받|download|첨부|파일|원문|바로보기|보기", re.I)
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
    out.push({idx: i, text: (e.innerText || e.value || '').trim().slice(0, 200), attrs: attrs.join(' ').slice(0, 600),
              href: e.getAttribute('href') || '', visible: r.width > 0 && r.height > 0, tag: e.tagName});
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
    page.locator(f'[data-bc-idx="{idx}"]').first.click(timeout=timeout, force=True)


def _settle(page, ms: int = 6000) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=ms)
    except Exception:  # noqa: BLE001
        pass


def choose_year(page, year: str) -> bool:
    """연도 select·연도 탭을 {연도}로 — 고르면 True. 구분 select는 '본예산(안)'·'본예산'을 먼저."""
    picked = False
    try:
        selects = page.locator("select")
        for i in range(min(selects.count(), 8)):
            sel = selects.nth(i)
            opts = sel.evaluate("s => Array.from(s.options).map(o => [o.value, (o.text||'').trim()])")
            hit = [v for v, t in opts if re.fullmatch(rf"\s*{year}\s*(년도|년)?\s*", t or "") or v.strip() == year]
            if hit:
                sel.select_option(value=hit[0])
                picked = True
                _settle(page, 3000)
        for i in range(min(selects.count(), 8)):  # 연도를 고르면 바뀌는 구분 select
            sel = selects.nth(i)
            opts = sel.evaluate("s => Array.from(s.options).map(o => [o.value, (o.text||'').trim()])")
            best = [v for v, t in opts if re.search(r"본\s*예산\s*\(?안\)?|당초\s*예산\s*\(?안\)?|예산\s*\(안\)", t)] or \
                   [v for v, t in opts if re.search(r"본\s*예산|당초\s*예산", t) and "추경" not in t]
            if best and picked:
                sel.select_option(value=best[0])
    except Exception:  # noqa: BLE001
        pass
    if picked:
        for e in _elements(page):
            if e["visible"] and _SEARCH_BTN.match(re.sub(r"\s+", "", e["text"] or "")):
                try:
                    _click(page, e["idx"])
                    _settle(page)
                    break
                except Exception:  # noqa: BLE001
                    continue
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
    """누를 것: {연도}+예산이 든 글·링크, 그리고 연도를 고른 화면이면 파일 모양 링크. 추경·성인지 등·다른 해 파일은 뺌."""
    yr = _year_re(year)
    out = []
    for e in els:
        blob = f"{e['text']} {e['attrs']}"
        if not blob.strip():
            continue
        if bw._SKIP_NAME.search(blob) or bw.skip_part(blob):
            continue
        years = set(re.findall(r"(?<!\d)20[1-3]\d(?!\d)", blob))
        if years and year not in years:
            continue
        yearish = bool(yr.search(blob)) and "예산" in blob
        fileish = bool(_EXT.search(blob)) or bool(re.search(r"file[_-]?n(?:a)?m", e["attrs"], re.I)) \
            or (bool(_DOWNWORD.search(e["text"] or "")) and len(e["text"] or "") <= 12)
        if yearish or (year_picked and fileish):
            e = dict(e, kind="file" if fileish else "post")
            out.append(e)
    out.sort(key=lambda e: (e["kind"] != "file", "안" not in e["text"]))
    return out[:CLICK_TRIES]


def draft_menus(els: list[dict]) -> list[str]:
    out = []
    for e in els:
        t = (e["text"] or "").strip()
        if t and len(t) <= 15 and bw._DRAFT_MENU.search(t) and not re.search(r"\d{4}", t) and e["href"].startswith(("http", "/")):
            out.append(e["href"])
    return out[:3]


# ---- 한 곳 처리 --------------------------------------------------------------------------------------

def _save(download, folder: Path, year: str, got: list[str], bad: list[str]) -> None:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", download.suggested_filename or "첨부")[:150]
    tmp = download.path()
    raw = Path(tmp).read_bytes() if tmp else b""
    if bw._SKIP_NAME.search(name) or bw.skip_part(name):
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


def _try_items(ctx, page, items: list[dict], folder: Path, year: str, got, bad, posts: list[str],
               deadline: float, download: bool, reopen) -> None:
    for e in items:
        if time.time() > deadline:
            return
        if not download:
            return
        before = page.url
        try:
            with page.expect_download(timeout=8000) as dl:
                _click(page, e["idx"])
            _save(dl.value, folder, year, got, bad)
            continue
        except Exception:  # noqa: BLE001 — 받아지지 않음: 게시글로 넘어갔는지 봄
            pass
        if len(ctx.pages) > 1:  # 새 창
            for p in ctx.pages[1:]:
                if p.url and p.url not in posts and p.url.startswith("http"):
                    posts.append(p.url)
                try:
                    p.close()
                except Exception:  # noqa: BLE001
                    pass
        if page.url != before:
            if page.url not in posts:
                posts.append(page.url)
            reopen()


def crawl_site(board: dict, year: str, out: str, download: bool = True) -> dict:
    from playwright.sync_api import sync_playwright
    row = {"지역": board.get("지역명", ""), "자치단체": board.get("자치단체명", ""), "상태": "", "어디서": "",
           "근거": "", "링크": "", "확인한 주소": "", "받은 파일": ""}
    folder = Path(out) / "받은 예산서" / bw.board_dir(board, year)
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
            for u in starts + bw.urls_for(url0, year)[:1] + [url0]:
                if time.time() > deadline:
                    break
                where = "예산안 메뉴" if u in starts else "예산서 게시판"

                def reopen(u=u):
                    try:
                        page.goto(u, wait_until="domcontentloaded", timeout=30000)
                        _settle(page)
                        choose_year(page, year)
                    except Exception:  # noqa: BLE001
                        pass

                try:
                    page.goto(u, wait_until="domcontentloaded", timeout=30000)
                    _settle(page)
                except Exception:  # noqa: BLE001
                    continue
                picked = choose_year(page, year)
                els = _elements(page)
                plain = page.inner_text("body")[:200000] if page.locator("body").count() else ""
                seen_year = bool(re.search(rf"(?<![\d\-~∼]){year}(?!\d)\s*(?:년도|년)?[^0-9]{{0,12}}?예산", plain))
                items = candidates(els, year, picked or seen_year)
                if not items and not seen_year:
                    continue
                row.update({"상태": "있음", "어디서": where + (" · 연도 고름" if picked else ""), "확인한 주소": page.url,
                            "근거": "; ".join((e["text"] or e["attrs"])[:60] for e in items[:3])})
                posts: list[str] = []
                files = [e for e in items if e["kind"] == "file"]
                post_items = [e for e in items if e["kind"] == "post"]
                _try_items(ctx, page, files + post_items, folder, year, got, bad, posts, deadline, download, reopen)
                for pu in posts[:10]:  # 게시글 — 그 안의 첨부
                    if time.time() > deadline or not download:
                        break
                    try:
                        page.goto(pu, wait_until="domcontentloaded", timeout=30000)
                        _settle(page)
                    except Exception:  # noqa: BLE001
                        continue
                    att = [e for e in candidates(_elements(page), year, True) if e["kind"] == "file"]
                    _try_items(ctx, page, att, folder, year, got, bad, [], deadline, download,
                               lambda pu=pu: page.goto(pu, wait_until="domcontentloaded", timeout=30000))
                if got or not download:
                    break
            if not row["상태"]:
                row["상태"] = "없음"
        finally:
            browser.close()
    have = sorted(x.name for x in folder.iterdir()) if folder.exists() else []
    row["받은 파일"] = "\n".join(have) + ("\n[못 받음] " + "\n[못 받음] ".join(bad) if bad else "")
    if row["상태"] == "있음" and download and not have and not bad:
        row["받은 파일"] = "[받기 실패 — 눌러도 파일이 안 나옴]"
    return row


def _run(board: dict, year: str, out: str, download: bool) -> dict:
    try:
        return crawl_site(board, year, out, download)
    except Exception as e:  # noqa: BLE001
        return {"지역": board.get("지역명", ""), "자치단체": board.get("자치단체명", ""), "상태": "오류",
                "근거": f"{type(e).__name__}: {e}"[:200], "받은 파일": "", "링크": "", "확인한 주소": board.get("URL", ""), "어디서": ""}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default="output")
    ap.add_argument("--year", default=str(date.today().year + 1))
    ap.add_argument("--only", default="")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--no-download", action="store_true")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    boards = [b for b in bw.load_boards() if not a.only or a.only in b.get("지역명", "") + b.get("자치단체명", "")]
    print(f"게시판 {len(boards)}곳 — {a.year}년도 예산(안) 브라우저로 확인·받기 (동시에 {a.workers}곳)")
    rows = []
    with ProcessPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(_run, b, a.year, str(out), not a.no_download): b for b in boards}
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
    try:
        bw.write_xlsx(rows, path)
    except PermissionError:
        path = path.with_name(path.stem + time.strftime("_%H%M%S") + path.suffix)
        bw.write_xlsx(rows, path)
    cnt = {s: sum(1 for r in rows if r["상태"] == s) for s in ("있음", "없음", "접속 실패", "오류")}
    nfile = sum(1 for r in rows if r["상태"] == "있음" and r.get("받은 파일") and not r["받은 파일"].startswith("["))
    print("완료 — " + " · ".join(f"{k} {v}" for k, v in cnt.items()) + f" · 파일 받은 곳 {nfile} → {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
