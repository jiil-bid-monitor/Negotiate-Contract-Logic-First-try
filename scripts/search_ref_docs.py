"""화성시 산업안전 문화공간 공모(화성시 공고 제2026-4100호) — 과거 사업 자료에서 참고 사업·정량평가 실적 후보 찾기.

2026-12-14 사용자 요청(사내 '공모 자료 검색 요청서'). **서버 PC에서 실행**, 결과는 output/(회사 자료 — 저장소에 올리지 않음).

    py scripts/search_ref_docs.py                                   # 기본: 과거 사업 폴더 jiil-past-contracts(JIIL_REPO) 본문 전부
    py scripts/search_ref_docs.py --root "\\\\jiilserver"                # 지일서버 공유 폴더 전부(서버 이름만 주면)
    py scripts/search_ref_docs.py --root "D:\\자료" --root "\\\\jiilserver\\001 ..."   # 폴더 여럿
    py scripts/search_ref_docs.py --all-body                        # 제안서가 아닌 문서도 본문까지 읽기(오래 걸림)

찾는 법(요청서 그대로): 파일명·폴더명 + 제안서 본문(목차 포함). 괄호 안 낱말은 하나만 맞으면 되고(OR), 괄호끼리는 모두(AND).
띄어쓰기는 무시(실시설계 = 실시 설계), 영문은 대소문자 무시. PDF·PPT는 쪽(슬라이드)마다 봐서 '같은 쪽에 모두 나온 쪽'을 적음.
과거 사업 폴더는 본문을 모두 읽고, --root로 준 폴더는 경로에 제안·발표·PT가 든 문서만 본문(나머지는 이름만). 읽은 결과는 output/ref_search_cache.jsonl —
다시 실행하면 바뀌지 않은 파일은 다시 읽지 않음.

결과 output/화성_참고자료_검색.xlsx
  참고 제안서 — 사업 폴더마다 한 줄: 선정 여부(폴더·파일 이름의 당선·선정·미선정 등으로 짐작), 맞은 분류, 참고 쪽, 경로
  문서별 — 맞은 문서 전부(분류·쪽·직접 연관어)
  실적 후보 — 공사수주현황 엑셀에서 공고일 전 5년 안 준공 · 5,000만원 이상 · 용역(또는 설계·디자인 이름), 증빙 파일 후보 경로
최종 판단(참고할 만한지, 실적 인정 여부)은 사람이 함.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "output"

GROUPS = {
    "1. 산업안전·추모": [["산업안전", "산업재해", "산재", "노동자", "근로자"], ["추모", "기억", "기념", "치유", "안전문화"],
                     ["공간", "디자인", "조성", "설계"]],
    "2. 야외 추모·휴식": [["추모공간", "기억공간", "추모공원", "기념공간", "위령", "메모리얼"], ["야외", "공원", "광장", "쉼터", "정원", "조경"]],
    "3. 공간 동선·연출": [["공공디자인", "환경디자인", "공간특화", "경관개선"],
                      ["스토리텔링", "안내체계", "보행동선", "상징조형물", "사인", "데크", "경관조명"]],
    "4. 통로·보행 안전": [["CPTED", "셉테드", "범죄예방디자인", "안심길", "보행환경개선", "무장애", "유니버설디자인"],
                      ["통로", "보행로", "공공공간", "어린이집", "야간조명", "실시설계"]],
    "5. 설계·유지관리": [["공공공간", "공공디자인", "조경", "조형물"],
                     ["주민참여", "의견수렴", "실시설계", "시방서", "공사비", "유지관리", "구조안전성"]],
}
DIRECT = ["아리셀", "화일약품", "화성", "화산동", "근로자종합복지관"]
DOC_EXT = {".pdf", ".hwp", ".hwpx", ".pptx", ".docx"}
BODY_PATH = re.compile(r"제안|발표|PT|ppt", re.I)
WIN = re.compile(r"당선|선정|낙찰|우선협상|수주|최종")
LOSE = re.compile(r"미선정|탈락|불합격|낙선")
SKIP_DIR = re.compile(r"^(\$RECYCLE|#recycle|@eaDir|System Volume)", re.I)
MAX_BYTES = 300 * 1024 * 1024
MAX_PAGES = 400


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


NGROUPS = {g: [[norm(w) for w in alt] for alt in parts] for g, parts in GROUPS.items()}
NDIRECT = [norm(w) for w in DIRECT]


def hit_groups(text: str) -> dict[str, list[str]]:
    """정규화 글 → {분류: 맞은 낱말들} (모든 괄호가 맞은 분류만)."""
    out = {}
    for g, parts in NGROUPS.items():
        words = []
        for k, alt in enumerate(parts):
            got = [GROUPS[g][k][i] for i, w in enumerate(alt) if w in text]
            if not got:
                break
            words += got
        else:
            out[g] = words
    return out


def pages_of(path: Path) -> list[str]:
    """문서 → 쪽마다 글(PDF·PPT는 쪽별, 한글·워드는 통째로 한 쪽)."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(str(path))
        try:
            out = []
            for i in range(min(len(doc), MAX_PAGES)):
                tp = doc[i].get_textpage()
                out.append(tp.get_text_range())
            return out
        finally:
            doc.close()
    if ext == ".pptx":
        from pptx import Presentation
        out = []
        for slide in list(Presentation(str(path)).slides)[:MAX_PAGES]:
            texts = []
            for sh in slide.shapes:
                if sh.has_text_frame:
                    texts.append(sh.text_frame.text)
                if getattr(sh, "has_table", False) and sh.has_table:
                    texts += [c.text for r in sh.table.rows for c in r.cells]
            out.append("\n".join(texts))
        return out
    from nego.attachments import extract_text
    return [extract_text(path.read_bytes(), ext.lstrip("."))]


def read_doc(path: Path) -> dict:
    """문서 하나 검사 결과: {groups: {분류: [쪽…]}, words: {분류: [낱말]}, direct: [낱말], pages: n, error}."""
    try:
        pages = pages_of(path)
    except Exception as err:  # noqa: BLE001 — 한 파일 실패해도 계속
        return {"error": str(err)[:120]}
    whole = norm("\n".join(pages))
    groups = hit_groups(whole)
    res = {"pages": len(pages), "groups": {}, "words": groups, "direct": [DIRECT[i] for i, w in enumerate(NDIRECT) if w in whole]}
    multi = len(pages) > 1
    for g in groups:
        res["groups"][g] = [i + 1 for i, p in enumerate(pages) if g in hit_groups(norm(p))] if multi else []
    return res


def page_ranges(nums: list[int]) -> str:
    out, start, prev = [], None, None
    for n in sorted(nums):
        if start is None:
            start = prev = n
        elif n == prev + 1:
            prev = n
        else:
            out.append(f"{start}" if start == prev else f"{start}~{prev}")
            start = prev = n
    if start is not None:
        out.append(f"{start}" if start == prev else f"{start}~{prev}")
    return ", ".join(out[:8]) + (" …" if len(out) > 8 else "")


def expand_roots(given: list[str]) -> list[Path]:
    """'\\\\jiilserver'처럼 서버 이름만 주면 그 서버의 공유 폴더를 모두(net view로 목록, $ 공유·프린터 제외)."""
    out = []
    for g in given:
        g = g.rstrip("\\/")
        m = re.fullmatch(r"\\\\([^\\/]+)", g)
        if not m:
            out.append(Path(g))
            continue
        import subprocess
        try:
            res = subprocess.run(["net", "view", g, "/all"], capture_output=True, timeout=60)
            text = res.stdout.decode("cp949", "replace")
        except (OSError, subprocess.SubprocessError) as err:
            print(f"공유 폴더 목록을 못 읽음 ({err}) — --root 로 공유 폴더를 직접 적어 주세요")
            continue
        for line in text.splitlines():
            mm = re.match(r"(.+?)\s{2,}(Disk|디스크)\b", line)
            if mm and not mm.group(1).strip().endswith("$"):
                out.append(Path(f"{g}\\{mm.group(1).strip()}"))
        print(f"{g} 공유 폴더 {len(out)}개: " + ", ".join(str(p).split("\\")[-1] for p in out))
    return out


def walk(roots: list[Path]):
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not SKIP_DIR.match(d)]
            for f in filenames:
                if not f.startswith("~$"):
                    yield Path(dirpath) / f


def project_of(path: Path, root: Path) -> str:
    """경로에서 사업 폴더(루트 바로 아래 몇 단계 중 연도·사업명처럼 보이는 첫 폴더)."""
    try:
        parts = path.relative_to(root).parts[:-1]
    except ValueError:
        parts = path.parts[:-1]
    for p in parts[:4]:
        if re.search(r"[가-힣]{2,}", p) and not re.fullmatch(r"\d{4}.{0,6}(프로젝트|사업|년)?", p):
            return p
    return parts[0] if parts else ""


def year_of(text: str) -> str:
    m = re.search(r"(20[12]\d)", text)
    return m.group(1) if m else ""


def find_orders_xlsx(extra: list[Path]) -> Path | None:
    cands = []
    for d in [ROOT.parent / "jiil-quant-docs", *extra]:
        if d.exists():
            cands += [p for p in d.rglob("*.xlsx") if "수주" in p.name and not p.name.startswith("~$")]
    return max(cands, key=lambda p: p.stat().st_mtime) if cands else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", action="append", help="찾을 폴더(여러 번 가능)")
    ap.add_argument("--all-body", action="store_true", help="제안서가 아닌 문서도 본문까지 읽기")
    ap.add_argument("--notice-date", default="2026-12-10", help="공고일(실적 5년 기준)")
    ap.add_argument("--orders", default="", help="공사수주현황 엑셀(없으면 jiil-quant-docs에서 '수주'가 든 최근 파일)")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    if not a.root:  # 기본: 과거 사업 자료 jiil-past-contracts(웹앱 싱크로율과 같은 폴더) — 회사 서버 공유 폴더는 안 건드림
        past = Path(os.environ.get("JIIL_REPO") or ROOT.parent / "jiil-past-contracts")
        a.root = [str(past / "docs" / "raw") if (past / "docs" / "raw").exists() else str(past)]
        a.all_body = True  # 발주처 공고문·제안요청서·과업지시서라 본문을 모두 읽음
        print(f"과거 사업 폴더에서 찾음: {a.root[0]}")
    roots = [r for r in expand_roots(a.root) if r.exists() or print(f"폴더 없음·권한 없음(건너뜀): {r}")]
    if not roots:
        return 2
    OUT.mkdir(exist_ok=True)
    cache_path = OUT / "ref_search_cache.jsonl"
    cache = {}
    if cache_path.exists():
        for line in cache_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                cache[d["key"]] = d["res"]

    docs, all_files, t0, n_read = [], [], time.time(), 0
    with cache_path.open("a", encoding="utf-8") as cf:
        for path in walk(roots):
            all_files.append(path)
            if path.suffix.lower() not in DOC_EXT:
                continue
            root = next((r for r in roots if str(path).startswith(str(r))), roots[0])
            rel = str(path.relative_to(root)) if str(path).startswith(str(root)) else str(path)
            name_hit = hit_groups(norm(rel))
            name_direct = [DIRECT[i] for i, w in enumerate(NDIRECT) if w in norm(rel)]
            body = None
            if a.all_body or BODY_PATH.search(rel):
                try:
                    st = path.stat()
                except OSError:
                    continue
                if st.st_size <= MAX_BYTES:
                    key = f"{path}|{st.st_size}|{int(st.st_mtime)}"
                    body = cache.get(key)
                    if body is None:
                        body = read_doc(path)
                        cache[key] = body
                        cf.write(json.dumps({"key": key, "res": body}, ensure_ascii=False) + "\n")
                        cf.flush()
                        n_read += 1
                        if n_read % 25 == 0:
                            print(f"  본문 읽음 {n_read}개 · {int(time.time() - t0)}초 · 지금 {rel[:60]}", flush=True)
            groups = dict(name_hit)
            pages = {}
            if body and not body.get("error"):
                for g, w in body["words"].items():
                    groups.setdefault(g, w)
                    pages[g] = body["groups"].get(g, [])
            direct = sorted(set(name_direct) | set((body or {}).get("direct", [])))
            if not groups and not direct:
                continue
            docs.append({"root": root, "path": path, "rel": rel, "project": project_of(path, root), "groups": groups,
                         "pages": pages, "direct": direct, "in_name": sorted(name_hit), "body": bool(body and not body.get("error")),
                         "error": (body or {}).get("error", ""), "n_pages": (body or {}).get("pages", "")})
    print(f"파일 {len(all_files)}개 · 맞은 문서 {len(docs)}개 · 새로 읽은 본문 {n_read}개")

    # 사업 폴더별 묶기
    projects: dict[str, dict] = {}
    for d in docs:
        p = projects.setdefault(d["project"], {"docs": [], "groups": set(), "direct": set()})
        p["docs"].append(d)
        p["groups"] |= set(d["groups"])
        p["direct"] |= set(d["direct"])

    def status(texts: str) -> str:
        if LOSE.search(texts):
            return "미선정(이름으로 짐작)"
        if WIN.search(texts):
            return "선정(이름으로 짐작)"
        return ""

    prow = []
    for name, p in projects.items():
        texts = name + " " + " ".join(d["rel"] for d in p["docs"])
        best = max(p["docs"], key=lambda d: (len(d["pages"]), len(d["groups"]), d["body"]))
        refs = []
        for d in sorted(p["docs"], key=lambda d: -len(d["pages"]))[:3]:
            for g, ps in d["pages"].items():
                if ps:
                    refs.append(f"{d['path'].name} {page_ranges(ps)}쪽 ({g[3:]})")
        st = status(texts)
        prow.append({"사업 폴더": name, "연도(짐작)": year_of(texts), "선정 여부(짐작)": st,
                     "맞은 분류 수": len(p["groups"]), "맞은 분류": ", ".join(sorted(p["groups"])),
                     "직접 연관어": ", ".join(sorted(p["direct"])), "참고 쪽(맞은 낱말이 한 쪽에 모두 나온 쪽)": " / ".join(refs[:6]),
                     "대표 문서 경로": str(best["path"]), "맞은 문서 수": len(p["docs"]),
                     "_rank": (bool(p["direct"]), st.startswith("선정"), len(p["groups"]), sum(len(d["pages"]) for d in p["docs"]))})
    prow.sort(key=lambda r: r["_rank"], reverse=True)

    # 실적 후보
    trows = []
    notice = datetime.strptime(a.notice_date, "%Y-%m-%d").date()
    since = notice.replace(year=notice.year - 5)
    orders = Path(a.orders) if a.orders else find_orders_xlsx([])
    if orders and orders.exists():
        from quantdocs.importer import read_orders
        index = [(norm(str(f)), f) for f in all_files if re.search(r"계약서|실적증명|준공|완료|사용승인|검사", f.name)]
        for r in read_orders(orders):
            end, amt, name = r.get("준공일"), r.get("계약금액(원)"), r["사업명"]
            if isinstance(end, datetime):
                end = end.date()
            if not isinstance(end, date) or not (since <= end <= notice) or not amt or amt < 50_000_000:
                continue
            if r.get("업무") not in ("용역",) and not re.search(r"설계|디자인|CPTED|셉테드|기본계획|컨설팅", name, re.I):
                continue
            key = norm(re.sub(r"\(.*?\)|사업|용역|공사|제작|설치", "", name))[:8]
            proof = [str(f) for nk, f in index if key and key in nk][:5]
            trows.append({"사업명": name, "발주기관": r.get("발주기관", ""), "준공일": end.isoformat(), "계약금액(원)": amt,
                          "업무": r.get("업무", ""), "공동도급 지분": "", "유사 분류(사업명 기준)": ", ".join(hit_groups(norm(name))),
                          "증빙 후보 경로": "\n".join(proof), "비고": r.get("비고", "")})
        trows.sort(key=lambda r: r["준공일"], reverse=True)
        print(f"실적 후보 {len(trows)}건 ({orders.name})")
    else:
        print("공사수주현황 엑셀을 못 찾아 실적 후보는 비움 — --orders 로 지정")

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    sheets = [("참고 제안서", [{k: v for k, v in r.items() if k != "_rank"} for r in prow]),
              ("문서별", [{"사업 폴더": d["project"], "파일": d["path"].name, "맞은 분류": ", ".join(sorted(d["groups"])),
                         "참고 쪽": " / ".join(f"{g[:2]} {page_ranges(ps)}" for g, ps in d["pages"].items() if ps),
                         "직접 연관어": ", ".join(d["direct"]), "이름에서 맞음": ", ".join(d["in_name"]),
                         "본문 읽음": "예" if d["body"] else ("실패: " + d["error"] if d["error"] else "아니요(이름만)"),
                         "쪽 수": d["n_pages"], "경로": str(d["path"])} for d in docs]),
              ("실적 후보", trows)]
    for i, (title, rows) in enumerate(sheets):
        ws = wb.active if i == 0 else wb.create_sheet()
        ws.title = title
        head = list(rows[0].keys()) if rows else ["(없음)"]
        ws.append(head)
        for r in rows:
            ws.append([r.get(h, "") for h in head])
        for c in ws[1]:
            c.font, c.fill = Font(bold=True), PatternFill("solid", fgColor="EFEFEF")
        for row in ws.iter_rows(min_row=2):
            for c in row:
                c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.freeze_panes = "A2"
    xlsx = OUT / "화성_참고자료_검색.xlsx"
    try:
        wb.save(xlsx)
    except PermissionError:
        xlsx = OUT / f"화성_참고자료_검색_{datetime.now():%H%M}.xlsx"
        wb.save(xlsx)
    print(f"끝 → {xlsx}")
    for r in prow[:10]:
        print(f"  {r['사업 폴더'][:40]} | {r['선정 여부(짐작)']} | {r['맞은 분류']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
