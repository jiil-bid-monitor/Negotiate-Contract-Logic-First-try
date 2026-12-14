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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("docs", nargs="*", type=Path, help="새 공고 문서(공고문·제안요청서, hwp/hwpx/pdf/docx)")
    ap.add_argument("--title", default=DEFAULT_TITLE)
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--pool", type=int, default=15, help="RFP·제안서를 찾아볼 상위 사업 수")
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
