"""예산서 PDF 폴더를 훑어 파일마다 서식을 가려 엑셀 한 장으로 정리한다 (2026-12-01 사용자 요청).

지역별 예산서(시·도, 시·군·구, 교육청, 중앙부처)로 내년 사업 예산을 보고 지일 사업이 있으면 영업하려는 일의 첫 단계 —
어떤 파일을 같은 방식으로 읽을 수 있는지 먼저 본다. 지금까지 본 서식:
  표준(e호조)   충북·영덕·부산 — '세 출 예 산 사 업 명 세 서', 머리 '부서ㆍ정책ㆍ단위(회계)ㆍ세부사업ㆍ편성목 | 예산액 | 전년도 | 비교증감'
  서울식        서울특별시 — 머리 '부서·정책·단위·세부 | 2025 | 2026 | 증감 | 예산과목 및 내역', 편성목 '(100-401-01)' (전년이 앞 칸)
  사업별 조서   공기업 특별회계(상수도·하수도) — '사 업 별 조 서'
  요약본        재정공시·한눈에 보는 예산 — 사업별 금액 없음

실행 (서버 PC, 저장소 폴더에서):
  py scripts\\budget_survey.py "C:\\Users\\HJE\\Desktop\\예산서"
  → 같은 폴더에 '예산서_서식정리.xlsx'. 중간에 끊겨도 다시 돌리면 이미 본 파일은 건너뜀(같은 폴더 '_서식정리_기록.json').
  하위 폴더까지 PDF를 모두 본다. --out 으로 결과 파일 경로, --workers 로 동시에 읽을 파일 수(기본: CPU 수 - 1).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

STANDARD_TITLE = re.compile(r"세\s*출\s*예\s*산\s*사\s*업\s*명\s*세\s*서")
STANDARD_HEAD = re.compile(r"부서\s*[ㆍ·]\s*정책\s*[ㆍ·]\s*단위\s*\(\s*회계\s*\)\s*[ㆍ·]\s*세부사업")
DEPT_LINE = re.compile(r"(?m)^\s*(?:실국\s*:.*)?부서\s*:\s*\S")
SEOUL_HEAD = re.compile(r"부서\s*[·ㆍ]\s*정책\s*[·ㆍ]\s*단위\s*[·ㆍ]\s*세부")
SEOUL_CODE = re.compile(r"\(\d{3}-\d{3}-\d{2}\)")
CHOSEO = re.compile(r"사\s*업\s*별\s*조\s*서")
SUMMARY = re.compile(r"재정\s*공시|한\s*눈\s*에\s*보\s*는|알\s*기\s*쉬\s*운|시민\s*을?\s*위한\s*예산|예산\s*개요")
SUMMARY_NAME = re.compile(r"재정공시|한눈에|알기쉬운|개요|요약|길라잡이")
SILGUK = re.compile(r"실국\s*:")
AMOUNT_ONLY = re.compile(r"^\s*[\d,]{3,}\s*$")
ITEM = re.compile(r"^\s*○")
CALC = re.compile(r"원\s*\*")
# 지일 사업 낱말 — 명세서 쪽에서 이 낱말이 든 줄 수(가늠용)
JIIL_WORDS = re.compile(r"박물관|체험관|과학관|전시관|기념관|홍보관|역사관|조형물|미디어아트|실감|놀이터|놀이시설|전시물|테마파크")
LINE_AMOUNT = re.compile(r"[\d,]{5,}")


def _pages(path: Path) -> list[str]:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(path))
    try:
        out = []
        for i in range(len(doc)):
            page = doc[i]
            tp = page.get_textpage()
            out.append(tp.get_text_range() or "")
            tp.close()
            page.close()
        return out
    finally:
        doc.close()


def classify_page(text: str) -> str:
    """쪽 하나의 종류 — 표준 / 서울식 / 조서 / 빈 쪽 / 기타."""
    if len(re.sub(r"\s", "", text)) < 40:
        return "빈 쪽"
    head = text[:600]
    if STANDARD_HEAD.search(head) or (STANDARD_TITLE.search(head) and DEPT_LINE.search(head)):
        return "표준"
    if SEOUL_HEAD.search(head) or len(SEOUL_CODE.findall(text)) >= 2:
        return "서울식"
    if CHOSEO.search(head):
        return "조서"
    return "기타"


def _ranges(nums: list[int]) -> str:
    """[1,2,3,7,8] → '1–3, 7–8' (쪽 번호는 1부터)."""
    if not nums:
        return ""
    out, start, prev = [], nums[0], nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        out.append(f"{start}–{prev}" if prev > start else str(start))
        start = prev = n
    out.append(f"{start}–{prev}" if prev > start else str(start))
    return ", ".join(out)


def survey(path: Path) -> dict:
    t0 = time.time()
    try:
        pages = _pages(path)
    except Exception as err:  # 깨진 PDF·암호 PDF
        return {"file": str(path), "error": f"{type(err).__name__}: {err}"[:300]}
    kinds = [classify_page(p) for p in pages]
    counts = {k: kinds.count(k) for k in ("표준", "서울식", "조서", "빈 쪽", "기타")}
    detail = [i for i, k in enumerate(kinds) if k in ("표준", "서울식")]

    # 같은 쪽이 두 번(충북 — 464~812쪽이 822~1170쪽에 그대로) — 머리 3줄을 뺀 본문으로 비교
    seen: dict[str, int] = {}
    dups: list[int] = []
    for i in detail:
        body = "\n".join(pages[i].split("\n")[3:]).strip()
        if len(body) < 200:
            continue
        h = hashlib.md5(body.encode("utf-8")).hexdigest()
        if h in seen:
            dups.append(i + 1)
        else:
            seen[h] = i

    std = [pages[i] for i, k in enumerate(kinds) if k == "표준"]
    silguk = sum(1 for p in std if SILGUK.search(p[:400]))
    # 산출내역 금액이 다음 줄에 오는 모양(영덕 — ○ 아래 '30,000,000원*1식'), 산출내역 기호 ○가 글자로 나오는지(부산은 안 나옴)
    items = sum(len([ln for ln in p.split("\n") if ITEM.match(ln)]) for p in std)
    calc = sum(len(CALC.findall(p)) for p in std)
    jiil = set()
    for i in detail:
        for ln in pages[i].split("\n"):
            s = ln.strip()
            if JIIL_WORDS.search(s) and LINE_AMOUNT.search(s):
                jiil.add(s)
    total_text = len(re.sub(r"\s", "", "".join(pages)))
    head_text = "".join(pages[:5])

    if total_text < 200 * max(1, len(pages) // 20):
        form = "못 읽음(그림 PDF — OCR 필요)"
    elif counts["표준"] >= 5 and counts["표준"] >= counts["서울식"]:
        form = "표준(e호조)"
    elif counts["서울식"] >= 5:
        form = "서울식"
    elif SUMMARY_NAME.search(path.name) or SUMMARY.search(head_text):
        form = "요약본(사업별 금액 없음)"
    elif counts["조서"] >= 5:
        form = "사업별 조서만"
    else:
        form = "확인 필요(새 서식)"

    notes = []
    if form.startswith("표준"):
        if not silguk:
            notes.append("실국 칸 없음(부서부터)")
        if items == 0:
            notes.append("○ 기호가 글자로 안 나옴 — 들여쓰기로 단계 가림")
        if calc > items * 0.5 and items:
            notes.append("산출근거 줄('…원*1식') — 금액이 다음 줄")
    if form == "서울식":
        notes.append("금액 칸 순서 전년·올해 (표준과 반대)")
    if counts["조서"]:
        notes.append(f"사업별 조서 {counts['조서']}쪽(공기업 특별회계 등)")
    if counts["표준"] and counts["서울식"]:
        notes.append(f"표준 {counts['표준']}쪽 + 서울식 {counts['서울식']}쪽 섞임")

    return {
        "file": str(path),
        "pages": len(pages),
        "form": form,
        "detail_pages": len(detail),
        "detail_range": _ranges([i + 1 for i in detail]),
        "dup_pages": len(dups),
        "dup_range": _ranges(dups),
        "blank_pages": counts["빈 쪽"],
        "other_pages": counts["기타"],
        "jiil_lines": len(jiil),
        "jiil_sample": " / ".join(sorted(jiil, key=lambda s: -len(s))[:5])[:400],
        "notes": " · ".join(notes),
        "seconds": round(time.time() - t0, 1),
    }


COLUMNS = [
    ("파일", "name"), ("폴더", "folder"), ("쪽 수", "pages"), ("서식", "form"), ("사업명세서 쪽 수", "detail_pages"),
    ("사업명세서 쪽", "detail_range"), ("중복 쪽 수", "dup_pages"), ("중복 쪽", "dup_range"), ("빈 쪽", "blank_pages"),
    ("그 밖의 쪽", "other_pages"), ("지일 낱말 줄 수", "jiil_lines"), ("지일 낱말 줄(일부)", "jiil_sample"),
    ("특이점", "notes"), ("오류", "error"), ("읽은 시간(초)", "seconds"),
]


def write_xlsx(rows: list[dict], root: Path, out: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "파일별 서식"
    ws.append([c for c, _ in COLUMNS])
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="DDEBF7")
    for r in sorted(rows, key=lambda r: r["file"]):
        p = Path(r["file"])
        r = {**r, "name": p.name, "folder": str(p.parent.relative_to(root)) if p.parent != root else ""}
        ws.append([r.get(k, "") for _, k in COLUMNS])
    widths = [42, 14, 7, 22, 9, 22, 8, 16, 7, 8, 9, 60, 40, 30, 8]
    for i, w in enumerate(widths):
        ws.column_dimensions[chr(65 + i)].width = w
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=cell.column in (6, 8, 12, 13, 14))
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions

    summary = wb.create_sheet("서식별 건수")
    summary.append(["서식", "파일 수", "쪽 수 합"])
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r.get("form") or "오류", []).append(r)
    for form, rs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        summary.append([form, len(rs), sum(r.get("pages") or 0 for r in rs)])
    summary.column_dimensions["A"].width = 30
    wb.save(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="예산서 PDF 폴더의 파일별 서식 정리")
    ap.add_argument("folder", help="예산서 PDF가 든 폴더(하위 폴더 포함)")
    ap.add_argument("--out", help="결과 엑셀 경로(기본: 그 폴더/예산서_서식정리.xlsx)")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    args = ap.parse_args(argv)

    root = Path(args.folder).expanduser().resolve()
    if not root.is_dir():
        print(f"폴더가 없습니다: {root}")
        return 1
    out = Path(args.out) if args.out else root / "예산서_서식정리.xlsx"
    cache_path = root / "_서식정리_기록.json"
    cache: dict[str, dict] = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cache = {}

    files = sorted(p for p in root.rglob("*") if p.suffix.lower() == ".pdf" and not p.name.startswith("~"))
    todo = [p for p in files if str(p) not in cache or "error" in cache[str(p)]]
    print(f"PDF {len(files)}개 — 새로 볼 것 {len(todo)}개 (동시에 {args.workers}개)")
    done = 0
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(survey, p): p for p in todo}
        for fut in as_completed(futs):
            p = futs[fut]
            try:
                r = fut.result()
            except Exception as err:
                r = {"file": str(p), "error": f"{type(err).__name__}: {err}"[:300]}
            cache[str(p)] = r
            done += 1
            print(f"[{done}/{len(todo)}] {p.name} — {r.get('form', '오류')}"
                  f"{'' if 'error' not in r else ' ' + r['error']}", flush=True)
            if done % 5 == 0 or done == len(todo):
                cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")

    rows = [cache[str(p)] for p in files if str(p) in cache]
    try:
        write_xlsx(rows, root, out)
    except PermissionError:
        out = out.with_name(out.stem + time.strftime("_%H%M%S") + out.suffix)
        write_xlsx(rows, root, out)
    print(f"완료 — {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
