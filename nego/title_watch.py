"""임시 공고 감시 — 공고명에 감시 낱말이 든 새 공고가 수집에 잡히면 텔레그램으로 알린다 (2026-12-18 사용자 요청).

계기: '도심 돌리네 달빛길 조성사업'이 통신·전기는 올라왔고 나머지 공고가 언제 올라올지 몰라서.
키워드·예산·자격 같은 수집 필터와 상관없이 **나라장터에서 받은 전체 공고**(본공고·사전규격·다른 사이트)의 공고명만 본다.
공고번호마다 한 번만 알림(정정공고 차수가 바뀌어도 다시 안 보냄).
**임시 기능 — 새 공고를 찾아 알리면 스스로 꺼진다**(기록 파일에 `finished`, 같은 수집에서 함께 잡힌 공고는 한꺼번에 알림). 못 찾아도 `EXPIRES`가 지나면 꺼진다.
다시 켜려면 `data/title_watch.json`을 지울 것. 다 쓴 뒤엔 이 파일·`webapp/collect.py`의 호출·시험째 지울 것.
설정은 환경변수로도 바꿀 수 있다: `TITLE_WATCH`(쉼표로 여러 낱말, 빈 값이면 끔), `TITLE_WATCH_CHAT`(알림 보낼 방 환경변수 이름).
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import date
from pathlib import Path
from typing import Iterable

log = logging.getLogger(__name__)

# 감시할 공고명 낱말(띄어쓰기 무시)
WATCHES = ("돌리네달빛길",)
# 이미 올라와 있는 공고 — 알리지 않는다 (도심 돌리네 달빛길 조성사업 통신·전기, 12/11 게시)
KNOWN = ("R26BK01899394", "R26BK01899366")
STATE_FILE = "title_watch.json"
# 못 찾아도 이 날짜(포함)가 지나면 감시를 멈춘다
EXPIRES = "2027-01-31"


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def watches() -> tuple[str, ...]:
    raw = os.environ.get("TITLE_WATCH")
    if raw is None:
        return tuple(_squash(w) for w in WATCHES)
    return tuple(_squash(w) for w in raw.split(",") if w.strip())


def _load(path: Path) -> tuple[set[str], bool]:
    """(이미 알린 공고번호, 감시를 끝냈는지)"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set(), False
    if isinstance(data, list):
        return set(data), False
    return set(data.get("sent", [])), bool(data.get("finished"))


def _message(n) -> str:
    agency = n.demand_institution or n.notice_institution or ""
    deadline = n.bid_deadline or n.qualification_deadline or n.opinion_deadline or ""
    lines = [f"[공고 감시] {n.kind} 게시", n.title, f"공고번호 {n.notice_no}-{n.notice_ord}" if n.notice_ord else f"공고번호 {n.notice_no}"]
    if agency:
        lines.append(f"기관 {agency}")
    if deadline:
        lines.append(f"마감 {deadline}")
    if n.detail_url:
        lines.append(n.detail_url)
    elif n.kind == "본공고" and n.notice_no:
        lines.append(f"https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo={n.notice_no}&bidPbancOrd={n.notice_ord or '000'}")
    return "\n".join(lines)


def check(notices: Iterable, data_dir: Path | str = "data", send=None, today: str | None = None) -> list:
    """받은 공고 전체에서 감시 낱말이 든 새 공고를 찾아 알림을 보낸다. 보낸(또는 보내려던) 공고 목록을 돌려준다.
    알림이 실패하면 기록하지 않아 다음 수집 때 다시 시도한다."""
    words = watches()
    if not words:
        return []
    if (today or date.today().isoformat()) > EXPIRES:
        return []
    path = Path(data_dir) / STATE_FILE
    done, finished = _load(path)
    if finished:
        return []
    done |= set(KNOWN)
    found, seen = [], set()
    for n in notices:
        no = n.notice_no
        if not no or no in done or no in seen:
            continue
        if any(w in _squash(n.title) for w in words):
            seen.add(no)
            found.append(n)
    if not found:
        return []
    if send is None:
        from . import telegram

        chat_env = os.environ.get("TITLE_WATCH_CHAT", "TELEGRAM_CHAT_ID")

        def send(text: str):
            return telegram.send_dev_alert(text, chat_env=chat_env)

    sent: list[str] = []
    for n in found:
        try:
            errors = send(_message(n))
        except Exception as err:  # noqa: BLE001 — 알림 실패가 수집을 막으면 안 됨
            log.warning("공고 감시 알림 실패: %s", err)
            continue
        if errors is None:
            log.warning("공고 감시: 텔레그램 설정이 없어 알리지 못함 (%s)", n.notice_no)
            continue
        if errors:
            log.warning("공고 감시 알림 일부 실패: %s", errors)
            continue
        sent.append(n.notice_no)
        log.info("공고 감시: 새 공고 알림 %s %s", n.notice_no, n.title)
    if sent:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = {"sent": sorted(done - set(KNOWN) | set(sent)), "finished": True}
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except OSError as err:
            log.warning("공고 감시 기록 저장 실패: %s", err)
    return found
