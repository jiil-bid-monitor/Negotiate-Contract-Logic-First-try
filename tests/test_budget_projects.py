"""예산서 지일 사업 뽑기(scripts/budget_projects.py) — 표준·서울식 세부사업 읽기 (2026-12-01)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import budget_projects as bp  # noqa: E402

STANDARD = """부서ㆍ정책ㆍ단위(회계)ㆍ세부사업ㆍ편성목 예산액
전년도
비교증감
부서: 일자리경제과
정책: 산업진흥
단위: 지역경제관리 (단위:천원)
일자리경제과 9,000,000 8,000,000 1,000,000
산업진흥 3,000,000 2,000,000 1,000,000
지역경제관리 2,000,000 1,000,000 1,000,000
강구시장 공동판매장 조성사업(도비)(전환사업) 1,350,000 450,000 900,000
도 810,000
군 540,000
401 시설비및부대비 1,350,000 450,000 900,000
도 810,000
군 540,000
01 시설비 1,350,000 450,000 900,000
○강구시장 시설현대화 사업
1,350,000
신재생에너지전시관 운영 176,602 0 176,602
201 일반운영비 166,602 0 166,602
01 사무관리비 166,602 0 166,602
○전시관 홍보물 제작 900
401 시설비및부대비 10,000 0 10,000
01 시설비 10,000 0 10,000
○전시관 시설 보수 10,000
- 30 -
"""

SEOUL = """부서·정책·단위·세부 2025 2026 증 감 예 산 과 목 및 내 역 (단위 : 천원)
부서 : 문화본부 박물관과
정책 : 박물관 활성화
단위 : 박물관 운영 9,000 9,000 0
상설전시실 개편 (X208,600) 30,000 5,539,075 5,509,075
(100-401-01) 시설비 5,539,075
ㅇ 전시실 수선 및 전시물 제작·설치 5,445,075,000원 = 5,445,075
ㅇ 감리 94,000,000원 = 94,000
- 303 -
"""


def test_standard_levels_and_projects():
    pr = bp.parse_standard([(30, STANDARD)])
    assert [p["사업"] for p in pr] == ["강구시장 공동판매장 조성사업(도비)(전환사업)", "신재생에너지전시관 운영"]
    a, b = pr
    assert (a["부서"], a["정책"], a["단위"]) == ("일자리경제과", "산업진흥", "지역경제관리")
    assert (a["2026"], a["2025"], a["증감"]) == (1350000, 450000, 900000)
    assert a["재원"] == [["도", 810000], ["군", 540000]]
    assert a["편성목"] == [["401", "시설비및부대비", 1350000]]
    assert a["내역"][0][:2] == ["강구시장 시설현대화 사업", 1350000]
    assert sum(c[2] for c in b["편성목"]) == b["2026"]


def test_seoul_order_and_codes():
    pr = bp.parse_seoul([(303, SEOUL)])
    assert len(pr) == 1
    p = pr[0]
    assert p["사업"] == "상설전시실 개편"
    assert (p["2025"], p["2026"]) == (30000, 5539075)
    assert (p["부서"], p["정책"], p["단위"]) == ("문화본부 박물관과", "박물관 활성화", "박물관 운영")
    assert p["편성목"] == [["401", "시설비", 5539075]]
    assert p["내역"][0][:3] == ["전시실 수선 및 전시물 제작·설치", 5445075, "401"]


def test_candidates_kind_and_words():
    words, exc = bp.load_words()
    r = {"file": "080_경상북도 영덕군_2026_예산서.pdf", "sido": "경상북도", "org": "경상북도 영덕군",
         "projects": bp.parse_standard([(30, STANDARD)])}
    cs = bp.candidates(r, words, exc)
    assert len(cs) == 1  # 시장 판매장은 낱말 없음
    c = cs[0]
    assert (c["세부사업"], c["구분"], c["신규"], c["걸린 곳"]) == ("신재생에너지전시관 운영", "시설·구입", "신규", "사업명")
    assert c["시설·구입"] == 10000
    assert bp.hits("안전시설물 정비", words, exc) == []
    assert bp.hits("자료관리시스템", words, exc) == []


def test_ocr_clean_and_page_heads():
    raw = ("부서: 가족지원과\n정책: 행복한 보육환경 조성\n단위: 보육의 공공성 강화      (단위:천원)\n"
           "행복한 보육환경 조성        25,.366,773     26,222,114     스855,341\n"
           "도        6,044,27/4\n근          15,000\n| ㄴㄴ ＊\n따라 03 사회보장적수혜금(지방재원)   75,600  127,800  스52,200\n"
           "(영유아보육료 지원(609명)\n")
    t = bp.ocr_clean(raw)
    assert "행복한 보육환경 조성 25,366,773 26,222,114 △855,341" in t
    assert "도 6,044,274" in t and "균 15,000" in t
    assert "03 사회보장적수혜금(지방재원) 75,600 127,800 △52,200" in t
    assert "○영유아보육료 지원(609명)" in t
    assert "ㄴㄴ" not in t
    assert bp._page_heads(t) == {"부서": "가족지원과", "정책": "행복한 보육환경 조성", "단위": "보육의 공공성 강화"}


def test_xlsx_control_characters(tmp_path):
    words, exc = bp.load_words()
    pr = bp.parse_standard([(30, STANDARD.replace("신재생에너지전시관 운영", "신재생에너지\x0b\ud800\uffff전시관 운영"))])
    r = {"file": "080_영덕_2026_예산서.pdf", "sido": "경상북도", "org": "영덕\x00군", "projects": pr}
    out = tmp_path / "x.xlsx"
    assert bp.write_xlsx([r], out, words, exc) == 1


def test_ocr_spaced_hangul_joined():
    raw = "부 서 : 가 족 지 원 과\n정 책 : 행 복 한 보 육 환 경\n단 위 : 보 육 ( 단 위 : 천 원 )\n- 시 간 선 택 153, 120 원\n시 24,750"
    c = bp.ocr_clean(raw)
    assert c.split("\n")[0] == "부서 : 가족지원과" and "시간선택 153,120 원" in c and c.endswith("시 24,750")
    assert bp._page_heads(c)["단위"].startswith("보육")
    assert bp.ocr_clean("부서: 가족 지원과") == "부서: 가족 지원과"  # 띄워 읽지 않은 쪽은 그대로


def test_ocr_slash_seven_triangle_space_and_code_fix():
    c = bp.ocr_clean("부모급여지원 3,905,032 3, 189,89/\n도 6,044,27/4\n보육의공공성강화 16,181,935 16,655,513 스 4/3,578\n"
                     "영유아보육료지원 7,194,428 8,239,555 △ 1,045,127")
    assert "3,189,897" in c and "도 6,044,274" in c  # 세 자리 묶음이 되는 쪽: 7 / 지움
    assert "16,655,513 △473,578" in c and "8,239,555 △1,045,127" in c
    assert bp.fix_code("208", "업무추진비") == "203" and bp.fix_code("308", "포상금") == "303"
    assert bp.fix_code("308", "자치단체등이전") == "308" and bp.fix_code("401", "알 수 없는 이름") == "401"
    pr = bp.parse_standard([(1, "부서: 가족지원과\n(단위:천원)\n보육지원 1,000 900 100\n208 업무추진비 1,000 900 100\n")])
    assert pr[0]["편성목"][0][:2] == ["203", "업무추진비"]


def test_unline_removes_table_lines_keeps_text():
    from PIL import Image, ImageDraw
    img = Image.new("L", (600, 200), 255)
    dr = ImageDraw.Draw(img)
    dr.line((10, 50, 590, 50), fill=0, width=2)    # 가로 표 선
    dr.line((300, 10, 300, 190), fill=0, width=2)   # 세로 표 선
    dr.rectangle((40, 80, 60, 100), fill=0)         # 글자 획(짧음)
    out = bp.unline(img)
    assert out.getpixel((200, 50)) == 255 and out.getpixel((300, 150)) == 255
    assert out.getpixel((50, 90)) == 0


def test_check_words_marked_for_review(tmp_path):
    """12/02 사용자 — 판단이 필요한 낱말(공연장 등)로만 걸린 후보는 '직접 확인', 권장 낱말이 같이 있으면 일반 후보"""
    words, exc = bp.load_words()
    check = bp.load_check()
    assert {"공연장", "수장고", "기획전"} <= check and "생태관" in words and "공연장" in words
    mk = lambda name: STANDARD.replace("신재생에너지전시관 운영", name).replace("전시관", "홍보물")
    r = {"file": "x.pdf", "sido": "", "org": "", "projects": bp.parse_standard([(30, mk("문화예술회관 공연장 개보수"))])}
    (c,) = bp.candidates(r, words, exc, check)
    assert c["확인"] == "직접 확인"
    r["projects"] = bp.parse_standard([(30, mk("공연장 내 전시실 조성"))])
    (c,) = bp.candidates(r, words, exc, check)
    assert c["확인"] == ""
    assert bp.hits("기획전략실 운영", words, exc) == [] and bp.hits("생태관광 활성화", words, exc) == []
    assert bp.write_xlsx([r], tmp_path / "x.xlsx", words, exc, check) == 1


def test_org_from_council_folder():
    from pathlib import Path
    assert bp._org(Path("첨부/서울특별시 서초구의회_2027년도 예산안/첨부1.pdf")) == ("서울특별시", "서울특별시 서초구")
    assert bp._org(Path("080_경상북도 영덕군_2026_예산서.pdf")) == ("경상북도", "경상북도 영덕군")
    assert bp._org(Path("받은 예산서/005_서울 성동구_2027년/세출예산사업명세서.pdf")) == ("서울", "서울 성동구")


def test_year_columns_from_council_folder(tmp_path):
    from openpyxl import load_workbook
    words, exc = bp.load_words()
    r = {"file": "첨부/서울특별시 노원구의회_2027년도 서울특별시 노원구 예산안/첨부2.pdf", "sido": "서울특별시",
         "org": "서울특별시 노원구", "projects": bp.parse_standard([(30, STANDARD)])}
    bp.write_xlsx([r], tmp_path / "x.xlsx", words, exc)
    head = [c.value for c in load_workbook(tmp_path / "x.xlsx")["지일 사업 후보"][1]]
    assert "2027" in head and "2026" in head and "2025" not in head


def test_garbled_text_page_goes_to_ocr():
    """12/03 곡성 — 글자는 있는데 글꼴 대응표가 깨져 한글이 하나도 안 나오는 쪽은 OCR 대상."""
    garbled = "\\^¦iy¦)*(.¦\\HI¦/V ~ a \\^+ q/iy% iy+ !oß ½i )*+ H^a 5 ? 4(. ()*+,-. ®²Ea lS¯U{ ?HI îß Ea " * 3
    assert bp.no_text(garbled)
    assert bp.no_text("- 97 -")
    normal = "부서: 인구정책과\n정책: 고용촉진 및 안정\n201 일반운영비 9,690 9,690 0\n01 사무관리비 9,690 9,690 0\n" * 3
    assert not bp.no_text(normal)
    # 숫자 위주 쪽(총괄표)도 한글 머리가 조금만 있으면 OCR 안 함
    assert not bp.no_text("세출 총괄 " + "1,234,567 2,345,678 " * 20)


def test_paddle_boxes_used_instead_of_tesseract(tmp_path, monkeypatch):
    import json
    import budget_projects as bp
    pdf = tmp_path / "시군구청" / "강원 원주시_2027 예산안.pdf"
    pdf.parent.mkdir()
    pdf.write_bytes(b"%PDF")
    d = pdf.parent / bp.OCR_DIR / pdf.stem
    d.mkdir(parents=True)
    (d / "p0001.json").write_text(json.dumps([{"t": "1,234", "s": 0.9, "b": [500, 100, 560, 120]},
                                               {"t": "202 여비", "s": 0.9, "b": [10, 102, 100, 122]}]), encoding="utf-8")
    got = bp.paddle_pages(pdf, [0])
    assert got and "202 여비 1,234" in got[0]
    assert bp.paddle_pages(pdf, [0, 1]) is None  # 다 안 읽었으면 Tesseract로
