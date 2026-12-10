"""나라장터 화면에서 협상 공고의 '제안서 평가결과(공개용)' 첨부를 자동으로 받는다(서버 PC, 브라우저 자동화).

2026-12-10 — 이 첨부는 공공데이터 API에 없음. 화면 요청 기록(g2b_record.py, R25BK01126772)으로 찾은 순서:
  ① POST /pb/pbo/pboc/OnbsRslt/selectOnbsRsltSbidGods.do   개찰결과 업체 목록(업체 번호 etpsUntyGrpNo)
  ② POST /pb/pbe/pbea/SlprEvlM/selectPrceTechEvlRslt.do     업체 하나의 점수 + 첨부 묶음 번호(untyAtchFileNo)
  ③ POST /fs/fsc/fscb/UntyAtchFile/selectUntyAtchFileList.do 첨부 파일 목록
  ④ 내려받기 /fs/fsc/fsca/fileUpload.do — 보내는 값이 암호화(RAON K-Upload)라 흉내 못 냄 → 화면을 눌러 받음
①~③은 브라우저 안에서 직접 요청(첨부가 있는지 먼저 확인), ④는 개찰결과 → 업체 사업자등록번호 → 첨부 파일 이름을 누름.

    py scripts/g2b_evalfiles.py --only R25BK01126772       # 한 건 시험
    py scripts/g2b_evalfiles.py                            # output/nego_scores.jsonl의 2025·2026 대상 전부(받은 건 건너뜀)
    py scripts/fetch_nego_evals.py --files output/평가결과_파일   # 받은 파일 읽고 정리

받은 파일 output/평가결과_파일/<공고번호>_<파일 이름>, 단계별 기록 output/g2b_평가결과_기록.jsonl(실패한 단계·이유).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
OUT = ROOT / "output"
FILES = OUT / "평가결과_파일"
LOG = OUT / "g2b_평가결과_기록.jsonl"
EVAL_NAME = re.compile(r"평가\s*결과|평가결과|심사\s*결과|평가표")

FETCH_JS = """async ([url, body]) => {
  const r = await fetch(url, {method: 'POST', credentials: 'include',
    headers: {'Content-Type': 'application/json; charset=UTF-8', 'Accept': 'application/json'},
    body: JSON.stringify(body)});
  return {status: r.status, text: await r.text()};
}"""


def _bizno(v: str) -> str:
    d = re.sub(r"\D", "", v or "")
    return f"{d[:3]}-{d[3:5]}-{d[5:]}" if len(d) == 10 else v


def _find(obj, key: str) -> list:
    """중첩 JSON에서 key 값을 가진 dict들."""
    out = []
    if isinstance(obj, dict):
        if key in obj:
            out.append(obj)
        for v in obj.values():
            out += _find(v, key)
    elif isinstance(obj, list):
        for v in obj:
            out += _find(v, key)
    return out


def post(page, path: str, body: dict) -> dict:
    res = page.evaluate(FETCH_JS, ["https://www.g2b.go.kr" + path, body])
    try:
        return json.loads(res["text"])
    except json.JSONDecodeError:
        return {"_status": res["status"], "_text": res["text"][:300]}


def bsne_code(page, no: str, ord_: str) -> str:
    """조달 업무 구분(용역 03 등) — 공고 화면이 처음 묻는 값."""
    r = post(page, "/pn/pnp/pnpe/commBidPbac/selectBidPbacNoCnt.do", {"dmParam": {"bidPbancNo": no, "bidPbancOrd": ord_}})
    return str(((r or {}).get("result") or {}).get("prcmBsneSeCd") or "03")


def bizno_in(row: dict) -> str:
    for k, v in row.items():
        if isinstance(v, str) and re.fullmatch(r"\d{3}-?\d{2}-?\d{5}", v.strip()):
            return _bizno(v)
    return ""


def companies(page, no: str, ord_: str, bsne: str) -> list[dict]:
    data = post(page, "/pb/pbo/pboc/OnbsRslt/selectOnbsRsltSbidGods.do", {"dlSrchOnbsRsltBidInM": {
        "bidPbancNo": no, "bidPbancOrd": ord_, "bidClsfNo": "0", "bidPrgrsOrd": "000", "prcmBsneSeCd": bsne,
        "bidPgstCd": "개찰완료", "bzmnRegNo": "", "reOpenPbancYN": "Y", "currentPage": 1, "recordCountPerPage": "100"}})
    return [d for d in _find(data, "etpsUntyGrpNo") if d.get("etpsUntyGrpNo")], data


def eval_files(page, no: str, ord_: str, etps: str) -> tuple[list[dict], dict]:
    r = post(page, "/pb/pbe/pbea/SlprEvlM/selectPrceTechEvlRslt.do",
             {"dataMap1": {"bidPbancNo": no, "bidPbancOrd": ord_, "bidClsfNo": "0", "etpsUntyGrpNo": etps}})
    info = (r.get("bidInfoResultM") or {}) if isinstance(r, dict) else {}
    atch = info.get("untyAtchFileNo")
    if not atch:
        return [], info
    f = post(page, "/fs/fsc/fscb/UntyAtchFile/selectUntyAtchFileList.do", {"dlUntyAtchFileM": {
        "untyAtchFileNo": atch, "atchFileSqnos": "", "bsnePath": "pbea", "bsneClsfCd": "업130028",
        "tblNm": "BID_PRPS_EVL_RSLT_REG", "colNm": "UNTY_ATCH_FILE_NO", "webPathUse": "N", "isScanEnabled": False,
        "imgUrl": "", "atchFileKndCds": "", "ignoreAtchFileKndCds": "", "kbrdrIds": "", "kuploadId": "",
        "viewMode": "view", "ignoreScrnIndtYn": ""}})
    return (f.get("dlUntyAtchFileL") or []) if isinstance(f, dict) else [], info


def click_download(page, ctx, bizno: str, fname: str, timeout: int) -> Path | None:
    """개찰결과 → 업체 사업자등록번호 → 첨부 파일 이름 누르기."""
    for label in ("개찰완료", "개찰결과"):
        btn = page.get_by_text(label, exact=True)
        if btn.count():
            btn.first.click()
            break
    else:
        raise RuntimeError("'개찰완료' 버튼 없음")
    link = page.get_by_text(bizno, exact=True)
    link.first.wait_for(timeout=timeout)
    link.first.click()
    name = page.get_by_text(fname, exact=True)
    name.last.wait_for(timeout=timeout)
    try:
        with page.expect_download(timeout=timeout) as dl:
            name.last.click()
        return dl.value
    except Exception:  # noqa: BLE001 — 이름을 눌러 안 받아지면 체크 후 '다운로드'
        row = name.last.locator("xpath=ancestor::tr[1]")
        box = row.locator("input[type=checkbox]")
        if box.count():
            box.first.check()
        with page.expect_download(timeout=timeout) as dl:
            page.get_by_text("다운로드", exact=False).last.click()
        return dl.value


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="나라장터 화면에서 제안서 평가결과 첨부 받기")
    p.add_argument("--only", default="", help="공고번호 하나만(쉼표로 여러 개)")
    p.add_argument("--scores", default=str(OUT / "nego_scores.jsonl"))
    p.add_argument("--from", dest="since", default="2025-01-01")
    p.add_argument("--to", dest="until", default="2026-12-31")
    p.add_argument("--headless", action="store_true", help="브라우저 창 안 띄움")
    p.add_argument("--timeout", type=int, default=20, help="화면 기다리는 초")
    p.add_argument("--sleep", type=float, default=1.0)
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    FILES.mkdir(parents=True, exist_ok=True)

    if args.only:
        todo = [{"no": x.strip().split("-")[0], "ord": "000", "bidders": []} for x in args.only.split(",") if x.strip()]
    else:
        from fetch_nego_evals import load_targets
        todo = load_targets(Path(args.scores), args.since, args.until)
    todo = [r for r in todo if not list(FILES.glob(f"{r['no']}_*"))]
    print(f"받을 공고 {len(todo)}건")
    if not todo:
        return 0

    from playwright.sync_api import sync_playwright

    ok = 0
    with sync_playwright() as pw, LOG.open("a", encoding="utf-8") as log:
        browser = pw.chromium.launch(headless=args.headless)
        ctx = browser.new_context(accept_downloads=True)
        for n, rec in enumerate(todo, 1):
            no, ord_ = rec["no"], rec.get("ord") or "000"
            step, note = "공고 열기", {}
            page = ctx.new_page()
            try:
                page.goto(f"https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo={no}&bidPbancOrd={ord_}",
                          wait_until="networkidle", timeout=args.timeout * 1000 * 2)
                step = "업체 목록"
                bsne = bsne_code(page, no, ord_)
                rows, raw = companies(page, no, ord_, bsne)
                if not rows:
                    note["응답 앞부분"] = json.dumps(raw, ensure_ascii=False)[:500]
                    raise RuntimeError("개찰결과 업체 목록 없음")
                note["업체 칸"] = sorted(rows[0].keys())[:60]
                step = "첨부 목록"
                files, row = [], None
                for row in rows[:3]:                      # 업체마다 같은 공개용 파일 — 앞 업체 셋까지만 봄
                    files, info = eval_files(page, no, ord_, row["etpsUntyGrpNo"])
                    if files:
                        break
                if not files:
                    raise RuntimeError("평가결과 첨부 없음(공개 전이거나 비공개)")
                pick = next((f for f in files if EVAL_NAME.search(f.get("orgnlAtchFileNm", ""))), files[0])
                fname = pick.get("orgnlAtchFileNm", "")
                note["파일"] = [f.get("orgnlAtchFileNm") for f in files]
                biz = bizno_in(row)
                if not biz:
                    biz = _bizno(next((b.get("prcbdrBizno", "") for b in rec.get("bidders", [])), ""))
                if not biz:
                    raise RuntimeError("업체 사업자등록번호를 못 찾음")
                step = f"화면 누르기({biz})"
                d = click_download(page, ctx, biz, fname, args.timeout * 1000)
                stem = re.sub(r'[\\/:*?"<>|]', "_", fname)
                path = FILES / f"{no}_{stem}"
                d.save_as(path)
                ok += 1
                log.write(json.dumps({"no": no, "ok": True, "file": path.name, "at": datetime.now().isoformat(timespec="seconds"),
                                      **note}, ensure_ascii=False) + "\n")
                print(f"  {n}/{len(todo)} {no} 받음: {path.name}")
            except Exception as err:  # noqa: BLE001 — 한 건 실패해도 다음 공고
                log.write(json.dumps({"no": no, "ok": False, "step": step, "error": str(err)[:300],
                                      "at": datetime.now().isoformat(timespec="seconds"), **note}, ensure_ascii=False) + "\n")
                print(f"  {n}/{len(todo)} {no} 실패 — {step}: {str(err)[:120]}")
            finally:
                log.flush()
                for pg in list(ctx.pages):
                    pg.close()
            time.sleep(args.sleep)
        browser.close()
    print(f"\n받음 {ok}/{len(todo)}건 → {FILES}\n기록 → {LOG}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
