"""과거 사업 RFP를 사내 '공모 자료 검색 요청서'의 검색어 조합(5개 분류)으로만 순위 매기기.

2026-12-16 사용자 요청 — 화성시 산업안전 문화공간 공모(화성시 공고 제2026-4100호). 싱크로율(similar_past.py)은 계약 일반 항목
(심의·인허가·자문·보고회 등)까지 점수에 넣어, 요청서 검색어와 무관한 낱말로 순위가 갈렸음 → 요청서 검색어만으로 다시 셈.
**서버 PC에서 실행**, 결과는 output/(공개 금지).

    py scripts/rfp_keyword_rank.py                 # 기본: 과거 사업 폴더 jiil-past-contracts 의 제안요청서·과업지시서
    py scripts/rfp_keyword_rank.py --root "폴더"   # 다른 폴더(연도/사업 폴더 구조)
    py scripts/rfp_keyword_rank.py --top 10

셈법(요청서 표 그대로 — 검색어는 search_ref_docs.GROUPS):
- 사업마다 제안요청서·과업지시서 파일 글을 합침(서식·서약·법령·입찰 절차 줄은 뺌 — search_ref_docs.BOILER와 같음). 띄어쓰기 무시.
- 분류마다 괄호 안 낱말은 하나만 맞으면 되고(OR), 괄호끼리는 모두 맞아야 그 분류가 '맞음'(AND).
- 같은 줄 = 한 줄 안에서 그 분류의 괄호가 모두 맞은 경우(문서 여기저기 흩어져 맞은 것보다 근거가 강함).
- 순위: ① 맞은 분류 수 ② 같은 줄로 맞은 분류 수 ③ 맞은 분류의 낱말 등장 횟수 합.
- 근거: 분류마다 맞은 낱말(횟수)과 원문 한 줄(같은 줄이 있으면 그 줄).
결과 output/RFP_검색어_순위.xlsx (시트 '순위'·'분류별 근거').
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from search_ref_docs import BOILER, GROUPS, norm  # noqa: E402
from similar_past import DOC_EXT, RFP_NAME, project_dirs, read  # noqa: E402
from nego.sync import default_jiil_repo  # noqa: E402

OUT = ROOT / "output"
NG = {g: [[norm(w) for w in alt] for alt in parts] for g, parts in GROUPS.items()}


def rfp_files(d: Path) -> list[Path]:
    return [f for f in d.rglob("*") if f.is_file() and f.suffix.lower() in DOC_EXT and not f.name.startswith("~$")
            and RFP_NAME.search(unicodedata.normalize("NFC", f.name))]


def lines_of(text: str) -> list[tuple[str, str]]:
    """(원문 줄, 정규화 줄) — 서식·서약·법령·입찰 절차 줄은 뺌."""
    out = []
    for line in (text or "").splitlines():
        s = re.sub(r"\s+", " ", line).strip()
        if len(s) < 4 or BOILER.search(s):
            continue
        out.append((s, norm(s)))
    return out


def judge(lines: list[tuple[str, str]]) -> dict:
    whole = "\n".join(n for _, n in lines)
    res = {}
    for g, parts in NG.items():
        counts = [{GROUPS[g][k][i]: whole.count(w) for i, w in enumerate(alt) if w in whole} for k, alt in enumerate(parts)]
        ok = all(counts)
        same, sample = None, ""
        if ok:
            for raw, n in lines:
                if all(any(w in n for w in alt) for alt in parts):
                    same = raw
                    break
            if not same:
                for raw, n in lines:
                    if any(w in n for w in parts[0]):
                        sample = raw
                        break
        res[g] = {"ok": ok, "counts": counts, "same": same, "line": same or sample}
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, help="연도/사업 폴더 구조의 폴더(없으면 jiil-past-contracts)")
    ap.add_argument("--top", type=int, default=10)
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    if a.root:
        base = a.root
        dirs = [d for y in sorted(base.iterdir()) if y.is_dir() for d in sorted(y.iterdir()) if d.is_dir()]
    else:
        dirs = project_dirs(default_jiil_repo())
    print(f"사업 폴더 {len(dirs)}개")
    rows, detail, failed = [], [], 0
    for n, d in enumerate(dirs, 1):
        if n % 20 == 0:
            print(f"  {n}/{len(dirs)}")
        files = rfp_files(d)
        if not files:
            continue
        text = ""
        for f in files:
            try:
                text += "\n" + read(f)
            except Exception:  # noqa: BLE001 — 못 읽는 파일은 건너뜀
                failed += 1
        lines = lines_of(text)
        if not lines:
            continue
        r = judge(lines)
        oks = [g for g in GROUPS if r[g]["ok"]]
        same = [g for g in oks if r[g]["same"]]
        hits = sum(c for g in oks for slot in r[g]["counts"] for c in slot.values())
        name = unicodedata.normalize("NFC", d.name)
        year = unicodedata.normalize("NFC", d.parent.name)
        rows.append({"연도": year, "사업 폴더": name, "맞은 분류 수": len(oks), "같은 줄 분류 수": len(same),
                     "낱말 횟수": hits, "맞은 분류": ", ".join(g.split(". ", 1)[1] for g in oks),
                     "RFP 파일": "\n".join(unicodedata.normalize("NFC", f.name) for f in files), "경로": str(d)})
        for g in GROUPS:
            c = r[g]["counts"]
            words = " + ".join("/".join(f"{w}({k})" for w, k in slot.items()) or "—" for slot in c)
            detail.append({"연도": year, "사업 폴더": name, "분류": g, "맞음": "맞음" if r[g]["ok"] else "",
                           "같은 줄": "같은 줄" if r[g]["same"] else "", "괄호별 맞은 낱말(횟수)": words,
                           "원문 줄": (r[g]["line"] or "")[:300]})
    rows.sort(key=lambda x: (-x["맞은 분류 수"], -x["같은 줄 분류 수"], -x["낱말 횟수"]))
    for i, x in enumerate(rows, 1):
        x["순위"] = i
    rank = {(x["연도"], x["사업 폴더"]): x["순위"] for x in rows}
    detail.sort(key=lambda x: (rank[(x["연도"], x["사업 폴더"])], x["분류"]))

    OUT.mkdir(exist_ok=True)
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    for i, (title, data, head) in enumerate([
        ("순위", rows, ["순위", "연도", "사업 폴더", "맞은 분류 수", "같은 줄 분류 수", "낱말 횟수", "맞은 분류", "RFP 파일", "경로"]),
        ("분류별 근거", detail, ["연도", "사업 폴더", "분류", "맞음", "같은 줄", "괄호별 맞은 낱말(횟수)", "원문 줄"]),
    ]):
        ws = wb.active if i == 0 else wb.create_sheet()
        ws.title = title
        ws.append(head)
        for x in data:
            ws.append([x.get(h, "") for h in head])
        for c in ws[1]:
            c.font, c.fill = Font(bold=True), PatternFill("solid", fgColor="EFEFEF")
        for row_ in ws.iter_rows(min_row=2):
            for c in row_:
                c.alignment = Alignment(wrap_text=True, vertical="top")
    xlsx = OUT / "RFP_검색어_순위.xlsx"
    try:
        wb.save(xlsx)
    except PermissionError:
        xlsx = OUT / "RFP_검색어_순위_새로.xlsx"
        wb.save(xlsx)

    print(f"RFP 있는 사업 {len(rows)}개 · 못 읽은 파일 {failed}개")
    by = {}
    for x in detail:
        by.setdefault((x["연도"], x["사업 폴더"]), []).append(x)
    for x in rows[:a.top]:
        print(f"\n{x['순위']}. {x['연도']} {x['사업 폴더']} — 맞은 분류 {x['맞은 분류 수']}"
              f" (같은 줄 {x['같은 줄 분류 수']}) · 낱말 {x['낱말 횟수']}회")
        for y in by[(x["연도"], x["사업 폴더"])]:
            if y["맞음"]:
                print(f"   [{y['분류']}{' · 같은 줄' if y['같은 줄'] else ''}] {y['괄호별 맞은 낱말(횟수)']}")
                print(f"      {y['원문 줄'][:120]}")
    print(f"\n전체 → {xlsx}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
