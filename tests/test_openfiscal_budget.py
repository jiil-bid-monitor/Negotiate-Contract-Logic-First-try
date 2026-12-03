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
