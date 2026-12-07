"""제안서 HTML의 배치(글·상자·선)를 피그마 플러그인이 읽는 JSON으로.

브라우저가 이미 배치한 쪽을 그대로 읽어 글 상자(위치·폭·글자 크기·굵기·색)와 상자(바탕·테두리·점선)로 적음 —
플러그인(`proposal/figma_plugin`)이 쪽마다 프레임을 만들고 글은 고칠 수 있는 텍스트 레이어로 넣음.
단위는 CSS px(96dpi) = 피그마 단위.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from . import render

PLUGIN_DIR = Path(__file__).resolve().parent / "figma_plugin"
MM = 96 / 25.4

LAYOUT_JS = r"""() => {
 const px = v => parseFloat(v) || 0;
 const col = c => { const m = /rgba?\(([^)]+)\)/.exec(c || ''); if (!m) return null;
   const a = m[1].split(',').map(s => parseFloat(s)); if (a.length > 3 && a[3] === 0) return null;
   return {r: a[0] / 255, g: a[1] / 255, b: a[2] / 255, a: a.length > 3 ? a[3] : 1}; };
 const isBlock = el => !/^inline/.test(getComputedStyle(el).display) || el.tagName === 'TD' || el.tagName === 'TH';
 const blockOf = n => { let e = n.parentElement; while (e && !isBlock(e)) e = e.parentElement; return e; };
 return [...document.querySelectorAll('.page')].map(pg => {
  const P = pg.getBoundingClientRect();
  const rel = r => ({x: r.left - P.left, y: r.top - P.top, w: r.width, h: r.height});
  const rects = [], texts = [];
  for (const el of [pg, ...pg.querySelectorAll('*')]) {
   const cs = getComputedStyle(el);
   if (cs.display === 'none' || cs.visibility === 'hidden') continue;
   const r = el.getBoundingClientRect();
   if (r.width < 0.5 || r.height < 0.5 || r.top - P.top > P.height) continue;
   const bg = col(cs.backgroundColor);
   const sides = ['Top', 'Right', 'Bottom', 'Left'].map(s => {
     const w = px(cs['border' + s + 'Width']), c = col(cs['border' + s + 'Color']), st = cs['border' + s + 'Style'];
     return (w > 0 && c && st !== 'none' && st !== 'hidden') ? {w, c, dashed: st === 'dashed' || st === 'dotted'} : null; });
   if (bg || sides.some(Boolean)) rects.push({...rel(r), fill: bg, borders: sides});
  }
  const groups = new Map();
  const tw = document.createTreeWalker(pg, NodeFilter.SHOW_TEXT);
  for (let n = tw.nextNode(); n; n = tw.nextNode()) {
   if (!n.nodeValue.trim()) continue;
   const b = blockOf(n); if (!b || !pg.contains(b)) continue;
   if (!groups.has(b)) groups.set(b, []);
  }
  for (const [b] of groups) {
   const cs = getComputedStyle(b);
   let s = '', runs = [], top = Infinity, bottom = -Infinity;
   const walk = node => {
    for (const c of node.childNodes) {
     if (c.nodeType === 3) {
      let t = c.nodeValue.replace(/\s+/g, ' ');
      if (s === '' || s.endsWith('\n')) t = t.replace(/^ /, '');
      if (!t) continue;
      const ps = getComputedStyle(c.parentElement), rg = document.createRange();
      rg.selectNodeContents(c);
      for (const rr of rg.getClientRects()) { top = Math.min(top, rr.top); bottom = Math.max(bottom, rr.bottom); }
      runs.push({start: s.length, end: s.length + t.length, size: px(ps.fontSize), bold: parseInt(ps.fontWeight) >= 600,
                 italic: ps.fontStyle === 'italic', color: col(ps.color)});
      s += t;
     } else if (c.nodeType === 1) {
      if (c.tagName === 'BR') { s = s.replace(/ $/, '') + '\n'; continue; }
      if (isBlock(c)) continue;
      walk(c);
     }
    }
   };
   walk(b);
   s = s.replace(/ +$/, '');
   if (!s.trim() || top === Infinity) continue;
   let pre = '';
   if (b.tagName === 'LI') { pre = '• '; runs = runs.map(r => ({...r, start: r.start + 2, end: r.end + 2})); runs.unshift({...runs[0], start: 0, end: 2}); }
   const r = b.getBoundingClientRect();
   const left = r.left + px(cs.paddingLeft) + px(cs.borderLeftWidth) - (pre ? 12 : 0);
   const width = r.width - px(cs.paddingLeft) - px(cs.paddingRight) - px(cs.borderLeftWidth) - px(cs.borderRightWidth) + (pre ? 12 : 0);
   const lh = cs.lineHeight === 'normal' ? px(cs.fontSize) * 1.3 : px(cs.lineHeight);
   const text = pre + s;
   runs = runs.map(r => ({...r, end: Math.min(r.end, text.length)})).filter(r => r.end > r.start);
   texts.push({x: left - P.left, y: top - P.top, w: Math.max(width, 4), h: bottom - top, text, runs,
               align: cs.textAlign, lineHeight: lh, single: !text.includes('\n') && bottom - top < lh * 1.5});
  }
  return {name: pg.dataset.name || '', w: P.width, h: P.height, rects, texts};
 });
}"""


def collect(page, spec: dict) -> dict:
    """열린 제안서 HTML(Playwright page)에서 피그마용 배치를 읽음."""
    w, h = render._size(spec)
    m = float(spec.get("margin_mm") or 20) * MM
    pages = page.evaluate(LAYOUT_JS)
    out = []
    for i, p in enumerate(pages, 1):
        shift = lambda o: {**o, "x": round(o["x"] + m, 2), "y": round(o["y"] + m, 2)}  # noqa: E731
        out.append({"name": f"{i:02d} {p['name']}".strip(), "w": round(w * MM, 2), "h": round(h * MM, 2),
                    "rects": [shift(r) for r in p["rects"]], "texts": [shift(t) for t in p["texts"]]})
    return {"version": 1, "font": spec.get("font") or "", "pages": out}


def write(page, spec: dict, path: Path, title: str) -> None:
    data = collect(page, spec)
    data["title"] = title
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def plugin_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(PLUGIN_DIR.glob("*")):
            if f.is_file():
                z.write(f, f"지일 제안서 가져오기/{f.name}")
    return buf.getvalue()
