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
    assert hit and "주목 · 특정 업체만 높게" in hit[0]["구분"]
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


def test_pdf_blocks_with_total_lines():
    """PDF — 위원마다 '항목 n n n' 줄이 이어지고 '합계' 줄로 끝남(대전 국민안전체험관 모양, 가짜 점수)."""
    blocks = []
    for k, tot in enumerate([(50, 41.5, 59), (49.5, 66.5, 51), (45, 44, 44), (48, 47, 52)]):
        blocks += [f"❑ 평가위원: {'ABCD'[k]}", "평가항목", "사업의 이해 14.5 12 16", "전시ㆍ체험",
                   "공간계획 20.5 17.5 27", "합계 " + " ".join(f"{v:g}" for v in tot)]
    doc = E.parse("\n".join(blocks))
    assert [s.evaluator for s in doc.sheets] == list("ABCD")
    assert doc.sheets[1].totals() == [49.5, 66.5, 51]
    assert doc.sheets[0].items[0] == ("사업의 이해", [14.5, 12, 16])


def test_one_row_per_evaluator_table():
    """hwpx — '가 위원 | 68 | 70 …' 한 줄씩(경남도립미술관 모양, 가짜 점수)."""
    rows = ["평가위원 | 업체별 평점 | 비고", "A | B | C"] + [
        f"{n} 위원 | {a} | {b} | {c}" for n, (a, b, c) in zip("가나다라", [(60, 62, 58), (61, 63, 57), (59, 64, 60), (40, 66, 39)])]
    doc = E.parse("\n".join(rows))
    assert len(doc.sheets) == 4 and doc.sheets[3].totals() == [40, 66, 39]


def test_summary_only_and_scan():
    doc = E.parse("구분\nA업체 B업체 C업체\n정성평가 65.75점 73.33점 65점\n합계점수 75.75점 83.08점 74.75점")
    assert not doc.sheets and "위원별 점수 없음" in doc.problems[0]
    assert "스캔본" in E.parse("  \n ").problems[0]


def test_numbered_proposer_columns():
    """'제안사 1 / 제안사 2' 칸, 점수가 한 줄에 하나씩(논산 모양, 가짜 점수)."""
    out = []
    for k, (a, b) in enumerate([(56, 67), (54.5, 65), (53, 69)]):
        out += [f"□ 심사위원{'❶❷❸'[k]} : ○○○", "평가부문", "(70)", "입찰참가 업체명", "비고", "제안사 1", "제안사 2",
                "사업계획 (5)", "4.00", "5.00", "합계", f"{a:.2f}", f"{b:.2f}"]
    doc = E.parse("\n".join(out))
    assert len(doc.sheets) == 3 and doc.companies == ["제안사 1", "제안사 2"]


def test_manual_rows():
    """스캔본을 사람이 옮겨 적은 줄 — 합계만, 또는 항목만(합계는 항목 합)."""
    rows = [{"심사위원": f"위원{e}", "업체": c, "평가항목": "", "점수": v}
            for e, vals in enumerate([(73.85, 80, 73), (70, 71, 72), (71, 70, 71)], 1) for c, v in zip("가나다", vals)]
    doc = E.from_rows(rows)
    assert doc.companies == ["가", "나", "다"] and doc.sheets[0].totals() == [73.85, 80, 73]
    items = [{"심사위원": "A", "업체": c, "평가항목": k, "점수": v} for k, vals in (("기술", (9, 10)), ("계획", (18, 20)))
             for c, v in zip("가나", vals)]
    assert E.from_rows(items).sheets[0].totals() == [27, 30]


def test_total_and_trimmed_column_pairs():
    """업체마다 '전체 합산 | 최저·최고 제외' 짝 칸 — 전체 합산만(R26BK01456318 모양, 가짜 점수)."""
    text = "\n".join(["전체 합산 최저·최고 제외 전체 합산 최저·최고 제외",
                      "A 79 76", "B 77 77 73 73", "C 78 78 76 76", "D 66 60", "E 75 75 69 69"])
    doc = E.parse(text)
    assert [s.totals() for s in doc.sheets] == [[79, 76], [77, 73], [78, 76], [66, 60], [75, 69]]


def test_matrix_shapes_2025():
    """2025 공개본 세 모양(가짜 업체·점수): 업체마다 블록, 위원 한 줄씩 '비공개', 업체 한 줄씩 + 최고·최저 뺀 평균."""
    blk = []
    for co, rows in [("㈜가나", [(8, 9, 7), (50, 55, 48)]), ("㈜다라", [(9, 9, 9), (60, 61, 59)])]:
        blk += ["「가짜 사업」 제안서 평가결과", f"□ 업 체 명 : {co}", "평가", "부문*", "비고",
                "평가위원1", "평가위원2", "평가위원3", "사업의이해", *map(str, rows[0]),
                "합계(70)", *map(str, rows[1])]
    d = E.parse("\n".join(blk))
    assert [s.evaluator for s in d.sheets] == ["평가위원1", "평가위원2", "평가위원3"]
    assert d.companies == ["㈜가나", "㈜다라"] and d.sheets[1].totals() == [55, 61]

    ev = ["□ 평가위원별 평가결과", "평가위원", "성    명", "업 체 별  평 점", "㈜가나", "㈜다", "라", "㈜마바"]
    for v in [(50, 60, 55), (51, 62, 54), (49, 66, 40)]:
        ev += ["비공개", *map(str, v)]
    d = E.parse("\n".join(ev + ["소   계", "150", "188", "149"]))
    assert d.companies == ["㈜가나", "㈜다라", "㈜마바"] and d.sheets[2].totals() == [49, 66, 40]

    rows = ["순위", "업체명", "총점", "정량", "A", "B", "C", "D", "E", "평균",
            "1", "가나", "90.1", "14.5", "60", "62", "64", "66", "70", "64.00", "10.0",
            "2", "다라", "85.2", "15.0", "55", "58", "61", "50", "65", "58.00", "9.5"]
    d = E.parse("\n".join(rows))
    assert d.companies == ["가나", "다라"] and d.sheets[0].totals() == [60, 55]
