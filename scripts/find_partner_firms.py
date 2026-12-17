"""화성시 산업안전 문화공간 디자인·실시설계 용역 컨소시엄 후보 업체 찾기 (2026-12-14 사용자 요청).

지일에 없는 자격: ③ 조경(엔지니어링 건설부문 조경 3584 · 기술사사무소 조경 1352)
                 ④ 전력기술관리법 전력시설물 설계업(종합·전문 1종 이상).
나라장터 공개 API로는 업체별 등록 업종을 바로 조회할 수 없어서, **그 면허를 요구한 과거 공고에 정상 투찰한 업체**
(그 공고 자격을 갖췄던 업체)를 모은다. 업체 소재지·사업자 상태·기업규모는 bizno.net 공개 화면으로 읽고
서울·경기 · 계속사업자 먼저 정렬한다. **서버 PC에서 실행**, 결과는 output/(공개 금지).

    py scripts/find_partner_firms.py                    # 2025-01-01 ~ 어제
    py scripts/find_partner_firms.py --from 2024-07-01

순서: ① 날짜마다 면허제한 목록(등록일 하루치) → 조경·전력설계 면허를 요구한 공고 → ② 그 공고 참가업체(개찰 전이면 건너뜀)
→ ③ 업체별로 묶음(두 면허 공고 모두 참가한 업체 먼저) → ④ 상위 업체 bizno.net 조회 → output/화성_컨소시엄_후보.csv
날짜별 결과는 output/partner_days.jsonl에 남겨 다시 실행하면 이어서 받는다(하루 호출 한도면 멈춤).
부정당업자 제재·면허 유효 여부는 나라장터에서 직접 확인해야 한다.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import os
import re
import sys
import time
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_bid_results import QUOTA_CODE, service_key  # noqa: E402

from nego import fields as F  # noqa: E402
from nego.http_client import ApiConfig, ApiError, ApiResultError, DataGoKrClient  # noqa: E402

OUT = ROOT / "output"


def kind_of(name: str) -> str:
    """면허제한 이름 → '조경' / '전력설계' / ''."""
    n = re.sub(r"\s", "", name)
    if re.search(r"3584|1352", n) or ("조경" in n and re.search(r"엔지니어링|기술사", n)):
        return "조경"
    if re.search(r"(전문|종합)설계업|전력시설물설계", n):
        return "전력설계"
    return ""


def pick(row: dict, *keys: str) -> str:
    for k in keys:
        v = row.get(k)
        if v not in (None, ""):
            return str(v).strip()
    return ""


def digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def day_notices(client: DataGoKrClient, day: str) -> dict[str, list[str]]:
    rows = client.fetch_all_pages(F.BID_NOTICE_BASE_URL, F.LICENSE_LIMIT_OPERATION,
                                  {"inqryDiv": "1", "inqryBgnDt": f"{day}0000", "inqryEndDt": f"{day}2359"}, f"면허제한 {day}")
    out: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        text = " ".join([pick(r, "lcnsLmtNm"), pick(r, "permsnIndstrytyList")])
        for part in re.split(r"[,\[\]]", text):
            k = kind_of(part)
            if k:
                out[f"{pick(r, 'bidNtceNo')}|{pick(r, 'bidNtceOrd')}"].add(k)
    return {k: sorted(v) for k, v in out.items()}


def bidders(client: DataGoKrClient, no: str, ord_: str) -> list[dict]:
    base = os.environ.get("SCSBID_BASE_URL", "").strip() or F.SCSBID_BASE_URL
    try:
        rows = client.fetch_all_pages(base, F.OPENING_BIDDERS_OPERATION, {"inqryDiv": "2", "bidNtceNo": no}, f"참가업체 {no}")
    except ApiResultError as err:
        if err.result_code == QUOTA_CODE:
            raise
        return []
    same = [r for r in rows if pick(r, "bidNtceOrd") == ord_]
    return same or rows


def bizno_info(bz: str, cache: dict) -> dict:
    if bz in cache and "직원수" in cache[bz]:  # 12/15 직원수 칸을 더함 — 예전 기록은 다시 조회
        return cache[bz]
    info = {"소재지": "", "사업자 상태": "", "기업규모": "", "전화번호": "", "직원수": ""}
    keys = {"회사주소": "소재지", "사업자 현재 상태": "사업자 상태", "기업규모": "기업규모", "전화번호": "전화번호", "종업원수": "직원수"}
    try:
        req = urllib.request.Request(f"https://bizno.net/article/{bz}", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            page = r.read().decode("utf-8", "ignore")
        for m in re.finditer(r"<th>\s*([^<]+?)\s*</th>\s*<td[^>]*>(.*?)</td>", page, re.S):
            key = keys.get(m.group(1).strip())
            if key:
                parts = [html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", p))).strip()
                         for p in re.split(r"</p>|<br\s*/?>", m.group(2), flags=re.I)]
                parts = [p.split("※")[0].strip() for p in parts if p.strip() and (key != "소재지" or re.search(r"[가-힣]", p))]
                info[key] = parts[0] if parts else ""
        cache[bz] = info
        time.sleep(1.0)
    except Exception as err:  # noqa: BLE001
        print(f"  {bz}: bizno 조회 실패 ({err})")
    return info


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--from", dest="begin", default="2025-01-01")
    p.add_argument("--to", dest="end", default="")
    p.add_argument("--top", type=int, default=60, help="bizno로 소재지를 볼 업체 수")
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    key = service_key()
    if not key:
        print("NARA_SERVICE_KEY 없음", file=sys.stderr)
        return 1
    client = DataGoKrClient(ApiConfig(service_key=key, timeout_sec=30.0, max_retries=3))
    client.config.num_of_rows = 999
    OUT.mkdir(exist_ok=True)
    days_path = OUT / "partner_days.jsonl"
    recs = [json.loads(x) for x in days_path.read_text(encoding="utf-8").splitlines() if x.strip()] if days_path.exists() else []
    done = {r["day"] for r in recs}
    begin = datetime.strptime(args.begin, "%Y-%m-%d").date()
    end = datetime.strptime(args.end, "%Y-%m-%d").date() if args.end else date.today() - timedelta(days=1)
    stopped = False
    seen = {fm["bz"] for r in recs for n in r["notices"] for fm in n["firms"] if fm["bz"]}
    try:
        with days_path.open("a", encoding="utf-8") as f:
            d = begin
            while d <= end:
                day = d.strftime("%Y%m%d")
                d += timedelta(days=1)
                if day in done:
                    continue
                found = day_notices(client, day)
                rec = {"day": day, "notices": []}
                for k, kinds in found.items():
                    no, ord_ = k.split("|")
                    rows = bidders(client, no, ord_)
                    firms = []
                    for b in rows:
                        rmrk = pick(b, "rmrk")
                        if rmrk and "정상" not in rmrk and not pick(b, "opengRank"):
                            continue
                        firms.append({"bz": digits(pick(b, "prcbdrBizno")), "name": pick(b, "prcbdrNm"),
                                      "ceo": pick(b, "prcbdrCeoNm", "rprsntvNm"), "rank": pick(b, "opengRank")})
                    rec["notices"].append({"no": no, "ord": ord_, "kinds": kinds, "firms": firms})
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                recs.append(rec)
                seen.update(fm["bz"] for n in rec["notices"] for fm in n["firms"] if fm["bz"])
                print(f"{day}: 조경·전력설계 요구 공고 {len(found)}건 · 모은 업체 누적 {len(seen)}곳")
    except ApiResultError as err:
        if err.result_code != QUOTA_CODE:
            raise
        stopped = True
        print("\n오늘 호출 한도 — 내일 같은 명령으로 이어서 받습니다.")
    except ApiError as err:
        stopped = True
        print(f"\n조회 실패로 멈춤: {str(err)[:200]}")

    firms: dict[str, dict] = {}
    for rec in recs:
        for n in rec["notices"]:
            for fm in n["firms"]:
                if not fm["bz"]:
                    continue
                x = firms.setdefault(fm["bz"], {"name": fm["name"], "ceo": fm["ceo"], "조경": 0, "전력설계": 0, "first": 0, "last": "", "nos": []})
                for k in n["kinds"]:
                    x[k] += 1
                x["first"] += fm["rank"] == "1"
                x["last"] = max(x["last"], rec["day"])
                x["nos"].append(n["no"])
    order = sorted(firms.items(), key=lambda kv: (-(kv[1]["조경"] > 0 and kv[1]["전력설계"] > 0),
                                                   -min(kv[1]["조경"], kv[1]["전력설계"]), -(kv[1]["조경"] + kv[1]["전력설계"])))
    cache_path = OUT / "bizno_cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    rows = []
    for i, (bz, x) in enumerate(order):
        info = bizno_info(bz, cache) if i < args.top else {}
        rows.append([f"{bz[:3]}-{bz[3:5]}-{bz[5:]}", x["name"], x["ceo"], x["조경"], x["전력설계"], x["first"], x["last"],
                     info.get("소재지", ""), info.get("사업자 상태", ""), info.get("기업규모", ""), info.get("전화번호", ""),
                     " ".join(sorted(set(x["nos"]))[-10:])])
    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    near = lambda r: 0 if re.match(r"(서울|경기)", r[7] or "") else 1  # noqa: E731
    closed = lambda r: 1 if re.search(r"폐업|휴업", r[8] or "") else 0  # noqa: E731
    rows.sort(key=lambda r: (closed(r), near(r)))
    path = OUT / "화성_컨소시엄_후보.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["사업자등록번호", "업체명", "대표자", "조경 공고 참가", "전력설계 공고 참가", "1순위", "마지막 참가일",
                    "소재지", "사업자 상태", "기업규모", "전화번호", "참가 공고(최근 10)"])
        w.writerows(rows)
    n = sum(len(r["notices"]) for r in recs)
    print(f"\n해당 공고 {n}건 · 업체 {len(rows)}곳 → {path}" + (" (중간에 멈춘 결과)" if stopped else ""))
    for r in rows[:8]:
        print("  ", r[1], r[7][:20], "조경", r[3], "전력", r[4], r[8])
    return 2 if stopped else 0


if __name__ == "__main__":
    sys.exit(main())
