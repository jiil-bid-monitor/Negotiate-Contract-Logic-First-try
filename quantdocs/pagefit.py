"""통합서식 쪽 맞춤 — 조금 넘쳐 쪽 하나가 낭비되는 서식만 손본다(2026-11-06 사용자 요청).

서식마다 새 쪽에서 시작하는 모양은 그대로 둔다. 다만 필암서원처럼
- 서식 끝 1~2줄('…접수하였음을 확인합니다.', '장성군수 귀하')만 다음 쪽으로 넘어가 거의 빈 쪽이 생기거나(넘침)
- 제목만 한 쪽에 남고 쪽에서 안 나뉘는 표가 통째로 다음 쪽으로 넘어가면(제목만 남음)
그 서식만 아래 순서로 한 단계씩 손보고 다시 가늠한다.
  - 제목만 남을 때: 표는 그대로 두고 쪽에서 나뉘게 — 제목 아래에서 표가 시작해 넘치는 부분만 다음 쪽으로 이어지고,
    다음 서식은 원래대로 새 쪽에서(사용자 결정). 나눌 수 없는 표(표지·4cm 미만)면 아래 순서로.
  - 끝 1~2줄 넘침: ① 잇단 빈 문단(묶음마다 하나는 남김) ② 표에서 글보다 칸이 큰 줄(여유) ③ 남은 빈 문단 — 모두 넘친 만큼만
    (12/23 사용자 — 빈 줄을 다 빼 '남원시장 귀하'가 위로 올라옴). 끝까지 안 맞으면 뺀 빈 줄은 되돌림.
쪽 가늠은 한글 없이 python-hwpx(`hwpx.layout.pages.estimate_pages`)로 — 필암서원 통합서식을 가늠하면 실제 한글 화면과 같은
자리(2쪽 한 줄·3쪽 제목만)에서 쪽이 넘어간다. 라이브러리가 없거나 가늠을 못 하는 문서면 아무것도 바꾸지 않는다.
종이·쪽 기준 위치에 고정된 그림(봉투 예시 날인 원·조직도 선)이 있는 서식은 글을 옮기면 그림과 어긋나서 손대지 않는다.
"""

from __future__ import annotations

import io
import logging
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .fill import _ROWSPAN, _Chars, _para_need, _row_info, _spans
from .forms_cut import _blank_para, _text, _top_paragraphs

log = logging.getLogger(__name__)

MM = 7200 / 25.4
SMALL = round(30 * MM)    # 이 높이 이하만 쓴 쪽 = 1~2줄(제목) — 낭비로 봄
LINE = round(6 * MM)      # 글 한 줄 높이 어림(간격 포함)
MARGIN = round(1.5 * MM)  # 줄일 때 더 줄여 두는 여유(어림 오차)
MAX_ROUNDS = 20
SPLIT_MIN_HEIGHT = 11339  # 4cm — 이보다 낮은 표는 나누지 않음

_SEC = re.compile(r"Contents/section\d+\.xml")
_PB1 = re.compile(r'^(<(?:[\w.-]+:)?p\b[^>]*?\bpageBreak=")1(")')
_LINESEGS = re.compile(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", re.S)
_FIXED_OBJ = re.compile(r'<(?:[\w.-]+:)?pos\b[^>]*\btreatAsChar="0"[^>]*\bvertRelTo="(?:PAPER|PAGE)"')
_COVER = re.compile(r'<(?:[\w.-]+:)?tbl\b[^>]*\bcolCnt="1"')


@dataclass
class _Form:
    paras: list[str]
    fixed: bool
    level: int = 0
    done: list[str] = field(default_factory=list)
    undo: tuple[list[str], int] | None = None  # (빈 줄을 빼기 전 문단, 그때까지의 알림 수) — 끝까지 안 맞으면 되돌림
    cell_blanks: int = 0

    @property
    def name(self) -> str:
        for p in self.paras[:3]:
            t = re.sub(r"\s+", " ", _text(p)).strip()
            if t:
                return t[:20]
        return "서식"


@dataclass
class _Section:
    name: str
    prefix: str
    suffix: str
    forms: list[_Form]
    body: int

    def xml(self, strip: bool = False) -> str:
        paras = [p for f in self.forms for p in f.paras]
        out = self.prefix + "".join(paras) + self.suffix
        return _LINESEGS.sub("", out) if strip else out


def _body_height(xml: str) -> int:
    page = re.search(r'<(?:[\w.-]+:)?pagePr\b[^>]*\bheight="(\d+)"', xml)
    margin = re.search(r"<(?:[\w.-]+:)?margin\b([^>]*)>", xml)
    if not page or not margin:
        return round(257 * MM)
    v = {k: int(x) for k, x in re.findall(r'\b(\w+)="(\d+)"', margin.group(1))}
    return int(page.group(1)) - v.get("top", 0) - v.get("bottom", 0) - v.get("header", 0) - v.get("footer", 0)


def _load(name: str, xml: str) -> _Section:
    paras = _top_paragraphs(xml)
    groups: list[list[str]] = []
    for pa in paras:
        seg = xml[pa.start:pa.end]
        if not groups or _PB1.match(seg):
            groups.append([])
        groups[-1].append(seg)
    forms = [_Form(g, any(_FIXED_OBJ.search(s) for s in g)) for g in groups]
    return _Section(name, xml[:paras[0].start], xml[paras[-1].end:], forms, _body_height(xml))


def _top_table(seg: str) -> str | None:
    spans = _spans(seg, "tbl")
    return seg[spans[0][0]:spans[0][1]] if spans else None


def _is_split(tbl: str) -> bool:
    head = tbl[:tbl.find(">")]
    return 'pageBreak="TABLE"' in head and bool(re.search(r'<(?:[\w.-]+:)?pos\b[^>]*\btreatAsChar="0"', tbl[:3000]))


def _table_height(tbl: str, chars: _Chars) -> int:
    rows = _row_info(tbl, chars)
    if rows:
        return sum(max(h, n) for h, n in rows)
    sz = re.search(r'<(?:[\w.-]+:)?sz\b[^>]*\bheight="(\d+)"', tbl)
    return int(sz.group(1)) if sz else 0


def _usage(form: _Form, lines: list, chars: _Chars, body: int) -> dict[int, int]:
    """쪽 → 그 쪽에서 이 서식이 쓴 높이(가장 아래 줄의 바닥)."""
    used: dict[int, int] = {}
    for seg, ls in zip(form.paras, lines):
        tbl = _top_table(seg)
        for k, ln in enumerate(ls):
            if k == 0 and tbl is not None:
                bottom = body if _is_split(tbl) else ln.vertpos + _table_height(tbl, chars)
            else:
                bottom = ln.vertpos + LINE
            used[ln.page] = max(used.get(ln.page, 0), min(bottom, body))
    return used


def _problem(form: _Form, lines: list, chars: _Chars, body: int) -> tuple[str, int, int] | None:
    """('넘침', 마지막 쪽에 쓴 높이, 쪽) 또는 ('제목만', 첫 쪽에 쓴 높이, 다음 쪽) — 서식이 두 쪽 이상인데 한쪽 끝 쪽이 1~2줄뿐일 때."""
    used = _usage(form, lines, chars, body)
    pages = sorted(used)
    if len(pages) < 2:
        return None
    if used[pages[0]] <= SMALL:  # 제목만 남은 쪽을 먼저 — 표가 올라오면 끝 넘침도 같이 풀리는 일이 많음(필암 서식 16)
        return "제목만", used[pages[0]], pages[1]
    # 제목 + 작은 표(접수번호 칸)만 첫 쪽에 남고 큰 표가 통째로 다음 쪽(11/20 사용자 '1페이지 여백이 너무 많아' — 장성 서식 1, 첫 쪽 42mm)
    # — 첫 쪽을 본문 4분의 1 안만 썼고 다음 쪽 첫 문단이 나뉘지 않는 표면, 표 칸 여유를 먼저 줄여 보고 안 되면 나눔
    first_next = next((seg for seg, ls in zip(form.paras, lines) if ls and ls[0].page == pages[1]), None)
    tb = _top_table(first_next) if first_next else None
    if used[pages[0]] <= body // 4 and tb is not None and not _is_split(tb):
        return "앞쪽 빔", used[pages[0]], pages[1]
    if used[pages[-1]] <= SMALL:
        return "넘침", used[pages[-1]], pages[-1]
    return None


def _shrink(tables: list[str], amount: int, chars: _Chars) -> tuple[list[str], int] | None:
    """표들에서 칸이 글보다 큰 줄을 여유가 큰 줄부터 모두 합쳐 amount만큼 줄임. 여유가 모자라면 None(줄여도 쪽이 안 맞음)."""
    free = []
    for ti, tbl in enumerate(tables):
        info = _row_info(tbl, chars)
        if not info:
            continue
        rows = _spans(tbl, "tr")
        free += [(h - n - MARGIN, ti, i) for i, (h, n) in enumerate(info)
                 if h - n - MARGIN > 0 and not _ROWSPAN.search(tbl[rows[i][0]:rows[i][1]])]
    free.sort(reverse=True)
    if sum(r for r, _, _ in free) < amount:
        return None
    cuts: dict[tuple[int, int], int] = {}
    left = amount
    for room, ti, i in free:
        if left <= 0:
            break
        cuts[(ti, i)] = min(room, left)
        left -= cuts[(ti, i)]
    out = list(tables)
    for ti in {ti for ti, _ in cuts}:
        tbl = out[ti]
        rows = _spans(tbl, "tr")
        mine = {i: c for (t2, i), c in cuts.items() if t2 == ti}
        for i in sorted(mine, reverse=True):
            ts, te = rows[i]
            tr = re.sub(r'(cellSz\b[^>]*height=")(\d+)"', lambda m: f'{m.group(1)}{int(m.group(2)) - mine[i]}"', tbl[ts:te])
            tbl = tbl[:ts] + tr + tbl[te:]
        total = sum(mine.values())
        out[ti] = re.sub(r'(<(?:[\w.-]+:)?sz\b[^>]*\bheight=")(\d+)"', lambda m: f'{m.group(1)}{max(0, int(m.group(2)) - total)}"', tbl, count=1)
    return out, sum(cuts.values())


def _drop_cell_blank(tbl: str) -> str | None:
    """표 칸 안 잇단 빈 문단(앞도 빈 문단인 것) 하나를 뒤에서부터 뺌 — 빈 줄 한 칸은 늘 남아 서명 줄 사이 모양은 유지. 없으면 None."""
    for cs, ce in reversed(_spans(tbl, "tc")):
        cell = tbl[cs:ce]
        if re.search(r"<(?:[\w.-]+:)?tbl\b", cell):
            continue
        paras = _spans(cell, "p")
        for k in range(len(paras) - 1, 0, -1):
            (a, b), (pa, pb) = paras[k], paras[k - 1]
            if _blank_para(cell[a:b]) and _blank_para(cell[pa:pb]):
                return tbl[:cs] + cell[:a] + cell[b:] + tbl[ce:]
    return None


def _para_align(header: str, seg: str) -> str:
    pid = re.match(r'<[^>]*\bparaPrIDRef="(\d+)"', seg)
    m = re.search(rf'<(?:[\w.-]+:)?paraPr\b[^>]*\bid="{pid.group(1)}".*?</(?:[\w.-]+:)?paraPr>', header, re.S) if pid else None
    a = re.search(r'<(?:[\w.-]+:)?align\b[^>]*\bhorizontal="(\w+)"', m.group(0)) if m else None
    return {"CENTER": "CENTER", "RIGHT": "RIGHT"}.get(a.group(1) if a else "", "LEFT")


def _make_split(tbl: str, align: str) -> str:
    """'글자처럼 취급' 표 → 쪽 경계에서 나뉘는 표(한글이 저장한 '나눔' 표 모양 — treatAsChar·affectLSpacing 0, pageBreak TABLE)."""
    head = tbl[:tbl.find(">") + 1]
    new_head = re.sub(r'\bpageBreak="\w+"', 'pageBreak="TABLE"', head) if "pageBreak=" in head else head[:-1] + ' pageBreak="TABLE">'
    body = tbl[len(head):]
    pos = re.search(r"<(?:[\w.-]+:)?pos\b[^>]*>", body)
    if pos:
        p2 = pos.group(0)
        for k, v in (("treatAsChar", "0"), ("affectLSpacing", "0"), ("horzRelTo", "COLUMN"), ("horzAlign", align), ("horzOffset", "0")):
            p2 = re.sub(rf'\b{k}="[^"]*"', f'{k}="{v}"', p2)
        body = body[:pos.start()] + p2 + body[pos.end():]
    return new_head + body


def _replace_table(seg: str, new_tbl: str) -> str:
    s, e = _spans(seg, "tbl")[0]
    return seg[:s] + new_tbl + seg[e:]


def _trim_blanks(paras: list[str], start: int, need: int, chars: _Chars, singles: bool) -> list[str] | None:
    """빈 문단을 need 높이만큼(적어도 하나) 뺌 — 긴 묶음의 뒤에서부터, singles가 아니면 묶음마다 하나는 남김. 뺄 것이 없으면 None."""
    runs: list[list[int]] = []
    for k in range(start, len(paras)):
        if _blank_para(paras[k]) and "secPr" not in paras[k] and (singles or _blank_para(paras[k - 1])):
            if runs and runs[-1][-1] == k - 1:
                runs[-1].append(k)
            else:
                runs.append([k])
    drop: set[int] = set()
    for k in (k for run in sorted(runs, key=lambda r: (-len(r), -r[0])) for k in reversed(run)):
        high = _para_need(paras[k], 1 << 30, chars)[0]
        if drop and need < high // 2:  # 반 줄이 안 되게 남으면 더 안 뺌 — 모자라면 다시 가늠해 하나 더
            break
        drop.add(k)
        need -= high
    return [p for k, p in enumerate(paras) if k not in drop] if drop else None


def _overflow(form: _Form, prob: tuple[str, int, int], lines: list, chars: _Chars, body: int) -> int:
    """한 쪽에 들어가려면 덜어야 할 높이."""
    kind, used, page = prob
    if kind == "넘침":
        return used
    moved = next((tb for p, ls in zip(form.paras, lines) if ls and ls[0].page == page and (tb := _top_table(p))), None)
    return used + _table_height(moved, chars) - body if moved else used


SHRINK_TRIES = (0, 3, 6, 10)  # 표 줄이기를 다시 할 때마다 더 줄이는 양(mm) — 표 높이 어림이 한글보다 작을 수 있어서


def _step(form: _Form, prob: tuple[str, int, int], lines: list, chars: _Chars, header: str, body: int) -> bool:
    """다음 단계 하나를 해 봄 — 바뀐 게 있으면 True.
    제목만: 표 나누기 → (못 나누면) 아래와 같음. 넘침: 빈 문단 하나로 → 표 줄 여유 줄이기(넘친 만큼, 안 맞으면 조금씩 더) → 빈 문단 빼기."""
    kind, used, page = prob
    plan = ["blank1"] + [f"shrink{i}" for i in range(len(SHRINK_TRIES))] + ["blank_all"]
    if kind == "앞쪽 빔":  # 표가 한 쪽에 들어가게 칸 여유부터, 그래도 안 되면 나눔(나누면 끝이 다음 쪽으로 넘어가므로 나중에)
        plan = [f"shrink{i}" for i in range(len(SHRINK_TRIES))] + ["split"]
    elif kind == "제목만":
        # 11/06 사용자 결정: 표는 그대로 두고 제목 아래에서 시작해 넘치는 부분만 다음 쪽으로(그 쪽은 그대로, 다음 서식은 새 쪽).
        # 나눌 수 없는 표(표지·4cm 미만)일 때만 빈 줄·칸 여유 줄이기로
        # 그래도 제목만 남으면 표 칸 안의 잇단 빈 줄을 하나씩(12/22 사용자 — 당인리 입찰보증금 납부확약서: 큰 칸 하나짜리 표가
        # 주소 한 줄만큼 길어져 통째로 다음 쪽). 맞을 때까지, 끝까지 안 맞으면 되돌림(fit)
        plan = ["split"] + plan + ["cell_blank"]
    start = 1  # 이 문단부터만 빈 문단을 뺌
    if form.fixed:
        # 종이 기준 그림이 있는 서식(조직도·봉투 예시): 그림 아래 글은 그대로 두고, 마지막 그림 문단 다음 첫 내용 뒤의 빈 문단만
        # (필암 서식 13 — 조직도 표 아래 빈 줄 3개 때문에 주) 3번 한 줄이 다음 쪽으로). 표 줄이기·나누기는 안 함(그림과 어긋남)
        if kind != "넘침":
            return False
        last = max(k for k, p in enumerate(form.paras) if _FIXED_OBJ.search(p))
        start = next((k + 1 for k in range(last + 1, len(form.paras)) if not _blank_para(form.paras[k])), len(form.paras))
        plan = ["blank1", "blank_all"]
    while form.level < len(plan):
        step = plan[form.level]
        form.level += 1
        if step in ("blank1", "blank_all"):
            kept = _trim_blanks(form.paras, start, max(1, _overflow(form, prob, lines, chars, body)), chars, step == "blank_all")
            if kept is not None:
                form.undo = form.undo or (list(form.paras), len(form.done))
                form.done.append(f"빈 줄 {len(form.paras) - len(kept)}개 뺌")
                form.paras = kept
                form.level -= 1  # 다시 가늠해 아직이면 더
                return True
        elif step.startswith("shrink"):
            extra = round(SHRINK_TRIES[int(step[6:])] * MM)
            idx = [k for k, p in enumerate(form.paras) if (tb := _top_table(p)) and not _is_split(tb)]
            if kind in ("제목만", "앞쪽 빔"):  # 다음 쪽으로 넘어간 표가 첫 쪽에 들어갈 만큼
                idx = [k for k in idx if lines[k] and lines[k][0].page == page][:1]
                amount = max(0, used + sum(_table_height(_top_table(form.paras[k]), chars) for k in idx) - body) + MARGIN + extra
            else:  # 넘친 만큼 — 서식 안 표들에서 모아
                amount = used + MARGIN + extra
            got = _shrink([_top_table(form.paras[k]) for k in idx], amount, chars) if idx else None
            if got:
                for k, tb in zip(idx, got[0]):
                    form.paras[k] = _replace_table(form.paras[k], tb)
                form.done.append(f"표 칸 여유 {got[1] / MM:.1f}mm 줄임")
                return True
        elif step == "cell_blank":
            for k, p in enumerate(form.paras):
                tbl = _top_table(p)
                if not (tbl and lines[k] and lines[k][0].page == page):
                    continue
                new = _drop_cell_blank(tbl)
                if new is None:
                    break
                form.undo = form.undo or (list(form.paras), len(form.done))
                form.paras[k] = _replace_table(p, new)
                form.cell_blanks += 1
                form.level -= 1  # 다시 가늠해 아직이면 하나 더
                return True
        elif step == "split" and kind in ("제목만", "앞쪽 빔"):
            for k, p in enumerate(form.paras):
                tbl = _top_table(p)
                if (tbl and lines[k] and lines[k][0].page == page and not _is_split(tbl) and not _COVER.search(tbl[:tbl.find(">") + 1])
                        and 'textWrap="TOP_AND_BOTTOM"' in tbl[:tbl.find(">")] and _table_height(tbl, chars) >= SPLIT_MIN_HEIGHT):
                    form.paras[k] = _replace_table(p, _make_split(tbl, _para_align(header, p)))
                    form.done.append("표를 쪽에서 나뉘게(제목 아래에서 시작해 다음 쪽으로 이어짐)")
                    form.undo = None  # 나눈 것은 남김
                    return True
    return False


def _estimate(files: dict[str, bytes], secs: list[_Section]):
    from hwpx.layout.pages import estimate_pages

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        by = {s.name: s for s in secs}
        for name, data in files.items():
            if name in by:
                # 가늠 도구가 못 따라가는 '어울림'(SQUARE) 배치는 가늠용 사본에서만 위아래 배치로(필암 서식 13 총괄책임자 상자)
                data = by[name].xml(strip=True).replace('textWrap="SQUARE"', 'textWrap="TOP_AND_BOTTOM"').encode("utf-8")
            z.writestr(name, data, compress_type=zipfile.ZIP_STORED if name == "mimetype" else zipfile.ZIP_DEFLATED)
    est = estimate_pages(buf.getvalue())
    if est.pages is None:
        return _estimate_each(files, secs)
    return list(est.lines)


_SEC_RUN = re.compile(r"<((?:[\w.-]+:)?run)\b[^>]*>(?:(?!</\1>).)*?<(?:[\w.-]+:)?secPr\b.*?</\1>", re.S)


def _estimate_each(files: dict[str, bytes], secs: list[_Section]):
    """문서 전체를 가늠하지 못할 때(다른 서식의 표 하나가 가늠 도구에 안 맞으면 전체를 포기함 — 11/20 장성 월남 참전 기념탑
    서식 12의 쪽에서 나뉘는 표 때문에 서식 1 쪽 맞춤도 안 됐음) 서식마다 따로 가늠. 서식은 늘 새 쪽에서 시작하니 따로 재도 같음.
    못 잰 서식은 빈 줄 목록(손대지 않음)."""
    from hwpx.layout.pages import estimate_pages

    out: list = []
    any_ok = False
    for sec in secs:
        sec_run = next((m.group(0) for f in sec.forms for p in f.paras for m in [_SEC_RUN.search(p)] if m), None)
        for form in sec.forms:
            paras = [_LINESEGS.sub("", p) for p in form.paras]
            if paras and sec_run and not _SEC_RUN.search(paras[0]):
                head = re.match(r"<(?:[\w.-]+:)?p\b[^>]*>", paras[0])
                if head is None:
                    out.extend([] for _ in form.paras)
                    continue
                first = _PB1.sub(r"\g<1>0\2", paras[0])
                hl = len(re.match(r"<(?:[\w.-]+:)?p\b[^>]*>", first).group(0))
                paras[0] = first[:hl] + sec_run + first[hl:]
            xml = (sec.prefix + "".join(paras) + sec.suffix).replace('textWrap="SQUARE"', 'textWrap="TOP_AND_BOTTOM"')
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for name, data in files.items():
                    if name == sec.name:
                        data = xml.encode("utf-8")
                    elif _SEC.fullmatch(name):
                        continue
                    z.writestr(name, data, compress_type=zipfile.ZIP_STORED if name == "mimetype" else zipfile.ZIP_DEFLATED)
            try:
                est = estimate_pages(buf.getvalue())
            except Exception:  # noqa: BLE001
                est = None
            if est is None or est.pages is None or len(est.lines) != len(form.paras):
                out.extend([] for _ in form.paras)
                continue
            any_ok = True
            out.extend(list(est.lines))
    return out if any_ok else None


def fit(path: Path) -> list[str]:
    """통합서식 파일을 고쳐 다시 쓴다. 돌려줌: 손본 서식 알림(없으면 빈 목록)."""
    try:
        import hwpx.layout.pages  # noqa: F401
    except ImportError:
        return ["쪽 맞춤 건너뜀 — python-hwpx가 설치되지 않음(py -m pip install -r requirements.txt)"]
    path = Path(path)
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()
        files = {i.filename: z.read(i.filename) for i in infos}
    names = sorted((n for n in files if _SEC.fullmatch(n)), key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
    header = files.get("Contents/header.xml", b"").decode("utf-8")
    chars = _Chars(header)
    secs = [_load(n, files[n].decode("utf-8")) for n in names]
    touched: set[int] = set()
    for _ in range(MAX_ROUNDS):
        try:
            lines = _estimate(files, secs)
        except Exception as err:  # noqa: BLE001 — 가늠이 실패해도 통합서식은 그대로 둠
            log.warning("쪽 가늠 실패: %s", err)
            lines = None
        if lines is None:
            break
        changed = False
        k = 0
        for sec in secs:
            for form in sec.forms:
                fl = lines[k:k + len(form.paras)]
                k += len(form.paras)
                prob = _problem(form, fl, chars, sec.body)
                if prob and _step(form, prob, fl, chars, header, sec.body):
                    touched.add(id(form))
                    changed = True
        if not changed:
            break
    if any(f.undo for s in secs for f in s.forms):
        # 빈 줄을 빼도 쪽이 안 맞는 서식은 되돌림
        try:
            lines = _estimate(files, secs)
        except Exception as err:  # noqa: BLE001 — 확인하지 못하면 되돌림
            log.warning("쪽 가늠 실패: %s", err)
            lines = None
        k = 0
        for sec in secs:
            for form in sec.forms:
                fl = lines[k:k + len(form.paras)] if lines else []
                k += len(form.paras)
                if form.undo is None:
                    continue
                if not lines or _problem(form, fl, chars, sec.body):
                    form.paras, form.done, form.cell_blanks = form.undo[0], form.done[:form.undo[1]], 0
                elif form.cell_blanks:
                    form.done.append(f"표 안 빈 줄 {form.cell_blanks}개 뺌")
    notes = []
    for sec in secs:
        for form in sec.forms:
            if id(form) in touched and form.done:
                form.paras = [_LINESEGS.sub("", p) for p in form.paras]  # 한글이 다시 계산하게
                notes.append(f"쪽 맞춤 — {form.name}: " + ", ".join(form.done))
    if not notes:
        return []
    out = io.BytesIO()
    by = {s.name: s for s in secs}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for i in infos:
            data = by[i.filename].xml().encode("utf-8") if i.filename in by else files[i.filename]
            z.writestr(i.filename, data, compress_type=zipfile.ZIP_STORED if i.filename == "mimetype" else zipfile.ZIP_DEFLATED)
    path.write_bytes(out.getvalue())
    for n in notes:
        log.info(n)
    return notes
