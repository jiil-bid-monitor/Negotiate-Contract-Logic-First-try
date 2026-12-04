"""한글(.hwp·.hwpx) 여러 개를 PDF로 바꿔 한 파일로 이음 — 서버 PC(한컴오피스 설치)에서 (2026-12-04 사용자 요청: 문체부 사업설명자료 3권 → '문화체육관광부_2027 예산안.pdf').

  py scripts\\hwp_to_pdf.py "결과.pdf" 파일1.hwpx 파일2.hwpx …   (파일 대신 폴더를 주면 그 안 한글 파일 전부, 이름 숫자 순)
  처음 한 번: py -m pip install pywin32

한컴오피스를 프로그램으로 열어(HWPFrame.HwpObject) 파일마다 PDF로 저장한 뒤 이름 순으로 이어 붙임 — 원래 파일 이름이 책갈피.
한글이 '파일에 접근하려는 시도' 창을 띄우면 '모두 허용'. 원본 한글 파일은 그대로 둠, 중간 PDF는 지움.
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path


def _natural(p: Path):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", p.name)]


def hwp_files(args: list[str]) -> list[Path]:
    out: list[Path] = []
    for a in args:
        p = Path(a)
        if p.is_dir():
            out += sorted((f for f in p.iterdir() if f.suffix.lower() in (".hwp", ".hwpx") and not f.name.startswith("~$")), key=_natural)
        elif p.suffix.lower() in (".hwp", ".hwpx"):
            out.append(p)
    return out


def to_pdf(files: list[Path], tmp: Path) -> list[tuple[Path, Path]]:
    import win32com.client as win32

    hwp = win32.gencache.EnsureDispatch("HWPFrame.HwpObject")
    try:
        try:
            hwp.RegisterModule("FilePathCheckDLL", "FilePathCheckerModule")  # 보안 모듈이 있으면 확인 창 없이
        except Exception:  # noqa: BLE001
            pass
        hwp.XHwpWindows.Item(0).Visible = False
        done = []
        for i, f in enumerate(files, 1):
            pdf = tmp / f"{i:03d}.pdf"
            print(f"  [{i}/{len(files)}] {f.name}")
            hwp.Open(str(f.resolve()), "HWPX" if f.suffix.lower() == ".hwpx" else "HWP", "forceopen:true")
            hwp.SaveAs(str(pdf), "PDF")
            hwp.Clear(1)
            done.append((f, pdf))
        return done
    finally:
        hwp.Quit()


def merge(parts: list[tuple[Path, Path]], target: Path) -> int:
    from pypdf import PdfReader, PdfWriter

    w = PdfWriter()
    for src, pdf in parts:
        start = len(w.pages)
        for page in PdfReader(str(pdf)).pages:
            w.add_page(page)
        w.add_outline_item(src.stem, start)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "wb") as fh:
        w.write(fh)
    return len(w.pages)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2:
        print(__doc__)
        return 2
    target, files = Path(argv[0]), hwp_files(argv[1:])
    if not files:
        print("한글 파일이 없습니다")
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        pages = merge(to_pdf(files, Path(tmp)), target)
    print(f"완료 — 한글 {len(files)}개 → {target} ({pages}쪽)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
