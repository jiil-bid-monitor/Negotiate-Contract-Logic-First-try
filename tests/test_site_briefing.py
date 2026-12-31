"""현장설명회 일시 — 나라장터 공고 칸에서 읽어 카드 맨 위·일정 팝업에(2026-11-24 사용자 요청).
계기: 노원 하나금융공동 직장어린이집(R26BK01836585) 11/19 게시 → 11/20 14:00 설명회, 참석 업체만 투찰. 공고 칸은 형식만 따른 가짜."""

from __future__ import annotations

import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nego import fields as F  # noqa: E402
from nego.models import notice_from_raw  # noqa: E402
from nego.screen import build_schedule  # noqa: E402
from tests import fixtures  # noqa: E402
from tests.test_team_ui import HELD, RUN, card  # noqa: E402
from webapp import mview  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def test_named_field_and_schedule():
    raw = fixtures.notice("R26BK01836585", dcmtgOprtnDt="2026-11-20 14:00:00", dcmtgOprtnPlce="서울 노원구 현장")
    n = notice_from_raw(raw, "공사")
    assert n.site_briefing_at == "2026-11-20 14:00:00" and n.site_briefing_place == "서울 노원구 현장"
    deadlines = dict(build_schedule(n).all_deadlines)
    assert deadlines["현장설명회"] == datetime(2026, 11, 20, 14, 0)
    assert build_schedule(n).earliest[0] != "현장설명회", "설명회는 카드 마감 계산에 안 씀"


def test_other_dcmtg_field_names_and_none():
    at, place = F.pick_briefing({"dcmtgOprtnDtTm": "202611201400", "dcmtgPlceNm": "본사 회의실", "bidNtceNo": "X"})
    assert at == "202611201400" and place == "본사 회의실"
    assert F.pick_briefing({"bidNtceNo": "X", "dcmtgOprtnDt": ""}) == (None, None)


def test_view_carries_briefing():
    run = {**RUN, "candidates": [card("R26BK00000009", site_briefing_at="2099-01-01T14:00", site_briefing_place="현장")]}
    item = next(i for i in mview.notices(run, {}, HELD)["items"] if i["noticeNo"] == "R26BK00000009")
    assert item["siteBriefingAt"] == "2099-01-01T14:00" and item["siteBriefingPlace"] == "현장"


def test_screen_puts_upcoming_briefing_first():
    html = (ROOT / "webapp" / "static" / "index.html").read_text(encoding="utf-8")
    assert "briefingBadge(n)" in html and re.search(r"\[\.\.\.ahead, \.\.\.sorted\.filter", html)


def test_bid_begin_in_schedule_popup():
    """투찰 시작(입찰서 제출 시작) — 팝업 일정에만, 카드 마감 계산엔 안 씀(2026-12-01 사용자 요청)."""
    raw = fixtures.notice("R26BK01855683", bidBeginDt="2026-12-04 00:00:00", bidClseDt="2026-12-08 10:00:00")
    n = notice_from_raw(raw, "공사")
    s = build_schedule(n)
    assert dict(s.all_deadlines)["투찰 개시"] == datetime(2026, 12, 4, 0, 0)
    assert s.earliest[0] != "투찰 개시"


def test_briefing_from_notice_text():
    """나라장터 칸이 빈 공고 — 공고문에서 시작 일시(12/30 사용자 요청)."""
    from nego.schedule_text import extract_briefing

    at = lambda t: (extract_briefing(t, datetime(2026, 11, 19, 10), datetime(2026, 12, 1, 10)) or (None,))[0]
    assert at("4. 현장설명 : 2026. 11. 20.(금) 14:00 ~ 15:00") == datetime(2026, 11, 20, 14, 0)
    assert at("가. 현 장 설 명 회\n  1) 일 시 : 2026년 11월 20일(금) 오후 2시") == datetime(2026, 11, 20, 14, 0)
    assert at("제안요청서 설명회 | 2026.11.20") == datetime(2026, 11, 20)
    found = extract_briefing("과업설명회 일시 : 2026.11.20 11:00\n장소 : 본관 3층 회의실")
    assert found == (datetime(2026, 11, 20, 11, 0), "본관 3층 회의실")
    for text in ("4. 현장설명 : 생략함\n5. 입찰서 제출 2026. 11. 25. 10:00",
                 "현장설명회는 개최하지 않음(2026.11.20 공고)",
                 "현장설명서 2026. 11. 20.",
                 "제안설명회 : 2026. 11. 27. 14:00",
                 "현장설명일 전일까지 등록(2026. 11. 20.)",
                 "현장설명 : 2026. 12. 10. 14:00",   # 입찰 마감 뒤
                 "현장설명 : 2025. 11. 20. 14:00"):   # 게시 전
        assert at(text) is None, text


def test_attachment_fills_briefing_only_when_field_empty(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from nego import attachments as A

    text = "4. 현장설명회 : 2026. 11. 20.(금) 14:00\n장소 : 본관 회의실"
    monkeypatch.setattr(A, "collect_notice_attachment_texts",
                        lambda *a, **k: [A.AttachmentText(seq="1", file_name="공고문.hwp", url="u", ext="hwp", text=text)])
    for extra, want in ((dict(), "2026-11-20 14:00"), (dict(dcmtgOprtnDt="2026-11-23 10:00:00"), "2026-11-23 10:00")):
        n = notice_from_raw(fixtures.notice("R26BK00000001", bidNtceDt="2026-11-19 10:00:00",
                                            bidClseDt="2026-12-01 10:00:00", **extra), "용역")
        cand = SimpleNamespace(notice=n, schedule=build_schedule(n))
        A.save_attachment_texts([cand], tmp_path, session=object())
        assert cand.schedule.site_briefing_at.strftime("%Y-%m-%d %H:%M") == want
    assert "briefingBadge(n)}" in (ROOT / "webapp" / "static" / "index.html").read_text(encoding="utf-8").split(
        "function bigCardHead")[1].split("function renderReviewRow")[0]
