"""나라장터 화면에서 사람이 한 번 누르는 동안 오가는 요청을 기록한다(평가결과 첨부를 받는 주소 찾기용).

2026-12-10 — '제안서 평가결과(공개용)' 첨부는 공공데이터 API에 없고 화면(개찰결과 → 업체 사업자등록번호 → 기술/가격평가결과 창 → 다운로드)에서만 받음.
그 화면이 어떤 주소로 파일 목록·파일을 받는지 알아야 자동으로 받을 수 있어, 서버 PC에서 브라우저를 띄우고 사람이 그 순서대로 누르는 동안
나라장터 요청(주소·방식·보낸 값·응답 종류·파일 이름)을 output/g2b_요청기록.txt에 남긴다. 쿠키·로그인 값은 남기지 않음.
받은 파일은 output/평가결과_파일/에 저장. 브라우저 창을 닫으면 끝.

    py scripts/g2b_record.py R25BK01126772
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "output"
SKIP = (".png", ".jpg", ".gif", ".svg", ".css", ".woff", ".woff2", ".ttf", ".ico")


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    no = (argv[0] if argv else "").split("-")[0]
    url = (f"https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo={no}&bidPbancOrd=000" if no
           else "https://www.g2b.go.kr/")
    OUT.mkdir(exist_ok=True)
    files = OUT / "평가결과_파일"
    files.mkdir(exist_ok=True)
    log = (OUT / "g2b_요청기록.txt").open("w", encoding="utf-8")

    def write(line: str) -> None:
        log.write(line + "\n")
        log.flush()

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        ctx = browser.new_context(accept_downloads=True)

        def on_response(res) -> None:
            req = res.request
            u = req.url
            if "g2b.go.kr" not in u or u.split("?")[0].lower().endswith(SKIP):
                return
            if req.resource_type not in ("xhr", "fetch", "document", "other"):
                return
            h = res.headers
            body = (req.post_data or "")[:2000]
            write(f"[{datetime.now():%H:%M:%S}] {req.method} {res.status} {u}")
            if body:
                write(f"    보낸 값: {body}")
            ctype, disp = h.get("content-type", ""), h.get("content-disposition", "")
            write(f"    응답: {ctype} {('· ' + disp) if disp else ''}")
            if "json" in ctype:
                try:
                    write("    응답 앞부분: " + res.text()[:1500].replace("\n", " "))
                except Exception:  # noqa: BLE001
                    pass
            if disp:
                print(f"파일 응답: {req.method} {u}")

        def on_download(d) -> None:
            path = files / d.suggested_filename
            d.save_as(path)
            write(f"    ▶ 받은 파일: {path.name} ← {d.url}")
            print(f"받은 파일: {path}")

        ctx.on("response", on_response)
        page = ctx.new_page()
        ctx.on("page", lambda pg: pg.on("download", on_download))
        page.on("download", on_download)
        page.goto(url)
        print("브라우저에서 개찰결과 → 업체 사업자등록번호 → 기술/가격평가결과 창 → 첨부 다운로드 순서로 눌러 주세요. 다 받으면 브라우저 창을 닫습니다.")
        try:
            while ctx.pages:
                ctx.pages[0].wait_for_timeout(500)
        except Exception:  # noqa: BLE001 — 창을 닫으면 여기로
            pass
        browser.close()
    log.close()
    print(f"기록 → {OUT / 'g2b_요청기록.txt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
