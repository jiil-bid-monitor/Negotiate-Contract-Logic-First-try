"""제안서를 피그마 파일로 바로 — 서버 PC Claude Code(`claude -p`)가 피그마 연결(MCP `use_figma`)로 그림.

피그마 REST API는 레이어를 못 만들어서, 피그마 연결이 있는 Claude Code가 우리가 만든 스크립트를 그대로 실행함:
`figma.collect`가 뽑은 배치(제안서_피그마.json)를 줄인 자료 + 그리는 코드(BUILDER)를 쪽마다 스크립트로 →
Claude가 새 피그마 파일을 만들고 스크립트를 차례로 `use_figma`에 넣음 → 스크립트가 돌려준 개수(상자·글·글자 수)를
기대값과 맞춰 봄(옮겨 적다 틀린 쪽을 잡음).

서버 PC 준비: Claude Code에 피그마 연결 — claude.ai 계정의 Figma 커넥터(로그인한 계정에 있으면 그대로) 또는
`claude mcp add --transport http --scope user figma https://mcp.figma.com/mcp` 뒤 `claude` → `/mcp` → figma 인증.
`.env` PROPOSAL_FIGMA_PLAN(피그마 팀 키 'team::…', 없으면 연결된 계정의 첫 팀), PROPOSAL_FIGMA_MODEL(기본 Sonnet).
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

from . import ai

MODEL = os.environ.get("PROPOSAL_FIGMA_MODEL", "claude-sonnet-5-5")
TIMEOUT = int(os.environ.get("PROPOSAL_FIGMA_TIMEOUT", "3600"))
CHUNK = 28000  # 스크립트 한 개 글자 수(use_figma 한도 50,000자 안)
GAP = 80
TOOLS = os.environ.get("PROPOSAL_FIGMA_TOOLS", "mcp__figma,mcp__plugin_figma_figma,mcp__claude_ai_Figma,mcp__claude_ai_figma")

BUILDER = r"""const FAM=['Malgun Gothic','맑은 고딕','Pretendard','Noto Sans KR','Nanum Gothic','NanumGothic'];
const RG=['Regular','Normal','Medium','Book'],BD=['Bold','SemiBold','Semi Bold','ExtraBold','Extra Bold','Black'];
const fm=new Map();for(const f of await figma.listAvailableFontsAsync()){if(!fm.has(f.fontName.family))fm.set(f.fontName.family,new Set());fm.get(f.fontName.family).add(f.fontName.style);}
const fam=[D.f,...FAM].filter(Boolean).find(x=>fm.has(x))||'Inter',st=fm.get(fam)||new Set(['Regular','Bold']);
const reg={family:fam,style:RG.find(s=>st.has(s))||[...st][0]},bold={family:fam,style:BD.find(s=>st.has(s))||reg.style};
await figma.loadFontAsync(reg);await figma.loadFontAsync(bold);
const hx=s=>({type:'SOLID',color:{r:parseInt(s.slice(0,2),16)/255,g:parseInt(s.slice(2,4),16)/255,b:parseInt(s.slice(4,6),16)/255},opacity:s.length>6?parseInt(s.slice(6,8),16)/255:1});
if(D.t&&D.i===0)figma.currentPage.name=D.t;
let fr=figma.currentPage.children.find(n=>n.type==='FRAME'&&n.name===D.n);
if(!fr){fr=figma.createFrame();figma.currentPage.appendChild(fr);fr.name=D.n;fr.resize(D.w,D.h);fr.x=D.x;fr.y=0;fr.clipsContent=true;fr.fills=[{type:'SOLID',color:{r:1,g:1,b:1}}];}
const sz=(n,w,h)=>n.resize(Math.max(w,0.01),Math.max(h,0.01));
const eq=(a,b)=>a&&b&&a[0]===b[0]&&a[1]===b[1]&&a[2]===b[2];
for(const [x,y,w,h,fill,b] of D.R){const B=b||[0,0,0,0],all=B.every(s=>s&&eq(s,B[0]));
 if(fill||all){const n=figma.createRectangle();n.name=all&&B[0][2]?'이미지 자리':'상자';fr.appendChild(n);n.x=x;n.y=y;sz(n,w,h);n.fills=fill?[hx(fill)]:[];
  if(all){n.strokes=[hx(B[0][1])];n.strokeWeight=B[0][0];n.strokeAlign='INSIDE';if(B[0][2])n.dashPattern=[4,3];}}
 if(all)continue;
 B.forEach((s,i)=>{if(!s)return;const r=[[x,y,w,s[0]],[x+w-s[0],y,s[0],h],[x,y+h-s[0],w,s[0]],[x,y,s[0],h]][i];
  const n=figma.createRectangle();n.name='선';fr.appendChild(n);n.x=r[0];n.y=r[1];sz(n,r[2],r[3]);n.fills=[hx(s[1])];});}
let ch=0;
for(const [x,y,w,h,s,lh,al,one,runs] of D.T){const n=figma.createText();fr.appendChild(n);n.fontName=reg;n.characters=s;ch+=s.length;
 n.lineHeight={unit:'PIXELS',value:lh};
 for(const [a,e,fs,bo,c] of runs){if(e<=a)continue;n.setRangeFontName(a,e,bo?bold:reg);n.setRangeFontSize(a,e,Math.max(fs,1));if(c)n.setRangeFills(a,e,[hx(c)]);}
 const A=al==='c'?'CENTER':al==='r'?'RIGHT':'LEFT';n.textAlignHorizontal=A;
 if(one){n.textAutoResize='WIDTH_AND_HEIGHT';n.x=x+(A==='CENTER'?(w-n.width)/2:A==='RIGHT'?w-n.width:0);n.y=y;}
 else{n.textAutoResize='HEIGHT';n.resize(Math.max(w+2,4),Math.max(h,1));n.x=x;n.y=y;}
 n.name=s.replace(/\s+/g,' ').slice(0,30);}
return {key:D.k,rects:D.R.length,texts:D.T.length,chars:ch,frame:fr.id};"""


def _hex(c: dict | None) -> str | None:
    if not c:
        return None
    s = "".join(f"{round(max(0, min(1, c[k])) * 255):02x}" for k in ("r", "g", "b"))
    a = c.get("a", 1)
    return s if a is None or a >= 0.999 else s + f"{round(a * 255):02x}"


def _r(v: float) -> float:
    return round(float(v), 1)


def _rect(r: dict) -> list:
    b = [[_r(s["w"]), _hex(s["c"]), 1 if s["dashed"] else 0] if s else 0 for s in (r.get("borders") or [None] * 4)]
    return [_r(r["x"]), _r(r["y"]), _r(r["w"]), _r(r["h"]), _hex(r.get("fill")), b if any(b) else 0]


def _text(t: dict) -> list:
    al = {"center": "c", "right": "r", "end": "r"}.get(t.get("align"), "l")
    runs = [[r["start"], r["end"], _r(r["size"]), 1 if r.get("bold") else 0, _hex(r.get("color"))] for r in t["runs"]]
    return [_r(t["x"]), _r(t["y"]), _r(t["w"]), _r(t["h"]), t["text"], _r(t["lineHeight"]), al, 1 if t.get("single") else 0, runs]


def scripts(layout: dict) -> list[dict]:
    """쪽마다(길면 쪽을 나눠) use_figma 스크립트와 기대값."""
    out = []
    x = 0.0
    for i, p in enumerate(layout.get("pages") or []):
        rects = [_rect(r) for r in p["rects"]]
        texts = [_text(t) for t in p["texts"]]
        groups, cur, size = [], [], 0
        for t in texts:
            n = len(json.dumps(t, ensure_ascii=False))
            if cur and size + n > CHUNK:
                groups.append(cur)
                cur, size = [], 0
            cur.append(t)
            size += n
        groups.append(cur)
        for j, g in enumerate(groups):
            key = f"{i + 1:02d}" + (f"-{j + 1}" if len(groups) > 1 else "")
            d = {"k": key, "i": i, "n": p["name"], "w": _r(p["w"]), "h": _r(p["h"]), "x": _r(x),
                 "f": layout.get("font") or "", "t": layout.get("title") or "", "R": rects if j == 0 else [], "T": g}
            code = "const D=" + json.dumps(d, ensure_ascii=False, separators=(",", ":")) + ";\n" + BUILDER
            out.append({"key": key, "code": code,
                        "expect": {"rects": len(d["R"]), "texts": len(g), "chars": sum(len(t[4]) for t in g)}})
        x += p["w"] + GAP
    return out


SCHEMA = {"type": "object", "additionalProperties": False, "required": ["file_url", "error", "results"],
          "properties": {
              "file_url": {"type": "string"}, "error": {"type": "string"},
              "results": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False,
                  "required": ["key", "rects", "texts", "chars", "error"],
                  "properties": {"key": {"type": "string"}, "rects": {"type": "integer"}, "texts": {"type": "integer"},
                                 "chars": {"type": "integer"}, "error": {"type": "string"}}}}}}

SYSTEM = ("너는 피그마 파일에 미리 만든 스크립트를 실행만 하는 작업자다. 피그마 연결 도구(whoami·create_new_file·create_session·"
          "use_figma)와 Read 도구만 쓴다. 스크립트 내용은 한 글자도 바꾸거나 줄이거나 고치지 않고 그대로 use_figma의 code로 넣는다. "
          "디자인을 판단하거나 다른 노드를 만들거나 고치지 않는다.")


def prompt(n: int, title: str, plan: str, folder: Path) -> str:
    plan_line = (f"planKey는 '{plan}'를 쓴다." if plan else
                 "planKey는 whoami로 연결된 계정의 첫 팀(plans[0].key)을 쓴다.")
    return f"""피그마에 제안서를 만든다. 순서대로 한다.
1. create_new_file — fileName '{title}', editorType 'design'. {plan_line}
2. create_session — 1에서 받은 파일 키, description '정성제안서 쪽 배치를 미리 만든 스크립트로 그림'. 받은 sessionId를 아래 모든 use_figma에 넣는다.
3. 폴더 {folder} 의 script_001.js ~ script_{n:03d}.js ({n}개)를 번호 순서대로 하나씩: Read로 열고, 파일 내용 전체를 그대로 use_figma의 code로 실행한다(description은 '제안서 쪽 그리기 + 파일 이름'). 결과로 돌아온 key·rects·texts·chars를 그대로 적는다.
   오류가 나면 같은 스크립트를 한 번만 다시 실행하고, 그래도 오류면 그 오류 문장을 error에 적고 다음으로 넘어간다(성공이면 error는 빈 글).
4. 끝나면 file_url(1에서 받은 파일 주소)과 results(스크립트마다 한 줄)를 답한다.
피그마 연결 도구가 아예 없거나 1이 실패하면 아무것도 하지 말고 error에 그 이유를 적고 file_url은 빈 글, results는 빈 목록으로 답한다."""


def push(layout: dict, title: str) -> dict:
    """피그마 파일을 새로 만들고 쪽을 그림 → {"url", "pages", "bad": [쪽 key 목록]}."""
    exe = ai.claude_bin()
    if not exe:
        raise ai.AIError("서버 PC에 Claude Code가 없습니다 — 설치 후 claude 로그인")
    items = scripts(layout)
    if not items:
        raise ai.AIError("그릴 쪽이 없습니다")
    with tempfile.TemporaryDirectory(prefix="proposal_figma_") as tmp:
        folder = Path(tmp)
        for n, it in enumerate(items, 1):
            (folder / f"script_{n:03d}.js").write_text(it["code"], encoding="utf-8")
        sys_file = folder / "system.txt"
        sys_file.write_text(SYSTEM, encoding="utf-8")
        cmd = [exe, "-p", "--output-format", "json", "--json-schema", json.dumps(SCHEMA, ensure_ascii=False),
               "--system-prompt-file", str(sys_file), "--tools", "Read", "--allowedTools", "Read," + TOOLS,
               "--no-session-persistence", "--model", MODEL, "--effort", "low"]
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
        try:
            proc = subprocess.run(cmd, input=prompt(len(items), title, os.environ.get("PROPOSAL_FIGMA_PLAN", "").strip(), folder).encode("utf-8"),
                                  cwd=tmp, env=env, capture_output=True, timeout=TIMEOUT)
        except subprocess.TimeoutExpired as err:
            raise ai.AIError(f"Claude Code가 {TIMEOUT // 60}분 안에 끝내지 못했습니다") from err
        except OSError as err:
            raise ai.AIError(f"Claude Code를 실행하지 못했습니다: {err}") from err
    data = ai.parse_cli(proc)
    return check(items, data)


def check(items: list[dict], data: dict) -> dict:
    """Claude가 적은 실행 결과를 기대값과 맞춰 봄."""
    url = (data.get("file_url") or "").strip()
    if not url.startswith("https://www.figma.com/"):
        raise ai.AIError("피그마 파일을 만들지 못했습니다" + (f": {data.get('error')}" if data.get("error") else ""))
    got = {r.get("key"): r for r in data.get("results") or []}
    bad = []
    for it in items:
        r = got.get(it["key"])
        e = it["expect"]
        if not r or r.get("error") or any(r.get(k) != e[k] for k in ("rects", "texts", "chars")):
            bad.append(it["key"])
    return {"url": url, "pages": len(items), "bad": bad}
