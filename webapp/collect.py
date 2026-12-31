"""「나라장터에서 불러오기」 — `nego` 수집·자격판정을 그대로 돌리고 화면용 JSON으로 바꾼다.

수집 로직은 CLI(`python -m nego --fetch-attachment-text`)와 같은 함수를 같은 순서로 부른다:
`pipeline.run` → (선택) `attachments.save_attachment_texts`(첨부 참가자격을 API 판정에
겹치고 일정 미상을 보충). 여기서 새로 더하는 것은 싱크로율·AI 판단 표시뿐이다.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

from nego import extsites, qualify, scope
from nego.business_scope import extract_scope_items
from nego.config import AppConfig, load_config, redact

from . import qualview
from .store import Store
from .sync import PastIndex

log = logging.getLogger(__name__)

AI_LABEL = {"유사": "적합", "부분 유사": "검토필요", "무관": "부적합"}
PERIODS = [1, 3, 7, 14, 30]
MAX_CUSTOM_DAYS = 92  # 직접 지정 구간 상한 — 나라장터 호출량 보호 (긴 구간은 30일 단위로 나눠 조회한다)


def custom_period(begin: str, end: str, now: datetime) -> tuple[datetime, datetime]:
    """"YYYY-MM-DD" 두 개 → [시작일 00:00, 종료일 23:59] (종료일이 오늘이면 지금까지)."""
    try:
        b = datetime.strptime(begin, "%Y-%m-%d")
        e = datetime.strptime(end, "%Y-%m-%d")
    except (TypeError, ValueError):
        raise ValueError("기간은 YYYY-MM-DD 형식의 시작일·종료일로 지정하세요") from None
    if b > e:
        raise ValueError("시작일이 종료일보다 늦습니다")
    if b.date() > now.date():
        raise ValueError("시작일이 오늘보다 늦습니다")
    if (e - b).days + 1 > MAX_CUSTOM_DAYS:
        raise ValueError(f"직접 지정 기간은 {MAX_CUSTOM_DAYS}일까지입니다")
    e_end = e.replace(hour=23, minute=59)
    return b, min(e_end, now)
# 저장되는 수집 결과의 판정·표시 형식 버전. 자격 판정·팝업 자료가 바뀔 때 올린다 — 화면이 예전 버전으로
# 수집된 결과를 보여주고 있으면 "다시 불러오기" 안내를 띄운다(화면은 서버가 알려 주는 이 값과 결과의 format을 비교 — 2026-09-30: 코드를 받고도 옛 결과를 보고
# 중복·개수 오류가 그대로라고 여긴 일이 두 번 있었음).
RESULT_FORMAT = 72  # 72: 대괄호 번호 앞 이름(12/04), 71: 글자마다 띄운 PDF 되돌림(12/04), 70: 자격 이름표 앞뒤 찌꺼기(12/04), 69: hwpx 인라인 빈칸 뒤 글자(12/04), 68: 첨부 지역 근거 문장 줄바꿈·지역의무 단독 참가 예외(12/04), 67: "다. 다음 각 호 중 1개 이상 ①②③" 묶음(12/04), 66: 지역의무공동도급 칩(11/25)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="minutes") if dt else None


def _g2b_url(n) -> str | None:
    """API가 상세 URL을 안 줄 때 쓰는 나라장터 공고 상세 주소 (bidNtceDtlUrl과 같은 형식)."""
    if n.kind != "본공고" or not n.notice_no:
        return None
    return f"https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo={n.notice_no}&bidPbancOrd={n.notice_ord}"


_DOC_HEADER_RE = re.compile(r"^=== (.+?) ===$", re.M)


def sync_docs(task_text: str, attachment_text: str) -> dict[str, Any]:
    """싱크로율을 계산한 문서 — 파일명 목록과 출처(과업 문서 / 과업 문서 없이 첨부 전체). 팝업 "근거 문서" 줄에 쓴다
    (2026-10-19 사용자 요청: 본공고 첨부는 공고서 한 장인데 75%가 나와 어디서 왔는지 헷갈림 — 연결 사전규격 제안요청서였음)."""
    if task_text.strip():
        return {"docs_from": "과업 문서", "docs": _DOC_HEADER_RE.findall(task_text)}
    if attachment_text.strip():
        return {"docs_from": "첨부 전체", "docs": _DOC_HEADER_RE.findall(attachment_text)}
    return {"docs_from": None, "docs": []}


def mark_new_at(prev: dict[str, Any] | None, cards: list[dict[str, Any]], auto: str | None, day: str,
                done_at: str | None = None) -> None:
    """카드마다 처음 들어온 수집 `new_at`("2026-12-18 11:00" — 화면 '11시 새 공고', 12/18 사용자)과 `new_by`(auto·button).
    자동 수집은 회차 시각, 버튼 수집은 끝난 시각 `done_at`(12/21 — 새 공고 칩에 커서를 대면 수집 시각). 앞 결과에 있던 공고는 그대로."""
    before = {c.get("notice_no"): (c.get("new_at"), c.get("new_by")) for c in (prev or {}).get("candidates") or []}
    stamp = (f"{day} {auto}", "auto") if auto else (done_at, "button" if done_at else None)
    for c in cards:
        no = c.get("notice_no")
        c["new_at"], c["new_by"] = before[no] if no in before else stamp


def until_auto(runs):
    """가장 최근 자동 수집 회까지만 — 자동 수집 결과엔 앞 회들에서 이어 붙인 제외 공고가 이미 들어 있어 그 앞은 다시 안 읽는다
    (한 회 풀면 약 240MB, 12/22 NAS 메모리)."""
    for run in runs:
        yield run
        if (run.get("params") or {}).get("auto"):
            return


def carry_over_runs(runs: list[dict[str, Any]], cards: list[dict[str, Any]], seen: set[str],
                    now: datetime, key: str = "candidates") -> list[dict[str, Any]]:
    """최근 결과 여러 회에서 이어 붙일 카드 — 최신 회부터 보고 같은 공고는 한 번만(12/21 사용자: 마감 전 공고가 사라짐)."""
    out: list[dict[str, Any]] = []
    have = {c.get("notice_no") for c in cards}
    for run in runs:
        for c in carry_over(run, cards + out, seen, now, key):
            if c.get("notice_no") not in have:
                have.add(c.get("notice_no"))
                out.append(c)
    return out


def carry_over(prev: dict[str, Any] | None, cards: list[dict[str, Any]], seen: set[str],
               now: datetime, key: str = "candidates") -> list[dict[str, Any]]:
    """지난 수집 결과의 후보 중 이번 조회에 다시 안 나온 공고를 이어 붙일 카드(2026-11-30 사용자 결정 — 기준 마감
    (자격등록·입찰·의견등록 중 가장 이른 것 = 카드 마감)이 안 지났으면 수집 기간과 상관없이 웹앱에 계속 보임). 이번에 받은 공고(`seen` — 범위 밖·취소·제외 포함)는 이번 판정을 따르고,
    마감 정보가 없는 공고는 끝을 몰라 안 붙인다. 화면 모양이 다른 예전 결과에서는 안 가져온다."""
    if not prev or prev.get("format") != RESULT_FORMAT:
        return []
    have = {c.get("notice_no") for c in cards}
    out = []
    for c in prev.get(key) or []:
        no = c.get("notice_no")
        if not no or no in seen or no in have:
            continue
        cut = c.get("deadline")
        try:
            if not cut or datetime.fromisoformat(cut) < now:
                continue
        except ValueError:
            continue
        have.add(no)
        out.append(c)
    return out


def drop_prespec_with_bid(cards: list[dict[str, Any]], refs: dict[str, str],
                          external: list[tuple[str, str, str]]) -> tuple[list, list]:
    """본공고가 나온 사전규격 카드를 뺀다(2026-12-23 — 마감 뒤에도 남기면서). 보관 중인 카드는 다시 받지 않아 본공고 쪽에서
    찾는다: 나라장터 본공고가 적은 사전규격 번호, 나라장터 밖 본공고는 같은 공고명 + 기관. 돌려주는 값: (남길, 뺄)."""
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for card in cards:
        hit = None
        if card.get("kind") == "사전규격":
            hit = refs.get(str(card.get("notice_no") or ""))
            if hit is None:
                title = "".join(str(card.get("title") or "").split())
                org = f"{card.get('notice_institution') or ''} {card.get('demand_institution') or ''}"
                hit = next((no for t, inst, no in external if t == title and (inst or "~") in org), None)
        if hit:
            dropped.append({**card, "is_candidate": False, "excluded_reason": f"본공고 게시됨 ({hit})"})
        else:
            kept.append(card)
    return kept, dropped


def drop_joint_region_cards(cards: list[dict[str, Any]], output_dir) -> tuple[list, list]:
    """이어 붙이는 카드에도 지역의무공동도급(강원 아님) 제외를 적용한다 — 규칙을 넣기 전에 모은 카드는 다시 판정되지
    않아 남았음(2026-12-22 R26BK01866090). 지역을 못 읽은 카드는 이 PC에 저장된 첨부 원문에서 다시 찾는다.
    돌려주는 값: (남길 카드, 제외로 보낼 카드)."""
    from pathlib import Path

    from nego.pipeline import joint_region_unmet
    from nego.text_requirements import supplement_joint_region

    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for card in cards:
        flags = card.get("text_flags") or []
        no = str(card.get("notice_no") or "")
        if any(f.get("kind") == "지역공동도급" for f in flags) and no and re.fullmatch(r"[\w-]+", no):
            texts = [p.read_text(encoding="utf-8", errors="ignore")
                     for p in (Path(output_dir) / "attachment_text").glob(f"{no}_*.txt")]
            supplement_joint_region(flags, texts)
        reason = joint_region_unmet(flags, (card.get("region_check") or {}).get("company"))
        if reason:
            dropped.append({**card, "is_candidate": False, "excluded_reason": reason})
        else:
            kept.append(card)
    return kept, dropped


def serialize(candidate, past: PastIndex, held: tuple[set[str], set[str]] = (set(), set()),
              interest: Callable[[Any], list[str]] | None = None) -> dict[str, Any]:
    """Candidate 1건 → 카드 1장. 후보/제외 공고 모두 같은 모양.

    `interest`: 공고명에 든 관심 키워드를 찾는 함수 — 제외된 공고는 선별에서 키워드를 안 세서(제외 키워드에서 멈춤)
    화면 "제외 사유" 칸의 "공고명에 관심 키워드 …" 줄을 따로 채운다(2026-10-19 팀원 화면 이식)."""
    n = candidate.notice
    q = candidate.qualification
    earliest = candidate.schedule.earliest
    # 싱크로율 근거는 과업 문서 글 우선(과업지시서·제안요청서·공내역서 — 2026-10-19 통합), 없으면 첨부 전체
    task_text = getattr(candidate, "task_text", "")
    sync = past.score(n.title, task_text or candidate.attachment_text)
    sync.update(sync_docs(task_text, candidate.attachment_text))
    ai = candidate.llm_similarity
    ai_row = None
    if ai is not None:
        best = ai.best
        ai_row = {
            "label": AI_LABEL.get(ai.overall, "미판정"),
            "overall": ai.overall,
            "reason": ai.error or ai.overall_reason,
            "best": getattr(best, "project_title", None) if best else None,
        }
    has_text = bool(candidate.attachment_text.strip())
    # 자격요건은 본공고면 면허제한정보 API를 봤고, 세부품명번호는 첨부 원문을 읽었을 때만 볼 수 있다.
    # 나라장터 밖 사이트 공고는 면허 정보가 없어 공고문에서 못 읽으면 '제한 없음'이 아니라 '미확인'(2026-12-21 사용자)
    seen = not getattr(n, "source", None)
    parts = qualview.build(q, held, {"industry": seen and (n.kind == "본공고" or has_text), "product": seen and has_text})
    missing = qualview.flat_missing(parts)
    return {
        "key": f"{n.notice_no}-{n.notice_ord}",
        "notice_no": n.notice_no,
        "notice_ord": n.notice_ord,
        "kind": n.kind,
        "linked_bid_notices": n.linked_bid_notices,
        "title": n.title,
        "work_type": n.work_type,
        "category": candidate.category,
        "award_method": n.award_method,
        # 계약체결방법(일반경쟁·제한경쟁·지명경쟁·수의계약) — 판단 기록 '수집 경로' 보정용(11/16)
        "contract_method": n.contract_method,
        "confidence": candidate.screen_result.confidence,
        "matched_keywords": candidate.screen_result.matched_keywords,
        "matched_product_codes": candidate.screen_result.matched_product_codes,
        # 공고에 분류된 세부품명 전부 — 화면 "세부품명" 필터·"세부품명 공고" 탭(제외된 공고 중 보유 품목)에 쓴다
        "product_codes": list(getattr(n, "product_codes", None) or ([n.product_class_no] if n.product_class_no else [])),
        "product_name": n.product_class_name or None,
        "interest_keywords": (candidate.screen_result.matched_keywords or (interest(n) if interest else [])),
        # 관심 / 세부품명 (키워드 없이 등록 품목만 맞은 공고) — 2026-10-19 통합 결정 10·12번
        "section": candidate.screen_result.section,
        # 키워드 없이 지일 공사 면허로 수집한 공고의 그 면허(2026-11-12)
        "license_match": list(getattr(candidate.screen_result, "license_match", None) or []),
        # 키워드 없이 정선 기관 입찰 공고로 수집한 공고의 그 기관(2026-11-23)
        "local_match": getattr(candidate.screen_result, "local_match", None),
        "local_place": getattr(candidate.screen_result, "local_place", None),
        "overseas_suspect": candidate.screen_result.overseas_suspect,
        # 첨부 장소가 몽골이면 "해외 개최 (첨부)" 대신 "몽골 공고 유력"으로만
        "overseas_attachment": None if getattr(candidate, "mongolia", None) else getattr(candidate, "overseas_attachment", None),
        # "몽골 공고 유력" 근거 — 공고명·첨부 장소의 몽골·몽골 지명(2026-10-19 사용자 요청, 예전 "해외의심 몽골")
        "overseas_mongolia": getattr(candidate, "mongolia", None),
        "review_exclude": candidate.screen_result.review_exclude,
        "arch_design": getattr(candidate.screen_result, "arch_design", False),
        "arch_facility": getattr(candidate, "arch_facility", None),  # 설계 용역 탭 근거 — 과업 범위 절에서 맞은 낱말
        "arch_scope": getattr(candidate, "arch_scope", None),  # 그 항목(12/01)
        "is_candidate": candidate.is_candidate,
        "excluded_reason": candidate.excluded_reason,
        # 키워드·세부품명 하나만 안 맞은 공고 — 제외 탭 '세부품명 미달'에 싣는다(2026-10-20 팀원 레포 이식)
        "only_keyword_miss": getattr(candidate, "only_keyword_miss", False),
        "match_explain": candidate.screen_result.match_explain if not candidate.is_candidate else [],
        "match_detail": candidate.screen_result.match_detail if not candidate.is_candidate else {},
        "is_re_notice": candidate.is_re_notice,
        "demand_institution": n.demand_institution or n.notice_institution,
        "notice_institution": n.notice_institution,
        "budget": n.budget,
        # 추정가격 / 배정예산 / None(금액 모름) — 2026-10-19 통합 결정 2번
        "budget_kind": n.budget_kind,
        "posted_at": n.posted_at,
        # 현장설명회(나라장터 '현장설명일시') — 설명회 참석 업체만 투찰하는 공고가 많아 화면 맨 위에(2026-11-24 사용자 요청)
        "site_briefing_at": _iso(candidate.schedule.site_briefing_at),
        "site_briefing_place": getattr(n, "site_briefing_place", None),
        "deadline_label": earliest[0] if earliest else None,
        "deadline": _iso(earliest[1]) if earliest else None,
        "deadlines": [[label, _iso(dt)] for label, dt in candidate.schedule.all_deadlines],
        "days_left": candidate.days_left,
        # 국방전자조달 공고는 첨부를 받을 때 찾은 상세 화면 주소(없으면 목록) — 화면이 목록을 먼저 열고 넘김(index.html d2b.go.kr 클릭 처리)
        "detail_url": (n.raw or {}).get("d2b_view") or n.detail_url or _g2b_url(n),
        "regions": candidate.regions,
        "region_check": candidate.region_check.to_dict(),
        # 첨부 공고문의 소재지 요건 — 제외 안 하고 표시만(2026-10-19 통합 결정 7번)
        "region_text": candidate.region_text.to_dict() if getattr(candidate, "region_text", None) else None,
        "region_suspect": getattr(candidate, "region_suspect", None),
        "text_flags": getattr(candidate, "text_flags", []),
        "joint": {"label": candidate.joint.label, "allowed": candidate.joint.allowed},
        "qualification": {
            "checked": q.checked,
            "passes": q.passes,
            "summary": q.summary,
            "missing": missing,
            "held": [label for p in parts for label in p["held"]],
            "parts": parts,
        },
        "has_attachment_text": has_text,
        "attachment_count": len(n.attachments),
        # 규격서가 다른 조달시스템(국방전자조달)에 있는 공고 — 카드에 "국방전자조달에서 확인" 칩
        "linked_system": n.linked_system and {**n.linked_system, "url": (n.raw or {}).get("d2b_view") or n.linked_system["url"]},
        "source": getattr(n, "source", None),  # 나라장터 밖 사이트(국방전자조달 등) — 수집 공고 탭의 '나라장터 외' 탭(2026-12-16)
        # 첨부의 "사업 범위" 목록 — 검토 필요 카드의 과업 유사 팝업에 보여준다(없으면 빈 목록)
        "scope_items": extract_scope_items(candidate.attachment_text)[:10] if has_text else [],
        "sync": sync,
        "ai": ai_row,
    }


def _judge_ai(candidates, past: PastIndex, max_candidates: int) -> int:
    """AI 판단 — `llm_similarity.judge_notice`에 싱크로율 상위 과거 실적 8건만 넘긴다
    (150건 전부를 매번 보내지 않으려고). ANTHROPIC_API_KEY 없으면 건너뛴다."""
    from nego import llm_similarity
    from nego.similarity import PastProject

    config = llm_similarity.LlmConfig.from_env()
    if config is None:
        log.warning("ANTHROPIC_API_KEY 없음 → AI 판단 건너뜀")
        return 0
    client = llm_similarity.make_client()
    done = 0
    for candidate in candidates[:max_candidates]:
        sync = past.score(candidate.notice.title, candidate.attachment_text, top=8)
        projects = [
            PastProject(
                title=f"({row['year']}) {row['title']}",
                summary_text=f"과업: {past.projects[row['index']].get('overview', '')}\n"
                f"전시내용: {past.projects[row['index']].get('exhibition', '')}",
            )
            for row in sync["top"]
        ]
        if not projects:
            continue
        judgement = llm_similarity.judge_notice(
            client, config, llm_similarity.NoticeInput.from_candidate(candidate), projects
        )
        candidate.llm_similarity = judgement
        done += 1
        log.info("AI 판단 %d/%d: %s → %s", done, min(len(candidates), max_candidates),
                 candidate.notice.title[:30], judgement.overall)
    return done


@dataclass
class Job:
    running: bool = False
    started_at: str | None = None
    finished_at: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)
    error: str | None = None
    run_id: int | None = None  # 저장된 결과 번호 — 수집을 누른 사람 화면만 이 결과로 바뀐다
    # 화면 진행 표시 "약 N% (작업 이름)" — 서버 기록 마지막 줄 대신(10/27 사용자 요청: 담당자가 단계를 알 수 있게)
    pct: int = 0
    stage: str = "시작하는 중"
    fetched_parts: int = 0  # 공고 목록 조회를 마친 부문 수(본공고 3 + 사전규격 3)

    def set_progress(self, pct: float, stage: str) -> None:
        self.pct = max(self.pct, min(99, int(pct)))  # 뒤로 가지 않게, 끝나기 전엔 100 안 됨
        self.stage = stage

    def snapshot(self) -> dict[str, Any]:
        return {"running": self.running, "started_at": self.started_at, "finished_at": self.finished_at,
                "params": self.params, "log": self.log[-30:], "error": self.error, "run_id": self.run_id,
                "progress": {"pct": self.pct, "stage": self.stage}}


# 진행률 구간(%) — 단계 비중은 대략값: 공고 목록 0~30, 자격·지역 30~40, 첨부 읽기 40~95, 정리·저장 95~99.
# 첨부를 안 읽는 수집이면 자격·지역 다음 바로 정리.
LIST_END, CHECK_END, ATTACH_END = 30, 40, 95


def _list_parts(job: Job) -> int:
    return 6 if job.params.get("prespec", True) else 3


class _JobLogHandler(logging.Handler):
    """서버 기록을 모으면서, 수집 단계를 알리는 기록(nego.pipeline의 조회 기록)을 보고 진행률을 올린다."""

    def __init__(self, job: Job):
        super().__init__(logging.INFO)
        self.job = job

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        self.job.log.append(f"{datetime.now():%H:%M:%S} {msg}")
        job = self.job
        if msg.startswith("조회 기간:"):
            job.set_progress(2, "나라장터에서 공고 목록 받는 중")
        elif msg.startswith(("본공고/", "사전규격/")) and (" 조회 완료" in msg or " 조회 실패" in msg):
            job.fetched_parts += 1
            job.set_progress(2 + (LIST_END - 2) * job.fetched_parts / _list_parts(job), "나라장터에서 공고 목록 받는 중")
        elif msg.startswith(("면허제한정보", "참가가능지역")):
            job.set_progress(LIST_END + 5 if msg.startswith("면허") else CHECK_END, "참가 자격·지역 확인 중")


class OtherCompanyBusy(RuntimeError):
    """다른 회사 화면에서 수집 중 — 같은 회사 수집 중(그 진행을 같이 봄)과 구분한다."""


# 평일 자동 수집 시각 (2026-12-16 사용자 결정 — 오후 공고도 목록에, 하루 다섯 번 + 아침 '불러오기'여도 나라장터 한도 1,000번 안)
AUTO_TIMES = ("07:00", "09:00", "11:00", "14:00", "17:00")
AUTO_LEAD = timedelta(minutes=5)  # 수집이 약 5분 걸려 5분 일찍 시작 — 정각쯤 화면에(12/18 사용자), 칩 이름은 그대로 '11시'
AUTO_CATCHUP = timedelta(days=3)  # 한 회차가 거슬러 받는 최대 길이 — NAS가 며칠 꺼져 있다 켜져도 한꺼번에 안 받게(12/21 사용자)


def auto_begin(last_start: str | None, now: datetime) -> datetime:
    """자동 수집이 받는 게시 시작 시각 = 오늘 00:00과 지난 자동 수집 시작 중 이른 쪽, 최대 3일 전.
    7시 회차가 전날 16:55 뒤·주말 공고를 받아 아침 '불러오기'가 필요 없게(12/21 사용자), 9시부터는 오늘 00:00 그대로."""
    begin = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if last_start:
        try:
            begin = min(begin, datetime.fromisoformat(last_start))
        except ValueError:
            pass
    return max(begin, now - AUTO_CATCHUP)


def auto_due(now: datetime, done: set[str], times: tuple[str, ...] = AUTO_TIMES) -> str | None:
    """지금 돌릴 자동 수집 회차('YYYY-MM-DD HH:MM') — 평일, 그 시각 5분 전(AUTO_LEAD)부터 1시간 안, 아직 안 한 회차만."""
    if now.weekday() >= 5:
        return None
    for t in times:
        hh, mm = map(int, t.split(":"))
        at = now.replace(hour=hh, minute=mm, second=0, microsecond=0) - AUTO_LEAD
        key = f"{now:%Y-%m-%d} {t}"
        if key not in done and timedelta(0) <= now - at < timedelta(hours=1):
            return key
    return None


def unknown_external(cards: list[dict[str, Any]]) -> dict[str, str]:
    """나라장터 밖 공고 중 화면에 '자격 미확인'인 카드(미달·충족 없음 — index.html qualChip) → {공고번호: 게시일}."""
    out = {}
    for c in cards:
        q = c.get("qualification") or {}
        # 한전 첨부가 있었는데 하나도 못 읽었으면 로그인이 필요한 공고(원전 등) — 다시 받아도 같아서 뺀다
        # (12/22~ 회차마다 오류 화면만 오는 파일 24개를 다시 요청, 12/28 한전 전자조달이 회사 주소를 막음)
        if c.get("source") == extsites.KEPCO and c.get("attachment_count") and not c.get("has_attachment_text"):
            continue
        if c.get("source") and c.get("notice_no") and not q.get("missing") \
                and not any(p.get("status") == "충족" for p in q.get("parts") or []):
            out[c["notice_no"]] = c.get("posted_at") or ""
    return out


def _recheck_targets(collectors: list["Collector"]) -> dict[str, str]:
    """회사마다 마감 전 보관함의 '자격 미확인' 나라장터 밖 공고 — 이번 회차에 다시 받아 판정(12/22 사용자)."""
    out: dict[str, str] = {}
    for c in collectors:
        try:
            out.update(c.recheck_targets())
        except Exception:  # noqa: BLE001 — 못 읽으면 다시 판정만 건너뜀(회차는 그대로 돎)
            log.exception("자격 미확인 공고 찾기 실패 (%s)", c.company_name)
    return out


# 과업 범위로 올라온 나라장터 밖 공고의 판정 결과 중 카드에 덮어쓸 칸(serialize 칸 이름)
JUDGED_KEYS = ("qualification", "joint", "region_check", "region_text", "region_suspect", "text_flags", "has_attachment_text",
               "attachment_count", "detail_url", "linked_system", "deadline_label", "deadline", "deadlines", "days_left",
               "scope_items", "sync",
               "site_briefing_at", "site_briefing_place")


def task_judge(config: AppConfig, outside: dict[str, Any], past: PastIndex, held, interest) -> Callable[..., dict[str, Any] | None]:
    """과업 범위가 맞은 나라장터 밖 공고(`outside` — 공고번호: 제외된 Candidate)의 공고문 참가자격을 본 수집과 같은 판정으로 —
    첨부를 읽고(`save_attachment_texts`) 지역·자격 미달 + 공동수급 불허면 빠질 사유. 결과는 카드 칸(`JUDGED_KEYS`) + `excluded_reason`."""
    from nego.attachments import save_attachment_texts
    from nego.pipeline import RunStats, drop_joint_forbidden_unmet, drop_region_unmet

    def judge(notice: Any, session: Any) -> dict[str, Any] | None:
        cand = outside.get(notice.notice_no)
        if cand is None:
            return None
        save_attachment_texts([cand], config.output_dir, session=session, held_codes=qualify.load_held_codes(config.held_raw),
                              held_code_names=qualify.load_held_code_names(config.held_raw), now=datetime.now(),
                              code_names=config.code_names, held_raw=config.held_raw)
        stats = RunStats()
        stats.screened_in = 1
        kept = drop_joint_forbidden_unmet(drop_region_unmet([cand], stats), stats)
        card = serialize(cand, past, held, interest)
        out = {k: card.get(k) for k in JUDGED_KEYS}
        if not kept:
            out["excluded_reason"] = cand.excluded_reason
        return out
    return judge


def auto_step(collectors: list["Collector"], done: set[tuple[int, str]], since: str, now: datetime,
              shared: dict[str, dict] | None = None) -> None:
    """15초마다 한 번 — 회사 차례대로 돌 회차를 시작한다. 수집은 회사를 통틀어 한 번에 하나라 뒤 회사는
    앞 회사가 끝난 뒤 다시 본다(그 시각부터 1시간까지). 같은 회차의 회사들은 같은 기간을 보고, 앞 회사가 받은
    공고·첨부(`shared[회차]`)를 뒤 회사가 그대로 써 판정만 한다(12/21 사용자 — 예전엔 회사마다 처음부터 받음)."""
    shared = {} if shared is None else shared
    for i, collector in enumerate(collectors):
        key = auto_due(now, {k for j, k in done if j == i})
        if not key or key < since:
            continue
        if collector.store.auto_ran(key[:10], key[-5:]):  # 다시 켜지기 전에 이미 돈 회차
            done.add((i, key))
            continue
        if key not in shared:  # 새 회차 — 지난 회차 자료는 버림
            shared.clear()
            # 어느 회사의 지난 자동 수집 뒤도 빠지지 않게 가장 이른 시작
            shared[key] = {"since": min(auto_begin(c.store.last_auto_start(), now) for c in collectors),
                           "recheck": _recheck_targets(collectors)}
        begin = shared[key]["since"]
        try:
            collector.start(days=None, attachments=True, ai=False, categories=None, prespec=True,
                            since=begin, auto=key[-5:], shared=shared[key])
            log.info("자동 수집 시작 (%s %s, %s부터 게시분)", collector.company_name, key, f"{begin:%m/%d %H:%M}")
        except RuntimeError:  # 이미 수집 중(버튼·다른 회사) — 끝난 뒤 이 시간대 안에서 다시
            continue
        except Exception:  # noqa: BLE001 — 스레드가 죽지 않게, 같은 회차는 다시 안 함(실패한 수집을 1분마다 되풀이하지 않게)
            log.exception("자동 수집 시작 실패 (%s %s)", collector.company_name, key)
        done.add((i, key))


def start_auto(collectors: list["Collector"], since: str = "") -> None:
    """평일 AUTO_TIMES마다 오늘 게시분(00:00~지금)만 받는다(첫 회차는 지난 자동 수집 뒤부터 — auto_begin) — 앞 공고는 지난 결과에서 마감 전까지 이어 붙임(carry_over,
    12/17 사용자: 자동 수집은 그날 올라온 공고만). `since`("2026-12-18 11:00")가 있으면 그 회차부터.
    AUTO_COLLECT 설정이 있는 곳에서만 켠다(server.main — 12/17부터 NAS)."""
    done: set[tuple[int, str]] = set()
    shared: dict[str, dict] = {}

    def loop() -> None:
        while True:
            # 15초 — 앞 회사가 끝나면 뒤 회사가 바로 이어 받게(NAS는 60초 조용하면 웹앱을 다시 켜 같이 쓰는 자료가 사라짐)
            time.sleep(15)
            try:
                auto_step(collectors, done, since, datetime.now(), shared)
            except Exception:  # noqa: BLE001 — 한 번 실패해도 다음 분에 다시(12/21: 스레드가 죽어 회차가 통째로 빠질 뻔함)
                log.exception("자동 수집 확인 실패")

    threading.Thread(target=loop, name="auto-collect", daemon=True).start()


# 버튼 수집('최근 N일') 때 그보다 앞서 올라온 게시분을 오늘 포함 이 일수까지 한 번 더 받아, 마감 전 공고를 채운다(12/22 사용자 —
# 보관함은 한 번도 조회되지 않은 공고를 못 보여 줌). 나라장터 호출 한도 때문에 회사마다 하루 한 번.
OLDER_DAYS = 30


class Collector:
    """수집은 한 번에 하나만 돈다(나라장터 API 호출량 보호). 결과는 Store에 남겨 팀원이 같이 본다."""

    def __init__(self, store: Store, past: PastIndex,
                 runner: Callable[..., tuple[list, Any]] | None = None,
                 config_loader: Callable[[], AppConfig] = load_config,
                 docscan: Any = None):
        self.store = store
        self.past = past
        # 수집이 끝난 뒤 '세부품명 미달' 용역 공고의 공고문을 뒤에서 읽는다(webapp/docscan.py, 2026-10-20 팀원 레포 이식)
        self.docscan = docscan
        self.job = Job()
        self._lock = threading.Lock()
        self._runner = runner or self._run_nego
        self._config_loader = config_loader
        # 다른 회사 화면의 수집기(2026-11-24 회사 고르기) — 나라장터 호출량 보호로 회사를 통틀어 한 번에 하나만 돈다
        self.peers: list["Collector"] = []
        self.company_name = ""
        # NAS(보기 전용)는 오늘 게시분만 — 7일치는 NAS 메모리 한도를 넘음(12/17 실측 2.12GB, 12/18 사용자: 무조건 당일)
        self.today_only = False
        # 자동 수집 회차에서 회사끼리 같이 쓰는 조회 결과·첨부({"fetched", "attachments"}) — 버튼 수집은 None
        self._shared: dict | None = None
        # 이번 버튼 수집에서 앞 게시분으로 찾은 마감 전 후보 — None = 안 돌았거나 실패
        self._older: list | None = None

    def start(self, days: int | None, attachments: bool, ai: bool, categories: list[str] | None,
              prespec: bool = True, begin: str | None = None, end: str | None = None, auto: str | None = None,
              since: datetime | None = None, shared: dict | None = None) -> Job:
        """`begin`·`end`("YYYY-MM-DD")를 주면 그 구간, `since`면 그 시각~지금(자동 수집), 아니면 최근 `days`일.
        `auto`("17:00") = 자동 수집 회차(화면 'N시 자동 수집됨'). `shared`에 앞 회사가 받은 공고·첨부가 있으면 다시 받지 않는다."""
        period = None
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        if since is not None:
            if self.today_only and since < now - AUTO_CATCHUP - timedelta(minutes=1):
                raise ValueError("이 서버(NAS)는 최근 3일 안의 게시분만 수집합니다")
            period, days = (since, now), None
        elif self.today_only and (begin != today or end != today):
            raise ValueError("이 서버(NAS)는 오늘 게시분만 수집합니다")
        elif begin or end:
            period = custom_period(begin or "", end or "", datetime.now())
            days = None
        elif days not in PERIODS:
            raise ValueError(f"기간은 {PERIODS}일 중 하나")
        cats = scope.parse_categories(",".join(categories)) if categories else None
        with self._lock:
            if self.job.running:
                raise RuntimeError("이미 수집 중입니다")
            other = next((p for p in self.peers if p.job.running), None)
            if other is not None:
                raise OtherCompanyBusy(f"{other.company_name or '다른 회사'} 공고를 불러오는 중입니다 — 끝난 뒤 다시 눌러 주세요")
            self.job = Job(running=True, started_at=datetime.now().isoformat(timespec="seconds"),
                           params={"days": days, "end": end if period else None,
                                   "begin": since.isoformat(timespec="minutes") if since else (begin if period else None),
                                   "attachments": attachments, "ai": ai, "prespec": prespec,
                                   "categories": sorted(cats) if cats else None, "auto": auto})
            self._shared = shared
        threading.Thread(target=self._work, args=(self.job, days, attachments, ai, cats, prespec, period),
                         daemon=True).start()
        return self.job

    def _run_nego(self, config: AppConfig, days: int | None, attachments: bool, cats, prespec: bool = True,
                  period: tuple[datetime, datetime] | None = None):
        from nego.pipeline import fetch, run

        if days:
            config.lookback_days = days
        # 관심·제외 키워드가 함께 있는 공고는 빼지 않고 "검토 필요"로 — 웹앱에서만 (CLI·자동 발송은 예전처럼 제외)
        config.screen.review_conflicts = True
        config.screen.arch_design = True  # 설계 용역 → '설계 용역' 탭 (웹앱만, 2026-11-30 · 12/01 설계 용역 전체)
        now = datetime.now()
        shared = self._shared
        fetched = shared.get("fetched") if shared is not None else None
        if fetched is not None:
            log.info("앞 회사가 받은 공고 %d건으로 판정 (다시 받지 않음)", len(fetched.notices))
        else:
            fetched = fetch(config, now, include_prespec=prespec, period=period, include_external=True,
                            # 버튼 수집(7일치)도 그 기간 전에 올라온 '자격 미확인' 공고를 다시 판정(12/22 — 12/15 게시 공고가 남았음)
                            recheck=shared.get("recheck") if shared is not None else self.recheck_targets())
            if shared is not None:
                shared["fetched"] = fetched
            try:  # 임시 공고 감시(nego/title_watch.py) — 수집 필터와 상관없이 공고명만 보고 텔레그램 알림
                from nego import title_watch

                title_watch.check(fetched.notices, "data")
            except Exception:  # noqa: BLE001
                log.exception("공고 감시 실패")
        candidates, stats, _ = run(config, now, cats, include_prespec=prespec, period=period, include_external=True,
                                   fetched=fetched)
        candidates = self._judge(config, candidates, stats, attachments, now,
                                 shared.setdefault("attachments", {}) if shared is not None else None)
        self._bid_refs = (dict(getattr(stats, "prespec_refs", {})), list(getattr(stats, "external_bids", [])))
        if (days and not period and shared is None and not self.today_only and not self.job.params.get("auto")
                and days < OLDER_DAYS and not self.store.older_done(self.job.started_at[:10])):
            self._older = self._open_older(config, days, attachments, cats, now, getattr(stats, "seen_numbers", set()))
        return candidates, stats

    def _open_older(self, config: AppConfig, days: int, attachments: bool, cats, now: datetime,
                    seen: set[str]) -> list | None:
        """'최근 N일' 앞의 게시분(OLDER_DAYS일까지) 중 마감 전 후보. 제외·취소 결과와 건수는 목록에 안 섞는다.
        실패하면 None — 본 수집은 그대로 저장되고 다음 버튼 수집 때 다시."""
        from nego.pipeline import fetch, run, window_begin

        period = (window_begin(now, OLDER_DAYS), window_begin(now, days) - timedelta(minutes=1))
        try:
            log.info("지난 게시분 확인: %s ~ %s", f"{period[0]:%m/%d}", f"{period[1]:%m/%d}")
            fetched = fetch(config, now, period=period)
            if fetched.stats.license_error or fetched.stats.region_error:
                # 자격·지역 판정이 빠진 채 마감까지 남지 않게
                log.warning("지난 게시분 확인 건너뜀 — 면허·지역 조회 실패")
                return None
            found, stats, _ = run(config, now, cats, period=period, fetched=fetched)
            self._bid_refs[0].update(getattr(stats, "prespec_refs", {}))
            # 첨부를 받기 전에 — 이번 수집이 본 번호(정정·취소)·이미 보관 중인 번호·마감 지난 공고는 뺀다
            skip = set(seen) | {c.get("notice_no") for c in self.store.pool_cards(RESULT_FORMAT)}
            found = [c for c in found if c.notice.notice_no not in skip and not c.schedule.is_expired(now)]
            return self._judge(config, found, stats, attachments, now, None)
        except Exception as err:  # noqa: BLE001 — 덤으로 하는 조회라 본 수집을 망치지 않게
            key = config.api.service_key
            log.warning("지난 게시분 확인 실패: %s", redact(f"{type(err).__name__}: {err}", [key] if key else []))
            return None

    def recheck_targets(self) -> dict[str, str]:
        """이번 회차에 다시 받아 판정할 나라장터 밖 공고 {공고번호: 게시일} — 보관함의 '자격 미확인' 카드(12/22) +
        과업 범위로 올라왔는데 자격 판정이 없는 공고(12/23, webapp/docscan.py)."""
        out = unknown_external(self.store.pool_cards(RESULT_FORMAT))
        if self.docscan is not None:
            out.update(self.docscan.unjudged_external())
        return out

    def _judge(self, config: AppConfig, candidates: list, stats, attachments: bool, now: datetime,
               cache: dict | None) -> list:
        """첨부를 읽고, 첨부까지 봐야 알 수 있는 제외(마감·지역·자격·설계 용역)를 적용한다."""
        from nego.pipeline import (PRESPEC_KEEP_DAYS, drop_arch_unfit, drop_expired, drop_joint_forbidden_unmet,
                                   drop_region_unmet)

        if attachments:
            from nego.attachments import save_attachment_texts
            from nego.http_client import DataGoKrClient

            job = self.job

            def att_progress(done: int, total: int) -> None:
                job.set_progress(CHECK_END + (ATTACH_END - CHECK_END) * done / max(total, 1), f"첨부파일 읽는 중 {done + 1}/{total}건")

            job.set_progress(CHECK_END, "첨부파일 읽는 중")
            att = save_attachment_texts(
                candidates, config.output_dir,
                held_codes=qualify.load_held_codes(config.held_raw),
                held_code_names=qualify.load_held_code_names(config.held_raw),
                now=now, code_names=config.code_names, held_raw=config.held_raw,
                client=DataGoKrClient(config.api) if config.api.service_key else None,
                progress=att_progress,
                cache=cache,
            )
            log.info("첨부파일: 시도 %d → 성공 %d / 실패 %d · 자격판정 반영 %d건",
                     att["attempted"], att["ok"], att["failed"], att["qualification_determined"])
            if att["unnamed_codes"]:
                log.info("이름 미확인 코드 (config/code_names.json에 추가): %s", ", ".join(att["unnamed_codes"]))
        # 지역 제한 미달은 제외(2026-10-14) — 첨부 공고문 판정이 API보다 우선이라 첨부를 읽은 뒤에
        candidates = drop_expired(candidates, datetime.now(), stats, keep_prespec_days=PRESPEC_KEEP_DAYS)
        candidates = drop_region_unmet(candidates, stats)
        candidates = drop_joint_forbidden_unmet(candidates, stats)
        return drop_arch_unfit(candidates, stats, config.screen.task_scope_words)

    def _work(self, job: Job, days: int | None, attachments: bool, ai: bool, cats, prespec: bool = True,
              period: tuple[datetime, datetime] | None = None) -> None:
        handler = _JobLogHandler(job)
        root = logging.getLogger()
        root.addHandler(handler)
        if root.level > logging.INFO:
            root.setLevel(logging.INFO)
        config = None
        self._older = None
        self._bid_refs = ({}, [])
        try:
            config = self._config_loader()
            if not config.api.service_key:
                raise RuntimeError("NARA_SERVICE_KEY 환경변수가 없습니다 (서버를 띄운 창에 설정)")
            span = (f"{period[0]:%Y-%m-%d} ~ {period[1]:%Y-%m-%d}" if period else f"최근 {days}일")
            log.info("수집 시작: %s%s%s", span, " + 사전규격" if prespec else "",
                     " + 첨부 자격판정" if attachments else "")
            candidates, stats = (self._runner(config, days, attachments, cats, prespec, period) if period
                                 else self._runner(config, days, attachments, cats, prespec))
            job.set_progress(ATTACH_END, "결과 정리·저장 중")
            if ai:
                import os
                _judge_ai(candidates, self.past, int(os.environ.get("LLM_MAX_CANDIDATES", "30")))
            held = qualview.held_lookup(config.held_raw)
            from nego.screen import _match_keywords

            def interest(n, sc=config.screen):
                return _match_keywords(n, list(sc.keywords), sc.keyword_skip_when, sc.keyword_work_types,
                                       sc.loose_keywords, sc.loose_fillers)
            payload = {
                "format": RESULT_FORMAT,
                # 미매칭 설명에 쓰는 관심 키워드 목록 — 공고마다 같아서 결과에 한 번만
                "keywords": list(config.screen.keywords),
                "candidates": [serialize(c, self.past, held, interest) for c in candidates],
                "rejected": [serialize(c, self.past, held, interest) for c in stats.rejected],
                "stats": {
                    "fetched": stats.fetched, "in_scope": stats.in_scope,
                    "private_contract": stats.private_contract, "cancelled": stats.cancelled,
                    "screened_out": stats.screened_out, "candidates": stats.candidates,
                    "qualification_flagged": stats.qualification_flagged,
                    "license_error": stats.license_error, "region_error": stats.region_error,
                    "prespec_requested": stats.prespec_requested, "prespec_fetched": stats.prespec_fetched,
                    "prespec_error": stats.prespec_error,
                    "external_fetched": stats.external_fetched, "external_errors": stats.external_errors,
                    "period_begin": _iso(stats.period_begin), "period_end": _iso(stats.period_end),
                },
            }
            seen = getattr(stats, "seen_numbers", None)
            prev = self.store.latest_marks()
            if job.params.get("auto") and seen is not None:
                # 자동 수집(오늘 게시분)은 제외된 공고 탭도 이어 붙인다 — 버튼 수집은 그 기간 것으로 새로(크기가 끝없이 늘지 않게)
                gone = carry_over_runs(until_auto(self.store.iter_runs(10)), payload["rejected"] + payload["candidates"], seen,
                                       datetime.now(), key="rejected")
                payload["rejected"].extend(gone)
            # 오늘 새 공고가 0건이어도(자동 수집) 앞 목록은 이어 붙인다 — 조회가 실패하면 위에서 예외로 끝남
            if seen is not None and (seen or job.params.get("auto")):
                # 마감 전 공고 보관함(store.open_pool)에서 — 처음엔 최근 결과로 채움. 이번에 보고 후보가 아니게 된 공고는 뺌
                if not self.store.pool_cards(RESULT_FORMAT):
                    for run in self.store.iter_runs(10, oldest_first=True):
                        if run.get("format") == RESULT_FORMAT:
                            self.store.pool_add(run)
                now_ = datetime.now()
                here = {c.get("notice_no") for c in payload["candidates"]}
                self.store.pool_drop({n for n in seen if n not in here})
                kept = [c for c in self.store.pool_cards(RESULT_FORMAT)
                        if c.get("notice_no") not in seen and c.get("notice_no") not in here]
                kept, dropped = drop_joint_region_cards(kept, config.output_dir)
                if dropped:
                    self.store.pool_drop({c.get("notice_no") for c in dropped})
                    payload["rejected"].extend(dropped)
                    out = payload["stats"]["screened_out"] = dict(payload["stats"]["screened_out"])
                    out["지역제한"] = out.get("지역제한", 0) + len(dropped)
                    log.info("이어 받은 공고 중 지역의무공동도급으로 제외 %d건", len(dropped))
                if kept:
                    payload["candidates"].extend(kept)
                    # 마감 임박 순(서버 순서)을 지킴 — 같은 날짜 안의 순서는 그대로
                    payload["candidates"].sort(key=lambda c: (c.get("deadline") is None, (c.get("deadline") or "")[:10]))
                    payload["stats"]["candidates"] = len(payload["candidates"])
                    payload["stats"]["carried"] = len(kept)
                    log.info("지난 수집에서 이어 받은 공고 %d건 (마감 전)", len(kept))
            if self._older is not None:
                here = {c.get("notice_no") for c in payload["candidates"]}
                cut = datetime.now().isoformat(timespec="seconds")
                older = [serialize(c, self.past, held, interest) for c in self._older]
                older = [c for c in older if c.get("notice_no") not in here and (c.get("deadline") or "") >= cut]
                if older:
                    payload["candidates"].extend(older)
                    payload["candidates"].sort(key=lambda c: (c.get("deadline") is None, (c.get("deadline") or "")[:10]))
                    payload["stats"]["candidates"] = len(payload["candidates"])
                log.info("지난 게시분에서 마감 전 공고 %d건", len(older))
                job.params["older"] = True  # 오늘은 다시 안 받음 — 결과가 저장돼야 남는다
            payload["candidates"], posted = drop_prespec_with_bid(payload["candidates"], *self._bid_refs)
            if posted:
                payload["rejected"].extend(posted)
                self.store.pool_drop({c.get("notice_no") for c in posted})
                out = payload["stats"]["screened_out"] = dict(payload["stats"]["screened_out"])
                out["본공고 게시됨"] = out.get("본공고 게시됨", 0) + len(posted)
                payload["stats"]["candidates"] = len(payload["candidates"])
            if job.params.get("auto") and seen is not None:
                # 받고 버린 번호(취소·범위 밖) — 서버 PC가 버튼 수집 결과를 합칠 때 되살리지 않게(12/28, resultpush.ResultPull)
                listed = {c.get("notice_no") for c in payload["candidates"] + payload["rejected"]}
                payload["seen_dropped"] = sorted(seen - listed)
            mark_new_at(prev, payload["candidates"], job.params.get("auto"), job.started_at[:10],
                        datetime.now().strftime("%Y-%m-%d %H:%M"))
            job.run_id = self.store.save_run(job.started_at, job.params, payload)
            job.pct, job.stage = 100, "완료"
            log.info("수집 완료: 후보 %d건 · 제외 %d건", len(payload["candidates"]), len(payload["rejected"]))
            # 첨부를 읽는 수집이면, 키워드·세부품명 하나만 안 맞은 용역 공고의 공고문을 뒤에서 읽어 지일 등록 세부품명을
            # 찾는다 — 찾은 공고는 '세부품명 공고' 탭에 붙는다(mview.notices). 화면은 /api/docscan으로 진행을 본다
            if attachments and self.docscan is not None:
                # (12/01) 업무와 상관없이 과업 문서 '과업 범위·내용' 절의 지일 사업 낱말도 본다 — 찾으면 수집 공고 목록에(mview fromTask)
                misses = [c for c in stats.rejected if getattr(c, "only_keyword_miss", False)]
                held_products = {str(p.get("code") or "").strip() for p in (config.held_raw or {}).get("heldProducts", [])}
                # (12/23) 과업 범위가 맞은 나라장터 밖 공고는 공고문 참가자격까지 판정(본 수집과 같은 판정)
                outside = {c.notice.notice_no: c for c in misses if getattr(c.notice, "source", None)}
                self.docscan.start([c.notice for c in misses], held_products - {""}, list(config.screen.task_scope_words),
                                   judge=task_judge(config, outside, self.past, held, interest),
                                   seen=getattr(stats, "seen_numbers", None))
        except Exception as err:  # 화면에 사유를 그대로 보여준다 (서비스키는 가림)
            key = config.api.service_key if config else ""
            job.error = redact(f"{type(err).__name__}: {err}", [key] if key else [])
            log.error("수집 실패: %s", job.error)
        finally:
            job.running = False
            job.finished_at = datetime.now().isoformat(timespec="seconds")
            root.removeHandler(handler)
