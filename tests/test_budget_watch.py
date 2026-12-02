"""예산서 게시판 2027 확인(scripts/budget_watch.py) — 주소 바꾸기·글 찾기 (2026-12-02)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import budget_watch as bw  # noqa: E402


def test_boards_and_year_urls():
    b = bw.load_boards()
    assert len(b) == 243 and b[0]["자치단체명"] == "서울본청"
    assert bw.urls_for("https://x/budget/2026", "2027") == ["https://x/budget/2027", "https://x/budget/2026"]
    assert bw.urls_for("https://x/list.do", "2027") == ["https://x/list.do"]


def test_find_year():
    page = """<html><script>var y='2027 예산';</script><table><tr><td><a href="/view.do?id=9">2027년도 본예산서</a></td>
    <td><a href="/f/2026_budget.pdf">2026년도 예산서</a></td></tr></table>
    <p>2027년도 제1회 추가경정예산</p>""" + "<p>내용</p>" * 100
    r = bw.find_year(page, "2027", "https://g.go.kr/list.do")
    assert r["links"] == [("2027년도 본예산서", "https://g.go.kr/view.do?id=9")]
    assert r["hits"] and "본예산서" in r["hits"][0]
    assert bw.find_year("<a href='/a'>2026년도 예산서</a>", "2027", "https://g")["links"] == []


def test_find_year_false_positives_20261202():
    pad = "<p>내용</p>" * 100
    cases = {
        "<a href='/x'>2027 논산세계 딸기산업엑스포</a><p>예산현황</p>": False,  # 배너
        "<a href='/upload/178911009532027.pdf'>인구정책과</a><p>예산</p>": False,  # 파일 번호 속 숫자
        "<a href='/index.do?menu_id=00202716'>주민참여예산사업 선정투표</a>": False,
        "<p>2023-2027 마포구 중기지방재정계획 예산서 종류</p>": False,
        "<a href='/v?n=1'>2027년 본예산(안) 및 사업명세서(안) 게시</a>": True,
        "<a href='/f/1.pdf'>1. 세출예산사업명세서(2027년 본예산안).pdf [4.1 MByte]</a>": True,
        "<a href='/images/www/sub/budget_2027.pdf'>2027년 예산안 새창</a>": True,
    }
    for page, want in cases.items():
        r = bw.find_year(page + pad, "2027", "https://g.go.kr/")
        assert bool(r["links"] or r["hits"]) == want, page
    r = bw.find_year("<select><option>2027</option><option>2026</option><option>2025</option></select>" + pad, "2027", "https://g")
    assert r["select"] and not r["links"] and not r["hits"]


def test_file_links_and_board_dir():
    page = """<a href="/bbs/view.do?id=3">다음 글</a><a href="/common/fileDown.do?atchFileId=A1&sn=0">세출예산사업명세서.pdf</a>
    <a href="/files/2027_budget.hwp">예산서</a><a href="javascript:void(0)">인쇄</a><a href="/bbs/list.do?page=2">2</a>"""
    links = bw.file_links(page, "https://g.go.kr/bbs/view.do?id=4")
    assert [u for _, u in links] == ["https://g.go.kr/common/fileDown.do?atchFileId=A1&sn=0", "https://g.go.kr/files/2027_budget.hwp"]
    assert bw.board_dir({"No": "2", "지역명": "서울", "자치단체명": "서울종로구"}, "2027") == "002_서울 종로구_2027년"
    assert bw.board_dir({"No": "1", "지역명": "서울", "자치단체명": "서울본청"}, "2027") == "001_서울 본청_2027년"


def test_download_site_skips_list_and_other_year(tmp_path, monkeypatch):
    import email.message
    def hdr(ct, fn=""):
        h = email.message.Message()
        h["Content-Type"] = ct
        if fn:
            h["Content-Disposition"] = f'attachment; filename="{fn}"'
        return h
    files = {"https://g/f1.pdf": (b"%PDF1 %%EOF", hdr("application/pdf", "2027 세출예산사업명세서.pdf")),
             "https://g/f2": (b"%PDF2 %%EOF", hdr("application/pdf", "2026 예산서.pdf")),
             "https://g/f3": (b"%PDF3 %%EOF", hdr("application/pdf", "2027 성인지예산서.pdf"))}
    monkeypatch.setattr(bw, "_open", lambda url, timeout=25, limit=0, referer="": files[url])
    monkeypatch.setattr(bw, "fetch", lambda url, timeout=25: (_ for _ in ()).throw(AssertionError("목록은 안 엶")))
    row = {"_page": "https://g/list.do", "_links": [("2027 예산", "https://g/f1.pdf"), ("2027 예산", "https://g/f2"),
                                                    ("2027 예산", "https://g/f3"), ("2027 예산 목록", "https://g/bbs/list.do?p=1")]}
    done = {}
    got = bw.download_site({"No": "5", "지역명": "서울", "자치단체명": "서울성동구"}, row, "2027", tmp_path, done)
    assert got == ["2027 세출예산사업명세서.pdf"]
    assert (tmp_path / "005_서울 성동구_2027년" / "2027 세출예산사업명세서.pdf").read_bytes() == b"%PDF1 %%EOF"
    assert bw.download_site({"No": "5", "지역명": "서울", "자치단체명": "서울성동구"}, row, "2027", tmp_path, done) == []


def test_find_year_list_pages_20261202():
    pad = "<p>내용</p>" * 100
    for page in ["<p>2026년 2회 추경예산 2026년 1회 추경예산 2026년 본예산 2025년 3회 추경예산</p>",  # 추경 목록 사이 본예산
                 "<p>홈 > 정보공개 > 재정정보 > 예산서 > 2026년</p>",  # 경로
                 "<p>선택 2026 청양군 본예산 공개 2026 청양군 제1회 추경예산 공개</p>",
                 "<a href='/f.xls' title='50.상수도총괄표2026년도본예산(961-974).xls 다운'><img src='i.gif'></a>"]:
        r = bw.find_year(page + pad, "2026", "https://g.go.kr/")
        assert r["links"] or r["hits"], page
    assert not bw.find_year("<p>2026년 제2회 추경예산</p>" + pad, "2026", "https://g")["hits"]
    assert bw.find_year("<p>2027년도 2026년도 2025년도 2024년도</p>" + pad, "2027", "https://g")["select"]
    assert bw.find_year("<p>2021 2022 2023 2024 2025 2026 검색</p>" + pad, "2026", "https://g")["select"]


def test_broken_pdf_not_saved():
    assert bw._looks_ok(b"%PDF-1.7 ... %%EOF\n", "a.pdf")
    assert not bw._looks_ok(b"%PDF-1.7 ... cut", "a.pdf")
    assert not bw._looks_ok(b"<html>error</html>", "a.pdf")


def test_draft_menu_checked(monkeypatch):
    """12/02 원주 — 2027 본예산안이 '예산서 공개'가 아니라 옆 메뉴 '예산안 공개'에만"""
    pad = "<p>내용</p>" * 100
    pages = {"https://w.go.kr/budget": "<a href='/draft'>예산안 공개</a><a href='/x'>예산서 공개</a><p>2026년 2025년 2024년</p>" + pad,
             "https://w.go.kr/draft": "<a href='/view?n=7'>2027년도 본예산안 공개(3)</a>" + pad}
    monkeypatch.setattr(bw, "fetch", lambda u, timeout=25: pages[u])
    row = bw.check({"No": "118", "지역명": "강원", "자치단체명": "강원원주시", "URL": "https://w.go.kr/budget"}, "2027")
    assert row["상태"] == "있음" and row["_page"] == "https://w.go.kr/draft"
    assert bw.draft_menus(pages["https://w.go.kr/budget"], "https://w.go.kr/budget") == ["https://w.go.kr/draft"]


def test_draft_menu_first(monkeypatch):
    """예산서 게시판에도 2027 글이 있어도 '예산안' 메뉴를 먼저 봄"""
    pad = "<p>내용</p>" * 100
    pages = {"https://w.go.kr/budget": "<a href='/draft'>예산안 공개</a><a href='/v?n=1'>2027년 예산서 안내</a>" + pad,
             "https://w.go.kr/draft": "<a href='/view?n=7'>2027년도 본예산안 공개(1)</a>" + pad}
    monkeypatch.setattr(bw, "fetch", lambda u, timeout=25: pages[u])
    row = bw.check({"No": "1", "지역명": "강원", "자치단체명": "강원원주시", "URL": "https://w.go.kr/budget"}, "2027")
    assert row["어디서"] == "예산안 메뉴" and row["_page"] == "https://w.go.kr/draft"


def test_form_file_links_daegu_20261202():
    pad = "<p>내용</p>" * 100
    page = """<form id="filedownForm" method="post" action="/x.do"><input type="hidden" name="CSRFToken" value="t1">
    <input type="hidden" id="fileName" name="fileName" value=""></form>
    <a class="filedownload" href="#none" filename="2027_본예산안_1_1_예산총칙.pdf">예산총칙</a>
    세출예산서(<a class="filedownload" href="#none" filename="2027_본예산안_1_4_세출예산서_일반회계.pdf">일반회계</a>)
    <a class="filedownload" href="#none" filename="2027_본예산안_2_2_라_문화체육관광국_세입.pdf">세입</a>,
    <a class="filedownload" href="#none" filename="2027_본예산안_2_2_라_문화체육관광국_세출.pdf">세출</a>""" + pad
    r = bw.find_year(page, "2027", "https://jumin.daegu.go.kr/budget/information/informationBudgetBill.do")
    files = [u[9:] for _, u in r["links"] if u.startswith("FORMFILE:")]
    assert len(files) == 4
    assert [f for f in files if not bw.skip_part(f)] == ["2027_본예산안_1_4_세출예산서_일반회계.pdf", "2027_본예산안_2_2_라_문화체육관광국_세출.pdf"]
    assert not bw.skip_part("2027년도 세입세출예산서.pdf") and bw.skip_part("2027_본예산안_1_2_다_세출총괄표_기능별_일반회계.pdf")
