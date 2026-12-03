"""열린재정 '재정사업별 상세설명자료' 화면 살펴보기 — 수집 도구를 만들기 전에 화면 구조를 확인하려고(12/03).

    py scripts/openfiscal_probe.py "저장 폴더"

화면을 실제 브라우저로 열어 '_열린재정_진단/'에 남김: 화면 사진·원문, 고르는 칸(연도·부처 등)과 선택지,
조회·엑셀 버튼, 화면이 몰래 부르는 자료 주소(XHR)와 응답 앞부분, '엑셀' 버튼을 눌러 받은 파일.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import budget_crawl as bc  # noqa: E402

URL = "https://www.openfiscaldata.go.kr/op/ko/bs/UOPKOBSA02"


def main(argv: list[str] | None = None) -> int:
    from playwright.sync_api import sync_playwright
    out = Path((argv or sys.argv[1:] or ["output"])[0]) / "_열린재정_진단"
    out.mkdir(parents=True, exist_ok=True)
    calls: list[dict] = []

    def on_response(r):
        if r.request.resource_type in ("xhr", "fetch"):
            try:
                body = r.text()[:1500]
            except Exception:  # noqa: BLE001
                body = ""
            calls.append({"url": r.url, "method": r.request.method, "post": (r.request.post_data or "")[:800],
                          "status": r.status, "type": r.headers.get("content-type", ""), "body": body})

    with sync_playwright() as p:
        b = p.chromium.launch(**bc._chromium())
        ctx = b.new_context(ignore_https_errors=True, accept_downloads=True, locale="ko-KR")
        page = ctx.new_page()
        page.on("response", on_response)
        try:
            page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:  # noqa: BLE001
            (out / "기록.txt").write_text(f"접속 실패: {e}", "utf-8")
            print(f"접속 실패: {e}")
            return 1
        bc._settle(page, 20000)
        page.wait_for_timeout(3000)
        page.screenshot(path=str(out / "화면1.png"), full_page=True)
        (out / "화면1.html").write_text(page.content(), "utf-8")
        selects = page.evaluate("""() => [...document.querySelectorAll('select')].map(s => ({
            id: s.id, name: s.name, label: (s.labels && s.labels[0] ? s.labels[0].innerText : '') || s.title || '',
            options: [...s.options].slice(0, 80).map(o => [o.value, o.text.trim()])}))""")
        buttons = [e for e in bc._elements(page)
                   if any(k in (e["text"] or "") + e["attrs"] + e["label"] for k in ("조회", "검색", "엑셀", "다운", "Excel", "excel", "설명자료"))]
        dl = None
        for e in buttons:
            if "엑셀" in (e["text"] or "") + e["label"] + e["attrs"] or "xcel" in e["attrs"]:
                try:
                    with page.expect_download(timeout=60000) as d:
                        bc._click(page, e["idx"])
                    dl = d.value
                    dl.save_as(str(out / (dl.suggested_filename or "엑셀.xlsx")))
                    break
                except Exception as err:  # noqa: BLE001
                    calls.append({"click_error": f"{e['text']} {err}"[:300]})
        page.screenshot(path=str(out / "화면2.png"), full_page=True)
        b.close()
    (out / "기록.json").write_text(json.dumps({"url": URL, "selects": selects, "buttons": buttons[:60], "calls": calls,
                                              "excel": dl.suggested_filename if dl else None},
                                             ensure_ascii=False, indent=1), "utf-8")
    print(f"고르는 칸 {len(selects)} · 버튼 {len(buttons)} · 자료 주소 {len(calls)} · 엑셀 {'받음 ' + dl.suggested_filename if dl else '못 받음'}")
    print(f"→ {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
