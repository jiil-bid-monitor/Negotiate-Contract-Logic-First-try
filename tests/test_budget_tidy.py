import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import budget_tidy as bt  # noqa: E402


def _touch(p: Path, data: bytes = b"%PDF-1.4") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def test_tidy_moves_budgets_and_removes_leftovers(tmp_path):
    src = tmp_path / "받은 예산서"
    a = _touch(src / "158_울산 남구_2027년" / "01.pdf")
    _touch(src / "158_울산 남구_2027년" / "screen_print.pdf")
    _touch(src / "010_서울 중구_2027년" / "예산현황.brf")   # 점자만 — 폴더째 지움
    (src / "020_경기 포천시_2027년").mkdir()                 # 빈 폴더
    _touch(src / "고양_시험" / "x.pdf")                       # 이름 모양이 다름
    _touch(src / "예산서_지일사업.xlsx", b"PK")
    _touch(src / "예산서_지일사업_101112.xlsx", b"PK")
    _touch(src / "메모.txt", b"x")
    (src / "_사업추출_기록.json").write_text(json.dumps(
        {str(a): {"file": str(a), "projects": [1]}, str(src / "고양_시험" / "x.pdf"): {"file": "x"}}), encoding="utf-8")
    _touch(tmp_path / "예산서_2027_자동수집.xlsx", b"PK")
    _touch(tmp_path / "예산서_2027_자동수집_101112.xlsx", b"PK")
    _touch(tmp_path / "_진단" / "a" / "기록.txt", b"x")

    p = bt.plan(tmp_path, "2027")
    assert not (tmp_path / "2027 예산안").exists()  # 보여 주기만으로는 안 바뀜
    assert bt.apply(p) == 0

    dst = tmp_path / "2027 예산안"
    new = dst / "158_울산 남구_2027년" / "01.pdf"
    assert new.exists() and not (dst / "158_울산 남구_2027년" / "screen_print.pdf").exists()
    assert sorted(x.name for x in dst.iterdir()) == [
        "158_울산 남구_2027년", "_사업추출_기록.json", "예산서_2027_자동수집.xlsx", "예산서_지일사업.xlsx"]
    cache = json.loads((dst / "_사업추출_기록.json").read_text(encoding="utf-8"))
    assert cache == {str(new): {"file": str(new), "projects": [1]}}
    assert not (tmp_path / "_진단").exists()
    assert not (tmp_path / "예산서_2027_자동수집_101112.xlsx").exists()
    assert sorted(x.name for x in src.iterdir()) == ["메모.txt"]  # 모르는 파일만 남음


def _pdf(p: Path, pages: int) -> Path:
    from pypdf import PdfWriter
    p.parent.mkdir(parents=True, exist_ok=True)
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(100, 100)
    with open(p, "wb") as fh:
        w.write(fh)
    return p


def test_collect_one_budget_per_region_merging_split_pdfs(tmp_path):
    from pypdf import PdfReader
    b = tmp_path / "2027 예산안" / "203_전남 보성군_2027년"
    _pdf(b / "10.pdf", 2)
    _pdf(b / "9.pdf", 1)          # 이름 숫자 순서(9 → 10)
    _pdf(b / "sub" / "40.pdf", 3)
    _touch(b / "깨짐.pdf", b"not a pdf")
    _touch(b / "screen_print.pdf")
    _pdf(tmp_path / "2027 예산안" / "158_울산 남구_2027년" / "01.pdf", 4)
    _touch(tmp_path / "2027 예산안" / "예산서_지일사업.xlsx", b"PK")
    _pdf(tmp_path / "받은 예산서" / "203_전남 보성군_2027년" / "옛.pdf", 1)  # 같은 기관이 '받은 예산서'에도 — 무시
    _touch(tmp_path / "2027 예산안 파일" / "전남 보성군_2027 예산안_10.pdf")  # 예전 --collect가 낱개로 복사한 것
    _touch(tmp_path / "2027 예산안 파일" / "전남 보성군_2027_예산안.pdf")  # 손으로 넣은 파일 — 그대로
    assert bt.collect(tmp_path, "2027") == 0
    out = tmp_path / "2027 예산안 파일"
    assert sorted(x.name for x in out.iterdir()) == [
        "울산 남구_2027 예산안.pdf", "전남 보성군_2027 예산안.pdf", "전남 보성군_2027 예산안_깨짐.pdf", "전남 보성군_2027_예산안.pdf"]
    r = PdfReader(str(out / "전남 보성군_2027 예산안.pdf"))
    assert len(r.pages) == 6
    assert [o.title for o in r.outline] == ["9.pdf", "10.pdf", "sub/40.pdf"] or \
        [o.title for o in r.outline] == ["9.pdf", "10.pdf", "sub\\40.pdf"]
    assert len(PdfReader(str(out / "울산 남구_2027 예산안.pdf")).pages) == 4
    assert (b / "10.pdf").exists()  # 원본 그대로


def test_year_from_first_page_text():
    import budget_watch as bw
    assert bw.years_in_text("세 출 예 산 사 업 명 세 서 2026년도 본예산 일반회계") == {"2026"}
    assert bw.years_in_text("2027 년도 세출예산사업명세서(안)") == {"2027"}
    assert bw.years_in_text("2027회계연도 일반회계 예산안") == {"2027"}
    assert bw.years_in_text("2025. 12. 31. 기준 단위:천원") == set()


def test_check_year_and_collect_drop_other_year(tmp_path, monkeypatch, capsys):
    b = tmp_path / "2027 예산안" / "203_전남 보성군_2027년"
    _pdf(b / "08.pdf", 1)
    _pdf(b / "09.pdf", 1)
    n = tmp_path / "2027 예산안" / "158_울산 남구_2027년"
    _pdf(n / "01.pdf", 2)
    _pdf(n / "02.pdf", 1)
    years = {"08.pdf": {"2026"}, "09.pdf": {"2026"}, "01.pdf": {"2027"}, "02.pdf": set()}
    monkeypatch.setattr(bt.bw, "doc_years", lambda f: years[Path(f).name])
    _touch(tmp_path / "2027 예산안 파일" / "전남 보성군_2027 예산안.pdf")  # 예전에 잘못 만든 통합본
    assert bt.check_year(tmp_path, "2027") == 0
    out = capsys.readouterr().out
    assert "전남 보성군 — 0 · 2 · 0  ⚠" in out and "울산 남구 — 1 · 0 · 1" in out
    assert bt.collect(tmp_path, "2027") == 0
    assert sorted(x.name for x in (tmp_path / "2027 예산안 파일").iterdir()) == ["울산 남구_2027 예산안.pdf"]
    assert bt.plan(tmp_path, "2027")["delete"] == [b]  # 정리된 폴더도 — 다른 해만 있는 지역은 폴더째
    src = tmp_path / "받은 예산서" / "203_전남 보성군_2027년"
    _pdf(src / "08.pdf", 1)
    assert bt.plan(tmp_path, "2027")["delete"] == [src, b]


def test_crawler_rejects_other_year_pdf(tmp_path, monkeypatch):
    import budget_crawl as bc
    monkeypatch.setattr(bc.bw, "doc_years", lambda raw: {"2026"})
    raw = b"%PDF-1.4\n" + b"x" * 100 + b"\n%%EOF"
    got, bad = [], []
    bc._save_bytes("08.pdf", raw, tmp_path / "f", "2027", got, bad)
    assert got == [] and bad == ["08.pdf (다른 연도 2026)"]
    monkeypatch.setattr(bc.bw, "doc_years", lambda raw: set())  # 그림 PDF — 못 읽으면 받음
    bc._save_bytes("09.pdf", raw, tmp_path / "f", "2027", got, bad)
    assert got == ["09.pdf"]


def test_collect_into_category_folders(tmp_path):
    src = tmp_path / "받은 예산서"
    _pdf(src / "301_서울 교육청_2027년" / "a.pdf", 1)
    _pdf(src / "317_제주 교육청_2027년" / "1.pdf", 1)
    _pdf(src / "317_제주 교육청_2027년" / "2.pdf", 1)
    _touch(src / "401_중앙 문화체육관광부_2027년" / "사업설명자료(1권).hwpx", b"PK")
    _touch(src / "401_중앙 문화체육관광부_2027년" / "사업설명자료(2권).hwpx", b"PK")
    _touch(tmp_path / "열린재정_2027_세부사업.xlsx", b"PK")
    _touch(tmp_path / "열린재정_2027_사업설명자료" / "문화체육관광부_국립체육박물관 건립.hwpx", b"PK")
    _touch(tmp_path / "열린재정_2027_사업설명자료" / "_창_원문" / "a.html", b"x")
    to = tmp_path / "2027년도 예산안"
    _touch(to / "중앙부처" / "문화체육관광부_2027 예산안_옛것.hwpx", b"PK")  # 예전에 중앙부처 바로 아래 둔 것
    assert bt.collect(tmp_path, "2027", str(to)) == 0
    assert sorted(x.name for x in (to / "교육청").iterdir()) == ["서울 교육청_2027 예산안.pdf", "제주 교육청_2027 예산안.pdf"]
    assert sorted(x.name for x in (to / "중앙부처").iterdir()) == ["부처 사업설명자료", "열린재정 사업설명자료", "열린재정_2027_세부사업.xlsx"]
    assert sorted(x.name for x in (to / "중앙부처" / "부처 사업설명자료").iterdir()) == [
        "문화체육관광부_2027 예산안_사업설명자료(1권).hwpx", "문화체육관광부_2027 예산안_사업설명자료(2권).hwpx"]
    assert [x.name for x in (to / "중앙부처" / "열린재정 사업설명자료").iterdir()] == ["문화체육관광부_국립체육박물관 건립.hwpx"]


def test_final_budget_replaces_draft_names():
    from pathlib import Path
    import budget_tidy as bt
    b = Path("/x/001_서울 중구_2027년")
    fs = [b / "2027년도 예산(안).pdf", b / "2027년도 본예산 세입세출예산서.pdf", b / "2027 예산안 사업명세서.pdf"]
    assert [f.name for f in bt.drafts_replaced(fs, b)] == ["2027년도 예산(안).pdf", "2027 예산안 사업명세서.pdf"]
    assert bt.drafts_replaced([b / "2027년도 예산(안).pdf", b / "08.pdf"], b) == []  # 확정이 없으면 그대로
