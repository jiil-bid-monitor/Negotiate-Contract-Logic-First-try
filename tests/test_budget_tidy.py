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


def test_collect_copies_files_into_one_folder(tmp_path):
    _touch(tmp_path / "2027 예산안" / "158_울산 남구_2027년" / "01.pdf")
    _touch(tmp_path / "2027 예산안" / "158_울산 남구_2027년" / "sub" / "02.pdf")
    _touch(tmp_path / "2027 예산안" / "203_전남 보성군_2027년" / "screen_print.pdf")
    _touch(tmp_path / "2027 예산안" / "예산서_지일사업.xlsx", b"PK")
    assert bt.collect(tmp_path, "2027") == 0
    out = tmp_path / "2027 예산안 파일"
    assert sorted(x.name for x in out.iterdir()) == ["울산 남구_01.pdf", "울산 남구_sub_02.pdf"]
    assert (tmp_path / "2027 예산안" / "158_울산 남구_2027년" / "01.pdf").exists()  # 원본 그대로
