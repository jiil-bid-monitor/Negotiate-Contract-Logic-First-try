import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import clik_budget_bills as cb  # noqa: E402


def _pdf(p: Path, pages: int) -> None:
    from pypdf import PdfWriter
    p.parent.mkdir(parents=True, exist_ok=True)
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(100, 100)
    with open(p, "wb") as fh:
        w.write(fh)


def test_org_label():
    assert cb.org_label("서울특별시 서초구의회", "2027년도 예산안") == "서울 서초구"
    assert cb.org_label("충청남도의회", "2027년도 충청남도 세입세출예산안") == "충남 본청"
    assert cb.org_label("충청남도의회", "2027년도 충청남도교육비특별회계 세입·세출예산안") == "충남 교육청"
    assert cb.org_label("", "2027년도 예산안") == ""


def test_into_budget_folder_picks_budget_books_only(tmp_path, monkeypatch):
    out = tmp_path / "clik"
    to = tmp_path / "2027년도 예산안"
    rows = [{"의회": "서울특별시 서초구의회", "제목": "2027년도 서초구 예산안"},
            {"의회": "충청남도의회", "제목": "2027년도 충청남도교육비특별회계 예산안"},
            {"의회": "경기도 고양시의회", "제목": "2027년도 고양시 예산안"}]
    s = out / "첨부" / cb._safe("서울특별시 서초구의회_2027년도 서초구 예산안")
    _pdf(s / "표지.pdf", 2)                 # 의안 표지 — 짧아서 뺌
    _pdf(s / "사업명세서.pdf", 40)
    _pdf(s / "작년.pdf", 40)                # 첫 쪽이 2026 — 뺌
    e = out / "첨부" / cb._safe("충청남도의회_2027년도 충청남도교육비특별회계 예산안")
    _pdf(e / "예산서.pdf", 35)
    g = out / "첨부" / cb._safe("경기도 고양시의회_2027년도 고양시 예산안")
    _pdf(g / "예산서.pdf", 35)
    (to / "시군구청").mkdir(parents=True)
    (to / "시군구청" / "경기 고양시_2027 예산안.pdf").write_bytes(b"%PDF")  # 홈페이지에서 받은 것 — 그대로
    import budget_watch as bw
    monkeypatch.setattr(bw, "doc_years", lambda f: {"2026"} if Path(f).name == "작년.pdf" else set())
    assert cb.to_budget_folder(rows, out, "2027", str(to)) == 2
    from pypdf import PdfReader
    seo = to / "시군구청" / "서울 서초구_2027 예산안.pdf"
    assert seo.exists() and len(PdfReader(str(seo)).pages) == 40
    assert (to / "교육청" / "충남 교육청_2027 예산안.pdf").exists()
    assert (to / "시군구청" / "경기 고양시_2027 예산안.pdf").read_bytes() == b"%PDF"
    # 예산서 본문만 남김 — 표지·다른 해 PDF는 지우고, 표에 본문 이름
    assert sorted(f.name for f in s.iterdir()) == ["사업명세서.pdf"]
    assert rows[0]["예산서 본문"] == "사업명세서.pdf"


def test_bill_without_body_folder_removed(tmp_path):
    out = tmp_path / "clik"
    rows = [{"의회": "경기도 부천시의회", "제목": "2027년 예산안"}]
    f = out / "첨부" / cb._safe("경기도 부천시의회_2027년 예산안")
    _pdf(f / "첨부1.pdf", 2)
    (f / "첨부2.hwpx").write_bytes(b"x")
    assert cb.to_budget_folder(rows, out, "2027", str(tmp_path / "to")) == 0
    assert not f.exists() and rows[0]["예산서 본문"] == ""


def test_into_alone_runs_all_steps_in_budget_folder(tmp_path, monkeypatch):
    to = tmp_path / "2027년도 예산안"
    got = {}
    monkeypatch.setattr(cb, "_key", lambda: "k")
    monkeypatch.setattr(cb, "fetch", lambda *a, **k: [{"list": [], "detail": []}])
    monkeypatch.setattr(cb, "write_xlsx", lambda items, path: None)
    monkeypatch.setattr(cb, "write_rows", lambda rows, path: None)
    monkeypatch.setattr(cb, "download", lambda items, out: [{"의회": "", "제목": "", "받은 파일": ""}])
    monkeypatch.setattr(cb, "to_budget_folder", lambda rows, out, year, into: got.update(out=out, into=into))
    cb.main(["--into", str(to), "--year", "2027"])
    assert got["out"] == to / "_수집 작업" / "CLIK" and got["into"] == str(to)
    assert (to / "_수집 작업" / "CLIK" / "지방의회_2027예산안_원본.json").exists()
