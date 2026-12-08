"""예산안 매일 자동 수집 — 시·군·구 홈페이지 → 교육청·중앙부처 홈페이지 → CLIK 의안 첨부 → 열린재정 중앙부처 목록을 차례로 돌려 예산안 폴더에 넣음(2026-12-04 사용자 결정:
매일 오전 9시 30분, 알림 없음, 수집만 — 사업 후보 뽑기는 안 함).

서버 PC에서:  py scripts/budget_daily.py --to "C:\\Users\\HJE\\Desktop\\99_영업자료\\1.예산서\\2027년도 예산안"
매일 실행 등록은 scripts/windows/setup_budget_daily.ps1. 받은 파일은 건너뛰므로 새로 올라온 예산안만 더해짐.
기록: '{to}/_수집 작업/_매일수집_기록.txt'(날마다 새로 들어오거나 바뀐 예산안 파일, 단계별 끝 줄) · 단계별 전체 출력 '_매일수집_출력.txt'(마지막 날만).
작업 폴더: 시·군·구 '{to}/_수집 작업', 교육청·부처 '{to}/_수집 작업/교육청·부처'(결과 표가 서로 덮지 않게), CLIK '{to}/_수집 작업/CLIK'.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = ("시군구청", "교육청", "중앙부처")
STEP_TIMEOUT = 4 * 3600
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # 단계마다 콘솔 창이 뜨지 않게


def snapshot(to: Path) -> dict[str, tuple[int, int]]:
    out = {}
    for name in FOLDERS:
        base = to / name
        if base.is_dir():
            for f in base.rglob("*"):
                if f.is_file():
                    st = f.stat()
                    out[str(f.relative_to(to))] = (st.st_size, int(st.st_mtime))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--to", required=True, help="예산안 폴더(안에 시군구청·교육청·중앙부처)")
    ap.add_argument("--year", default="")
    ap.add_argument("--no-pull", action="store_true", help="시작 전 최신 코드 받기(git pull) 안 함")
    a = ap.parse_args(argv)
    to = Path(a.to)
    work = to / "_수집 작업"
    work.mkdir(parents=True, exist_ok=True)
    # 어느 해 예산안을 모을지 — 9월부터는 다음 해(예산안), 1~8월은 올해(12월 말~1월에 올라오는 확정예산). 도구들 기본값은 늘 다음 해라 여기서 정함
    today = datetime.now()
    y = a.year or str(today.year + 1 if today.month >= 9 else today.year)
    year = ["--year", y]
    log, full = work / "_매일수집_기록.txt", work / "_매일수집_출력.txt"
    if not a.no_pull:  # main이면 최신 코드로(실패해도 지금 코드로 계속)
        subprocess.run(["git", "pull", "--ff-only"], cwd=ROOT, capture_output=True, creationflags=NO_WINDOW)
    steps = [
        ("시·군·구 홈페이지", ["scripts/budget_crawl.py", "--to", str(to), *year]),
        ("교육청·중앙부처 홈페이지", ["scripts/budget_crawl.py", str(work / "교육청·부처"), "--to", str(to),
                                  "--boards", "config/budget_boards_agency.csv", *year]),
        ("CLIK 의안 첨부", ["scripts/clik_budget_bills.py", "--into", str(to), *year, "--from", f"{int(y) - 1}1001"]),
        # 열린재정 중앙부처 세부사업 목록(정부안·국회확정 금액) — 목록 엑셀만, 사업설명자료(--docs)는 오래 걸려 손으로(12/04 사용자)
        ("열린재정 중앙부처 목록", ["scripts/openfiscal_budget.py", "--to", str(to), *year]),
    ]
    before = snapshot(to)
    started = datetime.now()
    lines = []
    with open(full, "w", encoding="utf-8") as fh:
        for name, cmd in steps:
            t0 = time.time()
            fh.write(f"\n===== {name} =====\n")
            fh.flush()
            try:
                p = subprocess.run([sys.executable, "-u", *cmd], cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT,
                                   timeout=STEP_TIMEOUT, creationflags=NO_WINDOW, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                tail = f"끝(코드 {p.returncode})"
            except subprocess.TimeoutExpired:
                tail = f"{STEP_TIMEOUT // 3600}시간 넘어 멈춤"
            except OSError as e:
                tail = f"실행 못 함: {e}"
            lines.append(f"  {name}: {tail}, {(time.time() - t0) / 60:.0f}분")
    after = snapshot(to)
    new = sorted(k for k in after if k not in before)
    changed = sorted(k for k in after if k in before and after[k] != before[k])
    head = f"■ {started:%Y-%m-%d %H:%M} — 새 파일 {len(new)}개 · 바뀐 파일 {len(changed)}개"
    body = [head, *lines] + [f"  새: {k}" for k in new] + [f"  바뀜: {k}" for k in changed]
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("\n".join(body) + "\n\n")
    print("\n".join(body))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
