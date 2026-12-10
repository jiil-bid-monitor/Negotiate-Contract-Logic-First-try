"""나라장터 화면에서 협상 공고의 '제안서 평가결과(공개용)' 첨부를 자동으로 받는다(서버 PC, 브라우저 자동화).

2026-12-10 — 이 첨부는 공공데이터 API에 없음. 화면 요청 기록(g2b_record.py, R25BK01126772)으로 찾은 순서:
  ① POST /pb/pbo/pboc/OnbsRslt/selectOnbsRsltSbidGods.do   개찰결과 업체 목록(업체 번호 etpsUntyGrpNo)
  ② POST /pb/pbe/pbea/SlprEvlM/selectPrceTechEvlRslt.do     업체 하나의 점수 + 첨부 묶음 번호(untyAtchFileNo)
  ③ POST /fs/fsc/fscb/UntyAtchFile/selectUntyAtchFileList.do 첨부 파일 목록
  ④ 내려받기 /fs/fsc/fsca/fileUpload.do — 보내는 값이 암호화(RAON K-Upload)라 흉내 못 냄 → 화면을 눌러 받음
직접 요청은 '접근 권한 없음'(-801)으로 막혀서, 화면을 누르며(개찰완료 → 업체 사업자등록번호 → 파일 이름) 화면이 받는 ①~③ 응답을 엿보고 파일을 받음.

    py scripts/g2b_evalfiles.py --only R25BK01126772       # 한 건 시험
    py scripts/g2b_evalfiles.py                            # output/nego_scores.jsonl의 2025·2026 대상 전부(받은 건 건너뜀)
    py scripts/fetch_nego_evals.py --files output/평가결과_파일   # 받은 파일 읽고 정리

받은 파일 output/평가결과_파일/<공고번호>_<파일 이름>, 단계별 기록 output/g2b_평가결과_기록.jsonl(실패한 단계·이유).
"""

from __future__ import annotations

import argparse
import html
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


def bizno_in(row: dict) -> str:
    for k, v in row.items():
        if isinstance(v, str) and re.fullmatch(r"\d{3}-?\d{2}-?\d{5}", v.strip()):
            return _bizno(v)
    return ""


WATCH = ("selectOnbsRsltSbidGods", "selectPrceTechEvlRslt", "selectUntyAtchFileList")


def wait_for(page, got: dict, key: str, seconds: int):
    for _ in range(seconds * 4):
        if key in got:
            return got[key]
        page.wait_for_timeout(250)
    return None


def download(ctx, fname: str, timeout: int):
    """평가결과 창(같은 창 또는 새 창)에서 파일 이름 누르기 — 안 되면 체크 후 '다운로드'."""
    stem = Path(fname).stem
    for _ in range(timeout // 500):
        for pg in reversed(ctx.pages):
            name = pg.get_by_text(fname, exact=True)
            if not name.count():
                name = pg.get_by_text(stem, exact=False)
            if not name.count():
                continue
            try:
                with pg.expect_download(timeout=timeout) as dl:
                    name.last.click()
                return dl.value
            except Exception:  # noqa: BLE001
                box = name.last.locator("xpath=ancestor::tr[1]").locator("input[type=checkbox]")
                if box.count():
                    box.first.check()
                with pg.expect_download(timeout=timeout) as dl:
                    pg.get_by_text("다운로드", exact=False).last.click()
                return dl.value
        if ctx.pages:
            ctx.pages[0].wait_for_timeout(500)
    raise RuntimeError(f"화면에서 파일 이름 '{fname}'을 못 찾음(열린 창 {len(ctx.pages)}개)")


NOTICE_OFF = ("일주일간 이 창을 열지 않음", "오늘 하루 이 창을 열지 않음", "오늘 하루 열지 않음", "다시 보지 않기")


def close_notices(page, wait_ms: int = 8000) -> int:
    """화면 위 공지 창 닫기 — 늦게 뜨거나 프레임 안에 있어도. 닫은 수."""
    closed, quiet = 0, 0
    for _ in range(wait_ms // 500):
        hit = False
        for fr in page.frames:
            for label in NOTICE_OFF:
                el = fr.get_by_text(label, exact=False).locator("visible=true")
                if el.count():
                    try:
                        el.first.click(timeout=2000)
                        hit = True
                    except Exception:  # noqa: BLE001
                        pass
            if not hit:   # 글자 버튼이 안 눌리면 '[알림]' 창의 닫기(X) 버튼
                box = fr.locator("div:has-text('[알림]')").locator("visible=true")
                for btn in (box.locator("button[title*='닫기'], a[title*='닫기'], .w2window_close, .btn_close, [class*='close']"),):
                    if btn.count():
                        try:
                            btn.last.click(timeout=2000)
                            hit = True
                        except Exception:  # noqa: BLE001
                            pass
        if hit:
            closed += 1
            quiet = 0
        else:
            quiet += 1
            if closed and quiet >= 2:
                break
        page.wait_for_timeout(500)
    return closed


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
                note["공지 창 닫음"] = close_notices(page)
                got: dict = {}

                def on_resp(res, got=got) -> None:
                    for key in WATCH:
                        if key in res.url:
                            try:
                                got[key] = res.json()
                            except Exception:  # noqa: BLE001
                                got[key] = {"_text": "json 아님"}

                page.on("response", on_resp)
                step = "개찰결과 열기"
                for label in ("개찰완료", "개찰결과"):
                    btn = page.get_by_text(label, exact=True)
                    if btn.count():
                        btn.first.click()
                        break
                else:
                    raise RuntimeError("'개찰완료' 버튼 없음")
                data = wait_for(page, got, "selectOnbsRsltSbidGods", args.timeout)
                if data is None:
                    raise RuntimeError("개찰결과 응답이 안 옴")
                if data.get("ErrorCode") not in (0, None):
                    note["응답 앞부분"] = json.dumps(data, ensure_ascii=False)[:500]
                    raise RuntimeError("개찰결과 응답 오류")
                rows = [d for d in _find(data, "etpsUntyGrpNo") if d.get("etpsUntyGrpNo")]
                note["업체 칸"] = sorted(rows[0].keys())[:60] if rows else []
                bizs = [b for b in (bizno_in(r) for r in rows) if b]
                bizs += [_bizno(b.get("prcbdrBizno", "")) for b in rec.get("bidders", []) if b.get("prcbdrBizno")]
                if not bizs:
                    texts = page.locator("a, span, td").all_inner_texts()
                    bizs = [t.strip() for t in texts if re.fullmatch(r"\d{3}-\d{2}-\d{5}", t.strip())]
                bizs = list(dict.fromkeys(bizs))
                if not bizs:
                    raise RuntimeError("업체 사업자등록번호를 못 찾음")
                files, fname = [], ""
                for biz in bizs[:3]:                      # 업체마다 같은 공개용 파일 — 앞 업체 셋까지만
                    step = f"업체 누르기({biz})"
                    got.pop("selectPrceTechEvlRslt", None)
                    got.pop("selectUntyAtchFileList", None)
                    link = page.get_by_text(biz, exact=True)
                    link.first.wait_for(timeout=args.timeout * 1000)
                    link.first.click()
                    info = wait_for(page, got, "selectPrceTechEvlRslt", args.timeout) or {}
                    if (info.get("bidInfoResultM") or {}).get("untyAtchFileNo"):
                        lst = wait_for(page, got, "selectUntyAtchFileList", args.timeout) or {}
                        files = lst.get("dlUntyAtchFileL") or []
                    files = [f for f in files if f.get("orgnlAtchFileNm")]
                    if files:
                        break
                    note.setdefault("첨부 없는 업체", []).append(biz)
                    close = page.get_by_text("닫기", exact=True)
                    if close.count():
                        close.last.click()
                if not files:
                    raise RuntimeError("평가결과 첨부 없음(공개 전이거나 비공개)")
                pick = next((f for f in files if EVAL_NAME.search(html.unescape(f.get("orgnlAtchFileNm", "")))), files[0])
                fname = html.unescape(pick.get("orgnlAtchFileNm", ""))
                note["파일"] = [html.unescape(f.get("orgnlAtchFileNm") or "") for f in files]
                step = "파일 받기"
                d = download(ctx, fname, args.timeout * 1000)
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
