"""나라장터에서 '최저가' 낙찰 공고만 골라 개찰 결과를 모은다 — 투찰 계산기 최저가 금액의 근거 자료(2026-12-23 사용자 요청).

**서버 PC에서 실행**한다(결과는 output/ — 저장소에 올리지 않음).

    py scripts/fetch_lowest_bids.py                # 최근 1년, 최근 주부터. 다시 실행하면 이어서
    py scripts/fetch_lowest_bids.py --report       # 받은 자료의 1순위 비율만 다시 보기(나라장터 안 부름)

① 입찰공고 목록에서 낙찰방법·결정기준에 '최저가'가 있고(제한적최저가 제외) 낙찰하한율이 없는 공고를 고른다 → output/lowest_notices.jsonl
② 개찰이 지난 공고의 예비가격·참가업체 전체를 받는다(지일 분야 먼저) → output/lowest_results.jsonl
③ 1순위 금액 ÷ 기초금액·예정가격을 업무·참가 수별로 보인다.

파일 이름을 bid_results*.jsonl로 하지 않는다 — 추천 사정률·웹앱이 그 이름을 읽는다.
나라장터 개발계정은 서비스마다 하루 1,000번이고 자동 수집이 같은 인증키를 쓸 수 있어, 서비스마다 `--max-calls`(기본 300, 재시도 포함)에서 멈춘다.
이 수는 실행마다 새로 세므로 하루 한 번, 17시 수집 뒤에 실행한다.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_bid_results import PRICE_OPS, QUOTA_CODE, _same_ord, service_key  # noqa: E402

from nego import fields as F  # noqa: E402
from nego.bidcalc import is_lowest  # noqa: E402
from nego.bidfield import NO_TITLE, OTHER, classify  # noqa: E402
from nego.http_client import ApiConfig, ApiError, ApiResultError, DataGoKrClient  # noqa: E402

GIVE_UP_DAYS = 30   # 개찰 뒤 이만큼 지나도 결과가 없으면 '결과 없음'으로 끝냄
MAX_FAILS = 5       # 잇달아 이만큼 실패하면 그만둠(인증키·접속 문제)


class Budget(Exception):
    """이번 실행의 호출 수를 다 씀."""


class CountingClient(DataGoKrClient):
    def __init__(self, config: ApiConfig, limit: int):
        super().__init__(config)
        self.limit, self.calls = limit, 0

    def _call_once(self, *args, **kwargs):
        if self.calls >= self.limit:
            raise Budget()
        self.calls += 1
        return super()._call_once(*args, **kwargs)


def _num(value) -> float:
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


def read_jsonl(path: Path) -> list[dict]:
    out = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue  # 쓰다가 끊긴 줄
    return out


def append_jsonl(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def weeks(begin: date, today: date) -> list[tuple[date, date]]:
    """begin이 든 주부터 이번 주까지의 월~일 구간, 최근 것부터(구간이 실행마다 같아야 이어받는다)."""
    start = begin - timedelta(days=begin.weekday())
    out = []
    while start <= today:
        out.append((start, start + timedelta(days=6)))
        start += timedelta(days=7)
    return out[::-1]


def pick(rows: list[dict], work: str) -> list[dict]:
    """입찰공고 목록 행 → 최저가 공고만(제한적최저가·하한율 있는 것 제외). 취소공고는 표시해 남긴다."""
    out = []
    for row in rows:
        method, std = str(row.get("sucsfbidMthdNm") or ""), str(row.get("sucsfbidMthdAppStd") or "")
        no = str(row.get("bidNtceNo") or "").strip()
        if not no or not is_lowest(f"{method} {std}") or _num(row.get("sucsfbidLwltRate")) >= 50:
            continue
        out.append({"no": no, "ord": str(row.get("bidNtceOrd") or "").strip(), "work": work,
                    "title": str(row.get("bidNtceNm") or ""), "award_method": method, "award_std": std,
                    "opened_at": str(row.get("opengDt") or ""),
                    "institution": str(row.get("dminsttNm") or row.get("ntceInsttNm") or ""),
                    "contract_method": str(row.get("cntrctCnclsMthdNm") or ""),
                    # 비예가·단일예가는 예비가격 기초금액이 없을 수 있어 금액 칸도 남긴다(끝난 주는 다시 안 받음)
                    "price_method": str(row.get("prearngPrceDcsnMthdNm") or ""),
                    "est_price": str(row.get("presmptPrce") or ""),
                    "budget": str(row.get("asignBdgtAmt") or row.get("bdgtAmt") or ""),
                    "cancelled": "취소" in str(row.get("ntceKindNm") or "")})
    return out


def latest_notices(rows: list[dict]) -> list[dict]:
    """공고번호마다 마지막 차수 — 마지막이 취소면 뺀다."""
    found: dict[str, dict] = {}
    for row in rows:
        old = found.get(row["no"])
        if old is None or old["ord"] <= row["ord"]:
            found[row["no"]] = row
    return [r for r in found.values() if not r.get("cancelled")]


def collect_notices(client, out_dir: Path, begin: date, today: date, works: list[str]) -> list[str]:
    """최저가 공고를 주 단위로 모은다. 끝난 주는 상태 파일에 적어 다시 안 본다. 알릴 말 목록을 돌려준다."""
    state_path = out_dir / "lowest_state.json"
    try:
        done = set(json.loads(state_path.read_text(encoding="utf-8"))["done"])
    except (OSError, ValueError, KeyError):
        done = set()
    notes: list[str] = []
    fails = 0
    for first, last in weeks(begin, today):
        for work in works:
            key = f"{work} {first:%Y%m%d}"
            if key in done:
                continue
            params = {"inqryDiv": "1", "inqryBgnDt": f"{first:%Y%m%d}0000",
                      "inqryEndDt": f"{min(last, today):%Y%m%d}2359"}
            try:
                rows = client.fetch_all_pages(F.BID_NOTICE_BASE_URL, F.BID_NOTICE_OPERATIONS[work], params,
                                              f"공고 {work} {first}")
            except Budget:
                return notes + ["공고 목록: 이번 호출 수를 다 씀 — 내일 다시 실행하면 이어서 받음"]
            except ApiError as err:
                if isinstance(err, ApiResultError) and err.result_code == QUOTA_CODE:
                    return notes + ["공고 목록: 오늘 나라장터 호출 한도 — 내일 다시 실행"]
                notes.append(f"공고 목록 실패 {work} {first}: {str(err)[:150]}")
                fails += 1
                if fails >= MAX_FAILS:
                    return notes + ["잇달아 실패해 공고 목록을 그만둠"]
                continue
            fails = 0
            picked = pick(rows, work)
            append_jsonl(out_dir / "lowest_notices.jsonl", picked)
            if last < today:  # 이번 주는 더 올라오므로 다음에 다시 봄
                done.add(key)
                out_dir.mkdir(parents=True, exist_ok=True)
                state_path.write_text(json.dumps({"done": sorted(done)}, ensure_ascii=False), encoding="utf-8")
            print(f"  {work} {first}~{min(last, today)}: 공고 {len(rows)}건 중 최저가 {len(picked)}건")
    return notes


def _opened(text: str) -> datetime | None:
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d")
    except ValueError:
        return None


def waiting(notices: list[dict], results: list[dict], now: datetime) -> list[dict]:
    """개찰이 지났고 아직 결과를 못 받은 공고 — 지일 분야 먼저, 그 안에서 최근 개찰부터."""
    done = {r["no"] for r in results}
    out = [n for n in notices if n["no"] not in done and (at := _opened(n["opened_at"])) and at.date() < now.date()]
    out.sort(key=lambda n: n["opened_at"], reverse=True)
    out.sort(key=lambda n: classify(n["title"]) in (OTHER, NO_TITLE))
    return out


def collect_results(client, base_url: str, out_dir: Path, todo: list[dict], now: datetime) -> list[str]:
    notes: list[str] = []
    fails = got = 0
    for notice in todo:
        no, ord_, work = notice["no"], notice["ord"], notice["work"]
        params = {"inqryDiv": "2", "bidNtceNo": no}
        try:
            prices = client.fetch_all_pages(base_url, PRICE_OPS[work], params, f"예비가격 {no}")
            bidders = client.fetch_all_pages(base_url, F.OPENING_BIDDERS_OPERATION, params, f"참가업체 {no}")
        except Budget:
            notes.append("개찰 결과: 이번 호출 수를 다 씀 — 내일 다시 실행하면 이어서 받음")
            break
        except ApiError as err:
            if isinstance(err, ApiResultError) and err.result_code == QUOTA_CODE:
                notes.append("개찰 결과: 오늘 나라장터 호출 한도 — 내일 다시 실행")
                break
            notes.append(f"개찰 결과 실패 {no}: {str(err)[:150]}")
            fails += 1
            if fails >= MAX_FAILS:
                notes.append("잇달아 실패해 개찰 결과를 그만둠")
                break
            continue
        fails = 0
        if not bidders and (now - _opened(notice["opened_at"])).days <= GIVE_UP_DAYS:
            continue  # 아직 안 올라옴 — 다음에 다시
        append_jsonl(out_dir / "lowest_results.jsonl", [{
            "no": no, "ord": ord_, "work": work, "notice": notice,
            "prices": _same_ord(prices, ord_), "bidders": _same_ord(bidders, ord_),
            "fetched_at": now.isoformat(timespec="seconds")}])
        got += 1
        if got % 20 == 0:
            print(f"  개찰 결과 {got}건 받음")
    print(f"  개찰 결과 {got}건 받음")
    return notes


def winners(record: dict) -> list[dict | str]:
    """결과 한 건 → 분류(bidClsfcNo)마다 마지막 재입찰(rbidNo)의 1순위. 최저가로 볼 수 없으면 그 이유(글)."""
    groups: dict[str, list[dict]] = {}
    for b in record.get("bidders") or []:
        groups.setdefault(str(b.get("bidClsfcNo") or ""), []).append(b)
    if not groups:
        return ["결과 없음"]
    out: list[dict | str] = []
    for clsfc, rows in groups.items():
        rbid = max(str(b.get("rbidNo") or "") for b in rows)
        rows = [b for b in rows if str(b.get("rbidNo") or "") == rbid]
        if any(str(b.get("techEvlVal") or "").strip() for b in rows):
            out.append("기술평가 있음")
            continue
        if any("하한" in str(b.get("rmrk") or "") for b in rows):
            out.append("하한선 있음")
            continue
        ranked = {int(str(b["opengRank"]).strip()): _num(b.get("bidprcAmt")) for b in rows
                  if str(b.get("opengRank") or "").strip().isdigit() and _num(b.get("bidprcAmt"))}
        if 1 not in ranked:
            out.append("1순위 없음")
            continue
        if ranked[1] > min(ranked.values()):
            out.append("1순위가 최저가 아님")
            continue
        price = next((p for p in record.get("prices") or []
                      if str(p.get("bidClsfcNo") or "") == clsfc and str(p.get("rbidNo") or "") == rbid), {})
        basis, planned = _num(price.get("bssamt")), _num(price.get("plnprc"))
        if not basis:
            out.append("기초금액 없음")
            continue
        out.append({"amount": ranked[1], "basis": basis, "planned": planned,
                    "bidders": len({b.get("prcbdrBizno") for b in rows})})
    return out


def _spread(values: list[float]) -> str:
    if len(values) < 4:
        return " · ".join(f"{v:.1f}" for v in sorted(values))
    d = statistics.quantiles(values, n=10, method="inclusive")
    q = statistics.quantiles(values, n=4, method="inclusive")
    return f"10% {d[0]:.1f} · 25% {q[0]:.1f} · 중앙 {q[1]:.1f} · 75% {q[2]:.1f} · 90% {d[-1]:.1f}"


def report(results: list[dict]) -> str:
    skipped: dict[str, int] = {}
    rows: list[dict] = []
    for rec in results:
        notice = rec.get("notice") or {}
        name = f"{notice.get('award_method', '')} {notice.get('award_std', '')}"
        kind = "규격·2단계" if "규격" in name or "2단계" in name else "최저가"
        for w in winners(rec):
            if isinstance(w, str):
                skipped[w] = skipped.get(w, 0) + 1
            else:
                rows.append({**w, "kind": kind, "work": rec.get("work", "")})
    lines = [f"개찰 결과 {len(results)}건 · 1순위 비율을 셀 수 있는 것 {len(rows)}건"]
    if skipped:
        lines.append("뺀 것: " + " · ".join(f"{k} {v}" for k, v in sorted(skipped.items(), key=lambda x: -x[1])))
    bands = [("참가 1~4곳", 1, 4), ("참가 5~29곳", 5, 29), ("참가 30곳 이상", 30, 10**9)]
    for kind in ("최저가", "규격·2단계"):
        mine = [r for r in rows if r["kind"] == kind]
        if not mine:
            continue
        groups = [("전체", mine)] + [(w, [r for r in mine if r["work"] == w]) for w in ("물품", "용역", "공사")]
        groups += [(label, [r for r in mine if lo <= r["bidders"] <= hi]) for label, lo, hi in bands]
        lines.append(f"\n[{kind}] 1순위 금액 비율(%)")
        for label, g in groups:
            if not g:
                continue
            lines.append(f"  {label} {len(g)}건")
            lines.append("    ÷ 기초금액: " + _spread([r["amount"] / r["basis"] * 100 for r in g]))
            planned = [r["amount"] / r["planned"] * 100 for r in g if r["planned"]]
            if planned:
                lines.append("    ÷ 예정가격: " + _spread(planned))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="'최저가' 낙찰 공고의 개찰 결과 모으기")
    parser.add_argument("--from", dest="begin", default="", help="이 날짜가 든 주부터(YYYY-MM-DD, 기본 1년 전)")
    parser.add_argument("--works", default="물품,용역,공사", help="업무(쉼표로)")
    parser.add_argument("--max-calls", type=int, default=300, help="이번 실행에서 서비스마다 부를 최대 횟수(기본 300)")
    parser.add_argument("--dir", default=str(ROOT / "output"), help="저장 폴더(기본 output)")
    parser.add_argument("--report", action="store_true", help="받은 자료만 다시 보기")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    out_dir = Path(args.dir)

    if not args.report:
        key = service_key()
        if not key:
            print("나라장터 인증키가 없습니다 — NARA_SERVICE_KEY 환경변수나 레포 루트 .env를 확인하세요.", file=sys.stderr)
            return 1
        config = ApiConfig(service_key=key, timeout_sec=30.0, max_retries=3, max_pages=200)
        today = date.today()
        begin = datetime.strptime(args.begin, "%Y-%m-%d").date() if args.begin else today - timedelta(days=365)
        works = [w.strip() for w in args.works.split(",") if w.strip() in F.BID_NOTICE_OPERATIONS]
        notice_client = CountingClient(config, args.max_calls)
        print(f"① 최저가 공고 찾기 {begin} ~ {today} · {', '.join(works)}")
        notes = collect_notices(notice_client, out_dir, begin, today, works)
        notices = latest_notices(read_jsonl(out_dir / "lowest_notices.jsonl"))
        now = datetime.now()
        todo = waiting(notices, read_jsonl(out_dir / "lowest_results.jsonl"), now)
        print(f"② 최저가 공고 {len(notices)}건 · 개찰 결과 받을 것 {len(todo)}건")
        result_client = CountingClient(config, args.max_calls)
        base_url = os.environ.get("SCSBID_BASE_URL", "").strip() or F.SCSBID_BASE_URL
        notes += collect_results(result_client, base_url, out_dir, todo, now)
        print(f"호출: 공고 {notice_client.calls}번 · 개찰 결과 {result_client.calls}번")
        for note in notes:
            print(f"※ {note}")

    text = report(read_jsonl(out_dir / "lowest_results.jsonl"))
    print("\n③ " + text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
