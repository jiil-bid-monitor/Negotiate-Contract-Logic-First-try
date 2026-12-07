"""정성평가 제안서(디자인 평가서)를 Claude로 쓰는 단계들 — 공고 분석 → 콘셉트 후보 → 쪽 구성안 → 쪽마다 본문.

Claude를 부르는 길은 둘(PROPOSAL_AI로 고름, 없으면 서버 PC에 Claude Code가 있으면 그쪽):
  claude-code — 서버 PC에 깔고 구독 계정으로 로그인한 Claude Code를 `claude -p`로 부름(구독 한도에서 빠짐, API 키 안 씀).
                API 키 환경 변수는 지우고 부름 — 남아 있으면 Claude Code가 API로 요금을 냄.
  api         — Claude API(.env ANTHROPIC_API_KEY). 공고 글 프롬프트 캐시·서버 쪽 대체 모델(fallbacks 'default').
어느 쪽이든 답은 JSON 스키마로 받음(structured outputs). 모델은 PROPOSAL_MODEL로 바꿀 수 있음.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MODEL = os.environ.get("PROPOSAL_MODEL", "claude-opus-5-5")
BETAS = ["server-side-fallback-2026-07-01"]
MAX_DOC_CHARS = 400_000  # 공고 글이 이보다 길면 알림(잘라 보내지 않음)

SYSTEM = """당신은 한국 공공 전시·조형물·조명 사업의 협상에 의한 계약 제안서를 쓰는 기획 책임자입니다.
평가위원이 정성평가 점수를 매기는 기술제안서(디자인 평가서)를 씁니다.
원칙:
- 제안요청서·과업지시서가 요구한 것을 빠짐없이 다루고, 평가항목 배점이 큰 곳에 지면을 더 씁니다.
- 어디에나 붙일 수 있는 일반론 대신 이 사업의 장소·기관·자료·관람객에서 나온 구체적인 내용을 씁니다.
- '가능하다·고려한다·노력한다' 같은 모호한 표현을 쓰지 않고 '~함'으로 확정해 씁니다.
- 제안요청서에 없는 사실(연도·수치·인명·유물 정보)을 지어내지 않습니다. 확인이 필요한 수치는 '(확인 필요)'를 붙입니다.
- 업체명·로고·실적처럼 제안사를 알 수 있는 표기는 쓰지 않습니다(익명 심사).
- 모든 글은 한국어로 씁니다."""

_client = None


def _env_key() -> str:
    if os.environ.get("ANTHROPIC_API_KEY"):
        return os.environ["ANTHROPIC_API_KEY"]
    try:
        from quantdocs.vault import read_env

        return read_env("ANTHROPIC_API_KEY") or ""
    except Exception:  # noqa: BLE001
        return ""


def claude_bin() -> str:
    """서버 PC의 Claude Code 실행 파일(PROPOSAL_CLAUDE로 지정, 없으면 PATH·흔한 설치 자리)."""
    exe = os.environ.get("PROPOSAL_CLAUDE") or shutil.which("claude") or ""
    if not exe:
        home = Path.home()
        for p in (home / ".local" / "bin" / "claude.exe", home / ".local" / "bin" / "claude",
                  home / "AppData" / "Roaming" / "npm" / "claude.cmd"):
            if p.exists():
                return str(p)
    return exe


def backend() -> str:
    want = (os.environ.get("PROPOSAL_AI") or "").strip().lower()
    if want in ("api", "claude-code"):
        return want
    return "claude-code" if claude_bin() else "api"


def ready() -> bool:
    if backend() == "claude-code":
        return bool(claude_bin())
    return bool(_env_key() or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def client():
    global _client
    if _client is None:
        import anthropic

        key = _env_key()
        _client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
    return _client


class AIError(RuntimeError):
    pass


def _doc_block(texts: dict[str, str]) -> dict:
    body = "\n\n".join(f"=== 첨부: {name} ===\n{t}" for name, t in texts.items() if t.strip())
    if len(body) > MAX_DOC_CHARS:
        raise AIError(f"공고 글이 너무 깁니다({len(body):,}자) — 제안요청서·과업지시서만 남기고 다시 시도")
    return {"type": "text", "text": "<공고문서>\n" + body + "\n</공고문서>", "cache_control": {"type": "ephemeral"}}


def _images(paths: list[Path]) -> list[dict]:
    """도면(PDF·그림)을 PNG로 — 쪽마다 하나, 최대 4쪽."""
    out: list[dict] = []
    for p in paths:
        data: list[bytes] = []
        try:
            if p.suffix.lower() == ".pdf":
                import io

                import pypdfium2

                doc = pypdfium2.PdfDocument(str(p))
                for i in range(min(len(doc), 4 - len(out))):
                    img = doc[i].render(scale=2).to_pil().convert("RGB")
                    img.thumbnail((2000, 2000))
                    buf = io.BytesIO()
                    img.save(buf, "PNG")
                    data.append(buf.getvalue())
            elif p.suffix.lower() in (".png", ".jpg", ".jpeg"):
                b = p.read_bytes()
                if b[:3] == b"\xff\xd8\xff" or b[:8] == b"\x89PNG\r\n\x1a\n":
                    data.append(b)
        except Exception:  # noqa: BLE001 — 못 여는 도면은 건너뜀
            continue
        for b in data:
            mt = "image/jpeg" if b[:3] == b"\xff\xd8\xff" else "image/png"
            out.append({"type": "image", "source": {"type": "base64", "media_type": mt, "data": base64.b64encode(b).decode()}})
        if len(out) >= 4:
            break
    return out


def _call(content: list[dict], schema: dict, effort: str = "medium", max_tokens: int = 32000) -> dict:
    """한 번 부르고 JSON을 돌려줌. 거절·잘림이면 AIError."""
    if backend() == "claude-code":
        return _call_cli(content, schema, effort)
    return _call_api(content, schema, effort, max_tokens)


CLI_TIMEOUT = int(os.environ.get("PROPOSAL_CLI_TIMEOUT", "1200"))
_LIMIT_WORDS = ("usage limit", "limit reached", "rate limit", "5-hour limit", "weekly limit", "out of extra usage")


def _call_cli(content: list[dict], schema: dict, effort: str) -> dict:
    """서버 PC Claude Code(`claude -p`) — 글은 표준 입력으로, 도면 그림은 임시 폴더 파일로 두고 Read 도구로만 보게 함."""
    exe = claude_bin()
    if not exe:
        raise AIError("서버 PC에 Claude Code가 없습니다 — 설치 후 claude 로그인")
    with tempfile.TemporaryDirectory(prefix="proposal_ai_") as tmp:
        parts, pics = [], []
        for b in content:
            if b["type"] == "text":
                parts.append(b["text"])
            elif b["type"] == "image":
                ext = ".jpg" if b["source"]["media_type"] == "image/jpeg" else ".png"
                pic = Path(tmp) / f"도면_{len(pics) + 1}{ext}"
                pic.write_bytes(base64.b64decode(b["source"]["data"]))
                pics.append(pic)
        if pics:
            parts.insert(1, "도면 그림 파일(Read 도구로 모두 열어 볼 것): " + ", ".join(str(p) for p in pics))
        sys_file = Path(tmp) / "system.txt"
        sys_file.write_text(SYSTEM, encoding="utf-8")
        cmd = [exe, "-p", "--output-format", "json", "--json-schema", json.dumps(schema, ensure_ascii=False),
               "--system-prompt-file", str(sys_file), "--tools", "Read" if pics else "",
               "--no-session-persistence", "--setting-sources", "", "--model", MODEL, "--effort", effort]
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
        try:
            proc = subprocess.run(cmd, input="\n\n".join(parts).encode("utf-8"), cwd=tmp, env=env,
                                  capture_output=True, timeout=CLI_TIMEOUT)
        except subprocess.TimeoutExpired as err:
            raise AIError(f"Claude Code가 {CLI_TIMEOUT // 60}분 안에 끝내지 못했습니다") from err
        except OSError as err:
            raise AIError(f"Claude Code를 실행하지 못했습니다: {err}") from err
    return parse_cli(proc)


def parse_cli(proc) -> dict:
    """`claude -p --output-format json` 결과 → structured_output(JSON). 로그인·한도·오류는 AIError."""
    out = proc.stdout.decode("utf-8", "replace").strip()
    try:
        res = json.loads(out.splitlines()[-1] if out else "")
    except (json.JSONDecodeError, IndexError):
        msg = (proc.stderr.decode("utf-8", "replace") or out).strip()
        low = msg.lower()
        if "login" in low or "authenticat" in low or "api key" in low:
            raise AIError(f"서버 PC Claude Code가 로그인돼 있지 않습니다 — 서버 PC에서 claude 실행 후 /login (원문: {msg[:200]})") from None
        raise AIError(f"Claude Code 오류: {msg[:300]}") from None
    if res.get("is_error") or res.get("subtype") != "success":
        msg = str(res.get("result") or res.get("subtype") or "")
        if any(w in msg.lower() for w in _LIMIT_WORDS):
            raise AIError("Claude 구독 사용 한도에 걸렸습니다 — 한도가 풀린 뒤 다시") from None
        if "login" in msg.lower() or "authenticat" in msg.lower():
            raise AIError(f"서버 PC Claude Code가 로그인돼 있지 않습니다 — 서버 PC에서 claude 실행 후 /login (원문: {msg[:200]})") from None
        raise AIError(f"Claude Code 오류: {msg[:300]}")
    data = res.get("structured_output")
    if data is None:
        try:
            data = json.loads(res.get("result") or "")
        except json.JSONDecodeError as err:
            raise AIError("Claude 답을 읽지 못했습니다(JSON 아님)") from err
    return data


def _call_api(content: list[dict], schema: dict, effort: str, max_tokens: int) -> dict:
    import anthropic

    try:
        with client().beta.messages.stream(
            model=MODEL,
            max_tokens=max_tokens,
            system=SYSTEM,
            betas=BETAS,
            fallbacks="default",
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": content}],
        ) as stream:
            msg = stream.get_final_message()
    except anthropic.AuthenticationError as err:
        raise AIError("Claude API 키가 맞지 않습니다(.env ANTHROPIC_API_KEY)") from err
    except anthropic.RateLimitError as err:
        raise AIError("Claude API 사용 한도에 걸렸습니다 — 잠시 뒤 다시") from err
    except anthropic.APIStatusError as err:
        raise AIError(f"Claude API 오류 {err.status_code}: {getattr(err, 'message', err)}") from err
    except anthropic.APIConnectionError as err:
        raise AIError("Claude API에 연결하지 못했습니다(네트워크)") from err
    if msg.stop_reason == "refusal":
        raise AIError("Claude가 이 요청을 거절했습니다")
    if msg.stop_reason == "max_tokens":
        raise AIError("답이 길어 잘렸습니다 — 다시 시도")
    text = next((b.text for b in msg.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError as err:
        raise AIError("Claude 답을 읽지 못했습니다(JSON 아님)") from err


def _obj(props: dict, req: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": req or list(props), "additionalProperties": False}


S = {"type": "string"}
N = {"type": "number"}
LS = {"type": "array", "items": S}

ANALYSIS_SCHEMA = _obj({
    "project": _obj({"name": S, "client": S, "site": S, "area": S, "period": S, "budget": S, "exhibit_title": S, "summary": S}),
    "parts": {"type": "array", "items": {"type": "string", "enum": ["전시", "조형물", "조명", "공간·인테리어", "영상·미디어", "기타"]}},
    "spec": _obj({"paper": S, "orientation": {"type": "string", "enum": ["세로", "가로"]}, "page_limit": N,
                  "font": S, "body_pt": N, "title_pt": N, "margin_mm": N, "anonymous": {"type": "boolean"},
                  "toc_required": LS, "notes": LS}),
    "qualitative_total": N,
    "criteria": {"type": "array", "items": _obj({"group": S, "item": S, "points": N, "elements": LS})},
    "requirements": {"type": "array", "items": _obj({"topic": S, "text": S})},
    "client_plan": {"type": "array", "items": _obj({"section": S, "content": S, "materials": S})},
    "space": _obj({"description": S, "width_m": N, "depth_m": N, "entrances": S, "constraints": LS}),
    "presentation": S,
})

CONCEPT_SCHEMA = _obj({
    "problem": S,
    "problem_basis": LS,
    "candidates": {"type": "array", "items": _obj({
        "name": S, "tagline": S, "story": S, "devices": {"type": "array", "items": _obj({"name": S, "text": S})},
        "per_section": {"type": "array", "items": _obj({"section": S, "idea": S})},
        "strengths": LS, "risks": LS})},
    "recommend": S,
})

OUTLINE_SCHEMA = _obj({
    "pages": {"type": "array", "items": _obj({
        "no": N, "part": S, "title": S, "criteria": LS, "points": LS, "visuals": LS})},
})

BLOCK = _obj({
    "type": {"type": "string", "enum": ["h2", "h3", "lead", "p", "small", "bullets", "table", "box", "image", "two_images"]},
    "text": S, "sub": S, "items": LS, "headers": LS, "rows": {"type": "array", "items": LS}, "widths": {"type": "array", "items": N},
    "images": {"type": "array", "items": _obj({"title": S, "prompt": S})}, "height_mm": N,
})
PAGE_SCHEMA = _obj({"blocks": {"type": "array", "items": BLOCK}})


def analyze(texts: dict[str, str], drawings: list[Path]) -> dict:
    content = [_doc_block(texts)] + _images(drawings)
    content.append({"type": "text", "text": """위 공고문서(와 도면 그림이 있으면 그것)를 읽고 정성평가 제안서를 쓰는 데 필요한 정보를 뽑으세요.
- criteria: 정성평가(평가위원 평가) 항목만. 정량평가·가격평가는 빼세요. 묶음(group)·항목·배점·평가요소를 표 그대로.
- spec: 정성 제안서(기술제안서)의 용지·방향·쪽수 한도(표지·목차 제외 숫자), 글꼴·크기·여백, 익명 제출 여부, 요청서가 지정한 목차 순서. 없으면 빈 값·0.
- requirements: 제안서에 반드시 담으라고 한 내용과 과업 지침 중 디자인에 영향이 큰 것(20개 안팎).
- client_plan: 발주기관이 제시한 전시(또는 조형·조명) 구성안이 있으면 장마다.
- space: 도면·문서로 알 수 있는 공간 크기·출입구·기둥·층고 등. 모르면 0과 빈 값.
- parts: 이 사업의 파트(전시/조형물/조명 …) 모두."""})
    return _call(content, ANALYSIS_SCHEMA, effort="medium")


def _ctx(analysis: dict) -> str:
    return "<공고분석>\n" + json.dumps(analysis, ensure_ascii=False) + "\n</공고분석>"


def concepts(texts: dict[str, str], analysis: dict, note: str = "") -> dict:
    content = [_doc_block(texts), {"type": "text", "text": _ctx(analysis) + f"""
이 사업의 정성 제안서 콘셉트를 기획하세요.
1) problem: 요청서가 말하지 않은 '이 사업의 진짜 문제'를 한 문장으로 다시 정의(익숙함·관람객 경험·장소의 의미 등). problem_basis: 그 근거(요청서 문장·사업 조건).
2) candidates: 서로 다른 방향의 콘셉트 3개. 각각 이름·한 줄 슬로건·이야기(어떤 경험을 주는지)·핵심 장치 2~3개·발주처 구성안의 장(또는 공간·형태·장면)마다 적용 아이디어·강점·위험.
   - 어디에나 붙는 단어 조합(예: '놀이·예술·일상') 대신, 이 사업의 장소·주제·자료에서만 나오는 이야기 축.
   - 이야기 축 하나가 모든 공간 이름·연출을 꿰도록.
3) recommend: 추천안과 이유(섞을 수 있으면 어떻게).
{('담당자 메모: ' + note) if note else ''}"""}]
    return _call(content, CONCEPT_SCHEMA, effort="high")


def outline(texts: dict[str, str], analysis: dict, concept: dict) -> dict:
    limit = int(analysis.get("spec", {}).get("page_limit") or 15)
    content = [_doc_block(texts), {"type": "text", "text": _ctx(analysis) + "\n<선택한콘셉트>\n" + json.dumps(concept, ensure_ascii=False) + f"""
</선택한콘셉트>
정성 제안서 본문 쪽 구성안을 만드세요(표지·목차 제외 정확히 {limit}쪽 이하, 한도를 넘지 말 것).
- 요청서가 지정한 목차 순서가 있으면 그대로 따르고, 평가항목 배점에 비례해 쪽 수를 나누세요.
- 쪽마다: part(큰 장 이름, 예 'Ⅰ. 기획전 추진개요'), title, 그 쪽이 대응하는 평가항목(criteria), 담을 요점 4~7개(points), 넣을 시각물(visuals: 투시도·평면 동선도·표·공정표 등).
- 발주처 구성안의 장마다 세부연출 쪽이 있어야 하고, 사업관리(일정·조직·안전·유지관리) 쪽도 빠뜨리지 마세요."""}]
    return _call(content, OUTLINE_SCHEMA, effort="medium")


PAGE_RULES = """이 쪽의 본문을 블록 목록으로 쓰세요. A4 한 쪽 분량(본문 11pt 기준 약 900~1,300자 + 표·그림)을 넘지 마세요.
블록 종류:
- h2: 쪽 제목(첫 블록, text) / h3: 소제목(text) / lead: 핵심 문장(sub=작은 머리글, text=굵은 한 줄)
- p: 문단(text, **굵게** 표기 가능) / small: 작은 주석(text) / bullets: 글머리 목록(items)
- table: 표(headers, rows, widths=열 너비 비율 합 100) — 머리 없는 표는 headers 빈 목록, 첫 열이 이름표면 그대로
- box: 강조 상자(text)
- image: 투시도·조감도·목업 자리 1개(images=[{title, prompt}], height_mm 35~70). prompt는 이미지 생성용 영어 설명(구도·공간·조명·재료·분위기, 글자 없음).
- two_images: 이미지 2개 나란히(images 2개, height_mm)
쓰지 않는 칸은 빈 값(빈 글자, 빈 목록, 0)으로 두세요."""


def write_page(texts: dict[str, str], analysis: dict, concept: dict, pages: list[dict], page: dict) -> dict:
    content = [_doc_block(texts), {"type": "text", "text": _ctx(analysis) + "\n<선택한콘셉트>\n"
                                   + json.dumps(concept, ensure_ascii=False) + "\n</선택한콘셉트>\n<전체구성>\n"
                                   + json.dumps(pages, ensure_ascii=False) + "\n</전체구성>"},
               {"type": "text", "text": f"지금 쓸 쪽: {json.dumps(page, ensure_ascii=False)}\n\n{PAGE_RULES}"}]
    return _call(content, PAGE_SCHEMA, effort="medium", max_tokens=24000)


def write_all(texts, analysis, concept, pages, done: dict | None = None, workers: int | None = None, on_page=None) -> dict:
    """쪽마다 동시에 몇 개씩(API 4 · Claude Code 2, PROPOSAL_WORKERS). done = {쪽 번호: 결과}에 있는 쪽은 다시 안 씀. 실패한 쪽은 {'error': …}."""
    done = dict(done or {})
    todo = [p for p in pages if str(int(p["no"])) not in done or "error" in done[str(int(p["no"]))]]

    def one(p):
        try:
            return p, write_page(texts, analysis, concept, pages, p)
        except Exception as err:  # noqa: BLE001 — 한 쪽이 실패해도 나머지는 계속
            return p, {"error": str(err)[:300]}

    if not workers:
        workers = int(os.environ.get("PROPOSAL_WORKERS") or (2 if backend() == "claude-code" else 4))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for p, res in ex.map(one, todo):
            done[str(int(p["no"]))] = res
            if on_page:
                on_page(p, res)
    return done
