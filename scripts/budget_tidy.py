"""받은 예산안을 한 폴더로 모으고 필요 없는 수집 자료를 지움.

    py scripts/budget_tidy.py "…\\2027게시확인"            # 무엇을 옮기고 지울지 보여 주기만
    py scripts/budget_tidy.py "…\\2027게시확인" --apply    # 실제로 옮기고 지움
    py scripts/budget_tidy.py "…\\2027게시확인" --collect  # 기관마다 예산안 하나(나뉜 PDF는 통합본)를 '2027 예산안 파일' 한 폴더로

'받은 예산서/번호_지역 기관_2027년/'(budget_crawl.py) 중 파일이 있는 곳만 '2027 예산안/'으로 옮김(폴더 이름 그대로 —
budget_projects.py가 폴더 이름으로 기관·연도를 읽음). 결과 엑셀 두 개도 그 안으로, 후보 뽑기 기록(_사업추출_기록.json)은
새 경로로 고쳐 옮김(다시 돌려도 PDF를 다시 읽지 않음).
지우는 것: 파일 없는 기관 폴더, 이름 모양이 다른 폴더(시험·다른 연도), 점자(.brf)·화면 저장(screen_print)·받다 만 파일,
'_진단' 폴더, 시각이 붙은 결과 엑셀 사본. 모르는 파일은 지우지 않고 '그대로 둠'으로 알림.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

JUNK_NAME = re.compile(r"(\.brf|\.crdownload|\.part|\.tmp)$|^screen_print|^~\$", re.I)
KNOWN_SRC_FILES = {"_사업추출_기록.json", "_서식정리_기록.json"}


def plan(root: Path, year: str) -> dict:
    src = root / "받은 예산서"
    dst = root / f"{year} 예산안"
    folder = re.compile(rf"^\d+_.+_{year}년$")
    p: dict = {"src": src, "dst": dst, "move": [], "delete": [], "keep": []}
    if src.is_dir():
        for d in sorted(src.iterdir()):
            if d.is_dir():
                files = [f for f in d.rglob("*") if f.is_file()]
                good = [f for f in files if not JUNK_NAME.search(f.name)]
                if folder.match(d.name) and good:
                    p["move"] += [(f, dst / f.relative_to(src)) for f in good]
                    p["delete"] += [f for f in files if f not in good]
                else:
                    p["delete"].append(d)
            elif d.name == "예산서_지일사업.xlsx":
                p["move"].append((d, dst / d.name))
            elif d.name in KNOWN_SRC_FILES or re.match(r"^예산서_지일사업_\d{6}\.xlsx$", d.name):
                p["delete"].append(d)  # 후보 뽑기 기록은 새 경로로 고쳐 옮긴 뒤 지움(apply)
            else:
                p["keep"].append(d)
    main_xlsx = root / f"예산서_{year}_자동수집.xlsx"
    if main_xlsx.exists():
        p["move"].append((main_xlsx, dst / main_xlsx.name))
    p["delete"] += sorted(root.glob(f"예산서_{year}_자동수집_*.xlsx"))
    if (root / "_진단").is_dir():
        p["delete"].append(root / "_진단")
    return p


def _size(x: Path) -> int:
    if x.is_file():
        return x.stat().st_size
    return sum(f.stat().st_size for f in x.rglob("*") if f.is_file())


def show(p: dict) -> None:
    orgs = sorted({f.relative_to(p["src"]).parts[0] for f, _ in p["move"] if p["src"] in f.parents})
    print(f"옮길 곳: {p['dst']}")
    print(f"  예산안 {len(orgs)}곳 · 파일 {len(p['move'])}개")
    for o in orgs:
        n = sum(1 for f, _ in p["move"] if p["src"] in f.parents and f.relative_to(p["src"]).parts[0] == o)
        print(f"    {o} — {n}개")
    for f, _ in p["move"]:
        if p["src"] not in f.parents:
            print(f"    {f.name}")
    mb = sum(_size(x) for x in p["delete"]) / 1e6
    print(f"지울 것 {len(p['delete'])}개 ({mb:,.1f}MB)")
    for x in p["delete"]:
        print(f"    {'[폴더] ' if x.is_dir() else ''}{x}")
    for x in p["keep"]:
        print(f"그대로 둠(모르는 파일): {x}")


def _cache(p: dict) -> None:
    old = p["src"] / "_사업추출_기록.json"
    if not old.exists():
        return
    try:
        cache = json.loads(old.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    moved = {str(f): str(t) for f, t in p["move"]}
    new = {}
    for k, r in cache.items():
        if k in moved:
            r = dict(r, file=moved[k]) if "file" in r else r
            new[moved[k]] = r
    p["dst"].mkdir(parents=True, exist_ok=True)
    (p["dst"] / old.name).write_text(json.dumps(new, ensure_ascii=False), encoding="utf-8")


def apply(p: dict) -> int:
    fail = 0
    _cache(p)
    for f, t in p["move"]:
        try:
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), str(t))
        except OSError as e:
            fail += 1
            print(f"못 옮김: {f} — {e}")
    for x in p["delete"]:
        try:
            shutil.rmtree(x) if x.is_dir() else x.unlink(missing_ok=True)
        except OSError as e:
            fail += 1
            print(f"못 지움: {x} — {e}")
    if p["src"].is_dir():  # 옮기고 남은 빈 폴더
        for d in sorted((d for d in p["src"].rglob("*") if d.is_dir()), key=lambda d: -len(d.parts)):
            try:
                d.rmdir()
            except OSError:
                pass
        try:
            p["src"].rmdir()
        except OSError:
            pass
    return fail


def _natural(path: Path) -> list:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", str(path).lower())]


def _merge(pdfs: list[Path], target: Path, base: Path) -> list[Path]:
    """여러 PDF를 순서대로 이어 한 파일로 — 원래 파일 이름을 책갈피로. 못 읽은 파일 목록을 돌려줌."""
    from pypdf import PdfWriter
    w = PdfWriter()
    bad = []
    for f in pdfs:
        try:
            w.append(str(f), outline_item=str(f.relative_to(base)))
        except Exception:  # 깨지거나 잠긴 PDF — 통합본에서 빼고 따로 복사
            bad.append(f)
    if len(bad) < len(pdfs):
        tmp = target.with_suffix(".tmp")
        with open(tmp, "wb") as fh:
            w.write(fh)
        tmp.replace(target)
    return bad


def collect(root: Path, year: str) -> int:
    """기관마다 예산안을 '{연도} 예산안 파일/' 한 폴더에 하나씩 — 여러 PDF로 나뉜 곳(보성 등)은 이어 붙인 통합본
    '전남 보성군_2027 예산안.pdf'(원래 파일 이름이 책갈피), 한 파일인 곳은 그대로 복사. PDF가 아닌 파일·못 읽은 PDF는
    '기관_원래이름'으로 따로. 정리 전('받은 예산서')·후('{연도} 예산안') 어느 쪽에서든, 원본은 그대로."""
    folder = re.compile(rf"^\d+_(.+)_{year}년$")
    out = root / f"{year} 예산안 파일"
    n = fail = 0
    for base in (root / f"{year} 예산안", root / "받은 예산서"):
        if not base.is_dir():
            continue
        for d in sorted(x for x in base.iterdir() if x.is_dir()):
            m = folder.match(d.name)
            if not m:
                continue
            org = m.group(1)
            files = sorted((x for x in d.rglob("*") if x.is_file() and not JUNK_NAME.search(x.name)), key=_natural)
            pdfs = [f for f in files if f.suffix.lower() == ".pdf"]
            extra = [f for f in files if f not in pdfs]
            if not files:
                continue
            out.mkdir(parents=True, exist_ok=True)
            target = out / f"{org}_{year} 예산안.pdf"
            try:
                if len(pdfs) == 1:
                    shutil.copy2(pdfs[0], target)
                elif pdfs:
                    newest = max(f.stat().st_mtime for f in pdfs)
                    if not (target.exists() and target.stat().st_mtime >= newest):
                        extra += _merge(pdfs, target, d)
                keep = {target.name} | {f"{org}_{'_'.join(f.relative_to(d).parts)}" for f in extra}
                for f in extra:
                    shutil.copy2(f, out / f"{org}_{'_'.join(f.relative_to(d).parts)}")
                for old in out.glob(f"{org}_*"):  # 예전 --collect가 낱개로 복사해 둔 파일
                    if old.name not in keep:
                        old.unlink()
                n += 1
                print(f"  {org} — {len(pdfs)}개 PDF{' → 통합본' if len(pdfs) > 1 else ''}"
                      f"{f' · 따로 {len(extra)}개' if extra else ''}")
            except OSError as e:
                fail += 1
                print(f"못 만듦: {org} — {e}")
    print(f"{out} — {n}곳{' · 실패 ' + str(fail) + '곳(열려 있는 파일은 닫고 다시)' if fail else ''}")
    return 1 if fail else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="받은 예산안을 한 폴더로 모으고 필요 없는 수집 자료 지우기")
    ap.add_argument("folder", help="budget_crawl.py 결과 폴더(안에 '받은 예산서')")
    ap.add_argument("--year", default="2027")
    ap.add_argument("--apply", action="store_true", help="실제로 옮기고 지움(없으면 보여 주기만)")
    ap.add_argument("--collect", action="store_true", help="기관마다 예산안 하나(나뉜 PDF는 통합본)를 '연도 예산안 파일' 한 폴더로")
    a = ap.parse_args(argv)
    root = Path(a.folder)
    if a.collect:
        return collect(root, a.year)
    if not (root / "받은 예산서").is_dir() and not (root / f"{a.year} 예산안").is_dir():
        print(f"'받은 예산서' 폴더가 없습니다: {root}")
        return 1
    p = plan(root, a.year)
    show(p)
    if not a.apply:
        print("\n보여 주기만 했습니다. 실제로 하려면 끝에 --apply")
        return 0
    fail = apply(p)
    print(f"\n완료{' — 실패 ' + str(fail) + '개(열려 있는 파일은 닫고 다시)' if fail else ''}")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
