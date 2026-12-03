"""예산서 자동수집(scripts/budget_crawl.py) — 누를 것 고르기 (2026-12-02). 브라우저로 도는 부분은 서버 PC에서 확인."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import budget_crawl as bc  # noqa: E402


def E(i, text, attrs="", href="", label=""):
    return {"idx": i, "text": text, "attrs": f"{href} {attrs} {label}".strip(), "href": href, "visible": True, "tag": "A",
            "label": label}


def test_candidates_pick_year_files_skip_parts():
    els = [E(0, "2027년도 본예산안 공개(1)", href="/view?n=7"),
           E(1, "세출", "filename", "#none", "2027_본예산안_2_2_라_문화체육관광국_세출.pdf"),
           E(2, "예산총칙", "filename", "#none", "2027_본예산안_1_1_예산총칙.pdf"),
           E(3, "2026년 예산서", href="/f/2026.pdf"),
           E(4, "2027년 제1회 추경예산", href="/v?n=8"),
           E(5, "2027 딸기산업엑스포", href="/expo"),
           E(6, "다운로드", href="/common/fileDown.do?id=3")]
    got = bc.candidates(els, "2027", year_picked=True)
    assert [e["idx"] for e in got] == [1, 6, 0]
    assert [e["idx"] for e in bc.candidates(els, "2027", year_picked=False)] == [1, 0]


def test_draft_menu_links():
    els = [E(0, "예산안 공개", href="/www/selectBbsNttList.do?bbsNo=1272"), E(1, "예산서 공개", href="/x"),
           E(2, "2027년도 본예산안", href="/v")]
    assert bc.draft_menus(els) == ["/www/selectBbsNttList.do?bbsNo=1272"]


def test_title_download_link_and_year_only_from_label():
    """12/02 울산 남구 — FileDown.do + title '… 다운로드', 동래 — 연도 없는 '다운로드'는 연도 안 고른 화면에선 안 누름"""
    els = [E(0, "세출사업명세서(일반)", href="https://x/cmm/fms/FileDown.do?atchFileId=F1&fileSn=0", label="세출사업명세서(일반) 다운로드"),
           E(1, "기능별세출(일반특별)", href="https://x/cmm/fms/FileDown.do?atchFileId=F2", label="기능별세출(일반특별) 다운로드"),
           E(2, "다운로드", href="/board/download.x?boardId=B1&fileSid=2027", label="예산총칙")]
    assert [e["idx"] for e in bc.candidates(els, "2027", True)] == [0]
    assert bc.candidates(els, "2027", False) == []


def test_braille_download_skipped_and_only_merge():
    """12/03 서울 중구 — 점자(.brf) 내려받기는 예산서가 아님. --only로 몇 곳만 돌리면 전체 표에서 그곳 줄만 바꿈."""
    import budget_watch as bw
    els = [E(0, "", href="javascript:exportBrl('brf', '예산현황');", label="새창으로 전자 점자 다운로드 페이지가 열림"),
           E(1, "첨부파일", href="/cmm/fms/FileDown.do?atchFileId=F1&fileSn=0", label="pdf 다운로드")]
    assert [e["idx"] for e in bc.candidates(els, "2027", year_picked=True)] == [1]
    assert not bw._looks_ok(b"\x00braille", "예산현황.brf")
    assert bw._looks_ok(b"%PDF-1.7 ...", "budget_plan")
    old = [{"자치단체": "가", "상태": "없음"}, {"자치단체": "나", "상태": "없음"}]
    got = bc.merge_rows(old, [{"자치단체": "나", "상태": "있음"}, {"자치단체": "다", "상태": "없음"}])
    assert [(r["자치단체"], r["상태"]) for r in got] == [("가", "없음"), ("나", "있음"), ("다", "없음")]


def test_settle_waits_for_late_file_list():
    """12/03 당진 — 연도를 고른 뒤 파일 목록이 늦게 뜸. 화면이 다 뜬 뒤에 링크를 읽어야 함."""
    import pytest
    pw = pytest.importorskip("playwright.sync_api")
    html = """<html><body><div id=x></div><script>
      setTimeout(() => { document.getElementById('x').innerHTML =
        '<a href="/cmm/fms/FileDown.do?atchFileId=F1" title="pdf 다운로드"><span>첨부파일</span></a>'; }, 1500);
    </script></body></html>"""
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch(**bc._chromium())
        except Exception as err:  # noqa: BLE001
            pytest.skip(f"브라우저 없음: {err}")
        page = b.new_page()
        page.set_content(html)
        bc._settle(page, 1000)
        assert len(bc.candidates(bc._elements(page), "2027", year_picked=True)) == 1
        b.close()


def test_budget_menus_and_skip_name():
    els = [{"text": "예산공개", "href": "/open/budget.do"}, {"text": "업무추진비 공개", "href": "/a"},
           {"text": "2027년도 본예산(안)", "href": "/b"}, {"text": "세입·세출예산서", "href": "https://www.x.go.kr/c"},
           {"text": "재정공시", "href": "javascript:go()"}, {"text": "예산서", "href": "https://other.go.kr/d"}]
    assert bc.budget_menus(els, "https://www.x.go.kr/index.do") == [
        "https://www.x.go.kr/open/budget.do", "https://www.x.go.kr/c"]
    assert bc.bw.skip_name("2027 기금운용계획안") and not bc.bw.skip_name("2027년 예산안 및 기금운용계획안 사업설명자료(1권)")


def test_homepage_start_follows_budget_menus(tmp_path):
    """교육청·부처 — 예산 게시판 주소를 모르고 홈페이지에서 시작: 예산 메뉴 두 단계를 따라가 파일을 받음."""
    import http.server
    import threading
    import pytest
    pytest.importorskip("playwright.sync_api")
    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
    pages = {
        "/": '<html><body><header><nav><a href="/fin">교육비특별회계자료실</a> <a href="/x">교육소식</a> <a href="/y">예산낭비신고</a></nav></header>'
             '<a href="/news">2027년도 예산 119조 확정</a></body></html>',
        "/news": '<html><body>2027년도 예산 보도자료 <a href="/f/news.hwp">보도자료.hwp</a></body></html>',
        "/fin": '<html><body><a href="/board">예산서</a></body></html>',
        "/board": '<html><body><h3>2027년도 본예산(안)</h3><a href="/f/a.pdf">2027년도 교육비특별회계 본예산(안).pdf</a></body></html>',
    }

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/f/"):
                body, ctype = pdf, "application/pdf"
            else:
                body, ctype = pages.get(self.path, "<html></html>").encode(), "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        board = {"No": "301", "지역명": "서울", "자치단체명": "서울교육청", "URL": f"http://127.0.0.1:{srv.server_port}/", "시작": "홈"}
        try:
            row = bc.crawl_site(board, "2027", str(tmp_path))
        except Exception as err:  # noqa: BLE001
            pytest.skip(f"브라우저 없음: {err}")
    finally:
        srv.shutdown()
    assert row["상태"] == "있음", row
    got = [x.name for x in (tmp_path / "받은 예산서" / "301_서울 교육청_2027년").iterdir()]
    assert got == ["a.pdf"]  # 홈 첫 화면 뉴스 첨부(보도자료)는 안 받음


def test_not_budget_documents_skipped():
    for n in ["2027년도 부산광역시 교육비특별회계 예산편성 지침", "2027년도 교육비특별회계 예산편성 운영방침",
              "(농식품부) 지출구조조정 사업 리스트(대외공개용).xlsx", "예산성과금+제도+운영+안내문.hwpx",
              "261203 (09시) 2027년도 행정안전부 예산 86조 2 971억 원 확정(기획재정담당관).pdf"]:
        assert bc.bw.skip_name(n), n
    for n in ["2027년도 울산광역시교육비특별회계 예산(안).pdf", "(행안부) 2027년 예산안 사업설명자료.pdf",
              "2027년도+본예산안+주요+예산+편성+결과_공개용.pdf", "2027년도+본예산안+편성+방향_누리집+공개용.pdf",
              "2027년 예산안 및 기금운용계획안 사업설명자료(1권)"]:
        assert not bc.bw.skip_name(n), n
