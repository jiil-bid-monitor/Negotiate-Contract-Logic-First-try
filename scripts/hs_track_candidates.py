"""화성 산업안전 문화공간 공모 — 정량평가 실적 후보(사내 검색 요청서 2번) 뽑기 (2026-12-14 사용자 요청).

요청 기준: 공고일 기준 최근 5년 이내 완료 · 건당 5,000만원 이상(부가세 포함) · 유사 용역(CPTED 등 공간특화 디자인·설계 용역 포함).
회사 실적은 정량평가서와 같은 자료(잠금 묶음 실적목록 + jiil-quant-docs 폴더의 공사수주현황 엑셀, quantdocs.vault.load_company)에서 읽음.
**서버 PC에서 실행**(.env QUANT_VAULT_PASSPHRASE). 결과는 output/화성_실적후보.csv(회사 자료 — 저장소에 올리지 않음).

    py scripts/hs_track_candidates.py                       # 공고일 2026-12-10
    py scripts/hs_track_candidates.py --notice-date 2026-12-08

거르는 법: 준공일이 공고일 전 5년 안 → 계약금액 5,000만원 이상(부가세 '별도'로 적힌 실적은 ×1.1로 비교) →
용역이거나 사업명에 설계·디자인·기본계획·CPTED·공간·경관·조경·조형물·추모·기념 낱말. 물품·공사(제작·설치)는
'유사 용역' 칸에 '용역 아님'으로 표시하고 남김(화성시가 판단). 최종 인정 여부는 화성시 판단.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OUT = ROOT / "output" / "화성_실적후보.csv"
SIMILAR = re.compile(r"설계|디자인|기본계획|CPTED|셉테드|안심|범죄예방|공간|경관|조경|조형물|추모|기념|공원|광장|보행")


def as_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    m = re.search(r"(\d{4})\D+(\d{1,2})\D+(\d{1,2})", str(v or ""))
    return date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--notice-date", default="2026-12-10")
    ap.add_argument("--min", type=int, default=50_000_000)
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    from quantdocs import vault as vault_mod

    v = vault_mod.load_company()
    notice = datetime.strptime(a.notice_date, "%Y-%m-%d").date()
    since = notice.replace(year=notice.year - 5)
    print(f"회사 실적 {len(v.tracks)}건 (실적 자료: {getattr(v, 'tracks_src', '') or '잠금 묶음 실적목록'}) · 기간 {since} ~ {notice}")
    rows, no_end = [], 0
    for t in v.tracks:
        end = as_date(t.get("준공일"))
        if end is None:
            no_end += 1
            continue
        if not (since <= end <= notice):
            continue
        try:
            amount = float(t.get("계약금액(원)") or 0)
        except (TypeError, ValueError):
            amount = 0
        vat = str(t.get("부가세") or "")
        compare = amount * 1.1 if "별도" in vat else amount
        if compare < a.min:
            continue
        name = str(t.get("사업명") or "")
        work = str(t.get("업무") or "")
        similar = "용역" if work == "용역" else ""
        hit = sorted(set(SIMILAR.findall(name)))
        proof = "; ".join(str(val) for k, val in t.items() if "증빙" in k and val)
        rows.append([name, t.get("발주기관", ""), end.isoformat(), int(amount), vat or "확인", t.get("지분율(%)", "") or "",
                     work, ", ".join(hit) if hit else ("" if similar else "용역 아님·유사 낱말 없음"), proof])
    rows.sort(key=lambda r: r[2], reverse=True)  # 최근 완료 먼저
    rows.sort(key=lambda r: r[7] == "용역 아님·유사 낱말 없음")  # 유사한 것 먼저
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["사업명", "발주기관", "완료일(준공일)", "계약금액(원)", "부가세", "공동도급 당사 지분(%)", "업무", "유사 낱말", "증빙 경로"])
        w.writerows(rows)
    print(f"후보 {len(rows)}건 (준공일 없는 실적 {no_end}건은 뺌) → {OUT}")
    for r in rows[:20]:
        print(f"  {r[2]} | {r[0][:40]} | {r[3]:,}원 | {r[6]} | {r[7]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
