"""디자인 평가서 웹앱 — 가짜 AI로 작업 흐름(만들기 → 분석 → 콘셉트 → 고르기 → 구성안 → 본문 → HTML)."""

import json
import threading
import time
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from proposal import ai, render, web

RFP = "제안요청서\n사업명: 시험 기획전시\n정성평가 70점\n- 전시 연출 계획 20점\n- 조형물 계획 10점\n"


def fake_call(content, schema, effort="medium", max_tokens=32000):
    props = schema["properties"]
    if "project" in props:
        return {"project": {"name": "시험 기획전시", "client": "시험관", "site": "", "area": "", "period": "", "budget": "",
                            "exhibit_title": "빛의 기억", "summary": ""},
                "parts": ["전시"], "spec": {"paper": "A4", "orientation": "세로", "page_limit": 3, "font": "", "body_pt": 11,
                                           "title_pt": 15, "margin_mm": 20, "anonymous": True, "toc_required": True, "notes": ""},
                "qualitative_total": 70, "criteria": [{"group": "전시", "item": "전시 연출 계획", "points": 20, "elements": []}],
                "requirements": [{"topic": "공간", "text": "동선 확보"}], "client_plan": [],
                "space": {"description": "", "width_m": 0, "depth_m": 0, "entrances": "", "constraints": ""}, "presentation": ""}
    if "candidates" in props:
        cand = {"name": "A", "tagline": "불씨의 선", "story": "s", "devices": [], "per_section": [], "strengths": "", "risks": ""}
        return {"problem": "p", "problem_basis": "", "recommend": "A", "candidates": [cand, dict(cand, name="B")]}
    if "pages" in props:
        return {"pages": [{"no": 1, "part": "전시", "title": "연출 계획", "criteria": ["전시 연출 계획"], "points": 20, "visuals": []}]}
    return {"blocks": [{"type": "h2", "text": "연출 **계획**", "sub": "", "items": [], "headers": [], "rows": [], "widths": [],
                        "images": [], "height_mm": 0},
                       {"type": "image", "text": "", "sub": "", "items": [], "headers": [], "rows": [], "widths": [],
                        "images": [{"title": "투시도", "prompt": "exhibition hall"}], "height_mm": 40}]}


@pytest.fixture()
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "JOBS", tmp_path)
    monkeypatch.setattr(ai, "_call", fake_call)
    monkeypatch.setattr(ai, "ready", lambda: True)
    monkeypatch.setattr(web.sources, "read_texts", lambda ws: {"제안요청서.hwpx": RFP})
    monkeypatch.setattr(render, "to_pdf", lambda h, p, *a, **k: (_ for _ in ()).throw(ImportError()))
    app = web.App("tok")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", app
    srv.shutdown()


def req(base, path, data=None, ctype="application/json", token="tok"):
    r = urllib.request.Request(base + path, data=data, headers={"X-App-Token": token, "Content-Type": ctype} if data else {"X-App-Token": token})
    with urllib.request.urlopen(r) as resp:
        return resp.read()


def wait(app, jid):
    for _ in range(100):
        if jid not in app.running:
            return
        time.sleep(0.05)
    raise AssertionError("단계가 끝나지 않음")


def test_job_flow(server):
    base, app = server
    boundary = "XB"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"notice\"\r\n\r\n\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"제안요청서.hwpx\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\nxx\r\n--{boundary}--\r\n").encode()
    raw = json.loads(req(base, "/api/jobs", body, f"multipart/form-data; boundary={boundary}"))["id"]
    wait(app, raw)
    jid = urllib.parse.quote(raw)
    for step in ["analyze", "concepts"]:
        req(base, f"/api/jobs/{jid}/run", json.dumps({"step": step}).encode())
        wait(app, raw)
    req(base, f"/api/jobs/{jid}/choose", json.dumps({"index": 1}).encode())
    req(base, f"/api/jobs/{jid}/run", json.dumps({"step": "auto"}).encode())
    wait(app, raw)
    d = json.loads(req(base, f"/api/jobs/{jid}"))
    assert d["error"] is None, d["error"]
    assert all(d["done"].values()), [k for k, v in d["done"].items() if not v]
    assert d["concepts"]["chosen"] == 1 and d["title"] == "빛의 기억"
    html_text = req(base, f"/api/jobs/{jid}/html").decode()
    assert "<b>계획</b>" in html_text and "exhibition hall" in html_text and "- 1 -" in html_text


def test_token_required(server):
    base, _ = server
    with pytest.raises(urllib.error.HTTPError) as e:
        req(base, "/api/jobs", token="bad")
    assert e.value.code == 403


def test_choose_clears_later_steps(server, tmp_path):
    _, app = server
    job = app.create("", [("a.hwpx", b"x")], [])
    job.put("concepts", {"candidates": [{"name": "A"}], "chosen": None})
    job.put("outline", {"pages": []})
    assert job.path("outline").exists()
    job.clear_after("concepts")
    assert not job.path("outline").exists()


def _fake_claude(tmp_path, result: dict):
    exe = tmp_path / "claude"
    exe.write_text("#!/usr/bin/env python3\nimport sys, json, os\nsys.stdin.read()\n"
                   "assert 'ANTHROPIC_API_KEY' not in os.environ\n"
                   f"print(json.dumps({result!r}))\n", encoding="utf-8")
    exe.chmod(0o755)
    return str(exe)


def test_claude_code_backend(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("PROPOSAL_AI", "claude-code")
    monkeypatch.setenv("PROPOSAL_CLAUDE", _fake_claude(tmp_path, {"type": "result", "subtype": "success", "is_error": False,
                                                                   "result": "", "structured_output": {"color": "빨강"}}))
    assert ai.backend() == "claude-code" and ai.ready()
    assert ai._call([{"type": "text", "text": "q"}], {"type": "object"}) == {"color": "빨강"}


def test_claude_code_usage_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("PROPOSAL_AI", "claude-code")
    monkeypatch.setenv("PROPOSAL_CLAUDE", _fake_claude(tmp_path, {"type": "result", "subtype": "success", "is_error": True,
                                                                   "result": "Claude AI usage limit reached|1796700000"}))
    with pytest.raises(ai.AIError, match="한도"):
        ai._call([{"type": "text", "text": "q"}], {"type": "object"})


def test_delete_job(server):
    base, app = server
    job = app.create("", [("a.hwpx", b"x")], [])
    req(base, f"/api/jobs/{urllib.parse.quote(job.id)}/delete", b"{}")
    assert not job.root.exists()
    busy = app.create("", [("b.hwpx", b"x")], [])
    app.running[busy.id] = {"step": "read"}
    with pytest.raises(urllib.error.HTTPError) as e:
        req(base, f"/api/jobs/{urllib.parse.quote(busy.id)}/delete", b"{}")
    assert e.value.code == 400 and busy.root.exists()


def test_figma_plugin_zip(server):
    import io
    import zipfile

    base, _ = server
    names = zipfile.ZipFile(io.BytesIO(req(base, "/api/figma-plugin"))).namelist()
    assert {n.split("/")[-1] for n in names} >= {"manifest.json", "code.js", "ui.html"}


def test_figma_layout_export(tmp_path):
    pytest.importorskip("playwright")
    an = {"spec": {"paper": "A4"}, "project": {"name": "사업", "exhibit_title": "빛의 숲"}}
    ol = {"pages": [{"no": 1, "part": "Ⅰ", "title": "사업 개요"}]}
    pages = {"1": {"blocks": [{"type": "lead", "sub": "방향", "text": "**직접** 만지는 공간"},
                              {"type": "bullets", "items": ["체험물 12종"]},
                              {"type": "image", "images": [{"title": "입구", "prompt": "entrance"}]}]}}
    hp = tmp_path / "t.html"
    hp.write_text(render.document(an, ol, pages), encoding="utf-8")
    fp = tmp_path / "f.json"
    try:
        render.to_pdf(hp, tmp_path / "t.pdf", fp, an["spec"], "시험")
    except RuntimeError:
        pytest.skip("브라우저 없음")
    d = json.loads(fp.read_text(encoding="utf-8"))
    assert [p["name"] for p in d["pages"]] == ["01 표지", "02 목차", "03 사업 개요"]
    p = d["pages"][2]
    assert round(p["w"]) == 794 and round(p["h"]) == 1123
    texts = {t["text"]: t for t in p["texts"]}
    assert "• 체험물 12종" in texts and "직접 만지는 공간" in texts and "- 1 -" in texts
    assert texts["직접 만지는 공간"]["runs"][0]["bold"]
    assert all(t["x"] >= 75 for t in p["texts"])  # 여백(20mm) 안쪽
    assert any(all(b and b["dashed"] for b in r["borders"]) for r in p["rects"])  # 이미지 자리 점선


def test_figma_push_scripts_and_check(tmp_path, monkeypatch):
    from proposal import figmapush
    layout = {"title": "빛의 숲", "font": "", "pages": [
        {"name": "01 표지", "w": 793.7, "h": 1122.5,
         "rects": [{"x": 10, "y": 10, "w": 100, "h": 50, "fill": None,
                    "borders": [{"w": 1, "c": {"r": 0.7, "g": 0.3, "b": 0, "a": 1}, "dashed": True}] * 4}],
         "texts": [{"x": 75, "y": 80, "w": 600, "h": 20, "text": "직접 만지는 공간", "lineHeight": 25, "align": "left",
                    "single": True, "runs": [{"start": 0, "end": 2, "size": 18, "bold": True, "color": {"r": 0, "g": 0, "b": 0, "a": 1}}]}]},
        {"name": "02 개요", "w": 793.7, "h": 1122.5, "rects": [],
         "texts": [{"x": 0, "y": 0, "w": 10, "h": 10, "text": "가" * 500, "lineHeight": 20, "align": "center",
                    "single": False, "runs": [{"start": 0, "end": 500, "size": 12, "bold": False, "color": None}]}] * 120}]}
    items = figmapush.scripts(layout)
    assert items[0]["expect"] == {"rects": 1, "texts": 1, "chars": 9}
    assert len(items) > 2 and all(len(it["code"]) < 50000 for it in items)  # 긴 쪽은 나눔
    assert items[1]["key"] == "02-1" and items[2]["expect"]["rects"] == 0
    assert sum(it["expect"]["texts"] for it in items[1:]) == 120
    assert figmapush._hex({"r": 1, "g": 0, "b": 0, "a": 1}) == "ff0000"
    assert figmapush._hex({"r": 1, "g": 0, "b": 0, "a": 0.5}) == "ff000080"

    # 가짜 claude: 스크립트를 실행한 것처럼 기대값을 돌려줌(02-2만 틀리게)
    exp = {it["key"]: it["expect"] for it in items}
    res = [{"key": k, **v, "error": ""} for k, v in exp.items()]
    res[2]["chars"] -= 1
    out = {"type": "result", "subtype": "success", "is_error": False,
           "structured_output": {"file_url": "https://www.figma.com/design/abc", "error": "", "results": res}}
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\ncat > /dev/null\nls script_*.js > " + str(tmp_path / "seen.txt") + "\necho '" + json.dumps(out) + "'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PROPOSAL_CLAUDE", str(fake))
    r = figmapush.push(layout, "빛의 숲")
    assert r == {"url": "https://www.figma.com/design/abc", "pages": len(items), "bad": [items[2]["key"]]}
    assert len((tmp_path / "seen.txt").read_text().split()) == len(items)

    bad = {"file_url": "", "error": "피그마 연결 도구가 없음", "results": []}
    with pytest.raises(figmapush.ai.AIError, match="피그마 연결 도구가 없음"):
        figmapush.check(items, bad)


def test_figma_push_step(server, tmp_path, monkeypatch):
    base, app = server
    job = app.create("", [("a.hwpx", b"x")], [])
    (job.root / web.FIGMA_FILE).write_text(json.dumps({"pages": []}), encoding="utf-8")
    monkeypatch.setattr(web.ai, "claude_bin", lambda: "claude")
    monkeypatch.setattr(web.figmapush, "push", lambda layout, title: {"url": "https://www.figma.com/design/x", "pages": 3, "bad": ["02"]})
    req(base, f"/api/jobs/{job.id}/run", json.dumps({"step": "figma"}).encode())
    wait(app, job.id)
    d = json.loads(req(base, f"/api/jobs/{job.id}"))
    assert d["figma_url"] == "https://www.figma.com/design/x" and d["figma_bad"] == ["02"] and not d["error"]
    job.clear_after("write")  # 본문을 다시 쓰면 예전 피그마 링크는 지움
    assert not json.loads(req(base, f"/api/jobs/{job.id}"))["figma_url"]
