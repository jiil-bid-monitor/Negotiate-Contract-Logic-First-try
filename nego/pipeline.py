"""수집 → 수집 범위(공고 유형) → 스크리닝 → 자격 게이트 → 후보 산출.

이 파이프라인 자체는 API 응답만으로 끝난다. 첨부파일 다운로드·텍스트 추출은
`attachments.py`가 별도로 맡고, `cli.py`의 `--fetch-attachment-text` 옵션을 줬을 때만
후보에 대해 추가로 실행된다 (기본 파이프라인에는 영향 없음).
"""

from __future__ import annotations

import copy
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import fields as F
from . import qualify, region, scope, screen
from .config import AppConfig
from .http_client import ApiError, DataGoKrClient
from .models import Notice, notice_from_raw, prespec_from_raw

log = logging.getLogger(__name__)


@dataclass
class Candidate:
    """수집 범위(수의계약 제외 경쟁입찰)에 든 공고 1건.

    후보로 살아남은 것과 걸러진 것을 **같은 자료구조로** 담는다.
    걸러진 공고도 마감·공동수급·자격 같은 파생값을 그대로 갖게 하려는 것이다.
    (예전에는 걸러진 공고를 별도 경로로 저장해서 파생 컬럼이 전부 비어 있었다)
    """

    notice: Notice
    screen_result: screen.ScreenResult
    qualification: qualify.QualificationResult
    joint: qualify.JointSupply
    schedule: screen.Schedule
    regions: list[str] = field(default_factory=list)
    days_left: int | None = None
    is_re_notice: bool = False
    variant: str | None = None
    # 공고 유형: 협상 / 규격가격동시입찰 / 입찰 (`scope.bid_category`)
    category: str | None = None
    is_candidate: bool = True
    excluded_reason: str | None = None
    # `--fetch-attachment-text`로 뽑은 첨부파일 원문(파일별로 이어붙임). LLM 유사도
    # 판정(`llm_similarity.py`)에 과업내용 근거로 넘긴다. 첨부를 안 뽑았으면 빈 문자열.
    attachment_text: str = ""
    # 그중 과업 문서(과업지시서·제안요청서·시방서·공내역서·연결 사전규격 첨부)의 글만 — 싱크로율·과업 근거
    task_text: str = ""
    # 첨부 공고문의 개최·사업 장소가 해외일 때 그 장소("독일 뒤셀도르프") — 표시만(2026-10-16 통합 결정 8번)
    overseas_attachment: str | None = None
    # 싱크로율(`sync.PastIndex.score` 결과) — 화면·메일에만 표시, 판정엔 안 씀(2026-10-19 통합 결정 16번)
    sync: dict | None = None
    # 키워드·세부품명 하나만 안 맞아 빠진 공고 — 보유 면허·지역·마감은 통과(제외 탭 '세부품명 미달', 2026-10-20 팀원 레포 이식)
    only_keyword_miss: bool = False
    # 매일 입찰 보고에서 이미 보낸 공고의 정정공고(차수가 오름) — 보고에 [정정] (`sent_state.select_new`)
    corrected: bool = False
    # `--llm-similarity`를 줬을 때만 채워진다 (`llm_similarity.LlmJudgement`).
    llm_similarity: object | None = None
    # 지역 제한(업체 소재지) 판정 — 나라장터 참가가능지역 API 기준. "미달"이면 `drop_region_unmet`이 제외로 옮긴다(2026-10-14)
    region_check: region.RegionCheck = field(default_factory=region.RegionCheck)
    # 첨부 공고문에서 찾은 소재지 요건 — 제외에 쓰지 않고 "지역 제한 의심"으로 표시만(2026-10-19 통합 결정 7번)
    region_text: region.RegionCheck | None = None

    @property
    def mongolia(self) -> str | None:
        """"몽골 공고 유력" 근거 — 공고명의 몽골·몽골 지명, 없으면 첨부 개최·사업 장소의 몽골(2026-10-19 사용자 요청)."""
        sr = getattr(self, "screen_result", None)
        if sr is not None and sr.mongolia:
            return sr.mongolia
        if self.overseas_attachment and screen.mongolia_word(self.overseas_attachment):
            return f"첨부 장소: {self.overseas_attachment}"
        return None

    @property
    def region_suspect(self) -> str | None:
        """첨부 공고문 판정이 미달인데 API로는 미달이 아닐 때 — "지역 제한 의심: 경기" (10/21 사용자 요청: "(첨부)"가 리포트 금액 칸을 침범해 뺌)."""
        text = self.region_text
        if text is None or text.status != "미달" or self.region_check.status == "미달":
            return None
        return f"지역 제한 의심: {'·'.join(text.required)}"
    # 첨부 공고문에서 찾은, 판정하지 않고 "확인 필요"로만 보여줄 요건 — 실적·기술인력·건축사사무소
    # (`text_requirements.flag_requirements`, [{kind, text, date?}])
    text_flags: list = field(default_factory=list)

    @property
    def gate_passed(self) -> bool:
        return self.qualification.passes

    @property
    def sort_key(self) -> tuple:
        """검토 순서. 마감 임박 → 강력추천 → 공고명(같은 순위일 때 순서를 고정하기 위함)."""
        days = self.days_left if self.days_left is not None else 9999
        confidence_rank = 0 if self.screen_result.confidence == "강력추천" else 1
        return (days, confidence_rank, self.notice.title)


@dataclass
class RunStats:
    fetched: int = 0
    failed_operations: list[str] = field(default_factory=list)
    cancelled: int = 0
    private_contract: int = 0  # 수집 범위 안 수의계약 공고 수(2026-11-12부터 수집 — 예전엔 뺀 수)
    license_route: int = 0  # 키워드 없이 지일 공사 면허로 수집한 공고 수(2026-11-12)
    local_route: int = 0  # 키워드 없이 정선 기관 입찰 공고로 수집한 공고 수(2026-11-23)
    designated: int = 0  # 지명경쟁 본공고라 뺀 공고 (2026-11-18 — 사전규격 단계에서만 수집)
    other_category: int = 0  # 이번 실행 유형(--categories) 밖이라 뺀 공고
    old_ordinal: int = 0
    in_scope: int = 0  # 수집 범위(+유형)에 든 공고
    # 이번 실행에서 고른 유형. None이면 전 유형. 리포트 제목/발송 메시지에 쓴다.
    categories: list[str] | None = None
    screened_out: dict[str, int] = field(default_factory=dict)
    screened_in: int = 0
    # 자격 미달인데 후보에 남긴 공고 수 (공동수급 보완 가능성 때문에 제외하지 않음)
    qualification_flagged: int = 0
    candidates: int = 0
    license_error: str | None = None
    region_error: str | None = None
    # 수집 범위에 들었는데 후보에서 빠진 것들. 후보와 같은 Candidate 자료구조를 쓴다
    # (is_candidate=False, excluded_reason에 사유). 저장 단계에서 함께 기록된다.
    rejected: list["Candidate"] = field(default_factory=list)
    # 부가 API가 실제로 몇 건을 돌려줬는지. 0이면 "제한 없음"이 아니라 "정보 없음"이다.
    license_rows: int = 0
    region_rows: int = 0
    # 리포트 헤더의 "조회 기간" 표시용. --from-store처럼 API를 안 부른 실행에서는 None.
    period_begin: datetime | None = None
    period_end: datetime | None = None
    # 사전규격: 수집했는지, 몇 건 받았는지, 실패 사유(실패해도 본공고 결과는 그대로 낸다)
    prespec_requested: bool = False
    prespec_fetched: int = 0
    prespec_error: str | None = None
    # 나라장터 밖 사이트(국방전자조달·한전·수자원공사): 사이트별 받은 건수, 실패·0건 사유(실패해도 나머지는 그대로 낸다)
    external_fetched: dict[str, int] = field(default_factory=dict)
    external_errors: dict[str, str] = field(default_factory=dict)
    # 이번 조회에서 받은 공고번호 전부(범위 밖·취소 포함) — 웹앱이 지난 결과의 공고를 이어 붙일 때 이번에 다시 본 공고는 건너뛴다
    seen_numbers: set[str] = field(default_factory=set)
    # 이번에 받은 본공고가 적은 사전규격 번호(bfSpecRgstNo) → 본공고 번호(범위 밖·제외 포함) — 마감 뒤에도 남는 사전규격을
    # 본공고가 나오면 빼려고(2026-12-23). `external_bids`는 나라장터 밖 본공고의 (붙여 쓴 공고명, 기관, 번호).
    prespec_refs: dict[str, str] = field(default_factory=dict)
    external_bids: list[tuple[str, str, str]] = field(default_factory=list)


def window_begin(now: datetime, lookback_days: int) -> datetime:
    """'최근 N일' 조회의 시작 = 오늘 포함 N일 전 00:00 (예: 11/11 09:37에 7일 → 11/05 00:00).

    2026-11-10 나라장터 입찰공고정보서비스 조회기간 한도가 1개월 → 7일로 줄었다(공공데이터포털 공지).
    예전처럼 'N일 전 00:00 ~ 지금'으로 잡으면 7일 + 오늘 지난 시간이 되어 resultCode=07로 거부된다.
    """
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=max(lookback_days, 1) - 1)


def _api_window(now: datetime, lookback_days: int) -> tuple[str, str]:
    return window_begin(now, lookback_days).strftime("%Y%m%d%H%M"), now.strftime("%Y%m%d%H%M")


def complete_days_window(now: datetime, days: int) -> tuple[datetime, datetime]:
    """오늘을 뺀 직전 `days`일을 날짜 단위로 딱 자른 구간 [시작일 00:00, 어제 23:59].

    매일/매주 정해진 주기로 돌려도 구간이 겹치거나 비지 않는다 — "이미 보낸 공고를
    다시 보내지 않는다"를 따로 발송 기록 없이 지키기 위함이다. Actions 스케줄이
    몇십 분 늦게 돌아도 구간은 그대로다.
    """
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    begin = today - timedelta(days=days)
    end = today - timedelta(minutes=1)
    return begin, end


def collect_notices(
    client: DataGoKrClient, begin: str, end: str, stats: RunStats
) -> list[Notice]:
    """업무구분 3종을 순서대로 조회한다. 하나라도 재시도를 다 소진해 실패하면

    나머지는 시도하지 않고 즉시 중단한다 — 부분 데이터로 계속 진행하지 않고,
    위(Actions 워크플로)에서 이 Run을 빨리 실패 처리해 새 Run으로 재시도할 수
    있게 하기 위함이다.
    """
    collected: list[Notice] = []

    for work_type, operation in F.BID_NOTICE_OPERATIONS.items():
        label = f"본공고/{work_type}"
        try:
            raw_items = client.fetch_all_pages_chunked(
                F.BID_NOTICE_BASE_URL,
                operation,
                {"inqryDiv": "1"},
                begin,
                end,
                label,
            )
        except ApiError as err:
            log.error("%s 조회 실패: %s", label, err)
            stats.failed_operations.append(label)
            raise

        notices = [notice_from_raw(raw, work_type) for raw in raw_items]
        log.info("%s 조회 완료: %d건", label, len(notices))
        collected.extend(notices)

    stats.fetched = len(collected)
    return collected


def collect_prespecs(client: DataGoKrClient, begin: str, end: str, stats: RunStats) -> list[Notice]:
    """사전규격 3종(용역·물품·공사)을 조회한다.

    본공고와 달리 **실패해도 멈추지 않는다** — 사전규격은 별도 서비스라 활용신청이
    안 돼 있거나 주소가 바뀌어 실패할 수 있는데, 그 때문에 본공고 수집까지 버리면 안 된다.
    실패한 업무구분은 `stats.prespec_error`에 사유를 남기고 건너뛴다.
    """
    stats.prespec_requested = True
    base_url = os.environ.get("PRESPEC_BASE_URL", "").strip() or F.PRESPEC_BASE_URL
    collected: list[Notice] = []
    errors: list[str] = []
    for work_type, operation in F.PRESPEC_OPERATIONS.items():
        label = f"사전규격/{work_type}"
        try:
            raw_items = client.fetch_all_pages_chunked(base_url, operation, {"inqryDiv": "1"}, begin, end, label)
        except ApiError as err:
            log.warning("%s 조회 실패 — 사전규격은 건너뛰고 본공고만 진행합니다: %s", label, err)
            errors.append(f"{label}: {err}")
            continue
        notices = [prespec_from_raw(raw, work_type) for raw in raw_items]
        notices = [n for n in notices if n.notice_no]
        log.info("%s 조회 완료: %d건", label, len(notices))
        collected.extend(notices)
    stats.prespec_fetched = len(collected)
    stats.prespec_error = " / ".join(errors) or None
    _log_attachmentless_prespecs(collected)
    return collected


def _log_attachmentless_prespecs(notices: list[Notice]) -> None:
    """첨부 없는 사전규격(국방전자조달 연계 등) 진단 로그 — 어느 응답 칸이 연계기관을 알려주는지 실응답으로
    확인하려고 남긴다(2026-10-12). 앞 3건만, 값은 40자까지. 담당자 개인정보 칸은 이미 빠져 있다."""
    empty = [n for n in notices if not n.attachments]
    if not empty:
        return
    linked = sum(1 for n in empty if n.linked_system)
    log.info("첨부 없는 사전규격 %d건 (국방전자조달 등 연계기관으로 판별 %d건)", len(empty), linked)
    for n in empty[:3]:
        fields = ", ".join(f"{k}={str(v)[:40]}" for k, v in n.raw.items() if v not in (None, ""))
        log.info("  [진단] %s %s — %s", n.notice_no, n.title[:30], fields)


def build_candidates(
    notices: list[Notice],
    config: AppConfig,
    license_groups: dict[str, list[qualify.LicenseGroup]],
    regions: dict[str, list[str]],
    now: datetime,
    stats: RunStats,
    categories: set[str] | None = None,
) -> list[Candidate]:
    scope_result = scope.apply_scope(notices, categories)
    stats.cancelled = scope_result.dropped_cancelled
    stats.private_contract = scope_result.dropped_private
    stats.designated = scope_result.dropped_designated
    stats.other_category = scope_result.dropped_other_category
    stats.old_ordinal = scope_result.dropped_old_ordinal
    stats.in_scope = len(scope_result.kept)
    stats.categories = sorted(categories, key=scope.CATEGORIES.index) if categories else None
    stats.private_contract = sum(1 for n in scope_result.kept if scope.bid_category(n) == scope.CATEGORY_PRIVATE)
    log.info("수집 범위 밖: 지명경쟁 본공고 %d건 · 취소공고 %d건 (수의계약 %d건은 2026-11-12부터 수집)",
             stats.designated, stats.cancelled, stats.private_contract)

    candidates: list[Candidate] = []
    company_location = region.company_location(config.held_raw)
    held_codes = qualify.load_held_codes(config.held_raw)

    for notice in scope_result.kept:
        # 파생값은 후보/제외 가릴 것 없이 **모든 협상 공고에 대해** 먼저 계산한다.
        # 전부 로컬 계산이라 비용이 없고, 나중에 "왜 걸러졌지?"를 볼 때 이 값들이 필요하다.
        schedule = screen.build_schedule(notice)
        screen_result = screen.screen(notice, config.screen)
        qualification = qualify.evaluate(license_groups.get(notice.notice_no, []), config.held_names, held_codes)

        record = Candidate(
            notice=notice,
            screen_result=screen_result,
            qualification=qualification,
            joint=qualify.parse_joint_supply(notice.joint_method_name),
            schedule=schedule,
            regions=regions.get(notice.notice_no, []),
            days_left=schedule.days_left(now),
            is_re_notice=scope.is_re_notice(notice),
            variant=scope.negotiation_variant(notice),
            category=scope.bid_category(notice),
            region_check=region.from_api(regions.get(notice.notice_no, []), company_location),
        )

        # 이미 본공고로 나간 사전규격은 후보에서 뺀다 (사용자 요청 2026-09-30) — 같은 사업이
        # 본공고로 다시 보이고, 사전규격 쪽은 의견등록 마감도 대개 지났다. 제외 목록에는 남긴다.
        if notice.kind == scope.CATEGORY_PRESPEC and notice.linked_bid_notices:
            reason = "본공고 게시됨"
            stats.screened_out[reason] = stats.screened_out.get(reason, 0) + 1
            record.is_candidate = False
            record.excluded_reason = f"{reason} ({', '.join(notice.linked_bid_notices)})"
            stats.rejected.append(record)
            continue

        if not screen_result.matched:
            # 키워드로 안 걸렸어도 지일 공사 면허로 참가 조건을 다 채우면 '보유 면허' 공고로 남긴다(2026-11-12 사용자 결정)
            licenses = qualify.construction_license_match(license_groups.get(notice.notice_no, []), config.held_names, held_codes,
                                                             qualify.construction_codes(config.held_raw))
            routed = screen.license_route(notice, config.screen, licenses, screen_result) if licenses else None
            if routed is not None:
                screen_result = routed
                record.screen_result = routed
                stats.license_route += 1
        if not screen_result.matched:
            # 지일 소재지(정선) 기관의 입찰 공고는 키워드와 상관없이 일반 공고로(2026-11-23 사용자 결정 — 사업 규모와 상관없이)
            routed = screen.local_route(notice, config.screen, screen_result, record.category)
            if routed is not None:
                screen_result = routed
                record.screen_result = routed
                stats.local_route += 1
        if not screen_result.matched:
            reason = screen_result.excluded_by or "미매칭"
            detail = screen_result.excluded_reason or ""
            stats.screened_out[reason] = stats.screened_out.get(reason, 0) + 1
            record.is_candidate = False
            record.excluded_reason = f"{reason}{f' ({detail})' if detail else ''}"
            if reason == "미매칭":
                # 제외 키워드·해외는 선별에서 이미 통과했다. 나머지(보유 면허·API 지역·마감)도 통과했으면
                # 키워드·세부품명 하나만 안 맞은 공고 — 참가는 할 수 있어 제외 탭 '세부품명 미달'에 싣는다(팀원 레포 10/19 결정 이식)
                record.only_keyword_miss = (
                    not qualify.no_held_license(license_groups.get(notice.notice_no, []), config.held_names, held_codes)
                    and record.region_check.status != "미달"
                    and not schedule.is_expired(now)
                )
            stats.rejected.append(record)
            continue

        # 요구 면허를 지일이 하나도 갖고 있지 않은 공고는 뺀다(2026-10-13 사용자 결정) — 지일이 맡을 부분이 없어
        # 공동수급으로도 못 들어간다. 조경·토목공사업만 요구하는 공고(대리님 답변)도 여기서 빠진다. 하나라도 보유하면
        # 남겨서 자격 미달·공동수급 칸으로 담당자가 판단. 면허제한 API 기준이라 사전규격·첨부에만 적힌 자격엔 해당 없음.
        required = qualify.no_held_license(license_groups.get(notice.notice_no, []), config.held_names, held_codes)
        if required and not screen_result.arch_design:  # 건축 설계용역은 영업 확인용이라 면허로 안 뺌(2026-11-30)
            reason = "보유면허없음"
            shown = ", ".join(required[:4]) + (f" 외 {len(required) - 4}개" if len(required) > 4 else "")
            stats.screened_out[reason] = stats.screened_out.get(reason, 0) + 1
            record.is_candidate = False
            record.excluded_reason = f"{reason} (요구 면허 {shown} — 보유 없음, 공동수급 불가)"
            stats.rejected.append(record)
            continue

        # 공동수급 불허인데 요구 면허가 일부 빠진 공고도 뺀다(2026-12-01 사용자 결정) — 혼자서 다 채워야 하는데 못 채움.
        # 나라장터 면허제한·공동수급 칸이 확실한 공고만(첨부에서만 읽은 미달은 오판이 있어 그대로 칩으로), 공동수급 정보 없음은 남김.
        if (qualification.checked and qualification.missing_count and record.joint.raw_value is not None
                and not record.joint.allowed):  # 설계 용역 탭도(2026-12-01 사용자: 공동수급 불가 + 자격 미달은 어떤 방식으로도 참가 불가)
            reason = "공동수급불가 자격미달"
            missing = [qualify._row_label(g.allowed_names) if g.allowed_names else "면허 조합" for g in qualification.missing_groups]
            shown = ", ".join(missing[:4]) + (f" 외 {len(missing) - 4}개" if len(missing) > 4 else "")
            stats.screened_out[reason] = stats.screened_out.get(reason, 0) + 1
            record.is_candidate = False
            record.excluded_reason = f"{reason} (요구 면허 {shown} 미보유 — 공동수급 불허)"
            stats.rejected.append(record)
            continue

        stats.screened_in += 1

        # 자격 미달은 후보에서 빼지 않는다 (2026-09-28 사용자 결정: 미보유 자격 개수 무시).
        # 공동수급으로 보완해 수주하는 경우가 있어, 리포트의 자격판정(빨간 원)과
        # 공동수급 칸을 보고 담당자가 판단한다. 예전엔 미보유 그룹 2개 이상이면 제외했다.
        if qualification.checked and qualification.missing_count:
            stats.qualification_flagged += 1

        candidates.append(record)

    candidates.sort(key=lambda c: c.sort_key)
    stats.candidates = len(candidates)
    return candidates


# 웹앱은 마감된 사전규격도 본공고가 나오기 전까지 의견등록 마감 뒤 4주 보인다(2026-12-23 사용자 요청). 보고(메일·텔레그램)는 그대로.
PRESPEC_KEEP_DAYS = 28


def drop_expired(candidates: list[Candidate], now: datetime, stats: RunStats,
                 keep_prespec_days: int = 0) -> list[Candidate]:
    """기준 마감(자격등록·입찰·의견등록 중 가장 이른 것, `Schedule.earliest`)이 지난 후보를 제외 목록으로 옮긴다
    (2026-10-19 통합 결정 4번 — 마감 지난 공고는 화면·보고 어디에도 안 보임). 첨부 공고문의 제출기한으로 마감을
    채우는 공고가 있어 첨부를 읽은 **뒤에** 부른다. 마감 정보가 없으면 남긴다."""
    kept = []
    for c in candidates:
        if not c.schedule.is_expired(now) or (
                keep_prespec_days and c.notice.kind == scope.CATEGORY_PRESPEC
                and not c.schedule.is_expired(now - timedelta(days=keep_prespec_days))):
            kept.append(c)
            continue
        label, dt = c.schedule.earliest
        reason = "마감 지남"
        stats.screened_out[reason] = stats.screened_out.get(reason, 0) + 1
        stats.screened_in -= 1
        c.is_candidate = False
        c.excluded_reason = f"{reason} ({label} {dt:%m/%d %H:%M})"
        stats.rejected.append(c)
    stats.candidates = len(kept)
    return kept


def joint_region_unmet(text_flags: list | None, company: str | None) -> str | None:
    """첨부 공고문의 '지역의무공동도급' 요건 지역이 지일 소재지(시·도)와 다르면 제외 사유를 돌려준다(아니면 None).

    2026-12-18 사용자 결정 — 지역의무공동도급(해당 시·도 본점 업체가 공사금액의 일정 비율 이상 참여)은 그 지역 사업이 아니면
    지일이 사업을 진행하기 어려워 **강원 지역이 아니면 제외**. 문장에서 시·도를 읽지 못하면(지역 불명) 남기고 칩만 보인다.
    요건 지역 중 하나라도 지일 소재지(시·도)면 남긴다.
    """
    from .region import _SIDO_RE, SIDO_ALIASES, sido_of

    own = sido_of(company)
    if not own:
        return None
    for flag in text_flags or []:
        if flag.get("kind") != "지역공동도급":
            continue
        flat = re.sub(r"\s+", "", flag.get("text") or "")
        sidos = list(dict.fromkeys(s for s in (sido_of(m.group(0)) for m in _SIDO_RE.finditer(flat)) if s))
        if not sidos or own in sidos:
            continue
        names = {k: v[0] for k, v in SIDO_ALIASES.items()}
        ratio = re.search(r"(\d+(?:\.\d+)?)%", flat)
        need = f"지역업체 {ratio.group(1)}% 이상 참여 필요" if ratio else "지역업체 참여 필요"
        areas = "·".join(names.get(x, x) for x in sidos)
        return f"지역제한 (지역의무공동도급 — {areas} {need}, 본점 {company}, 근거: 첨부 공고문)"
    return None


def drop_region_unmet(candidates: list[Candidate], stats: RunStats) -> list[Candidate]:
    """지역 제한을 못 채운 후보를 제외 목록으로 옮긴다(2026-10-14 사용자 결정 — 9/28 "지역제한은 표시만"을 바꿈).

    지역제한 입찰은 공동수급을 허용해도 구성원 모두가 소재지 요건을 채워야 해서 지일은 들어갈 수 없다.
    **나라장터 참가가능지역 API 판정만** 본다(2026-10-19 통합 결정 7번) — 첨부 공고문 판정은 `region_suspect` 표시만.
    시·군 단위까지 본다(강원 춘천시만 → 정선군 지일은 미달). "미확인"은 남긴다.

    2026-12-01 사용자 결정: 첨부 공고문 판정만 미달이어도 **공동수급이 확실히 불허**(공동수급 칸 값이 있고 불허)면 제외 —
    공동수급이 허용되거나 정보가 없으면 예전처럼 "지역 제한 의심" 표시만.
    """
    kept = []
    for c in candidates:
        reason = joint_region_unmet(getattr(c, "text_flags", None),
                                    getattr(getattr(c, "region_check", None), "company", None))
        if reason:
            stats.screened_out["지역제한"] = stats.screened_out.get("지역제한", 0) + 1
            stats.screened_in -= 1
            c.is_candidate = False
            c.excluded_reason = reason
            stats.rejected.append(c)
            continue
        check = c.region_check
        joint = getattr(c, "joint", None)
        text = getattr(c, "region_text", None)
        if (check.status != "미달" and text is not None and text.status == "미달"
                and joint is not None and joint.raw_value is not None and not joint.allowed):
            check = text  # 첨부 공고문 판정 + 공동수급 불허
        joint_no = joint is not None and joint.raw_value is not None and not joint.allowed
        # 건축 설계용역은 지역으로 안 뺌(2026-11-30) — 공동수급까지 불허면 참가할 길이 없어 뺌(2026-12-01 사용자)
        if check.status != "미달" or (getattr(getattr(c, "screen_result", None), "arch_design", False) and not joint_no):
            kept.append(c)
            continue
        reason = "지역제한"
        required = "·".join(check.required) or "다른 지역"
        stats.screened_out[reason] = stats.screened_out.get(reason, 0) + 1
        stats.screened_in -= 1
        c.is_candidate = False
        tail = ", 공동수급 불허" if check is not c.region_check else ""
        c.excluded_reason = f"{reason} ({required}만 참가 — 본점 {check.company}, 근거: {check.source}{tail})"
        stats.rejected.append(c)
    stats.candidates = len(kept)
    return kept


def drop_joint_forbidden_unmet(candidates: list[Candidate], stats: RunStats) -> list[Candidate]:
    """공동수급이 확실히 불허인데 자격이 미달인 후보를 제외 목록으로 옮긴다(2026-12-18 사용자 결정).

    12/01에는 나라장터 면허제한(API) 미달만 빼고 첨부에서 읽은 미달은 오판 위험으로 칩으로만 남겼다. 이제 첨부 공고문 판정까지
    합친 자격 판정(`candidate.qualification`, 첨부를 읽은 뒤)이 미달이면 — 혼자서 다 채워야 하는데 못 채우는 공고 — 뺀다.
    공동수급 칸이 없거나 허용이면 남긴다. 지역 쪽(API 미달·첨부 미달 + 불허)은 `drop_region_unmet`이 이미 뺀다.
    """
    kept = []
    for c in candidates:
        q = getattr(c, "qualification", None)
        joint = getattr(c, "joint", None)
        if not (q is not None and q.checked and q.missing_count and joint is not None
                and joint.raw_value is not None and not joint.allowed):
            kept.append(c)
            continue
        reason = "공동수급불가 자격미달"
        missing = [qualify._row_label(g.allowed_names) if g.allowed_names else "면허 조합" for g in q.missing_groups]
        shown = ", ".join(missing[:4]) + (f" 외 {len(missing) - 4}개" if len(missing) > 4 else "")
        stats.screened_out[reason] = stats.screened_out.get(reason, 0) + 1
        stats.screened_in -= 1
        c.is_candidate = False
        c.excluded_reason = f"{reason} (요구 자격 {shown} 미보유 — 공동수급 불허, 근거: 첨부 공고문 포함)"
        stats.rejected.append(c)
    stats.candidates = len(kept)
    return kept


def drop_arch_unfit(candidates: list[Candidate], stats: RunStats, words: list[str]) -> list[Candidate]:
    """'설계 용역' 탭 후보 중 과업 문서의 '과업 범위·내용' 절에 지일 사업 낱말(taskScopeWords — 건축·실내·인테리어)이 없는 공고는
    원래 빠졌던 이유로 되돌림(2026-12-01 대표님 지시 — 11/30 '설계 대상 시설 낱말'을 대체). 첨부를 읽은 뒤에 부름 — 싱크로율과 같은
    과업 문서(`task_text`, 없으면 읽은 첨부 전부). 맞은 낱말은 `arch_facility`, 그 항목은 `arch_scope`."""
    from nego.task_scope import scope_hit

    kept = []
    for c in candidates:
        sr = getattr(c, "screen_result", None)
        if not getattr(sr, "arch_design", False):
            kept.append(c)
            continue
        text = getattr(c, "task_text", "") or getattr(c, "attachment_text", "") or ""
        hit = scope_hit(text, words)
        if hit:
            c.arch_facility, c.arch_scope = hit[0], hit[1][:200]
            kept.append(c)
            continue
        origin = getattr(sr, "design_origin", None) or "미매칭"
        reason = origin.split(" (", 1)[0]
        stats.screened_out[reason] = stats.screened_out.get(reason, 0) + 1
        stats.screened_in -= 1
        c.is_candidate = False
        c.excluded_reason = origin
        stats.rejected.append(c)
    stats.candidates = len(kept)
    return kept


@dataclass
class Fetched:
    """나라장터·다른 사이트에서 받은 것 — 회사와 상관없다(2026-12-21: 지일·그리다 자동 수집이 한 번 받아 같이 씀)."""

    notices: list[Notice]
    license_groups: dict[str, list[qualify.LicenseGroup]]
    region_map: dict[str, list[str]]
    stats: RunStats  # 조회 때 채운 칸만 — run()이 복사해 판정 칸을 채운다


def run(
    config: AppConfig,
    now: datetime | None = None,
    categories: set[str] | None = None,
    complete_days: int | None = None,
    include_prespec: bool = False,
    period: tuple[datetime, datetime] | None = None,
    include_external: bool = False,
    fetched: Fetched | None = None,
) -> tuple[list[Candidate], RunStats, list[Notice]]:
    """`complete_days`를 주면 조회 기간을 오늘 뺀 직전 N일(날짜 단위)로 잡는다
    (매일/매주 발송용). `period`(시작, 끝)를 주면 그 구간(웹앱 "직접 지정"). 둘 다 없으면 기존처럼
    최근 `lookback_days`일 ~ 지금. `include_prespec`이면 같은 기간의 사전규격도 받아 본공고와 같은 필터·판정을 태운다.
    `include_external`이면 나라장터 밖 사이트 공고(`nego.extsites`)도 같은 필터를 태운다(면허·지역 API 정보는 없음).
    `fetched`(다른 회사가 받은 것)를 주면 조회하지 않고 이 회사 기준으로 판정만 한다."""
    now = now or datetime.now()
    fetched = fetched or fetch(config, now, complete_days, include_prespec, period, include_external)
    stats = copy.deepcopy(fetched.stats)
    candidates = build_candidates(fetched.notices, config, fetched.license_groups, fetched.region_map, now, stats, categories)
    return candidates, stats, fetched.notices


def _recheck_external(api, recheck: dict[str, str], begin: datetime, have: set[str]) -> list[Notice]:
    """지난 수집에서 '자격 미확인'으로 남은 나라장터 밖 공고를 다시 받는다 — 자동 수집은 오늘 게시분만 새로 판정해
    예전 규칙으로 판정한 카드가 마감까지 그대로 남았음(12/22 사용자). 실패하면 그 카드는 예전 판정대로 이어 붙는다."""
    from . import extsites

    want = {no for no in recheck if no not in have}
    days = []
    for no in want:
        try:
            days.append(datetime.fromisoformat((recheck[no] or "")[:10]))
        except ValueError:  # 게시일을 모르면(12/23 전 공고문 확인 기록) 14일 전부터 — 빼면 그 공고만 범위 밖이 됨(A314 12/14 게시)
            days.append(begin - timedelta(days=14))
    start = max(min(days, default=begin - timedelta(days=14)), begin - timedelta(days=60))
    if not want or start >= begin:
        return []
    got, _, errors = extsites.collect(api, start, begin)
    if errors:
        log.warning("자격 미확인 공고 다시 받기 중 조회 실패: %s", errors)
    found = [n for n in got if n.notice_no in want]
    log.info("자격 미확인으로 남은 나라장터 밖 공고 %d건 중 %d건을 다시 받아 판정", len(want), len(found))
    return found


def fetch(
    config: AppConfig,
    now: datetime | None = None,
    complete_days: int | None = None,
    include_prespec: bool = False,
    period: tuple[datetime, datetime] | None = None,
    include_external: bool = False,
    recheck: dict[str, str] | None = None,
) -> Fetched:
    """공고·면허제한·참가가능지역 조회(기간 잡는 법은 `run`과 같음).

    `recheck`: 기간 전에 올라온 나라장터 밖 공고 중 다시 받아 판정할 것 {공고번호: 게시일} — `_recheck_external`."""
    now = now or datetime.now()
    stats = RunStats()
    client = DataGoKrClient(config.api)

    if period:
        period_begin, period_end = period
        begin, end = period_begin.strftime("%Y%m%d%H%M"), period_end.strftime("%Y%m%d%H%M")
        stats.period_begin, stats.period_end = period_begin, period_end
    elif complete_days:
        period_begin, period_end = complete_days_window(now, complete_days)
        begin, end = period_begin.strftime("%Y%m%d%H%M"), period_end.strftime("%Y%m%d%H%M")
        stats.period_begin, stats.period_end = period_begin, period_end
    else:
        begin, end = _api_window(now, config.lookback_days)
        stats.period_begin = window_begin(now, config.lookback_days)
        stats.period_end = now
    log.info("조회 기간: %s ~ %s", begin, end)

    # collect_notices()가 세 부문 중 하나라도 실패하면 바로 ApiError를 올린다
    # (부분 데이터로 계속 진행하지 않는다). 여기서 따로 잡지 않고 그대로
    # cli.py까지 전파해 종료코드 1로 끝나게 둔다 — Actions 워크플로가 그걸 보고
    # 새 Run으로 재시도한다.
    notices = collect_notices(client, begin, end, stats)
    if include_prespec:
        notices = notices + collect_prespecs(client, begin, end, stats)
    if include_external:
        from . import extsites

        ext_begin = stats.period_begin or window_begin(now, config.lookback_days)
        external, stats.external_fetched, stats.external_errors = extsites.collect(
            config.api, ext_begin, stats.period_end or now)
        if recheck:
            external += _recheck_external(config.api, recheck, ext_begin, {n.notice_no for n in external})
        notices = notices + external
        linked = extsites.link_prespecs(notices)
        if linked:
            log.info("다른 사이트에 본공고가 올라온 사전규격 %d건 — '본공고 게시됨'으로 뺌", linked)

    license_groups, license_error = qualify.fetch_license_groups(client, begin, end)
    stats.license_error = license_error
    stats.license_rows = len(license_groups)
    if license_error:
        log.warning("면허제한정보 조회 실패 — 자격 게이트를 건너뜁니다 (fail-open): %s", license_error)
    else:
        log.info("면허제한정보: 공고 %d건분 수신", len(license_groups))

    region_map, region_error = qualify.fetch_region_limits(client, begin, end)
    stats.region_error = region_error
    stats.region_rows = len(region_map)
    if region_error:
        log.warning("참가가능지역 조회 실패: %s", region_error)
    else:
        log.info("참가가능지역: 공고 %d건분 수신", len(region_map))

    stats.seen_numbers = {n.notice_no for n in notices if n.notice_no}
    bids = [n for n in notices if n.kind != scope.CATEGORY_PRESPEC]
    stats.prespec_refs = {ref: n.notice_no for n in bids if (ref := str((n.raw or {}).get("bfSpecRgstNo") or "").strip())}
    stats.external_bids = [("".join(n.title.split()), n.notice_institution or "", n.notice_no) for n in bids if n.source]
    return Fetched(notices, license_groups, region_map, stats)
