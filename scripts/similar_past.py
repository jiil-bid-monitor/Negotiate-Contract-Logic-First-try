"""새 공고와 비슷한 과거 사업·RFP·참고 제안서를 과거 사업 폴더(jiil-past-contracts)에서 찾기.

2026-12-14 사용자 요청 — 화성시 산업안전 문화공간 공모(화성시 공고 제2026-4100호): 비슷한 사업 2~3개, 비슷한 RFP 2~3개,
참고 제안서 2~3개. **서버 PC에서 실행**(웹앱 싱크로율과 같은 과거 사업 폴더·같은 계산), 결과는 output/(공개 금지).

    py scripts/similar_past.py 공고문.hwpx 제안요청서.hwpx
    py scripts/similar_past.py 제안요청서.hwpx --title "화성시 산업안전 문화공간 조성사업 디자인 및 실시설계 용역" --top 3

계산: 넣은 공고 문서로 과업 프로필(분야·과업 태그)을 만들고 과거 사업마다 싱크로율(가중 코사인)을 구함 — 웹앱 카드의 싱크로율과 같음.
① 비슷한 사업 = 싱크로율 상위
② 비슷한 RFP = 과거 사업 폴더의 제안요청서·과업지시서 파일마다 그 파일 글로 다시 싱크로율 → 상위(사업당 1개)
③ 참고 제안서 = 과거 사업 폴더 안 제안서·발표 자료(PPT·PDF) 중 싱크로율 높은 사업의 것(폴더에 없으면 '없음')
결과 output/비슷한_과거사업.xlsx(시트 '비슷한 사업'·'비슷한 RFP'·'참고 제안서')와 화면 요약.

--rfp-root 폴더(2026-12-16 사용자 요청 — 노트북 구글 드라이브 '지일 17~26년도 사업'에서 비슷한 RFP 5개 정도와 판단 이유):
그 폴더 아래 제안요청서·과업지시서 이름의 파일을 모두 읽어 같은 계산으로 순위 → 사업 폴더마다 가장 비슷한 파일 하나,
판단 근거 = 겹친 과업 태그 + 그 RFP에서 그 과업을 잡은 원문 줄. 결과 output/비슷한_RFP_드라이브.xlsx.

    py scripts/similar_past.py 화성_제안요청서.hwpx 화성_공고문.hwpx --rfp-root "G:\내 드라이브\지일 17~26년도 사업" --top 5
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nego.attachments import extract_text  # noqa: E402
from nego.sync import PastIndex, default_jiil_repo  # noqa: E402

OUT = ROOT / "output"
DOC_EXT = {".pdf", ".hwp", ".hwpx", ".docx", ".pptx"}
RFP_NAME = re.compile(r"제안요청|과업지시|과업내용|과업\s*설명|RFP|규격서|시방", re.I)
PROPOSAL_NAME = re.compile(r"(?<!요청)제안서(?!\s*작성)|기술제안|발표|PT|프레젠테이션", re.I)
NOT_PROPOSAL = re.compile(r"제안요청|평가표|평가서|서식|양식|제출서류|접수증|가격제안|정량")
DEFAULT_TITLE = "화성시 산업안전 문화공간 조성사업 디자인 및 실시설계 용역"


def norm(s: str) -> str:
    return re.sub(r"[\s()\[\]_\-·.,]", "", s or "")


def read(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".")
    if ext == "pptx":
        from pptx import Presentation
        out = []
        for slide in Presentation(str(path)).slides:
            for sh in slide.shapes:
                if sh.has_text_frame:
                    out.append(sh.text_frame.text)
        return "\n".join(out)
    if ext == "pdf":
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(str(path))
        try:
            return "\n".join(doc[i].get_textpage().get_text_range() for i in range(min(len(doc), 300)))
        finally:
            doc.close()
    return extract_text(path.read_bytes(), ext)


def project_dirs(repo: Path) -> list[Path]:
    raw = repo / "docs" / "raw"
    base = raw if raw.exists() else repo
    out = []
    for year in sorted(base.iterdir()) if base.exists() else []:
        if year.is_dir() and re.fullmatch(r"\d{4}", year.name):
            out += [d for d in sorted(year.iterdir()) if d.is_dir()]
    return out


def match_dir(title: str, year, dirs: list[Path]) -> Path | None:
    """과거 실적 이름 → 사업 폴더(같은 연도 먼저, 이름 글자 겹침이 가장 큰 폴더)."""
    t = norm(title)
    best, best_s = None, 0.0
    for d in dirs:
        n = norm(d.name)
        if not n:
            continue
        common = sum(1 for i in range(len(n) - 1) if n[i:i + 2] in t) / max(1, len(n) - 1)
        if str(year or "") == d.parent.name:
            common += 0.15
        if common > best_s:
            best, best_s = d, common
    return best if best_s >= 0.45 else None


def files_in(d: Path) -> list[Path]:
    return [f for f in d.rglob("*") if f.is_file() and f.suffix.lower() in DOC_EXT and not f.name.startswith("~$")]


YEAR_DIR = re.compile(r"(?:19|20)\d{2}")


def project_of(root: Path, f: Path) -> tuple[str, str]:
    """(연도, 사업 폴더 이름) — 맨 위 폴더가 연도면 그 아래 폴더가 사업, 아니면 맨 위 폴더가 사업."""
    import unicodedata
    parts = [unicodedata.normalize("NFC", x) for x in f.relative_to(root).parts[:-1]]
    if not parts:
        return "", f.stem
    m = YEAR_DIR.search(parts[0])
    if m and len(parts) > 1 and len(norm(parts[0])) <= 12:
        return m.group(0), parts[1]
    m = YEAR_DIR.search(parts[0])
    return (m.group(0) if m else ""), parts[0]


def rank_folder_rfps(index, text: str, title: str, root: Path, top: int) -> int:
    tp = index._tp
    text = re.sub(r"^\s*===.*===\s*$", "", text or "", flags=re.M).replace("나라장터", "나라 조달시스템")
    mine = tp.build_profile([text, title], title=title)
    mine_tags = mine.tag_set()
    if not mine_tags:
        print("이 공고의 과업 프로필을 만들지 못했습니다.")
        return 1
    import os
    import unicodedata
    files, total, by_ext = [], 0, {}
    # 구글 드라이브 공유 폴더(바로가기)도 들어가게 followlinks, 맥에서 올린 파일 이름(자모 분리)은 NFC로 맞춰 비교
    for dirpath, _dirs, names in os.walk(root, followlinks=True):
        for name in names:
            total += 1
            f = Path(dirpath) / name
            ext = f.suffix.lower()
            by_ext[ext] = by_ext.get(ext, 0) + 1
            nfc = unicodedata.normalize("NFC", name)
            if ext in DOC_EXT and not nfc.startswith("~$") and RFP_NAME.search(nfc):
                files.append(f)
    top_ext = ", ".join(f"{e or '(없음)'} {n}" for e, n in sorted(by_ext.items(), key=lambda x: -x[1])[:8])
    print(f"폴더 안 파일 {total}개({top_ext}) · RFP 이름 파일 {len(files)}개 읽는 중 …")
    best: dict[tuple[str, str], dict] = {}
    failed = 0
    for n, f in enumerate(files, 1):
        if n % 20 == 0:
            print(f"  {n}/{len(files)}")
        try:
            old = tp.build_profile([read(f)], title=f.stem)
        except Exception:  # noqa: BLE001 — 못 읽는 파일은 건너뜀
            failed += 1
            continue
        if not old.tag_set():
            continue
        s = tp.similarity(mine, old, index._idf)
        key = project_of(root, f)
        if key in best and best[key]["유사도"] >= s:
            continue
        shared = sorted(mine_tags & old.tag_set())
        weight = getattr(tp, "FACET_WEIGHT", {})
        shared.sort(key=lambda k: (-weight.get(k.split("/", 1)[0], 0), k))
        lines, seen = [], set()
        for k in shared:
            line = (getattr(old, "evidence", {}).get(k) or "").strip()
            if line and line not in seen and not line.startswith("(사업명)"):
                seen.add(line)
                lines.append(f"[{k.split('/', 1)[1]}] {line[:120]}")
            if len(lines) >= 5:
                break
        best[key] = {"연도": key[0], "사업 폴더": key[1], "유사도": round(s, 3),
                     "겹친 과업": ", ".join(k.split("/", 1)[1] for k in shared[:12]),
                     "근거 원문": "\n".join(lines), "파일": unicodedata.normalize("NFC", f.name), "경로": str(f)}
    rows = sorted(best.values(), key=lambda r: -r["유사도"])
    for i, r in enumerate(rows, 1):
        r["순위"] = i
    OUT.mkdir(exist_ok=True)
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "비슷한 RFP"
    head = ["순위", "연도", "사업 폴더", "유사도", "겹친 과업", "근거 원문", "파일", "경로"]
    ws.append(head)
    for r in rows:
        ws.append([r[h] for h in head])
    for c in ws[1]:
        c.font, c.fill = Font(bold=True), PatternFill("solid", fgColor="EFEFEF")
    for row_ in ws.iter_rows(min_row=2):
        for c in row_:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws2 = wb.create_sheet("이 공고 과업")
    ws2.append(["분류", "과업 태그"])
    for facet, ts in mine.tags.items():
        ws2.append([facet, ", ".join(ts)])
    xlsx = OUT / "비슷한_RFP_드라이브.xlsx"
    try:
        wb.save(xlsx)
    except PermissionError:
        xlsx = OUT / "비슷한_RFP_드라이브_새로.xlsx"
        wb.save(xlsx)
    print(f"\n이 공고 과업: " + ", ".join(t for ts in mine.tags.values() for t in ts)[:200])
    print(f"읽은 RFP {len(files) - failed}개 · 못 읽음 {failed}개 · 사업 {len(rows)}개")
    for r in rows[:top]:
        print(f"\n{r['순위']}. {r['연도']} {r['사업 폴더']} — 유사도 {r['유사도']}")
        print(f"   파일: {r['파일']}")
        print(f"   겹친 과업: {r['겹친 과업']}")
        for line in r["근거 원문"].splitlines():
            print(f"   {line}")
    print(f"\n전체 목록 → {xlsx}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("docs", nargs="*", type=Path, help="새 공고 문서(공고문·제안요청서, hwp/hwpx/pdf/docx)")
    ap.add_argument("--title", default=DEFAULT_TITLE)
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--pool", type=int, default=15, help="RFP·제안서를 찾아볼 상위 사업 수")
    ap.add_argument("--rfp-root", type=Path, help="이 폴더 아래 RFP 파일을 모두 읽어 순위(과거 사업 폴더 대신)")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    index = PastIndex.load()
    if not index.available:
        print(index.error)
        return 2
    text = ""
    for p in a.docs:
        try:
            text += "\n" + read(p)
        except Exception as err:  # noqa: BLE001
            print(f"못 읽음: {p} ({err})")
    if not text.strip():
        print("공고 문서를 안 주거나 못 읽어 공고명만으로 계산합니다(정확도 낮음).")
    res = index.score(a.title, text, top=a.pool)
    if res["score"] is None:
        print("과업 프로필을 만들지 못했습니다.")
        return 1
    if a.rfp_root:
        return rank_folder_rfps(index, text, a.title, a.rfp_root, a.top)
    repo, dirs = default_jiil_repo(), project_dirs(default_jiil_repo())
    print(f"과거 사업 {len(index.projects)}건 · 폴더 {len(dirs)}개 · 이 공고 태그: "
          + ", ".join(t for ts in res["tags"].values() for t in ts)[:200])

    tp = index._tp
    mine = tp.build_profile([text, a.title], title=a.title)
    sims, rfps, props = [], [], []
    for row in res["top"]:
        d = match_dir(row["title"] or "", row.get("year"), dirs)
        sims.append({"순위": len(sims) + 1, "연도": row.get("year"), "사업명": row["title"], "싱크로율": row["score"],
                     "겹친 과업": ", ".join(row["shared"]), "폴더": str(d) if d else "(폴더 못 찾음)"})
        if not d:
            continue
        files = files_in(d)
        rfp_files = [f for f in files if RFP_NAME.search(f.name)]
        scored = []
        for f in rfp_files:
            try:
                old = tp.build_profile([read(f)], title=row["title"] or "")
            except Exception:  # noqa: BLE001 — 못 읽는 파일은 건너뜀
                continue
            scored.append((tp.similarity(mine, old, index._idf), str(f), f))
        if scored:
            s, _, f = max(scored)
            rfps.append({"연도": row.get("year"), "사업명": row["title"], "RFP 유사도": round(s, 3), "파일": f.name, "경로": str(f)})
        for f in files:
            if PROPOSAL_NAME.search(f.name) and not NOT_PROPOSAL.search(f.name):
                props.append({"연도": row.get("year"), "사업명": row["title"], "사업 싱크로율": row["score"], "파일": f.name, "경로": str(f)})
                break
    rfps.sort(key=lambda r: -r["RFP 유사도"])

    OUT.mkdir(exist_ok=True)
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    for i, (name, rows) in enumerate([("비슷한 사업", sims), ("비슷한 RFP", rfps), ("참고 제안서", props)]):
        ws = wb.active if i == 0 else wb.create_sheet()
        ws.title = name
        head = list(rows[0]) if rows else ["(없음)"]
        ws.append(head)
        for r in rows:
            ws.append([r.get(h, "") for h in head])
        for c in ws[1]:
            c.font, c.fill = Font(bold=True), PatternFill("solid", fgColor="EFEFEF")
        for row_ in ws.iter_rows(min_row=2):
            for c in row_:
                c.alignment = Alignment(wrap_text=True, vertical="top")
    xlsx = OUT / "비슷한_과거사업.xlsx"
    try:
        wb.save(xlsx)
    except PermissionError:
        xlsx = OUT / "비슷한_과거사업_새로.xlsx"
        wb.save(xlsx)

    def show(title, rows, keys):
        print(f"\n■ {title}")
        for r in rows[:a.top] or [{}]:
            print("  " + (" · ".join(str(r.get(k, "")) for k in keys) if r else "없음"))
    show("비슷한 사업", sims, ["연도", "사업명", "싱크로율", "겹친 과업"])
    show("비슷한 RFP", rfps, ["연도", "사업명", "RFP 유사도", "파일"])
    show("참고 제안서", props, ["연도", "사업명", "파일"])
    print(f"\n전체 목록 → {xlsx}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
