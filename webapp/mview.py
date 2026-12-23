"""저장된 수집 결과(N 모양) → 팀원 화면(narajangter-bid-monitor `scripts/ui.html`)이 부르는 API 모양.

2026-10-19 통합(화면 이식 B안): 수집·판정·첨부·싱크로율은 지금처럼 이 레포 파이썬(`nego`)이 하고, 화면은 팀원 것을 쓴다.
화면이 기대하는 응답(`/api/notices`·`/api/excluded`·`/api/search`·`/api/corpus`·`/api/project`)을 여기서 만든다.
판정 규칙은 바꾸지 않는다 — 이미 계산해 저장한 값을 옮겨 담기만 한다.

- 공고 하나 = 공고번호(차수 없이) — 참가여부·올리기도 공고번호로 묶인다.
- 관심 공고 / 세부품명 공고(키워드 없이 보유 품목) 구분은 `section`(통합 결정 10·12번).
- 제외된 공고의 "빠진 이유"는 제외 사유 문구("제외키워드 (운영 용역)" 등)를 화면 단계 이름으로 바꾼다.
"""

from __future__ import annotations

import re
from typing import Any

from .sync import BORDER, HIGH

# 제외 사유 머리말 → 화면 단계 이름(ui.html STAGE_LABEL 키)
STAGE_OF = {
    "본공고 게시됨": "본공고 게시",
    "제외키워드": "제외키워드",
    "해외개최": "해외개최",
    "최소예산": "최소예산",
    "미매칭": "키워드·품목",
    "보유면허없음": "참가자격",
    "공동수급불가 자격미달": "참가자격",  # 2026-12-01
    "마감 지남": "마감",
    "지역제한": "참가지역",
}
# 제외된 공고 탭에 안 싣는 단계 — 미매칭은 수천~수만 건이라 목록으로는 쓸모없고(공고번호 검색으로 본다), 마감은 볼 일이 없다
HIDDEN_STAGES = {"키워드·품목", "마감"}
# 세부품명 공고 탭(목록 밖)에 안 싣는 단계 — 금액·마감·본공고 게시는 품목이 맞아도 그대로 거른다(팀원 화면 10/16 규칙)
HELD_SKIP_STAGES = {"최소예산", "마감", "본공고 게시"}
METHOD = {"협상": "협상", "규격가격동시입찰": "규격가격동시", "입찰": "입찰", "수의계약": "수의"}


def _period_label(params: dict) -> str:
    """수집 기간 이름 — '최근 7일', 직접 지정 '시작 ~ 끝', 자동 수집은 끝이 없어 '2026-12-22 00:00부터'(예전엔 '~ None')."""
    if params.get("days"):
        return f"최근 {params['days']}일"
    begin = str(params.get("begin") or "").replace("T", " ")
    return f"{begin} ~ {params['end']}" if params.get("end") else (f"{begin}부터" if begin else "")


def stage_of(reason: str | None) -> tuple[str, str]:
    """"제외키워드 (운영 용역)" → ("제외키워드", "제목에 제외 키워드 '운영 용역'")."""
    reason = reason or ""
    head, _, rest = reason.partition(" (")
    detail = rest[:-1] if rest.endswith(")") else rest
    stage = STAGE_OF.get(head.strip(), head.strip() or "기타")
    if stage == "제외키워드":
        return stage, f"제목에 제외 키워드 '{detail}'"
    return stage, reason


def _bid_deadline(c: dict[str, Any]) -> str | None:
    for label, iso in c.get("deadlines") or []:
        if label in ("입찰 마감", "의견등록 마감"):
            return iso
    return c.get("deadline")


def _steps(c: dict[str, Any], held_names: dict[str, str]) -> list[dict[str, Any]]:
    """조건별 확인 결과 — 아는 것만. 빠진 단계 + 키워드·품목 + 참가자격 + 참가지역."""
    steps: list[dict[str, Any]] = []
    stage, detail = stage_of(c.get("excluded_reason")) if not c.get("is_candidate") else (None, "")
    if stage and stage not in ("키워드·품목", "참가자격", "참가지역"):
        steps.append({"step": stage, "ok": False, "detail": detail})
    kws = c.get("interest_keywords") or c.get("matched_keywords") or []
    prods = [p for p in c.get("product_codes") or [] if p in held_names]
    parts = [f"[공고 제목] '{k}' — 우리 키워드" for k in kws]
    parts += [f"[나라장터 물품분류] {held_names[p]}({p}) — 등록 품목" for p in prods]
    if stage == "키워드·품목":
        # 무엇이 안 맞았는지 이름으로 — 용역 공고는 세부품명 칸에 용역분류 이름이 든다(fields.product_class_name)
        name = c.get("product_name")
        what = "용역분류" if c.get("work_type") == "용역" else "세부품명"
        # what·name은 화면 팝업이 항목별로 나눠 그릴 때 쓴다(index.html productMissTip)
        steps.append({"step": "키워드·품목", "ok": False, "what": what, "name": name or "",
                      "detail": f"공고명·품명에 관심 키워드가 없고 {what}({name})도 등록 품목이 아님" if name
                      else "공고명에 관심 키워드가 없고 공고에 세부품명번호도 없음"})
    else:
        steps.append({"step": "키워드·품목", "ok": bool(parts), "detail": " · ".join(parts) or "키워드·품목 없음"})
    q = c.get("qualification") or {}
    if stage == "참가자격":
        steps.append({"step": "참가자격", "ok": False, "detail": detail})
    elif c.get("kind") == "사전규격":
        steps.append({"step": "참가자격", "ok": True, "detail": "사전규격 — 나라장터 업종제한 정보 없음(첨부로만 확인)"})
    elif not q.get("checked"):
        steps.append({"step": "참가자격", "ok": True, "detail": "업종제한 없음"})
    elif not q.get("missing"):  # passes는 미보유 1개까지 통과(후보 선정용)라 충족 표시엔 안 씀
        steps.append({"step": "참가자격", "ok": True, "detail": f"충족 — {q.get('summary') or ''}".rstrip(" —")})
    else:
        steps.append({"step": "참가자격", "ok": True, "detail": f"자격 미보유 — {', '.join(q.get('missing') or [])} (공동수급 확인)"})
    r = c.get("region_check") or {}
    if stage == "참가지역":
        steps.append({"step": "참가지역", "ok": False, "detail": detail})
    elif r.get("status") == "충족":
        steps.append({"step": "참가지역", "ok": True, "detail": f"지역제한 {'·'.join(r.get('required') or [])} · 본점 충족"})
    elif c.get("kind") == "사전규격":
        steps.append({"step": "참가지역", "ok": True, "detail": "사전규격 — 나라장터 참가가능지역 정보 없음"})
    else:
        steps.append({"step": "참가지역", "ok": True, "detail": "지역제한 없음" if not c.get("regions") else
                      f"참가가능지역 {', '.join(c.get('regions'))}"})
    return steps


def _task_suspect(c: dict[str, Any]) -> dict[str, Any] | None:
    """과업 다름 의심이면 {found: [찾은 핵심 과업]}, 아니면 None. 공사·첨부 못 읽음·과업 태그 없음은 판단 안 함."""
    from .taskpreview import TASK_MIN, judge
    verdict, found = judge(c, TASK_MIN)
    return {"found": found} if verdict == "과업 다름 의심" else None


def item(c: dict[str, Any], held_names: dict[str, str], promoted: dict[str, Any] | None = None) -> dict[str, Any]:
    """카드 한 장(ui.ts decorate와 noticeSummary를 합친 모양) + 이 레포 판정 자료(qual·sync·지역·확인 필요 칩)."""
    sync = c.get("sync") or {}
    prods = [p for p in c.get("product_codes") or [] if p]
    matched_products = [{"code": p, "name": held_names.get(p, p)} for p in (c.get("matched_product_codes") or [])]
    stage, detail = (None, None) if c.get("is_candidate") else stage_of(c.get("excluded_reason"))
    return {
        "noticeNo": c.get("notice_no"),
        "noticeOrd": c.get("notice_ord"),
        "title": c.get("title"),
        "institution": c.get("notice_institution"),
        "demandInstitution": c.get("demand_institution"),
        "businessType": c.get("work_type"),
        "sourceType": c.get("kind"),
        # 기준 마감 = 자격등록·입찰·의견등록 중 가장 이른 것(통합 결정 4번) — 커서를 대면 deadlines 전부
        "deadline": c.get("deadline"),
        "deadlineKind": c.get("deadline_label"),
        # 예전에 저장한 결과의 '투찰 시작'도 '투찰 개시'로(2026-12-23)
        "deadlines": [["투찰 개시" if d[0] == "투찰 시작" else d[0], d[1]] for d in c.get("deadlines") or []],
        "bidDeadline": _bid_deadline(c),
        "budgetAmount": c.get("budget"),
        "budgetKind": c.get("budget_kind"),
        "postedAt": c.get("posted_at"),
        "newAt": c.get("new_at"), "newBy": c.get("new_by"),  # 처음 들어온 자동 수집 회차 "2026-12-18 11:00" — 화면 '11시 새 공고'(12/18)
        "siteBriefingAt": c.get("site_briefing_at"),
        "siteBriefingPlace": c.get("site_briefing_place"),
        "detailUrl": c.get("detail_url"),
        "productCode": prods[0] if prods else None,
        "productCodes": prods,
        "productName": c.get("product_name"),
        "bidMethod": c.get("award_method"),
        # 설계공모는 '입찰' 탭에 두되 칩은 '설계공모'(2026-12-01부터 수집)
        "bidMethodCategory": "설계공모" if "설계공모" in re.sub(r"[\s·ㆍ.,]", "", f"{c.get('award_method') or ''}{c.get('contract_method') or ''}") else METHOD.get(c.get("category") or ""),
        "contractMethod": c.get("contract_method"),
        "reNotice": bool(c.get("is_re_notice")),
        "confidence": c.get("confidence") or "참고용",
        "section": c.get("section") or "관심",
        "licenseMatch": c.get("license_match") or [],
        "localMatch": c.get("local_match") or "",
        "localPlace": c.get("local_place") or "정선",
        "matchedBy": {"products": matched_products, "industries": [], "keywords": c.get("matched_keywords") or [],
                      "classes": []},
        "interestKeywords": c.get("interest_keywords") or [],
        "reviewExclude": c.get("review_exclude"),
        "overseasSuspect": c.get("overseas_suspect"),
        "overseasAttachment": c.get("overseas_attachment"),
        "overseas": c.get("overseas_mongolia"),
        "regions": c.get("regions") or [],
        "regionCheck": c.get("region_check") or {},
        "regionText": c.get("region_text"),
        "regionSuspect": c.get("region_suspect"),
        "joint": c.get("joint") or {},
        "qual": c.get("qualification") or {},
        "textFlags": c.get("text_flags") or [],
        "linkedSystem": c.get("linked_system"),
        "source": c.get("source"),
        "linkedBidNotices": c.get("linked_bid_notices") or [],
        "attachmentCount": c.get("attachment_count"),
        "hasAttachmentText": bool(c.get("has_attachment_text")),
        "scopeItems": c.get("scope_items") or [],
        "sync": sync,
        # 지일 핵심 과업이 3개 미만인 용역·물품 — 목록 아래 '과업 다름 의심' 칸으로(2026-12-04 사용자 결정, webapp/taskpreview)
        "taskSuspect": _task_suspect(c),
        "maxScore": sync.get("score") or 0,
        "basis": "제목+과업내용" if sync.get("basis") == "과업 원문" else "제목",
        "promoted": promoted,
        "excludedAt": stage,
        "excludedDetail": detail,
        "steps": _steps(c, held_names),
    }


def held_products(held_raw: dict[str, Any]) -> list[dict[str, str]]:
    return [{"code": str(p.get("code") or "").strip(), "name": p.get("name") or ""}
            for p in (held_raw or {}).get("heldProducts", []) or [] if p.get("code")]


def _judged(task: dict[str, Any] | None) -> dict[str, Any]:
    """과업 범위 공고의 공고문 자격 판정(webapp/docscan.py `judged`) — 카드 칸 + 빠지면 excluded_reason. 다시 받아 대상이 아니게 된 공고({'gone'})는 없음."""
    judged = (task or {}).get("judged") or {}
    return {} if judged.get("gone") else judged


def notices(run: dict[str, Any] | None, promoted: dict[str, Any], held_raw: dict[str, Any],
            doc_products: dict[str, list[str]] | None = None,
            doc_tasks: dict[str, dict[str, str]] | None = None) -> dict[str, Any]:
    """`/api/notices` — 목록(items) · 검토필요(titleExcludedItems) · 세부품명 공고 탭의 목록 밖 공고(heldItems).

    `doc_products`: 공고문 참가자격에서 찾은 지일 등록 세부품명 {공고번호: [코드]} (webapp/docscan.py) — '세부품명 미달'
    용역 공고 중 찾은 것도 세부품명 공고 탭에 싣는다(`fromDoc`, 2026-10-20 팀원 레포 10/19 이식).
    `doc_tasks`: 과업 문서 '과업 범위·내용' 절에서 지일 사업 낱말을 찾은 '세부품명 미달' 공고 {공고번호: {word, line, file}} —
    수집 공고 목록(items)에 싣는다(`fromTask`, 2026-12-01 대표님 지시)."""
    hp = held_products(held_raw)
    names = {p["code"]: p["name"] for p in hp}
    base = {"heldProducts": hp, "thresholds": {"high": HIGH, "border": BORDER}}
    if not run:
        return {**base, "fetchedAt": None, "period": None, "periodLabel": "", "items": [], "titleExcludedItems": [],
                "heldItems": [], "collected": None, "error": None, "empty": True}
    payload = run
    cands = payload.get("candidates") or []
    rejected = payload.get("rejected") or []
    items, review, held, arch = [], [], [], []
    for c in cands:
        no = c.get("notice_no")
        if c.get("arch_design"):  # 설계 용역 — '설계 용역' 탭에만(2026-11-30, 12/01 설계 용역 전체)
            arch.append({**item(c, names, promoted.get(no)), "archFacility": c.get("arch_facility") or "",
                         "archScope": c.get("arch_scope") or ""})
            continue
        if c.get("confidence") == "검토필요" and no not in promoted:
            review.append({**item(c, names), "excludeKeyword": c.get("review_exclude") or ""})
            continue
        items.append(item(c, names, promoted.get(no)))
    for c in rejected:
        no = c.get("notice_no")
        if no in promoted:
            items.append(item(c, names, promoted[no]))
            continue
        stage, _ = stage_of(c.get("excluded_reason"))
        task = (doc_tasks or {}).get(no)
        if stage == "키워드·품목" and c.get("only_keyword_miss") and task:
            judged = _judged(task)
            if judged.get("excluded_reason"):  # 공고문 자격까지 보니 빠질 공고(12/23) — 제외된 공고 탭에(excluded)
                continue
            items.append({**item({**c, **judged}, names), "fromTask": {k: v for k, v in task.items() if k != "judged"}})
            continue
        doc_codes = [p for p in (doc_products or {}).get(no) or [] if p in names]
        if stage == "키워드·품목" and c.get("only_keyword_miss") and doc_codes:
            row = item(c, names)
            row["matchedBy"]["products"] = [{"code": p, "name": names[p]} for p in doc_codes]
            row["matchedBy"]["keywords"] = []
            held.append({**row, "outside": True, "fromDoc": True, "productCode": doc_codes[0], "productName": names[doc_codes[0]]})
            continue
        if stage not in HELD_SKIP_STAGES and any(p in names for p in c.get("product_codes") or []):
            row = item(c, names)
            row["matchedBy"]["products"] = [{"code": p, "name": names[p]} for p in c.get("product_codes") or [] if p in names]
            row["matchedBy"]["keywords"] = []
            held.append({**row, "outside": True})
    # 검토필요 공고도 세부품명이 맞으면 세부품명 공고 탭에 함께(팀원 화면 10/16)
    for r in review:
        if any(p in names for p in r["productCodes"]):
            held.append({**r, "outside": True, "excludedAt": "제외키워드",
                         "excludedDetail": f"제목에 제외 키워드 '{r['excludeKeyword']}'",
                         "matchedBy": {**r["matchedBy"], "keywords": [],
                                       "products": [{"code": p, "name": names[p]} for p in r["productCodes"] if p in names]}})
    stats = payload.get("stats") or {}
    params = run.get("params") or {}
    days = params.get("days")
    label = _period_label(params)
    return {
        **base,
        "runId": run.get("id"),
        "format": payload.get("format"),
        "fetchedAt": run.get("finished_at") or run.get("started_at"),
        "period": str(days) if days else None,
        "periodBegin": stats.get("period_begin"),
        "periodEnd": stats.get("period_end"),
        "periodLabel": label,
        "autoAt": params.get("auto"),  # 자동 수집 회차 "17:00" — 화면 '17시 자동 수집됨'(12/16)
        "items": items,
        "archItems": arch,
        "titleExcludedItems": review,
        "heldItems": held,
        "collected": {"bid": max(0, (stats.get("fetched") or 0) - (stats.get("prespec_fetched") or 0)),
                      "pre": stats.get("prespec_fetched") or 0},
        "prespecError": stats.get("prespec_error"),
        "externalErrors": stats.get("external_errors") or {},
        "keywords": payload.get("keywords") or [],
        "error": None,
    }


def excluded(run: dict[str, Any] | None, promoted: dict[str, Any], held_raw: dict[str, Any],
             doc_tasks: dict[str, dict[str, str]] | None = None) -> dict[str, Any]:
    """`/api/excluded` — 우리 분야 후보였다가 빠진 공고(미매칭·마감 지난 공고는 뺌). 과업 범위로 수집 공고에 올라간
    공고(`doc_tasks`)는 뺀다."""
    if not run:
        return {"error": "먼저 '수집 공고' 탭에서 나라장터 공고를 불러오세요."}
    names = {p["code"]: p["name"] for p in held_products(held_raw)}
    payload = run
    # 키워드·품목 단계는 다른 조건은 모두 통과한 공고(only_keyword_miss)만 '세부품명 미달'로 싣는다 — 다른 조건에도 걸린
    # 미매칭은 수천 건이라 싣지 않는다(2026-10-20 팀원 레포 10/19 이식, 기본 '전체' 보기에 함께)
    tasks = doc_tasks or {}
    # 과업 범위로 올라왔다가 공고문 자격까지 보고 빠진 나라장터 밖 공고는 그 사유로(12/23)
    dropped = {no: j for no, t in tasks.items() if (j := _judged(t)).get("excluded_reason")}
    rows = [item({**c, **dropped[c["notice_no"]]} if c.get("notice_no") in dropped and c.get("only_keyword_miss")
                 and stage_of(c.get("excluded_reason"))[0] == "키워드·품목" else c, names)
            for c in payload.get("rejected") or [] if c.get("notice_no") not in promoted]
    keep = {c.get("notice_no") for c in payload.get("rejected") or []
            if c.get("only_keyword_miss") and c.get("notice_no") not in tasks}
    rows = [r for r in rows if r["excludedAt"] not in HIDDEN_STAGES or (r["excludedAt"] == "키워드·품목" and r["noticeNo"] in keep)]
    by_stage: dict[str, int] = {}
    for r in rows:
        by_stage[r["excludedAt"]] = by_stage.get(r["excludedAt"], 0) + 1
    stats = payload.get("stats") or {}
    params = run.get("params") or {}
    return {
        "periodLabel": _period_label(params),
        "fetchedAt": run.get("finished_at") or run.get("started_at"),
        "total": stats.get("fetched") or 0,
        "byStage": by_stage,
        "items": rows,
        "keywords": payload.get("keywords") or [],
    }


NOTICE_NO_RE = re.compile(r"^[A-Za-z]\d{2}[A-Za-z]{2}\d{6,}(-\d+)?$|^\d{11,}(-\d+)?$")


def _past_rows(past, top: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for t in top:
        p = past.projects[t["index"]] if 0 <= t.get("index", -1) < len(past.projects) else {}
        out.append({"id": t.get("index"), "name": t.get("title"), "year": t.get("year"), "shown": t.get("score"),
                    "budgetAmount": None, "shared": t.get("shared") or [], "excerpt": project_excerpt(p)})
    return out


def project_excerpt(p: dict[str, Any]) -> str | None:
    parts = []
    if p.get("overview"):
        parts.append(f"과업: {p['overview']}")
    if p.get("exhibition"):
        parts.append(f"전시 내용: {p['exhibition']}")
    return "\n\n".join(parts) or None


def search(q: str, run: dict[str, Any] | None, past, held_raw: dict[str, Any]) -> dict[str, Any]:
    """`/api/search` — 공고번호면 이번 수집 결과에서 찾아(첨부 과업으로 매긴 싱크로율 그대로) 목록 여부·빠진 이유와 함께,
    아니면 제목으로 과거 실적과 비교."""
    q = q.strip()
    if not q:
        return {"maxScore": 0, "top": []}
    payload = run or {}
    known = {str(c.get("notice_no") or "").lower() for c in (payload.get("candidates") or []) + (payload.get("rejected") or [])}
    if NOTICE_NO_RE.match(q) or q.split("-")[0].lower() in known:
        if not run:
            return {"maxScore": 0, "top": [], "notice": None, "noticeMissing": "notLoaded"}
        needle = q.split("-")[0].lower()
        payload = run
        found = next((c for c in (payload.get("candidates") or []) + (payload.get("rejected") or [])
                      if str(c.get("notice_no") or "").lower().startswith(needle)), None)
        if not found:
            return {"maxScore": 0, "top": [], "notice": None, "noticeMissing": "notFound"}
        names = {p["code"]: p["name"] for p in held_products(held_raw)}
        row = item(found, names)
        sync = found.get("sync") or {}
        top = sync.get("top") or []
        if not top and getattr(past, "available", True):
            sync = past.score(found.get("title") or "", top=10)
            top = sync.get("top") or []
        return {"maxScore": sync.get("score") or 0, "basis": row["basis"], "notice": row, "sync": sync,
                "top": _past_rows(past, top)}
    sync = past.score(q, top=10)
    return {"maxScore": sync.get("score") or 0, "basis": "제목", "sync": sync, "top": _past_rows(past, sync.get("top") or []),
            "error": past.error if not getattr(past, "available", True) else None}


def corpus(past) -> dict[str, Any]:
    def tags(p, kind):  # 과업 프로필 태그(시설·주제·과업유형) — 화면의 분야·과업 칸(11/19, 늘 '있음'·'—'이던 칸 대신)
        v = p.get("tags") or {}
        return list(v.get(kind) or [])[:3] if isinstance(v, dict) else []
    projects = [{"id": i, "name": p.get("title"), "year": p.get("year"), "budgetAmount": None,
                 "fields": tags(p, "시설·주제"), "kinds": tags(p, "과업유형"),
                 "hasBody": bool(p.get("overview") or p.get("exhibition")),
                 # 2026년~ 사업 폴더에서 더한 사업(webapp/pastlive.py) — 진행 중(YYYY 프로젝트 바로 아래) / 끝남(실행완료 아래)
                 **({"live": p.get("status"), "where": p.get("key"), "note": p.get("note")} if p.get("source") == "사업 폴더" else {})}
                for i, p in enumerate(past.projects)]
    years = sorted({p["year"] for p in projects if p["year"]})
    return {
        "total": len(projects), "withBody": sum(p["hasBody"] for p in projects), "withBudget": 0,
        "range": f"{years[0]}–{years[-1]}" if years else "", "projects": projects, "error": past.error,
    }
