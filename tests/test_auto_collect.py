"""평일 7·9·11·14·17시 자동 수집 회차 고르기 (webapp.collect.auto_due, 2026-12-16)."""

from datetime import datetime

from webapp.collect import auto_due
from webapp.mview import notices


def test_auto_due_weekday_window_once():
    wed = datetime(2026, 12, 16, 11, 5)  # 수요일
    assert auto_due(wed, set()) == "2026-12-16 11:00"
    assert auto_due(wed, {"2026-12-16 11:00"}) is None  # 한 회차는 한 번만
    assert auto_due(datetime(2026, 12, 16, 10, 59), set()) is None  # 시각 전 (9시 회차는 1시간 지남)
    assert auto_due(datetime(2026, 12, 16, 12, 0), set()) is None  # 1시간 지나면 그 회차는 넘김
    assert auto_due(datetime(2026, 12, 16, 7, 30), set()) == "2026-12-16 07:00"
    assert auto_due(datetime(2026, 12, 16, 9, 10), set()) == "2026-12-16 09:00"
    assert auto_due(datetime(2026, 12, 16, 17, 30), set()) == "2026-12-16 17:00"
    assert auto_due(datetime(2026, 12, 19, 11, 5), set()) is None  # 토요일


def test_auto_run_keeps_earlier_lists_when_today_is_empty(tmp_path):
    """자동 수집(오늘 게시분)은 새 공고가 0건이어도 앞 결과의 후보·제외 공고를 마감 전까지 이어 붙인다(12/17).
    버튼 수집은 예전처럼 — 받은 공고가 없으면 비우고, 제외 탭은 이어 붙이지 않는다."""
    import time
    from nego.pipeline import RunStats
    from tests.test_webapp import FakePast, config_with_key
    from webapp.collect import RESULT_FORMAT, Collector
    from webapp.store import Store

    def card(no):
        return {"notice_no": no, "key": f"{no}-000", "deadline": "2099-01-01T18:00:00", "deadlines": []}

    store = Store(tmp_path / "w.sqlite3")
    store.save_run("2026-12-17T08:00:00", {"days": 7},
                   {"format": RESULT_FORMAT, "candidates": [card("C1")], "rejected": [card("X1")], "stats": {}})
    col = Collector(store, FakePast(), runner=lambda *a: ([], RunStats()), config_loader=config_with_key)

    def run(**kw):
        col.start(attachments=False, ai=False, categories=None, **kw)
        while col.job.running:
            time.sleep(0.05)
        assert col.job.error is None
        return store.latest_run()

    today = datetime.now().strftime("%Y-%m-%d")
    r = run(days=None, begin=today, end=today, auto="11:00")
    assert [c["notice_no"] for c in r["candidates"]] == ["C1"]
    assert [c["notice_no"] for c in r["rejected"]] == ["X1"]
    r = run(days=7)
    assert r["candidates"] == [] and r["rejected"] == []


def test_auto_ran_survives_restart(tmp_path):
    """NAS는 수집 뒤 웹앱이 다시 켜져 회차 기억이 사라진다 — 저장된 결과로 이미 돈 회차를 알아본다(12/17)."""
    from webapp.store import Store

    store = Store(tmp_path / "w.sqlite3")
    store.save_run("2026-12-17T11:00:40", {"begin": "2026-12-17", "auto": "11:00"}, {"candidates": []})
    store.save_run("2026-12-17T13:10:00", {"days": 7}, {"candidates": []})  # 버튼 수집이 뒤에 있어도
    assert store.auto_ran("2026-12-17", "11:00")
    assert not store.auto_ran("2026-12-17", "14:00")
    assert not store.auto_ran("2026-12-18", "11:00")  # 다음 날 같은 회차


def test_auto_run_time_reaches_screen():
    """자동 수집 결과는 회차 시각을 화면에 넘김('17시 자동 수집됨'), 버튼 수집은 없음."""
    run = {"id": 1, "params": {"days": 7, "auto": "17:00"}, "candidates": [], "rejected": [], "stats": {}}
    assert notices(run, {}, {})["autoAt"] == "17:00"
    run["params"] = {"days": 7}
    assert notices(run, {}, {})["autoAt"] is None
