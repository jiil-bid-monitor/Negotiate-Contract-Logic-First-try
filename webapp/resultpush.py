"""서버 PC의 수집 결과를 NAS 웹앱으로 보낸다 (2026-11-05 사용자 결정).

30일치 수집은 메모리 최고 약 2.5GB라 NAS 웹앱 제한(2GB)을 넘어 서버 PC에서 돌리고, 팀원은 NAS 화면에서 결과를 본다.
서버 PC `.env`에 RESULT_PUSH_URL(NAS 웹앱 주소)이 있을 때만 켜진다. 수집과 공고문 세부품명 확인이 모두 끝나면 보내고,
실패하면(NAS가 꺼짐·재시작 중 등) POLL_SECONDS 뒤 다시 시도한다. 받는 쪽은 `server.py`의 /api/import-run —
본문을 다 받아 한 번에 저장하므로 보내다 끊겨도 NAS는 이전 결과를 그대로 보여 준다.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import requests

log = logging.getLogger(__name__)

POLL_SECONDS = 60
FIRST_DELAY_SECONDS = 15
TIMEOUT_SECONDS = 600  # 30일치 본문은 수십 MB — NAS가 받아 저장하는 시간까지
RUN_META = ("id", "started_at", "finished_at", "params")


class ResultPush:
    def __init__(self, url: str, token: str | None, store: Any, docscan: Any, busy: Callable[[], bool],
                 state_path: Path, post: Callable[..., Any] = requests.post, company: str | None = None):
        # company: 지일 말고 다른 회사(2026-11-24 회사 고르기) — NAS가 그 회사 결과로 저장하게 ?co=<id>
        self.url = url.rstrip("/") + "/api/import-run" + (f"?co={company}" if company else "")
        self.token = token
        self.store = store
        self.docscan = docscan
        self.busy = busy
        self.state_path = state_path
        self._post = post
        # {"run": 마지막으로 보낸 결과 번호, "at": 보낸 시각, "error": 마지막 실패 사유, "skipped": NAS가 더 최신 결과가 있어 안 넣음}
        self.state: dict[str, Any] = self._read()

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"run": None, "at": None, "error": None}
        return data if isinstance(data, dict) else {"run": None, "at": None, "error": None}

    def _save(self) -> None:
        self.state_path.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")

    def step(self) -> bool:
        """보낼 결과가 있으면 한 번 보낸다. 보냈으면 True, 보낼 게 없거나 실패하면 False."""
        if self.busy():  # 세부품명 확인까지 끝나야 '세부품명 공고' 탭 자료가 함께 간다
            return False
        run_id = self.store.run_id_if_exists()
        if run_id is None or run_id == self.state.get("run"):
            return False
        run = self.store.run(run_id)
        if run is None:
            return False
        body = {"started_at": run["started_at"], "finished_at": run["finished_at"], "params": run["params"],
                "payload": {k: v for k, v in run.items() if k not in RUN_META},
                "doc_products": self.docscan.results}
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        del run, body
        try:
            res = self._post(self.url, data=data, timeout=TIMEOUT_SECONDS,
                             headers={"Content-Type": "application/json", "X-App-Token": self.token or ""})
            if res.status_code != 200:
                raise OSError(f"NAS 응답 {res.status_code}: {res.text[:200]}")
        except (OSError, requests.RequestException) as err:  # requests 오류의 주소·토큰은 싣지 않는다
            message = str(err) if isinstance(err, OSError) and not isinstance(err, requests.RequestException) \
                else f"NAS에 연결하지 못했습니다 ({type(err).__name__})"
            if message != self.state.get("error"):
                log.warning("수집 결과를 NAS로 보내지 못했습니다 — 1분 뒤 다시 시도: %s", message)
            self.state["error"] = message
            self._save()
            return False
        try:
            skipped = bool(res.json().get("skipped"))
        except (AttributeError, ValueError):
            skipped = False
        self.state = {"run": run_id, "at": datetime.now().isoformat(timespec="seconds"), "error": None, "skipped": skipped}
        self._save()
        log.info("수집 결과 %d번을 NAS로 보냈습니다 (%.1fMB)%s", run_id, len(data) / 1024 ** 2,
                 " — NAS에 더 최신 결과가 있어 저장되지 않음" if skipped else "")
        return True

    def start(self) -> None:
        stop = threading.Event()

        def loop() -> None:
            if stop.wait(FIRST_DELAY_SECONDS):
                return
            while True:
                try:
                    self.step()
                except Exception:  # noqa: BLE001 — 보내기 실패가 웹앱을 멈추면 안 된다
                    log.exception("수집 결과 보내기 실패")
                if stop.wait(POLL_SECONDS):
                    return

        threading.Thread(target=loop, name="result-push", daemon=True).start()


class ResultPull:
    """NAS 자동 수집 결과를 서버 PC로 받아 온다(12/17 사용자 결정 — 자동 수집은 NAS가 하고 서버 PC 화면에도 보이게).
    1분마다 NAS /api/export-run에 '이 PC 최신 결과보다 늦게 끝난 결과'를 묻고, 자동 수집 결과면 저장한다.
    받은 결과는 ResultPush가 NAS로 되돌려 보내지 않게 보낸 것으로 적는다.
    NAS에 못 넘긴 버튼 수집 결과에만 있는 마감 전 공고가 있으면 합쳐 저장하고, 합친 결과는 NAS로 보낸다(2026-12-28 사용자 —
    자동 수집이 더 늦게 끝나면 버튼 수집에서만 찾은 공고가 안 보였음)."""

    def __init__(self, url: str, token: str | None, store: Any, docscan: Any, push: ResultPush | None,
                 get: Callable[..., Any] = requests.get, company: str | None = None):
        self.url = url.rstrip("/") + "/api/export-run"
        self.company = company
        self.token = token
        self.store, self.docscan, self.push, self._get = store, docscan, push, get

    def _undelivered(self) -> dict[str, Any] | None:
        """이 PC 최신 결과가 NAS에 안 들어간 버튼 수집(또는 합친 결과)이면 그 결과."""
        if self.push is None:
            return None
        run_id = self.store.run_id_if_exists()
        if run_id is None or (run_id == self.push.state.get("run") and not self.push.state.get("skipped")):
            return None
        run = self.store.run(run_id)
        params = (run or {}).get("params") or {}
        return None if params.get("auto") and not params.get("merged") else run

    def _missing_cards(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        """NAS 자동 결과(`payload`)에 없는 마감 전 후보. 자동 수집이 제외·취소한 공고(`seen_dropped`)는 안 더한다."""
        local = self._undelivered()
        if not local or local.get("format") != payload.get("format"):
            return []
        known = {c.get("notice_no") for key in ("candidates", "rejected") for c in payload.get(key) or []}
        known |= set(payload.get("seen_dropped") or [])
        open_now = {c.get("notice_no") for c in self.store.pool_cards(payload.get("format"))}
        return [c for c in local.get("candidates") or []
                if c.get("notice_no") in open_now and c.get("notice_no") not in known]

    def step(self) -> int | None:
        """새 자동 수집 결과를 받아 저장했으면 그 번호."""
        params = {"after": self.store.latest_finished()}
        if self.company:
            params["co"] = self.company
        try:
            res = self._get(self.url, params=params, timeout=TIMEOUT_SECONDS, headers={"X-App-Token": self.token or ""})
            if res.status_code != 200:
                return None
            data = res.json()
        except (requests.RequestException, ValueError):  # NAS가 꺼짐·다시 켜는 중 — 다음 차례에
            return None
        if data.get("same") or not (data.get("params") or {}).get("auto") or not isinstance(data.get("payload"), dict):
            return None
        payload, params, finished = data["payload"], data["params"], str(data["finished_at"])
        extra = self._missing_cards(payload)
        if extra:
            cards = sorted((payload.get("candidates") or []) + extra,
                           key=lambda c: (c.get("deadline") is None, (c.get("deadline") or "")[:10]))
            payload = {**payload, "candidates": cards, "stats": {**(payload.get("stats") or {}), "candidates": len(cards)}}
            params = {**params, "merged": True}
            # NAS는 자기 최신 결과보다 나중에 끝난 것만 받는다 — 두 PC 시계가 달라도 자동 결과보다 뒤로
            after = (datetime.fromisoformat(finished) + timedelta(seconds=1)).isoformat(timespec="seconds")
            finished = max(datetime.now().isoformat(timespec="seconds"), after)
        run_id = self.store.import_run(str(data["started_at"]), finished, params, payload)
        if run_id is None:
            return None
        if isinstance(data.get("doc_products"), dict):
            self.docscan.merge(data["doc_products"])
        if self.push is not None and not extra:  # 합친 결과는 NAS에 없는 공고가 있어 보낸다
            self.push.state.update(run=run_id, skipped=False)
            self.push._save()
        log.info("NAS 자동 수집 결과(%s시)를 받았습니다: %d번%s", data["params"]["auto"][:2], run_id,
                 f" — 버튼 수집에서만 찾은 마감 전 공고 {len(extra)}건을 합침" if extra else "")
        return run_id

    def start(self) -> None:
        def loop() -> None:
            while True:
                threading.Event().wait(POLL_SECONDS)
                try:
                    self.step()
                except Exception:  # noqa: BLE001 — 받아 오기가 웹앱을 멈추면 안 된다
                    log.exception("NAS 수집 결과 받아 오기 실패")

        threading.Thread(target=loop, name="result-pull", daemon=True).start()
