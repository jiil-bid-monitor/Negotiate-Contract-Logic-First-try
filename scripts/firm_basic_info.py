"""사업자번호로 나라장터 조달업체 기본정보를 조회해 '기업 구분(중소·중견 등)' 칸이 있는지 확인 (2026-12-15 사용자 요청 — 화성 컨소시엄).

**서버 PC에서 실행**(.env NARA_SERVICE_KEY, '조달청_나라장터 사용자정보서비스' 활용신청 — firm_licenses.py와 같은 서비스).
업체 기본정보 오퍼레이션 이름·응답 칸은 실응답으로 확인하기 전이라, 아래 후보 이름을 차례로 부르고 응답 칸을 전부 찍음.

    py scripts/firm_basic_info.py                         # 기본: 화성 후보 5곳
    py scripts/firm_basic_info.py 108-86-12371 132-81-06125

화면: 업체마다 응답 칸 전부(칸 이름 = 값), 중소·중견·대기업·소기업·소상공인 글자가 든 칸은 ◀ 표시.
원본은 output/업체_기본정보.json(회사 정보 — 저장소에 올리지 않음).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_bid_results import service_key  # noqa: E402

from nego.http_client import ApiConfig, ApiError, DataGoKrClient  # noqa: E402

FIRMS = {"132-81-06125": "(주)경호엔지니어링종합건축사사무소", "127-81-60942": "(주)케이지엔지니어링종합건축사사무소",
         "220-86-32319": "주식회사 동해종합기술공사", "108-86-12371": "(주)드림엔지니어링",
         "229-81-07980": "(주)제일엔지니어링종합건축사사무소"}
BASE = "https://apis.data.go.kr/1230000/ao/UsrInfoService02"
OPS = ["getPrcrmntCorpBasicInfo02", "getPrcrmntCorpInfo02", "getPrcrmntCorpBasicInfo"]  # 실응답 미확인 — 처음 되는 것
SIZE = re.compile(r"중소|중견|대기업|소기업|중기업|소상공|벤처|여성기업|장애인기업")
SIZE_KEY = re.compile(r"Entrprs|Scl|Smll|Mdl|Size|Kind|Div|Cls|Type", re.I)
OUT = ROOT / "output" / "업체_기본정보.json"


def fetch(client: DataGoKrClient, bz: str) -> tuple[str, list[dict]]:
    errors = []
    for op in OPS:
        for params in ({"inqryDiv": "1", "bizno": bz}, {"inqryDiv": "2", "bizno": bz}, {"bizno": bz}):
            try:
                rows = client.fetch_all_pages(BASE, op, params, f"기본정보 {bz}")
                if rows:
                    return f"{op} {params}", rows
                errors.append(f"{op} {params}: 0건")
            except ApiError as err:
                errors.append(f"{op} {params}: {str(err)[:100]}")
                if "SERVICE_KEY" in str(err) or "등록되지" in str(err):
                    raise
    raise ApiError("모두 실패 — " + " / ".join(errors[-4:]))


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    args = argv if argv is not None else sys.argv[1:]
    firms = {a: FIRMS.get(a, "") for a in args} if args else FIRMS
    key = service_key()
    if not key:
        print("NARA_SERVICE_KEY 없음(.env)")
        return 2
    client = DataGoKrClient(ApiConfig(service_key=key, timeout_sec=30.0, max_retries=1))
    out = {}
    for bz, name in firms.items():
        try:
            how, rows = fetch(client, re.sub(r"\D", "", bz))
        except ApiError as err:
            print(f"{name or bz}: 조회 실패 ({str(err)[:300]})")
            if "SERVICE_KEY" in str(err) or "등록되지" in str(err):
                print("  → 공공데이터포털에서 '조달청_나라장터 사용자정보서비스' 활용신청 확인")
                return 1
            continue
        out[bz] = {"name": name, "how": how, "rows": rows}
        print(f"\n{name or bz}  ({how}, {len(rows)}건)")
        for k, v in rows[0].items():
            mark = " ◀" if SIZE.search(str(v)) or (SIZE_KEY.search(k) and v) else ""
            print(f"  {k} = {v}{mark}")
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n원본 → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
