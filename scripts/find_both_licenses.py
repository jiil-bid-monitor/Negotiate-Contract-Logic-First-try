"""화성 컨소시엄 — 조경(3584·1352)과 전력시설물(7117 등) 등록 업종을 **둘 다** 가진 업체 찾기 (2026-12-14 사용자 요청).

find_partner_firms.py 결과(output/화성_컨소시엄_후보.csv — 조경·전력설계 요구 공고에 참가한 업체 전부)의 사업자번호마다
나라장터 사용자정보서비스로 등록 업종을 조회(firm_licenses.py와 같은 API)해, 두 업종이 모두 유효한 업체만 남김.
남은 업체는 bizno.net으로 소재지·사업자 상태·기업규모·전화를 붙이고 서울·경기 · 계속사업자 먼저 정렬.
**서버 PC에서 실행.** 조회 결과는 output/industry_cache.json에 남겨 다시 실행하면 이어서(하루 호출 한도에 걸리면 멈춤).

    py scripts/find_both_licenses.py
    py scripts/find_both_licenses.py --csv output/화성_컨소시엄_후보.csv

결과 output/화성_두면허_업체.csv
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_bid_results import QUOTA_CODE, service_key  # noqa: E402
from find_partner_firms import bizno_info  # noqa: E402
from firm_licenses import fetch, kind  # noqa: E402

from nego.http_client import ApiConfig, ApiError, ApiResultError, DataGoKrClient  # noqa: E402

OUT = ROOT / "output"


def digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=str(OUT / "화성_컨소시엄_후보.csv"))
    ap.add_argument("--min-power", type=int, default=1,
                    help="전력설계 요구 공고 참가 최소 횟수(12/14 사용자 — 7117은 설계·감리 통합 업종이라 설계업 공고 참가 기록이 있는 업체만)")
    ap.add_argument("--max-staff", type=int, default=300,
                    help="직원 수 상한(12/15 사용자 '중견이면 안 됨' — 엔지니어링업 중소기업 기준은 3년 평균매출 600억 이하라 "
                         "직원 수로 어림, bizno.net 국민연금 가입자 기준. 0이면 거르지 않음)")
    ap.add_argument("--seoul-gyeonggi", action="store_true", help="서울·경기 본사만 남김")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    raw = Path(a.csv).read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp949", errors="replace")
    cands = list(csv.DictReader(io.StringIO(text)))
    print(f"후보 {len(cands)}곳의 등록 업종 조회")
    key = service_key()
    if not key:
        print("NARA_SERVICE_KEY 없음(.env)")
        return 2
    client = DataGoKrClient(ApiConfig(service_key=key, timeout_sec=30.0, max_retries=2))
    cache_path = OUT / "industry_cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    stopped = False
    for i, c in enumerate(cands, 1):
        bz = digits(c.get("사업자등록번호"))
        if not bz or bz in cache:
            continue
        try:
            rows = fetch(client, bz)
        except ApiResultError as err:
            if err.result_code == QUOTA_CODE:
                stopped = True
                print("오늘 호출 한도 — 내일 같은 명령으로 이어서 조회합니다.")
                break
            rows = None
        except ApiError:
            rows = None
        if rows is not None:
            cache[bz] = [{"nm": str(r.get("indstrytyNm") or ""), "cd": str(r.get("indstrytyCd") or ""),
                          "st": str(r.get("indstrytyStatsNm") or ""), "exp": str(r.get("vldPrdExprtDt") or "")[:10]} for r in rows]
        if i % 50 == 0:
            cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            print(f"  {i}/{len(cands)}", flush=True)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

    both = []
    for c in cands:
        bz = digits(c.get("사업자등록번호"))
        hits = {"조경": [], "전력설계": []}
        for r in cache.get(bz, []):
            k = kind(f"{r['nm']} {r['cd']}")
            if k and not r["st"]:  # 상태 칸이 비면 유효
                hits[k].append(f"{r['nm']}({r['cd']})")
        if hits["조경"] and hits["전력설계"] and int(c.get("전력설계 공고 참가") or 0) >= a.min_power:
            both.append((c, hits))
    print(f"\n조회 {sum(1 for c in cands if digits(c.get('사업자등록번호')) in cache)}곳 · 두 업종 모두 유효 {len(both)}곳")

    bcache_path = OUT / "bizno_cache.json"
    bcache = json.loads(bcache_path.read_text(encoding="utf-8")) if bcache_path.exists() else {}
    rows_out, too_big = [], []
    for c, hits in both:
        bz = digits(c["사업자등록번호"])
        info = bizno_info(bz, bcache)
        rows_out.append([c["사업자등록번호"], c["업체명"], c.get("대표자", ""), info.get("소재지") or c.get("소재지", ""),
                         info.get("전화번호") or c.get("전화번호", ""), info.get("기업규모") or c.get("기업규모", ""),
                         info.get("사업자 상태") or c.get("사업자 상태", ""), ", ".join(hits["조경"]), ", ".join(hits["전력설계"]),
                         c.get("조경 공고 참가", ""), c.get("전력설계 공고 참가", ""), c.get("1순위", ""), c.get("마지막 참가일", ""),
                         info.get("직원수", "")])
        staff = int(digits(info.get("직원수")) or 0)
        if a.max_staff and staff > a.max_staff:
            too_big.append(rows_out.pop())
        elif a.seoul_gyeonggi and not re.match(r"(서울|경기)", rows_out[-1][3] or ""):
            rows_out.pop()
    bcache_path.write_text(json.dumps(bcache, ensure_ascii=False), encoding="utf-8")
    near = lambda r: 0 if re.match(r"(서울|경기)", r[3] or "") else 1  # noqa: E731
    closed = lambda r: 1 if re.search(r"폐업|휴업", r[6] or "") else 0  # noqa: E731
    rows_out.sort(key=lambda r: (closed(r), near(r), -(int(r[9] or 0) + int(r[10] or 0))))
    path = OUT / "화성_두면허_업체.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["사업자등록번호", "업체명", "대표자", "소재지", "전화번호", "기업규모", "사업자 상태", "조경 업종", "전력 업종",
                    "조경 공고 참가", "전력설계 공고 참가", "1순위", "마지막 참가일", "직원수"])
        w.writerows(rows_out)
    for r in rows_out[:15]:
        print(f"  {r[1]} | {r[3][:20]} | {r[4]} | {r[5]} | 직원 {r[13] or '모름'} | {r[6]}")
    if too_big:
        print(f"\n직원 {a.max_staff}명 넘어 뺀 업체 {len(too_big)}곳(중견 가능성): " + ", ".join(f"{r[1]}({r[13]})" for r in too_big))
    print(f"\n→ {path}" + (" (한도로 중간에 멈춘 결과)" if stopped else ""))
    return 2 if stopped else 0


if __name__ == "__main__":
    raise SystemExit(main())
