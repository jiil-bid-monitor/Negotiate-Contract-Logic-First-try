"""프로젝트 3 제안서 자동화 기본 파이프라인 — 5단계가 이어지고 PPT가 나오는지(가짜 제안요청서 글)."""

import json
import shutil
from pathlib import Path

import pytest

from proposal import hub
from proposal.model import Workspace
from proposal.sources import copy_in

FIX = Path(__file__).parent / "fixtures" / "proposal"


@pytest.fixture
def ws(tmp_path):
    w = Workspace.open(tmp_path / "ws")
    copy_in(w, FIX)
    return w


def test_five_stages_and_deck(ws):
    pytest.importorskip("pptx")
    res = hub.run(ws, log=lambda *_: None)
    assert [res[s.key]["status"] for s in hub.STAGES] == ["완료", "완료", "대기", "완료", "완료"]
    facts = res["research"]["facts"]
    assert facts["사업명"]["value"].startswith("정선군 어린이 과학체험관")
    assert facts["사업예산(원)"]["value"] == "1,200,000,000"
    assert facts["사업기간"]["value"] == "계약일로부터 300일"
    assert facts["위치"]["value"].startswith("강원특별자치도 정선군")
    assert facts["제안서 분량"]["value"] == "60쪽 이내"
    assert facts["발표 시간"]["value"] == "20분"
    assert res["research"]["scope"][0] == "전시 콘텐츠 기획 및 스토리 개발"  # '과업의 범위' 제목 줄은 뺌
    assert [e["points"] for e in res["research"]["evaluation"]] == ["10", "25", "20", "20", "15"]
    texts = [c["text"] for c in res["analysis"]["checklist"]]
    assert any("4K" in t for t in texts)
    assert not any("입찰보증금" in t for t in texts)  # 입찰·계약 행정 문장은 체크리스트에서 뺌
    assert [z["zone"] for z in res["space"]["zones"]] == ["상설전시실", "기획전시실", "로비"]
    from pptx import Presentation

    prs = Presentation(str(ws.root / res["deck"]["file"]))
    titles = [s.shapes.title.text for s in prs.slides if s.shapes.title is not None]
    assert titles[0].startswith("정선군 어린이")
    assert {"사업 개요", "과업 범위", "평가 항목", "요구조건", "콘셉트", "공간 구성"} <= set(titles)


def test_rerun_skips_done_and_from_reruns(ws):
    pytest.importorskip("pptx")
    hub.run(ws, log=lambda *_: None)
    logs = []
    hub.run(ws, log=logs.append)
    assert any("1 조사] 이미 있음" in x for x in logs)
    assert any("3 기획] 대기" in x for x in logs)  # '대기' 단계는 다시 돌림(AI가 붙으면 채워짐)
    logs.clear()
    hub.run(ws, start=5, force=True, log=logs.append)
    assert len(logs) == 1 and logs[0].startswith("[5 제안서 편집] 완료")


def test_registered_provider_replaces_rule(ws, monkeypatch, tmp_path):
    pytest.importorskip("pptx")
    hub._load_builtin()
    monkeypatch.setitem(hub._PROVIDERS, ("concept", "시험AI"),
                        lambda w, prev: {"concepts": [{"title": "빛으로 배우는 과학"}]})
    cfg = tmp_path / "hub.json"
    cfg.write_text(json.dumps({"concept": "시험AI"}), encoding="utf-8")
    monkeypatch.setattr(hub, "CONFIG", cfg)
    res = hub.run(ws, log=lambda *_: None)
    assert res["concept"]["status"] == "완료" and res["concept"]["provider"] == "시험AI"


def test_missing_provider_fails_one_stage_only(ws, monkeypatch, tmp_path):
    pytest.importorskip("pptx")
    cfg = tmp_path / "hub.json"
    cfg.write_text(json.dumps({"analysis": "없는AI"}), encoding="utf-8")
    monkeypatch.setattr(hub, "CONFIG", cfg)
    res = hub.run(ws, log=lambda *_: None)
    assert res["analysis"]["status"] == "실패" and "없는AI" in res["analysis"]["reason"]
    assert res["deck"]["status"] == "완료"


def test_blank_form_slot_not_taken_as_value(tmp_path):
    from proposal.text import labeled

    texts = {"서식.hwpx": "사업기간 : 2026.  .  .  ~ 2026.  .  .", "공고문.hwpx": "사 업 기 간 : 착수일부터 360일"}
    assert labeled(texts, ("사업기간",)).value == "착수일부터 360일"
    assert labeled({"a": "3. 사업대상지 공간현황"}, ("사업대상지",)).value == ""  # 제목 줄
    shutil.rmtree(tmp_path, ignore_errors=True)
