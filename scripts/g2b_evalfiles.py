"""나라장터 화면에서 협상 공고의 '제안서 평가결과(공개용)' 첨부를 자동으로 받는다(서버 PC, 브라우저 자동화).

2026-12-10 — 이 첨부는 공공데이터 API에 없음. 화면 요청 기록(g2b_record.py, R25BK01126772)으로 찾은 순서:
  ① POST /pb/pbo/pboc/OnbsRslt/selectOnbsRsltSbidGods.do   개찰결과 업체 목록(업체 번호 etpsUntyGrpNo)
  ② POST /pb/pbe/pbea/SlprEvlM/selectPrceTechEvlRslt.do     업체 하나의 점수 + 첨부 묶음 번호(untyAtchFileNo)
  ③ POST /fs/fsc/fscb/UntyAtchFile/selectUntyAtchFileList.do 첨부 파일 목록
  ④ 내려받기 /fs/fsc/fsca/fileUpload.do — 보내는 값이 암호화(RAON K-Upload)라 흉내 못 냄 → 화면을 눌러 받음
직접 요청은 '접근 권한 없음'(-801)으로 막혀서, 화면을 누르며(개찰완료 → 업체 사업자등록번호 → 파일 이름) 화면이 받는 ①~③ 응답을 엿보고 파일을 받음.

    py scripts/g2b_evalfiles.py --only R25BK01126772       # 한 건 시험
    py scripts/g2b_evalfiles.py                            # output/nego_scores.jsonl의 2025·2026 대상 전부(받은 건 건너뜀)
    py scripts/g2b_evalfiles.py --top2                     # 최다 당선 업체 2곳(인테크디자인·피앤) 당선 공고만
    py scripts/g2b_evalfiles.py --status                   # 받지 않고 진행 상황만(다른 창에서 봐도 됨)
    py scripts/g2b_evalfiles.py --follow                   # 수집(fetch_nego_scores.py)이 도는 동안 다른 창에서 — 새 대상이 생기는 대로 받고 정리
    py scripts/fetch_nego_evals.py --files output/평가결과_파일   # 받은 파일 읽고 정리

Ctrl+C로 멈춰도 다시 실행하면 이어서 받음(받은 공고·'첨부 없음'·3번 실패한 공고는 건너뜀 — 다시 보려면 --retry).
받은 파일은 바로 읽어 보고 '위원 N명 · 업체 M곳'을 기록, 공고마다 한 줄 진행 표시 + output/평가결과_진행.txt.

받은 파일 output/평가결과_파일/<공고번호>_<파일 이름>, 단계별 기록 output/g2b_평가결과_기록.jsonl(실패한 단계·이유).
"""

from __future__ import annotations

import argparse
import os
import subprocess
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


# 2026-12-17 사용자 요청 — 수집 대상을 최다 당선 업체 2곳의 당선 공고로 한정(--top2)
TOP2 = ("인테크디자인", "피앤")


def _plain(name: str) -> str:
    return re.sub(r"\s|\(주\)|㈜|주식회사|\(유\)|유한회사", "", name or "")


def winner_name(rec: dict) -> str:
    """개찰결과 업체 중 당선(종합평점 최고, 없으면 순위 1) 업체 이름."""
    from fetch_nego_scores import _pick, scores_of
    rows = rec.get("bidders") or []
    best, top = None, None
    for b in rows:
        tot = scores_of(b).get("total")
        if tot is not None and (top is None or tot > top):
            best, top = b, tot
    if best is None:
        best = next((b for b in rows if str(_pick(b, "opengRank")).strip() == "1"), None)
    return _pick(best, "prcbdrNm") if best else ""


def only_winners(recs: list[dict], names: tuple[str, ...]) -> list[dict]:
    want = {_plain(n) for n in names}
    return [r for r in recs if _plain(winner_name(r)) in want]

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


NO_FILE = "평가결과 첨부 없음"
STATUS = OUT / "평가결과_진행.txt"
MAX_TRIES = 3


def read_log() -> dict[str, list[dict]]:
    """공고번호 → 기록 줄들(오래된 순)."""
    out: dict[str, list[dict]] = {}
    if LOG.exists():
        for line in LOG.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            out.setdefault(r.get("no", ""), []).append(r)
    return out


def have_file(no: str) -> Path | None:
    return next((f for f in FILES.glob(f"{no}_*") if not f.name.endswith(".part") and f.stat().st_size > 0), None)


def check_file(path: Path) -> str:
    """받은 파일이 읽히는지 — '위원 N명 · 업체 M곳' 또는 문제."""
    try:
        from nego import evalscore as E
        from nego.attachments import extract_text
        doc = E.parse(extract_text(path.read_bytes(), path.suffix.lstrip(".")))
    except Exception as err:  # noqa: BLE001
        return f"못 읽음: {str(err)[:80]}"
    if not doc.sheets:
        return "표 못 읽음: " + (doc.problems[0] if doc.problems else "다른 서식")
    return f"위원 {len(doc.sheets)}명 · 업체 {len(doc.companies)}곳"


def _one_line(text: str, n: int) -> str:
    return re.sub(r"\s+", " ", text or "")[:n]


def classify_state(no: str, logs: dict) -> str:
    if have_file(no):
        return "받음"
    rows = logs.get(no, [])
    if any(NO_FILE in (r.get("error") or "") for r in rows):
        return "첨부 없음"
    fails = sum(1 for r in rows if not r.get("ok"))
    if fails >= MAX_TRIES:
        return "실패(그만)"
    return "실패(다시 시도)" if fails else "남음"


def status(targets: list[dict]) -> str:
    logs = read_log()
    from collections import Counter
    states = Counter(classify_state(r["no"], logs) for r in targets)
    reasons = Counter((x[-1].get("step", ""), _one_line(x[-1].get("error"), 40)) for no, x in logs.items()
                      if x and not x[-1].get("ok") and not have_file(no) and NO_FILE not in (x[-1].get("error") or ""))
    lines = [f"[{datetime.now():%m/%d %H:%M}] 대상 {len(targets)}건 — " + " · ".join(
        f"{k} {states.get(k, 0)}" for k in ("받음", "첨부 없음", "실패(다시 시도)", "실패(그만)", "남음"))]
    if reasons:
        lines.append("실패 이유: " + " / ".join(f"{s}: {e} ({c}건)" for (s, e), c in reasons.most_common(5)))
    recent = sorted((r for x in logs.values() for r in x), key=lambda r: r.get("at", ""))[-10:]
    if recent:
        lines.append("최근:")
        lines += [f"  {r.get('at', '')[5:16].replace('T', ' ')} {r.get('no')} " + (f"받음 {r.get('file', '')} ({r.get('확인', '')})" if r.get("ok")
                  else f"실패 — {r.get('step', '')}: {_one_line(r.get('error'), 60)}") for r in recent]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="나라장터 화면에서 제안서 평가결과 첨부 받기")
    p.add_argument("--only", default="", help="공고번호 하나만(쉼표로 여러 개)")
    p.add_argument("--top2", action="store_true", help="최다 당선 업체 2곳(인테크디자인·피앤)이 당선된 공고만")
    p.add_argument("--scores", default=str(OUT / "nego_scores.jsonl"))
    p.add_argument("--from", dest="since", default="2025-01-01")
    p.add_argument("--to", dest="until", default="2026-12-31")
    p.add_argument("--show", action="store_true", help="브라우저 창을 띄워 누르는 모습 보기(기본은 창 없이)")
    p.add_argument("--timeout", type=int, default=20, help="화면 기다리는 초")
    p.add_argument("--sleep", type=float, default=1.0)
    p.add_argument("--status", action="store_true", help="받지 않고 지금까지 진행 상황만 보기")
    p.add_argument("--retry", action="store_true", help="'첨부 없음'·3번 실패한 공고도 다시")
    p.add_argument("--follow", action="store_true",
                   help="수집이 도는 동안 따라가며 받기 — 1분마다 새 대상을 보고, 받은 파일은 바로 정리(fetch_nego_evals)")
    p.add_argument("--idle", type=int, default=30, help="--follow: 수집 파일이 이 분 동안 안 바뀌면 끝냄(기본 30)")
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    FILES.mkdir(parents=True, exist_ok=True)

    if args.only:
        todo = [{"no": x.strip().split("-")[0], "ord": "000", "bidders": []} for x in args.only.split(",") if x.strip()]
    else:
        from fetch_nego_evals import load_targets
        todo = load_targets(Path(args.scores), args.since, args.until)
        if args.top2:
            todo = only_winners(todo, TOP2)
            print(f"최다 당선 업체 2곳 당선 공고 {len(todo)}건")
    targets = todo
    if args.status:
        print(status(targets))
        return 0
    logs = read_log()
    skip = ("받음",) if args.retry else ("받음", "첨부 없음", "실패(그만)")
    todo = [r for r in targets if classify_state(r["no"], logs) not in skip]
    print(status(targets))
    print(f"\n이번에 볼 공고 {len(todo)}건 — 멈추려면 Ctrl+C(다시 실행하면 이어서). 진행 상황은 {STATUS} 또는 --status")
    if args.follow:
        print(f"따라가기: 1분마다 {args.scores}의 새 대상을 보고, 수집이 {args.idle}분 동안 멈추면 끝냅니다.")
    if not todo and not args.follow:
        return 0
    t0 = time.time()
    tally = {"받음": 0, "첨부 없음": 0, "실패": 0}

    from playwright.sync_api import sync_playwright

    ok = 0
    sorted_at = [0]                       # 정리(fetch_nego_evals)를 돌린 때의 받은 건수

    def tidy() -> None:                   # 받은 파일 읽고 심사위원 점수 정리 — 몇 초
        if ok == sorted_at[0]:
            return
        sorted_at[0] = ok
        res = subprocess.run([sys.executable, str(Path(__file__).with_name("fetch_nego_evals.py")), "--files", str(FILES),
                              "--scores", args.scores, "--from", args.since, "--to", args.until],
                             capture_output=True, text=True, encoding="utf-8", errors="replace",
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        lines = [x for x in (res.stdout or "").splitlines() if x.strip()]
        print("  정리 → " + (" / ".join(lines[-2:]) if lines else (res.stderr or "").strip()[-200:]))

    def queue():
        seen = {r["no"] for r in targets}
        i = 0
        while True:
            while i < len(todo):
                i += 1
                yield i, todo[i - 1]
            if not args.follow:
                return
            tidy()
            src = Path(args.scores)
            mtime, since = (src.stat().st_mtime if src.exists() else 0), time.time()
            while True:
                time.sleep(60)
                from fetch_nego_evals import load_targets
                lg = read_log()
                fresh = [r for r in load_targets(src, args.since, args.until)
                         if r["no"] not in seen and classify_state(r["no"], lg) not in skip]
                if args.top2:
                    fresh = only_winners(fresh, TOP2)
                if fresh:
                    seen.update(r["no"] for r in fresh)
                    targets.extend(fresh)
                    todo.extend(fresh)
                    print(f"새 대상 {len(fresh)}건: {', '.join(r['no'] for r in fresh)}")
                    break
                now = src.stat().st_mtime if src.exists() else 0
                print(f"  {datetime.now():%H:%M} 새 대상 기다리는 중", end="\r", flush=True)
                if now != mtime:
                    mtime, since = now, time.time()
                elif time.time() - since > args.idle * 60:
                    print(f"수집 파일이 {args.idle}분 동안 바뀌지 않아 끝냅니다.")
                    return

    try:
        with sync_playwright() as pw, LOG.open("a", encoding="utf-8") as log:
            browser = pw.chromium.launch(headless=not args.show)
            ctx = browser.new_context(accept_downloads=True)
            for n, rec in queue():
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
                        m = info.get("bidInfoResultM") or {}
                        note.setdefault("평가 응답", []).append(
                            {k: m.get(k) for k in ("etpsNm", "techEvlScr", "evlRsltRlsYn", "evlRsltRlsDt",
                                                   "ngtnPrplEvlRsltNdcsRsnNm", "untyAtchFileNo")} if m
                            else ("응답 없음" if not info else {"키": sorted(info.keys())[:15]}))
                        hidden = html.unescape(str(m.get("ngtnPrplEvlRsltNdcsRsnNm") or "")).strip()
                        if hidden or m.get("evlRsltRlsYn") == "N":   # 공고 전체 비공개 — 다른 업체도 같음
                            note["비공개 사유"] = hidden or "평가결과 비공개"
                            break
                        if m.get("untyAtchFileNo"):
                            lst = wait_for(page, got, "selectUntyAtchFileList", args.timeout) or {}
                            files = lst.get("dlUntyAtchFileL") or []
                        files = [f for f in files if f.get("orgnlAtchFileNm")]
                        if files:
                            break
                        if m.get("evlRsltRlsYn") == "Y":    # 공개인데 첨부 0건 — 다른 업체도 같음
                            note["비공개 사유"] = "공개됐지만 첨부 없음"
                            break
                        note.setdefault("첨부 없는 업체", []).append(biz)
                        close = page.get_by_text("닫기", exact=True).locator("visible=true")
                        try:
                            close.last.click(timeout=3000)
                        except Exception:  # noqa: BLE001 — 안 눌리면 Esc로 닫고 넘어감
                            page.keyboard.press("Escape")
                        page.wait_for_timeout(500)
                    if not files:
                        why = note.get("비공개 사유")
                        raise RuntimeError(f"{NO_FILE}(비공개: {why})" if why else f"{NO_FILE}(평가 응답: {note.get('평가 응답', ['없음'])[-1]})")
                    pick = next((f for f in files if EVAL_NAME.search(html.unescape(f.get("orgnlAtchFileNm", "")))), files[0])
                    fname = html.unescape(pick.get("orgnlAtchFileNm", ""))
                    note["파일"] = [html.unescape(f.get("orgnlAtchFileNm") or "") for f in files]
                    step = "파일 받기"
                    d = download(ctx, fname, args.timeout * 1000)
                    stem = re.sub(r'[\\/:*?"<>|]', "_", fname)
                    path = FILES / f"{no}_{stem}"
                    part = path.with_name(path.name + ".part")     # 받는 도중 멈추면 .part로 남아 다음에 다시 받음
                    d.save_as(part)
                    part.replace(path)
                    ok += 1
                    tally["받음"] += 1
                    note["확인"] = check_file(path)
                    log.write(json.dumps({"no": no, "ok": True, "file": path.name, "at": datetime.now().isoformat(timespec="seconds"),
                                          **note}, ensure_ascii=False) + "\n")
                    result = f"받음 {path.name} ({note['확인']})"
                except KeyboardInterrupt:
                    raise
                except Exception as err:  # noqa: BLE001 — 한 건 실패해도 다음 공고
                    tally["첨부 없음" if NO_FILE in str(err) else "실패"] += 1
                    log.write(json.dumps({"no": no, "ok": False, "step": step, "error": str(err)[:300],
                                          "at": datetime.now().isoformat(timespec="seconds"), **note}, ensure_ascii=False) + "\n")
                    result = f"실패 — {step}: {_one_line(str(err), 100)}"
                finally:
                    log.flush()
                    for pg in list(ctx.pages):
                        try:
                            pg.close()
                        except Exception:  # noqa: BLE001
                            pass
                spent = time.time() - t0
                left = spent / n * (len(todo) - n)
                print(f"[{n}/{len(todo)}] 받음 {tally['받음']} · 첨부 없음 {tally['첨부 없음']} · 실패 {tally['실패']} · "
                      f"{spent / 60:.0f}분 지남 · 남은 시간 약 {left / 60:.0f}분 | {no} {result}")
                STATUS.write_text(status(targets) + f"\n\n이번 실행: {n}/{len(todo)}건 봄, 남은 시간 약 {left / 60:.0f}분\n",
                                  encoding="utf-8")
                time.sleep(args.sleep)
            browser.close()
    except KeyboardInterrupt:
        print("\nCtrl+C로 멈춤 — 다시 실행하면 이어서 받습니다(받던 파일은 .part로 남아 다시 받음).")
    tidy()
    print("\n" + status(targets))
    print(f"이번 실행 받음 {ok}건 → {FILES}\n기록 → {LOG}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
