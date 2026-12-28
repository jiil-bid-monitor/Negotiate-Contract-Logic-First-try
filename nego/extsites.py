"""나라장터 밖 입찰 사이트 공고 — 국방전자조달·한국전력공사·한국수자원공사 (2026-12-16 대표님 지시: 빠지는 공고 없이).

- 국방전자조달: 공공데이터포털 공식 API(방위사업청_군수품조달정보 입찰공고). 물품·용역 목록 + 시설(공사·용역) 목록.
  인증키는 `D2B_SERVICE_KEY`, 없으면 `NARA_SERVICE_KEY` — 활용신청이 걸린 키여야 한다.
- 한국전력공사: 전자조달(srm.kepco.net) '통합공고' 화면이 쓰는 목록 주소(로그인 없음). 한전 + 발전사 등 공동이용사 공고.
- 한국수자원공사: 전자조달(ebid.kwater.or.kr) 입찰공고 화면이 쓰는 목록 주소(로그인 없음).

한전·수자원공사는 공식 API가 아니라 사이트가 바뀌면 끊길 수 있다 — **실패해도 멈추지 않고** 사이트마다 사유를
`errors`에 남긴다(0건이어도 '사이트가 바뀌었을 수 있음'). 수의계약·취소공고 같은 범위 판정은 나라장터 공고와 같은 규칙.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from urllib.parse import unquote, urlencode

import requests

from .http_client import ApiConfig, ApiError, DataGoKrClient
from .models import Notice

log = logging.getLogger(__name__)

D2B = "국방전자조달"
KEPCO = "한국전력공사"
KWATER = "한국수자원공사"
SITES = (D2B, KEPCO, KWATER)

_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"}

D2B_API = "https://apis.data.go.kr/1690000/BidPblancInfoService"
# (오퍼레이션, 공고명 칸, 금액 칸)
D2B_LISTS = (("getDmstcCmpetBidPblancList", "bidNm", "bsicExpt"), ("getFcltyCmpetBidPblancList", "cntrwkNm", "baseAmnt"))
# 업무별 국방전자조달 목록 화면 — 공고 링크·첨부 찾기에 씀
D2B_SITE = "https://www.d2b.go.kr"
D2B_PAGES = {
    "물품": ("/pdb/bid/goodsBidAnnounceList.do", "/pdb/bid/getGoodsBidAnnounceListNew.json"),
    "용역": ("/psb/bid/serviceBidAnnounceList.do", "/psb/bid/getServiceBidAnnounceListNew.json"),
    "공사": ("/peb/bid/announceList.do", "/peb/bid/getAnnounceList.json"),
}

KEPCO_SITE = "https://srm.kepco.net"
KEPCO_LIST_URL = f"{KEPCO_SITE}/index.do"
KEPCO_PAGE = 100
# 낙찰방법(BidTypeKind) — 통합공고 화면의 코드 목록(2026-12-16 확인)
KEPCO_BID_TYPES = {"LimitedLowestPrice": "제한적최저가", "LowestPrice": "최저가", "QualifiedEval": "적격심사", "TotalEval": "종합낙찰제",
                   "TwoPhase": "2단계", "Nego": "협상에의한계약", "CollectivelyBid": "일괄입찰", "TotalEvalSuccess": "종합심사낙찰제"}

KWATER_SITE = "https://ebid.kwater.or.kr"
KWATER_LIST_URL = f"{KWATER_SITE}/wq/index.do?w2xPath=%2Fui%2Findex.xml"
KWATER_PAGE = 500
# 공고번호를 주소에 넣으면 사이트가 그 공고 상세 화면을 연다(12/18 실제 브라우저로 확인)
KWATER_VIEW = "/bidpblanc/bidpblancsttus/BIDBD32000002.xml"
KWATER_WORK = {"공사": "공사", "용역": "용역", "물품": "물품", "내자": "물품", "외자": "물품"}


def _dt(text) -> str | None:
    """'202612151000'·'20261215'·'2026-12-23T10:00:00.000+09:00' → '2026-12-15 10:00:00' (나라장터 칸과 같은 모양)."""
    s = re.sub(r"\D", "", str(text or ""))[:14]
    if len(s) < 8:
        return None
    s = (s + "000000")[:14]
    try:
        return datetime.strptime(s, "%Y%m%d%H%M%S").strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _num(text) -> float | None:
    try:
        return float(str(text).replace(",", "")) if str(text or "").strip() not in ("", "None") else None
    except ValueError:
        return None


def _award(contract: str | None) -> str | None:
    """계약방법 글자 → 나라장터 낙찰방법 모양(협상·규격가격동시 판정용)."""
    c = re.sub(r"\s", "", contract or "")
    if "협상" in c:
        return "협상에의한계약"
    if "동시" in c:  # 국방전자조달 '2단계경쟁(동시)' = 규격·가격 동시 제출
        return "규격가격동시입찰"
    return None


def d2b_notice(raw: dict, title_key: str, amount_key: str) -> Notice:
    contract = raw.get("cntrctMth")
    kind = raw.get("pblancSe") or ""
    return Notice(
        work_type=raw.get("busiDivs") or "용역",
        notice_no=raw.get("g2bPblancNo") or f"{raw.get('orntCode', '')}{raw.get('pblancNo', '')}",
        notice_ord=str(raw.get("g2bPblancOdr") or raw.get("pblancOdr") or "0").zfill(3),
        title=raw.get(title_key) or "(제목 없음)",
        notice_institution=raw.get("ornt"),
        demand_institution=raw.get("ornt"),
        detail_url=D2B_SITE + D2B_PAGES.get(raw.get("busiDivs") or "", D2B_PAGES["용역"])[0],
        award_method=_award(contract),
        contract_method=contract,
        bid_method=raw.get("bidStle"),
        notice_kind=kind,
        re_notice_yn="Y" if kind == "재공고" else "N",
        assigned_budget=_num(raw.get(amount_key)),
        posted_at=_dt(raw.get("pblancDate")),
        qualification_deadline=_dt(raw.get("bidPartcptRegistClosDt")),
        bid_deadline=_dt(raw.get("biddocPresentnClosDt")),
        opening_at=_dt(raw.get("opengDt")),
        raw=dict(raw),
        source=D2B,
    )


def kepco_notice(rec: dict) -> Notice:
    path = rec.get("departmentFullPath") or rec.get("departmentName") or ""
    title = (rec.get("announceName") or "").strip() or "(제목 없음)"
    work = "물품" if rec.get("rfxType") in ("ProductBid", "ReverseAuction") else ("용역" if "용역" in title else "공사")
    bid_type = KEPCO_BID_TYPES.get(rec.get("bidType") or "", rec.get("bidType"))
    return Notice(
        work_type=work,
        notice_no=rec.get("announceNo") or rec.get("id") or "",
        notice_ord="000",
        title=title,
        notice_institution=path.split()[0] if path else KEPCO,
        demand_institution=path or None,
        detail_url=KEPCO_LIST_URL,
        award_method=_award(bid_type) or bid_type,
        contract_method="역경매" if rec.get("rfxType") == "ReverseAuction" else None,
        estimated_price=_num(rec.get("presumedprice")),
        posted_at=_dt(rec.get("announceDate")),
        qualification_deadline=_dt(rec.get("endRequestDate")),
        bid_deadline=_dt(rec.get("endProposalDate")),
        bid_begin_at=_dt(rec.get("startProposalDate")),
        raw={k: v for k, v in rec.items() if v not in (None, "")},
        source=KEPCO,
    )


def kwater_notice(row: dict) -> Notice:
    contract = row.get("ctrmthdCdNm") or ""
    if "소액" in contract and "수의" not in contract:  # '소액전자' = 소액 수의 견적
        contract += "(소액수의)"
    return Notice(
        work_type=KWATER_WORK.get(row.get("cntrctDivNm") or "", "용역"),
        notice_no=row.get("tndrPbanno") or "",
        notice_ord="000",
        title=row.get("tndrPblancNm") or "(제목 없음)",
        notice_institution=KWATER,
        demand_institution=f"{KWATER} {row.get('cntrctDeptNm') or ''}".strip(),
        detail_url=(f"{KWATER_SITE}/wq/index.do?{urlencode({'w2xPath': '/ui/index.xml', 'view': KWATER_VIEW, 'tndrPbanno': row['tndrPbanno']})}"
                    if row.get("tndrPbanno") else KWATER_LIST_URL),
        contract_method=contract or None,
        assigned_budget=_num(row.get("rqestAmt")),
        posted_at=_dt(row.get("tndrPblancDe")),
        # 목록엔 마감 날짜만 있다(시각 없음) — 그날 끝까지로 본다
        bid_deadline=(_dt(row.get("tndrPblancEnddt")) or "").replace("00:00:00", "23:59:00") or None,
        raw={k: v for k, v in row.items() if v not in (None, "")},
        source=KWATER,
    )


def fetch_d2b(api: ApiConfig, begin: datetime, end: datetime) -> list[Notice]:
    # 포털 키는 인코딩·디코딩 두 모양 — 어느 쪽을 넣어도 되게 푼다(디코딩 키엔 %가 없어 그대로)
    key = unquote(os.environ.get("D2B_SERVICE_KEY", "").strip() or api.service_key)
    client = DataGoKrClient(replace(api, service_key=key, max_retries=1, retry_delays=(), num_of_rows=100))
    out: list[Notice] = []
    for operation, title_key, amount_key in D2B_LISTS:
        params = {"anmtDateBegin": begin.strftime("%Y%m%d"), "anmtDateEnd": end.strftime("%Y%m%d")}
        try:
            items = client.fetch_all_pages(D2B_API, operation, params, f"{D2B}/{operation}")
        except ApiError as err:
            if "30" in str(err) or "SERVICE_KEY_IS_NOT_REGISTERED" in str(err):
                raise ApiError(D2B, "인증키에 국방전자조달 API 활용신청이 안 돼 있음 — 공공데이터포털 '방위사업청_군수품조달정보 "
                                    "입찰공고_GW' 활용신청한 계정의 키를 D2B_SERVICE_KEY로") from err
            raise
        out += [d2b_notice(item, title_key, amount_key) for item in items]
    return out


_KEPCO_COMMON = "smartsuit.ui.etnajs.cmmn.CommonController"
_KEPCO_LIST = "smartsuit.ui.etnajs.spt.joinpublicannouncement.sp.JoinPublicAnnounceController"
_KEPCO_MENU = {"action": _KEPCO_COMMON, "method": "saveCurrentMenuCode", "data": ["JPA30500"], "type": "rpc", "tid": 1}


# 한전 요청 사이 최소 간격(초) — 11/20 해킹 사고 뒤 AI 이상행위 차단을 들였고(12/23 보도), 1초 간격으로 몰아 받던
# 12/23 저녁부터 회사 주소가 막힘(12/28 확인). 화면·목록·첨부 목록·파일 받기 모두 이 간격을 지킨다.
KEPCO_GAP = 3.0
_kepco_last = 0.0
_kepco_lock = threading.Lock()


def kepco_pace() -> None:
    global _kepco_last
    with _kepco_lock:
        wait = _kepco_last + KEPCO_GAP - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _kepco_last = time.monotonic()


def _kepco_headers(s: requests.Session, timeout: float = 30) -> dict[str, str]:
    """통합공고 화면을 열어 세션 쿠키와 보안 토큰(_csrf)을 받는다."""
    kepco_pace()
    res = s.get(KEPCO_LIST_URL, headers=_UA, timeout=timeout)
    res.raise_for_status()  # 12/28 403(접속 거부)이 '토큰 못 찾음'으로 보였음
    m = re.search(r'name="_csrf" content="([^"]+)"', res.text)
    if not m:
        raise RuntimeError("통합공고 화면에서 보안 토큰(_csrf)을 못 찾음 (사이트가 바뀌었을 수 있음)")
    return {**_UA, "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest", "X-CSRF-TOKEN": m.group(1), "Referer": KEPCO_LIST_URL}


def _kepco_call(s: requests.Session, headers: dict, action: str, method: str, arg, timeout: float = 60):
    """화면처럼 메뉴를 먼저 연 뒤 부른다 — 메뉴 없이 부르면 401."""
    kepco_pace()
    res = s.post(f"{KEPCO_SITE}/router", json=[_KEPCO_MENU, {"action": action, "method": method, "data": [arg], "type": "rpc", "tid": 2}],
                 headers=headers, timeout=timeout)
    res.raise_for_status()
    return next((r.get("result") for r in res.json() if r.get("tid") == 2), None)


def fetch_kepco(begin: datetime, end: datetime, session: requests.Session | None = None) -> list[Notice]:
    s = session or requests.Session()
    headers = _kepco_headers(s)
    out: list[Notice] = []
    for page in range(1, 60):
        result = _kepco_call(s, headers, _KEPCO_LIST, "getPageList", {
            "searchDateType": "NoticeDateTime", "searchType": "", "fromSearchDate": begin.strftime("%Y-%m-%dT00:00:00"),
            "toSearchDate": end.strftime("%Y-%m-%dT00:00:00"), "totalCount": None, "page": page,
            "start": (page - 1) * KEPCO_PAGE, "limit": KEPCO_PAGE})
        if not isinstance(result, dict) or "records" not in result:
            raise RuntimeError(f"통합공고 목록 응답 모양이 다름, 사이트가 바뀌었을 수 있음 ({str(result)[:120]})")
        out += [kepco_notice(r) for r in result["records"]]
        if len(out) >= int(result.get("total") or 0) or not result["records"]:
            break
    return out


def fetch_kwater(begin: datetime, end: datetime, session: requests.Session | None = None) -> list[Notice]:
    s = session or requests.Session()
    s.get(KWATER_LIST_URL, headers=_UA, timeout=30)
    headers = {**_UA, "X-Requested-With": "XMLHttpRequest"}
    out: list[Notice] = []
    for page in range(1, 40):
        body = {"dmaSearchData": {"tndrPblancStartDe": begin.strftime("%Y%m%d"), "tndrPblancEndDe": end.strftime("%Y%m%d"),
                                  "recordCountPerPage": str(KWATER_PAGE), "pageIndex": str(page), "imtPblancYn": "", "tndrStat": ""}}
        res = s.post(f"{KWATER_SITE}/bidpblanc/bidpblancsttus/retrievePaginatedBidPblancList.do", json=body, headers=headers, timeout=60)
        res.raise_for_status()
        data = (res.json() or {}).get("data") or {}
        if "list" not in data:
            raise RuntimeError(f"입찰공고 목록 응답 모양이 다름, 사이트가 바뀌었을 수 있음 ({res.text[:120]})")
        out += [kwater_notice(r) for r in data["list"] if r.get("tndrPbanno")]
        total = int((data.get("pagination") or {}).get("totalCount") or 0)
        if len(out) >= total or not data["list"]:
            break
    return out


def skipped(name: str) -> bool:
    """EXTSITES_SKIP(쉼표로 여러 곳)에 든 사이트는 접속하지 않는다 — 한전은 해외 연결을 막아 GitHub Actions(미국)에선 늘
    시간 초과(12/17~12/23), 12/28엔 회사 인터넷 주소도 막아(403) NAS 웹앱도 뺌."""
    return name in {s.strip() for s in os.environ.get("EXTSITES_SKIP", "").split(",") if s.strip()}


def _reason(err: Exception) -> str:
    """화면 '조회 확인 필요'에 커서를 대면 보이는 사유 — 영어 기술 오류는 짧은 한국어로(12/28 사용자)."""
    if isinstance(err, requests.HTTPError) and err.response is not None:
        code = err.response.status_code
        return f"사이트가 접속을 거부함 (HTTP {code})" if code in (401, 403) else f"사이트 오류 (HTTP {code})"
    if isinstance(err, requests.Timeout):
        return "사이트 응답 시간 초과"
    if isinstance(err, requests.ConnectionError):
        return "사이트에 연결하지 못함"
    return str(err)


def collect(api: ApiConfig, begin: datetime, end: datetime) -> tuple[list[Notice], dict[str, int], dict[str, str]]:
    """세 사이트 공고 → (공고, 사이트별 건수, 사이트별 실패·경고 사유). 하나가 실패해도 나머지는 받는다."""
    notices: list[Notice] = []
    counts: dict[str, int] = {}
    errors: dict[str, str] = {}
    jobs = ((D2B, lambda: fetch_d2b(api, begin, end)), (KEPCO, lambda: fetch_kepco(begin, end)), (KWATER, lambda: fetch_kwater(begin, end)))
    for name, job in jobs:
        if skipped(name):
            continue
        try:
            got = job()
        except (ApiError, requests.RequestException, RuntimeError, ValueError, KeyError) as err:
            log.warning("%s 공고 조회 실패 — 이 사이트만 건너뜀: %s", name, err)
            errors[name] = f"조회 실패: {_reason(err)}"[:300]
            continue
        counts[name] = len(got)
        log.info("%s 공고 조회 완료: %d건", name, len(got))
        # 하루 넘는 기간에 평일이 끼었는데 0건이면 의심 — 세 곳 모두 평일 하루 10건 넘게 올라온다(2026-12-16 확인)
        days = [(begin + timedelta(days=i)).weekday() for i in range((end - begin).days + 1)]
        if not got and end - begin >= timedelta(days=1) and any(d < 5 for d in days):
            errors[name] = "0건 (사이트 화면이 바뀌었을 수 있음)"
        notices += got
    return notices, counts, errors


_SPACE = re.compile(r"[\s\W_]+")


def link_prespecs(notices: list[Notice]) -> int:
    """나라장터 사전규격 중 다른 사이트에 본공고가 이미 올라온 것 → `linked_bid_notices`(= '본공고 게시됨'으로 빠짐).

    - 국방전자조달: 사전규격 참조번호 'PS2026UMM39791'(연도·발주기관 부호·판단번호) = 본공고 요구년도·발주기관 부호·판단번호
    - 그 밖(수자원공사 — 사전규격은 나라장터, 본공고는 자체 사이트): 공고명이 같고 기관 이름이 겹칠 때(2026-12-16: 4주 36건)
    """
    by_ref = {(n.raw.get("demandYear"), n.raw.get("orntCode"), n.raw.get("dcsNo")): n.notice_no
              for n in notices if n.source == D2B and n.raw.get("dcsNo")}
    by_title: dict[str, list[Notice]] = {}
    for n in notices:
        if n.source and n.source != D2B:
            by_title.setdefault(_SPACE.sub("", n.title), []).append(n)
    linked = 0
    for n in notices:
        if n.source or n.kind != "사전규격" or n.linked_bid_notices:
            continue
        m = re.match(r"^PS(\d{4})([A-Z0-9]{3})([0-9-]+)$", str(n.raw.get("refNo") or "").strip())
        hit = by_ref.get((m.group(1), m.group(2), m.group(3))) if m else None
        if hit is None:
            org = f"{n.notice_institution or ''} {n.demand_institution or ''}"
            hit = next((e.notice_no for e in by_title.get(_SPACE.sub("", n.title), []) if (e.notice_institution or "~") in org), None)
        if hit:
            n.linked_bid_notices = [hit]
            linked += 1
    return linked


def d2b_view_url(row: dict) -> str | None:
    """사이트 목록 줄 → 공고 상세 화면 주소(GET). 그 브라우저가 목록 화면을 먼저 열어 둬야 열림(2026-12-17 실측 —
    아니면 500). 일반 입찰(lv2Divs 1)과 공사·용역 공개수의(PEB)만 확인됨 — 지명경쟁(로그인 필요)·물품 공개수의는 None."""
    keys = ("dprtCode", "anmtNumb", "rqstDegr", "dcsnNumb", "rqstYear")
    if not all(row.get(k) for k in keys) or row.get("contMthd") == "B":
        return None
    if row.get("lv2Divs") == "1":
        path = "/pdb/bid/bidAnnounceView.do" if row.get("lv1Divs") == "PDB" else "/peb/bid/announceView.do"
        params = {"dprt_code": row["dprtCode"], "anmt_divs": row.get("anmtDivs") or "", "anmt_numb": row["anmtNumb"],
                  "rqst_degr": row["rqstDegr"], "dcsn_numb": row["dcsnNumb"], "rqst_year": row["rqstYear"]}
    elif row.get("lv2Divs") == "2" and row.get("lv1Divs") == "PEB":
        path = "/peb/openNego/openNegoPlanView.do"
        params = {"csrt_numb": row["dcsnNumb"], "negn_pldt": row.get("anmtDate") or "", "dprt_code": row["dprtCode"],
                  "ordr_year": row["rqstYear"], "negn_degr": row["rqstDegr"], "anmt_numb": row["anmtNumb"]}
    else:
        return None
    return f"{D2B_SITE}{path}?{urlencode(params)}"


# ── 국방전자조달 본공고 첨부 (로그인 없음 — 목록 JSON → 상세 화면 → downloadSes 링크, 같은 세션으로 받음) ──

def _d2b_row(session: requests.Session, work: str, number: str, day_from: str, day_to: str,
             degree: str = "", timeout: float = 15.0) -> dict | None:
    """사이트 목록 JSON에서 그 공고 줄 — 차수가 맞는 줄, 없으면 가장 큰 차수(요청 오류는 부르는 쪽이 잡음)."""
    page, listing = D2B_PAGES.get(work, D2B_PAGES["용역"])
    session.get(D2B_SITE + page, headers=_UA, timeout=timeout)
    rows = [r for r in session.post(D2B_SITE + listing, headers=_UA, timeout=timeout, data={
        "date_divs": "0", "date_from": day_from, "date_to": day_to, "numb_divs": "1", "search_numb": number, "currentPageNo": "1",
    }).json().get("list") or [] if r.get("anmtNumb") == number]
    return next((r for r in rows if str(r.get("rqstDegr")) == degree), None) or max(
        rows, key=lambda r: int(r.get("rqstDegr") or 0), default=None)


def d2b_view_for(notice_no: str, work: str | None = None, days: int = 180, timeout: float = 15.0) -> str | None:
    """공고번호(나라장터 연계번호 '2026UMM096655323'·'2026HDP00682026-22174')로 상세 주소를 찾음 — 링크를 누를 때(12/18 요청,
    예전에 수집해 목록 주소로 저장된 공고도 상세로). 업무를 모르면 세 목록을 차례로."""
    m = re.match(r"\d{4}([A-Z]{3}\d{4})", notice_no or "")
    if not m:
        return None
    today = datetime.now()
    day_from, day_to = (today - timedelta(days=days)).strftime("%Y%m%d"), today.strftime("%Y%m%d")
    s = requests.Session()
    for w in [work] * bool(work in D2B_PAGES) + [w for w in D2B_PAGES if w != work]:
        try:
            row = _d2b_row(s, w, m.group(1), day_from, day_to, timeout=timeout)
        except (requests.RequestException, ValueError) as err:
            log.debug("국방전자조달 상세 주소 찾기 실패 %s: %s", notice_no, err)
            continue
        if row:
            return d2b_view_url(row)
    return None


def d2b_attachments(session: requests.Session, notice: Notice, timeout: float = 15.0) -> list[dict[str, str]]:
    from .attachment_sources import parse_d2b_links

    raw = notice.raw or {}
    number, degree, day = raw.get("pblancNo"), str(raw.get("pblancOdr") or ""), str(raw.get("pblancDate") or "")
    if not (number and day):
        return []
    try:
        row = _d2b_row(session, notice.work_type, number, day, day, degree, timeout)
        if row is None:
            log.debug("국방전자조달 목록에 없음: %s", number)
            return []
        if view := d2b_view_url(row):  # 웹앱 공고 링크가 목록 대신 이 상세 화면으로(collect.serialize)
            raw["d2b_view"] = view
        view_url = D2B_SITE + ("/pdb/bid/bidAnnounceView.do" if row.get("lv1Divs") == "PDB" else "/peb/bid/announceView.do")
        view = session.post(view_url, headers=_UA, timeout=timeout, data={
            "dprt_code": row.get("dprtCode"), "anmt_divs": row.get("anmtDivs"), "anmt_numb": row.get("anmtNumb"),
            "rqst_degr": row.get("rqstDegr"), "dcsn_numb": row.get("dcsnNumb"), "csrt_numb": row.get("dcsnNumb"),
            "rqst_year": row.get("rqstYear"), "bsic_stat": row.get("bsicStat"), "dmst_itnb": row.get("dmstItnb"),
            "anmt_date": row.get("anmtDate"), "cont_mthd": row.get("contMthd"), "lv2Divs": row.get("lv2Divs"), "lv1Divs": row.get("lv1Divs"),
        })
        if view.status_code >= 400:
            return []
    except (requests.RequestException, ValueError) as err:
        log.debug("국방전자조달 첨부 조회 실패 %s: %s", notice.notice_no, err)
        return []
    return [
        {"seq": f"d2b{i}", "file_name": name, "url": f"{D2B_SITE}{path}",
         "ext": name.rsplit(".", 1)[-1].lower() if "." in name else "", "referer": view_url}
        for i, (name, path) in enumerate(parse_d2b_links(view.text), 1)
    ]


# ── 한국전력공사 첨부 (로그인 없음 — 공고 기본정보의 첨부 묶음 번호 → 첨부 목록 → downloadAttachment.do, 같은 세션으로 받음) ──

def kepco_attachments(session: requests.Session, notice: Notice, timeout: float = 15.0) -> list[dict[str, str]]:
    rid = (notice.raw or {}).get("id")
    if not rid:
        return []
    try:
        headers = _kepco_headers(session, timeout)
        info = _kepco_call(session, headers, "smartsuit.ui.etnajs.pro.rfx.sp.BidDetailController", "findBidBasicInfo", rid, timeout) or {}
        group = info.get("attachFileGroupId") if isinstance(info, dict) else None
        files = _kepco_call(session, headers, _KEPCO_COMMON, "getAttachments", {"groupId": group}, timeout) if group else []
    except (requests.RequestException, RuntimeError, ValueError) as err:
        log.debug("한국전력공사 첨부 조회 실패 %s: %s", notice.notice_no, err)
        return []
    return [
        {"seq": f"kepco{i}", "file_name": f.get("name") or "", "url": f"{KEPCO_SITE}/downloadAttachment.do?{urlencode({'id': f['id']})}",
         "ext": (f.get("extension") or "").lower(), "referer": KEPCO_LIST_URL, "size": f.get("size")}
        for i, f in enumerate(files if isinstance(files, list) else [], 1) if f.get("id")
    ]


def kepco_files(no: str, session: requests.Session) -> list[dict]:
    """공고번호로 한전 공고를 찾아 첨부 목록 — 웹앱이 대신 받아 줄 때(12/21 사용자: 한전 파일 주소는 사이트를 먼저 열어야 받아짐).
    받을 때도 같은 `session`으로. 못 찾으면 빈 목록."""
    now = datetime.now()
    result = _kepco_call(session, _kepco_headers(session), _KEPCO_LIST, "getPageList", {
        "searchDateType": "NoticeDateTime", "searchType": "AnnounceNo", "searchText": no,
        "fromSearchDate": (now - timedelta(days=365)).strftime("%Y-%m-%dT00:00:00"),
        "toSearchDate": (now + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00"),
        "totalCount": None, "page": 1, "start": 0, "limit": 10})
    rec = next((r for r in (result or {}).get("records") or [] if r.get("announceNo") == no), None)
    return kepco_attachments(session, kepco_notice(rec)) if rec else []
