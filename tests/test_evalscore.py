"""제안서 평가결과(공개용) 읽기·이상 점수 — 2026-12-10, 행안부 붙임 1 서식 모양(가짜 점수)."""

from nego import evalscore as E

ITEMS = ["사업이해도 및 기획", "전시(물)\n연출·설계", "공간\n연출·설계", "사업수행 계획", "기타 추가 제안사항"]


def _sheet(name, rows, hwpx=False):
    letters = ["A", "B", "C", "D"]
    out = [f"□ 심사위원 : {name}", "□ 소    속 : -", "□ 심사점수", "평가", "부문*", "입찰참가 업체명", "비고"]
    if hwpx:
        out += [" | ".join(letters)]
        out += [f"{item.replace(chr(10), ' ')} | " + " | ".join(str(v) for v in vals) for item, vals in zip(ITEMS, rows)]
        out += ["합계 | " + " | ".join(str(sum(c)) for c in zip(*rows))]
    else:
        out += letters
        for item, vals in zip(ITEMS, rows):
            out += item.split("\n") + [str(v) for v in vals]
        out += ["합계"] + [str(sum(c)) for c in zip(*rows)]
    return out + [" ※ 위원명을 공개하지 아니 할 수 있다.", "   - 평가위원 비공개시 붙임 2 서식 작성"]


NORMAL = [[6, 5, 6, 7], [10, 9, 10, 12], [9, 9, 10, 11], [5, 4, 5, 6], [2, 2, 2, 3]]


def _doc(hwpx=False, odd=None):
    lines = ["(붙임 1)", "가나 전시관 전시물 제작·설치 용역 제안서 평가결과"]
    for k, name in enumerate("ABCDE"):
        rows = odd if (odd and name == "C") else NORMAL
        lines += _sheet(name, rows, hwpx)
    lines += ["(붙임 2)", "가나 전시관 전시물 제작·설치 용역 제안서 평가위원", "연 번", "성 명", "소 속", "비고",
              "1", "가위원", "가대학교", "2", "나위원", "나연구원"]
    return "\n".join(lines)


def test_parse_hwp_and_hwpx_shapes():
    for hwpx in (False, True):
        doc = E.parse(_doc(hwpx))
        assert doc.title == "가나 전시관 전시물 제작·설치 용역"
        assert [s.evaluator for s in doc.sheets] == list("ABCDE")
        assert doc.companies == ["A", "B", "C", "D"]
        assert doc.sheets[0].items[1] == ("전시(물) 연출·설계", [10, 9, 10, 12])
        assert doc.sheets[0].totals() == [32, 29, 33, 39]
        assert doc.problems == []
        assert doc.roster[1] == {"연번": 2, "성명": "나위원", "소속": "나연구원"}


def test_one_evaluator_pushes_one_company():
    odd = [[10, 2, 3, 3], [25, 5, 5, 5], [20, 5, 5, 5], [10, 2, 2, 2], [5, 1, 1, 1]]   # C 위원이 A만 몰아줌
    doc = E.parse(_doc(odd=odd))
    flags = E.anomalies(doc)
    hit = [f for f in flags if f["심사위원"] == "C" and f["업체"] == "A"]
    assert hit and "높게 줌" in hit[0]["구분"]
    assert not [f for f in flags if f["심사위원"] != "C"]


def test_no_flags_when_scores_agree():
    assert E.anomalies(E.parse(_doc())) == []


def test_map_companies_by_tech_score():
    doc = E.parse(_doc())
    q = E.final_scores(doc)       # 정성 점수 + 정량 20점 = 기술평가점수
    bidders = [{"name": f"업체{c}", "tech": q[i] + 20} for i, c in enumerate(doc.companies)]
    mapping, how = E.map_companies(doc, list(reversed(bidders)))
    assert {c: b["name"] for c, b in mapping.items()} == {"A": "업체A", "B": "업체B", "C": "업체C", "D": "업체D"}
    assert how.startswith("확실")
