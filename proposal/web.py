"""디자인 평가서(정성평가 제안서) 제작 웹앱 — 수집 웹앱(8765)과 따로 서버 PC 8770 포트.

  bash proposal/start.sh                  (서버 PC, Git Bash) — 저장소 .env의 APP_TOKEN·ANTHROPIC_API_KEY·NARA_SERVICE_KEY를 씀
  py -m proposal.web --port 8770          직접 켜기

흐름(공고 하나 = 작업 하나, output/proposal_web/<작업>/):
  만들기(공고번호 또는 첨부 올리기 + 도면) → 읽기 → 분석 → 콘셉트 후보 → 고르기 → 쪽 구성안 → 본문 → PDF
단계마다 결과 JSON을 작업 폴더에 남기고, 앞 단계를 다시 돌리면 뒤 단계 결과는 지움.
공고 원문과 만든 제안서는 회사 영업 자료라 저장소에 올리지 않음(output/는 .gitignore).
"""

from __future__ import annotations

import argparse
import hmac
import json
import logging
import mimetypes
import os
import re
import shutil
import threading
import time
import traceback
from email.parser import BytesParser
from email.policy import default as email_default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import ai, figma, figmapush, render, sources
from .model import Workspace

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"
JOBS = Path(os.environ.get("PROPOSAL_JOBS_DIR") or ROOT / "output" / "proposal_web")
FIGMA_FILE = "제안서_피그마.json"
STEPS = ["read", "analyze", "concepts", "outline", "write", "render"]
FILES = {"read": "texts.json", "analyze": "analysis.json", "concepts": "concept.json",
         "outline": "outline.json", "write": "pages.json", "render": "제안서.html"}
MAX_UPLOAD = 150 * 1024 * 1024
log = logging.getLogger("proposal.web")


def _safe(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("._")[:80] or "작업"


class Job:
    """작업 폴더 하나."""

    def __init__(self, root: Path):
        self.root = root
        self.ws = Workspace.open(root)

    @property
    def id(self) -> str:
        return self.root.name

    def path(self, step: str) -> Path:
        return self.root / FILES[step]

    def get(self, step: str):
        p = self.path(step)
        if not p.exists() or p.suffix != ".json":
            return None
        return json.loads(p.read_text(encoding="utf-8"))

    def put(self, step: str, data) -> None:
        p = self.path(step)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)

    def clear_after(self, step: str) -> None:
        for s in STEPS[STEPS.index(step) + 1:]:
            p = self.path(s)
            if p.exists():
                p.unlink()
        if STEPS.index(step) < STEPS.index("render"):
            for extra in ("제안서.pdf", FIGMA_FILE):
                q = self.root / extra
                if q.exists():
                    q.unlink()
            self.drop_figma_link()

    def drop_figma_link(self) -> None:
        self.ws = Workspace.open(self.root)
        if self.ws.meta.pop("figma_url", None) is not None:
            self.ws.meta.pop("figma_bad", None)
            self.ws.save_meta()

    @property
    def drawings(self) -> list[Path]:
        d = self.root / "도면"
        return sorted(p for p in d.glob("*") if p.is_file()) if d.is_dir() else []

    def texts(self) -> dict[str, str]:
        return self.get("read") or {}

    def summary(self) -> dict:
        meta = self.ws.meta
        done = {s: self.path(s).exists() for s in STEPS}
        return {"id": self.id, "title": meta.get("title") or self.id, "no": meta.get("notice") or "",
                "created": meta.get("created"), "done": done,
                "pdf": (self.root / "제안서.pdf").exists(), "figma": (self.root / FIGMA_FILE).exists(),
                "figma_url": meta.get("figma_url") or "", "figma_bad": meta.get("figma_bad") or []}


class App:
    def __init__(self, token: str | None):
        self.token = token
        self.running: dict[str, dict] = {}  # 작업 id → {"step", "started", "progress"}
        self.errors: dict[str, str] = {}
        self.lock = threading.Lock()
        JOBS.mkdir(parents=True, exist_ok=True)

    def job(self, jid: str) -> Job:
        root = (JOBS / _safe(jid)).resolve()
        if root.parent != JOBS.resolve() or not root.is_dir():
            raise KeyError(jid)
        return Job(root)

    def jobs(self) -> list[dict]:
        out = []
        for p in JOBS.iterdir():
            if p.is_dir():
                j = Job(p).summary()
                j["running"], j["error"] = self.running.get(j["id"]), self.errors.get(j["id"])
                c = Job(p).get("concepts") or {}
                j["chosen"] = c.get("chosen") is not None
                a = Job(p).get("analyze") or {}
                j["client"] = (a.get("project") or {}).get("client") or ""
                out.append(j)
        return sorted(out, key=lambda j: j.get("created") or "", reverse=True)

    def create(self, notice: str, files: list[tuple[str, bytes]], drawings: list[tuple[str, bytes]]) -> Job:
        base = notice.strip().upper().split("-")[0] if notice.strip() else (Path(files[0][0]).stem if files else "작업")
        jid = _safe(base)
        root = JOBS / jid
        n = 2
        while root.exists():
            root = JOBS / f"{jid}_{n}"
            n += 1
        job = Job(root)
        job.ws.files_dir.mkdir(parents=True, exist_ok=True)
        for name, data in files:
            (job.ws.files_dir / _safe(Path(name).name)).write_bytes(data)
        if drawings:
            d = root / "도면"
            d.mkdir(exist_ok=True)
            for name, data in drawings:
                (d / _safe(Path(name).name)).write_bytes(data)
        job.ws.meta.update({"created": time.strftime("%Y-%m-%d %H:%M"), "notice": notice.strip(),
                            "title": Path(files[0][0]).stem if files and not notice.strip() else notice.strip()})
        job.ws.save_meta()
        return job

    # ── 단계 실행(뒤에서) ──────────────────────────────
    def start(self, job: Job, step: str, **kw) -> None:
        with self.lock:
            if job.id in self.running:
                raise RuntimeError("이미 진행 중인 단계가 있습니다")
            self.running[job.id] = {"step": step, "started": time.time(), "progress": ""}
            self.errors.pop(job.id, None)
        threading.Thread(target=self._run, args=(job, step, kw), daemon=True).start()

    def _run(self, job: Job, step: str, kw: dict) -> None:
        chain = {"auto": ["outline", "write", "render"]}.get(step, [step])
        try:
            for s in chain:
                self.running[job.id]["step"] = s
                self._step(job, s, **kw)
        except Exception as err:  # noqa: BLE001
            msg = str(err) if isinstance(err, (ai.AIError, RuntimeError)) else f"{type(err).__name__}: {err}"
            self.errors[job.id] = msg[:500]
            log.warning("작업 %s 단계 %s 실패: %s\n%s", job.id, step, err, traceback.format_exc()[-1500:])
        finally:
            self.running.pop(job.id, None)

    def _step(self, job: Job, step: str, note: str = "", **_):
        if step == "figma":
            src = job.root / FIGMA_FILE
            if not src.exists():
                raise RuntimeError("PDF를 먼저 만드세요")
            res = figmapush.push(json.loads(src.read_text(encoding="utf-8")), job.ws.meta.get("title") or job.id)
            job.ws.meta["figma_url"], job.ws.meta["figma_bad"] = res["url"], res["bad"]
            job.ws.save_meta()
            return
        if step != "read" and not ai.ready() and step != "render":
            raise RuntimeError("서버 PC에 Claude Code가 없습니다 — 설치 후 claude 로그인" if ai.backend() == "claude-code"
                               else "Claude API 키가 없습니다 — 서버 PC .env에 ANTHROPIC_API_KEY")
        if step == "read":
            notice = job.ws.meta.get("notice")
            if notice and not any(job.ws.files_dir.glob("*")):
                sources.fetch(job.ws, notice)
            texts = sources.read_texts(job.ws)
            if not any(t.strip() for t in texts.values()):
                raise RuntimeError("읽을 수 있는 첨부가 없습니다(PDF·HWP·HWPX)")
            job.put("read", texts)
            job.clear_after("read")
        elif step == "analyze":
            res = ai.analyze(job.texts(), job.drawings)
            job.put("analyze", res)
            proj = res.get("project") or {}
            if proj.get("name"):
                job.ws.meta["title"] = proj.get("exhibit_title") or proj["name"]
                job.ws.save_meta()
            job.clear_after("analyze")
        elif step == "concepts":
            res = ai.concepts(job.texts(), job.get("analyze"), note)
            res["chosen"] = None
            job.put("concepts", res)
            job.clear_after("concepts")
        elif step == "outline":
            c = job.get("concepts") or {}
            chosen = c.get("chosen_concept")
            if not chosen:
                raise RuntimeError("콘셉트를 먼저 고르세요")
            job.put("outline", ai.outline(job.texts(), job.get("analyze"), chosen))
            job.clear_after("outline")
        elif step == "write":
            c, o = job.get("concepts"), job.get("outline")
            done = job.get("write") or {}
            total = len(o.get("pages") or [])

            def on_page(p, res):
                done[str(int(p["no"]))] = res
                job.put("write", done)
                self.running[job.id]["progress"] = f"{sum(1 for v in done.values() if 'blocks' in v)}/{total}"

            ai.write_all(job.texts(), job.get("analyze"), c["chosen_concept"], o["pages"], done, on_page=on_page)
            for p in [job.root / "제안서.pdf", job.root / FIGMA_FILE, job.path("render")]:
                if p.exists():
                    p.unlink()
            job.drop_figma_link()
        elif step == "render":
            c = job.get("concepts") or {}
            html_text = render.document(job.get("analyze") or {}, job.get("outline") or {}, job.get("write") or {}, c.get("chosen_concept"))
            hp = job.path("render")
            hp.write_text(html_text, encoding="utf-8")
            job.drop_figma_link()
            try:
                spec = (job.get("analyze") or {}).get("spec") or {}
                over = render.to_pdf(hp, job.root / "제안서.pdf", job.root / FIGMA_FILE, spec,
                                     job.ws.meta.get("title") or job.id)
                job.ws.meta["overflow"] = over
                job.ws.meta.pop("pdf_note", None)
            except ImportError:
                job.ws.meta["overflow"] = []
                job.ws.meta["pdf_note"] = "Playwright 없음 — HTML만"
            except RuntimeError as err:
                job.ws.meta["overflow"] = []
                job.ws.meta["pdf_note"] = str(err)[:200]
            job.ws.save_meta()

    def detail(self, job: Job) -> dict:
        d = job.summary()
        d.update({"analysis": job.get("analyze"), "concepts": job.get("concepts"), "outline": job.get("outline"),
                  "pages": {k: ("error" if "error" in v else "ok") for k, v in (job.get("write") or {}).items()},
                  "page_errors": {k: v["error"] for k, v in (job.get("write") or {}).items() if "error" in v},
                  "files": sorted(p.name for p in job.ws.files_dir.glob("*")) if job.ws.files_dir.is_dir() else [],
                  "drawings": [p.name for p in job.drawings], "texts": {k: len(v) for k, v in job.texts().items()},
                  "running": self.running.get(job.id), "error": self.errors.get(job.id),
                  "overflow": job.ws.meta.get("overflow"), "pdf_note": job.ws.meta.get("pdf_note"),
                  "ai": ai.ready(), "model": ai.MODEL, "backend": "Claude Code" if ai.backend() == "claude-code" else "API"})
        return d


def _multipart(headers, body: bytes) -> tuple[dict[str, str], dict[str, list[tuple[str, bytes]]]]:
    msg = BytesParser(policy=email_default).parsebytes(
        b"Content-Type: " + headers.get("Content-Type", "").encode() + b"\r\n\r\n" + body)
    fields: dict[str, str] = {}
    files: dict[str, list[tuple[str, bytes]]] = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        fname = part.get_filename()
        data = part.get_payload(decode=True) or b""
        if fname:
            if data:
                files.setdefault(name, []).append((fname, data))
        elif name:
            fields[name] = data.decode("utf-8", "replace")
    return fields, files


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        server_version = "ProposalWeb/1"

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.command, urlparse(self.path).path)

        def _token_given(self) -> str:
            q = parse_qs(urlparse(self.path).query).get("t", [""])[0].split("?")[0]
            if q:
                return q
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "proposal_token":
                    return v
            return self.headers.get("X-App-Token") or ""

        def _ok(self) -> bool:
            return not app.token or hmac.compare_digest(self._token_given().encode(), app.token.encode())

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, code: int = 200):
            self._send(code, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _body(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_UPLOAD:
                raise ValueError("파일이 너무 큽니다(150MB까지)")
            return self.rfile.read(n) if n else b""

        def do_GET(self):
            u = urlparse(self.path)
            if not self._ok():
                return self._send(403, "접속 토큰이 필요합니다 (?t=토큰)".encode(), "text/plain; charset=utf-8")
            if u.path in ("/", "/index.html"):
                extra = {}
                if app.token and parse_qs(u.query).get("t"):
                    extra["Set-Cookie"] = f"proposal_token={app.token}; HttpOnly; SameSite=Lax; Path=/; Max-Age=31536000"
                return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8", extra)
            parts = [unquote(x) for x in u.path.strip("/").split("/")]
            try:
                if parts == ["api", "jobs"]:
                    return self._json({"jobs": app.jobs(), "ai": ai.ready()})
                if len(parts) == 3 and parts[:2] == ["api", "jobs"]:
                    return self._json(app.detail(app.job(parts[2])))
                if parts == ["api", "figma-plugin"]:
                    return self._send(200, figma.plugin_zip(), "application/zip",
                                      {"Content-Disposition": f"attachment; filename*=UTF-8''{quote('지일 제안서 가져오기.zip')}"})
                if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] in ("pdf", "html", "figma"):
                    job = app.job(parts[2])
                    fname = {"pdf": "제안서.pdf", "html": "제안서.html", "figma": FIGMA_FILE}[parts[3]]
                    p = job.root / fname
                    if not p.exists():
                        return self._json({"error": "아직 없습니다"}, 404)
                    ext = "json" if parts[3] == "figma" else parts[3]
                    name = f"{_safe(job.ws.meta.get('title') or job.id)}_정성제안서{'_피그마' if parts[3] == 'figma' else ''}.{ext}"
                    disp = "inline" if parts[3] == "html" else f"attachment; filename*=UTF-8''{quote(name)}"
                    return self._send(200, p.read_bytes(), mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                                      {"Content-Disposition": disp})
            except KeyError:
                return self._json({"error": "작업을 찾지 못했습니다"}, 404)
            return self._json({"error": "없는 주소"}, 404)

        def do_POST(self):
            u = urlparse(self.path)
            if not self._ok():
                return self._json({"error": "접속 토큰이 필요합니다"}, 403)
            parts = [unquote(x) for x in u.path.strip("/").split("/")]
            try:
                body = self._body()
                if parts == ["api", "jobs"]:
                    fields, files = _multipart(self.headers, body)
                    notice = fields.get("notice", "").strip()
                    if not notice and not files.get("files"):
                        return self._json({"error": "공고번호나 첨부 파일이 필요합니다"}, 400)
                    if notice and not re.fullmatch(r"[A-Za-z0-9]{8,14}(-\d{1,3})?", notice):
                        return self._json({"error": "공고번호 형식이 아닙니다"}, 400)
                    job = app.create(notice, files.get("files", []), files.get("drawings", []))
                    app.start(job, "read")
                    return self._json({"id": job.id})
                if len(parts) == 4 and parts[:2] == ["api", "jobs"]:
                    job = app.job(parts[2])
                    data = json.loads(body or b"{}")
                    action = parts[3]
                    if action == "run":
                        step = data.get("step")
                        if step not in STEPS + ["auto", "figma"]:
                            return self._json({"error": "없는 단계"}, 400)
                        if step == "figma" and not (ai.claude_bin() and (job.root / FIGMA_FILE).exists()):
                            return self._json({"error": "서버 PC Claude Code와 PDF가 있어야 합니다"}, 400)
                        app.start(job, step, note=str(data.get("note") or "")[:2000])
                        return self._json({"ok": True})
                    if action == "delete":
                        if job.id in app.running:
                            return self._json({"error": "진행 중인 작업은 삭제할 수 없습니다"}, 400)
                        shutil.rmtree(job.root)
                        app.errors.pop(job.id, None)
                        return self._json({"ok": True})
                    if action == "choose":
                        c = job.get("concepts")
                        i = int(data.get("index", -1))
                        if not c or not 0 <= i < len(c.get("candidates") or []):
                            return self._json({"error": "고를 콘셉트가 없습니다"}, 400)
                        c["chosen"] = i
                        c["chosen_concept"] = c["candidates"][i]
                        job.put("concepts", c)
                        job.clear_after("concepts")
                        return self._json({"ok": True})
                    if action == "outline":
                        o = job.get("outline")
                        pages = data.get("pages")
                        if not o or not isinstance(pages, list):
                            return self._json({"error": "구성안이 없습니다"}, 400)
                        o["pages"] = pages
                        job.put("outline", o)
                        job.clear_after("outline")
                        return self._json({"ok": True})
            except KeyError:
                return self._json({"error": "작업을 찾지 못했습니다"}, 404)
            except (ValueError, RuntimeError) as err:
                return self._json({"error": str(err)}, 400)
            return self._json({"error": "없는 주소"}, 404)

    return H


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m proposal.web")
    ap.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PROPOSAL_PORT", "8770")))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = App(os.environ.get("APP_TOKEN", "").strip() or None)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(app))
    log.info("디자인 평가서 웹앱: http://%s:%d/ (Claude %s · %s, 모델 %s)", args.host, args.port, ai.backend(), "준비됨" if ai.ready() else "준비 안 됨", ai.MODEL)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
