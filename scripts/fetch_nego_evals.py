"""협상·전시·10억 이상 공고의 '제안서 평가결과(공개용)' 첨부 → 심사위원별 점수표 모으기 + 이상 점수 찾기.

2026-12-10 사용자 요청 — 심사위원과 업체 사이 비리(특정 업체만 비정상적으로 높게·다른 업체는 터무니없이 낮게)를 찾으려고
나라장터 '기술/가격평가결과' 창의 첨부(심사위원 × 업체 × 평가 항목 점수)를 모은다. 범위 = 2025·2026 개찰.
**서버 PC에서 실행**(결과는 output/ — 저장소에 올리지 않음, 심사위원 이름이 들어 있음).

먼저 대상 공고 목록(fetch_nego_scores.py — 업체별 기술평가점수)을 2025년부터 채운다:
    py scripts/fetch_nego_scores.py --from 2025-01-01
그다음:
    py scripts/fetch_nego_evals.py --probe R26BK01xxxxxx    # 평가결과 첨부 주소가 API 어느 칸에 오는지 확인(처음 한 번)
    py scripts/fetch_nego_evals.py                          # 주소를 찾으면 받아서 읽고 정리
    py scripts/fetch_nego_evals.py --files "평가결과 폴더"    # API에 없으면: 화면에서 받은 파일들을 넣은 폴더를 읽음

결과(output/):
    심사위원점수.csv       공고 · 심사위원 · 업체 기호 · 짐작한 업체명 · 평가 항목 · 점수 (한 줄 = 점수 하나)
    심사위원_살펴볼것.csv  다른 위원보다 한 업체만 크게 높게/낮게 준 경우, 그 위원을 빼면 1등이 바뀌는 경우
    심사위원명단.csv       공고마다 공개된 평가위원 명단 + 그 공고 1등 업체
    심사위원_반복.csv      같은 위원이 들어간 공고에서 같은 업체가 2번 이상 1등
    평가결과_못읽음.csv    받았지만 표를 못 읽은 공고(모양이 다른 서식 — 원문은 평가결과_원문/)
"""

from __future__ import annotations

import argparse
import csv
import difflib
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import requests  # noqa: E402

from fetch_bid_results import service_key  # noqa: E402
from fetch_nego_scores import _pick, bidders as fetch_bidders, notice_row, scores_of  # noqa: E402

from nego import evalscore as E  # noqa: E402
from nego import fields as F  # noqa: E402
from nego.attachments import AttachmentError, extract_text  # noqa: E402
from nego.http_client import ApiConfig, ApiError, DataGoKrClient  # noqa: E402

OUT = ROOT / "output"
DOC_EXT = (".hwp", ".hwpx", ".pdf", ".zip", ".docx")
# 첨부 주소로 볼 칸 — 이름·값에 이 흔적
URL_KEY = re.compile(r"url|file|atch|doc|dwld|down", re.I)
EVAL_WORD = re.compile(r"평가\s*결과|평가결과|심사\s*결과|평가표|채점")


def _norm(s: str) -> str:
    return re.sub(r"[\s·ㆍ\-_.,()\[\]「」『』]", "", s or "")


def load_targets(path: Path, since: str, until: str) -> list[dict]:
    recs = []
    for x in (path.read_text(encoding="utf-8").splitlines() if path.exists() else []):
        try:
            recs.append(json.loads(x)) if x.strip() else None
        except json.JSONDecodeError:              # 수집 중이라 마지막 줄이 덜 써졌을 때
            continue
    out = []
    for r in recs:
        if not r.get("bidders"):
            continue
        day = (r.get("opened_at") or "")[:10].replace("-", "")
        if since and day and day < since.replace("-", ""):
            continue
        if until and day and day > until.replace("-", ""):
            continue
        out.append(r)
    return out


def bidder_list(rec: dict) -> list[dict]:
    out = []
    for b in rec.get("bidders", []):
        s = scores_of(b)
        out.append({"name": _pick(b, "prcbdrNm"), "bizno": _pick(b, "prcbdrBizno"), "rank": _pick(b, "opengRank"),
                    "tech": s.get("tech"), "price": s.get("price"), "total": s.get("total")})
    return out


def url_fields(row: dict) -> list[tuple[str, str]]:
    """행에서 주소(http)로 보이는 칸 [(칸 이름, 값)]."""
    return [(k, str(v)) for k, v in row.items() if isinstance(v, str) and v.strip().lower().startswith("http")
            or (URL_KEY.search(k) and str(v or "").strip())]


def eval_urls(rows: list[dict]) -> list[tuple[str, str]]:
    """행들에서 평가결과 첨부로 보이는 (파일 이름, 주소). 같은 칸 번호의 이름 칸(…Nm)을 같이 봄."""
    found = []
    for row in rows:
        for k, v in row.items():
            if not (isinstance(v, str) and v.strip().lower().startswith("http")):
                continue
            stem = re.sub(r"(?i)url", "", k)
            name = ""
            for nk in (stem + "Nm", stem + "Name", k.replace("Url", "Nm"), k.replace("url", "nm")):
                if row.get(nk):
                    name = str(row[nk])
                    break
            if EVAL_WORD.search(name) or EVAL_WORD.search(k) or re.search(r"(?i)evl|eval", k):
                found.append((name or k, v.strip()))
    return found


def probe(client: DataGoKrClient, base_url: str, no: str) -> int:
    print(f"공고 {no} — 평가결과 첨부 주소 찾기\n")
    rows: list[tuple[str, dict]] = []
    nrow = notice_row(client, no, "용역")
    if nrow:
        rows.append(("공고", nrow))
    for r in fetch_bidders(client, base_url, no, ""):
        rows.append(("참가업체", r))
    for label, op in F.SCSBID_OPERATIONS.items():
        try:
            got = client.fetch_all_pages(base_url, op, {"inqryDiv": "2", "bidNtceNo": no}, f"{label} {no}")
        except ApiError as err:
            print(f"  {label}: 조회 실패 {str(err)[:80]}")
            continue
        rows += [(label, r) for r in got]
    for label, r in rows:
        hits = url_fields(r)
        if hits:
            print(f"[{label}]")
            for k, v in hits:
                print(f"  {k} = {v[:160]}")
    found = eval_urls([r for _, r in rows])
    print("\n평가결과로 보이는 첨부: " + (", ".join(f"{n} → {u[:80]}" for n, u in found) if found else "없음"))
    if not found:
        print("→ API엔 없음. 이 출력 전체를 Claude에게 보여 주세요(다른 칸 이름일 수 있음). 그동안은 화면에서 받은 파일을 --files 폴더로.")
    return 0


def read_file(path: Path) -> str:
    return extract_text(path.read_bytes(), path.suffix.lstrip("."))


def match_file(text: str, name: str, recs: list[dict]) -> dict | None:
    """파일 → 공고. 파일 이름의 공고번호 먼저, 아니면 문서 제목과 공고명 비슷한 정도."""
    m = re.search(r"R\d{2}[A-Z]{2}\d{8}", name)
    if m:
        hit = next((r for r in recs if r["no"] == m.group(0)), None)
        if hit:
            return hit
    title = E.parse(text).title or name
    best, score = None, 0.0
    for r in recs:
        a, b = _norm(title), _norm(r.get("title", ""))
        s = 1.0 if a and (a in b or b in a) else difflib.SequenceMatcher(None, a, b).ratio()
        if s > score:
            best, score = r, s
    return best if score >= 0.8 else None


def save_text(no: str, text: str) -> None:
    d = OUT / "평가결과_원문"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{no}.txt").write_text(text, encoding="utf-8")


def analyse(rec: dict, text: str, results: dict) -> None:
    bl = bidder_list(rec)
    doc = E.parse(text, n_companies=len(bl) or None)
    if not doc.sheets:
        doc = E.parse(text)
    save_text(rec["no"], text)
    analyse_doc(rec, doc, results, "첨부 파일")


MANUAL = OUT / "평가결과_직접입력.csv"


def read_manual(path: Path) -> dict[str, list[dict]]:
    """스캔본·손글씨를 사람이 옮겨 적은 표 — 공고번호, 심사위원, 업체, 평가항목(비우면 합계), 점수."""
    if not path.exists():
        return {}
    out: dict[str, list[dict]] = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            no = (r.get("공고번호") or "").strip().split("-")[0]
            if no and (r.get("점수") or "").strip():
                out.setdefault(no, []).append(r)
    return out


def analyse_doc(rec: dict, doc, results: dict, source: str) -> None:
    bl = bidder_list(rec)
    base = {"공고번호": rec["no"], "공고명": rec.get("title", ""), "수요기관": rec.get("institution", ""),
            "개찰일": rec.get("opened_at", ""), "사업금액": round(rec["amount"]) if rec.get("amount") else "",
            "점수 출처": source}
    if not doc.sheets:
        results["fail"].append({**base, "이유": "; ".join(doc.problems) or "표 없음"})
        return
    mapping, how = E.map_companies(doc, bl)
    final = E.final_scores(doc)
    winner = doc.companies[max(range(len(final)), key=lambda i: final[i])]
    win_name = mapping.get(winner, {}).get("name", "")
    for s in doc.sheets:
        for item, vals in s.items + [("합계", s.totals())]:
            for c, v in zip(s.companies, vals):
                results["scores"].append({**base, "심사위원": s.evaluator, "업체 기호": c,
                                          "업체명(짐작)": mapping.get(c, {}).get("name", ""), "업체 맞춤": how,
                                          "평가 항목": item, "점수": v})
    for a in E.anomalies(doc):
        results["flags"].append({**base, **a, "업체명(짐작)": mapping.get(a["업체"], {}).get("name", ""),
                                 "1등 업체명(짐작)": win_name, "업체 맞춤": how})
    for p in doc.roster:
        results["roster"].append({**base, **p, "위원 수": len(doc.sheets), "1등 업체(짐작)": win_name or winner})
    if doc.problems:
        results["fail"].append({**base, "이유": "일부만 읽음: " + "; ".join(doc.problems)})
    results["done"] += 1


def write(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.unlink(missing_ok=True)
        return
    head = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, head)
        w.writeheader()
        w.writerows(rows)


def repeats(roster: list[dict]) -> list[dict]:
    """같은 위원(성명+소속)이 들어간 공고에서 같은 업체가 2번 이상 1등."""
    seen: dict[tuple, list] = defaultdict(list)
    for r in roster:
        seen[(r.get("성명", ""), r.get("소속", ""), r.get("1등 업체(짐작)", ""))].append(r["공고번호"])
    total = Counter((r.get("성명", ""), r.get("소속", "")) for r in roster)
    out = [{"성명": k[0], "소속": k[1], "1등 업체": k[2], "같이 든 공고 수": len(v), "위원으로 든 공고 수": total[k[:2]],
            "공고번호": " ".join(sorted(set(v)))} for k, v in seen.items() if len(set(v)) >= 2 and k[2]]
    return sorted(out, key=lambda r: -r["같이 든 공고 수"])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="협상 공고 제안서 평가결과(심사위원별 점수) 모으기")
    p.add_argument("--probe", default="", help="공고번호 하나로 평가결과 첨부 주소가 어느 칸에 오는지 확인")
    p.add_argument("--files", default="", help="화면에서 받은 평가결과 파일 폴더(하위 폴더 포함)")
    p.add_argument("--scores", default=str(OUT / "nego_scores.jsonl"), help="fetch_nego_scores.py 결과")
    p.add_argument("--manual", default=str(MANUAL), help="스캔본 점수를 옮겨 적은 CSV(공고번호,심사위원,업체,평가항목,점수)")
    p.add_argument("--from", dest="since", default="2025-01-01")
    p.add_argument("--to", dest="until", default="2026-12-31")
    p.add_argument("--sleep", type=float, default=0.3)
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    base_url = os.environ.get("SCSBID_BASE_URL", "").strip() or F.SCSBID_BASE_URL
    client = None
    if not args.files:
        key = service_key()
        if not key:
            print("나라장터 인증키가 없습니다 — NARA_SERVICE_KEY 환경변수나 레포 루트 .env를 확인하세요.", file=sys.stderr)
            return 1
        client = DataGoKrClient(ApiConfig(service_key=key, timeout_sec=30.0, max_retries=3))
        client.config.num_of_rows = 999
    if args.probe:
        return probe(client, base_url, args.probe.split("-")[0])

    recs = load_targets(Path(args.scores), args.since, args.until)
    print(f"대상 공고 {len(recs)}건 (개찰 {args.since} ~ {args.until}, {args.scores})")
    if not recs:
        print("먼저 py scripts/fetch_nego_scores.py --from 2025-01-01 로 대상 공고를 모으세요.")
        return 1
    results: dict = {"scores": [], "flags": [], "roster": [], "fail": [], "done": 0}
    got: set[str] = set()
    manual = read_manual(Path(args.manual))
    by_no = {r["no"]: r for r in recs}
    for no, rows in manual.items():          # 직접 입력이 파일 읽기보다 먼저
        rec = by_no.get(no) or {"no": no, "title": "", "bidders": []}
        analyse_doc(rec, E.from_rows(rows), results, "직접 입력")
        got.add(no)
    if manual:
        print(f"직접 입력 {len(manual)}건 ({args.manual})")
    if args.files:
        files = [f for f in Path(args.files).rglob("*") if f.suffix.lower() in DOC_EXT]
        print(f"폴더 파일 {len(files)}개")
        for f in files:
            try:
                text = read_file(f)
            except AttachmentError as err:
                print(f"  못 읽음 {f.name}: {err}")
                continue
            rec = match_file(text, f.name, recs)
            if not rec:
                print(f"  공고를 못 찾음: {f.name}")
                continue
            if rec["no"] in got:
                continue
            got.add(rec["no"])
            analyse(rec, text, results)
    else:
        store = OUT / "평가결과_파일"
        store.mkdir(parents=True, exist_ok=True)
        session = requests.Session()
        none = 0
        for n, rec in enumerate(recs, 1):
            if rec["no"] in got:
                continue
            have = sorted(store.glob(f"{rec['no']}_*"))
            if not have:
                rows = list(rec.get("bidders", []))
                try:
                    nrow = notice_row(client, rec["no"], rec.get("work", "용역"))
                    if nrow:
                        rows.append(nrow)
                except ApiError:
                    pass
                for name, url in eval_urls(rows):
                    try:
                        res = session.get(url, timeout=60)
                        res.raise_for_status()
                    except requests.RequestException as err:
                        print(f"  {rec['no']} 받기 실패: {err}")
                        continue
                    ext = Path(name).suffix if Path(name).suffix.lower() in DOC_EXT else ".hwp"
                    stem = re.sub(r'[\\/:*?"<>|]', "_", Path(name).stem)[:60]
                    path = store / f"{rec['no']}_{stem}{ext}"
                    path.write_bytes(res.content)
                    have.append(path)
                time.sleep(args.sleep)
            if not have:
                none += 1
                continue
            for path in have[:1]:
                try:
                    analyse(rec, read_file(path), results)
                    got.add(rec["no"])
                except AttachmentError as err:
                    results["fail"].append({"공고번호": rec["no"], "공고명": rec.get("title", ""), "이유": f"파일 못 읽음: {err}"})
            if n % 20 == 0 or n == len(recs):
                print(f"  {n}/{len(recs)} · 읽음 {results['done']} · 첨부 못 찾음 {none}")
        if none == len(recs):
            print("\nAPI 응답에서 평가결과 첨부 주소를 하나도 못 찾았습니다 — --probe 공고번호 출력을 Claude에게 보여 주세요.")
    why = {}
    log = OUT / "g2b_평가결과_기록.jsonl"      # g2b_evalfiles.py 기록 — 비공개 사유 등
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                x = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not x.get("ok"):
                why[x.get("no")] = (x.get("비공개 사유") or "", re.sub(r"\s+", " ", x.get("error") or "")[:120])
    missing = [{"공고번호": r["no"], "공고명": r.get("title", ""), "수요기관": r.get("institution", ""),
                "개찰일": r.get("opened_at", ""), "비공개 사유": why.get(r["no"], ("", ""))[0],
                "받기 기록": why.get(r["no"], ("", ""))[1]}
               for r in recs if r["no"] not in got]
    write(OUT / "심사위원점수.csv", results["scores"])
    write(OUT / "심사위원_살펴볼것.csv", results["flags"])
    write(OUT / "심사위원명단.csv", results["roster"])
    write(OUT / "심사위원_반복.csv", repeats(results["roster"]))
    write(OUT / "평가결과_못읽음.csv", results["fail"])
    write(OUT / "평가결과_없는공고.csv", missing)
    print(f"\n읽은 공고 {results['done']}건 · 살펴볼 것 {len(results['flags'])}줄 · 못 읽음 {len(results['fail'])}건 · "
          f"평가결과 없는 공고 {len(missing)}건 → {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
