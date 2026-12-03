"""열린재정 — 중앙부처 2027 세부사업 목록을 받아 지일 사업 후보를 고름(12/03, 부처 홈페이지 11곳 대신 한 곳에서).

    py scripts/openfiscal_budget.py "저장 폴더" [--year 2027] [--docs] [--bulk]

열린재정 '재정사업별 상세설명자료' 화면이 쓰는 자료 주소(selectSactvSearchList.do — 12/03 진단)로 정부안·국회확정 세부사업 전체
(약 1만 개: 소관·회계·분야·부문·프로그램·단위사업·세부사업·예산액)를 받아 '열린재정_{연도}_세부사업.xlsx':
  시트 '지일 사업 후보' — 세부사업·단위사업 이름에(인건비·기본경비 등 운영비 빼고) config/budget_words.json 낱말(예산서 후보 뽑기와 같은 낱말)
  시트 '전체 세부사업' — 모두
--docs: 지일 후보 사업마다 '세부사업정보' 창을 열어 사업설명자료 원문을 '열린재정_{연도}_사업설명자료/소관_세부사업.확장자'로.
--bulk: 화면의 '일괄다운로드'(그 해·정부안/국회확정 전 부처 사업설명자료 묶음)도 받음 — 오래 걸리고 큼.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import budget_crawl as bc  # noqa: E402
import budget_projects as bp  # noqa: E402

PAGE = "https://www.openfiscaldata.go.kr/op/ko/bs/UOPKOBSA02"
API = "https://www.openfiscaldata.go.kr/op/ko/bs/cls/selectSactvSearchList.do"
KINDS = {"1": "정부안", "2": "국회확정"}
COLS = [("offcNm", "소관"), ("acntNm", "회계"), ("fldNm", "분야"), ("sectNm", "부문"), ("pgmNm", "프로그램"),
        ("actvNm", "단위사업"), ("sayNm", "세부사업")]


def query(year: str, kind: str) -> dict:
    return {"opKoBsClsSerDVO": {"pageIndex": 1, "pageSize": "5000", "totalCnt": "0", "acntYr": year, "bdgCfmtnDivCd": kind,
                                "offcCd": "", "acntCd": "", "fldCd": "", "sectCd": "", "sayNm": "", "chkoffcNm": "Y",
                                "chkacntNm": "Y", "chkfldNm": "Y", "chksectNm": "Y", "chkpgmNm": "Y", "chkactvNm": "Y"}}


def fetch_all(post, year: str, kind: str) -> list[dict]:
    """post(url, body) → JSON. 5000개씩 쪽을 넘기며 모두."""
    body = query(year, kind)
    rows: list[dict] = []
    total = None
    while True:
        res = post(API, body)
        part = res.get("opKoBsClsSerDVOList") or []
        rows += part
        if part and total is None:
            total = int(part[0].get("totalCnt") or 0)
        if not part or len(rows) >= (total or 0):
            return rows
        body["opKoBsClsSerDVO"]["pageIndex"] += 1
        body["opKoBsClsSerDVO"]["totalCnt"] = total


def key(r: dict) -> tuple:
    return tuple(r.get(k) for k in ("offcCd", "acntCd", "pgmCd", "actvCd", "sayCd")) + (r.get("sayNm"),)


def merge(gov: list[dict], cfm: list[dict]) -> list[dict]:
    """정부안·국회확정을 세부사업마다 한 줄로 — 금액 칸 둘(국회확정은 확정 뒤에야 금액이 채워짐 — 12/03엔 0)."""
    out: dict[tuple, dict] = {}
    for kind, rows in (("정부안", gov), ("국회확정", cfm)):
        for r in rows:
            row = out.setdefault(key(r), {lab: r.get(k) or "" for k, lab in COLS})
            row[kind] = r.get("thyCfmtnMediAmt")
            row.setdefault("_raw", r)  # 화면의 세부사업 창(fn_popupDetail)에 넘길 원래 줄 — 정부안 먼저
    return list(out.values())


_ADMIN = re.compile(r"인건비|기본경비|건강보험|연금\s*부담|퇴직|전산\s*운영|운영\s*경비|공공요금")


def pick(rows: list[dict]) -> list[dict]:
    """세부사업·단위사업 이름에 지일 낱말 — 인건비·기본경비 같은 운영비는 뺌(과학관 프로그램 아래 '인건비'가 다 걸렸음)."""
    words, exc = bp.load_words()
    check = bp.load_check()
    out = []
    for r in rows:
        if _ADMIN.search(str(r["세부사업"])):
            continue
        h = bp.hits(" ".join(str(r[c]) for c in ("세부사업", "단위사업")), words, exc)
        if h:
            out.append(dict(r, 낱말=", ".join(h), 확인="직접 확인" if set(h) <= check else ""))
    return out


_DOC_LINK = re.compile(r"다운|내려받|\.hwpx?|\.pdf|\.xlsx?|설명자료|첨부", re.I)


def _safe(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name).strip()[:120]


def download_docs(page, picked: list[dict], folder: Path) -> int:
    """후보 사업마다 화면의 '세부사업정보' 창을 사이트 자기 함수(fn_popupDetail)로 열고 창 안의 내려받기를 누름 — 사업설명자료 원문.
    처음 몇 개는 창 원문을 '_창_원문'에 남김(받기 실패 원인 보기)."""
    folder.mkdir(parents=True, exist_ok=True)
    diag = folder / "_창_원문"
    n = 0
    for i, r in enumerate(picked):
        stem = _safe(f"{r['소관']}_{r['세부사업']}")
        if any(folder.glob(stem + ".*")):
            n += 1
            continue
        try:
            page.evaluate("row => { document.querySelectorAll('#atndDiv').forEach(e => e.remove()); fn_popupDetail(row); }", r["_raw"])
            page.wait_for_selector("#atndDiv", timeout=20000)
            page.wait_for_timeout(1500)
        except Exception as e:  # noqa: BLE001
            print(f"  창 못 엶: {r['세부사업']} — {e}"[:160])
            continue
        if i < 3:
            diag.mkdir(exist_ok=True)
            (diag / f"{stem}.html").write_text(page.locator("#atndDiv").inner_html(), "utf-8")
        links = page.locator("#atndDiv a, #atndDiv button")
        got = False
        for j in range(links.count()):
            el = links.nth(j)
            label = " ".join(filter(None, [el.inner_text(), el.get_attribute("title") or "", el.get_attribute("onclick") or "",
                                           el.get_attribute("href") or ""]))
            if not _DOC_LINK.search(label) or "닫기" in label:
                continue
            try:
                with page.expect_download(timeout=60000) as d:
                    el.click()
                ext = Path(d.value.suggested_filename or "").suffix or ".hwp"
                d.value.save_as(str(folder / f"{stem}{ext}"))
                got = True
                break
            except Exception:  # noqa: BLE001
                continue
        n += got
        print(f"  [{i + 1}/{len(picked)}] {r['소관']} {r['세부사업']} — {'받음' if got else '설명자료 없음'}", flush=True)
    return n


def write_xlsx(path: Path, picked: list[dict], rows: list[dict]) -> None:
    import openpyxl
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    heads = [lab for _, lab in COLS] + ["정부안", "국회확정"]
    for ws, data, extra in ((wb.active, picked, ["낱말", "확인"]), (wb.create_sheet(), rows, [])):
        ws.title = "지일 사업 후보" if extra else "전체 세부사업"
        ws.append(extra + heads)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in sorted(data, key=lambda r: (r.get("확인", ""), r["소관"], r["프로그램"], r["세부사업"])):
            ws.append([r.get(h, "") for h in extra + heads])
        ws.freeze_panes = "A2"
    wb.save(path)


def main(argv: list[str] | None = None) -> int:
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default="output")
    ap.add_argument("--year", default="2027")
    ap.add_argument("--bulk", action="store_true", help="화면의 '일괄다운로드'(전 부처 사업설명자료 묶음)도 받기")
    ap.add_argument("--to", default="", help="예산안 폴더 — 목록 엑셀·사업설명자료를 바로 '{to}/중앙부처/'에")
    ap.add_argument("--docs", action="store_true", help="지일 후보 사업마다 사업설명자료 원문 받기")
    a = ap.parse_args(argv)
    out = Path(a.to) / "중앙부처" if a.to else Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    got: dict[str, list[dict]] = {}
    with sync_playwright() as p:
        b = p.chromium.launch(**bc._chromium())
        ctx = b.new_context(ignore_https_errors=True, accept_downloads=True, locale="ko-KR")
        page = ctx.new_page()
        page.goto(PAGE, wait_until="domcontentloaded", timeout=60000)  # 쿠키·세션
        bc._settle(page, 20000)

        def post(url, body):
            r = ctx.request.post(url, data=body, headers={"Content-Type": "application/json;charset=UTF-8",
                                                          "X-Requested-With": "XMLHttpRequest", "Referer": PAGE}, timeout=180000)
            return r.json()

        for kind, name in KINDS.items():
            try:
                got[name] = fetch_all(post, a.year, kind)
            except Exception as e:  # noqa: BLE001
                got[name] = []
                print(f"{name} 목록 못 받음: {e}"[:200])
            print(f"{a.year} {name} 세부사업 {len(got[name])}개", flush=True)
        if a.bulk:
            for kind, name in KINDS.items():
                if not got[name]:
                    continue
                try:
                    page.select_option("#cond_acntYr", a.year)
                    page.select_option("#cond_bdgCfmtnDivCd", kind)
                    page.once("dialog", lambda d: d.accept())
                    btn = page.locator("a, button").filter(has_text="일괄").first
                    t0 = time.time()
                    with page.expect_download(timeout=3600000) as d:
                        btn.click()
                    f = out / (d.value.suggested_filename or f"{a.year}_사업설명자료_{name}.zip")
                    d.value.save_as(str(f))
                    print(f"일괄다운로드 {name}: {f.name} ({f.stat().st_size / 1e6:,.0f}MB, {time.time() - t0:,.0f}초)")
                except Exception as e:  # noqa: BLE001
                    print(f"일괄다운로드 {name} 실패: {e}"[:200])
        rows = merge(got["정부안"], got["국회확정"])
        picked = pick(rows)
        if a.docs and picked:
            folder = out / ("열린재정 사업설명자료" if a.to else f"열린재정_{a.year}_사업설명자료")
            print(f"사업설명자료 받기 — 후보 {len(picked)}개 → {folder}")
            print(f"받음 {download_docs(page, picked, folder)}개")
        b.close()
    if not rows:
        print("세부사업 목록을 못 받았습니다")
        return 1
    path = out / f"열린재정_{a.year}_세부사업.xlsx"
    try:
        write_xlsx(path, picked, rows)
    except PermissionError:
        path = path.with_name(path.stem + time.strftime("_%H%M%S") + path.suffix)
        write_xlsx(path, picked, rows)
    print(f"완료 — 세부사업 {len(rows)}개 중 지일 후보 {len(picked)}개 — {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
