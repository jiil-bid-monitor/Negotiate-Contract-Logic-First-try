"""평일 7·9·11·14·17시 자동 수집 회차 고르기 (webapp.collect.auto_due, 2026-12-16)."""

from datetime import datetime

import pytest

from webapp.collect import Collector, auto_due
from webapp.mview import notices


def test_auto_due_weekday_window_once():
    wed = datetime(2026, 12, 16, 11, 5)  # 수요일
    assert auto_due(wed, set()) == "2026-12-16 11:00"
    assert auto_due(wed, {"2026-12-16 11:00"}) is None  # 한 회차는 한 번만
    assert auto_due(datetime(2026, 12, 16, 10, 55), set()) == "2026-12-16 11:00"  # 5분 일찍 시작(12/18)
    assert auto_due(datetime(2026, 12, 16, 10, 54), set()) is None  # 그 전 (9시 회차는 1시간 지남)
    assert auto_due(datetime(2026, 12, 16, 11, 55), set()) is None  # 1시간 지나면 그 회차는 넘김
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
    col._runner = lambda *a: ([], RunStats(seen_numbers={"C1", "Z9"}))
    r = run(days=None, begin=today, end=today, auto="14:00")
    assert r["seen_dropped"] == ["C1", "Z9"]  # 받고 후보·제외 어디에도 없는 번호(취소·범위 밖)
    col._runner = lambda *a: ([], RunStats())
    r = run(days=7)
    assert r["candidates"] == [] and r["rejected"] == []


def test_new_at_keeps_first_auto_run():
    """카드의 new_at = 처음 들어온 자동 수집 회차. 앞 결과에 있던 공고는 그 값 그대로, 버튼 수집이 처음이면 없음(12/18)."""
    from webapp.collect import mark_new_at

    prev = {"candidates": [{"notice_no": "A", "new_at": "2026-12-18 09:00"}, {"notice_no": "B"}]}
    cards = [{"notice_no": "A"}, {"notice_no": "B"}, {"notice_no": "C"}]
    mark_new_at(prev, cards, "11:00", "2026-12-18")
    assert [c["new_at"] for c in cards] == ["2026-12-18 09:00", None, "2026-12-18 11:00"]
    cards = [{"notice_no": "C"}, {"notice_no": "D"}]
    mark_new_at({"candidates": [{"notice_no": "C", "new_at": "2026-12-18 11:00", "new_by": "auto"}]}, cards, None, "2026-12-18")
    assert [c["new_at"] for c in cards] == ["2026-12-18 11:00", None]
    # 버튼 수집은 끝난 시각과 'button'(12/21 — 칩에 커서를 대면 수집 시각)
    cards = [{"notice_no": "C"}, {"notice_no": "E"}]
    mark_new_at({"candidates": [{"notice_no": "C", "new_at": "2026-12-18 11:00", "new_by": "auto"}]}, cards, None,
                "2026-12-21", "2026-12-21 10:47")
    assert [(c["new_at"], c["new_by"]) for c in cards] == [("2026-12-18 11:00", "auto"), ("2026-12-21 10:47", "button")]


def test_nas_collects_today_only(tmp_path):
    """NAS(today_only)는 오늘 게시분이 아닌 수집을 거부한다(12/18 사용자: 무조건 당일)."""
    import pytest
    from tests.test_webapp import FakePast, config_with_key
    from webapp.collect import Collector
    from webapp.store import Store

    col = Collector(Store(tmp_path / "w.sqlite3"), FakePast(), config_loader=config_with_key)
    col.today_only = True
    for kw in ({"days": 7}, {"days": None, "begin": "2026-12-01", "end": datetime.now().strftime("%Y-%m-%d")}):
        with pytest.raises(ValueError):
            col.start(attachments=False, ai=False, categories=None, **kw)
    assert not col.job.running


def test_auto_ran_survives_restart(tmp_path):
    """NAS는 수집 뒤 웹앱이 다시 켜져 회차 기억이 사라진다 — 저장된 결과로 이미 돈 회차를 알아본다(12/17)."""
    from webapp.store import Store

    store = Store(tmp_path / "w.sqlite3")
    store.save_run("2026-12-17T10:55:40", {"begin": "2026-12-17", "auto": "11:00"}, {"candidates": []})  # 5분 일찍 시작
    store.save_run("2026-12-17T13:10:00", {"days": 7}, {"candidates": []})  # 버튼 수집이 뒤에 있어도
    assert store.auto_ran("2026-12-17", "11:00")
    assert not store.auto_ran("2026-12-17", "14:00")
    assert not store.auto_ran("2026-12-18", "11:00")  # 다음 날 같은 회차
    assert store.last_auto_start() == "2026-12-17T10:55:40"  # 버튼 수집은 안 셈


def test_first_run_catches_evening_and_weekend():
    """첫 회차는 지난 자동 수집 뒤부터 — 평일 저녁·주말 공고가 빠지지 않게, 최대 3일(12/21)."""
    from webapp.collect import auto_begin

    mon = datetime(2026, 12, 21, 6, 55)
    assert auto_begin("2026-12-18T16:55:40", mon) == datetime(2026, 12, 18, 16, 55, 40)  # 금요일 17시 회차부터
    assert auto_begin("2026-12-21T06:55:10", datetime(2026, 12, 21, 8, 55)) == datetime(2026, 12, 21)  # 9시는 오늘 00시
    assert auto_begin(None, mon) == datetime(2026, 12, 21)  # 처음이면 오늘 00시
    assert auto_begin("2026-12-10T16:55:00", mon) == datetime(2026, 12, 18, 6, 55)  # 오래 꺼져 있었으면 3일까지


def test_nas_auto_since_within_three_days(tmp_path):
    """NAS도 자동 수집의 거슬러 받기(3일 안)는 받고, 그보다 길면 거부한다(12/21)."""
    import time
    from datetime import timedelta

    import pytest
    from nego.pipeline import RunStats
    from tests.test_webapp import FakePast, config_with_key
    from webapp.collect import Collector
    from webapp.store import Store

    got = []
    col = Collector(Store(tmp_path / "w.sqlite3"), FakePast(), config_loader=config_with_key,
                    runner=lambda *a: (got.append(a[-1]), ([], RunStats()))[1])
    col.today_only = True
    with pytest.raises(ValueError):
        col.start(days=None, attachments=False, ai=False, categories=None, since=datetime.now() - timedelta(days=4))
    since = datetime.now() - timedelta(days=2, hours=14)
    col.start(days=None, attachments=False, ai=False, categories=None, since=since, auto="07:00")
    while col.job.running:
        time.sleep(0.05)
    assert col.job.error is None and got[0][0] == since


def test_server_pc_pulls_nas_auto_run(tmp_path):
    """서버 PC가 NAS 자동 수집 결과를 받아 와 화면에도 보임(12/17) — 받은 결과는 NAS로 되돌려 보내지 않고, 새 결과가 없으면 안 받음."""
    import threading
    from http.server import ThreadingHTTPServer
    from tests.test_webapp import FakePast, config_with_key
    from webapp.collect import RESULT_FORMAT, Collector
    from webapp.docscan import DocScan
    from webapp.resultpush import ResultPull, ResultPush
    from webapp.server import App, make_handler
    from webapp.store import Store

    nas_store = Store(tmp_path / "nas" / "w.sqlite3")
    nas = App(nas_store, FakePast(), Collector(nas_store, FakePast(), config_loader=config_with_key), token="nas-token")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(nas))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}"
        pc = Store(tmp_path / "pc" / "w.sqlite3")
        pc.save_run("2026-12-17T08:00:00", {"days": 7}, {"format": RESULT_FORMAT, "candidates": [], "rejected": []},
                    finished_at="2026-12-17T08:40:00")
        push = ResultPush(url, "nas-token", pc, DocScan(tmp_path / "pc" / "d.json"), lambda: False, tmp_path / "pc" / "p.json")
        pull = ResultPull(url, "nas-token", pc, push.docscan, push)
        assert pull.step() is None  # NAS에 결과 없음
        nas_store.save_run("2026-12-17T11:00:30", {"begin": "2026-12-17", "auto": "11:00"},
                           {"format": RESULT_FORMAT, "candidates": [{"notice_no": "R1"}], "rejected": []},
                           finished_at="2026-12-17T11:03:00")
        got = pull.step()
        assert got is not None and pc.latest_run()["candidates"] == [{"notice_no": "R1"}]
        assert pc.latest_run()["params"]["auto"] == "11:00"
        assert push.state["run"] == got  # NAS로 되돌려 보내지 않음
        assert pull.step() is None  # 같은 결과는 다시 안 받음
        assert ResultPull(url, "wrong", pc, push.docscan, None).step() is None  # 토큰이 틀리면 못 받음
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize("pushed_first", [False, True])
def test_manual_only_notices_survive_later_auto_run(tmp_path, pushed_first):
    """버튼 수집이 먼저 끝나고 NAS 자동 수집이 더 늦게 끝나도 버튼에서만 찾은 마감 전 공고가 남는다(12/28).
    NAS로 보내기 전(pushed_first=False)·보냈지만 NAS가 더 최신이라 안 넣은 경우(True) 둘 다, 자동이 제외한 공고는 안 더함."""
    import threading
    from http.server import ThreadingHTTPServer
    from tests.test_webapp import FakePast, config_with_key
    from webapp.collect import RESULT_FORMAT, Collector
    from webapp.docscan import DocScan
    from webapp.resultpush import ResultPull, ResultPush
    from webapp.server import App, make_handler
    from webapp.store import Store

    nas_store = Store(tmp_path / "nas" / "w.sqlite3")
    docs = DocScan(tmp_path / "nas" / "d.json")
    nas = App(nas_store, FakePast(), Collector(nas_store, FakePast(), config_loader=config_with_key, docscan=docs),
              token="nas-token", docscan=docs)
    nas.viewer = True
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(nas))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}"
        card = lambda no, day: {"notice_no": no, "deadline": f"2099-01-{day:02d}T10:00:00"}
        pc = Store(tmp_path / "pc" / "w.sqlite3")
        pc.save_run("2026-12-17T10:40:00", {"days": 7},
                    {"format": RESULT_FORMAT, "candidates": [card("MANUAL", 1), card("DROPPED", 2), card("CANCELLED", 4)], "rejected": []},
                    finished_at="2026-12-17T10:58:00")
        nas_store.save_run("2026-12-17T10:55:00", {"auto": "11:00"},
                           {"format": RESULT_FORMAT, "candidates": [card("AUTO", 3)], "rejected": [{"notice_no": "DROPPED"}],
                            "seen_dropped": ["CANCELLED"]},
                           finished_at="2026-12-17T11:00:00")
        push = ResultPush(url, "nas-token", pc, DocScan(tmp_path / "pc" / "d.json"), lambda: False, tmp_path / "pc" / "p.json")
        pull = ResultPull(url, "nas-token", pc, push.docscan, push)
        if pushed_first:
            assert push.step() and push.state["skipped"]
        got = pull.step()
        assert [c["notice_no"] for c in pc.latest_run()["candidates"]] == ["MANUAL", "AUTO"]
        assert pc.latest_run()["params"] == {"auto": "11:00", "merged": True}
        assert push.step() and push.state["run"] == got and not push.state["skipped"]
        assert [c["notice_no"] for c in nas_store.latest_run()["candidates"]] == ["MANUAL", "AUTO"]
        assert pull.step() is None
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_auto_run_time_reaches_screen():
    """자동 수집 결과는 회차 시각을 화면에 넘김('17시 자동 수집됨'), 버튼 수집은 없음."""
    run = {"id": 1, "params": {"days": 7, "auto": "17:00"}, "candidates": [], "rejected": [], "stats": {}}
    assert notices(run, {}, {})["autoAt"] == "17:00"
    run["params"] = {"days": 7}
    assert notices(run, {}, {})["autoAt"] is None


def test_auto_step_starts_due_slot_one_company_at_a_time(tmp_path):
    """1분마다 도는 한 번 보기 — 회차가 되면 지난 자동 수집 뒤부터 시작, 다른 회사가 수집 중이면 다음 분에(12/21).
    (12/21 #983: 반복 안에서 since 이름을 다시 써 회차가 되자마자 스레드가 죽던 것)"""
    from webapp.collect import OtherCompanyBusy, auto_step
    from webapp.store import Store

    class Col:
        docscan, recheck_targets = None, Collector.recheck_targets

        def __init__(self, name, busy=False):
            self.company_name, self.busy, self.calls = name, busy, []
            self.store = Store(tmp_path / f"{name}.sqlite3")

        def start(self, **kw):
            if self.busy:
                raise OtherCompanyBusy("다른 회사 수집 중")
            self.calls.append(kw)

    jiil, grida = Col("지일"), Col("그리다", busy=True)
    jiil.store.save_run("2026-12-18T16:55:40", {"auto": "17:00"}, {"candidates": []})
    done: set = set()
    shared: dict = {}
    mon = datetime(2026, 12, 21, 10, 56)
    auto_step([jiil, grida], done, "", mon, shared)
    assert [(c["since"], c["auto"]) for c in jiil.calls] == [(datetime(2026, 12, 18, 16, 55, 40), "11:00")]
    assert grida.calls == []  # 지일 수집 중 — 다음 분에 다시
    grida.busy = False
    auto_step([jiil, grida], done, "", mon.replace(minute=58), shared)
    # 한 회차는 한 번만, 그리다도 같은 기간(가장 이른 지난 자동 수집 뒤부터)·같은 공유 자료로 — 지일이 받은 것을 그대로 씀(12/21)
    assert len(jiil.calls) == 1 and grida.calls[0]["since"] == datetime(2026, 12, 18, 16, 55, 40)
    assert grida.calls[0]["shared"] is jiil.calls[0]["shared"] is shared["2026-12-21 11:00"]
    auto_step([jiil, grida], done, "", mon.replace(hour=13, minute=56), shared)
    assert list(shared) == ["2026-12-21 14:00"]  # 새 회차면 지난 회차 자료는 버림
    auto_step([Col("새")], set(), "2026-12-22 07:00", mon)  # 아직 시작 회차 전이면 안 돎


def test_second_company_reuses_fetch_and_attachments(tmp_path, monkeypatch):
    """같은 회차의 뒤 회사는 앞 회사가 받은 공고·첨부로 판정만 한다 — 나라장터·첨부를 두 번 받지 않음(12/21 사용자)."""
    import time

    from nego import attachments, pipeline, qualify
    from nego.models import notice_from_raw
    from tests import fixtures
    from tests.test_company_pick import loader
    from tests.test_webapp import FakePast
    from webapp.collect import Collector
    from webapp.store import Store

    calls = {"fetch": 0, "attach": []}

    def fake_fetch(config, now=None, *a, **kw):
        calls["fetch"] += 1
        notices = [notice_from_raw(raw, "용역") for raw in fixtures.service_notices()]
        stats = pipeline.RunStats(external_errors={"국방전자조달": "조회 실패"})
        return pipeline.Fetched(notices, qualify.group_license_rows(fixtures.license_rows()), {}, stats)

    def fake_attach(session, notice, timeout=30.0, client=None):
        calls["attach"].append(notice.notice_no)
        return []

    monkeypatch.setenv("TITLE_WATCH", "")  # 공고 감시 알림 끔
    monkeypatch.setattr(pipeline, "fetch", fake_fetch)
    monkeypatch.setattr(attachments, "collect_notice_attachment_texts", fake_attach)
    shared: dict = {}
    runs = []
    for co in ("jiil", "grida"):
        col = Collector(Store(tmp_path / f"{co}.sqlite3"), FakePast(), config_loader=loader(co))
        col.start(days=None, attachments=True, ai=False, categories=None, since=datetime.now(), auto="17:00", shared=shared)
        while col.job.running:
            time.sleep(0.05)
        assert col.job.error is None, col.job.error
        runs.append(col.store.latest_run())
    assert calls["fetch"] == 1
    assert calls["attach"] and len(calls["attach"]) == len(set(calls["attach"]))  # 같은 공고 첨부는 한 번만
    assert all(r["stats"]["external_errors"] == {"국방전자조달": "조회 실패"} for r in runs)  # 조회 결과도 같이


def test_unknown_external_notices_rechecked(tmp_path, monkeypatch):
    """자동 수집 회차마다 보관함의 '자격 미확인' 나라장터 밖 공고를 다시 받아 판정 — 예전 규칙 판정이 마감까지 남지 않게(12/22)."""
    from nego import extsites, pipeline
    from nego.http_client import ApiConfig
    from nego.models import Notice
    from webapp.collect import RESULT_FORMAT, auto_step, unknown_external
    from webapp.store import Store

    def card(no, source="한국전력공사", parts=(), missing=()):
        return {"notice_no": no, "source": source, "posted_at": "2026-12-15 10:00:00", "deadline": "2099-01-01T00:00:00",
                "qualification": {"missing": list(missing), "parts": [{"status": s} for s in parts]}}

    cards = [card("E1"), card("E2", parts=["충족"]), card("E3", missing=["x"]), card("R1", source=None), card("E4", parts=["확인 안 됨"])]
    assert unknown_external(cards) == {"E1": "2026-12-15 10:00:00", "E4": "2026-12-15 10:00:00"}
    # 한전 첨부가 있는데 하나도 못 읽은 공고(로그인 필요 — 원전) = 다시 받아도 같아서 빼고, 국방은 그대로(12/28)
    login = dict(card("E5"), attachment_count=12, has_attachment_text=False)
    d2b = dict(card("D1", source="국방전자조달"), attachment_count=3, has_attachment_text=False)
    assert unknown_external([login, d2b, dict(card("E6"), attachment_count=0)]) == {"D1": "2026-12-15 10:00:00", "E6": "2026-12-15 10:00:00"}

    class Col:
        company_name = "지일"
        docscan, recheck_targets = None, Collector.recheck_targets

        def __init__(self):
            self.store, self.calls = Store(tmp_path / "s.sqlite3"), []

        def start(self, **kw):
            self.calls.append(kw)

    col = Col()
    col.store.pool_add({"format": RESULT_FORMAT, "candidates": cards})
    auto_step([col], set(), "", datetime(2026, 12, 21, 10, 56))
    assert set(col.calls[0]["shared"]["recheck"]) == {"E1", "E4"}

    asked = []

    def fake_collect(api, begin, end):
        asked.append((begin, end))
        return [Notice(notice_no=n, notice_ord="000", title=n, work_type="공사", source="한국전력공사") for n in ("E1", "E9")], {}, {}

    monkeypatch.setattr(extsites, "collect", fake_collect)
    got = pipeline._recheck_external(ApiConfig(service_key="k"), {"E1": "2026-12-15 10:00:00", "E5": ""},
                                     datetime(2026, 12, 21), have={"E5"})
    assert [n.notice_no for n in got] == ["E1"]  # 찾는 공고만, 이미 받은 공고는 다시 안 찾음
    assert asked == [(datetime(2026, 12, 15), datetime(2026, 12, 21))]  # 가장 이른 게시일부터 이번 기간 앞까지
    assert pipeline._recheck_external(ApiConfig(service_key="k"), {"E1": "2026-12-15"}, datetime(2026, 12, 21), {"E1"}) == []
    # 게시일을 모르는 공고가 있으면 14일 전부터 — 날짜 있는 공고에 맞춰 범위를 좁히면 그 공고가 빠졌음(12/23 A314)
    pipeline._recheck_external(ApiConfig(service_key="k"), {"E1": "2026-12-15", "E7": ""}, datetime(2026, 12, 21), set())
    assert asked[-1] == (datetime(2026, 12, 7), datetime(2026, 12, 21))


def test_button_collect_also_rechecks_unknown_external(tmp_path, monkeypatch):
    """버튼 수집(7일치)도 그 기간 전에 올라온 '자격 미확인' 나라장터 밖 공고를 다시 판정(12/22 — 12/15 게시 공고가 남았음)."""
    import time

    from nego import pipeline, qualify
    from tests.test_company_pick import loader
    from tests.test_webapp import FakePast
    from webapp.collect import RESULT_FORMAT, Collector
    from webapp.store import Store

    got = {}

    def fake_fetch(config, now=None, *a, **kw):
        got.setdefault("recheck", kw.get("recheck"))  # 첫 호출 = 본 수집(뒤는 지난 게시분 확인 — 나라장터만)
        return pipeline.Fetched([], {}, {}, pipeline.RunStats())

    monkeypatch.setenv("TITLE_WATCH", "")
    monkeypatch.setattr(pipeline, "fetch", fake_fetch)
    store = Store(tmp_path / "s.sqlite3")
    store.pool_add({"format": RESULT_FORMAT, "candidates": [
        {"notice_no": "E1", "source": "한국전력공사", "posted_at": "2026-12-15 00:00:00", "deadline": "2099-01-01T00:00:00",
         "qualification": {"missing": [], "parts": []}}]})
    col = Collector(store, FakePast(), config_loader=loader("jiil"))
    col.start(days=7, attachments=False, ai=False, categories=None)
    while col.job.running:
        time.sleep(0.05)
    assert col.job.error is None, col.job.error
    assert got["recheck"] == {"E1": "2026-12-15 00:00:00"}


def test_import_once_and_iter_runs(tmp_path):
    """서버 PC가 같은 결과를 겹쳐 보내도 한 번만 저장, 지난 결과는 한 회씩 읽음(12/22 — NAS 메모리 2GB 가까이 참)."""
    import threading

    from webapp.store import Store

    store = Store(tmp_path / "s.sqlite3")
    store.save_run("2026-12-22T09:00:00", {"auto": "09:00"}, {"candidates": []}, finished_at="2026-12-22T09:03:00")
    done = []
    threads = [threading.Thread(target=lambda: done.append(store.import_run(
        "2026-12-22T10:05:38", "2026-12-22T11:20:19", {"days": 7}, {"candidates": [{"notice_no": "A"}]}))) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(d is None for d in done) == [False, True, True, True]  # 넷 중 하나만 저장
    runs = store.iter_runs(10)
    assert next(runs)["params"] == {"days": 7}  # 최신부터
    assert [r["params"] for r in runs] == [{"auto": "09:00"}]


def test_save_step_reads_less(tmp_path):
    """저장 단계가 지난 결과를 덜 풀게(12/22 — NAS 웹앱 1.99GB): '새 공고' 표시는 후보 번호·시각만,
    제외 공고 이어 붙이기는 가장 최근 자동 수집 회까지만, 보관함 채우기는 오래된 회부터 한 회씩."""
    from webapp.collect import until_auto
    from webapp.mview import _period_label
    from webapp.store import Store

    store = Store(tmp_path / "s.sqlite3")
    store.save_run("2026-12-22T06:55:00", {"auto": "07:00"}, {"candidates": [{"notice_no": "A", "new_at": "x", "deadline": "2099-01-01T00:00:00"}]})
    store.save_run("2026-12-22T08:55:00", {"auto": "09:00"}, {"candidates": [{"notice_no": "B", "new_at": "2026-12-22 09:00", "new_by": "auto"}]})
    store.save_run("2026-12-22T10:05:00", {"days": 7}, {"candidates": [{"notice_no": "C", "new_at": "2026-12-22 11:20", "new_by": "button"}]})
    assert store.latest_marks() == {"candidates": [{"notice_no": "C", "new_at": "2026-12-22 11:20", "new_by": "button"}]}
    assert [r["params"] for r in until_auto(store.iter_runs(10))] == [{"days": 7}, {"auto": "09:00"}]  # 07시 회는 안 읽음
    assert [r["params"] for r in store.iter_runs(10, oldest_first=True)] == [{"auto": "07:00"}, {"auto": "09:00"}, {"days": 7}]
    assert _period_label({"begin": "2026-12-22T00:00", "end": None}) == "2026-12-22 00:00부터"  # 예전엔 '~ None'
    assert _period_label({"days": 7}) == "최근 7일"
