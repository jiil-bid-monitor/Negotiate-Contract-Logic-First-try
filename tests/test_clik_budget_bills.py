"""지방의회 2027 예산안 의안 목록(scripts/clik_budget_bills.py) — 응답 모양을 모르는 채로 줄 찾기 (2026-12-02)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import clik_budget_bills as cb  # noqa: E402


def test_fetch_filters_budget_bills(tmp_path):
    lst = {"SERVICE": {"LIST": [{"ROW": {"DOCID": "A1", "BI_SJ": "2027년도 정선군 세입·세출 예산안", "RASMBLY_NM": "정선군의회"}},
                                 {"ROW": {"DOCID": "A2", "BI_SJ": "2026년도 제3회 추가경정 예산안"}},
                                 {"ROW": {"DOCID": "A3", "BI_SJ": "정선군 조례 일부개정조례안"}}]}}
    det = {"SERVICE": {"ROW": {"DOCID": "A1", "BI_FILE_NM": "2027 예산안.pdf"}}}
    calls = []

    def fake(params, key):
        calls.append(params)
        return lst if params["displayType"] == "list" else det

    items = cb.fetch("k", "2027", "20261001", "20261202", "예산안", fetch_fn=fake, wait=0)
    assert [cb.field(i["list"], "DOCID") for i in items] == ["A1"]
    assert items[0]["detail"][0]["BI_FILE_NM"] == "2027 예산안.pdf"
    out = tmp_path / "x.xlsx"
    cb.write_xlsx(items, out)
    from openpyxl import load_workbook
    head = [c.value for c in load_workbook(out).active[1]]
    assert "BI_FILE_NM" in head and head[0] in ("RASMBLY_NM", "BI_SJ")


def test_page_info_finds_org_and_links():
    page = """<table><tr><th>제공기관</th><td> 서울특별시 서초구의회 <a href="#">의안 정보시스템 바로가기</a></td></tr>
    <tr><th>첨부파일</th><td><ul><li><a href="/potal/common/fileDown.do?fileId=1&amp;sn=0"><img src="/images/down.gif">첨부파일.pdf</a></li>
    <li><a href="javascript:fnFileDown('ab12','1')">첨부파일.pdf</a></li></ul></td></tr></table>"""
    info = cb.page_info(page)
    assert info["org"] == "서울특별시 서초구의회"
    assert info["links"] == ["/potal/common/fileDown.do?fileId=1&sn=0", "JS:fnFileDown('ab12','1')"]


def test_drm_params_like_browser():
    call = ("JS:fn_drm_file_download('CLIKC1^1', 'bill', '120', '서초구의회 예산안( )', '', '002016', '', "
            "'/clikr-collection/bill/002016/10/2026/CLIKC1_1.pdf');")
    p = cb.drm_params(call)
    assert p.startswith("cn=CLIKC1^1&collection=bill&doctype=120&title=%25EC%2584")
    assert p.endswith("&rasmbly_id=002016&filepath=%2Fclikr-collection%2Fbill%2F002016%2F10%2F2026%2FCLIKC1_1.pdf")
    assert cb.drm_params("JS:other('a')") is None
