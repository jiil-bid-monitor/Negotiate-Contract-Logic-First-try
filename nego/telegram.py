"""수집 결과를 텔레그램 봇으로 발송한다.

"수집 완료" 알림이 아니라 **보고서 형태**로 보낸다 (2026-09 결정 — 카카오 알림톡은 채널 등록·
템플릿 심사·건당 비용이 들어 보류).

GitHub Actions 스케줄(`daily.yml`)이 `python -m nego --telegram`으로 부른다 (2026-10-12 사용자 결정):
매일 09:00 입찰(어제 하루), 매주 월 09:10 협상·규격가격동시입찰·사전규격(지난 7일).

메시지 모양 (2026-10-12 사용자 결정 — 간결형·마감 임박순·HTML 첨부·0건도 발송·이모지 없음, 경고는 "※"):

    입찰 공고 보고 (10/11 게시분)
    후보 3건

    1. [입찰] ○○체험관 전시물 제작설치          ← 누르면 나라장터 공고
       3.2억 · 🔴 D-5 · 자격 충족
    2. [입찰] △△박물관 전시시설 공사
       8.5억 · D-16 · 자격 미달(공동수급 가능)

  - 마감 10일 이내(D-0~D-10)는 굵은 "🔴 D-N" — 텔레그램은 글자 색을 못 바꿔서 빨간 점으로(사용자 결정, 이모지는 이것만 예외).
  - 자격 미달이면 바로 옆 괄호에 공동수급 가능/불허/정보 없음 — 미달이어도 공동수급으로 참가할 수 있는지 바로 보이게.

  - 지역·공동수급·확인 필요 요건 등 자세한 건 첨부 HTML 리포트(전체 표)에서 본다.
  - 사전규격이 있으면 "── 본공고 N건 ──" / "── 사전규격 N건 ──" 구역으로 나눈다(번호는 이어서).
    본공고는 늘 공고명 앞에 [협상]·[규격가격]·[입찰](모르면 [유형 미상]), 사전규격은 구역 제목으로 갈음하고
    자격 미확인이면 "(면허제한 정보 없음)"을 붙인다(2026-10-21 사용자 요청 — 예전엔 유형이 섞일 때만 표시).
  - 관심 공고 / 세부품명 공고(키워드 없이 보유 품목으로 수집) 두 구역으로 나눈다(2026-10-19 통합 결정 12번).
    세부품명 공고 줄 끝엔 걸린 품목을 적는다. 정정공고(이미 보낸 공고의 차수가 오름)는 [정정]을 붙인다(결정 14번).
  - 마감 지난 공고는 수집 단계에서 이미 빠진다(결정 4번) — "마감 지난 N건 제외" 문구는 없앴다.
  - 메시지 한 건은 4096자까지라 넘치면 공고 단위로 나눠 보낸다.
  - 후보가 0건이어도 "새 공고 없음"을 보낸다 — 받는 사람이 "시스템이 돌았는지"를 알 수 있게.

설정 (환경변수):
  TELEGRAM_BOT_TOKEN    @BotFather가 발급한 봇 토큰
  TELEGRAM_CHAT_ID      받을 대화방 ID. 여러 곳이면 쉼표로 구분 (개인 대화, 단체방 모두 가능)
  TELEGRAM_DEV_CHAT_ID  개발자 알림 방(선택) — 수집 실패(재시도 소진)·재시도 후 회복을 여기로만 보낸다.
                        담당자 방에는 실패 알림을 보내지 않는다 (2026-10-12 사용자 결정)

개발자 알림은 워크플로가 `python -m nego.telegram dev-alert "본문"`으로 보낸다.

발송 실패는 수집 결과(리포트/Supabase 저장)에 영향을 주지 않는다. 호출 쪽에서 오류를
로그로 남긴다 — 실패로 Run을 끝내면 워크플로의 자동 재시도가 수집부터 다시 돌려,
이미 받은 대화방에 같은 보고서가 한 번 더 가기 때문이다.
"""

from __future__ import annotations

import html
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

from .nodash import no_dash

log = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org"
# 텔레그램 한도는 4096자. 태그·이모지 여유를 두고 자른다.
MESSAGE_LIMIT = 3800
MAX_ATTEMPTS = 3

# 이 날수 이하로 남은 공고는 "🔴 D-N"을 굵게 (2026-10-12 사용자 요청: "10일 이내 마감은 붉게")
URGENT_DAYS = 10

# 주간 보고에서 공고명 앞에 붙이는 유형 표시
_KIND_TAG = {"협상": "협상", "규격가격동시입찰": "규격가격", "입찰": "입찰", "수의계약": "수의", "사전규격": "사전규격"}


@dataclass
class TelegramConfig:
    token: str
    chat_ids: list[str] = field(default_factory=list)
    # 보내는 도중 알게 된 대화방 ID 변경 {예전 ID: 새 ID} — 일반 그룹이 슈퍼그룹으로 바뀌면 텔레그램이 ID를 바꾼다.
    # 새 ID로 다시 보내고, 호출 쪽에서 "Secrets를 새 ID로 바꾸라"는 안내를 남긴다(2026-10-12 실제로 겪음).
    migrated: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_env(cls, chat_env: str = "TELEGRAM_CHAT_ID") -> "TelegramConfig | None":
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chats = [c.strip() for c in os.environ.get(chat_env, "").split(",") if c.strip()]
        if not token or not chats:
            return None
        return cls(token=token, chat_ids=chats)


@dataclass
class Row:
    """메시지 한 줄에 쓰는 칸만 뽑은 공고."""

    title: str
    detail_url: str | None
    kind: str | None  # 협상 / 규격가격동시입찰 / 입찰 / 사전규격
    budget: float | None
    days_left: int | None
    qualification: str  # 자격 충족 / 자격 미달(공동수급 가능|불허|정보 없음) / 자격 미확인
    linked: str | None = None  # 규격서가 다른 조달시스템에 있으면 그 이름 (국방전자조달)
    section: str = "관심"  # 관심 / 세부품명
    products: list[str] = field(default_factory=list)  # 세부품명 공고에서 걸린 보유 품목
    budget_kind: str | None = None  # 추정가격 / 배정예산 / None
    corrected: bool = False  # 이미 보낸 공고의 정정공고(차수 오름)
    notes: list[str] = field(default_factory=list)  # "해외 의심", "지역 제한 의심"
    notice_no: str = ""  # 줄 끝에 눌러 복사되는 공고번호 — /notice에 붙여 넣기 쉽게(2026-11-09 사용자 요청)

    @classmethod
    def from_candidate(cls, c: Any) -> "Row":
        q = c.qualification
        # 요건이 하나라도 빠지면 미달 — 예전엔 `passes`(빠진 요건 1개까지 허용)라 1개가 빠져도 "자격 충족"이었다(2026-10-19 수정)
        qual = "자격 미확인" if not q.checked else ("자격 충족" if not getattr(q, "missing_count", 0) and q.passes else "자격 미달")
        if qual == "자격 미확인" and c.notice.kind == "사전규격":
            # 사전규격은 나라장터 면허제한 정보가 없어 첨부 규격서로만 판정 — 왜 미확인인지 적는다(2026-10-21 사용자 요청)
            qual += "(면허제한 정보 없음)"
        if qual == "자격 미달":
            j = c.joint
            joint = "공동수급 정보 없음" if j.raw_value is None else ("공동수급 가능" if j.allowed else "공동수급 불허")
            qual += f"({joint})"
        kind = "사전규격" if c.notice.kind == "사전규격" else c.category
        linked = c.notice.linked_system
        sr = getattr(c, "screen_result", None)
        notes = []
        if getattr(c, "mongolia", None):
            notes.append("몽골 공고 유력")
        elif getattr(sr, "overseas_suspect", None) or getattr(c, "overseas_attachment", None):
            notes.append("해외 의심")
        if getattr(c, "region_suspect", None):
            notes.append("지역 제한 의심")
        if getattr(sr, "local_match", None):  # 키워드 없이 정선 기관 입찰 공고로 수집(2026-11-23)
            notes.append(f"{getattr(sr, 'local_place', None) or '정선'} 사업")
        if getattr(sr, "license_match", None):  # 키워드 없이 지일 공사 면허로 수집(2026-11-12)
            notes.append("보유 면허(" + ", ".join(re.sub(r"\s*[/(]\s*\d{4,}\)?\s*$", "", n) for n in sr.license_match[:2]) + ")")
        return cls(c.notice.title or "", c.notice.detail_url, kind, c.notice.budget, c.days_left, qual,
                   linked["name"] if linked else None,
                   section=getattr(sr, "section", None) or "관심",
                   products=list(getattr(sr, "matched_product_codes", []) or []),
                   budget_kind=getattr(c.notice, "budget_kind", None),
                   corrected=bool(getattr(c, "corrected", False)),
                   notes=notes,
                   notice_no=getattr(c.notice, "notice_no", "") or "")


def _short_money(value: float | None, kind: str | None = None) -> str:
    """핸드폰 한 줄에 들어가게 줄인다: 320,000,000 → 3.2억, 45,000,000 → 4,500만원.
    배정예산(부가세 포함)이면 "(배정)"을 붙인다 — 추정가격이 기본(2026-10-19 통합 결정 2번)."""
    if not value:
        return "금액 모름"
    text = f"{value / 100_000_000:.1f}억" if value >= 100_000_000 else f"{value / 10_000:,.0f}만원"
    return f"{text}(배정)" if kind == "배정예산" else text


def _md(dt: datetime) -> str:
    return f"{dt.month}/{dt.day}"


def report_title(categories: list[str] | None, prespec: bool, begin: datetime | None, end: datetime | None) -> str:
    """"입찰 공고 보고 (10/11 게시분)" / "협상·규격가격동시입찰·사전규격 공고 보고 (10/5~10/11 게시분)"."""
    kinds = list(categories or ["전체 유형"])
    if prespec:
        kinds.append("사전규격")
    from .config import company_tag

    title = f"{company_tag()}{'·'.join(kinds)} 공고 보고"
    if begin and end:
        span = _md(begin) if begin.date() == end.date() else f"{_md(begin)}~{_md(end)}"
        title += f" ({span} 게시분)"
    return title


def _line(index: int, row: Row, tagged: bool) -> str:
    esc = html.escape
    title = esc(row.title)
    if row.detail_url:
        title = f'<a href="{esc(row.detail_url, quote=True)}">{title}</a>'
    if row.corrected:
        title = f"[정정] {title}"
    if tagged:
        title = f"[{esc(_KIND_TAG.get(row.kind, row.kind) if row.kind else '유형 미상')}] {title}"
    if row.days_left is None:
        days = "마감 미상"
    elif row.days_left <= URGENT_DAYS:
        days = f"<b>🔴 D-{row.days_left}</b>"
    else:
        days = f"D-{row.days_left}"
    line = f"{index}. {title}\n   {esc(_short_money(row.budget, row.budget_kind))} · {days} · {row.qualification}"
    # 덧붙임(국방전자조달·보유 면허·지역 제한 의심·품목)은 셋째 줄로 — 한 줄에 다 붙이면 휴대폰에서 낱말 가운데서 꺾였음(11/24 사용자)
    extra = ([f"{esc(row.linked)}에서 확인"] if row.linked else []) + [esc(n) for n in row.notes]
    if row.section == "세부품명" and row.products:
        extra.append(f"품목: {esc(', '.join(row.products))}")
    if row.notice_no:
        code = f"<code>{esc(row.notice_no)}</code>"
        if extra:
            extra.append(code)
        else:
            line += f" · {code}"
    if extra:
        line += "\n   " + " · ".join(extra)
    return line


def build_messages(rows: list[Row], title: str, warnings: list[str] | None = None,
                   footer: str | None = None) -> list[str]:
    """마감 임박순으로 나열하고 메시지 한도에 맞춰 나눈다(공고 하나가 두 메시지로 갈라지지 않게)."""
    esc = html.escape
    # 마감 지난 공고는 수집에서 이미 빠지지만(drop_expired) 혹시 남아 있으면 조용히 뺀다
    open_rows = [r for r in rows if r.days_left is None or r.days_left >= 0]
    open_rows.sort(key=lambda r: 9999 if r.days_left is None else r.days_left)  # 같은 날이면 들어온 순서 유지

    header = [f"<b>{esc(title)}</b>"]
    header += [f"※ {esc(w)}" for w in warnings or []]
    if not open_rows:
        header.append("조건에 맞는 새 공고가 없습니다.")
        return ["\n".join(header)]
    interest = [r for r in open_rows if r.section != "세부품명"]
    product_only = [r for r in open_rows if r.section == "세부품명"]
    main = [r for r in open_rows if r.kind != "사전규격"]
    prespec = [r for r in open_rows if r.kind == "사전규격"]
    summary = f"후보 <b>{len(open_rows)}건</b>"
    if product_only:
        summary += f" (관심 공고 {len(interest)} · 세부품명 공고 {len(product_only)})"
    elif main and prespec:
        summary += f" (본공고 {len(main)} · 사전규격 {len(prespec)})"
    header.append(summary)

    blocks: list[str] = []
    index = 1
    # 관심 공고 / 세부품명 공고 구역 — 세부품명 공고가 있을 때만 구역 제목을 단다(관심 공고뿐이면 예전 모양 그대로)
    for section_title, section_rows in (("■ 관심 공고", interest), ("■ 세부품명 공고 (키워드 없이 보유 품목으로 수집)", product_only)):
        if not section_rows:
            continue
        sec_main = [r for r in section_rows if r.kind != "사전규격"]
        sec_prespec = [r for r in section_rows if r.kind == "사전규격"]
        # 사전규격만 있는 구역도 제목을 달아 본공고와 헷갈리지 않게 한다
        both = bool(sec_prespec)
        first_block = len(blocks)
        # 본공고·사전규격을 나눠서 보여준다(2026-10-12 사용자 요청) — 둘 다 있을 때만 구역 제목을 단다.
        # 번호는 구역을 넘어 이어서 매긴다(대화에서 "3번 공고"라고 부를 때 헷갈리지 않게).
        for sub, rows_in in (("본공고", sec_main), ("사전규격", sec_prespec)):
            if not rows_in:
                continue
            # 본공고는 늘 [협상]·[입찰]·[규격가격](유형을 모르면 [유형 미상]) — 예전엔 섞일 때만이라 메시지마다
            # 있다 없다 해서 헷갈렸음(2026-10-21 사용자 요청). 사전규격 구역은 제목이 이미 말해 줌
            tagged = sub == "본공고"
            lines = [_line(index + i, r, tagged) for i, r in enumerate(rows_in)]
            index += len(rows_in)
            if both:  # 구역 제목이 첫 공고와 같은 메시지에 붙어 가게 한 블록으로
                lines[0] = f"<b>── {sub} {len(rows_in)}건 ──</b>\n\n{lines[0]}"
            blocks += lines
        if product_only:
            blocks[first_block] = f"<b>{esc(section_title)} {len(section_rows)}건</b>\n\n{blocks[first_block]}"
    if footer:
        blocks.append(esc(footer))
    # 사내 웹앱 판단 기록 탭으로 — 주소(접속 토큰 포함)는 Secret TELEGRAM_JUDGE_URL (2026-11-09 사용자 요청)
    judge_url = os.environ.get("TELEGRAM_JUDGE_URL", "").strip()
    if judge_url and rows:
        blocks.append(f'<a href="{esc(judge_url, quote=True)}">판단하러 가기 →</a> (사내망에서)')

    messages: list[str] = []
    current = "\n".join(header)
    for block in blocks:
        if len(current) + 2 + len(block) > MESSAGE_LIMIT:
            messages.append(current)
            current = block
        else:
            current = f"{current}\n\n{block}"
    messages.append(current)
    return messages


def stats_warnings(stats: Any) -> list[str]:
    """`RunStats` → 메시지 머리에 붙일 경고."""
    out = []
    if getattr(stats, "failed_operations", None):
        out.append(f"조회 실패: {', '.join(stats.failed_operations)}")
    if getattr(stats, "license_error", None):
        out.append("면허제한정보 조회 실패 — 자격 판정 미적용")
    if getattr(stats, "prespec_error", None):
        out.append("사전규격 조회 실패 — 본공고만")
    for site in (getattr(stats, "external_errors", None) or {}):
        out.append(f"{site} 공고 확인 필요 — 이번 보고엔 빠졌을 수 있음")
    return out


class TelegramError(Exception):
    pass


class ChatMigrated(TelegramError):
    """일반 그룹이 슈퍼그룹으로 바뀌어 대화방 ID가 바뀜 — 오류 응답이 새 ID(migrate_to_chat_id)를 알려준다."""

    def __init__(self, new_chat_id: str):
        super().__init__(f"대화방이 슈퍼그룹으로 바뀜 → 새 ID {new_chat_id}")
        self.new_chat_id = new_chat_id


def _call(session: requests.Session, config: TelegramConfig, method: str, **kwargs: Any) -> None:
    """429(retry_after)·5xx·연결 오류는 몇 번 다시 시도한다. 오류 메시지에서 토큰은 가린다."""
    url = f"{API_BASE}/bot{config.token}/{method}"
    last_error = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            res = session.post(url, timeout=60, **kwargs)
        except requests.RequestException as err:
            last_error = f"연결 실패: {err}"
        else:
            if res.status_code == 200:
                return
            try:
                body = res.json()
            except ValueError:
                body = {}
            last_error = f"HTTP {res.status_code}: {body.get('description') or res.text[:200]}"
            new_id = (body.get("parameters") or {}).get("migrate_to_chat_id")
            if new_id:
                raise ChatMigrated(str(new_id))
            if res.status_code == 429:
                wait = (body.get("parameters") or {}).get("retry_after", 5)
                time.sleep(min(float(wait), 60))
                continue
            if res.status_code < 500:
                break  # 토큰/대화방 ID 오류 같은 건 다시 해도 같다
        if attempt < MAX_ATTEMPTS:
            time.sleep(2 * attempt)
    raise TelegramError(f"{method} 실패: {last_error.replace(config.token, '***')}")


def send_messages(
    config: TelegramConfig,
    messages: list[str],
    document: Path | None = None,
    session: requests.Session | None = None,
) -> list[str]:
    """대화방마다 메시지(와 첨부 파일)를 보낸다. 실패한 대화방의 오류 목록을 돌려준다
    (빈 목록이면 전부 성공)."""
    session = session or requests.Session()
    errors: list[str] = []

    def send_to(chat_id: str) -> None:
        for text in messages:
            _call(
                session,
                config,
                "sendMessage",
                data={
                    "chat_id": chat_id,
                    "text": no_dash(text),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": "true",
                },
            )
        if document is not None and document.exists():
            with document.open("rb") as handle:
                _call(
                    session,
                    config,
                    "sendDocument",
                    data={"chat_id": chat_id},
                    files={"document": (document.name, handle, "text/html")},
                )

    for chat_id in config.chat_ids:
        try:
            try:
                send_to(chat_id)
            except ChatMigrated as moved:
                # 첫 메시지에서 바로 걸리므로 중복 발송 없이 새 ID로 처음부터 보낸다
                config.migrated[chat_id] = moved.new_chat_id
                send_to(moved.new_chat_id)
        except TelegramError as err:
            errors.append(f"[{chat_id}] {err}")
    return errors


def migration_notes(config: TelegramConfig, secret_name: str) -> list[str]:
    """대화방 ID가 바뀐 곳마다 "Secrets를 바꾸라"는 안내 문구. (예전 ID는 Actions 로그에서 ***로 가려지니 새 ID만 적는다)"""
    return [f"대화방이 슈퍼그룹으로 바뀌어 ID가 바뀌었습니다 — 새 ID {new}로 보냈습니다. "
            f"GitHub Secrets {secret_name}의 예전 ID를 {new}로 바꿔 주세요." for new in config.migrated.values()]


def send_report(
    config: TelegramConfig,
    candidates: list[Any],
    stats: Any,
    html_path: Path | None = None,
    session: requests.Session | None = None,
) -> list[str]:
    """후보 목록 + (후보가 있으면) HTML 리포트 파일."""
    rows = [Row.from_candidate(c) for c in candidates]
    title = report_title(stats.categories, bool(getattr(stats, "prespec_requested", False)),
                         stats.period_begin, stats.period_end)
    has_open = any(r.days_left is None or r.days_left >= 0 for r in rows)
    messages = build_messages(rows, title, stats_warnings(stats),
                              footer="지역·공동수급·확인 필요 요건 등 자세한 내용은 첨부 HTML 리포트" if has_open else None)
    return send_messages(config, messages, html_path if has_open else None, session)


def send_dev_alert(text: str, session: requests.Session | None = None, chat_env: str = "TELEGRAM_DEV_CHAT_ID") -> list[str] | None:
    """개발자 알림 방(TELEGRAM_DEV_CHAT_ID)에 글자 그대로 보낸다. 설정이 없으면 None(보내지 않음).
    chat_env="TELEGRAM_CHAT_ID"면 담당자 방으로(1억 미만 아침 안내)."""
    config = TelegramConfig.from_env(chat_env)
    if config is None:
        return None
    from .http_client import mask_service_key

    body = html.escape(mask_service_key(text))[:MESSAGE_LIMIT]
    errors = send_messages(config, [body], session=session)
    for note in migration_notes(config, chat_env):
        print(f"::warning::{note}")
    return errors


def main(argv: list[str] | None = None) -> int:
    """`python -m nego.telegram dev-alert "본문"` — 워크플로의 실패·회복 알림용.
    알림이 실패해도 0으로 끝낸다(알림 때문에 워크플로 결과가 바뀌지 않게)."""
    import sys

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] != "dev-alert":
        print('사용법: python -m nego.telegram dev-alert "본문"', file=sys.stderr)
        return 2
    errors = send_dev_alert(args[1])
    if errors is None:
        print("TELEGRAM_DEV_CHAT_ID 없음 → 개발자 알림 건너뜀")
    elif errors:
        for err in errors:
            print(f"::warning::개발자 알림 실패 {err}")
    else:
        print("개발자 알림 발송")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
