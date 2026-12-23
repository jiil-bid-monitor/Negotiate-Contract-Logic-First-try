"""투찰 계산기용 공고 조회 — 공고번호 하나로 기초금액·예비가격 범위·낙찰하한율·A값·순공사원가를 모은다.

계산(모의 추첨·예정가격·투찰금액)은 화면(webapp/static/bidcalc.js)이 한다. 여기는 나라장터에서 값만 가져온다.
- 본공고(입찰공고정보서비스): 공고명·기관·낙찰하한율(`sucsfbidLwltRate`)·낙찰자 결정기준(`sucsfbidMthdAppStd`)
- 기초금액(같은 서비스의 별도 오퍼레이션): `bssamt`·`rsrvtnPrceRngBgnRate/EndRate`·A값 항목·`bssAmtPurcnstcst`
  칸 이름은 2026-10-12 Run #94 실응답으로 확인. 단 **공고번호 조회(inqryDiv=2 + bidNtceNo)는 이 서비스에선 아직 실측 전**
  — 응답이 엉뚱한 공고를 주더라도 공고번호가 같은 행만 쓴다. 못 찾으면 화면에서 직접 입력.
"""

from __future__ import annotations

import dataclasses
import logging
import re
from typing import Callable

import requests

from . import attachments
from . import fields as F
from .http_client import ApiError, DataGoKrClient

log = logging.getLogger(__name__)

WORK_TYPES = ("공사", "용역", "물품")
# 물품 기초금액 오퍼레이션은 이름 추정(--verify에도 없음) — 없으면 그냥 못 찾음으로 끝난다
BASIS_OPERATIONS = {**F.BASIS_AMOUNT_OPERATIONS, "물품": "getBidPblancListInfoThngBsisAmount"}

# A값(적격심사 하한선 계산에서 깎지 않는 법정 비용) 항목 — 기초금액 API 칸 → 화면 이름
A_VALUE_FIELDS = {
    "npnInsrprm": "국민연금보험료",
    "mrfnHealthInsrprm": "국민건강보험료",
    "odsnLngtrmrcprInsrprm": "노인장기요양보험료",
    "rtrfundNon": "퇴직급여충당금",
    "sftyMngcst": "산업안전보건관리비",
    "sftyChckMngcst": "안전관리비",
    "qltyMngcst": "품질관리비",  # qltyMngcstAObjYn=Y일 때만 A값에 넣음
}


def _num(value) -> float | None:
    try:
        text = str(value).replace(",", "").replace("+", "").strip()
        return float(text) if text else None
    except (TypeError, ValueError):
        return None


def _latest(rows: list[dict], notice_no: str) -> dict | None:
    """공고번호가 같은 행 중 마지막 차수."""
    same = [r for r in rows if str(r.get("bidNtceNo") or "").strip() == notice_no]
    if not same:
        return None
    return max(same, key=lambda r: str(r.get("bidNtceOrd") or ""))


def notice_times(client: DataGoKrClient, notice_no: str, work_type: str = "") -> dict[str, str]:
    """공고번호 → {"openingAt": 개찰 일시(opengDt), "closingAt": 투찰 마감(bidClseDt), "contractMethod": 계약방법}, 마지막 차수.
    못 찾으면 빈 dict — 투찰내역 예전 기록 채우기용."""
    works = [work_type] if work_type in WORK_TYPES else list(WORK_TYPES)
    for wt in works:
        try:
            rows = client.fetch_all_pages(F.BID_NOTICE_BASE_URL, F.BID_NOTICE_OPERATIONS[wt],
                                          {"inqryDiv": "2", "bidNtceNo": notice_no}, f"개찰일 {notice_no}")
        except ApiError as err:
            log.info("개찰일 조회 실패 %s %s: %s", wt, notice_no, err)
            continue
        row = _latest(rows, notice_no)
        if row:
            return {"openingAt": str(row.get("opengDt") or "").strip(),
                    "closingAt": str(row.get("bidClseDt") or "").strip(),
                    "contractMethod": str(row.get("cntrctCnclsMthdNm") or "").strip()}  # 투찰내역 '수의·지명' 표시(11/13)
    return {}


def a_value(row: dict) -> tuple[float, list[dict]]:
    """기초금액 행 → (A값 합계, 항목 목록[{name, field, amount}])."""
    items = []
    for field, name in A_VALUE_FIELDS.items():
        amount = _num(row.get(field))
        if not amount:
            continue
        if field == "qltyMngcst" and str(row.get("qltyMngcstAObjYn") or "").upper() != "Y":
            continue
        items.append({"name": name, "field": field, "amount": amount})
    return sum(i["amount"] for i in items), items


def parse_basis(row: dict) -> dict:
    total, items = a_value(row)
    return {
        "basis": _num(row.get("bssamt")),
        "range_lo": _num(row.get("rsrvtnPrceRngBgnRate")),
        "range_hi": _num(row.get("rsrvtnPrceRngEndRate")),
        "a_value": total,
        "a_items": items,
        # 공사만 오는 칸. Y면 A값을 하한선 계산에 넣는 공고
        "a_applies": str(row.get("bidPrceCalclAYn") or "").upper() == "Y",
        "net_cost": _num(row.get("bssAmtPurcnstcst")),
        "basis_open_at": str(row.get("bssamtOpenDt") or ""),
    }


# 지방자치단체·교육청 — 이름에 이 낱말이 있으면 지방계약법 기관(2026-10-22 제보: 울산광역시 울산안전체험관이 '조달청'으로 나왔음).
# "경기도 …"·"정선군"·"종로구청"처럼 낱말 끝이 시·도·군·구여야 함("부산지방국토관리청"·"한국도로공사" 같은 국가기관은 안 걸림).
# 지방공기업(○○도시공사 등)은 이름으로 가리기 어려워 안 봄 — 그때는 아래 결정기준·범위 규칙으로.
_LOCAL_GOV_RE = re.compile(r"(특별시|광역시|특별자치시|특별자치도|교육청|교육지원청|[가-힣]{1,4}(?:도|시|군|구)(?:청)?)(?=\s|$|\()")


# 조달청·지방조달청(○○지방조달청) — 공고기관이 이것이고 수요기관이 따로 있으면 조달청이 대신 낸(대행) 공고
_PPS_AGENCY_RE = re.compile(r"조달청")
# 나라장터 낙찰자 결정기준(sucsfbidMthdAppStd) 문구 — 지방계약/국가계약 표시
_STD_NATIONAL_RE = re.compile(r"조달청|국가")


def judge(standard: str = "", law: tuple[str | None, str] = (None, ""), demand: str = "", notice: str = "",
          range_lo: float | None = None, range_hi: float | None = None) -> dict:
    """발주기관 최종 판단 — 적용 기준 문구·인용 법령을 기관 이름보다 먼저 본다(2026-10-23 사용자 결정).
    ① 나라장터 낙찰자 결정기준 문구('지방' → 지방, '조달청'·'국가' → 국가) ② 첨부 공고문이 인용한 법령
    ③ 수요기관·공고기관 이름(지방자치단체·교육청) ④ 변동폭 ±3% ⑤ 아니면 국가계약.
    → {method: 'mois'(행자부)/'pps'(조달청), kind: 'local'/'national', reason: 짧은 근거, note: 화면 안내 줄}"""
    demand, notice = (demand or "").strip(), (notice or "").strip()
    both = f"공고기관 {notice or '-'} · 수요기관 {demand or '-'}"

    def result(kind: str, reason: str) -> dict:
        word = "지방계약" if kind == "local" else "국가계약"
        return {"method": "mois" if kind == "local" else "pps", "kind": kind, "reason": reason,
                "note": f"{both} → {word} ({reason})"}

    std = standard or ""
    if "지방" in std:
        return result("local", f"낙찰자 결정기준 '{std}'")
    if _STD_NATIONAL_RE.search(std):
        return result("national", f"낙찰자 결정기준 '{std}'")
    kind, quote = law or (None, "")
    if kind:
        return result(kind, f"공고문 인용 법령 「{quote}」")
    local = lambda name: bool(name and _LOCAL_GOV_RE.search(name))
    if local(demand) and notice != demand and _PPS_AGENCY_RE.search(notice):
        return result("local", "적용 기준 문구 없음 — 조달청 대행 공고, 수요기관 기준")
    if local(demand):
        return result("local", "적용 기준 문구 없음 — 수요기관이 지방자치단체·교육청")
    if local(notice):
        return result("local", "적용 기준 문구 없음 — 공고기관이 지방자치단체·교육청")
    if range_lo is not None and range_hi is not None and abs(range_lo) >= 3 and abs(range_hi) >= 3:
        return result("local", "적용 기준 문구 없음 — 변동폭 ±3%")
    return result("national", "적용 기준 문구 없음 — 지방자치단체·교육청 표시 없음")


def method_reason(standard: str, range_lo: float | None, range_hi: float | None,
                  institutions: list[str] | None = None) -> tuple[str, str]:
    """예비가격 방식 — ('mois' / 'pps', 근거). 기관 이름은 [수요기관, 공고기관] 순서."""
    names = list(institutions or []) + ["", ""]
    j = judge(standard, (None, ""), names[0], names[1], range_lo, range_hi)
    return j["method"], j["reason"]


def guess_method(standard: str, range_lo: float | None, range_hi: float | None,
                 institutions: list[str] | None = None) -> str:
    return method_reason(standard, range_lo, range_hi, institutions)[0]


# 첨부 공고문에서 읽는 값 — 늘 읽는다(2026-10-23 사용자 요청). 나라장터 값이 있으면 그대로 두고 빈 칸만 채우며, 다르면 안내.
# "※ 기초금액 : 금 | 139,000,000원"(hwpx 표 칸 구분 |), "기초금액(부가세 포함): 139,000,000원" 등
# 이름표는 글자 사이 띄움·줄바꿈을 늘 허용(`_sp`) — 공고문 표가 "7) 기  초  금  액 : 금 723,349,000 원"처럼 글자를 띄워 적음
# (11/20 한국농어촌공사 R26BK01833366 — 붙여 쓴 이름표만 알아봐서 기초금액을 놓쳤음). 새 이름표를 더할 때도 `_sp`로 쓸 것.
def _sp(word: str) -> str:
    """'기초금액' → 글자마다 빈칸 허용 패턴 — 글자 사이 빈칸·줄바꿈이 있어도 같은 이름표로."""
    return r"\s*".join(re.escape(ch) for ch in word)


_BASIS_TEXT_RE = re.compile(_sp("기초금액") + r"\s*(?:\([^)]{0,20}\))?[\s|:：]*(?:금\s*)?[\s|]*([\d,]{7,})\s*원")
_RATE_TEXT_RE = re.compile(_sp("낙찰하한율") + r"([^\d]{0,15}?)(\d{2}(?:\.\d+)?)\s*%")
# 이름표와 숫자 사이에 이런 말이 끼면 다른 값(11/23 — '낙찰하한율 :\n순공사원가 98% 미만'을 하한율 98로 읽었음)
_RATE_GAP_BAD = re.compile(r"순공사원가|부가세|미만|이상|이하|초과|제외")
# 금액 바로 뒤가 이것이면 조건 문장('기초금액 100,000,000원 이상인 공사')이라 기초금액 아님(11/23)
_AMOUNT_COND_RE = re.compile(r"\s*(?:" + "|".join(_sp(w) for w in ("이상", "미만", "이하", "초과")) + ")")
# '±N% 범위' 문장은 예정가격을 정하는 문장일 때만(11/23 — '예비가격 기초조사 … ±5% 범위에서 인정'을 변동폭으로 읽었음)
_RANGE_CONTEXT_RE = re.compile(r"복수예비가격|예정가격(?:을|의)?(?:작성|결정)")
# "기초금액의 ±3%" · "기초금액 대비 ±2%" · "기초금액의 ±3퍼센트"
_RANGE_TEXT_RE = re.compile(_sp("기초금액") + r"(?:의|\s*대비)?\s*[±+\-]\s*(\d(?:\.\d+)?)\s*(?:%|퍼센트)")
# "기초금액을 기준으로 G2B 복수예비가격 작성프로그램에서 작성된 ±2% 범위내의 복수예비가격"(11/20 같은 공고) —
# 기초금액·예비가격 뒤 100자 안(숫자 % 없이)에 "±N% 범위"
_RANGE_TEXT2_RE = re.compile("(?:" + _sp("기초금액") + "|" + _sp("예비가격") + r")[^%±]{0,100}?±\s*(\d(?:\.\d+)?)\s*(?:%|퍼센트)\s*범위")

# 순공사원가 조건 — 공고문 문장 그대로 읽음(10/29 사용자 결정: 98%를 고정 조건으로 두지 않음). 예) "예정가격이 100억원 미만인
# 공사인 경우, 입찰가격을 … 순공사원가의 100분의 98 미만으로 입찰한 자는 심사대상에서 제외"
_NET_RATE_RE = re.compile(r"100\s*분의\s*(\d{2}(?:\.\d+)?)|(\d{2}(?:\.\d+)?)\s*(?:%|퍼센트)")
_NET_LIMIT_RE = re.compile(r"예정\s*가격이\s*([\d,]+(?:\.\d+)?)\s*억\s*원?\s*미만")


def net_cost_rule(text: str) -> dict | None:
    """공고문의 순공사원가 조건 → {rate(%), limit(예정가격 상한 원, 없으면 None), quote}. '순공사원가'와 '미만'이 든 문장에서
    '100분의 N'(또는 N%)을 찾는다. 못 찾으면 None — 그 공고엔 조건을 걸지 않음."""
    flat = re.sub(r"\s+", " ", text)
    for m in re.finditer(r"순\s*공\s*사\s*원\s*가", flat):
        start = max(flat.rfind(".", 0, m.start()) + 1, m.start() - 250)
        end = flat.find(".", m.end())
        end = min(end if end > 0 else len(flat), m.end() + 250)
        window = flat[start:end]
        if "미만" not in window:
            continue
        got = _NET_RATE_RE.search(flat, m.end(), end) or _NET_RATE_RE.search(window)
        rate = _num(got.group(1) or got.group(2)) if got else None
        if not rate or not 50 <= rate <= 100:
            continue
        lim = _NET_LIMIT_RE.search(window)
        limit = _num(lim.group(1)) * 100_000_000 if lim else None
        return {"rate": rate, "limit": limit, "quote": window.strip()[:300]}
    return None


# 공고문이 인용한 적용 법령·기준 — 지방계약/국가계약을 정하는 가장 직접적인 근거(2026-10-23 사용자 결정: 기관 이름보다 먼저)
_LOCAL_LAW_RE = re.compile(
    r"지방\s*자치\s*단체\s*(?:입찰\s*및\s*계약\s*집행\s*기준|를\s*당사자로\s*하는\s*계약에\s*관한\s*법률|입찰\s*시\s*낙찰자\s*결정\s*기준)"
    r"|지방\s*계약\s*법")
_NATIONAL_LAW_RE = re.compile(
    r"국가를\s*당사자로\s*하는\s*계약에\s*관한\s*법률|국가\s*계약\s*법"
    r"|공기업\s*[·ㆍ.]?\s*준정부\s*기관\s*계약\s*사무\s*규칙"
    r"|조달청\s*(?:시설\s*공사|용역|물품)?\s*(?:적격\s*심사|계약\s*심사)")
# 예정가격·낙찰자 결정 문장 근처에서 먼저 찾는다 — 공고문 다른 곳(부정당업자 제재 등)에 국가계약법이 함께 인용되는 경우가 많아서
_PRICE_WORD_RE = re.compile(r"예정\s*가격|복수\s*예비\s*가격|낙찰\s*하한율|낙찰자\s*결정")
_LAW_WINDOW = 200
# 먼저 읽을 첨부 — 공고문이 기초금액·하한율을 적는 곳
_NOTICE_FILE_RE = re.compile(r"공고")
MAX_TEXT_FILES = 3


def law_kind(text: str) -> tuple[str | None, str]:
    """공고문 원문 → ('local' / 'national' / None, 인용 법령 이름). 예정가격·낙찰 문장 근처를 먼저 보고,
    없으면 문서 전체에서 한 종류만 나올 때만 쓴다(둘 다 나오면 못 정함)."""
    flat = re.sub(r"\s+", " ", text or "")
    def found(chunk: str) -> tuple[str | None, str]:
        local, national = _LOCAL_LAW_RE.search(chunk), _NATIONAL_LAW_RE.search(chunk)
        if local and not national:
            return "local", local.group(0)
        if national and not local:
            return "national", national.group(0)
        return None, ""
    for m in _PRICE_WORD_RE.finditer(flat):
        kind, quote = found(flat[max(0, m.start() - _LAW_WINDOW):m.end() + _LAW_WINDOW])
        if kind:
            return kind, quote
    return found(flat)


def _range_sentence(text: str):
    """'… ±N% 범위' 문장 중 복수예비가격·예정가격 작성/결정 문장인 것(앞 10자 포함 — '복수예비가격'의 '예비가격'에서 시작해도)."""
    for m in _RANGE_TEXT2_RE.finditer(text):
        if _RANGE_CONTEXT_RE.search(re.sub(r"\s+", "", text[max(0, m.start() - 10):m.end()])):
            return m
    return None


def parse_notice_text(text: str) -> dict:
    """공고문 원문 → {basis, lower_rate, range_lo, range_hi, law_kind, law_quote} 중 찾은 것만."""
    out: dict = {}
    for m in _BASIS_TEXT_RE.finditer(text):
        if _AMOUNT_COND_RE.match(text, m.end()):
            continue
        amount = _num(m.group(1))
        if amount and amount >= 1_000_000:
            out["basis"] = amount
            break
    for m in _RATE_TEXT_RE.finditer(text):
        if _RATE_GAP_BAD.search(re.sub(r"\s+", "", m.group(1))):
            continue
        rate = _num(m.group(2))
        if rate and 50 <= rate < 100:
            out["lower_rate"] = rate
            break
    if m := (_RANGE_TEXT_RE.search(text) or _range_sentence(text)):
        width = _num(m.group(1))
        if width and width <= 5:
            out["range_lo"], out["range_hi"] = -width, width
    kind, quote = law_kind(text)
    if kind:
        out["law_kind"], out["law_quote"] = kind, quote
    if rule := net_cost_rule(text):
        out["net_rule"] = rule
    return out


_DOC_KEYS = ("basis", "lower_rate", "range_lo", "range_hi", "law_kind", "law_quote", "net_rule")


def _read_notice_docs(notice: dict, out: dict, fetch: Callable) -> None:
    """첨부 공고문을 늘 읽어(파일명에 '공고'가 든 것부터, 최대 3개) 빈 칸을 채우고, 나라장터 값과 다르면 안내 줄을 남긴다."""
    files = F.extract_attachments(notice)
    files.sort(key=lambda a: not _NOTICE_FILE_RE.search(a.get("file_name", "")))
    session = requests.Session()
    doc: dict = {}
    for att in files[:MAX_TEXT_FILES]:
        try:
            result = fetch(session, att, timeout=30.0)
        except Exception as err:  # 첨부 하나 못 읽어도 불러오기는 계속
            log.info("계산기 첨부 읽기 실패 %s: %s", att.get("file_name"), err)
            continue
        if not result.ok or not result.text:
            continue
        name = att.get("file_name") or "공고문"
        for k, v in parse_notice_text(result.text).items():
            doc.setdefault(k, (v, name))
        if all(k in doc for k in ("basis", "lower_rate", "range_lo", "law_kind")):
            break
    out["doc_read"] = bool(files)
    if "law_kind" in doc:
        out["law_kind"], out["law_quote"] = doc["law_kind"][0], doc["law_quote"][0]
        out["law_file"] = doc["law_kind"][1]
    if "net_rule" in doc:
        out["net_rule"] = {**doc["net_rule"][0], "file": doc["net_rule"][1]}
    filled, differ = [], []
    for k in ("basis", "lower_rate", "range_lo"):
        if k not in doc:
            continue
        value, name = doc[k]
        if out.get(k) is None:
            out[k] = value
            if k == "range_lo":
                out["range_hi"] = doc["range_hi"][0]
            filled.append((k, name))
        elif abs(out[k] - value) > 1e-6:
            differ.append((k, name, out[k], value))
    for k, name in filled:
        if k == "basis":
            out["basis_source"] = f"첨부 {name}"
        out["notes"].append(f"{_FIELD_NAMES[k]}: 나라장터에 없어 첨부 '{name}'에서 읽음 — 원문과 확인하세요")
    for k, name, api, text in differ:
        out["notes"].append(f"{_FIELD_NAMES[k]}: 나라장터 {_fmt(api)} · 첨부 '{name}' {_fmt(text)} — 서로 다름, 나라장터 값을 씀(원문 확인)")


_RFP_FILE_RE = re.compile(r"제안\s*요청|과업\s*지시|공고")
MAX_NEGO_FILES = 5


def _read_nego_rule(notice: dict, out: dict, fetch: Callable) -> None:
    """협상 공고 — 제안요청서의 입찰가격 평정산식을 읽어 가격 점수표 자료를 붙임(11/12 사용자 요청).
    제안요청서·과업지시서·공고 이름의 첨부부터 최대 5개, 식을 찾으면 멈춤."""
    from . import negoprice

    files = F.extract_attachments(notice)
    files.sort(key=lambda a: (not re.search(r"제안\s*요청", a.get("file_name", "")), not _RFP_FILE_RE.search(a.get("file_name", ""))))
    session = requests.Session()
    rule = None
    for att in files[:MAX_NEGO_FILES]:
        try:
            result = fetch(session, att, timeout=30.0)
        except Exception as err:  # 첨부 하나 못 읽어도 계속
            log.info("계산기 협상 첨부 읽기 실패 %s: %s", att.get("file_name"), err)
            continue
        if result.ok and result.text and (rule := negoprice.parse_rule(result.text)):
            rule["file"] = att.get("file_name") or "제안요청서"
            break
    base, base_src = out.get("basis"), "기초금액"
    if base is None and out.get("est_price"):
        base, base_src = round(out["est_price"] * 1.1), "추정가격 × 1.1(부가세 포함)"
    out["nego"] = {"rule": rule or {**negoprice.DEFAULT, "found": [], "kind": "", "base": "예정가격", "quote": "", "file": ""},
                   "rule_found": rule is not None, "base": base, "base_source": base_src if base else ""}
    if rule is None:
        out["notes"].append("협상 공고 — 제안요청서에서 입찰가격 평정산식을 찾지 못해 지방계약 기본 식(80%·70%)으로 점수표를 그림, 제안요청서 확인")


def _fmt(v: float) -> str:
    return f"{v:,.0f}" if abs(v) >= 1000 else f"{v:g}"


_FIELD_NAMES = {"basis": "기초금액", "lower_rate": "낙찰하한율", "range_lo": "변동폭"}


def _notice_day(notice: dict) -> str | None:
    """공고 등록일(YYYYMMDD) — 면허제한 API는 공고번호로 못 찾고 등록일 범위로만 조회된다."""
    for key in ("rgstDt", "bidNtceDt"):
        digits = re.sub(r"\D", "", str(notice.get(key) or ""))
        if len(digits) >= 8:
            return digits[:8]
    return None


def license_rows(client: DataGoKrClient, notice: dict, notice_no: str, notice_ord: str) -> list[dict]:
    """면허제한 응답 행(이 공고만) — 실패하면 빈 목록.

    이 오퍼레이션은 공고번호 조회(inqryDiv=2)를 받지 않는다(2026-10-15 실측: resultCode=08 필수값 입력 에러).
    수집과 같이 inqryDiv=1 + 등록일 하루치로 받고 공고번호로 거른다."""
    day = _notice_day(notice)
    if not day:
        return []
    params = {"inqryDiv": "1", "inqryBgnDt": f"{day}0000", "inqryEndDt": f"{day}2359"}
    try:
        rows = client.fetch_all_pages(F.BID_NOTICE_BASE_URL, F.LICENSE_LIMIT_OPERATION, params, "계산기 면허제한")
    except ApiError as err:
        log.info("계산기 면허제한 조회 실패 %s: %s", notice_no, err)
        return []
    rows = [r for r in rows if str(r.get("bidNtceNo") or "").strip() == notice_no]
    if notice_ord:
        rows = [r for r in rows if str(r.get("bidNtceOrd") or "") in ("", notice_ord)] or rows
    return rows


def _licenses(client: DataGoKrClient, notice: dict, notice_no: str, notice_ord: str) -> list[str]:
    """면허제한 업종 이름(21라인 '업종제한' 칸) — 실패하면 빈 목록."""
    return license_names(license_rows(client, notice, notice_no, notice_ord))


def license_names(rows: list[dict]) -> list[str]:
    names: list[str] = []
    for r in rows:
        name = str(r.get("lcnsLmtNm") or "").split("/")[0].strip()
        if name and name not in names:
            names.append(name)
    return names


def lookup(client: DataGoKrClient, notice_no: str, fetch: Callable = attachments.fetch_attachment_text) -> dict:
    """공고번호 → 계산기 입력값. 못 찾은 칸은 None, 이유는 notes에."""
    notice_no = notice_no.strip().upper()
    if "-" in notice_no:  # "R26BK01744201-001"처럼 차수까지 붙여 넣은 경우
        notice_no = notice_no.split("-")[0]
    out: dict = {"notice_no": notice_no, "notes": []}
    params = {"inqryDiv": "2", "bidNtceNo": notice_no}

    notice, work_type, failed = None, None, 0
    for wt in WORK_TYPES:
        try:
            rows = client.fetch_all_pages(F.BID_NOTICE_BASE_URL, F.BID_NOTICE_OPERATIONS[wt], params, f"계산기 공고/{wt}")
        except ApiError as err:
            log.info("계산기 공고 조회 실패 %s %s: %s", wt, notice_no, err)
            failed += 1
            continue
        notice = _latest(rows, notice_no)
        if notice:
            work_type = wt
            break
    if notice:
        out.update({
            "notice_ord": str(notice.get("bidNtceOrd") or ""),
            # 개찰 일시(11/10 사용자 요청 — 투찰내역 '개찰 전' 줄에 붉게)
            "opening_at": str(notice.get("opengDt") or "").strip(),
            "closing_at": str(notice.get("bidClseDt") or "").strip(),   # 투찰(입찰서 제출) 마감
            "title": str(notice.get("bidNtceNm") or ""),
            "institution": str(notice.get("dminsttNm") or notice.get("ntceInsttNm") or ""),
            "notice_institution": str(notice.get("ntceInsttNm") or ""),
            "demand_institution": str(notice.get("dminsttNm") or ""),
            # 예가방법(단일예가·복수예가·비예가) — 복수예가가 아니면 예비가격 추첨이 없는 공고
            "price_method": str(notice.get("prearngPrceDcsnMthdNm") or ""),
            "work_type": work_type,
            "lower_rate": _num(notice.get("sucsfbidLwltRate")),
            "standard": str(notice.get("sucsfbidMthdAppStd") or ""),
            "award_method": str(notice.get("sucsfbidMthdNm") or ""),
            "contract_method": str(notice.get("cntrctCnclsMthdNm") or ""),
            "est_price": _num(notice.get("presmptPrce")),
            "price_count": _num(notice.get("totPrdprcNum")),
            # 지역제한 입찰 소재지 판단기준 — 차 있으면 지역제한 입찰(추천 칸 경쟁 규모 가늠에 씀, 10/29)
            "region_limited": bool(str(notice.get("rgnLmtBidLocplcJdgmBssNm") or "").strip()),
        })
    else:
        out["notes"].append("공고를 찾지 못함 — 공고번호를 확인하거나 값을 직접 입력하세요")
    # 화면이 오입력(found=False)과 나라장터 조회 실패(lookup_error — 공고 조회가 전부 오류)를 구분해 경고
    out["found"] = notice is not None
    out["lookup_error"] = notice is None and failed == len(WORK_TYPES)

    if notice:
        out["licenses"] = _licenses(client, notice, notice_no, out.get("notice_ord", ""))

    basis_row = None
    for wt in ([work_type] if work_type else []) + [w for w in WORK_TYPES if w != work_type]:
        op = BASIS_OPERATIONS.get(wt)
        if not op:
            continue
        try:
            rows = client.fetch_all_pages(F.BID_NOTICE_BASE_URL, op, params, f"계산기 기초금액/{wt}")
        except ApiError as err:
            log.info("계산기 기초금액 조회 실패 %s %s: %s", wt, notice_no, err)
            continue
        basis_row = _latest(rows, notice_no)
        if basis_row:
            break
    if basis_row:
        out.update(parse_basis(basis_row))
        out["basis_source"] = "나라장터 기초금액"
    if notice:
        _read_notice_docs(notice, out, fetch)
        if "협상" in out.get("award_method", ""):
            _read_nego_rule(notice, out, fetch)
    if out.get("basis") is None:
        out["notes"].append("기초금액을 나라장터·첨부 공고문에서 찾지 못함 (아직 비공개일 수 있음) — 직접 입력하세요")
    lowest = is_lowest(f"{out.get('award_method', '')} {out.get('standard', '')}")   # 최저가낙찰제는 하한율이 없는 게 정상
    if notice and out.get("lower_rate") is None and "nego" not in out and not lowest:
        out["notes"].append("낙찰하한율을 나라장터·첨부 공고문에서 찾지 못함 — 협상·최저가 등 하한율 방식이 아닐 수 있음")
    if notice and out.get("range_lo") is None and "nego" not in out:
        out["notes"].append("변동폭을 나라장터·첨부 공고문에서 찾지 못함 — 공고문 확인 후 직접 입력하세요")
    if rule := out.get("net_rule"):
        limit = f"예정가격 {rule['limit'] / 100_000_000:g}억 원 미만이면 · " if rule.get("limit") else ""
        out["notes"].append(f"순공사원가 조건: {limit}순공사원가의 {rule['rate']:g}% 미만 투찰은 제외 (첨부 '{rule['file']}')")
    elif out.get("net_cost") and out.get("doc_read"):
        out["notes"].append("순공사원가 금액은 있으나 공고문에서 순공사원가 조건 문장을 찾지 못함 — 조건 없이 계산, 공고문 확인")

    j = judge(out.get("standard", ""), (out.get("law_kind"), out.get("law_quote", "")),
              out.get("demand_institution", ""), out.get("notice_institution", ""), out.get("range_lo"), out.get("range_hi"))
    out["method"], out["method_reason"] = j["method"], j["reason"]
    if notice:
        out["agency"], out["agency_note"] = j["kind"], j["note"]
    return out


def is_lowest(text: str) -> bool:
    """최저가낙찰제(하한선 없음)인가 — 하한율이 있는 '제한적최저가'는 아님."""
    return "최저가" in "".join(str(text or "").split()).replace("제한적최저가", "")


def make_client(api_config) -> DataGoKrClient:
    """화면에서 기다리는 조회라 재시도를 줄인 클라이언트."""
    return DataGoKrClient(dataclasses.replace(api_config, max_retries=1, max_pages=5))
