"""공고번호마다 낙찰방법·계약방법을 나라장터 공고 조회로 출력한다(서버 PC에서 — 인증키 필요).

    py scripts/notice_methods.py 20240730250 R25BK01183008 ...
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_bid_results import service_key  # noqa: E402
from fetch_nego_scores import notice_row  # noqa: E402

from nego.http_client import ApiConfig, ApiError, DataGoKrClient  # noqa: E402


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    key = service_key()
    if not key:
        print("나라장터 인증키가 없습니다 — NARA_SERVICE_KEY 환경변수나 레포 루트 .env를 확인하세요.", file=sys.stderr)
        return 1
    client = DataGoKrClient(ApiConfig(service_key=key, timeout_sec=30.0, max_retries=3))
    for no in argv:
        no = no.split("-")[0].strip()
        try:
            row = notice_row(client, no, "물품")
        except ApiError as e:
            print(f"{no}\t조회 실패: {e}")
            continue
        if not row:
            print(f"{no}\t공고를 찾지 못함")
            continue
        print("\t".join([
            no,
            row.get("sucsfbidMthdNm") or "-",
            row.get("cntrctCnclsMthdNm") or "-",
            row.get("bidNtceNm") or "",
            row.get("dminsttNm") or row.get("ntceInsttNm") or "",
        ]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
