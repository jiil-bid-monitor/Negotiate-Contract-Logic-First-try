"""투찰내역의 개찰 결과 — 기록한 공고마다 나라장터 개찰 결과를 받아 지일 순위·1순위 업체·실제 사정률을 채운다(2026-11-06 사용자 요청).

받는 길은 추천 사정률·백테스트와 같은 `nego.bidprice.fetch_result`(예비가격 상세 → 예정가격·기초금액, 참가업체 전체 → 순위·업체·금액·투찰률).
투찰내역 쪽을 열면 결과가 없는 기록(또는 '개찰 전'·'오류'로 남은 지 1시간 지난 기록)만 받고, 한 번 채운 결과는 다시 받지 않는다 — 줄의
'결과 다시 받기'로만. 결과는 `BidLog`의 `result` 칸(서버 PC data/bid_log.json — 지일 투찰 이력, 공개 저장소 X).
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Callable

from nego.bidprice import BidResult
from nego.bidcalc import is_lowest

KST = timezone(timedelta(hours=9))
RETRY_AFTER = timedelta(hours=1)   # '개찰 전'·'오류'로 남은 기록을 다시 받아 보는 간격
MAX_PER_CALL = 8                   # 한 번에 받는 기록 수 — 공고마다 나라장터를 2~3번 부르므로 화면이 오래 멈추지 않게
WORK_TYPES = ("공사", "용역", "물품")


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text or "")


def _now() -> datetime:
    return datetime.now(KST)


def needs_fetch(entry: dict[str, Any], now: datetime | None = None) -> bool:
    """결과를 받아 볼 기록인가 — 없거나, '개찰 전'·'오류'로 남은 지 1시간이 지났으면."""
    res = entry.get("result")
    if not res:
        return True
    if res.get("status") == "완료":
        return False
    try:
        fetched = datetime.fromisoformat(res.get("fetchedAt") or "")
    except ValueError:
        return True
    return (now or _now()) - fetched >= RETRY_AFTER


def is_net_under(remark: Any) -> bool:
    """나라장터 비고 '순공사원가98%미만' — 하한선은 넘었어도 순공사원가 선 아래라 무효."""
    text = "".join(str(remark or "").split())
    return "순공사원가" in text and "미만" in text


def is_under(remark: Any) -> bool:
    """선 아래로 빠진 업체(낙찰하한선 미달·순공사원가 미만) — 21라인처럼 함께 -1, -2, …로 셈(12/28 사용자)."""
    return "미달" in str(remark or "") or is_net_under(remark)


def under_rank(bidders: list[dict[str, Any]], own: dict[str, Any] | None) -> int | None:
    """지일이 낙찰하한선 미달·순공사원가 미만이면 그런 업체 중 하한선에 가까운(금액이 큰) 순서로 -1, -2, …(투찰 업체 표와 같은 등수, 11/10)."""
    if not own or own.get("rank") is not None or own.get("amount") is None:
        return None
    under = sorted((b for b in bidders if b.get("rank") is None and is_under(b.get("remark")) and b.get("amount") is not None),
                   key=lambda b: -b["amount"])
    for i, b in enumerate(under):
        if b.get("own"):
            return -(i + 1)
    return None


def floor_price(planned: float | None, lower_rate: float | None, a_value: float | None) -> int | None:
    """낙찰하한가 = A값 + (실제 예정가격 − A값) × 하한율, 원 미만 올림(투찰내역 화면 `floorPrice`와 같은 식)."""
    if not planned or not lower_rate:
        return None
    a = float(a_value or 0)
    return int(math.ceil(a + (float(planned) - a) * float(lower_rate) / 100 - 1e-9))


def recorded_sim(bidders: list[dict[str, Any]], entry: dict[str, Any], res: dict[str, Any]) -> dict[str, Any] | None:
    """기록한 투찰금액이 지일이 실제로 낸 금액과 다르면(외주 금액으로 투찰하고 계산기 금액을 비교용으로 기록 — 11/13 사용자 요청)
    그 금액으로 투찰했다면 몇 등이었는지·낙찰하한가와 차이·1순위와 차이. 같으면 None(비교 기록 아님).

    순위 = 하한가 이상이면 1 + (순위 있는 다른 업체 중 그 금액보다 싼 곳 수), 하한가 아래면 미달 업체 중 하한가에 가까운 순서로 −N.
    지일이 실제로 낸 줄은 경쟁에서 뺌. 순공사원가 미만으로 무효된 업체가 있으면 그중 가장 비싼 금액까지는 통과가 아님."""
    bid = entry.get("bid")
    if bid is None or res.get("status") != "완료":
        return None
    own = res.get("own")
    if own and own.get("amount") is not None and abs(float(own["amount"]) - round(float(bid))) < 1:
        return None
    return simulate(bidders, entry, res, bid)


def outsource_sim(bidders: list[dict[str, Any]], entry: dict[str, Any], res: dict[str, Any]) -> dict[str, Any] | None:
    """외주 업체 추천 금액(기록의 `outsource`)으로 투찰했다면 — 웹앱 금액과 같은 셈(11/16 사용자 요청: 3억 미만 공고 외주 vs 웹앱 비교).
    지일이 그 금액으로 실제 투찰했어도 같은 셈(지일 실제 줄은 경쟁에서 빼고 그 금액을 넣음 — 결과는 실제 순위와 같음)."""
    amount = entry.get("outsource")
    if not amount or res.get("status") != "완료":
        return None
    return simulate(bidders, entry, res, amount)


def simulate(bidders: list[dict[str, Any]], entry: dict[str, Any], res: dict[str, Any], amount: float) -> dict[str, Any]:
    """그 금액으로 투찰했다면 몇 등·낙찰하한가와 차이·1순위와 차이(지일 실제 줄은 경쟁에서 뺌)."""
    bid = round(float(amount))
    own = res.get("own")
    others = [b for b in bidders if not b.get("own") and b.get("amount") is not None]
    # 최저가낙찰제(하한율 없음)는 하한선이 없고 예정가격 이하면 통과 — 가장 싼 금액을 선으로 어림하면 1위보다 싼 금액이 미달로 나옴(12/23)
    lowest = is_lowest(entry.get("awardMethod") or "") and not float(entry.get("lowerRate") or 0) >= 50
    floor = None if lowest else floor_price(res.get("plannedPrice"), entry.get("lowerRate"), res.get("aValue") if res.get("aValue") is not None else entry.get("aValue"))
    if lowest:
        planned_at = res.get("plannedPrice")
        passed = None if not planned_at else bid <= round(float(planned_at))
    elif floor is None:  # 하한가를 못 구하면 순위 있는 업체 중 가장 싼 금액을 선으로 어림
        ranked = [b["amount"] for b in others if b.get("rank") is not None]
        floor_est = min(ranked) if ranked else None
        passed = None if floor_est is None else bid >= floor_est
    else:
        passed = bid >= floor
    net_line = max((b["amount"] for b in others if b.get("rank") is None and is_net_under(b.get("remark"))), default=None)
    net = not lowest and passed is not False and net_line is not None and bid <= net_line
    if net:
        passed = False
    out: dict[str, Any] = {"amount": bid, "floor": floor, "total": len(bidders) - (1 if own else 0) + 1}
    if passed is None:
        out["rank"] = None
    elif lowest and not passed:
        out["rank"], out["over"] = None, True
    elif passed:
        out["rank"] = 1 + sum(1 for b in others if b.get("rank") is not None and b["amount"] < bid)
    else:
        under = [b for b in others if b.get("rank") is None and is_under(b.get("remark"))]
        out["rank"] = -(1 + sum(1 for b in under if b["amount"] > bid))
    if net:
        out["net"] = True
    if floor is not None:
        out["gapToFloor"] = bid - floor
    top = min((b["amount"] for b in others if b.get("rank") is not None), default=None)
    if top is not None:
        out["gapToWinner"] = bid - round(top)
    out["ownAmount"] = own.get("amount") if own else None
    out["ownRank"] = (own.get("rank") if own.get("rank") is not None else own.get("underRank")) if own else None
    planned, basis = res.get("plannedPrice"), res.get("basisAmount") or entry.get("basis")
    if planned:
        out["bidRate"] = round(bid / float(planned) * 100, 5)   # 투찰률(예정가격 대비) — 나라장터 투찰률과 같은 기준
    lower, a = entry.get("lowerRate"), float((res.get("aValue") if res.get("aValue") is not None else entry.get("aValue")) or 0)
    if basis and lower and not lowest:   # 이 금액이 낙찰하한선이 되는 사정률(투찰 업체 표 '사정률'과 같은 식)
        out["rate"] = round((a + (bid - a) / (float(lower) / 100)) / float(basis) * 100, 5)
    return out


def effective_own(res: dict[str, Any]) -> dict[str, Any] | None:
    """화면·성적표에 쓸 '지일' 줄 — 비교 기록이면 웹앱 기록 금액 기준(11/13 사용자 요청: 사정률·등수도 웹앱 투찰가 기준), 아니면 실제 투찰."""
    sim = res.get("recorded")
    if not sim:
        return res.get("own")
    rank = sim.get("rank")
    return {"rank": rank if rank is not None and rank > 0 else None, "underRank": rank if rank is not None and rank < 0 else None,
            "amount": sim.get("amount"), "rate": sim.get("bidRate"),
            "remark": "예가초과" if sim.get("over") else "순공사원가미만" if sim.get("net") else "낙찰하한선미달" if rank is not None and rank < 0 else "", "recorded": True}


def summarize(result: BidResult, entry: dict[str, Any], own_bizno: str, now: datetime | None = None) -> dict[str, Any]:
    """개찰 결과 → 화면·저장용 요약. 참가업체가 하나도 없으면 '개찰 전'."""
    out: dict[str, Any] = {"fetchedAt": (now or _now()).isoformat(timespec="seconds")}
    if result.error:
        out.update(status="오류", error=result.error)
        return out
    if not result.bidders:
        out["status"] = "개찰 전"
        return out
    rate = result.assessment_rate
    winner = result.winner
    own_digits = _digits(own_bizno)
    own = next((b for b in result.bidders if own_digits and _digits(b.bizno) == own_digits), None)
    out.update(
        status="완료",
        bidderCount=len(result.bidders),
        rankedCount=sum(1 for b in result.bidders if b.rank is not None),
        plannedPrice=result.planned_price,
        basisAmount=result.basis_amount,
        assessmentRate=rate,
        winner={"name": winner.name, "bizno": winner.bizno, "amount": winner.amount, "rate": winner.rate} if winner else None,
        own=({"rank": own.rank, "amount": own.amount, "rate": own.rate, "remark": own.remark} if own else None),
        # 투찰 업체 전부(11/10 사용자 요청 — '투찰 업체' 버튼으로 봄). BidLog가 기록 파일 밖에 따로 저장
        aValue=result.a_value,   # 하한선 계산에 넣는 A값(투찰 업체 표의 사정률·A값 뺀 투찰률 계산용, 11/10)
        bidders=[{"rank": b.rank, "name": b.name, "ceo": b.ceo, "bizno": b.bizno, "amount": b.amount, "rate": b.rate,
                  "draws": b.draws, "remark": b.remark, **({"own": True} if b is own else {})} for b in result.bidders],
    )
    if out["own"] is not None:
        out["own"]["underRank"] = under_rank(out["bidders"], out["own"])
    # 기록한 기준 사정률 − 실제 사정률(양수 = 실제보다 높게 잡음 → 하한선 통과 쪽), 지일 금액 − 1위 금액
    if rate is not None and entry.get("rate") is not None:
        out["rateDiff"] = round(float(entry["rate"]) - rate, 4)
    if own and own.amount is not None and winner and winner.amount is not None:
        out["gapToWinner"] = round(own.amount - winner.amount)
    sim = recorded_sim(out["bidders"], entry, out)
    if sim:
        out["recorded"] = sim
    osim = outsource_sim(out["bidders"], entry, out)
    if osim:
        out["outsource"] = osim
    return out


def fetch_entry(client: Any, base_url: str, entry: dict[str, Any], own_bizno: str,
                fetch: Callable[..., BidResult] | None = None) -> dict[str, Any]:
    """기록 한 줄의 개찰 결과. 업무를 모르면 공사·용역·물품 순으로 시도."""
    if fetch is None:
        from nego.bidprice import fetch_result as fetch
    works = [entry.get("workType")] if entry.get("workType") in WORK_TYPES else list(WORK_TYPES)
    last: BidResult | None = None
    for work in works:
        notice = SimpleNamespace(notice_no=entry.get("noticeNo") or "", notice_ord=entry.get("noticeOrd") or "000",
                                 title=entry.get("title") or "", work_type=work, demand_institution=entry.get("institution") or "",
                                 notice_institution="", opening_at=None, raw={})
        last = fetch(client, base_url, notice)
        if last.bidders or last.error:
            break
    return summarize(last, entry, own_bizno)


def _lookup_times(client: Any, entry: dict[str, Any]) -> dict[str, str]:
    try:
        from nego.bidcalc import notice_times
        return notice_times(client, entry.get("noticeNo") or "", entry.get("workType") or "")
    except Exception:  # noqa: BLE001 — 일시는 보조 정보라 실패해도 결과 받기는 계속
        return {}


def _needs_times(entry: dict[str, Any], status: str | None) -> bool:
    """'개찰 전'인데 투찰 마감을 아직 안 찾아본 기록(11/10 전 기록 — 새 기록은 불러올 때 둘 다 저장),
    계약방법(수의·지명 등)을 모르는 기록(11/13 — 투찰내역에 표시)."""
    return (status == "개찰 전" and "closingAt" not in entry) or "contractMethod" not in entry


def result_line(entry: dict[str, Any], res: dict[str, Any]) -> str:
    """텔레그램 한 줄 — '공고명 — 2등 / 34곳 · 1위와 120,000원 차' (비교 기록이면 웹앱 금액 기준, 투찰내역과 같음)"""
    own = effective_own(res) or {}
    rank = own.get("rank")
    total = res.get("bidderCount")
    if rank:
        what = f"{rank}등" + (f" / {total}곳" if total else "")
    elif own.get("underRank") or own.get("remark"):
        if is_net_under(own.get("remark")):
            what = "순공사원가 미달"
        else:
            what = "하한선 미달" if (own.get("underRank") or 0) < 0 or "미달" in str(own.get("remark")) else str(own.get("remark"))
    else:
        what = "지일 순위 없음" if own else "지일 참가 없음"
    gap = res.get("gapToWinner")
    if rank and rank > 1 and gap is not None and not res.get("recorded"):
        what += f" · 1위와 {abs(gap):,.0f}원 차"
    return f"• {entry.get('title') or entry.get('noticeNo')} — {what}"


def telegram_notify_for(company: str | None):
    """회사별 개찰 결과 알림 — 지일은 담당자 방(TELEGRAM_CHAT_ID), 그리다 등은 TELEGRAM_<ID>_CHAT_ID(없으면 안 보냄)."""
    if not company or company == "jiil":
        return telegram_notify
    from nego.config import company_name
    from nego.telegram import send_dev_alert

    def notify(lines: list[str]) -> None:
        text = "\n".join([f"[{company_name(company)}] 개찰 결과 {len(lines)}건", *lines, "",
                          "웹앱 투찰 계산기 › 투찰내역에서 자세히"])
        send_dev_alert(text, chat_env=f"TELEGRAM_{company.upper()}_CHAT_ID")

    return notify


def telegram_notify(lines: list[str]) -> None:
    """새 개찰 결과를 담당자 방에 한 통(11/24 사용자 — 투찰 결과는 중요해서 따로). 텔레그램 설정이 없는 곳(서버 PC 등)이면 안 보냄."""
    from nego.telegram import send_dev_alert

    text = "\n".join([f"개찰 결과 {len(lines)}건", *lines, "", "웹앱 '일정' 또는 투찰 계산기 › 투찰내역에서 자세히"])
    send_dev_alert(text, chat_env="TELEGRAM_CHAT_ID")


BIDDER_TRIES = 3  # 업체 목록 채우기 다시 받기 — 이만큼 실패(한도·장애·결과 없음)하면 그만


def _needs_bidders(log, entry: dict[str, Any]) -> bool:
    """투찰 업체 목록을 저장하기 전에 받은 '완료' 결과 — 다시 받아 목록을 채움(11/27, 개발자 탭 기준 사정률 폭 계산용)."""
    res = entry.get("result") or {}
    return res.get("status") == "완료" and int(res.get("biddersTries") or 0) < BIDDER_TRIES and log.bidders(entry["id"]) is None


def fill_results(log, client: Any, base_url: str, own_bizno: str, ids: list[str] | None = None, force: bool = False,
                 fetch: Callable[..., BidResult] | None = None,
                 times: Callable[[Any, dict[str, Any]], dict[str, str]] | None = None,
                 notify: Callable[[list[str]], Any] | None = None) -> dict[str, Any]:
    """결과가 필요한 기록을 받아 `log`에 저장. ids를 주면 그 기록만(force면 '완료'도 다시).

    예전 기록(11/10 전)은 결과가 '개찰 전'이면 공고에서 개찰 일시·투찰 마감을 찾아 함께 저장 —
    결과를 다시 받을 때(1시간)가 아니어도 바로."""
    now = _now()
    entries = log.entries()
    if ids:
        targets = [e for e in entries if e.get("id") in ids and (force or needs_fetch(e, now))]
    else:
        targets = [e for e in entries if needs_fetch(e, now) or _needs_bidders(log, e)]
    done = targets[:MAX_PER_CALL]
    lookup = times or _lookup_times
    fresh: list[str] = []  # 이번에 처음 '완료'가 된 결과 — notify로 한 번만(다시 받기는 이미 완료라 안 셈)
    for e in done:
        res = fetch_entry(client, base_url, e, own_bizno, fetch)
        old = e.get("result") or {}
        keep = old.get("status") == "완료" and res.get("status") != "완료"
        if keep:
            # 받아 둔 결과를 다시 받다 실패(한도·장애·결과 없음) — 예전 결과를 지우지 않음(지우면 다음에 '새 결과'로 알림이 또 감)
            if _needs_bidders(log, e):
                log.set_result_field(e["id"], "biddersTries", int(old.get("biddersTries") or 0) + 1)
        else:
            if res.get("status") == "완료" and old.get("status") != "완료":
                fresh.append(result_line(e, res))
            log.set_result(e["id"], res)
        if _needs_times(e, old.get("status") if keep else res.get("status")):
            log.set_times(e["id"], lookup(client, e))
    # 11/10 전에 받은 '완료' 결과 — 지일 미달 등수(-N)를 저장된 투찰 업체 목록으로 채움(목록이 없으면 '결과 다시 받기' 때)
    for e in entries:
        res = e.get("result") or {}
        own = res.get("own")
        if res.get("status") == "완료" and own and own.get("rank") is None \
                and ("underRank" not in own or (own["underRank"] is None and is_net_under(own.get("remark")))):
            bidders = log.bidders(e["id"])
            if bidders is not None:
                log.set_own_field(e["id"], "underRank", under_rank(bidders, own))
    # 비교 기록(기록 금액 ≠ 실제 투찰 금액)의 모의 순위 — 예전 결과에도, 금액을 고친 기록은 다시(11/13)
    for e in log.entries():
        res = e.get("result") or {}
        if res.get("status") != "완료" or e["id"] in {d["id"] for d in done}:
            continue
        old = res.get("recorded")
        bidders = log.bidders(e["id"])
        if bidders is None:
            continue
        sim = recorded_sim(bidders, e, res)
        if sim != old:
            log.set_result_field(e["id"], "recorded", sim)
    # 외주 금액이 빈 기록인데 지일 실제 투찰 금액이 웹앱 금액과 다르면 — 그 금액이 외주 추천 금액(11/20 사용자 요청)
    for e in log.entries():
        res = e.get("result") or {}
        own = res.get("own") or {}
        amt = own.get("amount")
        if res.get("status") == "완료" and amt and not e.get("outsource") and not e.get("outsourceAuto") \
                and e.get("bid") is not None and abs(float(amt) - float(e["bid"])) >= 1:
            log.fill_outsource(e["id"], amt)
    # 외주 금액 비교(11/16) — 개찰 뒤에 외주 금액을 넣었거나 고친 기록도
    for e in log.entries():
        res = e.get("result") or {}
        if res.get("status") != "완료" or e["id"] in {d["id"] for d in done}:
            continue
        old = res.get("outsource")
        if old is None and not e.get("outsource"):
            continue
        bidders = log.bidders(e["id"])
        if bidders is not None:
            sim = outsource_sim(bidders, e, res)
            if sim != old:
                log.set_result_field(e["id"], "outsource", sim)
    done_ids = {e["id"] for e in done}
    pending = [e for e in entries if e.get("id") not in done_ids and (not ids or e.get("id") in ids)
               and _needs_times(e, (e.get("result") or {}).get("status"))]
    for e in pending[:MAX_PER_CALL]:
        log.set_times(e["id"], lookup(client, e))
    if fresh and notify:
        try:
            notify(fresh)
        except Exception as err:  # 알림이 실패해도 결과 저장은 그대로
            print(f"개찰 결과 알림 실패: {err}")
    return {"fetched": len(done), "left": max(0, len(targets) - len(done))}
