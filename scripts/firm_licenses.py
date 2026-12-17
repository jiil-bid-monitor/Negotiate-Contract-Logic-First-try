"""사업자번호로 나라장터 조달업체 등록 업종을 조회해 조경·전력설계 면허 보유를 확인 (2026-12-14 사용자 요청 — 화성 컨소시엄 후보 5곳).

**서버 PC에서 실행**(.env NARA_SERVICE_KEY). 조달청 '사용자정보서비스'(공공데이터포털)를 씀 — 활용신청이 안 돼 있으면
'SERVICE_KEY_IS_NOT_REGISTERED' 같은 오류가 나오니 공공데이터포털에서 '조달청_나라장터 사용자정보서비스'를 활용신청.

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
# 공식 명세(나라장터 사용자정보서비스 1.1): …/ao/UsrInfoService02/getPrcrmntCorpIndstrytyInfo02?bizno=사업자번호 10자리
BASE = "https://apis.data.go.kr/1230000/ao/UsrInfoService02"
OP = "getPrcrmntCorpIndstrytyInfo02"
OUT = ROOT / "output" / "업체_등록업종.csv"


def kind(text: str) -> str:
    t = re.sub(r"\s", "", text)
    if re.search(r"(?<!\d)(3584|1352)(?!\d)", t) or ("조경" in t and re.search(r"엔지니어링|기술사", t)):
        return "조경"
    if re.search(r"전력시설물|(전문|종합)설계업|전기설계", t):
        return "전력설계"
    return ""


def fetch(client: DataGoKrClient, bz: str) -> list[dict]:
    """조회구분(inqryDiv)이 필수 — 1부터 차례로(12/14 서버 PC: bizno만 주면 '필수값 입력 에러' 08)."""
    last = None
    for div in ("1", "2", "3"):
        try:
            return client.fetch_all_pages(BASE, OP, {"inqryDiv": div, "bizno": bz}, f"업종 {bz}")
        except ApiError as err:
            if "08" not in str(err):
                raise
            last = err
    raise last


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
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["사업자등록번호", "업체명", "업종명", "업종코드", "상태", "유효기간 만료", "구분"])
        for bz, name in firms.items():
            try:
                rows = fetch(client, re.sub(r"\D", "", bz))
            except ApiError as err:
                print(f"{name or bz}: 조회 실패 ({str(err)[:160]})")
                if "SERVICE_KEY" in str(err) or "등록되지" in str(err):
                    print("  → 공공데이터포털에서 '조달청_나라장터 사용자정보서비스' 활용신청이 필요합니다.")
                    return 1
                continue
            hits = {"조경": [], "전력설계": []}
            for r in rows:
                name_ = str(r.get("indstrytyNm") or "")
                code = str(r.get("indstrytyCd") or "")
                state = str(r.get("indstrytyStatsNm") or "")
                expire = str(r.get("vldPrdExprtDt") or "")[:10]
                k = kind(f"{name_} {code}")
                if k and not state:  # 상태 칸이 비면 유효('유효기간 경과' 등은 상태에 적힘)
                    hits[k].append(f"{name_}({code})")
                w.writerow([bz, name, name_, code, state or "유효", expire, k])
            print(f"{name or bz}  (등록 업종 {len(rows)}개)")
            print(f"  조경: {'있음 — ' + ', '.join(hits['조경']) if hits['조경'] else '없음'}")
            print(f"  전력시설물 설계업: {'있음 — ' + ', '.join(hits['전력설계']) if hits['전력설계'] else '없음'}")
    print(f"\n업종 전부 → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
