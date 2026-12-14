"""사업자번호로 나라장터 조달업체 등록 업종을 조회해 조경·전력설계 면허 보유를 확인 (2026-12-14 사용자 요청 — 화성 컨소시엄 후보 5곳).

**서버 PC에서 실행**(.env NARA_SERVICE_KEY). 조달청 '사용자정보서비스'(공공데이터포털)를 씀 — 활용신청이 안 돼 있으면
'SERVICE_KEY_IS_NOT_REGISTERED' 같은 오류가 나오니 공공데이터포털에서 '조달청_나라장터 사용자정보서비스'를 활용신청.
주소·오퍼레이션 이름을 확실히 몰라 후보를 차례로 시험하고, 처음 응답한 것을 씀(화면에 어떤 것이 됐는지 찍음).

    py scripts/firm_licenses.py                       # 기본: 화성 후보 5곳
    py scripts/firm_licenses.py 759-81-01003 108-86-12371

결과 output/업체_등록업종.csv(업체마다 등록 업종 전부)와 화면 요약(조경 3584·1352 / 전력시설물 설계업 보유 여부).
"""

from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_bid_results import service_key  # noqa: E402

from nego.http_client import ApiConfig, ApiError, DataGoKrClient  # noqa: E402

FIRMS = {"759-81-01003": "(주)광명엔지니어링건축사사무소", "108-86-12371": "(주)드림엔지니어링",
         "135-81-18988": "(주)유원엔지니어링건축사사무소", "132-81-12608": "(주)다인씨엠건축사사무소",
         "764-81-00608": "(주)디엠에이앤씨건축사사무소"}
BASES = ["https://apis.data.go.kr/1230000/ao/UsrInfoService", "https://apis.data.go.kr/1230000/UsrInfoService",
         "https://apis.data.go.kr/1230000/ao/UsrInfoService02", "https://apis.data.go.kr/1230000/UsrInfoService02"]
OPS = ["getPrcrmntCorpIndstrytyInfo", "getPrcrmntCorpIndstrytyInfo02", "getPrcrmntCorpIndstrytyInfo01"]
PARAMS = [lambda b: {"bizno": b}, lambda b: {"inqryDiv": "3", "bizno": b}, lambda b: {"inqryDiv": "1", "bizno": b},
          lambda b: {"corpBizrno": b}]
OUT = ROOT / "output" / "업체_등록업종.csv"


def kind(text: str) -> str:
    t = re.sub(r"\s", "", text)
    if re.search(r"(?<!\d)(3584|1352)(?!\d)", t) or ("조경" in t and re.search(r"엔지니어링|기술사", t)):
        return "조경"
    if re.search(r"전력시설물|(전문|종합)설계업|전기설계", t):
        return "전력설계"
    return ""


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    args = (argv if argv is not None else sys.argv[1:])
    firms = {a: FIRMS.get(a, "") for a in args} if args else FIRMS
    key = service_key()
    if not key:
        print("NARA_SERVICE_KEY 없음(.env)")
        return 2
    client = DataGoKrClient(ApiConfig(service_key=key, timeout_sec=30.0, max_retries=1))
    found = None  # (base, op, params 함수)
    first = next(iter(firms))
    errors = []
    for base in BASES:
        for op in OPS:
            for pf in PARAMS:
                try:
                    rows = client.fetch_all_pages(base, op, pf(re.sub(r"\D", "", first)), "업종 조회")
                except ApiError as err:
                    errors.append(f"{base.rsplit('/', 1)[-1]}/{op} {list(pf('x'))}: {str(err)[:90]}")
                    continue
                if rows:
                    found = (base, op, pf)
                    break
            if found:
                break
        if found:
            break
    if not found:
        print("조회 방법을 찾지 못했습니다. 시험한 것과 오류:")
        for e in errors[:12]:
            print("  " + e)
        print("→ 공공데이터포털에서 '조달청_나라장터 사용자정보서비스' 활용신청 여부와 상세 기능 이름을 확인해 알려 주세요.")
        return 1
    base, op, pf = found
    print(f"조회 방법: {base} / {op} / {list(pf('x'))}\n")
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["사업자등록번호", "업체명", "등록 업종(원문)", "구분"])
        for bz, name in firms.items():
            try:
                rows = client.fetch_all_pages(base, op, pf(re.sub(r"\D", "", bz)), f"업종 {bz}")
            except ApiError as err:
                print(f"{name or bz}: 조회 실패 ({str(err)[:80]})")
                continue
            hits = {"조경": [], "전력설계": []}
            for r in rows:
                text = " / ".join(str(v) for k, v in r.items() if v and re.search(r"[Nn]m|[Cc]d|indstryty|Indstryty", k))
                k = kind(text)
                if k:
                    hits[k].append(text)
                w.writerow([bz, name or str(r.get("corpNm") or ""), text or json.dumps(r, ensure_ascii=False)[:300], k])
            print(f"{name or bz}  ({len(rows)}개 업종)")
            print(f"  조경: {'있음 — ' + hits['조경'][0][:60] if hits['조경'] else '없음'}")
            print(f"  전력시설물 설계업: {'있음 — ' + hits['전력설계'][0][:60] if hits['전력설계'] else '없음'}")
    print(f"\n업종 전부 → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
