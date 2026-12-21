from nego import title_watch
from nego.models import Notice


def _n(no, title, kind="본공고"):
    return Notice(work_type="공사", notice_no=no, notice_ord="000", title=title, kind=kind,
                  demand_institution="강원특별자치도 동해시", bid_deadline="2026-12-30 12:00")


def test_new_notice_alerts_once(tmp_path, monkeypatch):
    monkeypatch.delenv("TITLE_WATCH", raising=False)
    sent = []
    items = [_n("R26BK01899394", "도심 돌리네 달빛길 조성사업(통신)"),   # 이미 올라온 공고
             _n("R26BK09999999", "도심 돌리네  달빛길 조성사업(조경)"),   # 새 공고(띄어쓰기 달라도)
             _n("R26BK01111111", "다른 공고")]
    found = title_watch.check(items, tmp_path, send=lambda t: sent.append(t) or [])
    assert [n.notice_no for n in found] == ["R26BK09999999"]
    assert "R26BK09999999" in sent[0] and "도심 돌리네" in sent[0]
    # 한 번 알리면 감시가 꺼진다 — 나중에 다른 돌리네 달빛길 공고가 와도 알리지 않음
    again = title_watch.check(items + [_n("R26BK07777777", "도심 돌리네 달빛길 조성사업(건축)")], tmp_path,
                              send=lambda t: sent.append(t) or [])
    assert again == [] and len(sent) == 1


def test_expires(tmp_path, monkeypatch):
    monkeypatch.delenv("TITLE_WATCH", raising=False)
    sent = []
    assert title_watch.check([_n("R26BK09999999", "돌리네 달빛길")], tmp_path, send=lambda t: sent.append(t) or [],
                             today="2027-02-01") == [] and not sent


def test_failed_send_retries_and_env_off(tmp_path, monkeypatch):
    monkeypatch.delenv("TITLE_WATCH", raising=False)
    items = [_n("R26BK09999999", "돌리네달빛길 조성")]
    assert title_watch.check(items, tmp_path, send=lambda t: ["fail"])  # 실패 → 기록 안 함
    sent = []
    assert title_watch.check(items, tmp_path, send=lambda t: sent.append(t) or [])  # 다시 시도
    assert len(sent) == 1
    monkeypatch.setenv("TITLE_WATCH", "")
    assert title_watch.check([_n("R26BK08888888", "돌리네 달빛길")], tmp_path, send=lambda t: []) == []
