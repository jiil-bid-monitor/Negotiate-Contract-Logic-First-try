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


def test_auto_run_time_reaches_screen():
    """자동 수집 결과는 회차 시각을 화면에 넘김('17시 자동 수집됨'), 버튼 수집은 없음."""
    run = {"id": 1, "params": {"days": 7, "auto": "17:00"}, "candidates": [], "rejected": [], "stats": {}}
    assert notices(run, {}, {})["autoAt"] == "17:00"
    run["params"] = {"days": 7}
    assert notices(run, {}, {})["autoAt"] is None
