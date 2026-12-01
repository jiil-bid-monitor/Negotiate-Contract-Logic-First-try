"""투찰내역에 기록한 공고 하나를 두고 '기준 사정률을 X%로 잡았다면 몇 등이었나'를 표로 보인다.

서버 PC에서: py scripts/bid_rank_by_rate.py R26BK01855683 [--co grida] [--from 99.0 --to 101.0 --step 0.1]
투찰 업체 목록은 서버 PC 투찰 기록(data/bid_log_bidders)에서 읽는다 — 개찰 결과를 받은 기록만 됨.
등수 셈은 투찰내역 비교 기록과 같음(webapp.bidresult.simulate — 지일 실제 줄은 경쟁에서 뺌).
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nego.bidrecommend import bid_amount  # noqa: E402
from webapp.bidlog import BidLog  # noqa: E402
from webapp.bidresult import simulate  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="기준 사정률별 개찰 등수")
    ap.add_argument("notice", help="공고번호(차수 없이도 됨)")
    ap.add_argument("--co", default="", help="회사(그리다면 grida)")
    ap.add_argument("--from", dest="lo", type=float, default=None)
    ap.add_argument("--to", dest="hi", type=float, default=None)
    ap.add_argument("--step", type=float, default=0.1)
    args = ap.parse_args(argv)

    folder = ROOT / "data" / args.co if args.co else ROOT / "data"
    log = BidLog(folder)
    key = args.notice.strip().upper().split("-")[0]
    entry = next((e for e in log.entries() if str(e.get("noticeNo", "")).upper().startswith(key)), None)
    if entry is None:
        print(f"투찰내역에 {key} 기록이 없습니다")
        return 1
    res = entry.get("result") or {}
    bidders = log.bidders(entry["id"])
    if res.get("status") != "완료" or not bidders:
        print("개찰 결과·투찰 업체 목록이 아직 없습니다 — 투찰내역에서 '결과 새로 고침' 뒤 다시")
        return 1
    basis = float(res.get("basisAmount") or entry.get("basis") or 0)
    lower = float(entry.get("lowerRate") or 0)
    a = float((res.get("aValue") if res.get("aValue") is not None else entry.get("aValue")) or 0)
    if not basis or not lower:
        print("기초금액·하한율이 없어 셀 수 없습니다")
        return 1
    actual = float(res.get("plannedPrice") or 0) / basis * 100 if res.get("plannedPrice") else None
    lo = args.lo if args.lo is not None else round((actual or 100) - 1.0, 1)
    hi = args.hi if args.hi is not None else round((actual or 100) + 1.5, 1)

    ranked = sum(1 for b in bidders if b.get("rank") is not None)
    print(f"{entry.get('title', '')} ({entry.get('noticeNo')})")
    print(f"참가 {len(bidders)}곳 · 하한선 통과 {ranked}곳 · 기초금액 {basis:,.0f} · 하한율 {lower}% · A값 {a:,.0f}"
          + (f" · 실제 사정률 {actual:.3f}%" if actual else ""))
    own = res.get("own") or {}
    if own.get("amount"):
        print(f"지일 실제 투찰 {float(own['amount']):,.0f}원 · {own.get('rank') or own.get('underRank') or '-'}등")
    print()
    print(f"{'기준 사정률':>10}  {'투찰금액':>14}  {'등수':>8}  {'하한가와 차이':>14}")
    rows = []
    r = lo
    while r <= hi + 1e-9:
        rows.append(round(r, 4))
        r += args.step
    if actual:
        rows.append(round(actual, 3))
    for rate in sorted(set(rows)):
        sim = simulate(bidders, entry, res, math.ceil(bid_amount(basis, rate, lower, a)))
        rank = sim.get("rank")
        rank_txt = "-" if rank is None else (f"{rank}등" if rank > 0 else f"미달({rank})")
        gap = sim.get("gapToFloor")
        mark = "  ← 실제 사정률" if actual and abs(rate - round(actual, 3)) < 1e-9 else ""
        print(f"{rate:>9.3f}%  {sim['amount']:>14,}  {rank_txt:>8}  {'' if gap is None else f'{gap:+,}':>14}{mark}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
