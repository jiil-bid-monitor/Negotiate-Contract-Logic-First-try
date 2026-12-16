"""화성시 산업안전 문화공간 공모(화성시 공고 제2026-4100호) — 사내 '공모 자료 검색 요청서'대로 참고 제안서·정량평가 실적 후보 다시 찾기.

2026-12-14 처음 만듦, 2026-12-15 사용자 요청으로 요청서 검색어 조합대로 다시 수집하게 고침. **서버 PC에서 실행**, 결과는 output/(회사 자료 — 저장소에 올리지 않음).

    py scripts/search_ref_docs.py --root "D:\\자료\\제안서"                  # 폴더 하나
    py scripts/search_ref_docs.py --root "폴더1" --root "폴더2"             # 폴더 여럿
    py scripts/search_ref_docs.py                                        # 기본: 과거 사업 폴더 jiil-past-contracts
    py scripts/search_ref_docs.py --root ... --all-body                  # 제안서가 아닌 문서도 본문까지(오래 걸림)
    py scripts/search_ref_docs.py --root ... --attach 0                  # 첨부 자료는 만들지 않음

찾는 법(요청서 검색어 조합 그대로): 폴더명·파일명 + 문서 본문(목차 포함)을 함께 봄. 괄호 안 낱말은 하나만 맞으면 되고(OR), 괄호끼리는 모두(AND).
한 괄호는 이름에서, 다른 괄호는 본문에서 맞아도 됨(예: 폴더명 '추모' + 본문 '근로자'·'공간'). 띄어쓰기 무시, 영문 대소문자 무시.
PDF·PPT는 쪽(슬라이드)마다 봐서 '그 쪽 + 이름'으로 모든 괄호가 맞는 쪽을 참고 쪽으로 적고, 쪽 첫 줄(제목)을 이유 초안으로 붙임.
목차 쪽('목차·CONTENTS·INDEX')에서 검색어가 든 항목도 따로 적음. 한글·워드 문서는 쪽 번호 없이 문서 단위.
--root로 준 폴더는 경로에 제안·발표·PT가 든 문서만 본문을 읽음(나머지는 이름만, --all-body면 전부). 읽은 결과는 output/ref_search_cache_v2.jsonl
(다시 실행하면 바뀌지 않은 파일은 다시 읽지 않음). 스캔 PDF·그림뿐인 PPT는 글자가 없어 이름으로만 걸림.

결과
  output/화성_참고자료_검색.xlsx
    참고 제안서 — 사업 폴더마다 한 줄(제안서가 든 폴더 먼저): 사업명, 발주처·연도, 선정 여부, 맞은 분류, 참고 쪽과 이유(초안), 목차 항목, 서버 경로
    문서별 — 맞은 문서 전부
    정량평가 실적 후보 — 공고일 전 5년 안 완료 · 건당 5,000만원 이상(부가세 포함, '별도'는 ×1.1로 비교) · 유사 용역 먼저, 지분·증빙 경로
  output/화성_참고자료_첨부/ (+ .zip) — 회신 추가 첨부
    1_참고제안서/NN_사업/ — PDF는 목차 쪽 + 참고 쪽만 뽑은 발췌 PDF, PPT·한글은 파일 그대로(150MB 넘으면 경로만)
    2_실적증빙/NN_사업명/ — 실적 후보의 계약서·실적증명서 등 증빙 파일(찾은 것만)
선정 여부: 폴더·파일 이름(당선·선정·미선정 등) + 회사 실적 목록에 같은 이름 사업이 있으면 '수주'. 발주처·연도: 회사 실적 목록 → 제안서 표지(짐작) → 경로 연도.
최종 판단(참고할 만한지, 실적 인정 여부)은 사람이 함 — 모르는 칸은 공란.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "output"

# 요청서 검색어 조합(2026-12-15 사용자 캡처 그대로) — 분류마다 [괄호1, 괄호2, (괄호3)], 괄호 안은 OR, 괄호끼리 AND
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
DIRECT = ["아리셀", "화일약품", "화성시", "화성특례시", "화산동", "근로자종합복지관"]  # '화성'만 두면 띄어쓰기를 지운 '조화성'·'문화 성장'에 걸림(12/15)
DOC_EXT = {".pdf", ".hwp", ".hwpx", ".pptx", ".docx"}
BODY_PATH = re.compile(r"제안|발표|PT|ppt", re.I)
PROPOSAL = re.compile(r"(?<!요청)제안서(?!\s*작성)|기술제안|발표|PT|프레젠테이션|제안\s*\d|_제안|제안_", re.I)
NOT_PROPOSAL = re.compile(r"제안요청|평가표|평가서|서식|양식|제출서류|접수증|가격제안|정량|과업지시|공고문")
WIN = re.compile(r"당선|우선협상|최종\s*선정|선정(?!\s*(방식|기준|절차|계획|요령))|낙찰")  # '최종(본)'·'선정방식'은 아님(12/15)
LOSE = re.compile(r"미선정|탈락|불합격|낙선|미당선")
# 발주처 서식·서약·법령 문장(산업안전 서약서·근로자 권리보호 서약서 등) — 제안요청서마다 들어 있어 검색어에 늘 걸림(12/15) → 이런 줄은 검색에서 뺌
BOILER = re.compile(r"서약|서식|각서|확약|법률|[법령]\s*[｣」]|시행령|시행규칙|준수|보안|평가위원|배점|입찰|계약상대자|제출서류|별지|별표")
RFP_BODY = re.compile(r"제안\s*요청서|과업\s*지시서|과업\s*내용서|입찰\s*공고|공\s*고\s*문")
TOC = re.compile(r"목\s*차|CONTENTS|INDEX", re.I)
SKIP_DIR = re.compile(r"^(\$RECYCLE|#recycle|@eaDir|System Volume|\.)", re.I)
PROOF = re.compile(r"계약서|실적증명|준공|완료계|완수계|사용승인|검사(조서|원)|납품")
ORG_LINE = re.compile(r"^[가-힣()·\s]{2,24}(특별시|광역시|특별자치도|특별자치시|도청|시청|군청|구청|[시군구도]|공사|공단|재단|진흥원|박물관|기념관|센터|위원회|부|처|청)$")
SIMILAR = re.compile(r"설계|디자인|기본계획|CPTED|셉테드|안심|범죄예방|공간|경관|조경|조형물|추모|기념|공원|광장|보행", re.I)
MAX_BYTES = 300 * 1024 * 1024
MAX_PAGES = 400
COPY_MAX = 150 * 1024 * 1024
CACHE_NAME = "ref_search_cache_v3.jsonl"


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


NGROUPS = {g: [[norm(w) for w in alt] for alt in parts] for g, parts in GROUPS.items()}
NDIRECT = [norm(w) for w in DIRECT]


def slot_words(text: str) -> dict[str, list[list[str]]]:
    """정규화 글 → {분류: [괄호마다 맞은 낱말 목록]} (한 낱말이라도 맞은 분류만)."""
    out = {}
    for g, parts in NGROUPS.items():
        slots = [[GROUPS[g][k][i] for i, w in enumerate(alt) if w in text] for k, alt in enumerate(parts)]
        if any(slots):
            out[g] = slots
    return out


def merge_slots(*many: dict) -> dict[str, list[list[str]]]:
    """여러 출처(이름·쪽들)의 괄호별 낱말을 합침."""
    out: dict[str, list[list[str]]] = {}
    for d in many:
        for g, slots in (d or {}).items():
            cur = out.setdefault(g, [[] for _ in GROUPS[g]])
            for k, ws in enumerate(slots):
                cur[k] += [w for w in ws if w not in cur[k]]
    return out


def full_groups(slots: dict) -> dict[str, list[str]]:
    """괄호가 모두 맞은 분류만 → {분류: 맞은 낱말}."""
    return {g: [w for ws in s for w in ws] for g, s in slots.items() if all(s)}


def hit_groups(text: str) -> dict[str, list[str]]:
    return full_groups(slot_words(text))


def page_title(text: str) -> str:
    for line in (text or "").splitlines():
        s = re.sub(r"\s+", " ", line).strip()
        if 2 <= len(re.findall(r"[가-힣]", s)) and len(s) <= 40 and not re.fullmatch(r"[\d\s.\-/|]+", s):
            return s
    return ""


def toc_lines(text: str) -> list[str]:
    """목차 부분에서 검색어가 든 줄."""
    m = TOC.search(text or "")
    if not m:
        return []
    out = []
    for line in text[m.end(): m.end() + 4000].splitlines():
        s = re.sub(r"\s+", " ", line).strip()
        if 2 <= len(s) <= 60 and slot_words(norm(s)) and s not in out:
            out.append(s)
    return out[:12]


def pages_of(path: Path) -> tuple[list[str], bool]:
    """문서 → (쪽마다 글, 쪽 구분이 있는지). PDF·PPT는 쪽별, 한글·워드는 통째로 한 쪽."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(str(path))
        try:
            return [doc[i].get_textpage().get_text_range() for i in range(min(len(doc), MAX_PAGES))], True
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
        return out, True
    from nego.attachments import extract_text
    return [extract_text(path.read_bytes(), ext.lstrip("."))], False


def read_doc(path: Path) -> dict:
    """문서 하나 읽은 결과(캐시에 넣는 모양): pages(쪽 수), paged, p(쪽마다 {i, s(괄호별 낱말), t(제목)}), toc, toc_pages, cover, direct."""
    try:
        pages, paged = pages_of(path)
    except Exception as err:  # noqa: BLE001 — 한 파일 실패해도 계속
        return {"error": str(err)[:120]}
    res = {"pages": len(pages), "paged": paged, "p": [], "toc": [], "toc_pages": [], "cover": [], "chars": sum(len(p) for p in pages)}
    for i, text in enumerate(pages):
        s = slot_words(norm("\n".join(ln for ln in text.splitlines() if not BOILER.search(ln))))
        if s:
            res["p"].append({"i": i + 1, "s": s, "t": page_title(text)})
        if (i < 10 or not paged) and TOC.search(text or ""):
            lines = toc_lines(text)
            if lines or paged:
                res["toc_pages"].append(i + 1)
            res["toc"] += [x for x in lines if x not in res["toc"]]
    head = norm("\n".join(pages[:2]))[:600]
    res["rfp"] = bool(RFP_BODY.search(head))  # 앞쪽에 제안요청서·과업지시서·공고문이라 적힌 문서 = 발주처 문서(제안서 아님)
    if pages:
        res["cover"] = [re.sub(r"\s+", " ", x).strip() for x in pages[0].splitlines() if x.strip()][:40]
    whole = norm("\n".join(pages))
    res["direct"] = [DIRECT[i] for i, w in enumerate(NDIRECT) if w in whole]
    return res


def page_ranges(nums: list[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for n in sorted(set(nums)):
        if out and n == out[-1][1] + 1:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out


def range_text(a: int, b: int) -> str:
    return f"{a}쪽" if a == b else f"{a}~{b}쪽"


def expand_roots(given: list[str]) -> list[Path]:
    """'\\\\서버'처럼 서버 이름만 주면 그 서버의 공유 폴더를 모두(net view로 목록, $ 공유·프린터 제외)."""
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
    return out


def walk(roots: list[Path]):
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=True):  # 구글 드라이브 공유 폴더 바로가기 안까지(12/16)
            dirnames[:] = [d for d in dirnames if not SKIP_DIR.match(d)]
            for f in filenames:
                if not f.startswith("~$"):
                    yield root, Path(dirpath) / f


def project_of(path: Path, root: Path) -> str:
    """경로에서 사업 폴더(루트 아래 몇 단계 중 연도·사업명처럼 보이는 첫 폴더)."""
    try:
        parts = path.relative_to(root).parts[:-1]
    except ValueError:
        parts = path.parts[:-1]
    for p in parts[:4]:
        if re.search(r"[가-힣]{2,}", p) and not re.fullmatch(r"\d{4}\s*(년도?)?\s*(프로젝트|사업)?", p):
            return p
    return path.stem


def year_of(text: str) -> str:
    m = re.search(r"(20[012]\d)", text)
    return m.group(1) if m else ""


def bigram_score(a: str, b: str) -> float:
    """a(짧은 쪽) 글자 두 개 묶음이 b에 든 비율."""
    a, b = re.sub(r"[^가-힣a-z0-9]", "", norm(a)), re.sub(r"[^가-힣a-z0-9]", "", norm(b))
    if len(a) < 2:
        return 0.0
    return sum(1 for i in range(len(a) - 1) if a[i:i + 2] in b) / (len(a) - 1)


def as_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    m = re.search(r"(\d{4})\D+(\d{1,2})\D+(\d{1,2})", str(v or ""))
    return date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def load_tracks(orders_arg: str) -> tuple[list[dict], str]:
    """회사 실적 — 정량평가서와 같은 자료(잠금 묶음 실적목록 + 공사수주현황, .env QUANT_VAULT_PASSPHRASE)가 먼저, 안 되면 공사수주현황 엑셀만."""
    if not orders_arg:
        try:
            from quantdocs import vault as vault_mod
            v = vault_mod.load_company()
            if v.tracks:
                return list(v.tracks), getattr(v, "tracks_src", "") or "잠금 묶음 실적목록"
        except Exception as err:  # noqa: BLE001
            print(f"회사 자료 묶음을 못 엶({str(err)[:80]}) — 공사수주현황 엑셀로")
    cands = [Path(orders_arg)] if orders_arg else []
    if not cands:
        d = ROOT.parent / "jiil-quant-docs"
        if d.exists():
            cands = [p for p in d.rglob("*.xlsx") if "수주" in p.name and not p.name.startswith("~$")]
    cands = [p for p in cands if p.exists()]
    if not cands:
        return [], ""
    path = max(cands, key=lambda p: p.stat().st_mtime)
    from quantdocs.importer import read_orders
    return read_orders(path), path.name


def match_track(name: str, tracks: list[dict]) -> dict | None:
    best, best_s = None, 0.0
    for t in tracks:
        tn = str(t.get("사업명") or "")
        a, b = (name, tn) if len(norm(name)) <= len(norm(tn)) else (tn, name)
        s = bigram_score(a, b)
        if s > best_s:
            best, best_s = t, s
    return best if best_s >= 0.6 else None


def safe(s: str, n: int = 60) -> str:
    return re.sub(r'[\\/:*?"<>|\r\n\t]', "_", s).strip(" .")[:n] or "이름없음"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", action="append", help="찾을 폴더(여러 번 가능)")
    ap.add_argument("--all-body", action="store_true", help="제안서가 아닌 문서도 본문까지 읽기")
    ap.add_argument("--notice-date", default="2026-12-10", help="공고일(실적 5년 기준)")
    ap.add_argument("--min", type=int, default=50_000_000, help="실적 건당 금액 하한(부가세 포함)")
    ap.add_argument("--orders", default="", help="공사수주현황 엑셀(없으면 회사 자료 묶음 → jiil-quant-docs의 '수주' 엑셀)")
    ap.add_argument("--attach", type=int, default=10, help="첨부로 만들 참고 제안서 수(0이면 첨부 안 만듦)")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    if not a.root:  # 기본: 과거 사업 자료 jiil-past-contracts(웹앱 싱크로율과 같은 폴더)
        past = Path(os.environ.get("JIIL_REPO") or ROOT.parent / "jiil-past-contracts")
        a.root = [str(past / "docs" / "raw") if (past / "docs" / "raw").exists() else str(past)]
        a.all_body = True
        print(f"과거 사업 폴더에서 찾음: {a.root[0]}")
    roots = [r for r in expand_roots(a.root) if r.exists() or print(f"폴더 없음·권한 없음(건너뜀): {r}")]
    if not roots:
        return 2
    OUT.mkdir(exist_ok=True)
    cache_path = OUT / CACHE_NAME
    cache = {}
    if cache_path.exists():
        for line in cache_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                cache[d["key"]] = d["res"]

    docs, all_files, t0, n_read = [], [], time.time(), 0
    with cache_path.open("a", encoding="utf-8") as cf:
        for root, path in walk(roots):
            all_files.append(path)
            if path.suffix.lower() not in DOC_EXT:
                continue
            rel = str(path.relative_to(root)) if str(path).startswith(str(root)) else str(path)
            name_slots = slot_words(norm(rel))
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
            ok = bool(body and not body.get("error"))
            pages = body.get("p", []) if ok else []
            groups = full_groups(merge_slots(name_slots, *[p["s"] for p in pages]))
            direct = sorted(set(name_direct) | set(body.get("direct", []) if ok else []))
            if not groups and not direct:
                continue
            page_hits = {}  # 분류 → 그 쪽(+이름)만으로 모든 괄호가 맞은 쪽 [(번호, 제목)]
            if ok and body.get("paged"):
                for p in pages:
                    for g in full_groups(merge_slots(name_slots, p["s"])):
                        if g in groups:
                            page_hits.setdefault(g, []).append((p["i"], p["t"]))
            name_only = full_groups(name_slots)
            docs.append({"root": root, "path": path, "rel": rel, "project": project_of(path, root), "groups": groups,
                         "page_hits": page_hits, "direct": direct, "in_name": sorted(name_only), "body": ok,
                         "error": (body or {}).get("error", ""), "n_pages": (body or {}).get("pages", ""),
                         "toc": (body or {}).get("toc", []) if ok else [], "toc_pages": (body or {}).get("toc_pages", []) if ok else [],
                         "cover": (body or {}).get("cover", []) if ok else [], "chars": (body or {}).get("chars", 0) if ok else 0,
                         "proposal": bool(PROPOSAL.search(path.name) or PROPOSAL.search(rel))
                         and not NOT_PROPOSAL.search(re.sub(r"[\s_\-.·]", "", path.name)) and not (ok and body.get("rfp"))})
    print(f"파일 {len(all_files)}개 · 맞은 문서 {len(docs)}개 · 새로 읽은 본문 {n_read}개")

    tracks, tracks_src = load_tracks(a.orders)
    print(f"회사 실적 {len(tracks)}건 ({tracks_src or '없음'})")

    # ── 참고 제안서: 사업 폴더별 ──
    projects: dict[str, dict] = {}
    for d in docs:
        p = projects.setdefault(d["project"], {"docs": [], "groups": set(), "direct": set()})
        p["docs"].append(d)
        p["groups"] |= set(d["groups"])
        p["direct"] |= set(d["direct"])

    prow = []
    for name, p in projects.items():
        texts = name + " " + " ".join(d["rel"] for d in p["docs"])
        win_text = name + " " + " ".join(d["path"].name for d in p["docs"] if d["proposal"])
        props = [d for d in p["docs"] if d["proposal"]]
        pool = props or p["docs"]
        best = max(pool, key=lambda d: (sum(len(v) for v in d["page_hits"].values()), len(d["groups"]), d["body"]))
        track = match_track(name, tracks)
        st = "미선정(이름)" if LOSE.search(win_text) else "선정(이름)" if WIN.search(win_text) else ""
        if track and not st.startswith("미선정"):
            st = "수주(회사 실적 목록)"
        org = str(track.get("발주기관") or "") if track else ""
        if not org:
            org = next((ln for ln in best["cover"] if ORG_LINE.match(ln)), "")
            org = f"{org}(표지 짐작)" if org else ""
        yr = ""
        if track:
            dt = as_date(track.get("준공일")) or as_date(track.get("계약일"))
            yr = str(dt.year) if dt else ""
        yr = yr or year_of(texts)
        reasons, refs_pages = [], []
        titles = {i: t for hits in best["page_hits"].values() for i, t in hits}
        by_page: dict[int, set] = {}
        for g, hits in best["page_hits"].items():
            for i, _ in hits:
                if i not in best["toc_pages"]:  # 목차 쪽은 '목차 항목' 칸에 따로
                    by_page.setdefault(i, set()).add(g)
        for s, e in page_ranges(list(by_page)):
            gs = sorted(set().union(*(by_page[i] for i in range(s, e + 1) if i in by_page)))
            title = titles.get(s, "")
            reasons.append(f"{range_text(s, e)}" + (f" 「{title}」" if title else "") + " — " + ", ".join(g[3:] for g in gs))
            refs_pages += list(range(s, e + 1))
        if not reasons:
            reasons = [f"문서 전체 — {g[3:]}({', '.join(w[:4])})" for g, w in sorted(best["groups"].items())]
        prow.append({
            "사업명(폴더)": name, "발주처": org, "연도": yr, "선정 여부": st,
            "제안서": "있음" if props else "없음(다른 문서)", "맞은 분류": ", ".join(g[:1] for g in sorted(p["groups"])),
            "직접 연관어": ", ".join(sorted(p["direct"])),
            "참고 쪽과 이유(초안)": "\n".join(reasons[:6]),
            "목차에서 맞은 항목": " / ".join(best["toc"][:6]),
            "대표 문서(서버 경로)": str(best["path"]), "본문 읽음": "예" if best["body"] else "아니요(이름만)",
            "맞은 문서 수": len(p["docs"]),
            "_best": best, "_pages": sorted(set(refs_pages)),
            "_rank": (bool(props), bool(p["direct"]), st.startswith(("선정", "수주")), len(p["groups"]),
                      sum(len(v) for d in p["docs"] for v in d["page_hits"].values())),
        })
    prow.sort(key=lambda r: r["_rank"], reverse=True)

    # ── 정량평가 실적 후보 ──
    notice = datetime.strptime(a.notice_date, "%Y-%m-%d").date()
    since = notice.replace(year=notice.year - 5)
    proof_index = [(norm(str(f)), f) for f in all_files if PROOF.search(f.name)]
    trows, no_end = [], 0
    for t in tracks:
        end = as_date(t.get("준공일"))
        if end is None:
            no_end += 1
            continue
        if not (since <= end <= notice):
            continue
        try:
            amount = float(t.get("계약금액(원)") or 0)
        except (TypeError, ValueError):
            amount = 0
        vat = str(t.get("부가세") or "")
        if (amount * 1.1 if "별도" in vat else amount) < a.min:
            continue
        name = str(t.get("사업명") or "")
        work = str(t.get("업무") or "")
        words = sorted(set(m.group(0) for m in SIMILAR.finditer(name)))
        if work == "용역" and words:
            kind = "A. 유사 용역"
        elif re.search(r"설계|디자인|기본계획", name):
            kind = "B. 설계·디자인 포함 제작·설치"
        elif words:
            kind = "C. 공간·경관·조형물"
        else:
            kind = "D. 기타"
        key = norm(re.sub(r"\(.*?\)|사업|용역|공사|제작|설치|및", "", name))[:8]
        found = [str(f) for nk, f in proof_index if len(key) >= 4 and key in nk][:5]
        given = [str(v) for k, v in t.items() if "증빙" in k and v]
        trows.append({"구분": kind, "사업명": name, "발주기관": t.get("발주기관", "") or "", "완료일(준공일)": end.isoformat(),
                      "계약금액(원)": int(amount), "부가세": vat, "공동도급 시 당사 지분(%)": t.get("지분율(%)", "") or "",
                      "업무": work, "유사 낱말": ", ".join(words), "증빙 경로": "\n".join(given + [f for f in found if f not in given]),
                      "_proof": [f for f in given + found if Path(f).exists()]})
    trows.sort(key=lambda r: r["완료일(준공일)"], reverse=True)
    trows.sort(key=lambda r: r["구분"])
    print(f"실적 후보 {len(trows)}건 (준공일 없는 실적 {no_end}건 뺌, 기간 {since} ~ {notice})")

    # ── 엑셀 ──
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    doc_rows = [{"사업 폴더": d["project"], "파일": d["path"].name, "제안서": "예" if d["proposal"] else "",
                 "맞은 분류": ", ".join(sorted(d["groups"])),
                 "참고 쪽": " / ".join(f"{g[:1]} " + ", ".join(range_text(s, e) for s, e in page_ranges([i for i, _ in h]))
                                     for g, h in d["page_hits"].items()),
                 "목차 항목": " / ".join(d["toc"][:6]), "직접 연관어": ", ".join(d["direct"]), "이름에서 맞음": ", ".join(d["in_name"]),
                 "본문 읽음": "예" if d["body"] else ("실패: " + d["error"] if d["error"] else "아니요(이름만)"),
                 "글자 없음(스캔 짐작)": "예" if d["body"] and d["path"].suffix.lower() == ".pdf" and d["chars"] < 50 * max(1, d["n_pages"] or 1) else "",
                 "쪽 수": d["n_pages"], "경로": str(d["path"])} for d in docs]
    sheets = [("참고 제안서", [{k: v for k, v in r.items() if not k.startswith("_")} for r in prow]),
              ("문서별", doc_rows),
              ("정량평가 실적 후보", [{k: v for k, v in r.items() if not k.startswith("_")} for r in trows])]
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
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(60, max(10, max(len(str(c.value or "")[:60]) for c in col) * 1.1))
        ws.freeze_panes = "A2"
    xlsx = OUT / "화성_참고자료_검색.xlsx"
    try:
        wb.save(xlsx)
    except PermissionError:
        xlsx = OUT / f"화성_참고자료_검색_{datetime.now():%H%M}.xlsx"
        wb.save(xlsx)
    print(f"엑셀 → {xlsx}")

    # ── 회신 첨부 ──
    if a.attach > 0:
        att = OUT / "화성_참고자료_첨부"
        if att.exists():
            shutil.rmtree(att)
        p1, p2 = att / "1_참고제안서", att / "2_실적증빙"
        p1.mkdir(parents=True)
        p2.mkdir(parents=True)
        made = 0
        for n, r in enumerate([r for r in prow if r["제안서"] == "있음"][:a.attach], 1):
            d, folder = r["_best"], p1 / f"{n:02d}_{safe(r['사업명(폴더)'], 40)}"
            folder.mkdir()
            src = d["path"]
            try:
                if src.suffix.lower() == ".pdf" and r["_pages"]:
                    import pypdfium2 as pdfium
                    keep = sorted(set(d["toc_pages"][:2]) | set(r["_pages"][:40]))
                    with_src = pdfium.PdfDocument(str(src))
                    new = pdfium.PdfDocument.new()
                    new.import_pages(with_src, [i - 1 for i in keep if i <= len(with_src)])
                    tag = ",".join(range_text(s, e).replace("쪽", "") for s, e in page_ranges(keep))
                    new.save(str(folder / f"{safe(src.stem, 50)}_발췌({safe(tag, 40)}).pdf"))
                    new.close()
                    with_src.close()
                elif src.stat().st_size <= COPY_MAX:
                    shutil.copy2(src, folder / src.name)
                (folder / "참고.txt").write_text("\n".join([
                    f"사업명: {r['사업명(폴더)']}", f"발주처: {r['발주처']}", f"연도: {r['연도']}", f"선정 여부: {r['선정 여부']}",
                    f"서버 경로: {src}", "참고 쪽과 이유(초안):", r["참고 쪽과 이유(초안)"],
                    "목차 항목: " + r["목차에서 맞은 항목"]]), encoding="utf-8")
                made += 1
            except Exception as err:  # noqa: BLE001
                print(f"  첨부 실패: {src.name} ({str(err)[:80]})")
        proofs = 0
        for n, t in enumerate([t for t in trows if t["_proof"]], 1):
            folder = p2 / f"{n:02d}_{safe(t['사업명'], 40)}"
            folder.mkdir()
            for f in t["_proof"][:5]:
                fp = Path(f)
                try:
                    if fp.stat().st_size <= 50 * 1024 * 1024:
                        shutil.copy2(fp, folder / fp.name)
                        proofs += 1
                except OSError:
                    pass
        zpath = shutil.make_archive(str(att), "zip", root_dir=att)
        print(f"첨부 → 참고 제안서 {made}건 · 실적 증빙 파일 {proofs}개 → {zpath}")

    for r in prow[:10]:
        print(f"  {r['사업명(폴더)'][:40]} | {r['선정 여부']} | 분류 {r['맞은 분류']} | {r['참고 쪽과 이유(초안)'].splitlines()[0][:50] if r['참고 쪽과 이유(초안)'] else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
