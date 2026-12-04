"""예산서 PDF에서 세부사업을 읽어 지일 사업 후보를 엑셀로 뽑는다 (2026-12-01 사용자 요청 — 예산서 영업 1단계).

budget_survey.py로 서식을 가린 뒤, 사업명세서를 읽을 수 있는 두 서식만 읽는다:
  표준(e호조)  '세출예산 사업명세서' — 줄 끝 금액 셋(올해·전년·증감), 편성목 '401 시설비및부대비 …', 통계목 '01 시설비 …',
               재원 '국 243,000' 같은 한 글자 줄, 산출내역 '○…' (금액이 다음 줄일 수 있음). 실국·부서·정책·단위·세부사업 줄은
               이름 + 금액 셋으로 모양이 같아, 바로 뒤가 편성목 줄이면 세부사업, 아니면 위 단계로 보고 아래에서부터 단위·정책·부서·실국.
  서울식       '부서 :'·'정책 :'·'단위 :' 머리가 적힘, 세부사업 금액은 전년·올해·증감 순서, 편성목 '(100-401-01) 시설비 123,690'.
금액은 천원. 세부사업 이름이나 산출내역에 config/budget_words.json 낱말이 있으면 후보.

실행 (서버 PC, 저장소 폴더에서):
  py scripts\\budget_projects.py "C:\\Users\\HJE\\Desktop\\99_영업자료\\1.예산서"
  → 같은 폴더에 '예산서_지일사업.xlsx'. 다시 돌리면 이미 읽은 파일은 건너뜀(같은 폴더 '_사업추출_기록.json').
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import budget_survey as bs  # noqa: E402

VERSION = 2
OCR_VERSION = 3  # 12/02 표 선 지우기·'/'=7·△ 빈칸·편성목 번호 바로잡기 — OCR 파일만 다시 읽음
TEXT_CHECK = 1  # 12/03 한글이 거의 없는 쪽도 OCR(no_text) — 그 전에 읽어 0개였던 파일만 다시
WORDS_FILE = Path(__file__).resolve().parent.parent / "config" / "budget_words.json"

AMT = r"(?:△|-)?[\d,]+"
TRIPLE = re.compile(rf"^(.*?)\s*({AMT})\s+({AMT})\s+({AMT})$")
ONE = re.compile(rf"^(.*?)\s*({AMT})$")
CODE3 = re.compile(r"^(\d{3})\s+(\D.*)$")
CODE2 = re.compile(r"^(\d{2})\s+(\D.*)$")
FUND = re.compile(rf"^(국|도|시|군|구|균|기|특|광|소)\s+({AMT})$")
PAGE_NO = re.compile(r"^-\s*\d+\s*-$")
CALC_LINE = re.compile(r"원\s*[*×x]|^[\d,]+원$")
SEOUL_CODE = re.compile(rf"^\((\d{{3}})-(\d{{3}})-(\d{{2}})\)\s*(.*?)\s*({AMT})?$")
SEOUL_LEVEL = re.compile(r"^(부서|정책|단위)\s*:\s*(.*)$")
PAREN_AMT = re.compile(r"\((?:[가-힣A-Z]{1,2})?△?[\d,]+\)")
ITEM_CALC = re.compile(r"\s*(?:[\d,.]+\s*원|=).*$")
UNIT_TAIL = re.compile(r"\(\s*단위\s*:\s*천원\s*\)")

# 편성목 이름 → 번호(OCR이 '203 업무추진비'를 '208'로, '303 포상금'을 '308'로 읽는 일 — 이름이 확실하면 번호를 바로잡음)
CODE_NAMES = {
    "인건비": "101", "일반운영비": "201", "여비": "202", "업무추진비": "203", "직무수행경비": "204", "의회비": "205",
    "재료비": "206", "연구개발비": "207", "일반보전금": "301", "이주및재해보상금": "302", "포상금": "303", "연금지급금": "304",
    "배상금등": "305", "출연금": "306", "민간이전": "307", "자치단체등이전": "308", "자치단체이전": "308", "전출금": "309",
    "국외이전": "310", "차입금이자": "311", "기타이자": "312", "시설비및부대비": "401", "민간자본이전": "402",
    "자치단체등자본이전": "403", "자치단체자본이전": "403", "공기관등에대한자본적위탁사업비": "404", "자산취득비": "405",
    "기타자본이전": "406", "국외자본이전": "407", "융자금": "501", "출자금": "502", "국내차입금상환": "601",
    "국외차입금상환": "602", "예비비": "701",
}


def fix_code(code: str, name: str) -> str:
    """이름이 아는 편성목이고 번호가 한 자리만 다르면(OCR 잘못 읽음) 이름에 맞는 번호로."""
    want = CODE_NAMES.get(re.sub(r"\s+", "", name))
    if want and want != code and sum(a != b for a, b in zip(want, code)) == 1:
        return want
    return code


# 편성목 묶음 — 지일 일이 될 수 있는 돈
BUILD = {"401": "시설비", "405": "자산취득"}
TRANSFER = {"402": "민간자본이전", "403": "자치단체자본이전", "307": "민간이전", "308": "자치단체이전"}


def num(s: str) -> int:
    s = s.replace(",", "")
    neg = s.startswith(("△", "-"))
    v = int(s.lstrip("△-") or 0)
    return -v if neg else v


def load_words(path: Path = WORDS_FILE) -> tuple[list[str], dict[str, list[str]]]:
    """찾을 낱말(check 낱말 포함)과 예외. check 낱말만으로 걸린 후보는 candidates가 '직접 확인'으로 표시."""
    d = json.loads(path.read_text(encoding="utf-8"))
    return d["words"] + [w for w in d.get("check", []) if w not in d["words"]], d.get("except", {})


def load_check(path: Path = WORDS_FILE) -> set[str]:
    """지일 분야인지 사람이 봐야 하는 낱말(12/02 사용자 — 공연장·수장고·경관조명 등)."""
    return set(json.loads(path.read_text(encoding="utf-8")).get("check", []))


def hits(text: str, words: list[str], exc: dict[str, list[str]]) -> list[str]:
    t = re.sub(r"\s", "", text)
    out = []
    for w in words:
        if w not in t:
            continue
        rest = t
        for e in exc.get(w, ()):
            rest = rest.replace(e, "")
        if w in rest:
            out.append(w)
    return out


def _clean(line: str) -> str:
    return line.replace("\r", "").replace("\u3000", " ").strip()


def _body_standard(page: str) -> list[str]:
    """머리(‘(단위:천원)’ 줄까지)를 뺀 줄."""
    lines = [_clean(l) for l in page.split("\n")]
    cut = 0
    for i, l in enumerate(lines[:14]):
        if UNIT_TAIL.search(l):
            cut = i + 1
            break
    return [l for l in lines[cut:] if l and not PAGE_NO.match(l) and not CALC_LINE.search(l)]


def _logical(lines: list[str]) -> list[tuple[str, str, list[int]]]:
    """줄을 (종류, 글, 금액들)로. 금액 없는 글 줄은 다음 금액 줄 이름 앞에 붙임(줄바꿈된 이름)."""
    out: list[tuple[str, str, list[int]]] = []
    buf: list[str] = []
    for l in lines:
        m = FUND.match(l)
        if m:
            out.append(("fund", m.group(1), [num(m.group(2))]))
            continue
        m = TRIPLE.match(l)
        if m and (m.group(1) or buf):
            name = " ".join(buf + [m.group(1)]).strip()
            buf = []
            out.append(("tri", name, [num(m.group(2)), num(m.group(3)), num(m.group(4))]))
            continue
        m = ONE.match(l)
        if m and re.search(r"\d", m.group(2)):
            name = " ".join(buf + [m.group(1)]).strip()
            buf = []
            out.append(("one", name, [num(m.group(2))]))
            continue
        if l.startswith(("○", "ㅇ")) and buf:
            out.append(("text", " ".join(buf), []))
            buf = []
        buf.append(l)
    if buf:
        out.append(("text", " ".join(buf), []))
    return out


class _Proj:
    def __init__(self, levels: dict, name: str, cur: int, prev: int, diff: int, page: int):
        name = re.sub(r"\s+", " ", PAREN_AMT.sub("", name)).strip()
        self.d = {**levels, "사업": name, "2026": cur, "2025": prev, "증감": diff, "쪽": page,
                  "편성목": [], "재원": [], "내역": []}
        self._last = None
        self._code = ""

    def add_code(self, code: str, name: str, amt: int):
        self.d["편성목"].append([code, name, amt])
        self._last = "code"
        self._code = code

    def add_fund(self, k: str, amt: int):
        if self._last in (None, "fund_top"):  # 세부사업 바로 뒤 재원만 사업 재원
            self.d["재원"].append([k, amt])
            self._last = "fund_top"

    def add_item(self, text: str, amt: int | None):
        if len(self.d["내역"]) < 60:
            text = ITEM_CALC.sub("", text.lstrip("○ㅇ·－―- ")).strip()
            self.d["내역"].append([text, amt, self._code])
        self._last = "item"


HEAD_LEVEL = re.compile(r"^(실국|부서|정책|단위)\s*[:;]\s*(.+?)\s*(?:\(\s*단위\s*[:;].*)?$")


def _page_heads(page: str) -> dict[str, str]:
    """쪽 머리의 '부서: …'·'정책: …'·'단위: …' (실국과 부서가 한 줄인 모양도)."""
    out: dict[str, str] = {}
    for l in [_clean(x) for x in page.split("\n")[:12]]:
        for part in re.split(r"\s+(?=(?:부서|정책|단위)\s*[:;])", l):
            m = HEAD_LEVEL.match(part.strip())
            if m:
                out[m.group(1)] = m.group(2).strip()
        if UNIT_TAIL.search(l):
            break
    return out


def parse_standard(pages: list[tuple[int, str]], head_levels: bool = False) -> list[dict]:
    """head_levels — OCR 글처럼 본문 위 단계 줄이 흐트러질 때 쪽 머리 단계를 씀(그 쪽에서 단계가 바뀌었으면 다음 쪽 머리)."""
    heads = {pno: _page_heads(page) for pno, page in pages}
    order = [pno for pno, _ in pages]
    nxt = {a: b for a, b in zip(order, order[1:])}
    rows = []
    for pno, page in pages:
        for kind, text, amts in _logical(_body_standard(page)):
            rows.append((pno, kind, text, amts))
    projects: list[dict] = []
    levels = {"실국": "", "부서": "", "정책": "", "단위": ""}
    run: list[str] = []
    cur: _Proj | None = None
    changed = False

    def next_sig(i: int):
        for j in range(i + 1, min(i + 12, len(rows))):
            if rows[j][1] != "fund":
                return rows[j]
        return None

    for i, (pno, kind, text, amts) in enumerate(rows):
        if kind == "fund":
            if cur:
                cur.add_fund(text, amts[0])
            continue
        if kind == "tri":
            m3, m2 = CODE3.match(text), CODE2.match(text)
            if m3:
                if cur:
                    cur.add_code(fix_code(m3.group(1), m3.group(2)), m3.group(2).strip(), amts[0])
                continue
            if m2:
                if cur:
                    cur._last = "code"
                continue
            nx = next_sig(i)
            if nx and nx[1] == "tri" and CODE3.match(nx[2]):
                if run:
                    for lvl, nm in zip(("단위", "정책", "부서", "실국"), reversed(run)):
                        levels[lvl] = nm
                    run = []
                    changed = True
                lv = dict(levels)
                if head_levels:
                    h = heads.get(pno, {})
                    if changed and nxt.get(pno) and heads.get(nxt[pno]):
                        h = heads[nxt[pno]]
                    lv = {k: h.get(k, "") for k in ("실국", "부서", "정책", "단위")}
                changed = False
                cur = _Proj(lv, text, amts[0], amts[1], amts[2], pno)
                projects.append(cur.d)
            else:
                run.append(text)
                cur = None
            continue
        if cur is None:
            continue
        if kind == "one":
            cur.add_item(text, amts[0])
        elif kind == "text" and text.startswith("○"):
            cur.add_item(text, None)
    return projects


def parse_seoul(pages: list[tuple[int, str]]) -> list[dict]:
    rows = []
    for pno, page in pages:
        lines = [_clean(l) for l in page.split("\n")]
        lines = [l for l in lines if l and not PAGE_NO.match(l) and "부서·정책·단위·세부" not in l]
        keep = []
        for l in lines:
            lm = SEOUL_LEVEL.match(l)
            if lm:
                nm = PAREN_AMT.sub("", lm.group(2))
                nm = TRIPLE.match(nm).group(1) if TRIPLE.match(nm) else nm
                rows.append((pno, "level", lm.group(1), nm.strip()))
                continue
            sm = SEOUL_CODE.match(l)
            if sm:
                rows.append((pno, "code", sm.group(2), (sm.group(4), num(sm.group(5)) if sm.group(5) else 0)))
                continue
            if PAREN_AMT.fullmatch(l.replace(" ", "")) or re.fullmatch(r"(\(\S+\)\s*)+", l):
                continue
            keep.append(l)
            if l.startswith(("ㅇ", "·")) or TRIPLE.match(l):
                for kind, text, amts in _logical(keep):
                    rows.append((pno, kind, text, amts))
                keep = []
        for kind, text, amts in _logical(keep):
            if kind != "text":
                rows.append((pno, kind, text, amts))

    projects: list[dict] = []
    levels = {"실국": "", "부서": "", "정책": "", "단위": ""}
    cur: _Proj | None = None
    for i, (pno, kind, a, b) in enumerate(rows):
        if kind == "level":
            levels[a] = b
            cur = None
            continue
        if kind == "code":
            if cur:
                cur.add_code(a, b[0], b[1])
            continue
        if kind == "tri":
            nx = rows[i + 1] if i + 1 < len(rows) else None
            if nx and nx[1] == "code":
                prev, now, diff = b
                cur = _Proj(dict(levels), a, now, prev, diff, pno)
                projects.append(cur.d)
            continue
        if cur and kind == "one":
            m = re.match(r"^(.*?)\s*=?\s*$", a.split(" = ")[0] if " = " in a else a)
            cur.add_item(m.group(1) if m else a, b[0])
    return projects


def _org(path: Path) -> tuple[str, str]:
    m = re.match(r"^\d+_(.+?)_20\d\d", path.stem)
    org = m.group(1) if m else path.stem
    pm = re.match(r"^\d+_(.+?)_20\d\d년$", path.parent.name)
    if not m and pm:  # 게시판에서 받은 다음 해 예산서(budget_watch.py) — 폴더 '005_서울 성동구_2027년'
        org = pm.group(1)
    elif not m and "의회_" in path.parent.name:  # 지방의회 첨부(clik_budget_bills.py) — 폴더 '서울특별시 서초구의회_제목'
        org = re.sub(r"(?:교육비특별회계)?의회$", "", path.parent.name.split("의회_")[0] + "의회").strip()
    return org.split(" ")[0], org


def _unspace(text: str) -> str:
    """Tesseract 판에 따라 한글을 '단 위 : 인 력 운 영 비'처럼 한 글자씩 띄워 읽음(11/30 서버 PC) — 그런 쪽만 한글 사이 빈칸을 지움."""
    toks = re.findall(r"[가-힣]+", text)
    if not toks or sum(len(t) == 1 for t in toks) < len(toks) * 0.6:
        return text
    text = re.sub(r"(?<=[가-힣]) +(?=[가-힣])", "", text)
    text = re.sub(r"\( +", "(", text)
    text = re.sub(r" +\)", ")", text)
    return re.sub(r"(?<=\d,) (?=\d{3}(?!\d))", "", text)  # '153, 120' → '153,120'


def _slash(m: re.Match) -> str:
    """OCR이 숫자 7을 '/'로 읽음('3,189,89/'·'4/3,578'). 쉼표 뒤 묶음이 세 자리가 되는 쪽(7 또는 지움)을 고르고, 모르면 7."""
    tok = m.group(0)
    seven, drop = tok.replace("/", "7"), tok.replace("/", "")

    def ok(t: str) -> bool:
        parts = t.split(",")
        return all(len(x) == 3 for x in parts[1:]) and 1 <= len(parts[0]) <= 3 if len(parts) > 1 else True
    return drop if not ok(seven) and ok(drop) else seven


def ocr_clean(text: str) -> str:
    """OCR 글 다듬기 — '스855,341'(△), '25,.366,773'·'6,044,27/4'(숫자 사이 잡음), 줄머리 '('(○), 표 선 조각('|'·낱 자모)."""
    text = _unspace(text)
    text = re.sub(r"(?<=\d), (?=\d{3}(?![\d/]))", ",", text)  # '3, 189,897' → '3,189,897'
    text = re.sub(r"(?<=\d), (?=\d{2}/)", ",", text)
    text = re.sub(r"\d[\d,/]*/[\d,/]*", _slash, text)
    out = []
    for l in text.split("\n"):
        l = re.sub(r"[|｜¦＊*_~\[\]{}]", " ", l)
        l = re.sub(r"(?<![가-힣])[ㄱ-ㅎㅏ-ㅣ]+(?![가-힣])", " ", l)
        l = re.sub(r"스(?=\s*\d)", "△", l)
        l = re.sub(r"△\s+(?=\d)", "△", l)
        l = re.sub(r"(?<=\d)[./]+(?=[\d,])", "", l)
        l = re.sub(r"(?<=\d)/+(?=\s|$)", "", l)
        l = re.sub(r",\.|\.,", ",", l)
        l = re.sub(r"^\s*[(Ｏ]\s*(?=[가-힣])", "○", l)
        l = re.sub(r"^\s*근(?=\s+[\d,]+\s*$)", "균", l)
        l = re.sub(r"^\S{1,3}\s+(?=\d{2,3}\s+[가-힣])", "", l)  # '따라 03 사회보장적…' — 표 선 조각 + 편성목·통계목
        l = re.sub(r"\s+", " ", l).strip()
        # 숫자도 한글 낱말도 거의 없는 줄(표 선이 글자로 읽힌 것)
        if l and not re.search(r"\d", l) and not re.search(r"[가-힣]{2,}", l):
            continue
        if l and not re.search(r"\d", l) and re.search(r"(.)\1{3,}", l):
            continue
        out.append(l)
    return "\n".join(out)


def unline(img, min_len: int = 120):
    """긴 가로·세로 선(표 테두리)을 지움 — 세부사업·편성목 줄을 둘러싼 칸 선을 Tesseract가 글자로 읽어
    '201 일반운영비'가 '001 외바무떠비'처럼 깨졌음(12/02 동두천·금천). 300dpi에서 글자 획은 120점보다 짧음."""
    import numpy as np
    from PIL import Image

    g = np.asarray(img.convert("L")).copy()
    dark = g < 128
    for a, horiz in ((dark, True), (dark.T, False)):
        d = np.diff(np.pad(a.astype(np.int8), ((0, 0), (1, 1))), axis=1)
        rs, starts = np.nonzero(d == 1)
        _, ends = np.nonzero(d == -1)  # 줄마다 시작·끝이 같은 순서로 짝지어짐
        for r, c0, c1 in zip(rs, starts, ends):
            if c1 - c0 >= min_len:
                if horiz:
                    g[r, c0:c1] = 255
                else:
                    g[c0:c1, r] = 255
    return Image.fromarray(g)


def ocr_pages(path: Path, which: list[int], dpi: int = 300) -> dict[int, str] | None:
    """글자가 모양(선)으로 그려진 쪽 → OCR(Tesseract 한국어). 도구가 없으면 None."""
    try:
        import pypdfium2 as pdfium
        import pytesseract
    except ImportError:
        return None
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from quantdocs.vault import read_env

        cmd = read_env("TESSERACT_CMD")
        if cmd:
            pytesseract.pytesseract.tesseract_cmd = cmd
        data = read_env("TESSDATA_PREFIX")
        if data and not os.environ.get("TESSDATA_PREFIX"):
            os.environ["TESSDATA_PREFIX"] = data
    except Exception:  # noqa: BLE001 — .env 못 읽어도 PATH의 tesseract로
        pass
    doc = pdfium.PdfDocument(str(path))
    out: dict[int, str] = {}
    try:
        for i in which:
            page = doc[i]
            img = unline(page.render(scale=dpi / 72).to_pil().convert("L"))
            page.close()
            try:
                out[i] = ocr_clean(pytesseract.image_to_string(img, lang="kor", config="--psm 6"))
            except Exception:  # noqa: BLE001 — tesseract·한국어 데이터 없음
                return None
        return out
    finally:
        doc.close()


def _ocr_kind(text: str) -> str:
    """OCR 쪽 — 머리 표 이름 줄이 빠지는 일이 많아 '부서:'·'단위:' 줄로 표준 쪽을 가림."""
    k = bs.classify_page(text)
    if k == "기타" and re.search(r"(?m)^단위\s*[:;]", text[:600]) and (
            re.search(r"(?m)^부서\s*[:;]", text[:400]) or len(re.findall(r"(?m)^\d{3} [가-힣]", text)) >= 2):
        return "표준"
    return k


OCR_DIR = "_OCR_paddle"  # scripts/paddle_budget_ocr.py 결과 — PDF 옆 '_OCR_paddle/{PDF 이름}/p0001.json'


def paddle_text(boxes: list[dict]) -> str:
    """PaddleOCR 글 상자 → 줄 글. 세로 가운데가 상자 높이 절반 안이면 같은 줄, 줄 안은 왼쪽부터 빈칸으로 이음."""
    items = sorted(((b["b"][1] + b["b"][3]) / 2, b["b"][3] - b["b"][1], b["b"][0], b["t"]) for b in boxes if b.get("t"))
    lines: list[list] = []
    for cy, h, x, t in items:
        if lines and abs(cy - lines[-1][0]) <= max(h, lines[-1][1]) * 0.5:
            line = lines[-1]
            line[2].append((x, t))
            line[0] = (line[0] * (len(line[2]) - 1) + cy) / len(line[2])
        else:
            lines.append([cy, h, [(x, t)]])
    return "\n".join(" ".join(t for _, t in sorted(words)) for _, _, words in lines)


def paddle_pages(path: Path, which: list[int]) -> dict[int, str] | None:
    """GPU PaddleOCR로 미리 읽은 쪽 — 필요한 쪽이 다 있을 때만(없으면 Tesseract로)."""
    d = path.parent / OCR_DIR / path.stem
    files = {i: d / f"p{i + 1:04d}.json" for i in which}
    if not which or not all(f.exists() for f in files.values()):
        return None
    try:
        return {i: ocr_clean(paddle_text(json.loads(f.read_text(encoding="utf-8")))) for i, f in files.items()}
    except (OSError, json.JSONDecodeError, KeyError, IndexError):
        return None


def no_text(page: str) -> bool:
    """OCR할 쪽 — 글이 거의 없거나(글자가 선으로 그려짐), 글자는 많은데 한글이 거의 없음
    (12/03 곡성 — 화면엔 '정주지원 사업추진 19,770'인데 뽑은 글은 'iOS- HIîß :4 94:', 글꼴 대응표가 깨짐)."""
    t = re.sub(r"\s", "", page)
    if len(t) < 40:
        return True
    # 숫자 위주 쪽(총괄표)은 OCR 안 함 — 깨진 글은 영문·라틴 글자가 섞여 나옴
    return (len(t) >= 200 and len(re.findall(r"[가-힣]", t)) < len(t) * 0.02
            and len(re.findall(r"[A-Za-z\u00c0-\u024f]", t)) >= len(t) * 0.1)


def extract(path: Path) -> dict:
    t0 = time.time()
    try:
        pages = bs._pages(path)
    except Exception as err:
        return {"file": str(path), "error": f"{type(err).__name__}: {err}"[:300]}
    # 글자가 모양으로 그려진 PDF(동두천·양양 등)·글꼴 대응표가 깨진 PDF(곡성) — 그런 쪽이 절반 넘으면 그 쪽들만 OCR
    empty = [i for i, p in enumerate(pages) if no_text(p)]
    ocr = len(empty) > len(pages) * 0.5
    engine = ""
    if ocr:
        got = paddle_pages(path, empty)
        engine = "paddle" if got is not None else "tesseract"
        if got is None:
            got = ocr_pages(path, empty)
        if got is None:
            return {"file": str(path), "version": VERSION, "pages": len(pages), "projects": [],
                    "error": "글자가 모양으로 그려진 PDF — Tesseract(한국어)가 없어 못 읽음"}
        pages = [got.get(i, p) for i, p in enumerate(pages)]
    kinds = [(_ocr_kind if ocr else bs.classify_page)(p) for p in pages]
    seen, std, seoul = set(), [], []
    for i, (k, p) in enumerate(zip(kinds, pages)):
        if k not in ("표준", "서울식"):
            continue
        body = "\n".join(p.split("\n")[3:]).strip()
        h = hashlib.md5(body.encode("utf-8")).hexdigest()
        if len(body) >= 200 and h in seen:
            continue
        seen.add(h)
        (std if k == "표준" else seoul).append((i + 1, p))
    projects = parse_standard(std, head_levels=ocr) if len(std) >= len(seoul) else parse_seoul(seoul)
    sido, org = _org(path)
    ok = sum(1 for p in projects if p["편성목"] and sum(c[2] for c in p["편성목"]) == p["2026"])
    return {"file": str(path), "version": VERSION, "sido": sido, "org": org,
            "form": ("표준" if len(std) >= len(seoul) else "서울식") + (" (OCR)" if ocr else ""), "pages": len(pages),
            "projects": projects, "checked": ok, "seconds": round(time.time() - t0, 1), "text_check": TEXT_CHECK,
            **({"ocr_version": OCR_VERSION, "ocr_engine": engine, "ocr_pages": empty} if ocr else {})}


def candidates(result: dict, words: list[str], exc: dict, check: set[str] | frozenset = frozenset()) -> list[dict]:
    out = []
    for p in result.get("projects", []):
        in_name = hits(p["사업"], words, exc)
        items = [it for it in p["내역"] if hits(it[0], words, exc)]
        in_items = sorted({w for it in items for w in hits(it[0], words, exc)} - set(in_name))
        if not in_name and not in_items:
            continue
        codes = p["편성목"]
        if in_name:  # 사업 이름에 낱말 — 사업 전체 편성
            build = sum(a for c, _, a in codes if c in BUILD)
            trans = sum(a for c, _, a in codes if c in TRANSFER)
        else:  # 산출내역에만 — 그 항목이 든 편성목만
            build = sum(it[1] or 0 for it in items if len(it) > 2 and it[2] in BUILD)
            trans = sum(it[1] or 0 for it in items if len(it) > 2 and it[2] in TRANSFER)
        shown = items or p["내역"]
        out.append({
            "시도": result["sido"], "기관": result["org"], "실국": p["실국"], "부서": p["부서"], "정책": p["정책"],
            "단위": p["단위"], "세부사업": p["사업"], "2026": p["2026"], "2025": p["2025"], "증감": p["증감"],
            "신규": "신규" if p["2025"] == 0 and p["2026"] > 0 else "",
            "시설·구입": build, "보조·이전": trans,
            "구분": "시설·구입" if build > 0 else ("보조·이전" if trans > 0 else "운영비 등"),
            "걸린 곳": "사업명" if in_name else "산출내역",
            "편성목": " · ".join(f"{c} {n} {a:,}" for c, n, a in codes),
            "재원": " · ".join(f"{k} {a:,}" for k, a in p["재원"]),
            "낱말": ", ".join(in_name + in_items),
            "확인": "직접 확인" if check and set(in_name + in_items) <= check else "",
            "산출내역": " / ".join(f"{it[0]} {it[1]:,}" if it[1] is not None else it[0] for it in shown[:8])[:500],
            "파일": Path(result["file"]).name, "쪽": p["쪽"],
            "OCR": "OCR — 금액 원문 확인" if "OCR" in str(result.get("form", "")) else "",
        })
    return out


COLS = ["확인", "시도", "기관", "구분", "신규", "걸린 곳", "세부사업", "2026", "2025", "증감", "시설·구입", "보조·이전", "낱말", "산출내역",
        "실국", "부서", "정책", "단위", "편성목", "재원", "파일", "쪽", "OCR"]
WIDTHS = [9, 9, 18, 10, 6, 9, 40, 12, 12, 12, 12, 12, 14, 60, 14, 16, 24, 24, 50, 24, 30, 6, 18]
ORDER = {"시설·구입": 0, "보조·이전": 1, "운영비 등": 2}


BAD_XML = re.compile("[\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f\\x7f\\ud800-\\udfff\\ufffe\\uffff]")


def write_xlsx(results: list[dict], out: Path, words, exc, check: set[str] | frozenset = frozenset()) -> int:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    rows = [c for r in results for c in candidates(r, words, exc, check)]
    rows.sort(key=lambda c: (c["확인"] != "", ORDER[c["구분"]], c["걸린 곳"] != "사업명", c["신규"] != "신규", -c["2026"]))
    wb = Workbook()
    ws = wb.active
    ws.title = "지일 사업 후보"
    # 지방의회에서 받은 다음 해 예산안(폴더·파일 이름에 그 해)이면 금액 칸 이름도 그 해·전년(12/02 — 2027 예산안이 '2026' 칸에 들어갔음)
    yrs = {m.group(0) for r in results for m in [re.search(r"20[2-9]\d(?=년)", str(Path(r.get("file", "")).parent.name))] if m}
    cur = int(yrs.pop()) if len(yrs) == 1 else 2026
    head = [{"2026": str(cur), "2025": str(cur - 1)}.get(c, c) for c in COLS]
    ws.append(head + [f"{cur}·{cur - 1}·증감 단위: 천원"])
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="DDEBF7")
    def safe(v):  # PDF 글에 섞인 제어 문자·짝 없는 대리 문자·\ufffe 등 — 엑셀(XML)이 못 씀
        return BAD_XML.sub("", v) if isinstance(v, str) else v

    for c in rows:
        ws.append([safe(c[k]) for k in COLS])
    for i, w in enumerate(WIDTHS):
        ws.column_dimensions[ws.cell(1, i + 1).column_letter].width = w
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            if cell.column in (8, 9, 10, 11, 12):
                cell.number_format = "#,##0"
            cell.alignment = Alignment(vertical="top", wrap_text=cell.column in (7, 14, 19))
            if row[0].value:
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
    ws.freeze_panes = "H2"
    ws.auto_filter.ref = f"A1:{ws.cell(1, len(COLS)).column_letter}{ws.max_row}"

    fs = wb.create_sheet("파일별 결과")
    fs.append(["파일", "기관", "서식", "쪽 수", "세부사업 수", "편성목 합 = 사업 금액", "후보 수", "그중 직접 확인", "오류"])
    for cell in fs[1]:
        cell.font = Font(bold=True)
    for r in sorted(results, key=lambda r: r["file"]):
        n = len(r.get("projects", []))
        cs = candidates(r, words, exc, check) if n else []
        fs.append([safe(x) for x in [Path(r["file"]).name, r.get("org", ""), r.get("form", ""), r.get("pages", ""), n,
                   f"{r.get('checked', 0)}/{n}" if n else "", len(cs), sum(1 for c in cs if c["확인"]), r.get("error", "")]])
    for col, w in zip("ABCDEFGHI", (42, 20, 8, 8, 10, 16, 8, 12, 40)):
        fs.column_dimensions[col].width = w
    fs.auto_filter.ref = fs.dimensions
    wb.save(out)
    return len(rows)


def scan_pages(path: Path) -> tuple[int, list[int]]:
    """(전체 쪽, OCR이 필요한 쪽 번호들(0부터)) — extract와 같은 기준(no_text)."""
    pages = bs._pages(path)
    return len(pages), [i for i, p in enumerate(pages) if no_text(p)]


def list_scan(root: Path) -> int:
    """폴더(하위 포함) PDF 중 OCR할 파일 — 필요한 쪽이 절반 넘으면 extract가 그 쪽들만 OCR함(12/04 사용자 '스캔본만 추려서').
    결과는 화면과 그 폴더 '_스캔본_목록.txt'."""
    files = sorted(p for p in root.rglob("*") if p.suffix.lower() == ".pdf" and not p.name.startswith("~"))
    lines, need, plan = [], 0, {}
    for i, p in enumerate(files, 1):
        if OCR_DIR in p.parts:
            continue
        try:
            total, empty_pages = scan_pages(p)
        except Exception as err:  # noqa: BLE001
            lines.append(f"못 읽음\t{p.relative_to(root)}\t{type(err).__name__}")
            continue
        empty = len(empty_pages)
        scan = total and empty > total * 0.5
        if scan:
            need += empty
            plan[str(p.relative_to(root))] = empty_pages
        lines.append(f"{'스캔본' if scan else ('일부' if empty else '글자 있음')}\t{p.relative_to(root)}\t{empty}/{total}쪽")
        print(f"[{i}/{len(files)}] {lines[-1]}", flush=True)
    scans = [ln for ln in lines if ln.startswith("스캔본")]
    head = f"OCR할 PDF {len(scans)}개 · {need}쪽 (Tesseract 쪽당 약 1.5초 ≈ {need * 1.5 / 3600:.1f}시간)"
    (root / "_스캔본_목록.txt").write_text(head + "\n\n" + "\n".join(scans + [""] + [ln for ln in lines if ln not in scans]),
                                       encoding="utf-8")
    # GPU PaddleOCR(scripts/paddle_budget_ocr.py)가 읽을 쪽 목록
    (root / "_스캔본_쪽.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    print("\n" + head)
    for ln in scans:
        print("  " + ln)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="예산서 PDF에서 지일 사업 후보 뽑기")
    ap.add_argument("folder", help="예산서 PDF 폴더(하위 폴더 포함)")
    ap.add_argument("--out", help="결과 엑셀(기본: 그 폴더/예산서_지일사업.xlsx)")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--list-scan", action="store_true",
                    help="OCR이 필요한 PDF(스캔본·글자가 깨진 PDF)만 골라 보여 주기 — 읽지는 않음")
    args = ap.parse_args(argv)

    root = Path(args.folder).expanduser().resolve()
    if not root.is_dir():
        print(f"폴더가 없습니다: {root}")
        return 1
    if args.list_scan:
        return list_scan(root)
    out = Path(args.out) if args.out else root / "예산서_지일사업.xlsx"
    forms: dict = {}
    fp = root / "_서식정리_기록.json"
    if fp.exists():
        try:
            forms = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            forms = {}
    cache_path = root / "_사업추출_기록.json"
    cache: dict = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cache = {}

    files = sorted(p for p in root.rglob("*") if p.suffix.lower() == ".pdf" and not p.name.startswith("~"))
    # 서식 정리 결과가 있으면 표준·서울식만
    if forms:
        files = [p for p in files if str(p) not in forms
                 or str(forms[str(p)].get("form", "")).startswith(("표준", "서울식", "못 읽음"))]
    def stale(r: dict, p: Path) -> bool:  # OCR 파일은 OCR 읽기를 고친 판(OCR_VERSION)이 바뀌면 다시 — 표준 파일은 그대로
        if ("OCR" in r.get("form", "") or "Tesseract" in r.get("error", "")) and r.get("ocr_engine") != "paddle" \
                and (p.parent / OCR_DIR / p.stem).is_dir():
            # GPU PaddleOCR 결과가 그 파일 OCR 쪽을 다 덮으면 그걸로 다시(12/04) — 쪽 목록을 모르는 예전 기록은 한 번 다시 읽음
            pages = r.get("ocr_pages")
            if pages is None or all((p.parent / OCR_DIR / p.stem / f"p{i + 1:04d}.json").exists() for i in pages):
                return True
        if r.get("version") != VERSION or ("OCR" in r.get("form", "") and r.get("ocr_version") != OCR_VERSION):
            return True
        # 글꼴이 깨진 쪽을 OCR하기 전(TEXT_CHECK)에 읽어 세부사업이 0개였던 파일만 한 번 더(12/03 곡성)
        return not r.get("projects") and "error" not in r and r.get("text_check") != TEXT_CHECK

    files = [p for p in files if OCR_DIR not in p.parts]
    todo = [p for p in files if stale(cache.get(str(p), {}), p)]
    print(f"읽을 PDF {len(files)}개 — 새로 읽을 것 {len(todo)}개 (동시에 {args.workers}개)")
    done = 0
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(extract, p): p for p in todo}
        for fut in as_completed(futs):
            p = futs[fut]
            try:
                r = fut.result()
            except Exception as err:
                r = {"file": str(p), "error": f"{type(err).__name__}: {err}"[:300]}
            cache[str(p)] = r
            done += 1
            print(f"[{done}/{len(todo)}] {p.name} — 세부사업 {len(r.get('projects', []))}개"
                  f"{'' if 'error' not in r else ' ' + r['error']}", flush=True)
            if done % 5 == 0 or done == len(todo):
                cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

    words, exc = load_words()
    check = load_check()
    results = [cache[str(p)] for p in files if str(p) in cache]
    try:
        n = write_xlsx(results, out, words, exc, check)
    except PermissionError:
        out = out.with_name(out.stem + time.strftime("_%H%M%S") + out.suffix)
        n = write_xlsx(results, out, words, exc, check)
    print(f"완료 — 후보 {n}건 — {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
