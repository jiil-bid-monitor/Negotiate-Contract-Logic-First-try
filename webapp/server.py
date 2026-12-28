"""사내 웹앱 서버 — 파이썬 표준 라이브러리만 쓴다 (추가 설치 없음).

    python -m webapp                     # http://localhost:8765
    HOST=0.0.0.0 python -m webapp        # 사내망 공유 — 접속 토큰(?t=...)을 자동 발급해 출력

나라장터 서비스키(NARA_SERVICE_KEY)는 이 서버 프로세스 환경변수에만 있고 브라우저로
절대 내려보내지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import secrets
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from datetime import datetime
from urllib.parse import parse_qs, quote, urlparse

from nego import bidcalc, bidrecommend, scope
from nego.config import ConfigError, list_companies, load_config, redact
from nego.http_client import ApiError
from nego.nodash import no_dash

from . import docexpiry, mview
from .autorestart import RestartAfterCollect
from .bidlog import BidLog
from .postaward import PostAward
from .collect import MAX_CUSTOM_DAYS, PERIODS, RESULT_FORMAT, Collector, OtherCompanyBusy, start_auto
from .company import Company, link_collectors
from .company import config_loader as company_config_loader
from .docscan import DocScan
from .mstore import TeamStore
from .nasload import busy_reason
from .resultpush import ResultPull, ResultPush
from .exclusionsync import ExclusionSync
from .reportsync import ReportSync
from .telegrambot import TelegramBot
from .store import DECISION_REASONS, DECISION_SUMMARY_MIN, STATUSES, Store
from .sync import BORDER, HIGH, PastIndex

STATIC = Path(__file__).resolve().parent / "static"
MAX_BODY = 200_000
MAX_IMPORT = 500_000_000  # 서버 PC가 보내는 수집 결과 — 제외 공고까지 들어 있어 수십 MB
VIEWER_MESSAGE = "이 서버는 결과 보기 전용입니다 — 수집은 서버 PC 화면에서 하세요"


# 시험 페이지에 미리 넣는 공고 — 광양시 교통안전체험관 제작 및 설치(2025, 물품 제한경쟁 적격심사 → 지일 낙찰 390,144,500원).
# 2025-11 실제 적격심사 제출본(2026 프로젝트\실행완료\광양시교통안전체험관)과 웹앱이 만든 서류를 견주어 볼 수 있음
AWARD_TEST_SEED = {"noticeNo": "R25BK01125448", "noticeOrd": "000", "title": "광양시 교통안전체험관 제작 및 설치",
                   "workType": "물품", "contractMethod": "제한경쟁", "bid": 390144500}
AWARD_TEST_FOLDER = "낙찰후서류_테스트"
# 광양 실제 낸 서류(계약서·착수계·납품계·선급금 청구서) 값으로 다 채운 예시 — 시험 페이지에서 서류를 만들면 이 파일이 폴더에 들어감(11/20 사용자)
AWARD_TEST_SAMPLE = "낙찰후서류_테스트_예시"


def static_version() -> str:
    """화면 파일(index.html·js) 지문 — 서버를 새 코드로 다시 켜면 바뀐다. 열려 있던 페이지가 예전 화면 코드로
    새 결과를 그리는 걸 알아채고 "새로고침" 안내를 띄우는 데 쓴다(10/1·10/12 두 번 헷갈림)."""
    digest = hashlib.sha1()
    for path in sorted(STATIC.rglob("*")):
        if path.is_file():
            digest.update(path.name.encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]



def in_backup_window(now: datetime) -> bool:
    """토요일 03시~일요일 03시 — NAS HyperBackup 시간(2026-11-09 부장님 요청). 이때는 수집을 안 받는다."""
    return (now.weekday() == 5 and now.hour >= 3) or (now.weekday() == 6 and now.hour < 3)


BACKUP_MESSAGE = "NAS 백업 시간(토요일 03시~일요일 03시)에는 수집을 쉽니다 — 일요일 03시 이후에 불러와 주세요."


class App:
    def __init__(self, store: Store, past: PastIndex, collector: Collector, token: str | None,
                 team: TeamStore | None = None, backup_dir: Path | None = None, docscan: DocScan | None = None):
        self.store = store
        self.past = past
        self.collector = collector
        # 공고문으로 찾은 세부품명 공고 — 수집기가 뒤에서 채운다(webapp/docscan.py). 없으면 빈 결과
        self.docscan = docscan or getattr(collector, "docscan", None)
        self.token = token
        self.static_version = static_version()
        # 서버를 켤 때마다 바뀌는 값 — 열린 화면이 10초마다 보고 바뀌면 저절로 새로고침(2026-12-04 사용자: start.sh로 다시 켜면 기존 창이 새로고침)
        self.boot = f"{int(time.time())}-{self.static_version}"
        # 참가여부·올리기 — 팀원 화면 모양(2026-10-19 화면 이식). 예전 sqlite 기록은 처음 한 번 옮겨 온다
        # backup_dir: 판단 기록을 한 부 더 둘 구글 드라이브 동기화 폴더 (webapp/backup.py, 환경변수 BACKUP_DIR)
        self.team = team or TeamStore(store.path.parent, legacy_db=store.path, titles=self._titles, backup_dir=backup_dir)
        # 투찰 내역 — 투찰 계산기 '2. 투찰내역' 화면(2026-11-06 사용자 요청), data/bid_log.json
        self.bidlog = BidLog(store.path.parent, backup_dir=backup_dir)
        # 낙찰 후 서류 — 낙찰 여부 확인 목록(2026-11-10), data/postaward.json
        from nego.bidrecommend import default_own_bizno
        self.postaward = PostAward(store.path.parent, self.bidlog, default_own_bizno())
        # 낙찰 후 서류 시험 페이지(/award-test, 11/20 사용자 — 팀원도 시험해 보게): 목록·투찰 기록·폴더를 운영과 따로(data/award_test,
        # 폴더는 낙찰후서류_테스트), 과거 수주 사업 광양 교통안전체험관(물품 적격심사 → 낙찰)을 미리 넣어 둠
        self.award_test_dir = store.path.parent / "award_test"
        self.reset_award_test(clear=False)
        # 회사 고르기(2026-11-24) — 지일은 예전 store·판단 기록 그대로, 다른 회사는 add_company()로 data/<id>/에
        jiil = next((r for r in list_companies() if r["id"] == "jiil"), {"name": "지일", "fullName": "(주)지일"})
        self.companies: dict[str, Company] = {"jiil": Company("jiil", jiil.get("name") or "지일", jiil.get("fullName") or "",
                                                              store, self.team, collector, self.docscan)}
        # 결과 보기 전용(NAS, WEBAPP_ROLE=viewer) — 수집 버튼을 숨기고 서버 PC가 보낸 결과를 받는다
        self.viewer = False
        self.imported = False
        self.reports: dict[str, dict] = {}  # 보고 종류별 가장 최근 보고 기록 — 텔레그램 /today
        self.push: ResultPush | None = None
        # 서버 PC — 판단 기록은 NAS 한 곳에 저장(2026-11-09 사용자 결정). (NAS 주소, 토큰) — 있으면 /api/participation을 NAS로 넘긴다
        self.team_remote: tuple[str, str] | None = None
        self.promo_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    _seen_lock = threading.Lock()

    def result_seen(self, add: list | None, co: Company | None = None) -> list[str] | None:
        """일정 창에서 본 개찰 결과(공고번호) — data/bid_result_seen.json(다른 회사는 data/<id>/). add가 None이면 읽기만(파일이 없으면 None = 처음)."""
        path = (co.store if co is not None else self.store).path.parent / "bid_result_seen.json"
        with self._seen_lock:
            seen = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
            if add is None:
                return seen
            merged = sorted(set(seen or []) | {str(x) for x in add if x})[-1000:]
            path.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
            return merged

    def help_question(self, item: dict) -> dict | None:
        """도우미에 직접 적은 질문을 data/help_questions.json에 모음(11/24 사용자 — Typebot으로 옮길 때 자주 묻는 것부터 답을 늘리려고).
        회사 밖으로 보내지 않음, 최근 2,000건만. 사진은 data/help_images/(11/30, helplog). item['alert']면 개발자 방에 글 한 줄."""
        from .helplog import alert, save

        row = save(self.store.path.parent, item)
        if row and item.get("alert"):
            alert(row)
        return row

    def help_questions(self) -> list[dict]:
        """개발자 탭(11/27 사용자) — 모은 도우미 질문(요청·못 찾은 말 포함)을 그대로."""
        from .helplog import load

        return load(self.store.path.parent)

    def promoted(self, co: Company) -> dict[str, Any]:
        """담당자가 '실제 공고로 올리기' 한 공고 — NAS 한 곳(11/25 사용자, 예전엔 누른 웹앱에만 남았음). 30초 동안은 받은 것을 쓰고,
        NAS가 안 되면 지난번 것. 이 PC에 남아 있던 것은 처음 한 번 NAS로 옮김(파일은 promoted_옮기기전.json으로 남김)."""
        if not self.team_remote:
            return co.team.promoted
        at, data = self.promo_cache.get(co.id, (0.0, None))
        if data is not None and time.time() - at < 30:
            return data
        import requests
        base, token = self.team_remote
        url, head = base + "/api/promote" + ("" if co.default else f"?co={co.id}"), {"X-App-Token": token}
        try:
            res = requests.get(url, timeout=10, headers=head)
            res.raise_for_status()
            got = res.json()["promoted"]
            if co.team.promoted:
                for no, x in list(co.team.promoted.items()):
                    if no not in got:
                        r = requests.post(url, json={**x, "noticeNo": no, "on": True}, timeout=10, headers=head)
                        r.raise_for_status()
                        got = r.json()["promoted"]
                co.team.forget_promoted()
        except (requests.RequestException, ValueError, KeyError):
            got = data if data is not None else co.team.promoted
        self.promo_cache[co.id] = (time.time(), got)
        return got

    def award_root(self, test: bool = False, co: Company | None = None) -> Path:
        """낙찰 후 서류 폴더를 만들 곳 — 공유 폴더 맨 위 '낙찰후서류'(POSTAWARD_DIR로 바꿈), 시험 페이지는 그 옆 '낙찰후서류_테스트'.
        지일 말고 다른 회사는 그 안 <회사 이름>/(2026-11-26 그리다 — 사내 공유 '입찰' 폴더 맞추기는 지일 폴더만)."""
        base = Path(os.environ.get("POSTAWARD_DIR", "").strip() or self.store.path.resolve().parents[2] / "낙찰후서류")
        if test:
            return base.parent / AWARD_TEST_FOLDER
        return base / co.name if co is not None and not co.default else base

    def reset_award_test(self, clear: bool = True) -> None:
        """시험 페이지를 처음 상태로 — clear면 시험 목록·투찰 기록·만든 시험 폴더를 지움. 공고는 시험 API를 처음 쓸 때 넣음(seed_award_test)."""
        import shutil

        from nego.bidrecommend import default_own_bizno

        from .bidlog import BIDDERS_DIR
        from .bidlog import FILE_NAME as BIDLOG_FILE
        from .postaward import STATE_FILE

        d = self.award_test_dir
        if clear:
            for name in (STATE_FILE, BIDLOG_FILE):
                (d / name).unlink(missing_ok=True)
            shutil.rmtree(d / BIDDERS_DIR, ignore_errors=True)
            root = self.award_root(test=True)
            if root.name == AWARD_TEST_FOLDER:  # 시험 폴더만 지움(운영 '낙찰후서류'는 건드리지 않음)
                shutil.rmtree(root, ignore_errors=True)
        self.bidlog_test = BidLog(d)
        self.postaward_test = PostAward(d, self.bidlog_test, default_own_bizno())
        self.postaward_test.root = self.award_root(test=True)

    def seed_award_test(self) -> None:
        """시험 목록이 비었으면 공고를 넣음 — 광양(결과 없이, '지금 낙찰자 확인'으로 한 단계씩) + 운영 투찰 기록에서 경우마다 한 건씩
        (수의계약 2~5등 · 2~5등 · 하한선 미달 · 6등 밖, 개찰 결과까지 그대로 복사 — 기다림·끝난 공고 묶음이 다 보이게, 11/20 사용자).
        운영 기록은 시작한 뒤에야 다 붙어서(서버 PC 사본) 시작할 때가 아니라 시험 API를 처음 쓸 때 넣음."""
        log = self.bidlog_test
        if log.entries():
            return
        log.add(dict(AWARD_TEST_SEED))
        picked, rows = set(), log._read()
        for e in self.bidlog.entries():  # 최근 기록 먼저
            res = e.get("result") or {}
            own = res.get("own")
            if res.get("status") != "완료" or not own or e.get("noticeNo") == AWARD_TEST_SEED["noticeNo"]:
                continue
            rank, private = own.get("rank"), "수의" in (e.get("contractMethod") or "")
            case = ("수의 2~5등" if private and rank and 2 <= rank <= 5 else "2~5등" if rank and 2 <= rank <= 5
                    else "하한선 미달" if rank is None else "6등 밖" if rank > 5 else None)
            if case and case not in picked:
                picked.add(case)
                rows.append({**e, "memo": f"[시험] {case} — 운영 투찰 기록에서 복사"})
        log._write(rows)
        self.postaward_test.sync_bidlog()

    def fill_award_test_sample(self, key: str, folder: Path, before: set[str]) -> list[str]:
        """시험 공고(광양) 서류를 만든 직후 — 이번에 새로 생긴 서류만 다 채운 예시로 바꿈('2_다 채운 예시/<단계>_<서류>_다채운예시.xlsx').
        before = 이번에 만들기 전에 이미 있던 서류(경로) — 그건 안 건드림(먼저 만든 적격심사서류가 '…_추가.zip'에 또 들어가지 않게, 11/20). 착수서류를 바꿨으면 준공·청구로 다시 옮기지 않게 저장 시각을 맞춤."""
        import shutil

        if not key.startswith(AWARD_TEST_SEED["noticeNo"]):
            return []
        src = next((self.award_root(True).parent / AWARD_TEST_SAMPLE).glob("*/2_다 채운 예시"), None)
        done = []
        for f in sorted(src.glob("*_다채운예시.xlsx")) if src else []:
            doc = f.name.split("_", 2)[2].replace("_다채운예시", "")
            for target in folder.glob(f"*/{doc}"):
                if str(target) not in before:
                    shutil.copyfile(f, target)
                    done.append(f"{target.parent.name}/{doc}")
        pa = self.postaward_test
        with pa._lock:
            items = pa._read()
            v = items.get(key) or {}
            start = next(folder.glob("2_*/착수서류.xlsx"), None)
            if v and start is not None:
                v["startMtime"] = round(start.stat().st_mtime, 1)
                pa._write(items)
        return done

    def step_award_test(self, client: Any, base: str, own_bizno: str) -> dict[str, Any]:
        """시험 페이지 '지금 낙찰자 확인' — 광양을 실제 순서대로 한 단계씩: ① 개찰 결과 ② 낙찰 확인 ③ 계약 등록.
        다른 경우 공고는 ②에서 같이 낙찰자를 확인(다른 업체 낙찰 등)."""
        from .bidresult import fill_results
        from .server import contract_lookup as _lookup

        pa, key = self.postaward_test, f"{AWARD_TEST_SEED['noticeNo']}-{AWARD_TEST_SEED['noticeOrd']}"
        v = next((x for x in pa.items() if f"{x.get('no')}-{x.get('ord')}" == key), None)
        if v is None:
            return {"message": "광양 공고가 목록에 없습니다 — '처음으로 되돌리기'를 누르세요"}
        if not v.get("opening"):
            seed = [e["id"] for e in self.bidlog_test.entries() if e.get("noticeNo") == AWARD_TEST_SEED["noticeNo"]]
            fill_results(self.bidlog_test, client, base, own_bizno, ids=seed)
            return {"message": "① 개찰 결과를 받았습니다 — 개찰 1등이면 '적격심사 서류 만들기'가 켜집니다. 다시 누르면 ② 낙찰 확인"}
        if v.get("status") == "대기":
            done = pa.check(client, base)
            return {**done, "message": f"② 낙찰자를 확인했습니다(낙찰 {done['won']} · 다른 업체 {done['lost']}) — 다시 누르면 ③ 계약 등록 확인"}
        if not (v.get("contract") or {}).get("date"):
            n = pa.check_contracts(_lookup())
            return {"contracts": n, "message": "③ 나라장터에 계약이 올라와 단계가 착공·착수로 넘어갔습니다" if n
                    else "③ 나라장터에 아직 계약이 없습니다"}
        return {"message": "광양은 마지막 단계(착공·착수)까지 왔습니다 — '처음으로 되돌리기'로 다시 시작"}

    def _titles(self) -> dict[str, str]:
        run = self.store.latest_run() or {}
        return {c.get("notice_no"): c.get("title") or "" for c in (run.get("candidates") or []) + (run.get("rejected") or [])}

    def add_company(self, cid: str, name: str, full_name: str, backup_dir: Path | None = None,
                    collector: Collector | None = None) -> Company:
        """지일 말고 다른 회사 — 수집 결과·판단 기록·공고문 세부품명 확인을 data/<id>/에 따로 둔다."""
        folder = self.store.path.parent / cid
        store = collector.store if collector is not None else Store(folder / "webapp.sqlite3")
        docscan = getattr(collector, "docscan", None) or DocScan(folder / "doc_products.json")
        collector = collector or Collector(store, self.past, docscan=docscan, config_loader=company_config_loader(cid))
        holder: dict[str, Company] = {}
        team = TeamStore(folder, titles=lambda: holder["co"].titles(),
                         backup_dir=(backup_dir / cid) if backup_dir is not None else None)
        co = holder["co"] = Company(cid, name, full_name, store, team, collector, docscan)
        # 투찰 기록도 회사마다(2026-11-24 그리다 투찰 계산기) — data/<id>/bid_log.json, 백업은 BACKUP_DIR/<id>
        co.bidlog = BidLog(folder, backup_dir=(backup_dir / cid) if backup_dir is not None else None)
        # 낙찰 후 서류도 회사마다(2026-11-26) — data/<id>/postaward.json, 표준틀·회사 서류는 그 회사 폴더
        co.postaward = PostAward(folder, co.bidlog, co.bizno(), company=name)
        self.companies[cid] = co
        link_collectors(self.companies)
        return co

    def company(self, q: dict[str, list[str]] | None) -> Company:
        """요청의 ?co=<id> — 없거나 모르는 회사면 지일."""
        cid = ((q or {}).get("co") or [""])[0]
        return self.companies.get(cid) or self.companies["jiil"]

    def bidlog_of(self, co: Company):
        """그 회사 투찰 기록 — 지일은 self.bidlog(NAS에선 main()이 서버 PC 사본과 합친 것으로 바꿈)."""
        return self.bidlog if co.default else co.bidlog

    def postaward_of(self, co: Company):
        """그 회사 낙찰 후 서류 — 지일은 self.postaward."""
        return self.postaward if co.default else co.postaward

    def bidlog_pull_of(self, co: Company):
        return getattr(self, "bidlog_pull", None) if co.default else co.bidlog_pull

    def latest_run(self) -> dict[str, Any] | None:
        return self.companies["jiil"].latest_run()

    def held_raw(self) -> dict[str, Any]:
        return self.companies["jiil"].held_raw()


class QuietServer(ThreadingHTTPServer):
    """브라우저가 받는 도중 연결을 끊은 것(새로 고침·창 닫기·탭 이동)은 오류 기록을 남기지 않는다 — 서버 쪽 문제가 아님."""

    def handle_error(self, request, client_address):  # noqa: ANN001
        import sys
        err = sys.exc_info()[1]
        if isinstance(err, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "SyncExplorer/1"

        def log_message(self, fmt: str, *args: Any) -> None:  # 토큰이 든 URL을 로그에 남기지 않는다
            logging.getLogger("webapp.http").debug("%s %s", self.command, urlparse(self.path).path)

        # ── 공통 ──────────────────────────────────────────
        def _authorized(self) -> bool:
            if not app.token:
                return True
            given = self.headers.get("X-App-Token") or self._url_token() or self._cookie()
            return hmac.compare_digest(given.encode(), app.token.encode())

        def _local_mark(self, name: str) -> None:
            # 서버 PC 자신의 브라우저만 셈 — 팀원 PC 화면은 아이콘이 탭을 열지와 상관없음(12/07 사용자)
            try:
                me = self.connection.getsockname()[0]
                who = self.client_address[0]
                if who in ("127.0.0.1", "::1", "::ffff:127.0.0.1") or who == me:
                    Path(name).write_text(str(int(time.time())), encoding="utf-8")
            except OSError:
                pass

        def _url_token(self) -> str:
            # '?t=토큰?dev=1'처럼 ?를 두 번 쓴 주소도(11/27 사용자) — 토큰엔 ?가 없음(token_urlsafe)
            return parse_qs(urlparse(self.path).query).get("t", [""])[0].split("?")[0]

        def _cookie(self) -> str:
            # 팀원 화면은 요청마다 토큰을 붙이지 않는다 — 처음 ?t=로 들어올 때 심은 쿠키로 확인한다(ui.ts와 같은 방식)
            for part in (self.headers.get("Cookie") or "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == "app_token":
                    return value
            return ""

        def _send(self, status: int, body: bytes, content_type: str, cookie: str | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _remote_participation(self, method: str, data: Any = None, co: Company | None = None) -> None:
            """판단 기록을 NAS에서 읽고 쓴다 — 서버 PC에 따로 쌓여 둘로 갈라지지 않게. NAS가 안 되면 오류(이 PC에 몰래 쓰지 않음)."""
            import requests
            base, token = app.team_remote
            try:
                res = requests.request(method, base + "/api/participation" + ("" if co is None or co.default else f"?co={co.id}"),
                                       json=data, timeout=15,
                                       headers={"X-App-Token": token})
            except requests.RequestException:
                return self._error(HTTPStatus.BAD_GATEWAY, "NAS에 연결하지 못해 판단 기록을 읽거나 저장하지 못했습니다 — 잠시 뒤 다시")
            return self._send(res.status_code, res.content, "application/json; charset=utf-8")

        def _remote_get(self, path: str):
            """NAS에서 읽기(도우미 질문 기록·사진, 11/30) — 안 되면 None."""
            import requests
            base, token = app.team_remote
            try:
                res = requests.get(base + path, timeout=15, headers={"X-App-Token": token})
            except requests.RequestException:
                return None
            return res if res.ok else None

        def _remote_promote(self, data: Any, co: Company) -> None:
            import requests
            base, token = app.team_remote
            try:
                res = requests.post(base + "/api/promote" + ("" if co.default else f"?co={co.id}"), json=data, timeout=15,
                                    headers={"X-App-Token": token})
            except requests.RequestException:
                return self._error(HTTPStatus.BAD_GATEWAY, "NAS에 연결하지 못해 저장하지 못했습니다 — 잠시 뒤 다시")
            if res.ok:
                app.promo_cache[co.id] = (time.time(), res.json().get("promoted") or {})
            return self._send(res.status_code, res.content, "application/json; charset=utf-8")

        def _remote_award(self, method: str, data: Any = None) -> None:
            """낙찰 후 서류도 NAS 한 곳에서(11/25 사용자 — 서버 PC에서도 같은 목록·폴더를 쓰게). 파일·zip은 받은 그대로 넘긴다."""
            import requests
            base, token = app.team_remote
            try:
                res = requests.request(method, base + self.path, json=data, timeout=600, headers={"X-App-Token": token})
            except requests.RequestException:
                return self._error(HTTPStatus.BAD_GATEWAY, "NAS에 연결하지 못했습니다 — 잠시 뒤 다시")
            self.send_response(res.status_code)
            for name in ("Content-Type", "Content-Disposition"):
                if res.headers.get(name):
                    self.send_header(name, res.headers[name])
            self.send_header("Content-Length", str(len(res.content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(res.content)

        def _kepco_file(self, q: dict, listing: bool) -> None:
            """한전 공고 첨부를 대신 받아 줌(12/21 사용자) — 한전 파일 주소는 사이트를 먼저 연 세션에서만 받아져 카드에 바로 못 건다."""
            import requests
            from nego.extsites import KEPCO, KEPCO_LIST_URL, kepco_files, kepco_pace, skipped

            no = q.get("no", [""])[0].strip()
            if not re.fullmatch(r"[A-Z]\d{6,12}", no):
                return self._error(HTTPStatus.BAD_REQUEST, "공고번호가 올바르지 않습니다")
            if skipped(KEPCO):  # 한전이 회사 주소를 막은 동안(12/28) 버튼으로도 접속하지 않게
                return self._error(HTTPStatus.SERVICE_UNAVAILABLE, "한전 사이트 접속을 꺼 두었습니다")
            session = requests.Session()
            try:
                files = kepco_files(no, session)
            except (requests.RequestException, RuntimeError, ValueError):
                return self._error(HTTPStatus.BAD_GATEWAY, "한전 사이트에서 첨부 목록을 받지 못했습니다")
            if listing:
                return self._json({"files": [{"name": f["file_name"], "size": f.get("size")} for f in files]})
            i = q.get("i", [""])[0]
            if not i.isdigit() or int(i) >= len(files):
                return self._error(HTTPStatus.NOT_FOUND, "그 첨부 파일을 찾지 못했습니다")
            f = files[int(i)]
            kepco_pace()
            try:
                res = session.get(f["url"], headers={"Referer": KEPCO_LIST_URL}, timeout=120)
            except requests.RequestException:
                return self._error(HTTPStatus.BAD_GATEWAY, "한전 사이트에서 파일을 받지 못했습니다")
            # 원전 등 일부 공고는 로그인 없이는 파일 대신 '페이지를 찾을 수 없습니다' 화면을 줌
            if not res.ok or "text/html" in (res.headers.get("Content-Type") or ""):
                return self._error(HTTPStatus.BAD_GATEWAY, "한전 사이트가 로그인 없이 이 파일을 내주지 않습니다")
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(f["file_name"])[0] or "application/octet-stream")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(f["file_name"]))
            self.send_header("Content-Length", str(len(res.content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(res.content)

        def _json(self, data: Any, status: int = 200) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _error(self, status: int, message: str) -> None:
            self._json({"error": no_dash(message)}, status)

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            # 과거사업 목록(서버 PC → NAS)은 사업마다 근거 글이 붙어 큼 — 그 길만 넉넉히(사업 수가 늘어도)
            # 회사 서류 PDF(웹앱 종 창, base64)도 큼 — 20MB까지
            limit = (MAX_BODY * 100 if self.path.startswith("/api/docs-upload")
                     else MAX_BODY * 25 if self.path.startswith(("/api/past-live", "/api/help-question")) else MAX_BODY)  # 도우미 사진(11/30)
            if length > limit:
                raise ValueError("요청이 너무 큽니다")
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(data, dict):
                raise ValueError("JSON 객체가 필요합니다")
            return data

        @staticmethod
        def _name(data: dict[str, Any]) -> str:
            name = str(data.get("name") or "").strip()[:30]
            if not name:
                raise ValueError("상단 '내 이름'을 먼저 입력하세요")
            return name

        # ── GET ───────────────────────────────────────────
        def do_GET(self) -> None:
            url = urlparse(self.path)
            if url.path in ("/quant", "/quant/"):  # 정량평가서 탭 화면(iframe) — 기능은 quantdocs 패키지(11/03 합침)
                page = Path(__file__).resolve().parent.parent / "quantdocs" / "static" / "index.html"
                return self._send(200, page.read_bytes(), "text/html; charset=utf-8")
            if not url.path.startswith("/api/"):
                return self._static(url.path)
            if not self._authorized():
                return self._json({"error": "접속 토큰이 필요합니다 — 담당자에게 받은 주소(?t=… 포함)로 다시 여세요.",
                                   "unauthorized": True}, HTTPStatus.UNAUTHORIZED)
            pa = app.postaward
            if url.path.startswith("/api/test/postaward"):  # 시험 페이지(/award-test)
                url, pa = url._replace(path=url.path.replace("/api/test/", "/api/", 1)), app.postaward_test
                app.seed_award_test()
            if url.path.startswith("/api/quant/"):
                return self._quant("GET", url.path[len("/api/quant"):], None)
            q = parse_qs(url.query)
            co = app.company(q)  # 회사 고르기(2026-11-24) — 화면이 ?co=<id>를 붙인다, 없으면 지일
            if pa is not app.postaward_test:
                pa = app.postaward_of(co)
            if url.path == "/api/help-questions":  # 개발자 탭 — 도우미 질문 기록(11/27), 서버 PC는 NAS 기록 + 이 PC에 남은 것(11/30)
                items, nas = app.help_questions(), self._remote_get("/api/help-questions") if app.team_remote else None
                try:
                    got = json.loads(nas.content).get("items", []) if nas is not None else None
                except ValueError:
                    got = None
                if got is not None:
                    items = sorted([*got, *items], key=lambda r: str(r.get("at") or ""))
                return self._json({"items": items, **({"nasFail": True} if app.team_remote and got is None else {})})
            if url.path == "/api/help-image":  # 도우미에 같이 보낸 사진(11/30) — 이 PC에 없으면 NAS 것
                from .helplog import image
                name = (q.get("f") or [""])[0]
                got = image(app.store.path.parent, name)
                if got:
                    return self._send(200, got[0], got[1])
                res = self._remote_get("/api/help-image?f=" + quote(name)) if app.team_remote else None
                if res is not None and res.headers.get("Content-Type", "").startswith("image/"):
                    return self._send(200, res.content, res.headers["Content-Type"])
                return self._error(HTTPStatus.NOT_FOUND, "사진이 없습니다")
            if url.path == "/api/building-leads":  # '건축 발주처' 탭(12/23) — scripts/building_award_leads.py가 NAS data/에 둔 사본, 서버 PC는 NAS 것
                got = app.store.path.parent / "building_leads.json"
                if got.exists():
                    return self._send(200, got.read_bytes(), "application/json; charset=utf-8")
                res = self._remote_get("/api/building-leads") if app.team_remote else None
                return self._send(200, res.content, "application/json; charset=utf-8") if res is not None else self._json({"rows": []})
            if url.path == "/api/meta":
                years: dict[str, int] = {}
                for p in app.past.projects:
                    years[str(p.get("year"))] = years.get(str(p.get("year")), 0) + 1
                return self._json({
                    "past_count": len(app.past.projects), "past_years": years,
                    "past_error": app.past.error, "periods": PERIODS, "max_custom_days": MAX_CUSTOM_DAYS, "statuses": STATUSES,
                    "decision_reasons": DECISION_REASONS, "decision_summary_min": DECISION_SUMMARY_MIN,
                    "result_format": RESULT_FORMAT, "static_version": app.static_version,
                    "categories": scope.CATEGORIES, "sync_thresholds": {"high": HIGH, "border": BORDER},
                    "has_service_key": bool(os.environ.get("NARA_SERVICE_KEY", "").strip()),
                    "has_ai_key": bool(os.environ.get("ANTHROPIC_API_KEY", "").strip()),
                    "can_collect": not app.viewer,
                    "companies": [c.public() for c in app.companies.values()], "company": co.id,
                })
            if url.path == "/api/docs-alert":
                # 상단 바 종 아이콘 — 텔레그램 갱신 알림과 같은 서류(30일 안에 끝나거나 상태를 표시해 둔 지난 서류) (2026-11-23)
                # ready = 서류 폴더가 보임 — 갱신할 서류가 없어도 종을 띄워 '전체 서류 관리'로 들어가게
                return self._json({"docs": docexpiry.web_alert(datetime.now().date()),
                                   "ready": docexpiry.ready(docexpiry.docs_dir())})
            if url.path == "/api/docs-all":  # 서류 관리 창 — 전체 서류(2026-11-23)
                from . import docupload

                folder = docexpiry.docs_dir()
                if not docexpiry.ready(folder):
                    return self._json({"docs": [], "error": "회사서류_최신 폴더를 찾지 못했습니다"})
                return self._json({"docs": docupload.all_docs(folder, datetime.now().date())})
            if url.path == "/api/d2b-view":
                # 국방전자조달 링크를 누를 때 그 공고 상세 주소(12/18 — 목록 주소로 저장된 예전 공고도), 못 찾으면 url 없음
                from nego.extsites import d2b_view_for

                return self._json({"url": d2b_view_for(q.get("no", [""])[0].strip(), q.get("work", [""])[0] or None)})
            if url.path in ("/api/kepco-files", "/api/kepco-file"):
                return self._kepco_file(q, url.path == "/api/kepco-files")
            if url.path == "/api/bidcalc":
                # 투찰 계산기 — 공고번호로 기초금액·하한율·A값 불러오기 (서비스키는 서버에만)
                no = q.get("no", [""])[0].strip()
                if not no:
                    return self._error(HTTPStatus.BAD_REQUEST, "공고번호를 입력하세요")
                try:
                    config = load_config()
                    if not config.api.service_key:
                        return self._error(HTTPStatus.CONFLICT, "서버에 나라장터 인증키(NARA_SERVICE_KEY)가 없습니다")
                    return self._json(bidcalc.lookup(bidcalc.make_client(config.api), no))
                except (ConfigError, ApiError) as err:
                    key = os.environ.get("NARA_SERVICE_KEY", "")
                    return self._error(HTTPStatus.BAD_GATEWAY, redact(str(err), [key] if key else []))
            if url.path == "/api/bidrecommend":
                # 추천 사정률 — 서버 PC output/의 과거 개찰 결과로 계산(공고 값은 화면 입력칸에서 받음, 나라장터는 안 부름)
                def num(key: str) -> float | None:
                    try:
                        return float(q.get(key, [""])[0].replace(",", "")) if q.get(key, [""])[0].strip() else None
                    except ValueError:
                        return None

                directory = Path(os.environ.get("BID_HISTORY_DIR") or os.environ.get("OUTPUT_DIR") or "output")
                history = bidrecommend.history_from_dir(directory, co.bizno())
                return self._json(bidrecommend.recommend(
                    history, work=q.get("work", [""])[0] or None, lo=num("lo"), hi=num("hi"),
                    scale=q.get("scale", ["auto"])[0], basis=num("basis"), lower_rate=num("lower"), a=num("a") or 0.0,
                    title=q.get("title", [""])[0], institution=q.get("inst", [""])[0], method=q.get("method", [""])[0],
                    net_cost=num("net"), net_rate=num("netrate"),
                    region_limited={"1": True, "0": False}.get(q.get("rl", [""])[0])))
            if url.path == "/api/results":
                # ?run=번호 — 그 브라우저가 보고 있는(직접 불러온) 결과. 없거나 지워진 번호면 최신 결과(missing=True)
                wanted = q.get("run", [""])[0]
                # ?have=번호 — 브라우저가 이미 그 결과를 들고 있으면(1분마다 새로 조회) 결과 본문은 다시 보내지 않는다.
                # 제외 공고가 수천 건이면 본문이 수 MB라 매번 보내고 다시 그리면 화면이 느려진다(2026-10-01 제보)
                have = q.get("have", [""])[0]
                if have.isdigit():
                    current = co.store.run_id_if_exists(int(wanted) if wanted.isdigit() else None)
                    if current is not None and current == int(have) and (not wanted.isdigit() or int(wanted) == current):
                        return self._json({
                            "run": None, "same": True, "missing": False, "states": co.store.states(),
                            "static_version": app.static_version,
                            "comment_counts": co.store.comment_counts(), "job": co.collector.job.snapshot(),
                        })
                run = co.store.run(int(wanted)) if wanted.isdigit() else None
                return self._json({
                    "run": run or co.store.latest_run(), "missing": bool(wanted) and run is None,
                    "static_version": app.static_version,
                    "states": co.store.states(),
                    "comment_counts": co.store.comment_counts(), "job": co.collector.job.snapshot(),
                })
            if url.path == "/api/job":
                return self._json(co.collector.job.snapshot())
            # ── 팀원 화면(ui.html)이 부르는 주소 — 2026-10-19 화면 이식 ──
            if url.path == "/api/notices":
                job = co.collector.job.snapshot()
                if q.get("refresh", [""])[0] == "1":
                    if app.viewer:
                        return self._error(HTTPStatus.CONFLICT, VIEWER_MESSAGE)
                    # 나라장터 조회 + 첨부 읽기는 몇 분 걸려서 응답을 붙잡지 않는다 — 수집을 시작하고 화면이 /api/job을 본다
                    days = int(q.get("days", ["7"])[0]) if q.get("days", ["7"])[0].isdigit() else 7
                    begin, end = q.get("begin", [""])[0], q.get("end", [""])[0]  # 직접 지정 기간 (YYYY-MM-DD)
                    try:
                        co.collector.start(days=days if days in PERIODS else 7, attachments=True, ai=False,
                                            categories=None, prespec=True, begin=begin or None, end=end or None)
                    except ValueError as exc:
                        return self._json({"error": str(exc)})  # 날짜 형식·순서·92일 초과 — 화면이 그대로 보임
                    except OtherCompanyBusy as exc:
                        return self._json({"error": str(exc)})  # 다른 회사 화면에서 수집 중 — 끝난 뒤 다시
                    except RuntimeError:
                        pass  # 이미 누가 수집 중 — 그 진행을 같이 본다
                    return self._json({"running": True, "job": co.collector.job.snapshot()})
                data = mview.notices(co.latest_run(), app.promoted(co), co.held_raw(),
                                     co.docscan.codes() if co.docscan else None,
                                     co.docscan.tasks() if co.docscan else None)
                return self._json({**data, "job": job, "static_version": app.static_version, "resultFormat": RESULT_FORMAT,
                                   "canCollect": not app.viewer, "push": co.push.state if co.push else None,
                                   "docScan": co.docscan.state if co.docscan else None})
            if url.path == "/api/excluded":
                return self._json(mview.excluded(co.latest_run(), app.promoted(co), co.held_raw(),
                                                 co.docscan.tasks() if co.docscan else None))
            if url.path == "/api/docscan":
                # '세부품명 미달' 용역 공고 공고문 확인 진행 — 화면이 찾은 건수가 늘면 세부품명 공고 탭을 다시 받는다
                return self._json(co.docscan.state if co.docscan else {"running": False, "done": 0, "total": 0, "found": 0})
            if url.path == "/api/enrich":
                # 첨부 읽기는 수집할 때 끝나 있다 — 화면이 기다릴 것이 없다
                return self._json({"running": False, "done": 0, "total": 0, "byNo": {}, "keepQualifications": [],
                                   "headquartersRegion": co.held_raw().get("companyRegion")})
            if url.path == "/api/ping":
                # 서버 PC에서 열린 화면이 있다는 표시 — 아이콘(start.sh)이 이 표시로 새 탭을 열지 정함(12/07)
                self._local_mark(".webapp_local_ping")
                # run = 최신 수집 결과 번호 — 열린 화면이 새 결과(자동 수집·NAS로 받은 결과)를 알고 목록을 다시 받는다(12/16)
                # job = 수집 중 — 열린 화면도 자동 수집 진행('수집 중 N%')을 보임(12/16 사용자 요청)
                return self._json({"boot": app.boot, "run": co.store.run_id_if_exists(), "job": co.collector.job.running})
            if url.path == "/api/export-run":
                # NAS 자동 수집 결과를 서버 PC가 받아 감(webapp/resultpush.ResultPull, 12/17) — after보다 늦게 끝난 결과만
                row = co.store.latest_raw()
                if row is None or not (row["finished_at"] or "") > q.get("after", [""])[0]:
                    return self._json({"same": True})
                head = json.dumps({"started_at": row["started_at"], "finished_at": row["finished_at"],
                                   "params": json.loads(row["params"] or "{}"), "doc_products": co.docscan.results if co.docscan else {}},
                                  ensure_ascii=False)
                body = head[:-1] + ', "payload": ' + row["payload"] + "}"  # 저장된 글 그대로 — 다시 풀지 않음
                return self._send(200, body.encode("utf-8"), "application/json; charset=utf-8")
            if url.path == "/api/participation":
                if app.team_remote:
                    return self._remote_participation("GET", co=co)
                return self._json({"participation": co.team.participation, "statuses": STATUSES})
            if url.path == "/api/promote":
                return self._json({"promoted": app.promoted(co)})
            if url.path == "/api/search":
                return self._json(mview.search(q.get("q", [""])[0], co.latest_run(), app.past, co.held_raw()))
            if url.path == "/api/corpus":
                return self._json(mview.corpus(app.past))
            if url.path == "/api/past-live":  # 2026년~ 사업 폴더 목록(webapp/pastlive.py)
                return self._json({"rows": [p for p in app.past.projects if p.get("source") == "사업 폴더"]})
            if url.path == "/api/project":
                pid = q.get("id", [""])[0]
                p = app.past.projects[int(pid)] if pid.isdigit() and int(pid) < len(app.past.projects) else {}
                return self._json({"excerpt": mview.project_excerpt(p) if p else None})
            if url.path == "/api/comments":
                key = q.get("key", [""])[0]
                return self._json({"comments": co.store.comments(key)})
            if url.path == "/api/past":
                return self._json({"projects": app.past.public_list(), "error": app.past.error})
            if url.path == "/api/decisions":
                return self._json({"decisions": co.store.decisions()})
            if url.path == "/api/bidlog":
                return self._json({"entries": app.bidlog_of(co).entries()})
            if url.path == "/api/bidlog/seen":  # 아직 기록 파일이 없으면 null — 화면이 '처음'으로 보고 지금 결과를 본 것으로
                return self._json({"seen": app.result_seen(None, co)})
            if app.team_remote and pa is not app.postaward_test and url.path.startswith("/api/postaward"):
                return self._remote_award("GET")
            if url.path == "/api/postaward":
                return self._json({"items": pa.items()})
            if url.path == "/api/postaward/status":
                # 서류 현황(11/11) — 단계별 파일·담당자가 채울 칸·첨부 제출서류
                return self._json(pa.status(q.get("key", [""])[0]))
            if url.path in ("/api/postaward/file", "/api/postaward/zip", "/api/postaward/hwpx"):
                # 공고 폴더 안 파일 내려받기 — 브라우저는 윈도우 폴더를 열 수 없고 다른 PC는 서버 PC 디스크에 못 들어가서.
                # zip = 단계 폴더 하나를 묶어서(제출용, 11/16)
                try:
                    if url.path.endswith("/zip"):
                        since = q.get("since", [""])[0]
                        name, body = pa.zip(q.get("key", [""])[0], q.get("path", [""])[0], float(since) if since else None)
                    elif url.path.endswith("/hwpx"):
                        name, body = pa.hwpx(q.get("key", [""])[0], q.get("path", [""])[0])
                    else:
                        target = pa.file(q.get("key", [""])[0], q.get("path", [""])[0])
                        name, body = target.name, target.read_bytes()
                except ValueError as err:
                    return self._json({"error": str(err)}, 404)
                self.send_response(200)
                self.send_header("Content-Type", mimetypes.guess_type(name)[0] or "application/octet-stream")
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name))
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return None
            if url.path == "/api/bidlog/bidders":
                # 투찰 업체 전부(11/10) — 없으면 bidders=null(화면이 '결과 다시 받기' 뒤 다시 부름)
                return self._json({"bidders": app.bidlog_of(co).bidders(q.get("id", [""])[0])})
            if url.path == "/api/bidlog.csv":
                return self._send(200, app.bidlog_of(co).csv().encode("utf-8"), "text/csv; charset=utf-8")
            if url.path == "/api/decisions.csv":
                # 판단 기록 내려받기(엑셀에서 바로 열리게 BOM 붙인 UTF-8) — 키워드 조정 검토 때 Claude에게 올려 주는 파일
                return self._send(200, decisions_csv(co.store.decisions(latest_only=False)).encode("utf-8-sig"),
                                  "text/csv; charset=utf-8")
            return self._error(HTTPStatus.NOT_FOUND, "없는 주소")

        def _quant(self, method: str, sub: str, body: dict[str, Any] | None) -> None:
            """정량평가서 준비(quantdocs) — 같은 저장소의 패키지를 그대로 부름. 회사 자료 잠금 묶음은 vault/company.enc."""
            try:
                from quantdocs.web import api as quant_api
            except ImportError as err:
                return self._error(HTTPStatus.SERVICE_UNAVAILABLE,
                                   f"정량평가서 기능을 불러오지 못했습니다 — pip install -r requirements.txt ({err})")
            co = self._quant_company()
            code, ctype, data, extra = quant_api(method, sub, body, base="/api/quant", company=co)
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _quant_company(self) -> str:
            """정량평가서 화면(iframe /quant/?co=grida)이 붙여 보내는 회사 — 모르는 이름이면 지일."""
            cid = (parse_qs(urlparse(self.path).query).get("co") or [""])[0]
            return cid if cid in app.companies else "jiil"

        def _static(self, path: str) -> None:
            name = "index.html" if path in ("", "/") else path.lstrip("/")
            if name in ("v2", "v2/"):  # 새 화면 시험판(2026-11-16) — 기존 화면(/)은 그대로
                name = "v2/index.html"
            if name in ("award-test", "award-test/"):  # 낙찰 후 서류 시험 페이지(11/20) — 같은 화면, 낙찰 후 서류 탭만
                name = "index.html"
            target = (STATIC / name).resolve()
            if STATIC not in target.parents or not target.is_file():
                return self._error(HTTPStatus.NOT_FOUND, "없는 파일")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            cookie = None
            if name.endswith("index.html") and app.token:
                given = self._url_token()
                if given and hmac.compare_digest(given.encode(), app.token.encode()):
                    # HttpOnly·SameSite=Lax, 1년 — 한 번 토큰 주소로 들어오면 그 뒤로는 주소에 토큰이 없어도 된다
                    cookie = f"app_token={app.token}; HttpOnly; SameSite=Lax; Path=/; Max-Age=31536000"
            self._send(200, target.read_bytes(), ctype, cookie)

        # ── POST ──────────────────────────────────────────
        def do_POST(self) -> None:
            url = urlparse(self.path)
            if not self._authorized():
                return self._error(HTTPStatus.UNAUTHORIZED, "접속 토큰이 필요합니다")
            pa, test = app.postaward, url.path.startswith("/api/test/postaward")
            if test:  # 시험 페이지(/award-test) — 운영 목록·폴더와 따로
                url, pa = url._replace(path=url.path.replace("/api/test/", "/api/", 1)), app.postaward_test
                app.seed_award_test()
            co = app.company(parse_qs(url.query))  # 회사 고르기(2026-11-24)
            if not test:
                pa = app.postaward_of(co)
            try:
                if url.path == "/api/import-run":
                    return self._import_run(co)
                if url.path == "/api/bye":  # 서버 PC 화면을 닫음(새로고침 포함) — 다음 ping이 오면 다시 열린 것
                    self._local_mark(".webapp_local_bye")
                    return self._json({"ok": True})
                data = self._body()
                if url.path.startswith("/api/quant/"):
                    return self._quant("POST", url.path[len("/api/quant"):], data)
                if url.path == "/api/docs-upload":
                    return self._json(docs_upload(data))
                if url.path == "/api/docs-manage":
                    return self._json(docs_manage(data))
                if url.path == "/api/collect":
                    if app.viewer:
                        raise RuntimeError(VIEWER_MESSAGE)
                    if os.environ.get("PAUSE_DURING_BACKUP"):
                        if in_backup_window(datetime.now()):
                            raise RuntimeError(BACKUP_MESSAGE)
                        if (reason := busy_reason()):
                            raise RuntimeError(reason + " — 잠시 뒤 다시 눌러 주세요.")
                    cats = data.get("categories") or None
                    job = co.collector.start(
                        days=int(data["days"]) if data.get("days") else None,
                        begin=data.get("begin") or None,
                        end=data.get("end") or None,
                        attachments=bool(data.get("attachments", True)),
                        ai=bool(data.get("ai", False)),
                        categories=list(cats) if cats else None,
                        prespec=bool(data.get("prespec", True)),
                    )
                    return self._json(job.snapshot(), HTTPStatus.ACCEPTED)
                if url.path == "/api/state":
                    name = self._name(data)
                    key = str(data.get("key") or "")
                    if not key:
                        raise ValueError("key가 필요합니다")
                    state = co.store.set_state(
                        key, by=name,
                        status=data.get("status") or None,
                        assignee=(name if data.get("take") else None),
                        clear_status=bool(data.get("clear_status")),
                        clear_assignee=bool(data.get("release")),
                        promote=(bool(data["promote"]) if "promote" in data else None),
                    )
                    return self._json({"key": key, "state": state})
                if url.path == "/api/decision":
                    # 참가·보류·불참 + 사유(2026-10-13 요청) — 참가여부도 같이 바꾼다. status 없음 = 참가여부 해제
                    name = self._name(data)
                    key = str(data.get("key") or "")
                    if not key:
                        raise ValueError("key가 필요합니다")
                    status = data.get("status") or None
                    snapshot = data.get("snapshot") if isinstance(data.get("snapshot"), dict) else {}
                    co.store.add_decision(key, name, status, [str(r) for r in (data.get("reasons") or [])][:12],
                                           str(data.get("memo") or ""), snapshot)
                    state = co.store.set_state(key, by=name, status=status, clear_status=status is None)
                    return self._json({"key": key, "state": state, "decisions": co.store.decisions()})
                if url.path == "/api/comments":
                    name = self._name(data)
                    key = str(data.get("key") or "")
                    body = str(data.get("body") or "").strip()[:2000]
                    if not key or not body:
                        raise ValueError("key와 내용이 필요합니다")
                    co.store.add_comment(key, name, body)
                    return self._json({"comments": co.store.comments(key)})
                if url.path == "/api/bidlog":
                    entry = app.bidlog_of(co).add(data)
                    return self._json({"ok": True, "entry": entry, "entries": app.bidlog_of(co).entries()})
                if url.path == "/api/past-live":  # 서버 PC가 사업 폴더로 만든 과거사업 목록을 보냄(webapp/pastlive.py)
                    from . import pastlive
                    return self._json({"ok": True, "rows": pastlive.receive(app, data.get("rows") or [])})
                if app.team_remote and not test and url.path.startswith("/api/postaward"):
                    return self._remote_award("POST", data)
                if url.path == "/api/postaward":
                    pa.add(str(data.get("no") or ""), str(data.get("title") or ""), str(data.get("work") or ""))
                    return self._json({"ok": True, "items": pa.items()})
                if url.path == "/api/postaward/reset" and test:  # 시험 페이지를 처음 상태로
                    app.reset_award_test()
                    app.seed_award_test()
                    return self._json({"ok": True, "items": app.postaward_test.items()})
                if url.path == "/api/postaward/folder":
                    # 폴더는 공유 폴더 맨 위 '낙찰후서류'(NAS: \\jiilserver\jiil-webapp\낙찰후서류), POSTAWARD_DIR로 바꿈 — 시험은 '낙찰후서류_테스트'
                    import time

                    from .postaward import template_dir
                    key = str(data.get("key") or "")
                    v0 = next((x for x in pa.items() if f"{x.get('no')}-{x.get('ord')}" == key or x.get("no") == key), {})
                    # 이미 폴더가 있으면(적격심사 서류를 받은 공고 등) 이번에 더해진 파일만 zip으로 — 화면이 since로 받음(11/20 사용자)
                    since = time.time() - 5 if v0.get("folder") else None
                    before = {str(x) for x in Path(v0["folder"]).rglob("*.xlsx")} if v0.get("folder") and Path(v0["folder"]).is_dir() else set()
                    # 표준틀은 운영 폴더 것 — 시험 폴더(낙찰후서류_테스트)엔 _표준틀이 없음(NAS 컨테이너는 공유 폴더 주소로 틀을 못 찾아 root/_표준틀을 봄)
                    docs0 = Path(v0["folder"]) / "공고문서" if v0.get("folder") else None
                    had = {x.name for x in docs0.iterdir()} if docs0 and docs0.is_dir() else None
                    folder, _ = pa.prepare(key, app.award_root(test, co), qual_only=data.get("stage") == "qual",
                                           templates=template_dir(app.award_root(False), pa.company), contract_lookup=contract_lookup(pa.own),
                                           refetch=bool(data.get("refetch")))
                    if test:
                        app.fill_award_test_sample(key, folder, before)
                    return self._json({"ok": True, "folder": str(folder), "since": since,
                                       "newDocs": [] if had is None else sorted({x.name for x in (folder / "공고문서").iterdir()} - had), "items": pa.items()})
                if url.path == "/api/postaward/delete":
                    pa.remove(str(data.get("key") or ""))
                    return self._json({"ok": True, "items": pa.items()})
                if url.path == "/api/postaward/check":
                    # 지금 낙찰자 확인 — keys를 주면 그 공고만(다시), 없으면 '대기' 전부
                    from nego import fields as F
                    try:
                        config = load_config()
                        if not config.api.service_key:
                            return self._error(HTTPStatus.CONFLICT, "서버에 나라장터 인증키(NARA_SERVICE_KEY)가 없습니다")
                        base = os.environ.get("SCSBID_BASE_URL", "").strip() or F.SCSBID_BASE_URL
                        client = bidcalc.make_client(config.api)
                        if test:  # 시험 페이지 — 광양을 한 단계씩(개찰 → 낙찰 → 계약)
                            from nego.bidrecommend import default_own_bizno
                            done = app.step_award_test(client, base, default_own_bizno())
                            return self._json({"ok": True, **done, "items": pa.items()})
                        if app.bidlog_pull_of(co):
                            app.bidlog_pull_of(co).pull()
                        pa.sync_bidlog()
                        keys = [str(k) for k in data.get("keys") or []] or None
                        done = pa.check(client, base, keys)
                        done["contracts"] = pa.check_contracts(contract_lookup(pa.own))  # 계약이 올라왔으면 단계를 착공·착수로
                    except (ConfigError, ApiError) as err:
                        key = os.environ.get("NARA_SERVICE_KEY", "")
                        return self._error(HTTPStatus.BAD_GATEWAY, redact(str(err), [key] if key else []))
                    return self._json({"ok": True, **done, "items": pa.items()})
                if url.path == "/api/bidlog/update":
                    app.bidlog_of(co).update(str(data.get("id") or ""), data)
                    return self._json({"ok": True, "entries": app.bidlog_of(co).entries()})
                if url.path == "/api/bidlog/results":
                    # 개찰 결과 받기(11/06) — 결과 없는 기록만, ids를 주면 그 기록만(force면 다시)
                    from nego import fields as F
                    from nego.bidrecommend import default_own_bizno
                    from .bidresult import fill_results, telegram_notify_for
                    try:
                        config = load_config()
                        if not config.api.service_key:
                            return self._error(HTTPStatus.CONFLICT, "서버에 나라장터 인증키(NARA_SERVICE_KEY)가 없습니다")
                        base = os.environ.get("SCSBID_BASE_URL", "").strip() or F.SCSBID_BASE_URL
                        ids = [str(i) for i in data.get("ids") or []] or None
                        # 개찰 알림(텔레그램) — 지일은 지일 방, 그리다는 TELEGRAM_GRIDA_CHAT_ID가 있을 때 그리다 방(11/24)
                        done = fill_results(app.bidlog_of(co), bidcalc.make_client(config.api), base, co.bizno(),
                                            ids=ids, force=bool(data.get("force")), notify=telegram_notify_for(None if co.default else co.id))
                    except (ConfigError, ApiError) as err:
                        key = os.environ.get("NARA_SERVICE_KEY", "")
                        return self._error(HTTPStatus.BAD_GATEWAY, redact(str(err), [key] if key else []))
                    return self._json({"ok": True, **done, "entries": app.bidlog_of(co).entries()})
                if url.path == "/api/dev/analysis":  # 개발자 탭 '분석하기'(11/27) — 외부 AI 없이 규칙 미리 보기·투찰 보정 방향
                    from .devanalysis import analyze
                    log, changes = app.bidlog_of(co), data.get("changes")
                    return self._json(analyze(co.store, None if co.default else co.id, log.entries(),
                                              changes if isinstance(changes, list) else [], log.bidders, run=co.latest_run()))
                if url.path == "/api/dev/proposal":  # 개발자 탭 제안 — 숨기기·적용 요청(요청은 도우미 요청 기록에도, 11/27)
                    from .devanalysis import set_proposal
                    action = str(data.get("action") or "")
                    if action == "request":
                        app.help_question({"q": "[적용 요청] " + str(data.get("text") or data.get("id") or ""), "result": "요청", "tab": "dev",
                                           "who": data.get("who"), "co": co.id})
                    return self._json({"proposals": set_proposal(co.store, str(data.get("id") or ""), action, data.get("n"))})
                if url.path == "/api/help-question":  # 도우미에 직접 적은 질문 모으기(11/24)
                    if app.team_remote:  # 서버 PC — NAS 한 곳에(11/30 사용자), NAS가 안 되면 이 PC에 남김(글·사진을 잃지 않게)
                        import requests
                        base, token = app.team_remote
                        try:
                            res = requests.post(base + "/api/help-question", json=data, timeout=20, headers={"X-App-Token": token})
                            if res.ok or res.status_code == HTTPStatus.BAD_REQUEST:  # 400 = 사진이 잘못됨 — 여기서도 같음
                                return self._send(res.status_code, res.content, "application/json; charset=utf-8")
                        except requests.RequestException:
                            pass
                    app.help_question(data)
                    return self._json({"ok": True})
                if url.path == "/api/bidlog/seen":  # 일정 창에서 본 개찰 결과(공고번호) — PC가 달라도 같게(11/24)
                    return self._json({"seen": app.result_seen(data.get("ids") or [], co)})
                if url.path == "/api/bidlog/delete":
                    app.bidlog_of(co).delete(str(data.get("id") or ""))
                    return self._json({"ok": True, "entries": app.bidlog_of(co).entries()})
                if url.path == "/api/participation":
                    if app.team_remote:
                        return self._remote_participation("POST", data, co=co)
                    return self._json({"ok": True, "participation": co.team.update(data)})
                if url.path == "/api/promote":
                    if app.team_remote:  # 올리기도 판단처럼 NAS 한 곳에(11/25 사용자)
                        return self._remote_promote(data, co)
                    return self._json({"ok": True, "promoted": co.team.promote(data)})
                if url.path == "/api/match":
                    title = str(data.get("title") or "").strip()
                    text = str(data.get("text") or "")
                    if not title and not text.strip():
                        raise ValueError("공고명이나 과업 원문을 입력하세요")
                    return self._json(app.past.score(title, text, top=10))
                return self._error(HTTPStatus.NOT_FOUND, "없는 주소")
            except RuntimeError as err:
                return self._error(HTTPStatus.CONFLICT, str(err))
            except (ValueError, json.JSONDecodeError) as err:
                return self._error(HTTPStatus.BAD_REQUEST, str(err))

        def _import_run(self, co: Company) -> None:
            """서버 PC가 보낸 수집 결과 저장(webapp/resultpush.py) — 본문을 다 받아 확인한 뒤에야 저장해, 끊기면 이전 결과가 그대로다."""
            if not app.viewer:
                return self._error(HTTPStatus.FORBIDDEN, "이 서버는 결과를 받지 않습니다 (WEBAPP_ROLE=viewer일 때만)")
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_IMPORT:
                return self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "수집 결과가 너무 큽니다")
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            payload = data.get("payload") if isinstance(data, dict) else None
            if not isinstance(payload, dict) or not isinstance(payload.get("candidates"), list) \
                    or not data.get("started_at") or not data.get("finished_at"):
                raise ValueError("수집 결과 형식이 아닙니다")
            if int(payload.get("format") or 0) > RESULT_FORMAT:
                raise RuntimeError(f"NAS 코드가 예전 버전입니다(결과 형식 {payload.get('format')}, NAS {RESULT_FORMAT}) — NAS 코드를 먼저 갱신하세요")
            run_id = co.store.import_run(str(data["started_at"]), str(data["finished_at"]), data.get("params") or {}, payload)
            if isinstance(data.get("doc_products"), dict):
                co.docscan.merge(data["doc_products"])
            if run_id is not None:
                app.imported = True  # 수집 뒤처럼 조용해지면 다시 켜 메모리를 비운다 (webapp/autorestart.py)
                logging.getLogger(__name__).info("서버 PC 수집 결과 저장: %d번 — 후보 %d건", run_id, len(payload["candidates"]))
            return self._json({"run_id": run_id, "skipped": run_id is None})

    return Handler


def docs_upload(data: dict[str, Any]) -> dict[str, Any]:
    """웹앱 종 창에서 새 회사 서류 PDF 올리기(2026-11-23 사용자 요청 — 텔레그램 왔다 갔다 없이).
    action 'read' = PDF인지 보고 만료일 후보만(날짜는 사람이 고름), 'save' = end(YYYY-MM-DD, 없으면 유효기간 없음)로 저장 — 텔레그램 /upload와 같은 저장."""
    from datetime import date

    from . import docupload

    folder = docexpiry.docs_dir()
    if not docexpiry.ready(folder):
        raise RuntimeError("회사서류_최신/[최신 서류] 폴더를 찾지 못했습니다 — NAS 웹앱에서 올려 주세요")
    kind = _known_kind(folder, data, allow_new=bool(data.get("new")))
    pdf = _pdf_of(data)
    today = datetime.now().date()
    if data.get("action") == "read":  # PDF인지만 보고 만료일 후보 — 날짜는 PDF에서 읽지 않고 사람이 고름(2026-11-23 사용자 결정)
        base = docupload.date_base(folder, kind, today)
        return {"cands": [docupload.plus_years(base, n).isoformat() for n in (1, 2)]}
    end = date.fromisoformat(str(data["end"])) if data.get("end") else None
    saved, cert, notes = docupload.save_doc(folder, kind, pdf, end, today)
    return {"saved": saved, "cert": cert, "notes": notes, "docs": docexpiry.web_alert(today)}


def _pdf_of(data: dict[str, Any]) -> bytes:
    import base64

    try:
        pdf = base64.b64decode(str(data.get("pdf") or ""), validate=True)
    except ValueError as err:
        raise ValueError("PDF를 읽지 못했습니다") from err
    if not pdf.startswith(b"%PDF"):
        raise ValueError("PDF 파일만 올릴 수 있습니다")
    return pdf


def _known_kind(folder: Path, data: dict[str, Any], allow_new: bool = False) -> str:
    """요청의 서류 종류 — 파일 이름이 되므로 아는 종류만, '새 서류 추가'면 쓸 수 있는 이름만."""
    from . import docupload

    kind = str(data.get("kind") or "")
    if kind in dict(docexpiry.read_docs(folder)) or kind in docupload.kinds(folder) or kind in docexpiry.load_later():
        return kind
    if allow_new and (name := docupload.new_kind_name(kind)):
        # 띄어쓰기만 다른 같은 이름이면 그 서류로(새 줄을 만들지 않음 — 중복 막기, 2026-11-23)
        return docupload.same_kind(folder, name) or name
    raise ValueError("서류 이름을 다시 적어 주세요 (40자 안, 파일 이름에 못 쓰는 기호 빼고)" if allow_new else "모르는 서류 종류입니다")


def docs_manage(data: dict[str, Any]) -> dict[str, Any]:
    """서류 관리 창 — 'edit' = 새 파일 없이 유효기간만 고치기, 'remove' = 목록·알림에서 빼기(파일은 [이전 서류]로) (2026-11-23)."""
    from datetime import date

    from . import docupload

    folder = docexpiry.docs_dir()
    if not docexpiry.ready(folder):
        raise RuntimeError("회사서류_최신/[최신 서류] 폴더를 찾지 못했습니다 — NAS 웹앱에서 해 주세요")
    kind, today = _known_kind(folder, data), datetime.now().date()
    if data.get("action") == "unlater":  # '추가 필요' 알림 지우기
        docexpiry.set_later(kind, None)
        message = "'추가 필요'를 지웠습니다."
    elif data.get("action") == "edit":
        end = date.fromisoformat(str(data["end"])) if data.get("end") else None
        message = docupload.edit_doc(folder, kind, end, today)
    elif data.get("action") == "replace":  # 잘못 올린 파일 바꾸기 — 날짜는 그대로
        message = docupload.replace_doc(folder, kind, _pdf_of(data), today)
    elif data.get("action") == "remove":
        moved, cert = docupload.remove_doc(folder, kind, today)
        message = f"파일 {moved}개를 [이전 서류]로 옮겼습니다." + (f"\n{cert}" if cert else "")
    else:
        raise ValueError("action은 edit·replace·remove·unlater")
    return {"message": message, "docs": docupload.all_docs(folder, today), "alert": docexpiry.web_alert(today)}


def contract_lookup(own_bizno: str = ""):
    """낙찰 후 서류 — 나라장터 계약정보 조회 함수(공고 → 계약 한 줄). 인증키가 없으면 None(계약 값 없이 채움, 11/18).
    own_bizno = 그 회사 사업자번호(비면 지일)."""
    from nego.bidrecommend import default_own_bizno

    from .postaward import find_contract

    try:
        config = load_config()
    except ConfigError:
        return None
    if not config.api.service_key:
        return None
    import dataclasses

    # 계약정보 목록은 하루 7~8천 건(용역) — 서버 기본 max_pages(5쪽 ≈ 5천 건)로는 지일 계약이 잘려 나갈 수 있음(11/18 모의 테스트)
    client, own = bidcalc.make_client(dataclasses.replace(config.api, max_pages=40)), own_bizno or default_own_bizno()
    return lambda v: find_contract(client, v.get("no", ""), v.get("work", ""), own, (v.get("contract") or {}).get("no", ""),
                                   since=v.get("contractScan") or (v.get("winner") or {}).get("date", ""))


def decisions_csv(rows: list[dict[str, Any]]) -> str:
    """판단 기록 → CSV(한 판단 한 줄, 바꾼 이력 포함). 집계는 화면/Claude가 한다."""
    import csv
    import io

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["판단일시", "판단자", "참가여부", "사유", "메모", "공고번호", "차수", "공고명", "공고종류", "낙찰방법", "업무",
                "금액", "수요기관", "관심키워드", "검토필요_제외키워드", "원래_제외사유", "싱크로율", "자격"])
    for d in rows:
        sn = d.get("snapshot") or {}
        w.writerow([d["decided_at"], d["decided_by"], d["status"] or "(해제)", " / ".join(d["reasons"]), d.get("memo") or "",
                    sn.get("notice_no"), sn.get("notice_ord"), sn.get("title"), sn.get("kind"), sn.get("category"),
                    sn.get("work_type"), sn.get("budget"), sn.get("demand_institution"),
                    ", ".join(sn.get("matched_keywords") or []), sn.get("review_exclude") or "",
                    sn.get("excluded_reason") or "", sn.get("sync_level") or "", sn.get("qual_summary") or ""])
    return buf.getvalue()


def busy_now(app: App) -> bool:
    """수집·세부품명 확인·정량평가서 작업 중이면 True — 다시 켜면 끊기는 일들."""
    quant = sys.modules.get("quantdocs.web")  # 정량평가서 탭을 안 썼으면 불러오지 않는다
    return bool(any(c.collector.job.running or (c.docscan is not None and c.docscan.state["running"])
                    for c in (getattr(app, "companies", None) or {"": app}).values()) or (quant is not None and quant.busy()))


def stage_now(app: App) -> str:
    """지금 도는 수집·공고문 확인 단계 한 줄(메모리 기록용 — webapp/autorestart.py). 아무것도 안 돌면 빈 글."""
    out = []
    for c in (getattr(app, "companies", None) or {}).values():
        job = c.collector.job
        if job.running:
            out.append(f"{c.name} 수집 {job.pct}% {job.stage}")
        if c.docscan is not None and c.docscan.state["running"]:
            out.append(f"{c.name} 공고문 확인 {c.docscan.state['done']}/{c.docscan.state['total']}")
    return " · ".join(out)


def build_app(db_path: Path, token: str | None, past: PastIndex | None = None, collector: Collector | None = None,
              backup_dir: Path | None = None) -> App:
    store = Store(db_path)
    past = past or PastIndex.load()
    docscan = DocScan(store.path.parent / "doc_products.json")
    app = App(store, past, collector or Collector(store, past, docscan=docscan), token, backup_dir=backup_dir, docscan=docscan)
    # 다른 회사(config/companies.json — 2026-11-24 그리다) — 수집 결과·판단 기록은 data/<id>/에 따로
    for row in list_companies():
        if row["id"] != "jiil":
            app.add_company(row["id"], row.get("name") or row["id"], row.get("fullName") or "", backup_dir=backup_dir)
    return app


def start_nightly(app: App) -> None:
    from nego import fields as F
    from nego.bidrecommend import default_own_bizno
    from .bidnightly import Nightly, default_dirs

    def make_client():
        try:
            config = load_config()
        except ConfigError:
            return None
        if not config.api.service_key:
            return None
        base = os.environ.get("SCSBID_BASE_URL", "").strip() or F.SCSBID_BASE_URL
        return bidcalc.make_client(config.api), base

    pull = getattr(app, "bidlog_pull", None)
    Nightly(app.store.path.parent, app.bidlog, app.latest_run, make_client, default_own_bizno(),
            postaward=None if app.team_remote else app.postaward,  # 서버 PC는 NAS 목록을 씀 — 낙찰 확인도 NAS가
            before=pull.pull if pull else None).start()
    # 그리다 등 다른 회사도 같은 밤 작업(2026-11-24 사용자 결정) — 그 회사 투찰 기록·수집 결과·사업자번호로,
    # 낙찰 후 서류도 그 회사 목록(2026-11-26). 엑셀·성적표는 투찰 이력 폴더 안 <회사 이름>/ 폴더에
    _, archive = default_dirs()
    for co in app.companies.values():
        if co.default:
            continue
        Nightly(co.store.path.parent, app.bidlog_of(co), co.latest_run, make_client, co.bizno(),
                postaward=None if app.team_remote else co.postaward,
                before=co.bidlog_pull.pull if co.bidlog_pull else None,
                archive_dir=archive / co.name, company=co.id).start()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="webapp", description="입찰 공고 싱크로율 탐색기 (사내 웹앱)")
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    parser.add_argument("--db", default=os.environ.get("WEBAPP_DB", "data/webapp.sqlite3"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")

    token = os.environ.get("APP_TOKEN", "").strip() or None
    local_only = args.host in ("127.0.0.1", "localhost", "::1")
    if not token and not local_only:
        # 사내망에 열 때는 토큰 없이 열지 않는다 — 누구나 수집(API 호출)을 돌리지 못하게.
        token = secrets.token_urlsafe(9)

    # 판단 기록 백업 폴더 — 구글 드라이브 데스크톱이 동기화하는 폴더 (webapp/backup.py). 비어 있으면 백업하지 않는다
    backup_dir = Path(os.environ["BACKUP_DIR"].strip()) if os.environ.get("BACKUP_DIR", "").strip() else None
    app = build_app(Path(args.db), token, backup_dir=backup_dir)
    for co in app.companies.values():  # 낙찰되면 여기에 공고 폴더를 만듦(open_won) — 다른 회사는 그 안 <회사 이름>/
        app.postaward_of(co).root = app.award_root(co=co)
    app.viewer = os.environ.get("WEBAPP_ROLE", "").strip() == "viewer"
    for co in app.companies.values():
        co.collector.today_only = app.viewer
    # 서버 PC — 수집이 끝나면 결과를 NAS로 보낸다(webapp/resultpush.py). 판단 기록은 NAS에만 쌓이므로 아래 시트 쓰기는 끈다
    push_url = os.environ.get("RESULT_PUSH_URL", "").strip()
    if push_url and not app.viewer:
        for co in app.companies.values():  # 회사마다 따로 보낸다 — NAS는 ?co=<id>로 그 회사 결과로 저장
            co.push = ResultPush(push_url, os.environ.get("RESULT_PUSH_TOKEN", "").strip() or token, co.store, co.docscan,
                                 lambda: busy_now(app),
                                 Path(args.db).parent / ("result_push.json" if co.default else f"{co.id}/result_push.json"),
                                 company=None if co.default else co.id)
            co.push.start()
            # NAS 자동 수집 결과를 받아 와 서버 PC 화면에도(12/17, 12/21 그리다도)
            ResultPull(push_url, os.environ.get("RESULT_PUSH_TOKEN", "").strip() or token, co.store, co.docscan, co.push,
                       company=None if co.default else co.id).start()
        app.push = app.companies["jiil"].push
        app.team_remote = (push_url.rstrip("/"), os.environ.get("RESULT_PUSH_TOKEN", "").strip() or token or "")
    if backup_dir is not None:
        app.team.backup_now()
        # 로그인하자마자 서버가 뜨면 구글 드라이브가 아직 연결되기 전일 수 있어 2분 뒤 한 번 더
        timer = threading.Timer(120, app.team.backup_now)
        timer.daemon = True
        timer.start()
    # 텔레그램 보고에 나간 공고 → 판단 기록 '미판단' (bot-state 브랜치의 보고 기록을 몇 분마다 받아 합친다)
    def on_report(entry: dict) -> int:
        kind = entry.get("kind") or ""
        co = app.companies.get(entry.get("company") or "jiil")  # 그리다 보고 → 그리다 판단 기록(2026-11-24)
        if co is None:
            return 0
        if co.default and (entry.get("date") or "") >= (app.reports.get(kind, {}).get("date") or ""):
            app.reports[kind] = entry  # 텔레그램 명령어(/notice 등)는 지일만
        return co.team.merge_report(entry)

    ReportSync(on_report).start()
    # 매일 22시 투찰 이력 자동 수집 — 투찰내역 결과·입찰 공고 개찰 결과(추천 보정 자료)·투찰이력.xlsx·주간 성적표 (webapp/bidnightly.py)
    # 서버 PC 투찰 기록 받아 오기(NAS, 11/10) — 평일 8~19시 1시간마다, 사본은 data/bidlog_서버PC/ (webapp/bidlogpull.py)
    pull_url = os.environ.get("BIDLOG_PULL_URL", "").strip()
    if pull_url:
        from .bidlogpull import MIRROR_DIR, BidLogPull, CombinedLog, MirrorLog
        mirror = MirrorLog(app.store.path.parent / MIRROR_DIR)
        app.bidlog = CombinedLog(app.bidlog, mirror)
        app.postaward.bidlog = app.bidlog
        app.bidlog_pull = BidLogPull(mirror, pull_url, os.environ.get("BIDLOG_PULL_TOKEN", "").strip() or token or "")
        app.bidlog_pull.start()
        for co in app.companies.values():  # 그리다 등도 같은 방식(2026-11-26 — 그 회사 낙찰 후 서류가 투찰 기록을 보게)
            if co.default:
                continue
            mirror = MirrorLog(co.store.path.parent / MIRROR_DIR)
            co.bidlog = CombinedLog(co.bidlog, mirror)
            co.postaward.bidlog = co.bidlog
            co.bidlog_pull = BidLogPull(mirror, pull_url, os.environ.get("BIDLOG_PULL_TOKEN", "").strip() or token or "", company=co.id)
            co.bidlog_pull.start()
    # 보기 전용(NAS)은 기본 끔 — 낙찰 후 서류 확인이 이 밤 작업에 있어 NAS는 BID_NIGHTLY=1로 켠다
    if os.environ.get("BID_NIGHTLY", "0" if app.viewer else "1").strip() != "0":
        start_nightly(app)
    # 평일 7·9·11·14·17시 자동 수집(지일·그리다 화면 — 12/21 그리다도, 오늘 게시분) — AUTO_COLLECT=1(또는 "2026-12-18 11:00" = 그 회차부터)인 곳에서만.
    # 12/17 사용자 결정: NAS가 맡고, 서버 PC는 아침 '불러오기'(7일치 — NAS 메모리 한도를 넘음)만. 보기 전용이어도 자동 수집은 돈다
    auto = os.environ.get("AUTO_COLLECT", "").strip()
    if auto and auto != "0":
        start_auto([co.collector for co in app.companies.values()], since="" if auto == "1" else auto)  # 지일 먼저, 끝나면 그리다(12/21)
    # 텔레그램 명령어(/notice·/deadline) — TELEGRAM_COMMANDS=1인 곳(NAS)에서만 (webapp/telegrambot.py)
    bot = TelegramBot.from_env(app.latest_run, lambda: app.reports)
    if bot is not None:
        bot.start()
    # 예외 낱말 후보 HTML '제출' 파일(다운로드 폴더) → jiil 반영·묶음 다시 잠금·병합 (webapp/exclusionsync.py)
    ExclusionSync().start()
    # 과거사업 목록에 2026년~ 사업 폴더(진행 중·실행완료) — 서버 PC가 만들어 NAS로 보내고, NAS는 받은 목록을 씀(webapp/pastlive.py, 11/20)
    from . import pastlive
    pastlive.start(app)
    # 낙찰 후 서류 폴더 NAS ↔ 사내 공유 폴더 맞추기 — 서버 PC .env POSTAWARD_SHARE_DIR가 있을 때만 (webapp/awardsync.py, 11/17)
    from .awardsync import AwardShareSync
    award_sync = AwardShareSync.from_env()
    if award_sync is not None:
        award_sync.start()
    # NAS에서만 — 수집이 끝나면 다시 켜 메모리를 비운다 (webapp/autorestart.py)
    restart_file = os.environ.get("WEBAPP_RESTART_FILE", "").strip()
    if restart_file:
        RestartAfterCollect(Path(restart_file), lambda: any(c.collector.job.finished_at is not None
                                                            for c in app.companies.values()) or app.imported,
                            lambda: busy_now(app), stage=lambda: stage_now(app)).start()
    if app.past.error:
        logging.warning(app.past.error)
    else:
        logging.info("과거 실적 %d건 로드 (%s)", len(app.past.projects), app.past.repo)
    if not os.environ.get("NARA_SERVICE_KEY"):
        logging.warning("NARA_SERVICE_KEY 없음 — 화면은 뜨지만 '나라장터에서 불러오기'는 실패합니다")

    httpd = QuietServer((args.host, args.port), make_handler(app))
    shown = "localhost" if local_only else args.host
    print(f"\n  입찰 공고 싱크로율 탐색기: http://{shown}:{args.port}/" + (f"?t={token}" if token else ""))
    if not local_only:
        print("  (0.0.0.0이면 이 PC의 사내 IP로 바꿔 팀원에게 공유. 토큰이 든 주소는 사내에서만 공유하세요)")
    if backup_dir is not None:
        print(f"  판단 기록 백업: {backup_dir}" + ("" if backup_dir.exists() else "  ⚠ 폴더가 없습니다 — 구글 드라이브가 켜져 있는지 확인하세요"))
    else:
        print("  판단 기록 백업: 꺼져 있음 (환경변수 BACKUP_DIR에 구글 드라이브 폴더를 적으면 켜집니다)")
    if app.viewer:
        print("  결과 보기 전용: 수집 버튼 없음, 서버 PC가 보낸 결과를 받습니다")
    if app.push is not None:
        print("  수집 결과 보내기: 켜짐")
    print("  종료: Ctrl+C\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
