"""쪽 블록(JSON) → 인쇄용 HTML → PDF.

규격(용지·방향·글꼴·크기·여백)은 공고 분석의 spec을 따름 — 없으면 A4 세로·맑은 고딕 11pt·여백 20mm.
그림 자리(image)는 점선 상자에 제목과 이미지 설명(영어 프롬프트)을 적어 둠 — 디자이너 시안이나 이미지 생성으로 바꿀 자리.
PDF는 Playwright Chromium으로(서버 PC: py -m pip install playwright && py -m playwright install chromium).
"""

from __future__ import annotations

import html
import re
from pathlib import Path

PAPER = {"A4": (210, 297), "A3": (297, 420)}


def _esc(s) -> str:
    s = html.escape(str(s or ""))
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s).replace("\n", "<br>")


def _size(spec: dict) -> tuple[float, float]:
    paper = str(spec.get("paper") or "A4").upper()
    w, h = PAPER["A3"] if "A3" in paper else PAPER["A4"]
    return (h, w) if spec.get("orientation") == "가로" else (w, h)


def css(spec: dict) -> str:
    w, h = _size(spec)
    m = float(spec.get("margin_mm") or 20)
    body = float(spec.get("body_pt") or 11)
    title = float(spec.get("title_pt") or 15)
    font = "'Malgun Gothic','맑은 고딕','NanumBarunGothic','Noto Sans KR',sans-serif"
    if spec.get("font") and "맑은" not in spec["font"]:
        font = f"'{spec['font']}'," + font
    return f"""
@page {{ size: {w}mm {h}mm; margin: {m}mm; }}
* {{ box-sizing: border-box; }}
body {{ font-family: {font}; font-size: {body}pt; line-height: 1.5; color: #1c1917; margin: 0; }}
.page {{ page-break-after: always; position: relative; width: {w - 2 * m}mm; height: {h - 2 * m}mm; overflow: hidden; }}
.page:last-child {{ page-break-after: auto; }}
.hd {{ display:flex; justify-content:space-between; font-size: 8pt; color:#a8a29e; border-bottom: 1.5px solid #c2410c; padding-bottom: 1.5mm; margin-bottom: 4mm; }}
.ft {{ position:absolute; bottom:0; left:0; right:0; text-align:center; font-size:9pt; color:#57534e; }}
h1 {{ font-size: {title + 5}pt; margin: 0 0 3mm; }}
h2 {{ font-size: {title}pt; margin: 0 0 3mm; color:#7c2d12; }}
h3 {{ font-size: {max(body + 1, 12)}pt; margin: 3.5mm 0 1.5mm; color:#9a3412; }}
.lead {{ font-size: {body + 3}pt; font-weight: 800; margin: 0 0 3mm; line-height:1.35; }}
.lead small {{ display:block; font-size: {body}pt; font-weight:400; color:#57534e; margin-bottom: 1mm; }}
p {{ margin: 0 0 2mm; }} .small {{ font-size: {body - 1.5}pt; color:#44403c; }}
ul {{ margin: 0 0 2mm; padding-left: 5mm; }} li {{ margin-bottom: 0.6mm; }}
table {{ width:100%; border-collapse: collapse; font-size: {body - 1}pt; margin: 1mm 0 2.5mm; }}
th, td {{ border: 0.6px solid #a8a29e; padding: 1.3mm 1.8mm; vertical-align: top; line-height:1.4; }}
th {{ background: #fff1e6; color:#7c2d12; text-align:center; }}
td.k {{ font-weight:700; background:#fafaf9; }}
.box {{ background:#fafaf9; border-left: 3px solid #c2410c; padding: 2mm 3mm; margin: 1mm 0 3mm; }}
.img {{ border: 1.2px dashed #b45309; background:#fff7ed; padding: 3mm 4mm; color:#7c2d12; font-size: 8.5pt; margin: 1mm 0 3mm; overflow:hidden; }}
.img b {{ font-size: 10pt; display:block; margin-bottom: 1mm; }} .img i {{ color:#a16207; }}
.two {{ display:flex; gap: 4mm; }} .two > div {{ flex:1; }}
.cover {{ display:flex; flex-direction:column; justify-content:center; text-align:center; }}
.idbox {{ position:absolute; top:0; right:0; display:flex; }} .idbox div {{ width:20mm; height:20mm; border:1px solid #000; }}
"""


def _table(b: dict) -> str:
    heads, rows = b.get("headers") or [], b.get("rows") or []
    ncol = max([len(heads)] + [len(r) for r in rows] or [1])
    ws = [float(x) for x in (b.get("widths") or []) if x] or []
    cols = "".join(f'<col style="width:{w}%">' for w in ws) if len(ws) == ncol else ""
    out = [f"<table><colgroup>{cols}</colgroup>"]
    if heads:
        out.append("<tr>" + "".join(f"<th>{_esc(h)}</th>" for h in heads) + "</tr>")
    for r in rows:
        cells = list(r) + [""] * (ncol - len(r))
        out.append("<tr>" + "".join(f'<td{" class=k" if i == 0 and not heads else ""}>{_esc(c)}</td>' for i, c in enumerate(cells)) + "</tr>")
    return "".join(out) + "</table>"


def _img(im: dict, h: float) -> str:
    return (f'<div class="img" style="height:{h}mm"><b>[이미지] {_esc(im.get("title"))}</b>'
            f'<i>{_esc(im.get("prompt"))}</i></div>')


def blocks_html(blocks: list[dict]) -> str:
    out = []
    for b in blocks:
        t = b.get("type")
        if t == "h2":
            out.append(f"<h2>{_esc(b.get('text'))}</h2>")
        elif t == "h3":
            out.append(f"<h3>{_esc(b.get('text'))}</h3>")
        elif t == "lead":
            out.append(f'<div class="lead"><small>{_esc(b.get("sub"))}</small>{_esc(b.get("text"))}</div>')
        elif t == "p":
            out.append(f"<p>{_esc(b.get('text'))}</p>")
        elif t == "small":
            out.append(f'<p class="small">{_esc(b.get("text"))}</p>')
        elif t == "bullets":
            out.append("<ul>" + "".join(f"<li>{_esc(i)}</li>" for i in b.get("items") or []) + "</ul>")
        elif t == "table":
            out.append(_table(b))
        elif t == "box":
            out.append(f'<div class="box">{_esc(b.get("text"))}</div>')
        elif t in ("image", "two_images"):
            ims = (b.get("images") or [])[: 2 if t == "two_images" else 1]
            h = min(max(float(b.get("height_mm") or 45), 25), 90)
            if len(ims) == 2:
                out.append('<div class="two">' + "".join(f"<div>{_img(i, h)}</div>" for i in ims) + "</div>")
            elif ims:
                out.append(_img(ims[0], h))
    return "".join(out)


def document(analysis: dict, outline: dict, pages: dict, concept: dict | None = None) -> str:
    spec = analysis.get("spec") or {}
    proj = analysis.get("project") or {}
    title = proj.get("exhibit_title") or proj.get("name") or "제안서"
    plist = sorted(outline.get("pages") or [], key=lambda p: p.get("no", 0))
    parts = []
    idbox = '<div class="idbox"><div></div><div></div><div></div></div>' if spec.get("anonymous", True) else ""
    tagline = (concept or {}).get("tagline") or ""
    parts.append(f'<div class="page cover" data-name="표지">{idbox}<div style="font-size:13pt;color:#57534e">{_esc(proj.get("name"))}</div>'
                 f'<div style="font-size:28pt;font-weight:800;margin:6mm 0 2mm">{_esc(title)}</div>'
                 f'<div style="font-size:15pt;font-weight:700">정성평가 제안서</div>'
                 f'<div style="font-size:12pt;color:#c2410c;font-weight:700;margin-top:14mm">{_esc(tagline)}</div></div>')
    rows = "".join(f"<tr><td class=k>{_esc(p.get('part'))}</td><td>{_esc(p.get('title'))}</td><td style='text-align:center'>{int(p.get('no', 0))}</td></tr>" for p in plist)
    crit = analysis.get("criteria") or []
    crows = ""
    for c in crit:
        nos = [str(int(p["no"])) for p in plist if any(c.get("item", "")[:6] in x or x[:6] in c.get("item", "") for x in p.get("criteria") or [])]
        crows += f"<tr><td class=k>{_esc(c.get('group'))}</td><td>{_esc(c.get('item'))} ({c.get('points')})</td><td style='text-align:center'>{', '.join(nos)}</td></tr>"
    parts.append(f'<div class="page" data-name="목차"><h1>목 차</h1><table><tr><th style="width:24%">구분</th><th>내용</th><th style="width:9%">쪽</th></tr>{rows}</table>'
                 + (f'<h3>평가항목별 수록 쪽</h3><table><tr><th style="width:24%">묶음</th><th>평가항목 (배점)</th><th style="width:15%">쪽</th></tr>{crows}</table>' if crows else "")
                 + "</div>")
    for p in plist:
        no = int(p.get("no", 0))
        res = pages.get(str(no)) or {}
        body = blocks_html(res.get("blocks") or []) if "blocks" in res else f'<div class="box">이 쪽을 쓰지 못함: {_esc(res.get("error", "아직 안 씀"))}</div>'
        parts.append(f'<div class="page" data-name="{_esc(p.get("title"))}"><div class="hd"><span>{_esc(title)}</span><span>{_esc(p.get("part"))}</span></div>{body}<div class="ft">- {no} -</div></div>')
    return f'<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><title>{_esc(title)}</title><style>{css(spec)}</style></head><body>{"".join(parts)}</body></html>'


def _launch(pw):
    """Playwright 전용 Chromium → PROPOSAL_CHROME 경로 → 깔린 Edge·Chrome 순으로."""
    import glob
    import os

    tries = [{}]
    exe = os.environ.get("PROPOSAL_CHROME") or next(iter(sorted(glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome"))), "")
    if exe:
        tries.append({"executable_path": exe})
    tries += [{"channel": "msedge"}, {"channel": "chrome"}]
    last = None
    for kw in tries:
        try:
            return pw.chromium.launch(**kw)
        except Exception as err:  # noqa: BLE001
            last = err
    raise RuntimeError(f"PDF용 브라우저를 열지 못했습니다 — py -m playwright install chromium ({str(last).splitlines()[0][:120]})")


def to_pdf(html_path: Path, pdf_path: Path, figma_path: Path | None = None, spec: dict | None = None,
           title: str = "") -> list[int]:
    """PDF로 저장하고 내용이 쪽을 넘친 쪽 번호(본문 기준)를 돌려줌. Playwright가 없으면 ImportError.
    figma_path를 주면 같은 화면의 배치를 피그마 플러그인용 JSON으로도 씀."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = _launch(pw)
        page = browser.new_page()
        page.goto(Path(html_path).resolve().as_uri())
        page.wait_for_timeout(300)
        over = page.evaluate("""() => [...document.querySelectorAll('.page')].map((el,i)=>[i, el.scrollHeight-el.clientHeight]).filter(x=>x[1]>2).map(x=>x[0]-1)""")
        page.pdf(path=str(pdf_path), prefer_css_page_size=True, print_background=True)
        if figma_path is not None:
            from . import figma

            page.emulate_media(media="print")
            figma.write(page, spec or {}, figma_path, title)
        browser.close()
    return [n for n in over if n >= 1]
