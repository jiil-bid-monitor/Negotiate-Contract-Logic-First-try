"""화성 산업안전 문화공간 공모 — 정량평가 실적 후보마다 증빙서류 넣을 폴더 만들기 (2026-12-16 사용자 요청).

    py scripts/hs_make_track_folders.py            # 바탕화면 '화성안전사업_유사공고_실적' 아래
    py scripts/hs_make_track_folders.py --to 폴더

이미 있는 폴더·파일은 건드리지 않음(없는 폴더만 만듦).
"""

from __future__ import annotations

import argparse
from pathlib import Path

DEFAULT = Path.home() / "Desktop" / "화성안전사업_유사공고_실적"
FOLDERS = [
    "01_화진포 해양박물관 패류동 리모델링 기본 및 실시설계용역",
    "02_영해장터거리 근대역사문화공간 가로경관조성용역",
    "03_북평면 농촌중심지활성화사업 근대문화거리 조성 용역",
    "04_의성키움센터 어린이 놀이공간 조형물 디자인 제작·설치 용역",
    "05_세월호 선체처리계획 이행사업 기본계획 수립",
    "06_온천천종합활성화용역(장기계약2차)",
]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--to", type=Path, default=DEFAULT)
    a = ap.parse_args(argv)
    try:
        import sys
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    for name in FOLDERS:
        d = a.to / name
        made = not d.exists()
        d.mkdir(parents=True, exist_ok=True)
        print(("만듦: " if made else "이미 있음: ") + str(d))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
