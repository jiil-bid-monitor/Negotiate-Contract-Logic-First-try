"""강원·충북·충남 지역제한 건축 공사 공고의 발주 부서 정리(2026-01-01 게시분부터) — 낙찰 업체 조사의 첫 단계.

2026-12-14 사용자 요청 — 강원·충청 지역 건축 공사 입찰에서 낙찰된 업체를 조사하기 전에, 공고마다 발주 부서를 먼저 정리.
사용자 결정: 2026-01-01 게시 공고부터 · 공고명 낱말로 건축 공사 판단 · 강원·충북·충남(대전·세종 제외) · 지역은 참가 지역제한으로 판단.
**서버 PC에서 실행**(.env의 NARA_SERVICE_KEY). 결과는 output/ — 저장소에 올리지 않음.

    py scripts/region_build_orders.py              # 공고 모으기 → 담당자·전화·이메일까지
    py scripts/region_build_orders.py --contract   # 계약정보도 조회(12/14 첫 실행에서 공사 공고 계약을 못 찾음 — 시험용)

① 공사 공고 목록(게시일 2026-01-01 ~ 오늘, 7일씩)에서 공고명에 건축 낱말(BUILD_WORDS)이 들고 보수·소규모 낱말(MINOR_WORDS)이 없는 공고,
   전기·통신·소방·기계 등 다른 공종으로 나눈 공고(OTHER_TRADES)는 뺌, 같은 공고는 마지막 차수만
② 참가가능지역(지역제한)이 강원·충북·충남인 공고만
③ 공고마다 계약과정 통합공개 → 계약정보: 계약기관·계약 담당부서·계약업체·계약금액·계약일(계약 전이면 빈칸)
결과 output/강원충청_건축공사_발주부서.xlsx(시트 '발주처별'(영업용 — 수요기관마다 담당자·전화·이메일, 첫 시트)·'공고별'·'부서별'), 진행 기록 output/region_build_orders.jsonl.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_bid_results import QUOTA_CODE, service_key  # noqa: E402
from find_bid_targets import windows  # noqa: E402

from nego import fields as F  # noqa: E402
from nego.http_client import ApiConfig, ApiError, DataGoKrClient  # noqa: E402

OUT = ROOT / "output"
XLSX = OUT / "강원충청_건축공사_발주부서.xlsx"
LOG = OUT / "region_build_orders.jsonl"

POSTED_FROM = date(2026, 1, 1)   # 사용자: 2026-01-01 게시 공고부터
# 가구 영업 대상(사용자 12/14): 새 건물이 생기거나 실내를 통째로 바꾸는 공사 — 규모 제한 없음
BUILD_WORDS = ("신축", "증축", "증개축", "건립", "재건축", "리모델링")
MINOR_WORDS = re.compile("방수|도장|지붕|외벽|창호|화장실|승강기|엘리베이터|석면|내진|철거|옹벽|배수|포장|주차|펜스|울타리|비가림|데크|"
                         "창고|축사|저장고|하우스|담장|정비|보수|교체|단열|그린리모델링|외부|옥상|냉난방|LED|태양광|캐노피|쉼터|정자|경로당")
# 다른 공종 공고 — 괄호·대괄호·밑줄 표시('[전기]'·'(소방공사)'·'_전기') 또는 '통신 공사'·'기계설비공사' 낱말(띄어쓰기 무시).
# 같은 이름에 '건축'이 있으면('(건축,기계)') 건축 공사로 남김(12/14 첫 결과 818건 중 106건이 다른 공종이었음)
OTHER_TRADES = re.compile(r"[\[(_](?:부대)?(?:전기|통신|정보통신|소방|소방시설|기계|기계설비|설비|조경|토목|철거|석면)(?:공사)?[\])]?|"
                          r"(?:전기|통신|정보통신|소방|소방시설|기계설비|조경|토목)공사")
REGIONS = {"강원": ("강원",), "충북": ("충청북도", "충북"), "충남": ("충청남도", "충남")}

INTG_BASE = "https://apis.data.go.kr/1230000/ao/CntrctProcssIntgOpenService"
INTG_OP = "getCntrctProcssIntgOpenServc"
CNTRCT_BASE = "https://apis.data.go.kr/1230000/ao/CntrctInfoService"
CNTRCT_OP = "getCntrctInfoListCnstwk"


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def is_build(title: str) -> bool:
    t = norm(title)
    return any(w in t for w in BUILD_WORDS) and not (OTHER_TRADES.search(t) and "건축" not in t) and not MINOR_WORDS.search(t)


def region_of(names: list[str]) -> str:
    """참가가능지역 이름들 → '강원'·'충북'·'충남'(여럿이면 '·'로), 대상 밖이면 ''."""
    hit = []
    for key, heads in REGIONS.items():
        if any(norm(n).startswith(h) for n in names for h in heads):
            hit.append(key)
    return "·".join(hit)


def notices(client: DataGoKrClient) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for b, e in windows(POSTED_FROM, date.today(), 7):
        rows = client.fetch_all_pages(F.BID_NOTICE_BASE_URL, F.BID_NOTICE_OPERATIONS["공사"],
                                      {"inqryDiv": "1", "inqryBgnDt": b, "inqryEndDt": e}, "공사 공고")
        for r in rows:
            no, title = str(r.get("bidNtceNo") or "").strip(), str(r.get("bidNtceNm") or "").strip()
            if not no or not is_build(title):
                continue
            ord_ = str(r.get("bidNtceOrd") or "").strip()
            if no in out and out[no]["차수"] >= ord_:
                continue
            dept = {k: str(v) for k, v in r.items() if re.search(r"dept|Dept", k) and v}  # 공고 응답에 부서 칸이 있으면 그대로
            out[no] = {"공고번호": no, "차수": ord_, "공고명": title, "개찰일": str(r.get("opengDt") or "")[:16],
                       "공고기관": str(r.get("ntceInsttNm") or ""), "수요기관": str(r.get("dminsttNm") or ""),
                       "추정가격": str(r.get("presmptPrce") or ""),
                       "담당자": str(r.get("ntceInsttOfclNm") or ""),
                       "담당자 전화": str(r.get("ntceInsttOfclTelNo") or ""),
                       "담당자 이메일": str(r.get("ntceInsttOfclEmailAdrs") or ""),
                       "공고 부서 칸": json.dumps(dept, ensure_ascii=False) if dept else ""}
        print(f"  공고 {b[:8]}~{e[:8]}: 누적 {len(out)}건", flush=True)
    return out


def regions(client: DataGoKrClient) -> dict[str, list[str]]:
    by: dict[str, list[str]] = defaultdict(list)
    for b, e in windows(POSTED_FROM, date.today(), 7):
        for r in client.fetch_all_pages(F.BID_NOTICE_BASE_URL, F.REGION_LIMIT_OPERATION,
                                        {"inqryDiv": "1", "inqryBgnDt": b, "inqryEndDt": e}, "참가가능지역"):
            no, name = str(r.get("bidNtceNo") or "").strip(), str(r.get("prtcptPsblRgnNm") or "").strip()
            if no and name:
                by[no].append(name)
    return by


def contract(client: DataGoKrClient, no: str) -> dict[str, str]:
    """공고 → 계약정보(계약 전이면 빈 값). 통합공개의 계약번호로 계약정보를 한 번에 찾음."""
    refs = []
    for r in client.fetch_all_pages(INTG_BASE, INTG_OP, {"inqryDiv": "1", "bidNtceNo": no}, "계약과정통합공개"):
        for entry in re.findall(r"\[([^\]]*)\]", str(r.get("cntrctInfoList") or "")):
            parts = entry.split("^")  # [순번^계약번호^계약명^계약기관^수요기관^방법^금액^계약일]
            if len(parts) >= 8 and parts[1].strip():
                refs.append(parts)
    if not refs:
        return {}
    last = refs[-1]
    row = {}
    for key in ("untyCntrctNo", "dcsnCntrctNo"):
        got = client.fetch_all_pages(CNTRCT_BASE, CNTRCT_OP, {"inqryDiv": "2", key: last[1].strip()}, "계약정보")
        if got:
            row = got[-1]
            break
    corp = str(row.get("corpList") or "")
    names = [p.split("^")[3].strip() for p in re.findall(r"\[([^\]]*)\]", corp) if len(p.split("^")) > 3]
    return {"계약기관": str(row.get("cntrctInsttNm") or last[3]).strip(),
            "계약 담당부서": str(row.get("cntrctInsttChrgDeptNm") or "").strip(),
            "계약업체": ", ".join(names) or corp[:80],
            "계약금액": str(row.get("thtmCntrctAmt") or row.get("totCntrctAmt") or last[6]).strip(),
            "계약일": str(row.get("cntrctDate") or row.get("cntrctCnclsDate") or last[7]).strip()[:10],
            "계약업체 원문": corp[:300]}


def is_proxy(r: dict) -> bool:
    """공고를 다른 기관(조달청 등)이 대신 낸 공고인지 — 그때 담당자는 수요기관 사람이 아님."""
    a, b = norm(r.get("공고기관", "")), norm(r.get("수요기관", ""))
    return bool(a and b and a != b and ("조달청" in a or not (a in b or b in a)))


def write_xlsx(rows: list[dict]) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws0 = wb.active
    ws0.title = "발주처별"
    head0 = ["지역", "수요기관", "공고기관", "담당자", "담당자 전화", "담당자 이메일", "공고 수", "최근 공고명", "최근 개찰일", "최근 공고번호"]
    ws0.append(head0)
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        groups[(r["지역"], r["수요기관"] or r["공고기관"])].append(r)
    for (reg, inst), items in sorted(groups.items(), key=lambda x: (x[0][0], -len(x[1]), x[0][1])):
        items.sort(key=lambda x: x["개찰일"], reverse=True)
        last = items[0]
        # 조달청·다른 기관이 대행한 공고의 담당자는 그 대행 기관 사람 — 수요기관이 직접 낸 공고의 담당자를 먼저
        direct = [x for x in items if not is_proxy(x)] or items
        tels = list(dict.fromkeys(x.get("담당자 전화", "") for x in direct if x.get("담당자 전화")))
        names = list(dict.fromkeys(x.get("담당자", "") for x in direct if x.get("담당자")))
        mails = list(dict.fromkeys(x.get("담당자 이메일", "") for x in direct if x.get("담당자 이메일")))
        if direct is items and any(is_proxy(x) for x in items):
            names = [f"{n}(대행: {items[0]['공고기관']})" for n in names[:1]] + names[1:]
        ws0.append([reg, inst, last["공고기관"], ", ".join(names[:3]), ", ".join(tels[:3]), ", ".join(mails[:2]), len(items),
                    last["공고명"], last["개찰일"], last["공고번호"]])
    ws = wb.create_sheet("공고별")
    cols = ["지역", "수요기관", "공고기관", "담당자", "담당자 전화", "담당자 이메일", "공고번호", "공고명", "개찰일", "계약기관", "계약 담당부서", "계약업체",
            "계약금액", "계약일", "추정가격", "참가가능지역", "공고 부서 칸", "계약업체 원문"]
    ws.append(cols)
    for r in sorted(rows, key=lambda x: (x["지역"], x["수요기관"], x["개찰일"])):
        ws.append([r.get(c, "") for c in cols])
    by = Counter((r["지역"], r["수요기관"], r.get("계약 담당부서", "")) for r in rows)
    ws2 = wb.create_sheet("부서별")
    ws2.append(["지역", "수요기관", "계약 담당부서", "공고 수"])
    for (reg, inst, dept), n in sorted(by.items(), key=lambda x: (x[0][0], -x[1], x[0][1])):
        ws2.append([reg, inst, dept, n])
    for sh in (ws0, ws, ws2):
        for c in sh[1]:
            c.font = Font(bold=True)
            c.fill = PatternFill("solid", fgColor="EFEFEF")
        sh.freeze_panes = "A2"
    OUT.mkdir(exist_ok=True)
    wb.save(XLSX)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--contract", action="store_true", help="계약정보도 조회(공사 공고에서 계약을 못 찾았음 — 시험용)")
    a = ap.parse_args(argv)
    a.no_contract = not a.contract
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    key = service_key()
    if not key:
        print("NARA_SERVICE_KEY가 없습니다(.env).")
        return 2
    client = DataGoKrClient(ApiConfig(service_key=key, timeout_sec=30.0, max_retries=3))
    done = {}
    if LOG.exists():
        for line in LOG.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                done[d["공고번호"]] = d
    try:
        print("① 공사 공고 모으기", flush=True)
        found = notices(client)
        print(f"   건축 낱말 공고 {len(found)}건 · ② 참가가능지역", flush=True)
        reg = regions(client)
    except ApiError as err:
        print(f"나라장터 조회 실패: {err}" + (" (하루 한도 — 내일 다시)" if QUOTA_CODE in str(err) else ""))
        return 1
    targets = []
    for no, n in found.items():
        r = region_of(reg.get(no, []))
        if r:
            targets.append({**n, "지역": r, "참가가능지역": ", ".join(dict.fromkeys(reg.get(no, [])))})
    print(f"   강원·충북·충남 지역제한 {len(targets)}건", flush=True)
    rows = []
    with LOG.open("a", encoding="utf-8") as log:
        for i, t in enumerate(targets, 1):
            old = done.get(t["공고번호"])
            if old and (a.no_contract or old.get("계약 확인")):
                rows.append({**t, **{k: v for k, v in old.items() if k not in t}})
                continue
            info: dict[str, str] = {}
            if not a.no_contract:
                try:
                    info = contract(client, t["공고번호"])
                except ApiError as err:
                    if QUOTA_CODE in str(err):
                        print("하루 한도 — 계약정보는 여기까지, 남은 공고는 계약정보 없이 결과에 넣음(내일 다시 실행하면 이어서)")
                        rows.extend({**x, **{k: v for k, v in done.get(x["공고번호"], {}).items() if k not in x}}
                                    for x in targets[i - 1:])
                        break
                    info = {"계약 담당부서": f"(조회 실패: {str(err)[:40]})"}
            row = {**t, **info, "계약 확인": bool(info.get("계약일")) and not a.no_contract}
            rows.append(row)
            log.write(json.dumps(row, ensure_ascii=False) + "\n")
            if i % 20 == 0:
                print(f"   ③ 계약정보 {i}/{len(targets)}", flush=True)
    write_xlsx(rows)
    print(f"끝: {len(rows)}건 → {XLSX}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
