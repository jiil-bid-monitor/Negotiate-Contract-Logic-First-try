"""지일 당선작 중 과거 사업 자료(jiil-past-contracts)에 제안요청서·과업지시서가 없는 사업을 나라장터에서 찾아 받는다.

2026-12-09 사용자 요청 — '지일 2019~2026 당선 사업 리스트'의 당선작(O) 중 자료가 빠진 5건의 기본 정보와 첨부.
**서버 PC에서 실행**한다(결과는 output/past_winners/ — 회사 자료라 저장소에 올리지 않음).

    py scripts/fetch_past_winners.py                    # 아래 TARGETS 5건 모두 찾기 + 첨부 받기
    py scripts/fetch_past_winners.py --only 평창         # 이름에 '평창'이 든 대상만
    py scripts/fetch_past_winners.py --list              # 찾기만(첨부는 안 받음) — 후보 목록 확인용
    py scripts/fetch_past_winners.py --no 20230512345-00 --label 2023_충남안전수련원   # 공고번호를 알면 바로 받기

찾는 법: 입찰공고 목록(용역·물품·공사)을 게시일 7일씩 훑되 공고명 검색어로 좁혀 받고(PPSSrch 오퍼레이션 — 안 되면 전체 목록에서
공고명으로 거름), 공고명에 낱말 묶음이 모두 들어 있으면 후보. 후보마다 공고 기본 정보(공고정보.txt)와 첨부 원본을 그대로 저장.
결과 output/past_winners/<대상>/<공고번호-차수>_<공고명>/, 후보 전체 output/past_winners/검색결과.csv.
2025년 이전(옛 나라장터) 공고는 첨부 주소가 지금은 안 열릴 수 있음 — 그러면 공고정보.txt의 나라장터 링크로 직접 받을 것.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_bid_results import QUOTA_CODE, service_key  # noqa: E402
from find_bid_targets import windows  # noqa: E402

from nego import fields as F  # noqa: E402
from nego.http_client import ApiConfig, ApiError, ApiResultError, DataGoKrClient  # noqa: E402

# (폴더 이름, 공고명 낱말 묶음(묶음마다 하나 이상 — 첫 묶음의 낱말로 나라장터에 검색), 게시일 시작, 끝)
TARGETS = [
    ("2019_달성군보건소", [["달성"], ["보건소"]], "2019-03-01", "2020-01-31"),
    ("2020_세종수학체험센터", [["수학"], ["세종"]], "2020-01-01", "2021-06-30"),
    ("2022_의성키움센터_놀이공간_조형물", [["의성"], ["키움", "놀이"]], "2021-10-01", "2022-12-31"),
    ("2023_충남_안전수련원", [["안전수련원"]], "2022-10-01", "2023-12-31"),
    ("2023_평창N파크_놀이터", [["평창"], ["N파크", "엔파크", "놀이"]], "2023-01-01", "2024-03-31"),
]
SEARCH_OPS = {w: op + "PPSSrch" for w, op in F.BID_NOTICE_OPERATIONS.items()}
INFO = [("공고번호", "bidNtceNo"), ("차수", "bidNtceOrd"), ("공고명", "bidNtceNm"), ("공고기관", "ntceInsttNm"),
        ("수요기관", "dminsttNm"), ("공고일", "bidNtceDt"), ("입찰 마감", "bidClseDt"), ("개찰", "opengDt"),
        ("배정예산", "asignBdgtAmt"), ("추정가격", "presmptPrce"), ("낙찰방법", "sucsfbidMthdNm"),
        ("계약방법", "cntrctCnclsMthdNm"), ("공고 종류", "ntceKindNm"), ("참조번호", "refNo")]


def sq(s: str) -> str:
    return re.sub(r"\s", "", s or "").upper()


def matches(title: str, groups: list[list[str]]) -> bool:
    t = sq(title)
    return all(any(sq(w) in t for w in g) for g in groups)


def safe(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\r\n\t]', "_", name).strip()[:90] or "첨부"


def search(client: DataGoKrClient, groups: list[list[str]], begin: date, end: date) -> dict[str, dict]:
    """{공고번호: 마지막 차수 행} — 업무 3종 × 7일 창. 검색 오퍼레이션이 안 되면 그 업무는 전체 목록에서 거름."""
    found: dict[str, dict] = {}
    for work, op in SEARCH_OPS.items():
        use_search = True
        for a, b in windows(begin, end, 7):
            rows: list[dict] = []
            if use_search:
                try:
                    for word in groups[0]:
                        rows += client.fetch_all_pages(F.BID_NOTICE_BASE_URL, op,
                                                       {"inqryDiv": "1", "inqryBgnDt": a, "inqryEndDt": b, "bidNtceNm": word},
                                                       f"{work} {a[:8]} '{word}'")
                except ApiResultError as err:
                    if err.result_code == QUOTA_CODE:
                        raise
                    print(f"  {work}: 검색 조회가 안 되어 전체 목록에서 거릅니다 ({str(err)[:80]})")
                    use_search = False
            if not use_search:
                rows = client.fetch_all_pages(F.BID_NOTICE_BASE_URL, F.BID_NOTICE_OPERATIONS[work],
                                              {"inqryDiv": "1", "inqryBgnDt": a, "inqryEndDt": b}, f"{work} {a[:8]}")
            for r in rows:
                no, title = str(r.get("bidNtceNo") or ""), str(r.get("bidNtceNm") or "")
                if not no or not matches(title, groups):
                    continue
                if no in found and str(found[no].get("bidNtceOrd") or "") >= str(r.get("bidNtceOrd") or ""):
                    continue
                found[no] = dict(r, _work=work)
        print(f"  {work} 끝 · 후보 지금까지 {len(found)}건")
    return found


def by_number(client: DataGoKrClient, no: str) -> dict | None:
    no = no.strip().upper().split("-")[0]
    for work, op in F.BID_NOTICE_OPERATIONS.items():
        rows = [r for r in client.fetch_all_pages(F.BID_NOTICE_BASE_URL, op, {"inqryDiv": "2", "bidNtceNo": no}, f"{work} {no}")
                if str(r.get("bidNtceNo") or "") == no]
        if rows:
            return dict(max(rows, key=lambda r: str(r.get("bidNtceOrd") or "")), _work=work)
    return None


def link(row: dict) -> str:
    return (f"https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo={row.get('bidNtceNo')}"
            f"&bidPbancOrd={row.get('bidNtceOrd') or '000'}")


def save(row: dict, folder: Path, session) -> tuple[int, list[str]]:
    from nego import attachments

    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"{k}: {row.get(f) or ''}" for k, f in INFO] + [f"업무: {row.get('_work', '')}", f"나라장터: {link(row)}",
                                                              f"상세(원래 주소): {row.get('bidNtceDtlUrl') or row.get('bidNtceUrl') or ''}"]
    atts = F.extract_attachments(row)
    if row.get("stdNtceDocUrl"):
        atts.insert(0, {"file_name": "표준공고서", "url": str(row["stdNtceDocUrl"])})
    lines.append("\n첨부:")
    got, failed = 0, []
    for att in atts:
        name, url = att.get("file_name") or "첨부", att.get("url") or ""
        lines.append(f"  {name}  {url}")
        if not url:
            continue
        try:
            data = attachments.download_bytes(session, url, timeout=90.0)
            if not Path(name).suffix:
                sniff = attachments._sniff_ext(data)
                name = f"{name}.{sniff}" if sniff else name
            (folder / safe(name)).write_bytes(data)
            got += 1
        except Exception as err:  # 첨부 하나 못 받아도 계속
            failed.append(f"{name}: {str(err)[:120]}")
    if failed:
        lines += ["\n못 받은 첨부(나라장터 링크로 직접 받을 것):"] + [f"  {x}" for x in failed]
    (folder / "공고정보.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return got, failed


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="지일 당선작 중 빠진 사업의 공고 정보·첨부 받기")
    p.add_argument("--only", default="", help="대상 폴더 이름에 이 글자가 든 것만")
    p.add_argument("--list", action="store_true", help="찾기만 하고 첨부는 안 받음")
    p.add_argument("--no", default="", help="공고번호(쉼표로 여러 개)를 바로 받기")
    p.add_argument("--label", default="직접_지정", help="--no로 받을 때 폴더 이름")
    p.add_argument("--out", default=str(ROOT / "output" / "past_winners"))
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    key = service_key()
    if not key:
        print("나라장터 인증키가 없습니다 — NARA_SERVICE_KEY 환경변수나 레포 루트 .env를 확인하세요.", file=sys.stderr)
        return 1
    import requests

    client = DataGoKrClient(ApiConfig(service_key=key, timeout_sec=30.0, max_retries=3))
    client.config.num_of_rows = 999
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    table: list[dict] = []
    try:
        jobs: list[tuple[str, dict[str, dict]]] = []
        if args.no:
            rows = {}
            for no in args.no.split(","):
                r = by_number(client, no)
                print(f"{no}: {'찾음 — ' + str(r.get('bidNtceNm')) if r else '공고를 찾지 못함'}")
                if r:
                    rows[r["bidNtceNo"]] = r
            jobs.append((args.label, rows))
        else:
            for label, groups, b, e in TARGETS:
                if args.only and args.only not in label:
                    continue
                begin, end = (datetime.strptime(x, "%Y-%m-%d").date() for x in (b, e))
                print(f"\n[{label}] 게시일 {begin} ~ {end} · 공고명에 " + " + ".join("/".join(g) for g in groups))
                found = search(client, groups, begin, min(end, date.today()))
                for r in sorted(found.values(), key=lambda r: str(r.get("bidNtceDt") or "")):
                    print(f"    {r.get('bidNtceNo')}-{r.get('bidNtceOrd')} · {str(r.get('bidNtceDt') or '')[:10]} · "
                          f"{r.get('dminsttNm') or r.get('ntceInsttNm')} · {r.get('bidNtceNm')}")
                if not found:
                    print("    후보 없음 — 기간·낱말을 바꾸거나, 공고번호를 알면 --no로 받으세요.")
                jobs.append((label, found))
        for label, found in jobs:
            for no, r in found.items():
                rec = {"대상": label, "공고번호": f"{no}-{r.get('bidNtceOrd') or ''}", "공고명": r.get("bidNtceNm"),
                       "기관": r.get("dminsttNm") or r.get("ntceInsttNm"), "공고일": str(r.get("bidNtceDt") or "")[:16],
                       "배정예산": r.get("asignBdgtAmt"), "낙찰방법": r.get("sucsfbidMthdNm"), "나라장터": link(r)}
                if not args.list:
                    folder = out / safe(label) / safe(f"{no}-{r.get('bidNtceOrd') or ''}_{r.get('bidNtceNm') or ''}")
                    got, failed = save(r, folder, session)
                    rec.update(받은첨부=got, 못받은첨부=len(failed))
                    print(f"  받음 {rec['공고번호']}: 첨부 {got}개" + (f" · 못 받음 {len(failed)}개" if failed else ""))
                    time.sleep(0.3)
                table.append(rec)
    except ApiResultError as err:
        if err.result_code != QUOTA_CODE:
            raise
        print("\n오늘 호출 한도에 걸려 멈춥니다 — 내일 다시 실행하세요(--only로 남은 대상만).")
    except ApiError as err:
        print(f"\n조회 실패로 멈춤: {str(err)[:200]}")
    if table:
        path = out / "검색결과.csv"
        cols = list(dict.fromkeys(k for r in table for k in r))
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(table)
        print(f"\n후보 {len(table)}건 → {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
