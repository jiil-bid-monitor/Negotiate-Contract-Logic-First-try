"""⑤ 제안서 편집 — 앞 단계 결과로 표준 PPT 초안(제안서_초안.pptx).

회사 표준 템플릿이 있으면 그 파일 위에 쪽을 더함: 환경변수 PROPOSAL_TEMPLATE 또는 config/proposal_template.pptx
(회사 디자인 자료라 저장소엔 올리지 않음 — 없으면 python-pptx 기본 16:9). 쪽 구성:
표지 · 사업 개요 · 과업 범위 · 평가 항목 · 요구조건(분야별, 쪽당 12줄) · 콘셉트 · 공간 구성.
값이 없는 쪽은 '없습니다' 한 줄 — 설명 문장은 넣지 않음. 최종 디자인 검수는 디자이너."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from .. import hub
from ..model import Workspace

ROOT = Path(__file__).resolve().parents[2]
ROWS_PER_SLIDE = 12


def template_path() -> Path | None:
    p = os.environ.get("PROPOSAL_TEMPLATE") or str(ROOT / "config" / "proposal_template.pptx")
    return Path(p) if Path(p).is_file() else None


class Deck:
    def __init__(self, template: Path | None):
        from pptx import Presentation
        from pptx.util import Inches

        self.prs = Presentation(str(template)) if template else Presentation()
        if not template:
            self.prs.slide_width, self.prs.slide_height = Inches(13.333), Inches(7.5)
        self.layouts = list(self.prs.slide_layouts)
        self.plain = template is None

    def _layout(self, want_body: bool):
        """제목만 있는 배치(표·목록을 직접 그림) — 템플릿마다 순서가 달라 자리표시 모양으로 고름."""
        for lay in self.layouts:
            kinds = [ph.placeholder_format.type for ph in lay.placeholders]
            names = {str(k) for k in kinds}
            has_title = any("TITLE" in n and "SUB" not in n and "CENTER" not in n for n in names)
            has_body = any("BODY" in n or "OBJECT" in n for n in names)
            if has_title and has_body == want_body:
                return lay
        return self.layouts[min(5, len(self.layouts) - 1)]

    def title_slide(self, title: str, sub: str) -> None:
        s = self.prs.slides.add_slide(self.layouts[0])
        if s.shapes.title is not None:
            s.shapes.title.text = title or "제안서"
        for ph in s.placeholders:
            if ph.placeholder_format.idx == 1:
                ph.text = sub

    def _slide(self, title: str):
        from pptx.util import Inches

        s = self.prs.slides.add_slide(self._layout(False))
        if s.shapes.title is not None:
            s.shapes.title.text = title
            if self.plain:  # 기본 틀(4:3 배치)을 16:9로 넓혀 쓰므로 제목 칸도 쪽 너비에 맞춤
                t = s.shapes.title
                t.left, t.top, t.width, t.height = Inches(0.6), Inches(0.35), self.prs.slide_width - Inches(1.2), Inches(0.9)
        return s

    def _box(self):
        from pptx.util import Inches

        w, h = self.prs.slide_width, self.prs.slide_height
        return Inches(0.6), Inches(1.5), w - Inches(1.2), h - Inches(2.1)

    def bullets(self, title: str, lines: list[str]) -> None:
        from pptx.util import Pt

        s = self._slide(title)
        x, y, w, h = self._box()
        tf = s.shapes.add_textbox(x, y, w, h).text_frame
        tf.word_wrap = True
        for i, ln in enumerate(lines or ["없습니다"]):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.text = ("• " + ln) if lines else ln
            p.font.size = Pt(16 if len(lines) <= 10 else 13)

    def table(self, title: str, head: list[str], rows: list[list[str]], widths: list[float] | None = None) -> None:
        from pptx.util import Pt

        if not rows:
            self.bullets(title, [])
            return
        for k in range(0, len(rows), ROWS_PER_SLIDE):
            part = rows[k:k + ROWS_PER_SLIDE]
            name = title if len(rows) <= ROWS_PER_SLIDE else f"{title} ({k // ROWS_PER_SLIDE + 1}/{-(-len(rows) // ROWS_PER_SLIDE)})"
            s = self._slide(name)
            x, y, w, h = self._box()
            tbl = s.shapes.add_table(len(part) + 1, len(head), x, y, w, min(h, (len(part) + 1) * 457200)).table
            if widths:
                total = sum(widths)
                for i, wd in enumerate(widths):
                    tbl.columns[i].width = int(w * wd / total)
            for c, v in enumerate(head):
                tbl.cell(0, c).text = v
            for r, row in enumerate(part, 1):
                for c, v in enumerate(row):
                    tbl.cell(r, c).text = str(v)
            for r in range(len(part) + 1):
                for c in range(len(head)):
                    for p in tbl.cell(r, c).text_frame.paragraphs:
                        p.font.size = Pt(12 if r else 13)

    def save(self, path: Path) -> None:
        self.prs.save(str(path))


def run(ws: Workspace, prev: dict) -> dict:
    r1 = prev.get("research") or {}
    r2 = prev.get("analysis") or {}
    r3 = prev.get("concept") or {}
    r4 = prev.get("space") or {}
    facts = r1.get("facts") or {}
    val = lambda k: (facts.get(k) or {}).get("value", "")  # noqa: E731
    tpl = template_path()
    d = Deck(tpl)
    d.title_slide(val("사업명") or ws.meta.get("title", ""), f"{val('발주기관')}\n{date.today():%Y. %m.}")
    d.table("사업 개요", ["항목", "내용"], [[k, v["value"]] for k, v in facts.items() if v.get("value")], [1, 4])
    d.bullets("과업 범위", r1.get("scope") or [])
    d.table("평가 항목", ["항목", "배점"], [[e["item"], e["points"]] for e in r1.get("evaluation") or []], [4, 1])
    d.table("요구조건", ["분야", "요구 내용"], [[c["group"], c["text"]] for c in r2.get("checklist") or []], [1, 6])
    kw = [k["word"] for k in r3.get("seed_keywords") or []]
    d.bullets("콘셉트", [c.get("title", "") for c in r3.get("concepts") or []] or ([" · ".join(kw)] if kw else []))
    d.table("공간 구성", ["공간", "면적", "요소"], [[z["zone"], z["area"], ", ".join(z.get("elements") or [])]
                                               for z in r4.get("zones") or []], [3, 1, 4])
    out = ws.root / "제안서_초안.pptx"
    d.save(out)
    return {"status": "완료", "file": out.name, "slides": len(d.prs.slides), "template": tpl.name if tpl else ""}


hub.register("deck", hub.RULE, run)
