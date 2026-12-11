"""매일 오전 자동 수집(2026-12-11 사용자 요청) — 서버 PC 웹앱이 하루 한 번 '나라장터에서 불러오기'를 스스로 한다.

정한 시각(`AUTO_COLLECT_HOUR`, 기본 7시)이 지나면 그날 아직 안 했을 때 최근 N일(`AUTO_COLLECT_DAYS`, 기본 14 — 1·3·7·14·30 중)을
화면의 불러오기와 같은 조건(첨부 자격판정·사전규격 포함)으로 수집한다. 회사(지일·그리다)마다 차례로 — 한 번에 하나.
그 시각에 PC가 꺼져 있었으면 켜진 뒤 바로 한다. 누가 수집 중이면 끝난 뒤 다시 본다.
어디서 돌지는 `.env` `AUTO_COLLECT` — 서버 PC는 기본 켬, 보기 전용(NAS)은 기본 끔이라 NAS에서 돌리려면 `AUTO_COLLECT=1`
(그때 서버 PC는 `AUTO_COLLECT=0` — 두 곳이 모두 수집하면 결과가 서로 덮어씀, 2026-12-11 사용자 결정: NAS에서 수집).
기록: data/auto_collect.json {"회사 id": "YYYY-MM-DD"} — 그날 수집을 시작한 회사.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

CHECK_EVERY = 60  # 초
DEFAULT_DAYS = 14


def settings() -> tuple[int, int]:
    def num(name: str, default: int, lo: int, hi: int) -> int:
        try:
            v = int(os.environ.get(name, "").strip() or default)
        except ValueError:
            return default
        return v if lo <= v <= hi else default
    from .collect import PERIODS
    days = num("AUTO_COLLECT_DAYS", DEFAULT_DAYS, 1, 30)
    return num("AUTO_COLLECT_HOUR", 7, 0, 23), days if days in PERIODS else DEFAULT_DAYS


def enabled(viewer: bool) -> bool:
    """`AUTO_COLLECT`가 있으면 그 값(0 = 끔), 없으면 서버 PC만 켬."""
    raw = os.environ.get("AUTO_COLLECT", "").strip()
    return raw != "0" if raw else not viewer


class AutoCollect:
    def __init__(self, companies: Callable[[], list[Any]], busy: Callable[[], bool], state_path: Path,
                 hour: int = 7, days: int = DEFAULT_DAYS, now: Callable[[], datetime] = datetime.now) -> None:
        self.companies = companies
        self.busy = busy
        self.state_path = state_path
        self.hour = hour
        self.days = days
        self.now = now

    def _load(self) -> dict[str, str]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, state: dict[str, str]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.state_path)

    def tick(self) -> str | None:
        """지금 할 일이 있으면 한 회사 수집을 시작하고 그 회사 id를 돌려준다."""
        now = self.now()
        if now.hour < self.hour or self.busy():
            return None
        today = now.strftime("%Y-%m-%d")
        state = self._load()
        for co in self.companies():
            if state.get(co.id) == today:
                continue
            try:
                co.collector.start(days=self.days, attachments=True, ai=False, categories=None, prespec=True)
            except Exception as exc:  # 다른 회사 수집 중 등 — 다음 확인 때 다시
                log.info("자동 수집 미룸 (%s): %s", co.id, exc)
                return None
            state[co.id] = today
            self._save(state)
            log.info("자동 수집 시작: %s · 최근 %d일", co.name or co.id, self.days)
            return co.id
        return None

    def _loop(self) -> None:
        time.sleep(30)  # 켜진 직후는 다른 준비가 끝나게
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("자동 수집 확인 실패")
            time.sleep(CHECK_EVERY)

    def start(self) -> None:
        threading.Thread(target=self._loop, name="auto-collect", daemon=True).start()
