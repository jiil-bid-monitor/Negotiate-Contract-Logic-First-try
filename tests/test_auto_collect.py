"""평일 7·9·11·14·17시 자동 수집 회차 고르기 (webapp.collect.auto_due, 2026-12-16)."""

from datetime import datetime

from webapp.collect import auto_due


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
