"""협상에 의한 계약 · 전시 분야 · 사업금액 10억 이상 공고의 업체별 개찰 결과와 평가점수(입찰가격점수·기술평가점수·종합평점)를 모은다.

2026-12-08 사용자 요청 — 나라장터 개찰결과 화면(목록 + '기술/가격평가결과' 창)처럼 업체마다 순위·금액·점수를 모음.
**서버 PC에서 실행**한다(결과는 output/ — 저장소에 올리지 않음).

    py scripts/fetch_nego_scores.py --verify R25BK00654612      # 먼저: 이 공고에서 점수가 어느 칸에 오는지 확인
    py scripts/fetch_nego_scores.py --from 2024-01-01            # 수집(기본: 3년 전 ~ 어제)

순서: ① 개찰결과 목록(용역·물품·공사, 기간별)에서 공고명이 전시 분야인 공고 → ② 공고 조회로 낙찰방법 '협상' + 사업금액
(배정예산, 없으면 추정가격 × 1.1) 10억 이상만 → ③ 참가업체 전체 행을 받아 원본 그대로 `output/nego_scores.jsonl`에 저장
→ ④ 업체 한 줄씩 `output/협상평가점수.csv`(엑셀로 열림). 이미 받은 공고는 건너뜀 — 끊겨도 다시 실행하면 이어서.
점수 칸 = bidPrceEvlVal(입찰가격)·techEvlVal(기술평가)·totalEvlAmtVal(종합) — 12/08 실측. 없으면 이름 흔적·비고 글로 찾음.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_bid_results import QUOTA_CODE, service_key  # noqa: E402
from find_bid_targets import LIST_OPS, windows  # noqa: E402

from nego import fields as F  # noqa: E402
from nego.bidcalc import _latest  # noqa: E402
from nego.bidfield import classify  # noqa: E402
from nego.http_client import ApiConfig, ApiError, ApiResultError, DataGoKrClient  # noqa: E402

MIN_AMOUNT = 1_000_000_000
EXHIBIT_FIELD = "전시·체험"
# 점수 칸 이름 흔적(대소문자 무시) — 실응답 확인 전이라 넓게
SCORE_KEY = re.compile(r"scr|score|evl|eval|pnt|jdg|grd", re.I)
SCORE_TEXT = {
    "price": re.compile(r"(?:입찰)?가격(?:평가)?\s*점수?\s*[:：]?\s*(\d+(?:\.\d+)?)"),
    "tech": re.compile(r"기술(?:평가)?\s*점수?\s*[:：]?\s*(\d+(?:\.\d+)?)"),
    "total": re.compile(r"종합(?:평점|점수)?\s*[:：]?\s*(\d+(?:\.\d+)?)"),
}
# 2026-12-08 실측(R25BK00654612) — 참가업체 행의 점수 칸
KNOWN_SCORE_FIELDS = {"price": "bidPrceEvlVal", "tech": "techEvlVal", "total": "totalEvlAmtVal"}
CSV_HEAD = ["공고번호", "공고명", "수요기관", "개찰일", "사업금액", "업무", "순위", "사업자등록번호", "업체명", "대표자명",
            "입찰금액", "투찰률", "입찰가격점수", "기술평가점수", "종합평점", "비고"]


def _num(value) -> float | None:
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def is_exhibit(title: str) -> bool:
    return classify(title) == EXHIBIT_FIELD or "전시" in title.replace(" ", "")


def amount_of(row: dict) -> tuple[float | None, str]:
    """사업금액 — 배정예산, 없으면 추정가격 × 1.1. (금액, 종류)."""
    budget = _num(row.get("asignBdgtAmt"))
    if budget and budget >= 1000:
        return budget, "배정예산"
    est = _num(row.get("presmptPrce"))
    if est and est >= 1000:
        return est * 1.1, "추정가격×1.1"
    return None, ""


def is_negotiation(row: dict) -> bool:
    return "협상" in str(row.get("sucsfbidMthdNm") or "")


def scores_of(row: dict) -> dict:
    """참가업체 한 행 → {price, tech, total}. 이름에 점수 흔적이 있는 칸 먼저, 없으면 비고 글."""
    out: dict = {slot: _num(row.get(key)) for slot, key in KNOWN_SCORE_FIELDS.items() if _num(row.get(key)) is not None}
    for key, value in row.items():
        if not SCORE_KEY.search(key) or _num(value) is None:
            continue
        k = key.lower()
        slot = "price" if "prc" in k or "price" in k else "tech" if ("tchn" in k or "tech" in k or "tec" in k) \
            else "total" if ("tot" in k or "sum" in k or "gnrl" in k) else ""
        if slot and slot not in out:
            out[slot] = _num(value)
    text = " ".join(str(row.get(k) or "") for k in ("rmrk", "rmrkCntnts"))
    for slot, pat in SCORE_TEXT.items():
        m = pat.search(text)
        if m and slot not in out:
            out[slot] = float(m.group(1))
    return out


def _pick(row: dict, *keys: str) -> str:
    for k in keys:
        v = str(row.get(k) or "").strip()
        if v:
            return v
    return ""


def find_notices(client: DataGoKrClient, base_url: str, works: list[str], begin: date, end: date, days: int) -> dict[str, dict]:
    """개찰결과 목록에서 전시 분야 공고. {공고번호: {업무, 차수, 공고명, 개찰일}}."""
    found: dict[str, dict] = {}
    for work in works:
        for a, b in windows(begin, end, days):
            rows = client.fetch_all_pages(base_url, LIST_OPS[work], {"inqryDiv": "1", "inqryBgnDt": a, "inqryEndDt": b},
                                          f"개찰결과 {work} {a[:8]}")
            for row in rows:
                no, title = _pick(row, "bidNtceNo"), _pick(row, "bidNtceNm")
                if not no or not is_exhibit(title):
                    continue
                ord_ = _pick(row, "bidNtceOrd")
                if no in found and found[no]["차수"] >= ord_:
                    continue
                found[no] = {"업무": work, "차수": ord_, "공고명": title, "개찰일": _pick(row, "opengDt")[:16]}
            print(f"  {work} {a[:8]}~{b[:8]}: 개찰 {len(rows)}건 · 전시 분야 지금까지 {len(found)}건")
    return found


def notice_row(client: DataGoKrClient, no: str, work: str) -> dict | None:
    works = [work] + [w for w in F.BID_NOTICE_OPERATIONS if w != work]
    for w in works:
        row = _latest(client.fetch_all_pages(F.BID_NOTICE_BASE_URL, F.BID_NOTICE_OPERATIONS[w], {"inqryDiv": "2", "bidNtceNo": no},
                                             f"공고 {no}"), no)
        if row:
            return row
    return None


def bidders(client: DataGoKrClient, base_url: str, no: str, ord_: str) -> list[dict]:
    rows = client.fetch_all_pages(base_url, F.OPENING_BIDDERS_OPERATION, {"inqryDiv": "2", "bidNtceNo": no}, f"참가업체 {no}")
    if ord_:
        same = [r for r in rows if _pick(r, "bidNtceOrd") == ord_]
        rows = same or rows
    return rows


def flat_rows(rec: dict) -> list[list]:
    out = []
    for b in rec.get("bidders", []):
        s = scores_of(b)
        out.append([rec["no"], rec.get("title", ""), rec.get("institution", ""), rec.get("opened_at", ""),
                    round(rec["amount"]) if rec.get("amount") else "", rec.get("work", ""),
                    _pick(b, "opengRank"), _pick(b, "prcbdrBizno"), _pick(b, "prcbdrNm"), _pick(b, "prcbdrCeoNm", "rprsntvNm"),
                    _pick(b, "bidprcAmt"), _pick(b, "bidprcrt"), s.get("price", ""), s.get("tech", ""), s.get("total", ""),
                    _pick(b, "rmrk")])
    return out


def write_csv(path: Path, recs: list[dict]) -> int:
    rows = [r for rec in recs for r in flat_rows(rec)]
    rows.sort(key=lambda r: (r[3], r[0], _num(r[6]) or 9999))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEAD)
        w.writerows(rows)
    return len(rows)


def verify(client: DataGoKrClient, base_url: str, no: str) -> int:
    row = notice_row(client, no, "용역")
    if row:
        amount, kind = amount_of(row)
        print(f"공고: {_pick(row, 'bidNtceNm')}\n  낙찰방법: {_pick(row, 'sucsfbidMthdNm')} → 협상 {'예' if is_negotiation(row) else '아니오'}"
              f"\n  사업금액: {amount and f'{amount:,.0f}'} ({kind}) · 전시 분야 {'예' if is_exhibit(_pick(row, 'bidNtceNm')) else '아니오'}")
    else:
        print("공고 조회 결과 없음")
    rows = bidders(client, base_url, no, "")
    print(f"\n참가업체 {len(rows)}행 — 앞 3행의 칸 전부:")
    for r in rows[:3]:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    found = {k for r in rows for k, v in r.items() if SCORE_KEY.search(k) and _num(v) is not None}
    print(f"\n점수로 보이는 칸: {', '.join(sorted(found)) or '없음'}")
    print("읽은 점수: " + " | ".join(f"{_pick(r, 'prcbdrNm')} {scores_of(r)}" for r in rows[:5]))
    if not any(scores_of(r) for r in rows):
        print("→ 이 오퍼레이션엔 평가점수가 없습니다. 이 출력 전체를 Claude에게 보여 주세요.")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="협상·전시·10억 이상 공고의 업체별 개찰 결과·평가점수 모으기")
    p.add_argument("--verify", default="", help="공고번호 하나로 점수 칸 확인만")
    p.add_argument("--from", dest="begin", default="", help="개찰일 시작 YYYY-MM-DD(기본 3년 전)")
    p.add_argument("--to", dest="end", default="", help="개찰일 끝 YYYY-MM-DD(기본 어제)")
    p.add_argument("--works", default="용역,물품,공사")
    p.add_argument("--days", type=int, default=7, help="한 번에 조회할 날 수(기본 7)")
    p.add_argument("--min-amount", type=float, default=MIN_AMOUNT)
    p.add_argument("--out", default=str(ROOT / "output" / "nego_scores.jsonl"))
    p.add_argument("--sleep", type=float, default=0.3)
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    key = service_key()
    if not key:
        print("나라장터 인증키가 없습니다 — NARA_SERVICE_KEY 환경변수나 레포 루트 .env를 확인하세요.", file=sys.stderr)
        return 1
    client = DataGoKrClient(ApiConfig(service_key=key, timeout_sec=30.0, max_retries=3))
    client.config.num_of_rows = 999
    base_url = os.environ.get("SCSBID_BASE_URL", "").strip() or F.SCSBID_BASE_URL
    if args.verify:
        return verify(client, base_url, args.verify.split("-")[0])

    today = date.today()
    begin = datetime.strptime(args.begin, "%Y-%m-%d").date() if args.begin else today - timedelta(days=365 * 3)
    end = datetime.strptime(args.end, "%Y-%m-%d").date() if args.end else today - timedelta(days=1)
    works = [w.strip() for w in args.works.split(",") if w.strip() in LIST_OPS]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    recs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()] if out.exists() else []
    done = {r["no"] for r in recs}
    print(f"개찰 {begin} ~ {end} · {', '.join(works)} · 전시 분야 · 협상 · {args.min_amount / 1e8:g}억 이상")
    stopped = False
    try:
        found = find_notices(client, base_url, works, begin, end, args.days)
        todo = [(no, v) for no, v in found.items() if no not in done]
        print(f"\n전시 분야 개찰 {len(found)}건 · 새로 볼 공고 {len(todo)}건")
        kept = 0
        with out.open("a", encoding="utf-8") as f:
            for n, (no, item) in enumerate(todo, 1):
                row = notice_row(client, no, item["업무"])
                rec = {"no": no, "ord": item["차수"], "work": item["업무"], "title": item["공고명"], "opened_at": item["개찰일"],
                       "fetched_at": datetime.now().isoformat(timespec="seconds")}
                if row:
                    amount, kind = amount_of(row)
                    rec.update(institution=_pick(row, "dminsttNm", "ntceInsttNm"), award_method=_pick(row, "sucsfbidMthdNm"),
                               amount=amount, amount_kind=kind)
                ok = bool(row) and is_negotiation(row) and (rec.get("amount") or 0) >= args.min_amount
                if ok:
                    rec["bidders"] = bidders(client, base_url, no, item["차수"])
                    kept += 1
                else:
                    rec["skip"] = "공고 없음" if not row else "협상 아님" if not is_negotiation(row) else "10억 미만·금액 모름"
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                recs.append(rec)
                if n % 20 == 0 or n == len(todo):
                    print(f"  {n}/{len(todo)} · 대상 {kept}건")
                time.sleep(args.sleep)
    except ApiResultError as err:
        if err.result_code != QUOTA_CODE:
            raise
        stopped = True
        print("\n오늘 호출 한도에 걸려 멈춥니다 — 내일 같은 명령을 다시 실행하면 이어서 받습니다.")
    except ApiError as err:
        stopped = True
        print(f"\n조회 실패로 멈춤: {str(err)[:200]} — 다시 실행하면 이어서 받습니다.")
    targets = [r for r in recs if r.get("bidders")]
    csv_path = out.with_name("협상평가점수.csv")
    n_rows = write_csv(csv_path, targets)
    scored = sum(1 for r in targets if any(scores_of(b) for b in r["bidders"]))
    print(f"\n대상 공고 {len(targets)}건(점수 읽힌 공고 {scored}건) · 업체 {n_rows}줄 → {csv_path}")
    return 2 if stopped else 0


if __name__ == "__main__":
    sys.exit(main())
