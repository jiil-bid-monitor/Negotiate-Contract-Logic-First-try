"""'최근 N일' 버튼 수집이 그 앞 게시분(30일까지)의 마감 전 공고를 채우는지 (12/22 사용자 결정)."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from nego import qualify
from nego.models import notice_from_raw
from nego.pipeline import Fetched, RunStats, window_begin
from tests import fixtures
from tests.test_webapp import FakePast, config_with_key
from webapp.collect import Collector
from webapp.store import Store


def _notices(deadline: str):
    notices = [notice_from_raw(raw, "용역") for raw in fixtures.service_notices()]
    for n in notices:
        n.qualification_deadline = n.joint_agreement_deadline = None
        n.bid_deadline = deadline
    return notices


def _fetched(notices, **stats):
    return Fetched(notices, qualify.group_license_rows(fixtures.license_rows()), {},
                   RunStats(seen_numbers={n.notice_no for n in notices}, **stats))


def _collect(tmp_path, older=None, main=(), days=7, attachments=False, store=None, **kw):
    """가짜 조회로 버튼 수집 한 번. 돌려주는 것: (결과, 조회한 기간들, 첨부를 읽은 공고번호들)."""
    periods, read = [], []

    def fake_fetch(config, now, complete_days=None, include_prespec=False, period=None, include_external=False, recheck=None):
        config.screen.keywords = ["전시관", "박물관", "과학관", "체험관", "전시디자인", "전시물"]
        periods.append(period)
        if period is None or kw.get("begin"):
            return _fetched(list(main))
        if isinstance(older, Exception):
            raise older
        return older if isinstance(older, Fetched) else _fetched(older or [])

    def fake_attachments(candidates, *a, **k):
        read.extend(c.notice.notice_no for c in candidates)
        return {"attempted": 0, "ok": 0, "failed": 0, "qualification_determined": 0, "unnamed_codes": []}

    store = store or Store(tmp_path / "w.sqlite3")
    col = Collector(store, FakePast(), config_loader=config_with_key)
    with patch("nego.pipeline.fetch", fake_fetch), patch("nego.title_watch.check"), \
            patch("nego.attachments.save_attachment_texts", fake_attachments):
        col.start(days=days, attachments=attachments, ai=False, categories=None, **kw)
        while col.job.running:
            time.sleep(0.02)
    assert col.job.error is None, col.job.error
    return store.latest_run(), periods, read


OPEN, CLOSED = "2099-01-01 18:00:00", "2000-01-01 18:00:00"


def test_open_older_notices_added_once_a_day(tmp_path):
    store = Store(tmp_path / "w.sqlite3")
    other = _notices(CLOSED)[:1]
    other[0].notice_no = "MAIN0001"  # 본 수집이 받은 것이 하나는 있어야 보관함을 이어 붙임
    run, periods, read = _collect(tmp_path, older=_notices(OPEN), store=store, attachments=True)
    begin, end = periods[1]
    now = datetime.now()
    assert (begin, end) == (window_begin(now, 30), window_begin(now, 7) - timedelta(minutes=1))
    added = {c["notice_no"] for c in run["candidates"]}
    assert added and added == set(read) and run["stats"]["candidates"] == len(run["candidates"])
    assert run["rejected"] == []  # 앞 게시분의 제외 공고는 목록에 안 섞음
    assert {c["notice_no"] for c in store.pool_cards(run["format"])} == added

    run, periods, read = _collect(tmp_path, older=_notices(OPEN), main=other, store=store, attachments=True)
    assert periods == [None] and set(read) <= {"MAIN0001"}  # 같은 날 두 번째는 안 받음
    assert {c["notice_no"] for c in run["candidates"]} == added  # 보관함에서 이어 받음


def test_closed_or_seen_notices_skipped_before_attachments(tmp_path):
    run, periods, read = _collect(tmp_path, older=_notices(CLOSED), attachments=True)
    assert len(periods) == 2 and read == [] and run["candidates"] == []
    # 이번 수집이 본 번호(제외·취소 판정 포함)는 앞 게시분의 예전 차수로 되살리지 않음
    run, _, read = _collect(tmp_path / "b", older=_notices(OPEN), main=_notices(CLOSED), attachments=True)
    assert len(read) == len(set(read)) and run["candidates"] == []  # 본 수집 몫으로 한 번씩만 읽음


@pytest.mark.parametrize("older", [RuntimeError("boom"), _fetched(_notices(OPEN), license_error="timeout")])
def test_failure_keeps_main_result_and_retries(tmp_path, older):
    store = Store(tmp_path / "w.sqlite3")
    run, _, _ = _collect(tmp_path, older=older, store=store)
    assert run["candidates"] == [] and not store.older_done(datetime.now().strftime("%Y-%m-%d"))
    run, periods, _ = _collect(tmp_path, older=_notices(OPEN), store=store)
    assert len(periods) == 2 and run["candidates"]


def test_only_recent_days_button(tmp_path):
    today = datetime.now().strftime("%Y-%m-%d")
    assert len(_collect(tmp_path / "a", days=30)[1]) == 1
    assert len(_collect(tmp_path / "b", days=None, begin=today, end=today)[1]) == 1
    assert len(_collect(tmp_path / "c", days=None, since=datetime.now() - timedelta(hours=1), auto="11:00")[1]) == 1
    assert len(_collect(tmp_path / "d", days=3)[1]) == 2
