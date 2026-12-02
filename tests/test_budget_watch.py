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
    assert all("추가경정" not in h for h in r["hits"])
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
