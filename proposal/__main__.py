"""제안서 자동화 파이프라인 실행.

  py -m proposal R26BK01234567                 나라장터에서 공고·첨부를 받아 5단계 모두
  py -m proposal --files "첨부 폴더"           이미 받은 첨부(PDF·HWP·HWPX)로
  py -m proposal R26BK01234567 --from 3        3단계부터 다시(앞 단계 결과는 그대로)
  py -m proposal R26BK01234567 --only 5        5단계만 다시(PPT 다시 만들기)
작업 폴더: output/proposal/<공고번호 또는 폴더 이름>/ (--out으로 바꿈) — 단계마다 stageN_*.json, 마지막에 제안서_초안.pptx.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from . import hub, sources
from .model import Workspace

ROOT = Path(__file__).resolve().parent.parent


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser(prog="python -m proposal", description="디자인 제안서 자동화 파이프라인(5단계)")
    ap.add_argument("notice", nargs="?", help="나라장터 공고번호")
    ap.add_argument("--files", help="이미 받은 첨부 폴더")
    ap.add_argument("--out", help="작업 폴더(기본 output/proposal/<이름>)")
    ap.add_argument("--from", dest="start", type=int, default=1, help="이 단계부터 다시 돌림")
    ap.add_argument("--only", type=int, help="이 단계만 다시 돌림")
    args = ap.parse_args(argv)
    if not args.notice and not args.files:
        ap.print_help()
        return 2
    name = args.notice.strip().upper().split("-")[0] if args.notice else Path(args.files).name
    ws = Workspace.open(Path(args.out) if args.out else ROOT / "output" / "proposal" / re.sub(r'[\\/:*?"<>|]', "_", name))
    if not ws.files_dir.is_dir() or not any(ws.files_dir.iterdir()):
        if args.files:
            sources.copy_in(ws, Path(args.files))
        else:
            sources.fetch(ws, args.notice)
    start, stop = (args.only, args.only) if args.only else (args.start, 5)
    res = hub.run(ws, start, stop, force=bool(args.only) or args.start > 1)
    print(f"작업 폴더: {ws.root}")
    deck = res.get("deck") or {}
    if deck.get("file"):
        print(f"PPT: {ws.root / deck['file']} ({deck.get('slides')}쪽)")
    return 0 if all(r.get("status") != "실패" for r in res.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
