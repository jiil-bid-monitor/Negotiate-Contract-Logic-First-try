"""경관조명 공고(동해시 추암의 여명 빛 테마파크 3단계와 같은 자격요건)에 참가했던 업체를 모아 자격 충족 후보 업체 목록을 만든다.

2026-12-10 사용자 요청 — 추암 3단계(20240219822) 낙찰 참가 3곳을 빼고, 본 공고 자격요건을 충족하는 업체 리스트업(강원 선호, 제한 없음).
**서버 PC에서 실행**한다(결과는 output/ — 저장소에 올리지 않음).

    py scripts/find_qualified_firms.py                 # 기본: 2022-01-01 ~ 어제, 물품
    py scripts/find_qualified_firms.py --from 2023-01-01 --works 물품,공사
    py scripts/find_qualified_firms.py --mail 받는주소      # 끝나면 CSV를 메일로(서버 PC .env의 SMTP_* 필요)

추암 3단계 자격요건(공고문):
  나라장터 제조 등록 LED경관조명기구 3911160501 · 조명용제어장치 3912110702 / 같은 품목 직접생산확인증명서 /
  산업디자인전문회사 환경디자인 4442 또는 종합디자인 4444 / 전기공사업 0037 / 중소기업·소상공인 확인서 / 공동수급 불허

나라장터 공개 API로는 업체별 등록 물품·업종·직접생산 여부를 바로 조회할 수 없어서, **같은 품목을 요구한 과거 공고에
정상 투찰한 업체**(그 공고의 참가자격을 갖췄던 업체)를 모은다. 공고마다 요구 품목·면허를 표시해
'추암과 같은 요건' 공고(두 품목 + 0037 + 4442/4444)에 참가한 횟수가 많은 업체부터 정렬한다.
현재 자격 유지 여부(직접생산 유효기간 등)는 직접 확인해야 한다.

순서: ① 개찰결과 목록에서 공고명이 경관·조명·빛·야간 등인 공고 → ② 공고 조회로 구매 품목에 3911160501 또는 3912110702가
있는 공고만 → ③ 면허제한(등록일 하루치 조회)으로 0037·4442·4444 요구 여부 → ④ 참가업체 → ⑤ 업체별로 묶어 CSV.
받은 공고는 output/firms_notices.jsonl에 남겨 다시 실행하면 이어서 받는다.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_bid_results import QUOTA_CODE, service_key  # noqa: E402
from fetch_nego_scores import _pick, bidders, notice_row  # noqa: E402
from find_bid_targets import LIST_OPS, windows  # noqa: E402

from nego import fields as F  # noqa: E402
from nego.http_client import ApiConfig, ApiError, ApiResultError, DataGoKrClient  # noqa: E402

PRODUCTS = {"3911160501": "LED경관조명기구", "3912110702": "조명용제어장치"}
LICENSES = {"0037": "전기공사업", "4442": "환경디자인", "4444": "종합디자인"}
TITLE_RE = re.compile(r"경관|조명|빛|야간|파사드|일루미|라이트|루미나")
EXCLUDE_BIZNO = {"2118645144", "8098701955", "3758800033"}  # 추암 3단계 참가 3곳
ADDR_KEY = re.compile(r"adrs|addr|rgn|lctn|sido", re.I)
CSV_HEAD = ["사업자등록번호", "업체명", "대표자명", "소재지(응답에 있을 때)", "같은 요건 공고 참가", "같은 품목 공고 참가",
            "1순위", "마지막 참가 개찰일", "참가 공고(공고번호·요건)"]


def digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def notice_day(row: dict) -> str:
    for k in ("rgstDt", "bidNtceDt"):
        d = digits(row.get(k))[:8]
        if len(d) == 8:
            return d
    return ""


def license_codes(client: DataGoKrClient, day: str, cache: dict) -> dict[str, set[str]]:
    """등록일 하루치 면허제한 → {공고번호: 요구 업종코드 집합(관심 코드만)}."""
    if day in cache:
        return cache[day]
    out: dict[str, set[str]] = defaultdict(set)
    try:
        rows = client.fetch_all_pages(F.BID_NOTICE_BASE_URL, F.LICENSE_LIMIT_OPERATION,
                                      {"inqryDiv": "1", "inqryBgnDt": f"{day}0000", "inqryEndDt": f"{day}2359"}, f"면허제한 {day}")
    except ApiError as err:
        if isinstance(err, ApiResultError) and err.result_code == QUOTA_CODE:
            raise
        rows = []
    for r in rows:
        text = " ".join(str(v) for v in r.values())
        for code in LICENSES:
            if re.search(rf"(?<!\d){code}(?!\d)", text):
                out[_pick(r, "bidNtceNo")].add(code)
    cache[day] = out
    return out


def mail_csv(to: str, path: Path, summary: str) -> str | None:
    """CSV를 첨부해 보냄. 보내면 None, 못 보내면 이유. SMTP_* 는 환경변수 또는 레포 .env."""
    import smtplib
    import ssl
    from email.message import EmailMessage
    try:
        from quantdocs.vault import read_env
    except Exception:  # noqa: BLE001
        read_env = lambda name: ""  # noqa: E731
    env = lambda n: (os.environ.get(n) or read_env(n) or "").strip()  # noqa: E731
    host, user, password = env("SMTP_HOST"), env("SMTP_USER"), env("SMTP_PASS")
    sender = env("SMTP_FROM") or user
    if not host or not sender:
        return "SMTP_HOST·SMTP_USER(보내는 주소)가 환경변수나 .env에 없어 메일을 보내지 않았습니다"
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = "추암 자격 후보 업체 목록", sender, to
    msg.set_content(summary + "\n\n첨부 CSV를 엑셀로 열어 보세요.")
    msg.add_attachment(path.read_bytes(), maintype="text", subtype="csv", filename=path.name)
    port = int(env("SMTP_PORT") or 587)
    try:
        if env("SMTP_SECURE").lower() in ("1", "true", "yes") or port == 465:
            with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=60) as smtp:
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=60) as smtp:
                smtp.starttls(context=ssl.create_default_context())
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as err:
        return f"메일 발송 실패: {err}"
    return None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="추암 3단계와 같은 자격요건 공고의 참가업체 모으기")
    p.add_argument("--from", dest="begin", default="2022-01-01")
    p.add_argument("--to", dest="end", default="")
    p.add_argument("--works", default="물품")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--out", default=str(ROOT / "output" / "firms_notices.jsonl"))
    p.add_argument("--sleep", type=float, default=0.2)
    p.add_argument("--mail", default="", help="끝나면 CSV를 이 주소로 메일 발송")
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    key = service_key()
    if not key:
        print("나라장터 인증키가 없습니다 — NARA_SERVICE_KEY 환경변수나 레포 루트 .env를 확인하세요.", file=sys.stderr)
        return 1
    client = DataGoKrClient(ApiConfig(service_key=key, timeout_sec=30.0, max_retries=3))
    client.config.num_of_rows = 999
    base_url = os.environ.get("SCSBID_BASE_URL", "").strip() or F.SCSBID_BASE_URL
    begin = datetime.strptime(args.begin, "%Y-%m-%d").date()
    end = datetime.strptime(args.end, "%Y-%m-%d").date() if args.end else date.today() - timedelta(days=1)
    works = [w.strip() for w in args.works.split(",") if w.strip() in LIST_OPS]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    recs = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if x.strip()] if out.exists() else []
    done = {r["no"] for r in recs}
    stopped = False
    lic_cache: dict = {}
    try:
        found: dict[str, dict] = {}
        for work in works:
            for a, b in windows(begin, end, args.days):
                rows = client.fetch_all_pages(base_url, LIST_OPS[work], {"inqryDiv": "1", "inqryBgnDt": a, "inqryEndDt": b},
                                              f"개찰결과 {work} {a[:8]}")
                for row in rows:
                    no, title = _pick(row, "bidNtceNo"), _pick(row, "bidNtceNm")
                    if no and TITLE_RE.search(title.replace(" ", "")):
                        ord_ = _pick(row, "bidNtceOrd")
                        if no not in found or found[no]["차수"] < ord_:
                            found[no] = {"업무": work, "차수": ord_, "공고명": title, "개찰일": _pick(row, "opengDt")[:16]}
                print(f"  {work} {a[:8]}~{b[:8]}: 개찰 {len(rows)}건 · 후보 공고 지금까지 {len(found)}건")
        todo = [(no, v) for no, v in found.items() if no not in done]
        print(f"\n공고명 후보 {len(found)}건 · 새로 볼 공고 {len(todo)}건")
        with out.open("a", encoding="utf-8") as f:
            for n, (no, item) in enumerate(todo, 1):
                row = notice_row(client, no, item["업무"])
                rec = {"no": no, "ord": item["차수"], "title": item["공고명"], "opened_at": item["개찰일"]}
                text = json.dumps(row, ensure_ascii=False) if row else ""
                prods = sorted(c for c in PRODUCTS if c in text)
                rec["products"] = prods
                if row and prods:
                    rec["institution"] = _pick(row, "dminsttNm", "ntceInsttNm")
                    day = notice_day(row)
                    rec["licenses"] = sorted(license_codes(client, day, lic_cache).get(no, set())) if day else []
                    rec["bidders"] = bidders(client, base_url, no, item["차수"])
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                recs.append(rec)
                if n % 20 == 0 or n == len(todo):
                    print(f"  {n}/{len(todo)} · 같은 품목 공고 {sum(1 for r in recs if r.get('bidders'))}건")
                time.sleep(args.sleep)
    except ApiResultError as err:
        if err.result_code != QUOTA_CODE:
            raise
        stopped = True
        print("\n오늘 호출 한도에 걸려 멈춥니다 — 내일 같은 명령을 다시 실행하면 이어서 받습니다.")
    except ApiError as err:
        stopped = True
        print(f"\n조회 실패로 멈춤: {str(err)[:200]} — 다시 실행하면 이어서 받습니다.")

    firms: dict[str, dict] = {}
    for rec in recs:
        if not rec.get("bidders"):
            continue
        same = len(rec["products"]) == 2 and "0037" in rec.get("licenses", []) and ({"4442", "4444"} & set(rec.get("licenses", [])))
        tag = "같은 요건" if same else "같은 품목"
        for b in rec["bidders"]:
            bz = digits(_pick(b, "prcbdrBizno"))
            if not bz or bz in EXCLUDE_BIZNO:
                continue
            rmrk = _pick(b, "rmrk")
            if rmrk and "정상" not in rmrk and not _pick(b, "opengRank"):
                continue  # 부적격·무효 등
            fm = firms.setdefault(bz, {"name": _pick(b, "prcbdrNm"), "ceo": _pick(b, "prcbdrCeoNm", "rprsntvNm"), "addr": "",
                                       "same": 0, "prod": 0, "first": 0, "last": "", "list": []})
            addr = " ".join(str(v) for k, v in b.items() if ADDR_KEY.search(k) and v)
            fm["addr"] = fm["addr"] or addr
            fm["same" if same else "prod"] += 1
            if _pick(b, "opengRank") == "1":
                fm["first"] += 1
            fm["last"] = max(fm["last"], rec.get("opened_at", ""))
            fm["list"].append(f"{rec['no']}({tag})")
    rows = sorted(firms.items(), key=lambda kv: kv[1]["last"], reverse=True)
    rows.sort(key=lambda kv: (-kv[1]["same"], -kv[1]["prod"]))
    csv_path = out.with_name("추암_자격후보업체.csv")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEAD)
        for bz, fm in rows:
            w.writerow([f"{bz[:3]}-{bz[3:5]}-{bz[5:]}", fm["name"], fm["ceo"], fm["addr"], fm["same"], fm["prod"], fm["first"],
                        fm["last"], " ".join(fm["list"])])
    n_same = sum(1 for r in recs if r.get("bidders") and len(r["products"]) == 2 and "0037" in r.get("licenses", []))
    summary = f"같은 품목 공고 {sum(1 for r in recs if r.get('bidders'))}건(그중 추암과 같은 요건 {n_same}건) · 업체 {len(rows)}곳"
    print(f"\n{summary} → {csv_path}")
    if args.mail:
        why = mail_csv(args.mail, csv_path, summary + (" (호출 한도·오류로 중간에 멈춘 결과)" if stopped else ""))
        print(why or f"메일 보냄: {args.mail}")
    return 2 if stopped else 0


if __name__ == "__main__":
    sys.exit(main())
