"""마감된 사전규격은 본공고가 나오기 전까지 4주 남는다(2026-12-23 사용자 요청)."""

from datetime import datetime, timedelta
from types import SimpleNamespace

from nego import pipeline
from webapp.collect import drop_prespec_with_bid
from webapp.store import Store


def candidate(kind, days_ago, now):
    due = now - timedelta(days=days_ago)
    schedule = SimpleNamespace(is_expired=lambda at: due < at, earliest=("마감", due))
    return SimpleNamespace(notice=SimpleNamespace(kind=kind), schedule=schedule, is_candidate=True, excluded_reason=None)


def test_closed_prespec_kept_four_weeks_only_when_asked():
    now = datetime(2026, 12, 23, 9)
    items = [candidate("사전규격", 27, now), candidate("사전규격", 29, now), candidate("본공고", 1, now)]
    stats = pipeline.RunStats(screened_in=3)
    assert pipeline.drop_expired(list(items), now, stats, keep_prespec_days=pipeline.PRESPEC_KEEP_DAYS) == items[:1]
    assert pipeline.drop_expired(list(items), now, pipeline.RunStats(screened_in=3)) == []  # 메일·CLI는 그대로


def card(no, kind, days_ago, **extra):
    due = (datetime.now() - timedelta(days=days_ago)).isoformat(timespec="seconds")
    return {"notice_no": no, "kind": kind, "deadline": due, **extra}


def test_pool_keeps_closed_prespec_and_drops_posted_one(tmp_path):
    store = Store(tmp_path / "w.sqlite3")
    store.pool_add({"format": 1, "candidates": [card("R26BD1", "사전규격", 27), card("R26BD2", "사전규격", 29),
                                                  card("R26BK1", "본공고", 1)]})
    assert [c["notice_no"] for c in store.pool_cards(1)] == ["R26BD1"]
    assert store.pool_cards(1)[0]["deadline"] < datetime.now().isoformat()  # 카드의 마감은 그대로
    # 서버 PC가 보낸 결과에 '본공고 게시됨'이 있으면 받은 쪽 보관함에서도 뺀다
    store.pool_add({"format": 1, "candidates": [],
                    "rejected": [{"notice_no": "R26BD1", "excluded_reason": "본공고 게시됨 (R26BK9)"}]})
    assert store.pool_cards(1) == []


def test_posted_prespec_cards_are_dropped():
    cards = [{"notice_no": "R26BD1", "kind": "사전규격", "title": "전시 제작"},
             {"notice_no": "R26BD2", "kind": "사전규격", "title": "댐 전시관 제작", "demand_institution": "한국수자원공사"},
             {"notice_no": "R26BD3", "kind": "사전규격", "title": "남는 것"},
             {"notice_no": "R26BD4", "kind": "본공고", "title": "본공고"}]
    kept, dropped = drop_prespec_with_bid(cards, {"R26BD1": "R26BK1", "R26BD4": "X"},
                                          [("댐전시관제작", "한국수자원공사", "K-1")])
    assert [c["notice_no"] for c in kept] == ["R26BD3", "R26BD4"]
    assert [c["excluded_reason"] for c in dropped] == ["본공고 게시됨 (R26BK1)", "본공고 게시됨 (K-1)"]


def test_serialized_card_links_to_outside_bid_and_fetch_collects_refs(monkeypatch):
    from nego.config import load_config
    from webapp import collect

    config = load_config()
    raw = {"bfSpecRgstNo": "R26BD1", "prdctClsfcNoNm": "댐 전시관 제작", "orderInsttNm": "한국수자원공사",
           "rlDminsttNm": "한국수자원공사", "opninRgstClseDt": "2026-12-01 18:00:00"}
    found = pipeline.build_candidates([pipeline.prespec_from_raw(raw, "용역")], config, {}, {}, datetime(2026, 12, 2), pipeline.RunStats())
    serialized = collect.serialize(found[0], SimpleNamespace(score=lambda *a, **k: {}))
    _, dropped = drop_prespec_with_bid([serialized], {}, [("댐전시관제작", "한국수자원공사", "K-1")])
    assert len(dropped) == 1

    bid = pipeline.notice_from_raw({"bidNtceNo": "R26BK9", "bidNtceNm": "x", "bfSpecRgstNo": "R26BD7"}, "용역")
    monkeypatch.setattr(pipeline, "collect_notices", lambda *a, **k: [bid], raising=True)
    monkeypatch.setattr(pipeline.qualify, "fetch_license_groups", lambda *a, **k: ({}, None))
    monkeypatch.setattr(pipeline.qualify, "fetch_region_limits", lambda *a, **k: ({}, None))
    fetched = pipeline.fetch(config, datetime(2026, 12, 2))
    assert fetched.stats.prespec_refs == {"R26BD7": "R26BK9"}
