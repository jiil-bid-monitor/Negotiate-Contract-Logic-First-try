"""공고번호 하나의 나라장터 입찰공고 응답 칸을 전부 보여 줌 — 화면 값이 API 어느 칸에 오는지 확인용(2026-12-04: '2단계경쟁입찰' 칸 찾기).

서버 PC(저장소 폴더, .env에 NARA_SERVICE_KEY):
  py scripts/notice_fields.py R26BK01871744 [찾을낱말 …]   (.env의 NARA_SERVICE_KEY를 직접 읽음)
공사·물품·용역 조회를 다 해 보고, 빈 칸 빼고 '칸 이름 = 값'을 찍음. 찾을 낱말(기본: 2단계·규격·최저가)이 든 칸은 맨 앞에 ★.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nego import bidcalc  # noqa: E402
from nego import fields as F  # noqa: E402
from nego.config import load_config  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__)
        return 2
    try:  # Git Bash에서 한글이 깨지지 않게(12/04 — cp949로 찍혀 ▒로 나왔음)
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    if not os.environ.get("NARA_SERVICE_KEY"):  # 'source .env'는 빈칸 든 값을 명령으로 실행함 — 파이썬에서 그 줄만 읽음
        from quantdocs.vault import read_env
        os.environ["NARA_SERVICE_KEY"] = read_env("NARA_SERVICE_KEY") or ""
    no = argv[0].split("-")[0].strip()
    words = argv[1:] or ["2단계", "규격", "최저가"]
    config = load_config()
    if not config.api.service_key:
        print("NARA_SERVICE_KEY가 없습니다 — 저장소 폴더 .env에 NARA_SERVICE_KEY 줄이 있는지 확인")
        return 1
    client = bidcalc.make_client(config.api)
    found = 0
    for wt, op in F.BID_NOTICE_OPERATIONS.items():
        try:
            rows = client.fetch_all_pages(F.BID_NOTICE_BASE_URL, op, {"inqryDiv": "2", "bidNtceNo": no}, f"칸 확인/{wt}")
        except Exception as e:  # noqa: BLE001
            print(f"[{wt}] 조회 실패: {e}")
            continue
        rows = [r for r in rows if str(r.get("bidNtceNo") or "").strip() == no]
        for r in rows:
            found += 1
            print(f"\n=== {wt} · {no}-{r.get('bidNtceOrd', '')} ({len(r)}칸) ===")
            items = [(k, str(v).strip()) for k, v in r.items() if v not in (None, "") and str(v).strip()]
            hit = lambda v: any(w in v for w in words)  # noqa: E731
            for k, v in sorted(items, key=lambda kv: not hit(kv[1])):
                print(f"{'★ ' if hit(v) else '  '}{k} = {v[:200]}")
    if not found:
        print(f"{no} — 공사·물품·용역 어디에서도 못 찾음")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
