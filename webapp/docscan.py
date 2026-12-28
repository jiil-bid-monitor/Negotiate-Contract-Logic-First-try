"""공고문 세부품명 확인 — 수집이 끝난 뒤 뒤에서 (2026-10-20, 팀원 레포 10/19 이식).

'세부품명 미달'(키워드·세부품명 하나만 안 맞고 다른 조건은 통과, `Candidate.only_keyword_miss`)인 **용역** 공고의
첨부를 참가자격 절이 나오는 문서까지 읽어(`nego/doc_products.py`), 지일 등록 세부품명을 요구하면 '세부품명 공고' 탭에
싣는다(`mview.notices`의 doc_products). 수백 건이라 수집 작업 안에서 읽으면 수집이 몇 배 길어져, 결과를 저장해
화면에 띄운 **뒤에** 따로 돈다. 한 번 읽은 공고는 `data/doc_products.json`에 남겨 다음 수집 때 다시 읽지 않는다.

(2026-12-01 대표님 지시) 같은 '세부품명 미달' 공고는 업무와 상관없이 과업 문서의 '과업 범위·내용' 절에 지일 사업 낱말
(taskScopeWords — 건축·실내·인테리어)이 있는지도 본다(`nego/task_scope.py`) — 있으면 수집 공고 목록에 싣는다(`mview.notices`
`fromTask`). 결과는 같은 파일 `task` 칸({word, line, file}, 없으면 빈 칸).

(2026-12-23 사용자) 그렇게 올라온 나라장터 밖 공고(국방전자조달 등)는 면허 정보가 없어 '자격 미확인'으로만 보였음 — 본 수집과
같은 판정(`judge`, collect.py)으로 공고문 참가자격까지 읽어 `judged` 칸에(카드 칸 + 빠지면 `excluded_reason`). 예전 회차에서
이어 붙은 카드는 `unjudged_external`로 다음 회차의 '자격 미확인 다시 받기'에 넣어 새로 받게 한다.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import requests

from nego.extsites import KEPCO

log = logging.getLogger(__name__)

# 나라장터·g2b 서버에 몰아서 요청하지 않는다
PAUSE_SECONDS = 0.3
# 나라장터 공고번호(R26BK01866090·예전 20261217355) — 그 밖(2026UMM…·E0126…·B5202…)은 나라장터 밖 사이트
_NARA_NO = re.compile(r"^(R\d{2}[A-Z]{2}\d+|\d{11})")
# 회사(지일·그리다)를 통틀어 한 번에 한 회사만 읽는다 — 같은 공고의 큰 첨부를 두 회사가 동시에 읽어 NAS 웹앱이 1.96GB까지 찼음
# (12/23 17시 회차, 국방 기계공사 '참고자료.zip' 11분, 한도 2GB)
_ONE_AT_A_TIME = threading.Lock()


def _external(entry: dict[str, Any], no: str) -> bool:
    """저장된 공고가 나라장터 밖 사이트 공고인지 — 12/23 전 결과엔 `source`가 없어 번호 모양으로."""
    return bool(entry.get("source")) or ("source" not in entry and not _NARA_NO.match(no))


class DocScan:
    def __init__(self, path: Path, finder: Callable[..., tuple[list[str], str | None]] | None = None,
                 task_finder: Callable[..., dict[str, str] | None] | None = None):
        self.path = path
        self._finder = finder
        self._task_finder = task_finder
        self._judge: Callable[[Any, requests.Session], dict[str, Any] | None] | None = None
        self._lock = threading.Lock()
        self.results: dict[str, dict[str, Any]] = self._read()
        self.state = {"running": False, "done": 0, "total": 0, "found": 0}
        self.peers: list["DocScan"] = []  # 다른 회사 공고문 확인(webapp/company.link_collectors)

    def _peer_entry(self, no: str) -> dict[str, Any]:
        """다른 회사가 이미 읽은 같은 공고 결과 — 두 회사가 같은 첨부를 따로 받던 것을 한 번만(12/28 사용자)."""
        for peer in self.peers:
            with peer._lock:
                entry = peer.results.get(no)
            if entry:
                return dict(entry)
        return {}

    def _read(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.results, ensure_ascii=False, indent=1), encoding="utf-8")

    def codes(self) -> dict[str, list[str]]:
        """{공고번호: 공고문이 요구한 지일 등록 세부품명} — 찾은 것만."""
        with self._lock:
            return {no: r["codes"] for no, r in self.results.items() if r.get("codes")}

    def tasks(self) -> dict[str, dict[str, Any]]:
        """{공고번호: {word, line, file}} — 과업 범위 절에서 지일 사업 낱말을 찾은 것만. 나라장터 밖 공고는 판정 결과(`judged`)도."""
        with self._lock:
            return {no: {**r["task"], **({"judged": r["judged"]} if r.get("judged") else {})}
                    for no, r in self.results.items() if self._task_ok(r.get("task"))}

    def unjudged_external(self) -> dict[str, str]:
        """과업 범위로 올라왔는데 자격을 아직 판정 못 한 나라장터 밖 공고 {공고번호: 게시일} — 다음 회차에 다시 받는다."""
        with self._lock:
            return self.unjudged_external_locked()

    def unjudged_external_locked(self) -> dict[str, str]:
        return {no: r.get("posted") or "" for no, r in self.results.items()
                if self._task_ok(r.get("task")) and "judged" not in r and _external(r, no)}

    @staticmethod
    def _task_ok(task: dict[str, str] | None) -> bool:
        """예전 규칙으로 찾은 결과도 지금 규칙(절차·자격 낱말 속 '건축' 안 셈, 12/01)으로 다시 봄 — 저장된 항목 줄로."""
        if not task:
            return False
        from nego.task_scope import line_hit

        return bool(line_hit(task.get("line", ""), [task.get("word", "")]))

    def merge(self, results: dict[str, dict[str, Any]]) -> None:
        """서버 PC가 읽어 보낸 결과를 합친다(webapp/resultpush.py) — NAS는 수집을 안 해 직접 읽지 않는다."""
        with self._lock:
            self.results.update(results)
            self._save()

    @staticmethod
    def _needs(entry: dict[str, Any] | None, notice: Any) -> tuple[bool, bool]:
        """(세부품명 확인이 남았나, 과업 범위 확인이 남았나) — 세부품명은 용역 공고만."""
        entry = entry or {}
        stale = bool(entry.get("task")) and not DocScan._task_ok(entry.get("task"))  # 지금 규칙으론 안 맞음 — 다시 읽어 다른 항목을 봄
        return (getattr(notice, "work_type", "") == "용역" and "codes" not in entry), "task" not in entry or stale

    def _needs_judge(self, notice: Any) -> bool:
        """과업 범위가 맞은 나라장터 밖 공고인데 자격 판정이 아직 없나(판정 함수가 있을 때만)."""
        entry = self.results.get(notice.notice_no) or {}
        return self._judge is not None and bool(getattr(notice, "source", None)) and "judged" not in entry

    def start(self, notices: list[Any], held_products: set[str], words: list[str] | None = None,
              judge: Callable[[Any, requests.Session], dict[str, Any] | None] | None = None,
              seen: set[str] | None = None) -> None:
        """아직 안 읽은 공고만 데몬 스레드로 읽는다. 이미 도는 중이면 이번 요청은 건너뛴다(다음 수집 때 이어서).
        `words`(과업 범위 낱말)가 없으면 과업 범위는 안 본다. `judge(공고, 세션)` — 과업 범위가 맞은 나라장터 밖 공고의 자격 판정.
        `seen`: 이번 수집이 받은 공고번호 — 다시 받았는데 대상(`notices`)이 아니면 더는 과업 범위 공고가 아니라 다시 받지 않게 적어 둠."""
        words = [w for w in (words or []) if w]
        # 한전 공고는 읽지 않는다 — 지일 431·그리다 260건을 읽어 맞은 공고 0건, 두 회사가 같은 공고를 1초 간격으로 몰아 받다
        # 12/23 저녁부터 한전이 회사 주소를 막음(12/28 확인)
        notices = [n for n in notices if getattr(n, "source", None) != KEPCO]
        with self._lock:
            if self.state["running"]:
                return
            self._judge = judge
            targets = {n.notice_no for n in notices}
            gone = [no for no in set(seen or ()) - targets if no in self.unjudged_external_locked()]
            for no in gone:
                self.results[no]["judged"] = {"gone": True}
            if gone:
                self._save()
            todo = [n for n in notices if any(self._needs(self.results.get(n.notice_no), n)[:1 if not words else 2])
                    or (self._needs_judge(n) and self._task_ok((self.results.get(n.notice_no) or {}).get("task")))]
            found = sum(1 for n in notices if (self.results.get(n.notice_no) or {}).get("codes")
                        or self._task_ok((self.results.get(n.notice_no) or {}).get("task")))
            self.state = {"running": bool(todo), "done": 0, "total": len(todo), "found": found}
        if not todo:
            return
        log.info("공고문 확인 시작: 세부품명 미달 공고 %d건", len(todo))
        threading.Thread(target=self._work, args=(todo, held_products, words), name="doc-scan", daemon=True).start()

    def _work(self, todo: list[Any], held_products: set[str], words: list[str] | None = None) -> None:
        finder, task_finder = self._finder, self._task_finder
        if finder is None:
            from nego.doc_products import required_held_products as finder
        if task_finder is None:
            from nego.task_scope import find_task_scope as task_finder
        session = requests.Session()
        _ONE_AT_A_TIME.acquire()
        try:
            for n in todo:
                need_codes, need_task = self._needs(self.results.get(n.notice_no), n)
                need_task = need_task and bool(words)
                need_judge = self._needs_judge(n)
                update: dict[str, Any] = {"source": getattr(n, "source", None) or "", "posted": getattr(n, "posted_at", None) or ""}
                # 다른 회사가 읽은 결과 — 세부품명은 요구 목록 전부(`req`)에서 우리 등록 품목만, 과업 범위 낱말은 두 회사가 같아 그대로
                peer = self._peer_entry(n.notice_no)
                if need_codes and "req" in peer:
                    update.update(codes=[c for c in peer["req"] if c in held_products], file=peer.get("file"), req=peer["req"])
                    need_codes = False
                if need_task and "task" in peer:
                    update["task"], need_task = peer["task"], False
                fetched = need_codes or need_task  # 내려받은 공고만 쉬어 감
                try:
                    if need_codes:
                        req, file_name = finder(n, None, session)
                        update.update(codes=[c for c in req if c in held_products], file=file_name, req=req)
                    if need_task:
                        update["task"] = task_finder(n, words, session) or {}
                    task = update.get("task", (self.results.get(n.notice_no) or {}).get("task"))
                    if need_judge and self._task_ok(task):  # 자격 판정은 회사마다 보유 자격이 달라 늘 따로
                        update["judged"] = self._judge(n, session) or {}
                        fetched = True
                except Exception as err:  # noqa: BLE001 — 한 건이 실패해도 나머지는 계속, 다음 수집 때 다시 읽는다
                    log.warning("공고문 확인 실패 [%s]: %s", n.notice_no, err)
                    self.state["done"] += 1
                    continue
                with self._lock:
                    entry = dict(self.results.get(n.notice_no) or {})
                    entry.update(update, at=datetime.now().isoformat(timespec="seconds"))
                    self.results[n.notice_no] = entry
                    self._save()
                    self.state["done"] += 1
                    if entry.get("codes") or entry.get("task"):
                        self.state["found"] += 1
                if fetched:
                    time.sleep(PAUSE_SECONDS)
        finally:
            _ONE_AT_A_TIME.release()
            self._judge = None  # 판정 함수가 쥔 이번 수집의 공고들을 놓아줌
            self.state["running"] = False
            log.info("공고문 확인 끝: %d건 중 %d건에서 지일 세부품명·과업 범위 낱말 찾음", self.state["total"], self.state["found"])
