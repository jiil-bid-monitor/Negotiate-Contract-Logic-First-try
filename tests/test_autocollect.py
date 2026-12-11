"""매일 오전 자동 수집 (2026-12-11 사용자 요청)."""
from datetime import datetime
from types import SimpleNamespace

from webapp.autocollect import AutoCollect


class FakeCollector:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def start(self, **kw):
        if self.fail:
            raise RuntimeError("다른 회사 공고를 불러오는 중입니다")
        self.calls.append(kw)


def make(tmp_path, now, busy=False, fail=False):
    cos = [SimpleNamespace(id="jiil", name="지일", collector=FakeCollector(fail)),
           SimpleNamespace(id="grida", name="그리다", collector=FakeCollector())]
    ac = AutoCollect(lambda: cos, lambda: busy, tmp_path / "auto.json", hour=7, days=7, now=lambda: now[0])
    return ac, cos


def test_runs_once_per_company_per_day(tmp_path):
    now = [datetime(2026, 12, 12, 6, 59)]
    ac, cos = make(tmp_path, now)
    assert ac.tick() is None  # 7시 전
    now[0] = datetime(2026, 12, 12, 7, 0)
    assert ac.tick() == "jiil"
    assert cos[0].collector.calls[0]["days"] == 7 and cos[0].collector.calls[0]["prespec"] is True
    assert ac.tick() == "grida"
    assert ac.tick() is None
    now[0] = datetime(2026, 12, 13, 9, 0)  # 다음 날(PC를 늦게 켜도)
    assert ac.tick() == "jiil"


def test_waits_while_busy_or_refused(tmp_path):
    now = [datetime(2026, 12, 12, 8, 0)]
    ac, cos = make(tmp_path, now, busy=True)
    assert ac.tick() is None
    ac2, cos2 = make(tmp_path / "b", now, fail=True)
    assert ac2.tick() is None and not (tmp_path / "b" / "auto.json").exists()


def test_drop_expired_keeps_recent_closed_prespec():
    from nego.pipeline import RunStats, drop_expired
    from nego.screen import Schedule

    def cand(kind, posted):
        return SimpleNamespace(notice=SimpleNamespace(kind=kind),
                               schedule=Schedule(None, None, None, opinion_deadline=datetime(2026, 12, 1, 18), posted_at=posted),
                               is_candidate=True, excluded_reason=None)
    now = datetime(2026, 12, 11, 9)
    pre_new, pre_old, bid = cand("사전규격", datetime(2026, 11, 25)), cand("사전규격", datetime(2026, 11, 10)), cand("본공고", datetime(2026, 11, 25))
    stats = RunStats()
    stats.screened_in = 3
    kept = drop_expired([pre_new, pre_old, bid], now, stats, keep_prespec_days=21)
    assert kept == [pre_new]
    assert drop_expired([pre_new], now, RunStats()) == []  # CLI·텔레그램은 예전대로


def test_enabled_and_settings(monkeypatch):
    from webapp import autocollect
    monkeypatch.delenv("AUTO_COLLECT", raising=False)
    assert autocollect.enabled(viewer=False) and not autocollect.enabled(viewer=True)
    monkeypatch.setenv("AUTO_COLLECT", "1")
    assert autocollect.enabled(viewer=True)  # NAS에서 수집
    monkeypatch.setenv("AUTO_COLLECT", "0")
    assert not autocollect.enabled(viewer=False)
    monkeypatch.delenv("AUTO_COLLECT_DAYS", raising=False)
    assert autocollect.settings() == (7, 14)
    monkeypatch.setenv("AUTO_COLLECT_DAYS", "10")  # 화면 기간(1·3·7·14·30)이 아니면 기본값
    assert autocollect.settings()[1] == 14
    monkeypatch.setenv("AUTO_COLLECT_DAYS", "7")
    assert autocollect.settings()[1] == 7
