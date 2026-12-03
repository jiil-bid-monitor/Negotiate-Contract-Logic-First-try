import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import openfiscal_budget as ob  # noqa: E402


def _row(n, name, amt, offc="국가유산청"):
    return {"offcNm": offc, "offcCd": "052", "acntNm": "일반회계", "acntCd": "110", "fldNm": "문화및관광", "sectNm": "문화재",
            "pgmNm": "문화유산 보존", "pgmCd": "1", "actvNm": "단위", "actvCd": "2", "sayNm": name, "sayCd": str(n),
            "thyCfmtnMediAmt": amt, "totalCnt": 3}


def test_fetch_pages_merge_and_pick(tmp_path):
    data = {1: [_row(1, "국립박물관 전시 개편", 500), _row(2, "인건비", 900)], 2: [_row(3, "어린이 과학관 체험시설 조성", 300)]}
    calls = []

    def post(url, body):
        calls.append(dict(body["opKoBsClsSerDVO"]))
        return {"opKoBsClsSerDVOList": data.get(body["opKoBsClsSerDVO"]["pageIndex"], [])}

    gov = ob.fetch_all(post, "2027", "1")
    assert len(gov) == 3 and [c["pageIndex"] for c in calls] == [1, 2] and calls[1]["totalCnt"] == 3
    cfm = [dict(r, thyCfmtnMediAmt=0) for r in gov]
    rows = ob.merge(gov, cfm)
    assert len(rows) == 3 and rows[0]["정부안"] == 500 and rows[0]["국회확정"] == 0
    picked = ob.pick(rows)
    assert sorted(r["세부사업"] for r in picked) == ["국립박물관 전시 개편", "어린이 과학관 체험시설 조성"]
    ob.write_xlsx(tmp_path / "a.xlsx", picked, rows)
    import openpyxl
    wb = openpyxl.load_workbook(tmp_path / "a.xlsx")
    assert wb.sheetnames == ["지일 사업 후보", "전체 세부사업"] and wb["전체 세부사업"].max_row == 4


def test_download_docs_through_site_popup(tmp_path):
    """사이트 함수 fn_popupDetail로 세부사업 창을 열고 창 안 내려받기를 누름(가짜 화면)."""
    import http.server
    import threading
    import pytest
    pw = pytest.importorskip("playwright.sync_api")
    page_html = """<html><body><script>
      function fn_popupDetail(row){ var d=document.createElement('div'); d.id='atndDiv';
        d.innerHTML = row.sayNm.indexOf('없음')>=0 ? '<a href="#">닫기</a>' :
          '<a href="/f/doc.hwpx">사업설명자료 다운로드</a><a href="#">닫기</a>'; document.body.appendChild(d); }
    </script></body></html>"""

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/f/"):
                b = b"PK" + b"0" * 20
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", 'attachment; filename="doc.hwpx"')
            else:
                b = page_html.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    picked = [{"소관": "문체부", "세부사업": "국립체육박물관 건립", "_raw": {"sayNm": "국립체육박물관 건립"}},
              {"소관": "문체부", "세부사업": "설명 없음 사업", "_raw": {"sayNm": "설명 없음 사업"}}]
    try:
        with pw.sync_playwright() as p:
            try:
                b = p.chromium.launch(**ob.bc._chromium())
            except Exception as err:  # noqa: BLE001
                pytest.skip(f"브라우저 없음: {err}")
            page = b.new_context(accept_downloads=True).new_page()
            page.goto(f"http://127.0.0.1:{srv.server_port}/")
            assert ob.download_docs(page, picked, tmp_path / "docs") == 1
            b.close()
    finally:
        srv.shutdown()
    assert (tmp_path / "docs" / "문체부_국립체육박물관 건립.hwpx").exists()
