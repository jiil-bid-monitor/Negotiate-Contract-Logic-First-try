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
