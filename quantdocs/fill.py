"""잘라 낸 HWPX 서식에 회사 자료를 채운다 — 규칙으로만, "없으면 없는 대로"(10/28 트랙 1과 같은 원칙).

- 이름표 칸(회사명·대표자·사업자번호·주소·전화·FAX·홈페이지·E-mail·설립년도·자본금·면허 보유현황) 바로 오른쪽 **빈 칸**에 값.
  이미 글이 있는 칸은 건드리지 않는다(자리표시 '년 월'처럼 숫자 없는 칸은 빈 칸으로 봄).
- 실적집계표: 머리글 줄에 '사업명'과 '금액'이 있는 표 — 아래 빈 줄에 실적 후보를 한 줄씩, '실적누계' 줄엔 건수·합계.
- 연혁: '연혁' 이름표 칸(한 줄 전체를 차지하는 칸이면 그 칸 아래쪽 문단, 아니면 오른쪽 칸)에 연혁을 한 줄씩.
- 값을 넣은 문단은 줄 배치 정보(linesegarray)를 지워 한글이 열 때 다시 계산하게 한다.
채운 칸은 FillReport에 남겨 준비표에 '자동 입력 — 확인 필요'로 보인다.
"""

from __future__ import annotations

import html
import math
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from difflib import SequenceMatcher
from pathlib import Path
from types import SimpleNamespace
from xml.sax.saxutils import escape, unescape


@dataclass
class FillReport:
    file: str
    filled: list[str] = field(default_factory=list)  # "회사명 → (주)지일" 같은 줄
    rows: int = 0  # 실적집계표에 넣은 실적 수
    overflow: int = 0  # 표 줄이 모자라 못 넣은 실적 수
    overflow_names: list[str] = field(default_factory=list)  # 그 실적 이름(금액이 작아 빠진 것)
    self_rows: list[list[str]] = field(default_factory=list)  # 자기평가표에 넣은 점수(항목·배점·점수·근거·확인할 것)
    face: str = ""  # 이 서식에 채운 글의 한글 글꼴 이름(첫 값 기준) — 다음 서식들도 이 글꼴로(11/10 통합서식 글꼴 통일)
    word_cells: set[int] = field(default_factory=set)  # 실적 표 글 칸 — 내어쓰기 없는 문단 모양으로(11/12 당진: 넘친 줄이 1.9cm 안쪽에서 시작)
    split: set[int] = field(default_factory=set)  # 회사명 / 대표자 두 줄로 나눈 '(인)' 칸(cell.start) — '(인)' 자리 맞춤에서 뺌(12/29)
    one_line: set[int] = field(default_factory=set)  # 한 줄에 맞춰 글자를 줄일 칸(cell.start) — 실적 금액(11/12 사용자 요청)
    seal_moved: list[str] = field(default_factory=list)  # 채운 뒤 '(인)' 자리가 원래 서식과 달라진 줄(그 앞 글) — 11/27 공통 검사
    seal_wrapped: list[str] = field(default_factory=list)  # 그중 '(인)'이 다음 줄로 넘어간 줄(12/22 — 화면에 알림)


def _spans(xml: str, tag: str, start: int = 0, end: int | None = None) -> list[tuple[int, int]]:
    """[start, end) 안의 맨 바깥 <?:tag>…</?:tag> 위치들(같은 태그가 안에 또 있어도 바깥만)."""
    end = len(xml) if end is None else end
    rx = re.compile(rf"<(/?)(?:[\w.-]+:)?{tag}\b[^>]*?(/?)>")
    out, depth, s = [], 0, 0
    for m in rx.finditer(xml, start, end):
        closing, selfclose = m.group(1), m.group(2)
        if not closing and not selfclose:
            if depth == 0:
                s = m.start()
            depth += 1
        elif closing:
            depth -= 1
            if depth == 0:
                out.append((s, m.end()))
    return out


def _all_tables(xml: str) -> list[tuple[int, int]]:
    """모든 표 위치(표 칸 안에 든 표도) — 쪽 테두리 표 안에 서명 표가 든 서식(11/13 안전관리 서약서 '서약자 상 호 : / 주 소 : / 대 표 자 : (인)'이
    바깥 표 칸 안 표라 값 칸이 안 채워졌음). 바깥 표가 먼저."""
    return _all_spans(xml, "tbl")


def _all_spans(xml: str, tag: str) -> list[tuple[int, int]]:
    """안에 든 것까지 모든 <?:tag>…</?:tag> 위치(시작 순)."""
    out, stack = [], []
    for m in re.finditer(rf"<(/?)(?:[\w.-]+:)?{tag}\b[^>]*?(/?)>", xml):
        if m.group(2):
            continue
        if not m.group(1):
            stack.append(m.start())
        elif stack:
            out.append((stack.pop(), m.end()))
    return sorted(out)


# ── 글 조각(<hp:t>) 고치기 — 값을 써넣는 곳은 모두 이 함수를 씀(12/22 사용자 '근본 원인 고치기') ──────────
# 한글은 눈에 한 줄이어도 밑줄·글꼴이 바뀌는 곳마다 글 조각이 나뉨. 판단은 문단 전체 글로 하면서 쓰기는 조각 하나 안에서만 해,
# '대표자' + 밑줄 '      (서명)'처럼 이름표와 빈칸이 나뉘면 못 넣었음 → 문단의 조각을 이어 붙여 규칙에 주고, 바뀐 글자만 원래 조각에 되돌림.
_T_TOKEN = re.compile(r"<(/?)(?:[\w.-]+:)?(p|t)\b[^>]*?(/?)>")
_PIECE_TOKEN = re.compile("\ue000.*?\ue001|<[^>]*>|&#?\\w+;|.", re.S)  # 채운 값·태그·문자 참조는 한 덩어리


_SAME_LINE = re.compile(r"(?:\s*</?(?:[\w.-]+:)?(?:t|run)\b[^>]*>)*\s*")


class _Joined:
    """문단의 글 조각을 이어 붙인 것 — 정규식 match처럼 group(2) = 글, group(1)·(3) = 빈 글."""

    def __init__(self, body: str, start: int, end: int):
        self.body, self._start, self._end = body, start, end

    def group(self, i: int = 0) -> str:
        return self.body if i in (0, 2) else ""

    def start(self, i: int = 0) -> int:
        return self._start

    def end(self, i: int = 0) -> int:
        return self._end


def _split_back(olds: list[str], new: str) -> list[str]:
    """이어 붙인 글을 고친 결과 new를 원래 조각 수로 나눔 — 그대로인 글자는 제 조각에, 새 글자는 바꾼 자리의 조각에."""
    old, owner = [], []
    for i, piece in enumerate(olds):
        toks = _PIECE_TOKEN.findall(piece)
        old += toks
        owner += [i] * len(toks)
    toks = _PIECE_TOKEN.findall(new)
    out: list[list[str]] = [[] for _ in olds]
    for op, i1, i2, j1, j2 in SequenceMatcher(None, old, toks, autojunk=False).get_opcodes():
        if op == "equal":
            for i, j in zip(range(i1, i2), range(j1, j2)):
                out[owner[i]].append(toks[j])
        elif j2 > j1:
            if op == "replace":
                at = owner[i1]
            else:  # 끼워 넣기 — 조각 경계면 빈칸 쪽 조각(이름표 끝이 아니라 그 뒤 빈칸·밑줄 조각)
                left = owner[i1 - 1] if i1 else owner[0]
                right = owner[i1] if i1 < len(old) else owner[-1]
                at = right if left != right and old[i1] == " " and old[i1 - 1] != " " else left
            out[at] += toks[j1:j2]
    return ["".join(x) for x in out]


def _edit_t(seg: str, fn) -> str:
    """seg 안 문단마다 맞닿은 글 조각을 이어 붙여 fn(match)에 주고(돌려준 글이 새 글), 바뀐 것을 조각에 되돌려 씀."""
    paras: list[list[tuple[int, int]]] = []
    stack: list[list[tuple[int, int]]] = [[]]
    open_t = None
    for m in _T_TOKEN.finditer(seg):
        close, tag, selfclose = m.groups()
        if selfclose:
            continue
        if tag == "t":
            if not close:
                open_t = m.end()
            elif open_t is not None:
                stack[-1].append((open_t, m.start()))
                open_t = None
        elif not close:
            stack.append([])
        elif len(stack) > 1:
            paras.append(stack.pop())
    paras += stack
    edits: list[tuple[int, int, str]] = []
    chains: list[list[tuple[int, int]]] = []
    for spans in paras:
        for i, span in enumerate(spans):
            # 탭·그림·조판 부호 너머는 잇지 않음 — 글자 모양만 바뀌어 맞닿은 조각만(눈에 떨어져 있는 글이 붙어 읽히지 않게)
            if i and _SAME_LINE.fullmatch(seg, spans[i - 1][1], span[0]):
                chains[-1].append(span)
            else:
                chains.append([span])
    for spans in sorted(chains, key=lambda x: x[0]):
        olds = [seg[a:b] for a, b in spans]
        body = "".join(olds)
        new = fn(_Joined(body, spans[0][0], spans[-1][1]))
        if new == body:
            continue
        parts = [new] if len(olds) == 1 else _split_back(olds, new)
        edits += [(a, b, part) for (a, b), old, part in zip(spans, olds, parts) if part != old]
    for a, b, part in sorted(edits, reverse=True):
        seg = seg[:a] + part + seg[b:]
    return seg


def _sub_t(seg: str, pattern: str, repl) -> str:
    """문단 글(조각을 이어 붙인 것)에서 처음 한 곳 바꿈."""
    return _edit_t(seg, lambda m: re.sub(pattern, repl, m.group(2), count=1))


def _text(seg: str) -> str:
    """칸·문단의 글. 글 안 태그(<hp:fwSpace/>·<hp:tab/> 등)는 빈칸으로(11/04: '상호<fwSpace/>또는 법인명' 이름표를 못 알아봄)."""
    raw = "".join(re.findall(r"<(?:[\w.-]+:)?t\b[^>]*>(.*?)</(?:[\w.-]+:)?t>", seg, flags=re.S))
    return re.sub(r"<[^>]*>", " ", raw)


def _sq(s: str) -> str:
    return re.sub(r"\s+", "", s)


# 값 칸에 미리 적힌 작성 안내(대개 회색 글씨) — 빈 칸으로 보고 회사 값을 넣음(11/06 제보: 입찰참가신청서 '상호 또는 법인명' 칸의
# '공동도급참여시 대표사'를 글이 있는 칸으로 보고 (주)지일을 안 넣었음). 띄어쓰기 뺀 글 전체가 안내일 때만
_GUIDE_TEXT = re.compile(r"[(\[]?(?:※)?공동(?:도급|수급|이행)(?:으로)?(?:참여|참가|입찰)?(?:시|의경우|인경우|할경우)?(?:에는)?"
                         r"(?:대표(?:사|업체|자|사명)?)(?:기재|기입|작성|명)?[)\]]?")

# 값 칸에 미리 적힌 안내 '공고명을 기입하세요'(11/23 한가람 재개관전 입찰참가신청서 — 빨간 글) = 빈 칸(안내는 지우고 값)
_FILL_ASK = re.compile(r"[가-힣()·]{1,15}(?:을|를)?(?:기입|기재|입력|작성)(?:하세요|하십시오|바랍니다|해주세요|하여주십시오)\.?")
# 값 칸에 미리 적힌 작성 안내·예시(11/25 사용자 — 주민등록번호 칸 '뒷자리 첫째자리까지 기재'가 남음: 값 자리의 안내·예시는 지우고 값)
# '…까지 기재'·'…로 기입'처럼 안내 동사로 끝나는 짧은 글(띄어쓰기 뺀 4~24자, 숫자 없음), '예)…'·'(예시)…'
_FILL_HINT = re.compile(r"(?:[가-힣()·/]{2,20}(?:기재|기입|입력|작성|표기)(?:요망|바람|할것)?\.?|[(（]?예(?:시)?[)）:：].{0,20})")

# 이름표 뒤에 끼워 넣은 값 표시(11/05 사용자 결정: 채운 글은 11pt) — 섹션을 다 채운 뒤 _apply_marks가 그 값만 11pt 글자 모양으로 떼어 냄
_VS, _VE = "\ue000", "\ue001"


def _mark(value: str) -> str:
    return f"{_VS}{escape(value)}{_VE}"


@dataclass
class Cell:
    start: int
    end: int
    row: int
    col: int
    colspan: int
    text: str
    rowspan: int = 1

    @property
    def blank(self) -> bool:
        """빈 칸 — 글이 없거나, 숫자 없는 자리표시('년 월', '총 명', '원', '건')뿐, 또는 작성 안내 글('공동도급참여시 대표사')뿐."""
        t = _sq(self.text)
        return (t == "" or (not re.search(r"\d", t) and re.fullmatch(r"[년월일총명원건～~\-.:/()]*", t) is not None)
                or _GUIDE_TEXT.fullmatch(t) is not None or _FILL_ASK.fullmatch(t) is not None
                or (4 <= len(t) <= 24 and not re.search(r"\d", t) and _FILL_HINT.fullmatch(t) is not None))


def _cells(xml: str, tbl: tuple[int, int]) -> list[Cell]:
    cells = []
    for s, e in _spans(xml, "tc", tbl[0] + 1, tbl[1]):
        seg = xml[s:e]
        # 칸 안에 표가 또 있으면 그 칸의 주소는 맨 마지막 cellAddr(바깥 칸 것)
        addr = re.findall(r'cellAddr colAddr="(\d+)" rowAddr="(\d+)"', seg)
        span = re.findall(r'cellSpan colSpan="(\d+)"', seg)
        rspan = re.findall(r'cellSpan colSpan="\d+" rowSpan="(\d+)"', seg)
        if not addr:
            continue
        col, row = map(int, addr[-1])
        cells.append(Cell(s, e, row, col, int(span[-1]) if span else 1, _text(seg), int(rspan[-1]) if rspan else 1))
    return cells


def _paragraph(template: str, line: str, char_id: str | None = None) -> str:
    """문단 틀(첫 문단)에서 글·줄 배치를 지우고 line 한 줄을 넣은 새 문단. char_id: 글자 모양을 바꿔 쓸 때(칸에 맞춰 줄인 크기)."""
    open_tag = re.match(r"<(?:[\w.-]+:)?p\b[^>]*>", template).group()
    prefix = re.match(r"<([\w.-]+:)?p\b", template).group(1) or ""
    char = re.search(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', template)
    run = f'<{prefix}run charPrIDRef="{char_id or (char.group(1) if char else "0")}"><{prefix}t>{escape(line)}</{prefix}t></{prefix}run>'
    return f"{open_tag}{run}</{prefix}p>"


def _memo_ctrls(seg: str) -> list[tuple[str, str]]:
    """seg 안에서 시작과 끝이 다 있는 메모의 (시작 조판 부호, 끝 조판 부호) — 메모 글을 빼 둔(`_stash_memos`) 상태에서."""
    out = []
    for m in re.finditer(r'<(?P<ns>[\w.-]+:)?ctrl>\s*<(?:[\w.-]+:)?fieldBegin\b[^>]*\btype="MEMO"[^>]*>(?:(?!</(?:[\w.-]+:)?ctrl>).)*?'
                         r"</(?:[\w.-]+:)?fieldBegin>\s*</(?:[\w.-]+:)?ctrl>", seg, re.S):
        fid = re.search(r'\bid="(\d+)"', m.group(0))
        end = fid and re.search(rf'<(?:[\w.-]+:)?ctrl>\s*<(?:[\w.-]+:)?fieldEnd\b[^>]*\bbeginIDRef="{fid.group(1)}"[^>]*/>\s*</(?:[\w.-]+:)?ctrl>', seg)
        if end:
            out.append((m.group(0), end.group(0)))
    return out


def _set_cell(cell_xml: str, lines: list[str], keep_first: bool = False, char_id: str | None = None,
              para_id: str | None = None) -> str:
    """칸의 문단을 lines로 바꿈. keep_first면 첫 문단(이름표)은 두고 그 뒤에 붙임. para_id: 새 문단에 쓸 문단 모양(연혁 칸)."""
    sub = _spans(cell_xml, "subList")
    if not sub:
        return cell_xml
    s, e = sub[0]
    paras = _spans(cell_xml, "p", s, e)
    if not paras:
        return cell_xml
    first = cell_xml[paras[0][0]:paras[0][1]]
    if para_id is not None:
        first = re.sub(r'(<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef=")\d+(")', rf"\g<1>{para_id}\2", first, count=1)
    new = "".join(_paragraph(first, ln, char_id) for ln in lines)
    # 바꾸는 문단에 달린 메모(시작·끝이 다 든 것)는 새 글에 다시 달아 둠(12/28 — '(인)'만 있던 칸에 이름을 넣으며 메모가 없어졌음)
    start = next((pe for ps, pe in paras if _sq(_text(cell_xml[ps:pe]))), paras[0][1]) if keep_first else paras[0][0]
    for begin, end in _memo_ctrls(cell_xml[start:paras[-1][1]]):
        new = re.sub(r"<(?:[\w.-]+:)?run\b[^>]*(?<!/)>", lambda m: m.group(0) + begin, new, count=1)
        at = list(re.finditer(r"</(?:[\w.-]+:)?run>", new))
        if at:
            new = new[:at[-1].start()] + end + new[at[-1].start():]
    if keep_first:  # 이름표 문단까지 둠 — 앞에 빈 문단이 있으면('' / '  주요 이력(연혁)', 11/18 봉평) 첫 글 문단까지
        upto = next((pe for ps, pe in paras if _sq(_text(cell_xml[ps:pe]))), paras[0][1])
        return cell_xml[:upto] + new + cell_xml[paras[-1][1]:]
    return cell_xml[:paras[0][0]] + new + cell_xml[paras[-1][1]:]


# ── 이름표 → 회사정보 항목 ────────────────────────────────────
LABELS: list[tuple[tuple[str, ...], str]] = [
    (("사업자등록번호", "사업자번호"), "사업자등록번호"),
    (("법인등록번호",), "법인등록번호"),
    (("회사명", "업체명", "기업명", "상호", "법인명", "제안사명", "제안업체", "공급받는"), "회사명"),
    (("대표자", "대표이사"), "대표자"),
    (("주소", "소재지"), "주소"),
    (("전화", "TEL", "Tel"), "전화번호"),
    (("팩스", "FAX", "Fax", "fax"), "팩스번호"),
    (("홈페이지",), "홈페이지"),
    (("E-mail", "E-Mail", "e-mail", "Email", "EMAIL", "E-MAIL", "이메일", "전자우편", "전자메일"), "이메일"),  # '전자메일'(11/23 서식 29 연락처 줄)
    (("회사설립", "설립년", "설립연", "설립일", "개업"), "설립일"),
    (("자본금",), "자본금"),
    (("총직원수", "총종업원수", "종업원수", "직원수", "상시근로자수"), "종업원 수"),  # '총직원수 | 명'(11/05 사용자 요청)
    (("사업분야", "업태"), "사업분야"),
    (("면허/허가/등록증", "면허/허가/등록", "면허보유", "등록증보유"), "_licenses"),  # '면허/허가/등록 중 보유현황'(11/23 장수군 — '증'이 아니라 '중')
    (("입찰명", "입찰건명", "공고명"), "_title"),
    # 신용평가등급 확인서(11/10 경남교육청 서식 19) — 신용평가 확인서 PDF에서 읽은 값(importer.read_credit)
    (("기업신용평가등급", "기업신용등급", "신용평가등급", "신용등급"), "신용평가등급"),
    (("등급평가일", "신용평가일", "평가일자"), "신용평가 평가일"),
    (("등급유효기간", "신용등급유효기간", "신용평가유효기간"), "신용평가 유효기간"),
    (("재무결산기준", "재무기준일", "결산기준일", "재무결산기준일"), "신용평가 재무기준일"),  # 신용평가 확인서의 재무기준일(11/13 서식 13호)  # 이번 공고 이름(서식 5·6) — '사업명'은 실적증명서의 실적 이름이기도 해서 뺌
]
_SENTENCE = re.compile(r"^(?:[※*＊]|주\))|(?:다|함|음|요|것|바람|기재|작성|참조|첨부)\.?$")  # 안내 문장 — 이름표 아님
_SKIP_LABEL = re.compile(r"주민|대리인|담당자|성명$|수신|발주|휴대")  # 휴대폰 = 대리인·담당자 개인 번호


_SPLIT = ' jiilSplit="1"'  # 채우는 동안만 붙이는 칸 표시(저장 전에 지움)
_SEAL_ONLY = re.compile(r"^[(（]?(?:인|서명|서명또는인|인또는서명|직인|날인|서명또는날인|날인또는서명)[)）]?$")  # '(서명 또는 날인)'(11/23)
# 이름표 낱말은 위 LABELS 하나에서 — 따로 적으면 한쪽만 알게 됨(12/22 '전자우편'·'이메일'이 한 줄 규칙마다 달랐음)
_SPACED = lambda w: r"[  　]*".join(map(re.escape, w))
_INLINE_KEYS = ("전화번호", "팩스번호", "이메일")
_INLINE_LABELS = {w: key for words, key in LABELS if key in _INLINE_KEYS for w in words}
_INLINE_LABELS.update({"전화번호": "전화번호", "팩스번호": "팩스번호", "FAX번호": "팩스번호", "Fax번호": "팩스번호", "업태": "업태", "종목": "종목"})
# 이름표는 글자 사이 띄어쓰기를 무시하고 읽음 — '전    화 :'·'팩 스 :'(11/12 필암 — 같은 줄 '(팩스: …)'만 채우고 전화가 비었음,
# 사용자 요청 "요청서 읽을 때 띄어쓰기 제외하고 단어 읽기"). 긴 낱말부터(‘전화번호’가 ‘전화’보다 먼저)
_INLINE_LABS = "|".join([r"(?i:FAX)[  　]*번[  　]*호"] + [_SPACED(w) if re.search("[가-힣]", w) else f"(?i:{re.escape(w)})"
                        for w in sorted({w for w in _INLINE_LABELS if not w.endswith("번호") or w in ("전화번호", "팩스번호")}, key=len, reverse=True)])
_INLINE_RE = re.compile(rf"(?P<lab>{_INLINE_LABS})(?P<colon>\s*[:：])(?P<sp>[  　]*)(?=(?:{_INLINE_LABS})|$)")


# 표 밖 문단용 — 다음 이름표 앞 '(' · 끝의 ')'도 빈자리로 봄('전화번호 :      (FAX :      )', 11/05 국민안전체험관 서식 12).
# 표 칸엔 쓰지 않음 — 증명서 발급기관 칸 '기관 명 : (인) (전화 : )'처럼 다른 쪽이 적는 칸이 같은 모양이라.
_INLINE_LOOSE = re.compile(rf"(?P<lab>{_INLINE_LABS})(?P<colon>\s*[:：])(?P<sp>[  　]*)"
                           rf"(?=[(（]?\s*(?:{_INLINE_LABS})|\s*[)）]?\s*$)")


def _fill_inline(seg: str, vault, loose: bool = False) -> tuple[str, list[str]]:
    """칸 안 'TEL :      FAX :' 같은 빈 자리에 값을 넣음(11/04 제보: 제안 제출서 전화번호 칸) — 빈칸 수는 값 길이만큼 줄여 줄 모양 유지.
    loose = 표 밖 문단(괄호 안 이름표까지)."""
    done: list[str] = []
    rx = _INLINE_LOOSE if loose else _INLINE_RE

    def fill_t(m):
        body = m.group(2)

        def rep(mm):
            lab = re.sub(r"[  　]", "", mm.group("lab"))
            key = _INLINE_LABELS.get(lab) or next((v for k, v in _INLINE_LABELS.items() if k.upper() == lab.upper()), "")  # 소문자 fax·tel(11/13)
            value = _value(key, vault) if key else ""
            if not value:
                return mm.group(0)
            done.append(f"{mm.group('lab')} → {value}")
            pad = max(2, len(mm.group("sp")) - len(value) - 1) if mm.end() < len(body) else 0
            # 늘어난 너비(값 + 앞 빈칸 + 남긴 빈칸 − 원래 빈칸) — 뒤따르는 탭을 그만큼 뺌(11/13)
            grow[0] += _cjk_width(value, FILL_HEIGHT) + (0.5 + 0.5 * pad - 0.5 * len(mm.group("sp"))) * FILL_HEIGHT
            return f"{mm.group('lab')}{mm.group('colon')} {_mark(value)}" + " " * pad
        grow = [0.0]
        src = re.split(r"(<[^>]*>)", body)
        out = [x if x.startswith("<") else rx.sub(rep, x) for x in src]  # 태그(<hp:tab/> 등)는 그대로, 글 조각만
        # (11/13 사용자 지적: 입찰참가등록서류 '전화번호 : 031-…  [탭 4개](이메일 : … )'가 필요 이상 벌어져 이메일이 다음 줄로)
        # 표 밖 문단에서 값을 넣어 줄이 길어진 만큼(문단 전체), 첫 값 뒤 빈자리를 메우던 탭을 빼서 줄 길이를 원래대로
        if loose and grow[0] > 0:
            first = next((i for i, (a, b) in enumerate(zip(src, out)) if a != b), None)
            for i in range(first + 1 if first is not None else len(out), len(out)):
                tw = re.match(r'<(?:[\w.-]+:)?tab\b[^>]*\bwidth="(\d+)"', out[i])
                if tw and grow[0] > 0:
                    grow[0] -= int(tw.group(1))
                    out[i] = ""
        return m.group(1) + "".join(out) + m.group(3)
    new = _edit_t(seg, fill_t)
    if done:
        new = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", new, flags=re.S)
    return new, done


_AGENT_TEL = re.compile(r"(?P<lab>사[  　]*무[  　]*실|회[  　]*사|휴[  　]*대[  　]*(?:폰|전[  　]*화)|핸[  　]*드[  　]*폰|H[  　]*\.?[  　]*P[  　]*\.?)"
                        r"(?P<colon>[  　]*[:：])[  　]*$")


def _agent_contact(seg: str, tel: str, mob: str) -> str:
    """대리인 연락처 칸의 '사무실 :'·'휴대폰 :' 빈자리 — 사무실·회사 = 회사 전화, 휴대폰·H.P = 지정 임원 휴대폰(빈자리일 때만)."""
    def fill_t(m):
        body = re.split(r"(<[^>]*>)", m.group(2))
        for i, x in enumerate(body):
            if x.startswith("<"):
                continue
            mm = _AGENT_TEL.search(x)
            if not mm:
                continue
            value = mob if re.search(r"휴|핸|H", mm.group("lab")) else tel
            if value:
                body[i] = x[:mm.start()] + f"{mm.group('lab')}{mm.group('colon')} {_mark(value)}"
        return m.group(1) + "".join(body) + m.group(3)
    new = _edit_t(seg, fill_t)
    if new != seg:
        new = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", new, flags=re.S)
    return new


_GAP = r"(?:[  　]|<(?:[\w.-]+:)?fwSpace/>|<(?:[\w.-]+:)?nbSpace/>)*"
# 연락처 칸 '(회사)☎ / (H. P)☎'(11/18 봉평 서식 8 대표자 선임계) — 회사 = 회사 전화, H.P = 대표자 휴대폰(11/16 '휴대폰' 칸 규칙과 같음)
_MARKS = [(re.compile(rf"(\({_GAP}회{_GAP}사{_GAP}\){_GAP}(?:☎|☏|TEL|Tel|전화)?)(?:[  　]*)(?=</(?:[\w.-]+:)?t>)"), "전화번호"),
          (re.compile(rf"(\({_GAP}H{_GAP}\.?{_GAP}P{_GAP}\.?{_GAP}\){_GAP}(?:☎|☏)?)(?:[  　]*)(?=</(?:[\w.-]+:)?t>)"), "대표자 휴대폰"),
          (re.compile(rf"(\({_GAP}(?:휴{_GAP}대{_GAP}(?:폰|전{_GAP}화)|핸{_GAP}드{_GAP}폰){_GAP}\){_GAP}(?:☎|☏)?)(?:[  　]*)(?=</(?:[\w.-]+:)?t>)"), "대표자 휴대폰")]
# 한 칸 '  자본금                       매출액'(쌍점 없음, 11/18 봉평 서식 12) — 자본금만 이름표 바로 뒤에, 빈칸은 값 너비만큼 줄임
# 매출액은 채우지 않음(11/18 사용자 결정 — 회사 자료에 항목이 없고 자동 기입 대상에서 뺌)
_MONEY_LABS = [(re.compile(rf"(자{_GAP}본{_GAP}금)([  　]{{2,}}|(?=</(?:[\w.-]+:)?t>))"), "자본금")]


def _fill_marks(seg: str, vault) -> tuple[str, list[str]]:
    """쌍점 없이 칸 안에 놓인 이름표 뒤에 값 — 연락처 '(회사)☎'·'(H.P)☎', '자본금   매출액'. 값이 없으면 그대로."""
    flat = _sq(_text(seg))
    done: list[str] = []
    marks = _MARKS if re.fullmatch(r"(?:\((?:회사|H\.?P\.?|휴대폰|휴대전화|핸드폰)\)(?:☎|☏|TEL|Tel|전화)?)+", flat) else []
    # 이름표 '자 본 금'만 있는 칸은 값이 오른쪽 칸에 따로 들어감 — 매출액과 한 칸에 같이 놓인 모양에서만(11/20 사용자 지적:
    # 일반현황 '자 본 금 | 375,000,000원'에서 이름표 칸에도 금액이 들어감)
    money = _MONEY_LABS if re.fullmatch(r"(?:자본금|매출액)+", flat) and "매출액" in flat else []
    for rx, key in marks + money:
        value = _value(key, vault)
        if not value:
            continue
        def put(mm, value=value, key=key):
            done.append(f"{key} → {value}")
            gap = mm.group(2) if mm.lastindex and mm.lastindex >= 2 else ""
            pad = max(3, len(gap) - len(value) - 1) if gap else 0
            return f"{mm.group(1)} {_mark(value)}" + " " * pad
        seg, n = rx.subn(put, seg, count=1)
    if done:
        seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
    return seg, done


def _masked(v: str) -> str:
    """주민등록번호는 앞 6자리 + 뒷자리 첫 숫자만 — 나머지는 '*'(11/04 사용자 요청, 11/24 '뒷자리 첫 숫자도 나와야 함').
    뒷자리 첫 글자를 모르면(원본부터 가려진 번호) '*' 일곱 개."""
    m = re.search(r"(\d{6})\s*-?\s*([\d*Xx])[\d*Xx]{6}", v or "")
    if not m:
        return ""
    return f"{m.group(1)}-{m.group(2) if m.group(2).isdigit() else '*'}******"


def _birth(v: str) -> str:
    """주민등록번호 앞 6자리 → '1965. 03. 12.'(올해 두 자리보다 크면 1900년대). 번호가 없으면 빈 글자."""
    m = re.search(r"(\d{2})(\d{2})(\d{2})\s*-?\s*[\d*Xx]{7}", v or "")
    if not m or not (1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31):
        return ""
    yy = int(m.group(1))
    century = 2000 if yy <= date.today().year % 100 else 1900
    return f"{century + yy}. {m.group(2)}. {m.group(3)}."


def _sealed_name_row(cells: list[Cell], name: Cell) -> bool:
    """'성 명' 칸과 같은 줄에 도장 칸이 있고 같은 표에 상호·업체명 칸이 있는 회사 서명 표인지. 대리인·담당자 쪽 표는 아님."""
    return any(o.row == name.row and o is not name and _SEAL_ONLY.match(_sq(o.text)) for o in cells) \
        and any(_label_key(o.text) == "회사명" for o in cells) \
        and not any(re.search(r"대리인|담당|작성자|확인자|수임", _sq(o.text)) for o in cells)


def _pledge_affiliation(cell: Cell, cells: list[Cell], by_pos: dict) -> bool:
    """'소 속 / 주 소 / 대 표 자 (서명)' 작은 서명 표의 '소 속'(서약자 표의 '기 관 명'도) = 회사명(12/30 사용자).
    대리인·사람별 칸(성명·직위·생년월일)이 있는 표는 아님."""
    lab = _sq(cell.text).rstrip(":：")
    if lab not in ("소속", "기관명") or len({c.row for c in cells}) > 5 \
            or lab == "기관명" and not any(_sq(c.text) == "서약자" for c in cells) \
            or any(re.search(r"대리|성명|직위|직급|생년월일", _sq(c.text)) for c in cells):
        return False
    for c in cells:
        if _sq(c.text).rstrip(":：") == "대표자":
            right = by_pos.get((c.row, c.col + c.colspan))
            if right is not None and _SEAL_ONLY.match(_sq(right.text)):
                return True
    return False


def _sign_table(cells: list[Cell], by_pos: dict) -> bool:
    """작은 서명 표 — '대표 | (인)' 줄이 있는 5줄 이하 표(11/18 봉평 '제출일 / 기관명 / 대표 (인)')."""
    if len({c.row for c in cells}) > 5:
        return False
    for c in cells:
        if _sq(c.text) == "대표":
            right = by_pos.get((c.row, c.col + c.colspan))
            if right is not None and _SEAL_ONLY.match(_sq(right.text)):
                return True
    return False


# 이름표 낱말 바로 뒤 '의 …'(꾸밈말 — 뜻은 뒤 낱말: '제안업체의 유동비율'·'업체의 부채비율', 11/27 사용자 지적). '…의 명칭·이름·상호'는 그대로 그 낱말
_POSSESSIVE = re.compile(r"의(?!명칭|이름|상호|명$|명\()\S")


def _none_rule_text(text: str):
    """'해당 사항이 없을 경우 "해당 없음" 기재'·'해당사항이 없으면 “해당 없음” 표기'·'“해당 없음”을 기재' 안내."""
    return re.search(r"(?:없을|없는|없으면|없을\s*시).{0,12}?(?:경우|때|면|시)?.{0,40}?해당\s*(?:사항\s*)?없음", text, re.S) \
        or re.search(r"[\"“”'‘’「]\s*해\s*당\s*(?:사\s*항\s*)?없\s*음\s*[\"“”'‘’」]\s*(?:을|를|으로|로|이라고|라고)?\s*(?:기재|표기|기입|작성|적)", text)


def _none_rule_tables(xml: str) -> set:
    """'해당 없음' 안내가 붙은 표(11/27 사용자 — 서식 하나에 안내가 있다고 그 서식의 모든 빈 표에 넣지 않게). 안내가 표 칸 안에 있으면 그 표,
    표 밖이면 바로 앞에서 끝난 표(안내 '주)'는 보통 표 아래), 앞에서 끝난 표가 없으면 바로 뒤에 시작하는 표."""
    tables = sorted(_all_tables(xml))
    out = set()
    for ts, te in tables:  # 안에 다른 표가 없는 표 — 칸 안 안내
        if not any(ts < x and y < te for x, y in tables) and _none_rule_text(_text(xml[ts:te])):
            out.add((ts, te))
    cuts = sorted({0, len(xml)} | {t[0] for t in tables} | {t[1] for t in tables})
    for a, b in zip(cuts, cuts[1:]):
        if any(x <= a and b <= y and not any(x < u and v < y for u, v in tables) for x, y in tables):
            continue  # 안쪽 표 칸 안(위에서 봄)
        if not _none_rule_text(_text(xml[a:b])):
            continue
        prev = [t for t in tables if t[1] == a]
        nxt = [t for t in tables if t[0] == b]
        if prev or nxt:
            out.add((prev or nxt)[0])
    return out


def _label_key(text: str) -> str | None:
    t = _sq(text).strip(":：")
    # 글자 수로 거르지 않음(11/13 사용자 요청 — '회사채(또는기업어음)에대한신용평가등급또는기업신용평가등급'이 16자를 넘어 빠졌음).
    # 안내 문장('※ …'·'…기재함')만 이름표가 아님
    if re.fullmatch(r"대표(?:자|이사)?(?:의)?성명", t):  # '대표자 성명 :   (인)'(11/13 위탁·수탁 서명란) — '…성명' 개인 칸 규칙보다 먼저
        return "대표자"
    if re.fullmatch(r"성명\(대표(?:자|이사)?\)", t):  # '성명(대표) :   (인)' 서명 줄 = 대표자 이름(11/16 사용자 지적 — '성명$' 개인 칸 비움 규칙에 걸려 빔)
        return "대표자"
    if re.match(r"법인등기", t):
        # '법인등기부등본(생년월일)'·'법인등기부등본 (주민등록번호)' = 법인등록번호 — '주민'이 들어 있어도 개인 번호 칸 비움 규칙보다 먼저
        # (11/13 사용자 지적: 부산 업사이클센터 서식 18 신용평가 등급확인서가 빔. 법인은 주민등록번호 자리에 법인등록번호)
        return "법인등록번호"
    if re.fullmatch(r"사업자등록번호\(주민등록번호\)", t):
        # '사업자 등록번호 (주민등록번호)'(11/18 봉평 신청인 칸) = 사업자등록번호 — 괄호 안 '주민'은 개인사업자용이라 개인 번호 칸 비움 규칙보다 먼저
        return "사업자등록번호"
    if re.fullmatch(r"(?:주민\(법인\)|법인\(주민\))등록번호\(사업자등록번호\)", t):
        # '주민(법인)등록번호 (사업자등록번호)'(11/23 봉평 서식 21 보안서약서 제안자 칸) — 회사는 법인 쪽: '법인등록번호 (사업자등록번호)'.
        # '주민'이 들어 있어도 개인 번호 칸 비움 규칙보다 먼저. 괄호 없는 '주민(법인)등록번호'만은 예전대로 비움(`test_label_keys`)
        return "_corp_biz"
    if re.fullmatch(r"주민등록번호\(법인등록번호\)", t):
        # '주민등록번호(법인등록번호) :'(11/23 서명 표 — 소속(업체명)·성명(업체인 경우 대표자)과 한 묶음) — 회사는 법인 쪽 = 법인등록번호.
        # '주민'이 들어 있어도 개인 번호 칸 비움 규칙보다 먼저
        return "법인등록번호"
    if re.fullmatch(r"연락처\(전화(?:번호)?(?:및|/|·|,|와)?(?:fax|팩스)(?:번호)?\)", t, re.I):
        # '연 락 처(전화 및 Fax) :'(11/23) — 끝말 'Fax'만 보고 팩스 칸으로 읽었음 → 전화 칸으로 보고 '전화 / 팩스'(아래 '전화번호(FAX번호)' 규칙)
        return "전화번호"
    if re.fullmatch(r"(?:회사명|업체명|기업명|상호|법인명)/(?:대표자|대표이사)(?:성명)?", t):
        return "_co_rep"  # '회사명 / 대표자 :      (인)' = '(주)지일 / 이운봉'(11/13 사용자 지적 — 회사명만 들어갔음)
    if not t or _SKIP_LABEL.search(t) or _SENTENCE.search(t):
        return None
    if re.search(r"(?:서약서|확약서|각서|계약서|확인서)(?:\([^()]*\))?$", t):
        return None  # 서식 제목 '대표자 보안 서약서' — '대표자'로 읽어 제목 뒤에 이름이 붙었음(12/30)
    if t == "수탁기관명":
        return "회사명"  # 개인정보처리 위탁 계약서의 수탁자 = 지일(12/30)
    if re.fullmatch(r"단체\(또는법인\)명|법인\(또는단체\)명|단체\(법인\)명|법인\(단체\)명|(?:단체|법인)명", t):
        return "회사명"  # 서약서 '단체(또는 법인) 명 :'(11/25 사용자 — 해남 그리다 서약서)
    if re.fullmatch(r"기관\((?:회사|업체)\)명|(?:회사|업체)\(기관\)명|기관명\((?:회사|업체)명\)", t):
        return "회사명"  # '기관(회사)명 :'(11/13 위탁·수탁 서명란) — 기관 아닌 회사 쪽은 지일
    if re.fullmatch(r"(?:입찰)?(?:\(제안\)|제안)?공고(?:\(지명\))?번호|입찰공고(?:\(지명\))?|입찰\((?:지명|제안)\)공고(?:번호)?|입찰공고\((?:지명|제안)\)", t):  # '입찰공고 | 제2026- 호'(11/13 제천)  # '입찰공고(지명)번호'·'입찰공고번호'(서식 2·6)·'입찰(제안)공고번호'(11/10 경남교육청)
        return "_notice_no"
    if t in ("기관공고번호", "발주기관공고번호", "기관공고"):
        return "_agency_no"  # '기 관 공 고 번 호 | -'(11/23 한가람 — 나라장터 번호가 아니라 기관 공고번호 '제2026-N호')
    if t in ("사무실", "사무실전화", "사무실전화번호"):  # '연락처 | 사무실 / FAX' 칸(공동수급 대표자 선임계)
        return "전화번호"
    # 법인번호·사업자번호를 함께 묻는 이름표는 낱말 순서·괄호·가운뎃점과 상관없이 둘 다(12/22 사용자 '법인(사업자)등록번호'가 빔 —
    # 순서마다 하나씩 적어 와서 빠졌음)
    both = re.sub(r"[()（）\[\]·ㆍ・･/,]|또는|및", "", t)
    if re.fullmatch(r"[□■○●❍◦•▪\-]?(?:법인(?:등록)?(?:번호)?사업자(?:등록)?|사업자(?:등록)?(?:번호)?법인(?:등록)?)번호", both):
        return "_corp_biz"
    if "사업자등록번호" in t and re.match(r"생년월일|법인등록번호|법인번호", t):
        # '생년월일(사업자등록번호)'·'법인등록번호(사업자등록번호)' — 법인은 생년월일 = 법인등록번호, 괄호 안에 사업자등록번호(11/05 사용자 요청)
        return "_corp_biz"
    # 입찰참가신청서 끝 '입찰참가 신청자: / 주소: / 계약상대자등록번호: / 대표자: (인)'(11/13 사용자 확인) —
    # 신청자 = 신청하는 회사(상호), 계약상대자등록번호 = 사업자등록번호. 대표자는 아래 줄에 따로
    if re.fullmatch(r"(?:입찰)?참가신청(?:자|인|업체)", t):
        return "회사명"
    if re.fullmatch(r"[□■○●❍◦•·]?신청기관명?", t):  # 가격제안 산출내역 '□ 신청기관명 :        (인)'(12/22 고려대 세종 서식 8)
        return "회사명"
    if re.fullmatch(r"계약상대자(?:등록)?번호", t):
        return "사업자등록번호"
    if re.match(r"법인등기", t):  # '법인등기부등본(생년월일)' = 법인등록번호(11/13 사용자 제보 — 국립아시아문화전당 서식 13호, 법인은 생년월일 = 법인등록번호)
        return "법인등록번호"
    if t in ("서약자", "서약인", "각서인", "확약자", "위임자", "위임인"):  # 위임장 끝 '위 임 자 | (인)'(11/23 한가람) · 청렴계약 이행서약서 '서 약 자 :   (인)' = 대표자 이름(11/05)
        return "대표자"
    if "전화" in t and re.search(r"전자우편|이메일|e-?mail", t, re.I):
        return "_tel_mail"  # '접수자전화(전자우편)' = 전화 + 이메일(11/11 사용자 요청 — 전화만 들어갔음)
    if t in ("인력구성현황", "인력현황", "인력구성", "인원현황", "총종사자수", "종사자수"):  # '총 종사자수'(11/27 사용자 지적 — 태백 일반현황)
        # 업체 일반현황의 '인력구성현황 | 총 명' = 회사 전체 직원 수(11/12 사용자 확인). 이름이 딱 맞을 때만 —
        # '참여인력현황'·'투입인력현황'·'기술인력현황'은 사업 투입 인력이라 안 채움
        return "종업원 수"
    for words, key in LABELS:  # 앞머리가 맞는 것 먼저('홈페이지주소'는 주소가 아니라 홈페이지)
        if any(t.startswith(w) and not _POSSESSIVE.match(t[len(w):]) for w in words):
            return key
    if "사업자등록번호" in t:
        return "사업자등록번호"
    # 이름표 안에 든 낱말 — 여럿이면 뒤에 나온 것(한국어 이름표는 끝말이 뜻: '…에대한신용평가등급또는기업신용평가등급')
    hits = [(t.rfind(w) + len(w), key) for words, key in LABELS for w in words if w in t]
    # 낱말 바로 뒤가 '의 …'면 그 낱말은 꾸밈말이고 이름표의 뜻은 뒤 낱말(11/27 사용자 지적 — 경영상태 자료 '제안업체의 유동비율 :'에
    # 회사명이 들어갔음). 그런 낱말은 이름표로 안 봄
    hits = [h for h in hits if not _POSSESSIVE.match(t[h[0]:])]
    if hits:
        return max(hits, key=lambda h: h[0])[1]
    # 괄호로 같은 뜻을 덧붙인 이름표 '영업소재지(주소)'(11/11 필암 서식 17 실적증명서) — 괄호 앞 이름으로, 안 되면 괄호 안 이름으로
    pm = re.fullmatch(r"([^()]{2,})\(([^()]{2,})\)", t)
    if pm:
        return _label_key(pm.group(1)) or _label_key(pm.group(2))
    return None


def _fmt_date(v) -> str:
    if isinstance(v, (datetime, date)):
        return f"{v.year}년 {v.month}월"
    m = re.match(r"(\d{4})[-./년\s]+(\d{1,2})", str(v))
    return f"{m.group(1)}년 {int(m.group(2))}월" if m else str(v)


_MEMO = re.compile(r'<(?:[\w.-]+:)?fieldBegin\b[^>]*\btype="MEMO"[^>]*(?<!/)>.*?</(?:[\w.-]+:)?fieldBegin>', re.S)
_MEMO_BODY = re.compile(r"<(?:[\w.-]+:)?subList\b.*</(?:[\w.-]+:)?subList>", re.S)


def _stash_memos(xml: str) -> tuple[str, list[str]]:
    """메모 글을 잠시 빼 둠(12/28 사용자 — '신청인(대표자) :      (인)'의 '(인)'에 '법인인감 날인' 메모가 달려 있어, 메모 글까지 줄의 글로
    읽고 빈 서명 줄이 아니라고 봄). 메모는 인쇄되지 않는 안내라 판단에서 빼고, 다 채운 뒤 `_unstash_memos`로 그대로 되돌림."""
    bodies: list[str] = []

    def keep(m: re.Match) -> str:
        bodies.append(m.group(0))
        return f'<memoStash n="{len(bodies) - 1}"/>'
    return _MEMO.sub(lambda f: _MEMO_BODY.sub(keep, f.group(0)), xml), bodies


def _unstash_memos(xml: str, bodies: list[str]) -> str:
    return re.sub(r'<memoStash n="(\d+)"/>', lambda m: bodies[int(m.group(1))], xml)


_CLICK = re.compile(
    r"<(?P<ns>[\w.-]+:)?run\b[^>]*>(?P<pre>(?:(?!</(?:[\w.-]+:)?run>).)*?)<(?:[\w.-]+:)?ctrl>\s*<(?:[\w.-]+:)?fieldBegin\b[^>]*\bid=\"(?P<id>\d+)\"[^>]*\btype=\"CLICK_HERE\""
    r"(?:(?!</(?:[\w.-]+:)?fieldBegin>).)*?Direction:wstring:\d+:(?P<dir>[^<]*?)\s+HelpState(?:(?!</(?:[\w.-]+:)?fieldBegin>).)*</(?:[\w.-]+:)?fieldBegin>\s*</(?:[\w.-]+:)?ctrl>"
    r"(?P<post>(?:(?!</(?:[\w.-]+:)?run>).)*?)</(?:[\w.-]+:)?run>"
    r"(?P<body>(?:(?!fieldEnd).)*?)"
    r"<(?P=ns)?run\b(?P<eattr>[^>]*)>(?P<epre>(?:(?!</(?:[\w.-]+:)?run>).)*?)<(?:[\w.-]+:)?ctrl>\s*<(?:[\w.-]+:)?fieldEnd\b[^>]*\bbeginIDRef=\"(?P=id)\"[^>]*/>\s*</(?:[\w.-]+:)?ctrl>",
    re.S)


def _drop_click_here(xml: str, title: str = "") -> tuple[str, int]:
    """누름틀(CLICK_HERE) 안에 안내 글만 든 자리(11/23 한가람 재개관전 제안요청서 — 보안서약서 값 칸 '회사명'·'주소'·'대표자'·'생년월일',
    서명 줄 '서약자 [서약자성명] 인(사용인감)', 위임장 본문 '“ 공고명을 기입하세요 ”', 붉은 기울임 글씨)는 누름틀째 지움 — 그러면 빈 칸·빈자리로 보여
    다른 칸처럼 채워짐(사용자 '붉은 글씨 제거하고 적정 값으로 대체'). 공고명 안내 자리는 그 자리에 공고명. 안내 글이 아닌 값이 든 누름틀은 그대로.
    돌려줌: (새 xml, 지운 누름틀 수)."""
    count = 0

    def sub(m: re.Match) -> str:
        nonlocal count
        guide = _sq(m.group("dir"))
        inner = _sq(re.sub(r"<[^>]+>", "", re.sub(r"<(?:[\w.-]+:)?ctrl>.*?</(?:[\w.-]+:)?ctrl>", "", m.group("body"), flags=re.S)))
        if not guide or inner != guide:
            return m.group(0)
        count += 1
        ns = m.group("ns") or ""
        head = re.match(r"<[^>]+>", m.group(0)).group(0)
        fill = ""
        if title and re.search(r"공고명|사업명|용역명|입찰건명|건명", guide):
            fill = f"<{ns}t>{_mark(title)}</{ns}t>"
        # 누름틀 앞 글(pre)·뒤 글(post)·끝 표시 뒤 글은 그대로 둠
        return f"{head}{m.group('pre')}{fill}{m.group('post')}</{ns}run><{ns}run{m.group('eattr')}>{m.group('epre')}"
    while True:  # 한 run에 누름틀 끝·다음 누름틀 시작이 같이 있으면('서약월 … 월 [서약일]') 한 번에 안 잡혀서 다시
        before = count
        xml = _CLICK.sub(sub, xml)
        if count == before:
            return xml, count


def _held_licenses() -> list[str]:
    """고른 회사 보유 자격 파일(+ 서류 폴더 등록증 PDF로 더한 것)의 등록 업종 이름 — 같은 이름은 한 번."""
    try:
        import json

        from nego.regcert import apply as apply_cert

        from .company import current, held_file
        from .g2b import _nego_config

        cfg = _nego_config()
        if not cfg:
            return []
        held = apply_cert(json.loads((cfg / held_file()).read_text(encoding="utf-8")), current())
    except Exception:  # noqa: BLE001 — 못 읽으면 비움
        return []
    return [str(e.get("name") or "").strip() for e in held.get("heldIndustries", []) if str(e.get("name") or "").strip()]


def _value(key: str, vault) -> str:
    if key == "대표자 휴대폰":
        # (11/20 사용자 요청) 대표님 개인 번호는 어느 서식에도 넣지 않음 — 위임장 대표자 연락처·'(H.P)☎'·'휴대폰' 칸 모두 회사 전화
        # (11/16·11/18 'QUANT_REP_MOBILE = 대표자 휴대폰'을 대체, .env 값은 읽어도 안 씀)
        # (11/24 사용자 결정) 그리다도 지일과 완전히 같은 기입 규칙 — 회사별 예외 없음
        return _value("전화번호", vault)
    if key == "_co_rep":
        co, rep = _value("회사명", vault), _value("대표자", vault)
        return f"{co} / {rep}" if co and rep else co or rep
    if key == "_corp_biz":
        corp, biz = vault.info.get("법인등록번호", ""), vault.info.get("사업자등록번호", "")
        return f"{corp} ({biz})" if corp and biz else corp or biz
    if key == "_licenses":
        names = [str(d.get("서류 이름") or "") for d in vault.docs
                 if d.get("서류 이름") and str(d.get("상태") or "") != "재발급"
                 and re.search(r"자격|직접생산|면허|등록|신고", str(d.get("서류 종류") or "") + str(d.get("서류 이름") or ""))]
        # 서류상태 시트가 없는 회사(그리다 — 폴더 서류만)는 보유 자격 파일의 등록 업종으로(11/25 사용자 — '면허/허가/등록증 보유현황'이 빔)
        return ", ".join(dict.fromkeys(names or _held_licenses()))
    if key == "_tel_mail":  # '031-000-0000 (mail@…)', 이메일이 없으면 전화만
        tel, mail = _value("전화번호", vault), _value("이메일", vault)
        return f"{tel} ({mail})" if tel and mail else tel or mail
    if key == "사업분야":
        return vault.info.get("사업분야") or vault.info.get("종목") or vault.info.get("업태") or ""
    if key in ("신용평가 평가일", "신용평가 유효기간", "신용평가 재무기준일"):  # '2026-06-16' → '2026. 06. 16.'
        d = str(vault.info.get(key) or "")
        m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", d)
        return f"{m.group(1)}. {m.group(2)}. {m.group(3)}." if m else d
    v = vault.info.get(key, "")
    if not v and key in ("전화번호", "팩스번호"):  # 회사정보 시트 항목 이름이 '대표전화'·'TEL'·'FAX' 등이어도
        words = ("전화", "TEL", "연락처") if key == "전화번호" else ("팩스", "FAX")
        v = next((str(x) for k, x in vault.info.items() if x and any(w in k.upper() for w in words)
                  and not re.search(r"휴대|담당|팩스|FAX" if key == "전화번호" else r"휴대|담당", k.upper())), "")
    if key == "설립일" and v:
        return _fmt_date(v)
    if key == "종업원 수" and v:  # '18'·'18명'·'18 명' → '18명'
        n = re.search(r"\d[\d,]*", v)
        return f"{n.group(0)}명" if n else v
    if key == "자본금" and v and re.fullmatch(r"[\d,]+", v):
        return f"{int(v.replace(',', '')):,}원"
    return v


_UNIT_MUL = {"명": 1, "원": 1, "천원": 10 ** 3, "만원": 10 ** 4, "백만원": 10 ** 6, "천만원": 10 ** 7, "억원": 10 ** 8}


def _won(v) -> int | None:
    """'500,000,000'·'500000000원'·'5억원'·'5억 2천만원' → 원 단위 정수. 못 읽으면 None."""
    t = re.sub(r"[\s,]", "", str(v or ""))
    if re.fullmatch(r"\d+원?", t):
        return int(t.rstrip("원"))
    m = re.fullmatch(r"(?:(\d+(?:\.\d+)?)억)?(?:(\d+(?:\.\d+)?)천만)?(?:(\d+(?:\.\d+)?)백만)?(?:(\d+(?:\.\d+)?)만)?원?", t)
    if not m or not any(m.groups()):
        return None
    return int(sum(float(x or 0) * u for x, u in zip(m.groups(), (10 ** 8, 10 ** 7, 10 ** 6, 10 ** 4))))


def _unit_slot(seg: str, key: str, vault) -> tuple[str, str] | None:
    """단위 글자가 미리 적힌 값 칸 '   명 (상근직 만 해당)'·'백만원'(11/20 사용자 제보 — 일반현황 직원 수·자본금이 빔) —
    칸 맨 앞 단위 바로 앞에 숫자만 넣음(뒤 안내 글은 그대로). 칸에 숫자가 이미 있거나 값이 없으면 None."""
    if re.search(r"\d", _text(seg)):
        return None
    m = re.search(r"(<(?:[\w.-]+:)?t\b[^>/]*>)([  \u3000]*)(명|백\s*만\s*원|천\s*만\s*원|천\s*원|만\s*원|억\s*원|원)", seg)
    if not m or _sq(_text(seg[:m.start()])):
        return None
    unit = re.sub(r"\s", "", m.group(3))
    if key == "종업원 수":
        if unit != "명":
            return None
        n = re.search(r"\d[\d,]*", str(vault.info.get(key) or ""))
        num = n.group(0) if n else ""
    else:
        won = _won(vault.info.get(key)) if unit != "명" else None
        if won is None:
            return None
        q = won / _UNIT_MUL[unit]
        num = f"{int(q):,}" if q == int(q) else f"{q:,.2f}".rstrip("0").rstrip(".")
    if not num:
        return None
    seg = seg[:m.end(1)] + _mark(num) + ("" if unit == "명" else " ") + seg[m.end(2):]
    return re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S), f"{num} {unit}"


def _money(v) -> str:
    try:
        return f"{int(float(v)):,}"
    except (TypeError, ValueError):
        return ""


def _period(t: dict) -> str:
    def d(x):
        if isinstance(x, (datetime, date)):
            return f"{x:%Y.%m.%d}"
        return str(x or "")[:10].replace("-", ".")
    a, b = d(t.get("계약일")), d(t.get("준공일"))
    return f"{a}~{b}" if a and b else (a or b)


def _amount(t: dict, head: str) -> str:
    """금액 — 머리글 단위(백만원·천원)와 상관없이 원 단위 전체 금액, 절사 없이(11/05 사용자 요청 — 단위는 담당자가 고침)."""
    v = t.get("인정 금액(원)") or t.get("계약금액(원)")
    try:
        v = float(v)
    except (TypeError, ValueError):
        return ""
    return _in_unit(v, head)


def _in_unit(v: float, head: str) -> str:
    return f"{int(round(v)):,}"


def _alone(t: dict) -> str:
    share = t.get("지분율(%)")
    try:
        share = float(share)
    except (TypeError, ValueError):
        return "단독"  # 지분율 칸이 비면 단독으로 봄(공사수주현황엔 공동 표시 없음 — 공동이면 회사 자료에 지분율)
    return "단독" if share >= 100 else f"공동({share:g}%)"


def _proof(t: dict, h: str) -> str:
    # '증빙 번호'·'증빙 페이지'는 첨부 서류의 쪽 번호라 담당자가 적음 — 비움(11/13 별지서식 3). 같은 표의 '비고'도 이 열이 가져가 비게 됨
    if re.search(r"번호|페이지|쪽", h):
        return ""
    return str(t.get("증빙 파일 이름") or "")


_TRACK_COLS = [  # 실적집계표 머리글 낱말 → 값(t, 머리글)
    (("연번", "순번"), None),  # 줄 번호 — 따로 채움
    (("사업명", "용역명", "공사명", "계약명", "건명"), lambda t, h: str(t.get("사업명") or "")),
    (("수행기간", "계약기간", "사업기간", "기간"), lambda t, h: _period(t).replace("~", "~\n", 1)),
    # 분야 '전시·체험'은 '·' 뒤에서 줄을 나눔 — 좁은 칸에서 '전시·체' / '험'처럼 낱말 가운데가 잘리지 않게(11/12 사용자 요청)
    (("사업개요", "내용", "분야"), lambda t, h: re.sub(r"\s*·\s*", "·\n", str(t.get("분야") or "")).strip()),
    (("계약금액", "금액", "실적액", "도급액", "도급)액", "납품액"), _amount),
    (("준공", "완료일", "년월일"), lambda t, h: _fmt_ymd(t.get("준공일"))),  # '납품(준공)년 월 일'(11/05 국민안전체험관 서식 7)
    (("발주기관", "발주처", "발주자"), lambda t, h: str(t.get("발주기관") or "")),
    (("단독", "공동"), lambda t, h: _alone(t)),
    (("구분", "업무"), lambda t, h: (str(t.get("업무") or "") + (f" (지분 {t.get('지분율(%)')}%)" if t.get("지분율(%)") not in (None, "", 100, 100.0) else "")).strip()),
    (("증빙", "비고"), _proof),
]


def _co_other() -> bool:
    """지일이 아닌 회사(그리다 등) 서식을 채우는 중인지."""
    from . import company as co_mod

    return co_mod.current() != co_mod.DEFAULT


def _note_only(text: str) -> bool:
    """'※ 간략하게 기재'처럼 작성 안내만 적힌 칸(11/18 봉평 서식 16 — 실적 표 아래 큰 빈 줄의 사업개요 칸)."""
    t = _sq(text)
    return t.startswith("※") and len(t) <= 30


def _bare_head(h: str) -> str:
    """머리글에서 괄호 덧붙임을 뺀 글 — '①사업(공사)명' → '①사업명'(12/22 서식 5호)."""
    return re.sub(r"\([^()]*\)", "", h)


_TOP_NOTE = re.compile(r"최대실적")  # 금액이 가장 큰 실적 줄에 서식이 미리 적어 둔 비고

# 비고가 아니라 '구분' 칸에 '①최대실적 (1건)'이라 적은 줄도 가장 큰 실적 자리(12/31 사용자 제보 — 연도순이라 작은 실적이 들어감)
_TOP_ROW = re.compile(r"[①-⑳]?최대실적(\(1건\))?")


def _fill_tracks(xml: str, cells: list[Cell], tracks: list[dict], rep: FillReport) -> list[tuple[Cell, list[str], bool]]:
    rows: dict[int, list[Cell]] = {}
    for c in cells:
        rows.setdefault(c.row, []).append(c)
    edits = []
    for r in sorted(rows):
        heads = [_bare_head(_sq(c.text)) for c in rows[r]]
        if not (any(re.search(r"사업명|용역명|공사명|계약명", h) for h in heads)  # '①계약명'(11/13 별지서식 3 유사사업실적)
                and any(re.search(r"금액|도급\)?액|납품액|실적액", h) for h in heads)):
            continue
        colmap, headtext, no_col = {}, {}, None
        for c in rows[r]:
            h = _sq(c.text)
            headtext[c.col] = h
            for words, fn in _TRACK_COLS:
                if any(w in h or w in _bare_head(h) for w in words):
                    if fn is None:
                        no_col = c.col
                    elif fn not in colmap.values() and not (words[0] == "발주기관" and _co_other()):
                        # 그리다 등 다른 회사는 발주처 칸을 비움(11/25 사용자 — 실적은 사업명·사업기간·계약금액·업무수행내용·공동수행 여부만;
                        # 사업 폴더 문서에서 읽은 발주기관이 문장 조각으로 들어갔음). 지일은 예전대로 발주기관
                        colmap[c.col] = fn
                    break
        amount_head = next((headtext[k] for k, fn in colmap.items() if fn is _amount), "")

        def empty(line):  # 빈 줄 — 연번 칸에 번호만 미리 적힌 줄도 빈 줄(11/04 당진 '1'), '※ 간략하게 기재' 안내만 있는 칸도(11/18 봉평 서식 16)
            return all(c.blank or _note_only(c.text) or c.rowspan > 1 or _TOP_ROW.fullmatch(_sq(c.text))  # 세로로 합친 머리 칸('수행실적')은 첫 줄에도 실적을 넣음(12/21)
                       or (c.col in (no_col, line[0].col) and re.fullmatch(r"\d+\.?", _sq(c.text))) for c in line)

        def is_total(line):
            f = _sq(line[0].text)
            return "누계" in f or "합계" in f or f == "계"

        later = sorted(k for k in rows if k > r)
        slots = sum(1 for k in later if not is_total(rows[k]) and empty(rows[k]))
        queue = list(tracks)
        if 0 < slots < len(queue):  # 줄이 모자라면 금액 큰 것부터 줄 수만큼 고르고 순서는 그대로(연도순)
            amt = lambda t: float(t.get("인정 금액(원)") or t.get("계약금액(원)") or 0)
            keep = {id(t) for t in sorted(queue, key=amt, reverse=True)[:slots]}
            rep.overflow_names = [str(t.get("사업명") or "") for t in queue if id(t) not in keep]
            rep.overflow += len(queue) - slots
            queue = [t for t in queue if id(t) in keep]
        # 비고에 '최대실적'이 미리 적힌 줄이 있으면 그 줄엔 금액이 가장 큰 실적, 나머지는 원래 순서(연도순) — 12/22 서식 5호
        amt = lambda t: float(t.get("인정 금액(원)") or t.get("계약금액(원)") or 0)
        top_row = next((k for k in later if not is_total(rows[k]) and empty(rows[k])
                        and any(_TOP_ROW.fullmatch(_sq(c.text)) for c in rows[k])), None)
        top = None
        if top_row is not None and queue:
            top = max(queue, key=amt)
            queue = [t for t in queue if t is not top]
        tracks = ([top] if top else []) + queue
        n = 0
        totals = []
        group = 0.0  # 지난 소계 줄 뒤에 넣은 실적 금액
        amount_col = next((k for k, fn in colmap.items() if fn is _amount), None)
        span = next((c.colspan for c in rows[r] if c.col == amount_col), 1)
        for rr in later:
            line = rows[rr]
            # '①소계 | 원' · '소 계'(12/29·12/31 사용자 — 사업수행 실적 집계표): 그 묶음에 넣은 실적의 합을 금액 열에.
            # 금액 열 안에 놓인 '소계 | 금액'(12/22 서식 5호)은 아래 합계 줄에서 따로 채움
            sub = next((c for c in line if re.fullmatch(r"[①-⑳]?소계", _sq(c.text))
                        and amount_col is not None and c.col + c.colspan <= amount_col), None)
            if sub is not None:
                units = ("원", "천원", "백만원")
                value = next((c for c in line if amount_col <= c.col < amount_col + span), None)
                if value is None:
                    value = next((c for c in line if c.col == sub.col + sub.colspan and _sq(c.text) in units), None)
                if group and value is not None and (value.blank or _sq(value.text) in units):
                    edits.append((value, [_in_unit(group, amount_head)], False))
                    rep.one_line.add(value.start)
                group = 0.0
                continue
            if is_total(line):  # 실적누계·계 줄 — 실적을 다 넣은 뒤 채움(표 위쪽에 있어도)
                totals.append(line)
                continue
            if rr == top_row and top is not None:
                t = top
            elif not queue or not empty(line) or (top is not None and rr == top_row):
                continue
            else:
                t = queue.pop(0)
            n += 1
            group += float(t.get("인정 금액(원)") or t.get("계약금액(원)") or 0)
            for c in line:
                if _TOP_NOTE.fullmatch(_sq(c.text)):
                    continue
                if c.col == no_col and c.blank:
                    edits.append((c, [str(n)], False))
                elif c.col in colmap and (v := colmap[c.col](t, headtext.get(c.col, ""))):
                    # 사업기간 '2021.01.15~2021.12.15'은 '~' 뒤에서 줄을 나눔 — 좁은 칸에서 연도 중간이 잘리지 않게(11/12 사용자 요청)
                    edits.append((c, v.split("\n"), False))
                    # 금액·사업기간은 줄마다 한 줄에 — 칸이 좁으면 글자를 줄임. 넓힐 땐 금액 열이 먼저라 줄어드는 건 사업기간 쪽(11/12 사용자 요청)
                    if colmap[c.col] is _amount or "~\n" in v:  # 원 단위 전체 금액이 좁은 칸에서 두 줄로 잘리지 않게(11/12)
                        rep.one_line.add(c.start)
            rep.rows += 1
        total = sum(float(t.get("인정 금액(원)") or t.get("계약금액(원)") or 0) for t in tracks[:n])
        unit = "원"  # 금액은 늘 원 단위 전체(11/05)
        labels = [_sq(line[0].text) for line in totals]
        # '누계금액' / '누계건수' 줄이 따로 있으면 줄마다 제 값만 — 건수 줄엔 건수, 금액 줄엔 금액(12/21 사용자: 둘 다 같은 값이 중복 기재됐음)
        split = any("건수" in x for x in labels) and any("금액" in x for x in labels)
        for line in totals if n else []:
            label = _sq(line[0].text)
            # '소계 | 금액' / '누계 | 금액' — 금액 머리 칸 아래에 줄 이름과 값 칸이 나란한 모양(12/22 서식 5호). 소계는 최대실적을 뺀 합
            sub = next((c for c in line if _sq(c.text) in ("소계", "누계")
                        and amount_col is not None and amount_col <= c.col < amount_col + span - 1), None)
            if sub is not None:
                value = next((c for c in line if c.col == sub.col + sub.colspan and c.col < amount_col + span), None)
                kind = _sq(sub.text)
                if value is not None and value.blank and (kind == "누계" or top is not None):
                    part = total - (amt(top) if kind == "소계" else 0)
                    edits.append((value, [_in_unit(part, amount_head)], False))
                    rep.one_line.add(value.start)
                continue
            for c in line:
                h = headtext.get(c.col, "")
                if _sq(c.text).startswith("총실적금액"):  # '총 실적 금액 :   백만원' 한 칸(11/04 당진)
                    edits.append((c, [f"총 실적 금액 : {_in_unit(total, amount_head)} {unit}"], False))
                elif _sq(c.text) == "건":  # '실적 누계 | 건 | 천원' 줄(11/05 국민안전체험관 서식 7)
                    edits.append((c, [f"{n}건"], False))
                elif re.fullmatch(r"건/(?:천원|백만원|원)", _sq(c.text)):
                    # '계 | 건 / 천 원' 한 칸(11/23 사용자 지적: 장수군 유사용역 실적표 — 계 줄이 비었음). 건수와 합계 금액을 한 칸에,
                    # 금액은 다른 줄처럼 원 단위 숫자만(11/12 '합계도 숫자만 — 다른 줄과 같게')
                    edits.append((c, [f"{n}건 / {_in_unit(total, amount_head)}"], False))
                    rep.one_line.add(c.start)
                elif _sq(c.text) in ("원", "천원", "백만원"):  # 합계도 숫자만 — 다른 줄과 같게(11/12 사용자 요청)
                    edits.append((c, [_in_unit(total, amount_head)], False))
                    rep.one_line.add(c.start)
                elif "기간" in h and c.blank:
                    if not split:
                        edits.append((c, [f"{n}건"], False))
                elif "금액" in h and c.blank:
                    if split and "건수" in label:
                        edits.append((c, [f"{n}건"], False))
                    else:
                        edits.append((c, [_in_unit(total, amount_head)], False))
                        rep.one_line.add(c.start)
        rep.overflow += len(queue)
        break  # 표 하나에 한 번
    return edits


# 지일이 아닌 쪽이 적는 칸 — 장비 공급확약서의 발행자(제조사·공식 수입원) 등(11/04 서식 28: 지일 정보가 들어가 '스스로 확약'이 됨)
_OTHER_PARTY = re.compile(r"발행자|제조사|수입원|공급자|총판|발급기관|증명기관|확인기관|증명서발급"  # 증명서 발급기관(실적증명서 — 발주처가 적음, 11/13)
                          # 공동수급 구성원 줄(11/23 사용자: '공동참여자는 공동수급 대상 — 대표업체 표에만 값') — 제안 참가 신청서 '대표사 / 공동 참여자 / 공동 참여자'
                          r"|^공동참여(?:자|사|업체)|^공동수급체(?:구성원)?$|^참여(?:회사|업체|사)(?:명단)?$|^공동수급(?:인|자|사|업체)$|^공동이행(?:자|사|업체)|^구성원(?:사|업체)?$")


def _other_rows(cells) -> set[int]:
    """줄 머리(첫 칸)가 다른 쪽(발행자·제조사·증명서 발급기관 등)인 줄 — 세로로 합친 머리 칸이면 덮는 줄 모두(11/13)."""
    return {r for c in cells if c.col == 0 and _OTHER_PARTY.search(_sq(c.text)) for r in range(c.row, c.row + max(1, c.rowspan))}


# 점검표·체크리스트 머리글(11/13 사용자 요청: 보안 점검표 '- 인터넷 전화 보안' 옆 '적용' 칸에 지일 전화번호가 들어감 —
# 낱말만 보지 말고 표 머리글을 먼저 볼 것). 이 머리글 아래 열엔 회사 정보를 넣지 않음.
_CHECK_HEAD = re.compile(r"(?:부분|미)?적용(?:계획|결과|여부)?|해당(?:사항)?없음|해당여부|여부|예|아니오|준수|미준수|"
                         r"이행|미이행|확인|점검(?:결과)?|[OX○×]|적합|부적합|비고|사유")
# 목록 줄 머리표('- 인터넷 전화 보안'·'ｏ 국정원 검증필…') — 항목 이름이지 회사 정보 이름표가 아님
_LIST_ITEM = re.compile(r"\s*(?:[-–·•▪]|[oｏ○◦ㅇ□■※]\s)\s*\S")


def _check_cols(cells: list[Cell]) -> set[int]:
    """표 위쪽 머리글 줄(첫 3줄)에서 점검 머리글('적용·미적용·해당없음·여부…')이 덮는 열 번호."""
    out: set[int] = set()
    top = min((c.row for c in cells), default=0)
    for c in cells:
        if c.row <= top + 2 and _CHECK_HEAD.fullmatch(_sq(c.text) or "-"):
            out.update(range(c.col, c.col + c.colspan))
    return out


# 수량·금액·기간 머리글(11/13 사용자 지적: 수행경험(실적) 표 '구분 | 건수 | 총 계약금액 | 비고' — 구분 칸 '…홈페이지 … 실적'의
# '홈페이지' 낱말만 보고 '건수' 칸에 지일 누리집 주소를 넣음). 이 머리글 아래 열엔 같은 성격의 값(자본금·매출액·인원 등)만 넣음.
_QTY_HEAD = re.compile(r"(?:총)?(?:계약|사업|수주|실적)?(?:건수|금액|액)|점수|배점|평점|자기평점|기간|(?:시작|종료|계약|준공)?일자|날짜|"
                       r"비율|지분율?|인원수?|수량|횟수|개수|실적|연도|년도")
_QTY_KEY = re.compile(r"자본금|종업원 수|설립일|신용평가")


def _qty_cols(cells: list[Cell]) -> set[int]:
    """표 위쪽 머리글 줄(첫 3줄)에서 수량·금액·기간 머리글('건수·총 계약금액·점수…')이 덮는 열 번호."""
    out: set[int] = set()
    top = min((c.row for c in cells), default=0)
    for c in cells:
        if c.row <= top + 2 and _QTY_HEAD.fullmatch(re.sub(r"\(.*?\)", "", _sq(c.text)) or "-"):
            out.update(range(c.col, c.col + c.colspan))
    return out


def _row_group(cells: list[Cell], c: Cell) -> str | None:
    """c 왼쪽에서 세로로 여러 줄을 묶은 머리 칸이 '대표자'면 '대표자', '대리인·수임인'이면 '대리인'(위임장·신청서)."""
    for o in cells:
        if o is c or o.rowspan < 2 or o.col >= c.col or not (o.row <= c.row < o.row + o.rowspan):
            continue
        # 괄호 덧붙임은 떼고 봄 — '대표자 (법인)'(11/23 사용자 지적: 창원산업진흥원 위임장 대표자 연락처가 빔)
        t = re.sub(r"[(（][^)）]*[)）]$", "", _sq(o.text)) or _sq(o.text)
        if re.fullmatch(r"(?:입찰|신청|제안|응모)?(?:대표자|대표이사)|위임자|위임인", t):  # '입찰 대표자'(11/10 경남교육청 위임장)
            return "대표자"
        if re.fullmatch(r"(?:응모|입찰|신청|제안)자[(（](?:대표자|대표이사)[)）]", _sq(o.text)):
            return "대표자"  # '응모자(대표자)'(11/25 해남 제안응모 대표자 선임계 — 주민등록번호가 빔)
        if re.fullmatch(r"대리인|수임인|위임받는자|위임받은자|피위임인", t):
            return "대리인"
        if re.fullmatch(r"신청인|신청자|증명신청인|제출자", t):
            return "신청인"
    return None


def _column_heads(cells: list[Cell], by_pos: dict) -> dict[int, Cell]:
    """이름표가 가로로 늘어선 줄 + 바로 아래 빈 값 줄('대표자 | 성 명 | 생년월일 | 전화번호(회사) : / __ | __ | __') — {이름표 칸 시작: 아래 값 칸}.
    왼쪽에 세로로 묶은 머리 칸(대표자·연락처 등)이 두 줄을 함께 덮을 때만(실적·하도급 업체 목록처럼 머리 줄 아래 빈 줄이 여럿인 표는 안 건드림).
    (11/23 사용자 지적: 풍납동토성 서식 29 사업설명회 참가 신청서 — 값 줄은 비고 '전화번호(회사) :' 이름표 칸에 번호가 붙음)"""
    lines: dict[int, list[Cell]] = {}
    for c in cells:
        lines.setdefault(c.row, []).append(c)
    out: dict[int, Cell] = {}
    for r, line in lines.items():
        heads = [c for c in line if c.rowspan == 1 and not c.blank]
        if len(heads) < 2:
            continue
        lead = min(c.col for c in heads)
        if not any(o.rowspan >= 2 and o.col < lead and o.row <= r and r + 1 < o.row + o.rowspan and not o.blank for o in cells):
            continue
        below = [by_pos.get((r + 1, c.col)) for c in heads]
        if all(b is not None and b.blank and b.colspan == c.colspan and b.rowspan == 1 for c, b in zip(heads, below)):
            out.update({c.start: b for c, b in zip(heads, below)})
    return out


def _agent_rows(xml: str, cells: list[Cell]) -> set[int]:
    """'대리인'·'수임인' 칸이 세로로 묶은 줄 번호(위임장 — 대리인 주소는 개인 주소라 비움)."""
    out: set[int] = set()
    by_pos = {(c.row, c.col): c for c in cells}
    for c in cells:
        if re.fullmatch(r"대리인|수임인|위임받는자|위임받은자|피위임인", _sq(c.text)):
            rs = re.findall(r'rowSpan="(\d+)"', xml[c.start:c.end])
            span = int(rs[-1]) if rs else 1
            out.update(range(c.row, c.row + span))
            if span == 1:  # 칸을 합치지 않고 테두리만 숨긴 '대리인' 머리(11/25 해남 — 가운데 줄에만 글) — 위·아래 빈 머리 칸 줄도
                for step in (-1, 1):
                    r = c.row + step
                    while (n := by_pos.get((r, c.col))) is not None and n.blank and abs(r - c.row) <= 3:
                        out.add(r)
                        r += step
    return out


def _party_table_sig(cells):
    """회사명·대표자 이름표가 든 8줄 이하 회사 정보 표의 이름표 모양 — 같은 모양이 또 나오면 공동수급 구성원용 사본(11/13). 아니면 None."""
    # 이름표 칸만으로 비교 — 채운 뒤의 첫 표(값이 들어감)와 빈 사본 표도 같은 모양으로 보게(11/16 '못 채운 칸' 검사)
    labels = [c for c in cells if not c.blank and _label_key(c.text)]
    if labels and len({c.row for c in cells}) <= 8 and {"회사명", "대표자"} <= {_label_key(c.text) for c in labels}:
        return tuple(sorted((c.row, c.col, _sq(c.text)) for c in labels))
    return None


_PARTY_PAIR = re.compile(r"(?:회사명|업체명|기업명|상호|법인명).*대표")  # 한 줄에 회사 이름표와 대표자 이름표가 같이


def _repeat_party_rows(cells) -> set[int]:
    """같은 표에서 '회사명: | 대표자: (인)'처럼 회사·대표자 이름표 줄이 똑같은 모양으로 또 나오면 그 뒤 줄들 — 공동수급 구성원마다
    쓰라고 둔 줄이라 우리 회사 정보는 첫 줄에만(11/16 사용자 요청: 제천 서약서 '회사명: | 대표자: (인)' 3줄 모두 지일 정보가 들어감)."""
    rows: dict[int, list] = {}
    for c in cells:
        rows.setdefault(c.row, []).append(c)
    seen, dup = set(), set()
    for r in sorted(rows):
        sig = tuple((c.col, _sq(c.text)) for c in sorted(rows[r], key=lambda c: c.col) if not c.blank)
        if not sig or not _PARTY_PAIR.search("".join(t for _c, t in sig)):
            continue
        if sig in seen:
            dup.add(r)
        seen.add(sig)
    return dup


def _other_party_cells(xml: str) -> list[tuple[int, int]]:
    """줄 머리(첫 칸) 이름표가 발행자·제조사 등인 표 줄의 칸들 + 공동수급용으로 되풀이된 회사·대표자 줄(11/16) — 채우지 않음."""
    out = []
    for tbl in _spans(xml, "tbl"):
        cells = _cells(xml, tbl)
        rows = _other_rows(cells) | _repeat_party_rows(cells)
        out += [(c.start, c.end) for c in cells if c.row in rows]
    return out


_SIGN_REP = re.compile(r"대표[:：]")  # 서명 줄 '대 표 :'(자·이사 없이, 쌍점 있음 — 11/23)
_SIGNER_LAB = re.compile(r"(?:서약자|서약인|확약자|각서인|신청인|신청자|제안자|입찰자|제출자)[:：]?")
_SEAL_TAIL = r"(?:[(（](?:인|서명|법인인감|사용인감|인감|직인)[^()（）]{0,8}[)）]|[\u327f\U000F0000-\U000FFFFD])"  # '(인)'·'(인 또는 서명)'·도장 글자 ㉿(한글 기호 글꼴은 사용자 영역 문자, 11/06 청주 신청서)
# 쌍점 없이 이름표만 있는 줄 — 이런 줄이 둘 이상 잇달아 있을 때만(서식 21 '주  소 / 상  호 / 대표자')
_BARE_LABELS = {"주소": "주소", "소재지": "주소", "상호": "회사명", "업체명": "회사명", "기업명": "회사명", "회사명": "회사명",
                "상호또는법인명": "회사명", "대표자": "대표자", "대표이사": "대표자"}


def _bare_label(text: str) -> str | None:
    """쌍점 없는 이름표 줄 — '업체명'·'신청인 업체명'·'입찰자 상호'(앞의 신청인·입찰자·제안자는 뗌)."""
    t = _sq(text)
    if t in _BARE_LABELS:
        return t
    t2 = re.sub(r"^(?:신청인|입찰자|제안자|신청자|응찰자)", "", t)
    return t2 if t2 != t and t2 in _BARE_LABELS else None


def _span(text: str) -> int:
    """글 너비를 빈칸 개수로 어림 — 한글·한자·전각 글자는 2, 나머지는 1."""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _exact_need(seg_before: str, value: str, chars: "_Chars | None") -> int | None:
    """서명 줄 쌍점 뒤 빈칸 중 뺄 개수를 글자 모양 너비로 — ' ' + 값이 뺀 빈칸 너비를 넘지 않는 가장 적은 수(줄 길이 그대로 → (인) 원래 자리).
    (11/27 사용자 '미묘하지만 여전히 차이' — 그리다 위임장 대표자·대리인 줄 (인)이 반 글자쯤 어긋남: 한글 2칸 + 10% 여유로 빼서
    값보다 빈칸이 한 칸 더 빠졌음.) 한글·빈칸이 아닌 글자(영문·숫자·괄호)가 있으면 너비 어림이 덜 정확해 10% 여유를 둠."""
    if chars is None:
        return None
    runs = re.findall(r'<(?:[\w.-]+:)?run\b[^>]*?charPrIDRef="(\d+)"', seg_before)
    if not runs:
        return None
    cid = runs[-1]
    h0 = chars.height(cid) or 1
    sp = chars.char_width(cid, " ")
    if sp <= 0:
        return None
    scale = max(h0, FILL_HEIGHT) / h0  # 값은 이름표 크기(11pt보다 작으면 11pt)
    w = sum(chars.char_width(cid, ch) for ch in value) * scale
    if re.search(r"[^가-힣 ]", value):
        w *= 1.1
    return 1 + math.ceil(w / sp - 1e-6)


def _after_colon(seg: str, value: str, seal: bool, chars: "_Chars | None" = None) -> str | None:
    """문단(또는 한 문단짜리 칸) 글 속 첫 쌍점 뒤에 값. 쌍점이 없으면 맨 끝 글 뒤에 ' : 값'. 못 넣으면 None."""
    ts = list(re.finditer(r"(<(?:[\w.-]+:)?t\b[^>]*>)(.*?)(</(?:[\w.-]+:)?t>)", seg, re.S))
    hit = next((t for t in ts if re.search(r"[:：]", re.sub(r"<[^>]*>", "", t.group(2)))), None)
    if hit is None:
        if not ts:
            return None
        last = ts[-1]
        body = last.group(2).rstrip(" ") + f" : {_mark(value)}"
    else:
        used = []

        short = []

        def put(mm):  # 글 속 첫 쌍점에만 — 태그 이름의 쌍점(<hp:tab/>)은 건드리지 않음
            if mm.group(1) or used:
                return mm.group(0)
            used.append(1)
            # 빈칸은 이름의 '너비'만큼 뺌 — 한글은 빈칸 두 칸 너비, 채운 글은 11pt로 커지니 10%쯤 더(11/11 '신 청 인 : 이윤봉'
            # 뒤 (인)이 다음 줄로 넘어감 — 예전엔 글자 수만큼만 빼서 줄이 넘쳤음)
            need = _span(value) + 1 + -(-_span(value) // 10)
            if seal and exact[0] is not None:
                need = exact[0]
            room = len(mm.group(3))
            # (11/20 사용자 결정: ':' 자리는 지킨 채 값 뒤 오른쪽 빈칸을 줄임) 이름과 (인) 사이는 한 칸까지 줄이고, 그래도 모자라면 줄 끝 빈칸에서 뺌
            short.append(max(0, need + 1 - room) if seal else 0)
            return f"{mm.group(2)} {_mark(value)}" + " " * max(1 if seal else 0, room - need)
        exact = [_exact_need(seg[:hit.start(2)], value, chars) if seal else None]

        def whole(m):
            body = re.sub(r"(<[^>]*>)|([:：])( *)", put, m.group(2))
            # (11/16 사용자 지적: '대 표 자:' 줄만 ':'가 왼쪽으로 — 기본 서식의 ':' 자리는 절대 옮기지 말 것) 빈칸이 모자라도 줄 앞 들여쓰기
            # 빈칸은 줄이지 않음 — 대신 '(인)' 뒤 줄 끝 빈칸을 그만큼 줄임(11/20 (인)이 다음 줄로 넘어감)
            cut = min(len(body) - len(body.rstrip(" ")), short.pop()) if short else 0
            return body[:len(body) - cut] if cut else body
        seg = _edit_t(seg, whole)
        return re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
    after = seg[last.end(2):]
    seg = seg[:last.start(2)] + body + after
    return re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)


def _prefix_width(prefix: str, chars: "_Chars") -> tuple[int, str]:
    """이름표 문단에서 값 앞부분('   주  소 : ')의 너비 어림(HWPUNIT)과 마지막 글자 모양 id — 탭은 한글 파일에 적힌 너비, 글자는 글자 모양 크기로."""
    width, cur, in_t = 0.0, "0", False
    for part in re.split(r"(<[^>]+>)", prefix):
        if part.startswith("<"):
            run = re.match(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', part)
            if run:
                cur = run.group(1)
            elif re.match(r"<(?:[\w.-]+:)?t\b", part):
                in_t = True
            elif re.match(r"</(?:[\w.-]+:)?t>", part):
                in_t = False
            elif re.match(r"<(?:[\w.-]+:)?tab\b", part):
                tw = re.search(r'\bwidth="(\d+)"', part)
                width += int(tw.group(1)) if tw else chars.height(cur) * 2
            elif re.match(r"<(?:[\w.-]+:)?fwSpace\b", part):
                width += chars.height(cur)
            elif re.match(r"<(?:[\w.-]+:)?nbSpace\b", part):
                width += chars.char_width(cur, " ")
        elif in_t:
            width += sum(chars.char_width(cur, ch) for ch in unescape(part))
    return int(round(width)), cur


def _trim_tail(para: str) -> str:
    """문단 끝 빈칸을 뺀 사본(가운데 정렬 자리를 줄 끝 빈칸 없이 셀 때 — `_block_colons`)."""
    out, done = para, False
    for m in reversed(list(re.finditer(r"(<(?:[\w.-]+:)?t\b[^>/]*>)([^<]*)(?=<)", para))):
        kept = m.group(2).rstrip(" ")
        out = out[:m.start(2)] + kept + out[m.end(2):]
        if kept:
            break
    return out


def _blank_prefix(prefix: str, chars: "_Chars") -> str | None:
    """값 앞부분 XML의 글자를 같은 너비의 빈칸으로 바꾼 사본 — 둘째 줄 문단을 값 시작 위치에 맞추려고(탭은 그대로 둠).
    글·탭·빈칸 말고 다른 것(조판 부호·구역 정보 등)이 섞여 있으면 None."""
    out, cur, in_t = [], "0", False
    for part in re.split(r"(<[^>]+>)", prefix):
        if part.startswith("<"):
            if not re.match(r"</?(?:[\w.-]+:)?(?:run|t|tab|fwSpace|nbSpace)\b", part):
                return None
            run = re.match(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', part)
            if run:
                cur = run.group(1)
            in_t = bool(re.match(r"<(?:[\w.-]+:)?t\b", part)) or (in_t and not re.match(r"</(?:[\w.-]+:)?t>", part))
            out.append(part)
        elif part:
            if not in_t:
                out.append(part)
                continue
            # (11/16 사용자 요청: 값은 ' : ' 기준으로) 다음 줄 값이 첫 줄 값 시작 위치에 꼭 맞게 — 빈칸은 빈칸 그대로, 한글·전각 글자는
            # 같은 너비의 전각 빈칸(U+3000)으로 바꿈(어림 없이 같은 너비). 쌍점·숫자 같은 반각 글자만 너비를 어림해 빈칸으로
            # (예전엔 모든 글자를 너비 어림으로 빈칸 수를 셈 — 한글에서 줄이 몇 mm 오른쪽으로 밀렸음)
            sp = chars.char_width(cur, " ") or 1
            # (11/23 사용자 지적: 서약서 '주    소 : 강원특별자치도 / 정선군 남면'의 둘째 줄이 '강'보다 반 글자쯤 왼쪽) — 전각 빈칸(U+3000)은
            # 한글에서 한글 한 글자보다 좁게 찍힘(캡처로 재면 약 3/4). '글꼴에 어울리는 빈칸'이 꺼진 글자 모양은 빈칸 = 글자 크기 절반이라
            # 한글 한 글자 = 빈칸 둘(장평·자간도 똑같이 받음 — 정확히 같은 너비). 켜진 모양만 예전처럼 전각 빈칸
            full = "  " if 'useFontSpace="1"' not in chars._block(cur) else "\u3000"
            buf, rest = [], 0.0
            for ch in unescape(part):
                if ch == " ":
                    buf.append(" ")
                elif _full_width(ch):
                    buf.append(full)
                else:
                    rest += chars.char_width(cur, ch)
                    if rest >= sp / 2:
                        n = int(round(rest / sp))
                        buf.append(" " * n)
                        rest -= n * sp
            out.append("".join(buf))
    return "".join(out)


def _full_width(ch: str) -> bool:
    """한글 글꼴에서 한 글자(전각) 너비로 찍히는 글자 — 한글·한자·전각 기호(char_width의 한글 갈래와 같은 범위)."""
    return "가" <= ch <= "힣" or "一" <= ch <= "鿿" or "　" <= ch <= "ヿ" or "＀" <= ch <= "￯" \
        or "\u2460" <= ch <= "\u27bf" or ch in "※·ㆍ" or "ㄱ" <= ch <= "ㆎ"


def _set_valign(cell_seg: str, how: str) -> str:
    """표 칸의 세로 정렬(subList vertAlign)을 바꾼 칸 글."""
    return re.sub(r'(<(?:[\w.-]+:)?subList\b[^>]*\bvertAlign=")\w+(")', rf"\g<1>{how}\2", cell_seg, count=1)


def _inner_width(xml: str, cell, chars: "_Chars") -> int | None:
    """표 칸 안 글이 쓸 수 있는 너비 = 칸 너비 − 칸 여백 − 문단 왼쪽 여백."""
    seg = xml[cell.start:cell.end]
    w = re.findall(r'cellSz\b[^>]*\bwidth="(\d+)"', seg)
    if not w:
        return None
    mg = re.findall(r'cellMargin\b[^>]*\bleft="(\d+)"[^>]*\bright="(\d+)"', seg)
    pm = re.search(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', seg)
    left = max(0, chars.margins(pm.group(1))[1]) if pm else 0
    return int(w[-1]) - (int(mg[-1][0]) + int(mg[-1][1]) if mg else 0) - left


def _word_lines(text: str, height: int, width: float) -> list[str]:
    """낱말 사이에서 width에 맞춰 나눈 줄들(낱말 하나가 더 넓으면 그 낱말은 한 줄에 그대로)."""
    lines, line = [], ""
    for word in text.split(" "):
        test = f"{line} {word}" if line else word
        if line and _cjk_width(test, height) > width:
            lines.append(line)
            line = word
        else:
            line = test
    return lines + [line] if line else lines


def _colon_layout(xml: str, label, target, value: str, chars: "_Chars", lead: str = "") -> tuple[list[str], str | None, str | None]:
    """'주소: | 값' 칸 — (값 줄들, 이름표 칸 세로 정렬, 값 칸 세로 정렬). 값이 길면 낱말 사이에서 나눠 줄마다 문단 하나(줄 첫머리가 같은 곳).
    이름표가 한 줄이고 값이 여러 줄이면 둘 다 위로(값 첫 줄이 ':' 옆), 이름표가 여러 줄이고 값이 한 줄이면 값을 아래로(':'이 있는 마지막 줄 옆)."""
    lm = re.search(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', xml[label.start:label.end])
    lab_h = chars.height(lm.group(1)) if lm else FILL_HEIGHT
    val_h = max(lab_h, FILL_HEIGHT)
    vw, lw = _inner_width(xml, target, chars), _inner_width(xml, label, chars)
    if not vw or not lw:
        return [value], None, None
    lines = [value] if re.search(_SEAL_TAIL, value) else _word_lines(value, val_h, vw * 0.97 - _cjk_width(lead, val_h))
    if lead:  # 값 칸에 미리 적힌 ':' — 첫 줄은 ': 값', 다음 줄은 같은 너비 빈칸 뒤에서 시작(값 첫 글자 위치에 맞춤)
        pad = " " * int(round(_cjk_width(lead, val_h) / (val_h / 2)))
        lines = [lead + lines[0]] + [pad + x for x in lines[1:]]
    # 이름표는 원본 문단 그대로 글자 단위로 넘어감('계약상대자등록번 / 호:') — 너비로 줄 수만 어림
    n_lab = max(1, -(-int(_cjk_width(re.sub(r"\s+", " ", label.text).strip(), lab_h)) // max(lw, 1)))
    if len(lines) > n_lab:
        return lines, "TOP", "TOP"
    if n_lab > len(lines):
        return lines, None, (None if lead else "BOTTOM")  # ':'가 값 칸에 있으면 원래 자리 그대로
    return lines, None, None


def _break_value(seg: str, chars: "_Chars | None", line_w: int | None) -> str:
    """이름표 문단('주    소: 값')의 값이 한 줄에 안 들어가면 낱말 사이에서 끊어 **같은 문단 모양의 다음 문단**으로 넘김 —
    둘째 문단은 앞부분을 빈칸으로 채워 값 시작 위치에 맞춤(11/13 사용자 요청: 서명란 양식(문단 모양)은 바꾸지 말고 값만, 줄바꿈은 허용).
    11/05의 '내어쓰기 문단 모양 사본'을 대체 — 그 사본은 원래 양쪽 정렬을 받아 넘친 첫 줄 낱말 사이가 벌어졌음."""
    if chars is None or not line_w or _VS not in seg or _VE not in seg:
        return seg
    open_m = re.match(r'<([\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"[^>]*>', seg)
    if not open_m:
        return seg
    i, j = seg.index(_VS), seg.index(_VE)
    tail = re.match(r"([^<]*)", seg[j + 1:]).group(1)
    if tail.strip():  # 값 뒤에 '(인)' 등이 같은 줄에 있으면 끊지 않음
        return seg
    prefix = seg[open_m.end():i]
    pw, cur = _prefix_width(prefix, chars)
    intent, left = chars.margins(open_m.group(2))
    # 첫 줄 너비 = 줄 너비 − 왼쪽 여백 − 들여쓰기(양수일 때만). 내어쓰기(음수)는 둘째 줄부터라 첫 줄을 넓히지 않음
    # (11/23 사용자 — 내어쓰기 −4535 문단에서 첫 줄이 넓다고 셈해 끊지 않아 주소 끝 '층)'이 줄 맨 앞으로 넘어갔음)
    avail = (line_w - left - max(intent, 0) - pw) * 0.95
    h = max(chars.height(cur), FILL_HEIGHT)
    value = unescape(seg[i + 1:j])

    def width(t: str) -> float:
        # 글자 모양의 장평·자간까지(11/23 사용자 — 자간이 넓은 '주 소 : 강 원 특 별 자 치 도 …' 줄을 들어간다고 셈해 끊지 않았고,
        # 한글이 줄을 넘겨 '64(공장1층)'이 ':'보다 왼쪽에서 시작했음)
        return max(_cjk_width(t, h), sum(chars.char_width(cur, ch) for ch in t) * h / max(1, chars.height(cur)))
    # (11/23 사용자 — 무조건 규칙) 값이 넘어가면 어떤 경우에도 ':' 오른쪽 값 시작 자리에서 이어짐: 문단 모양을 '왼쪽 정렬 + 내어쓰기 = 앞부분 너비' 사본으로 —
    # 어림이 틀려 한글이 줄을 넘겨도 둘째 줄은 값 시작 자리. 미리 끊은 다음 문단(앞부분 빈칸)에도 같은 모양
    hang = chars.left_hang(open_m.group(2), pw) if pw > 0 else open_m.group(2)
    open_tag = re.sub(r'(\bparaPrIDRef=")\d+(")', rf"\g<1>{hang}\2", open_m.group(0), count=1)
    no_lines = lambda x: re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", x, flags=re.S)
    if width(value) <= avail:
        return open_tag + no_lines(seg[open_m.end():]) if hang != open_m.group(2) else seg
    lines, line = [], ""
    for word in value.split(" "):
        test = f"{line} {word}" if line else word
        if line and width(test) > avail:
            lines.append(line)
            line = word
        else:
            line = test
    lines.append(line)
    blank = _blank_prefix(prefix, chars)
    if len(lines) < 2 or blank is None or width(lines[0]) > avail:
        return open_tag + no_lines(seg[open_m.end():])
    ns = open_m.group(1) or ""
    first = no_lines(open_tag + seg[open_m.end():i] + _mark(lines[0]) + seg[j + 1:])
    rest = "".join(f"{open_tag}{blank}{_mark(x)}</{ns}t></{ns}run></{ns}p>" for x in lines[1:])
    return first + rest


def _colon_cut(xml: str, last: bool = False) -> int | None:
    """xml 안 글(태그 밖)에서 ':'(또는 '：') 바로 뒤 위치 — 이름표 문단의 ':' 자리를 재려고. 없으면 None."""
    pos, found = 0, None
    for part in re.split(r"(<[^>]+>)", xml):
        if not part.startswith("<"):
            for k, ch in enumerate(part):
                if ch in ":：":
                    found = pos + k + 1
                    if not last:
                        return found
        pos += len(part)
    return found


def _center_area(pid: str, chars: "_Chars", line_w: int | None) -> tuple[float, int]:
    """가운데 정렬 문단의 글이 놓이는 너비(줄 너비 − 왼쪽·오른쪽 여백)와 왼쪽 여백."""
    block = chars._para(pid) or ""
    rm = re.search(r'<(?:[\w.-]+:)?right\b[^>]*value="(-?\d+)"', block)
    _intent, left = chars.margins(pid)
    return (line_w or 0) - max(left, 0) - (max(int(rm.group(1)), 0) if rm else 0), left


def _orig_colon_x(orig: str, chars: "_Chars", line_w: int | None, trim: bool = False) -> float | None:
    """원본(가운데 정렬) 이름표 문단에서 ':' 오른쪽 끝이 있던 자리(글 영역 왼쪽 끝 기준, HWPUNIT 어림)."""
    open_m = re.match(r'<([\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"[^>]*>', orig)
    if not open_m or not line_w or re.search(r"<(?:[\w.-]+:)?lineBreak\b", orig):  # 줄이 여럿인 문단은 어림 안 함(11/27)
        return None
    body = orig[open_m.end():]
    cut = _colon_cut(body)
    if cut is None:
        return None
    area, _left = _center_area(open_m.group(2), chars, line_w)
    if area <= 0:
        return None
    t0, _c = _prefix_width(_trim_tail(orig) if trim else orig, chars)
    wc, _c = _prefix_width(body[:cut], chars)
    return max(0.0, (area - t0) / 2) + wc


def _center_keep(orig: str, seg: str, chars: "_Chars | None", line_w: int | None, colon_x: float | None = None) -> str:
    """가운데 정렬 이름표 문단(서명 묶음 '업 체 명 : / 주    소 : / 대 표 자 :  (인)')에 값을 넣어도 이름표가 원래 자리에 남게(11/13 사용자 지적).
    원본은 줄마다 빈칸까지 같은 길이로 맞춰 이름표가 같은 자리에 보였음 — 값을 넣고 빈칸을 줄이면 줄 길이가 달라져 가운데 정렬이
    줄마다 다르게 밀렸음. 문단 모양은 그대로 두고 줄 길이를 원래 길이(T0)에 맞춤: 짧으면 뒤에, 길면 앞에 그만큼 빈칸
    (가운데 정렬에서 시작 위치 = (줄 너비 − 길이)/2 + 앞 빈칸 → 원래 시작 위치 그대로). 값이 오른쪽 끝을 넘으면 낱말 사이에서 끊어
    같은 문단 모양의 다음 문단으로(앞부분은 같은 너비 빈칸 — 값 시작 위치에 맞춤)."""
    if chars is None or _VS not in seg or _VE not in seg:
        return seg
    if re.search(r"<(?:[\w.-]+:)?lineBreak\b", orig):
        # 문단 안 줄바꿈이 있으면(그리다 위임장 '(빈 줄) ⏎ 대리인 :      (인)', 11/27) 줄 길이를 문단 전체로 셈해 자리가 크게 틀렸음 —
        # 가운데 정렬 그대로 둠(값을 넣을 때 이름 너비만큼 빈칸을 뺐으니 (인)은 거의 그 자리)
        return seg
    open_m = re.match(r'<([\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"[^>]*>', seg)
    if not open_m:
        return seg
    t0, cur = _prefix_width(orig, chars)
    i, j = seg.index(_VS), seg.index(_VE)
    prefix, tail_xml = seg[open_m.end():i], seg[j + 1:]
    pw, cur = _prefix_width(prefix, chars)
    tw, _c = _prefix_width(f'<hp:run charPrIDRef="{cur}"><hp:t>' + tail_xml, chars)  # 값 뒤 글('      (인)')은 글 조각 중간에서 시작
    h = max(chars.height(cur), FILL_HEIGHT)
    sp = chars.char_width(cur, " ") or 1
    value = unescape(seg[i + 1:j])
    lines = [value]
    pid = open_m.group(2)
    block = chars._para(pid) or ""
    rm = re.search(r'<(?:[\w.-]+:)?right\b[^>]*value="(-?\d+)"', block)
    _intent, left = chars.margins(pid)
    area = (line_w or 0) - max(left, 0) - (max(int(rm.group(1)), 0) if rm else 0)
    # (11/16 사용자 지적: '주 소:' 줄만 '업 체 명:'·'대 표 자:'보다 ':'가 왼쪽으로 어긋남) 값 너비를 어림해 가운데 정렬 위치를 맞추던
    # 방식은 긴 값(주소)에서 어림이 틀리면 그 줄만 밀렸음 → 원래 줄이 시작하던 자리(빈칸까지 같은 길이로 맞춘 원본 줄 = (칸 너비 − 원래 길이)/2)를
    # 왼쪽 여백으로 고정한 왼쪽 정렬 사본으로 바꿈. 원래 줄 길이는 이름표·빈칸뿐이라 어림이 정확하고, 같은 묶음 줄은 같은 자리(빈칸 너비 단위로 맞춤)
    # → ':'와 값 시작이 줄마다 같은 자리. 값의 너비는 위치에 영향 없음. 칸 너비·여백을 모르면 예전 방식.
    use_left = bool(line_w) and area > 0 and re.search(r"<(?:[\w.-]+:)?left\b", block) is not None
    offset = 0
    if use_left:
        # 원본(가운데 정렬)에서 값이 시작하던 자리(= ': ' 바로 뒤) — 같은 문단 모양의 앞 줄과 한 글자 너비 안이면 같은 자리로 맞춤
        # (원본 줄 길이가 빈칸·'(인)' 때문에 조금씩 달라도 ':'는 한 줄로). 왼쪽 여백 = 그 자리 − 이름표 앞부분 너비.
        value_x = max(0.0, (area - t0) / 2) + pw
        seen = chars.__dict__.setdefault("center_value_x", {}).setdefault(pid, [])
        value_x = next((x for x in seen if abs(x - value_x) <= h), value_x)
        if value_x not in seen:
            seen.append(value_x)
        offset = max(0, int(round(value_x - pw)))
        cut = _colon_cut(prefix, last=True)
        if colon_x is not None and cut is not None:
            # (11/16 사용자 지적: '대 표 자:' 줄만 ':'가 왼쪽으로 — 기본 서식의 ':' 자리는 절대 옮기지 말 것) 값 시작 어림 대신
            # 원본의 ':' 자리(같은 묶음 줄끼리 맞춘 값)에 이 줄 ':'를 그대로 둠 — 왼쪽 여백 = ':' 자리 − ':'까지 너비
            wc, _c = _prefix_width(prefix[:cut], chars)
            offset = max(0, int(round(colon_x - wc)))
    if line_w and not unescape(re.sub(r"<[^>]+>", "", tail_xml)).strip():  # 값 뒤에 '(인)' 등이 없을 때만 끊음
        avail = (area - offset) * 0.97 - pw if use_left else ((area + t0) / 2) * 0.97 - pw
        if avail > h * 2 and _cjk_width(value, h) > avail:
            lines = _word_lines(value, h, avail)
    blank = _blank_prefix(prefix, chars) if len(lines) > 1 else ""
    if blank is None:
        lines, blank = [value], ""
    no_lines = lambda x: re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", x, flags=re.S)
    ns = open_m.group(1) or ""
    if use_left:
        new_open = open_m.group(0).replace(f'paraPrIDRef="{pid}"', f'paraPrIDRef="{chars.left_at(pid, max(left, 0) + offset)}"', 1)
        tail_out = seg[j + 1:]
        tail_text = unescape(re.sub(r"<[^>]+>", "", tail_out))
        if len(lines) == 1 and tail_text.strip():
            # (11/20 사용자 지적: '대 표 자 : 이운봉' 뒤 (인)이 다음 줄로 — ':' 자리는 지킨 채 값 뒤 오른쪽 빈칸을 줄임) 왼쪽 정렬로 바꾼 줄은
            # 줄 길이를 맞출 까닭이 없음 → (인) 뒤 빈칸은 지움. (11/27 사용자 지적: 서식은 건들지 않는다 — 예전엔 이름과 (인) 사이를 한 칸으로
            # 줄여 (인)이 이름 바로 옆으로 당겨졌음) 이름과 (인) 사이는 값을 넣을 때 이미 이름 너비만큼만 뺐으니(`_after_colon`) 그대로 —
            # (인)은 원래 자리
            trail = len(tail_text) - len(tail_text.rstrip(" "))
            tail_out = _shrink_tail(tail_out, trail)
        out = new_open + no_lines(seg[open_m.end():i] + _mark(lines[0]) + tail_out)
        for x in lines[1:]:
            out += f"{new_open}{blank}{_mark(x)}</{ns}t></{ns}run></{ns}p>"
        return out

    def pad(xml_p: str, width: float) -> str:
        lead = " " * int(round(max(0.0, width - t0) / sp))
        trail = " " * int(round(max(0.0, t0 - width) / sp))
        xml_p = re.sub(r"(<(?:[\w.-]+:)?t\b[^>]*>)", lambda m: m.group(1) + lead, xml_p, count=1) if lead else xml_p
        m = list(re.finditer(r"</(?:[\w.-]+:)?t>", xml_p)) if trail else []
        if m:  # 마지막 글 조각 끝에(값 뒤 — 값 글자 모양 밖)
            xml_p = xml_p[:m[-1].start()] + trail + xml_p[m[-1].start():]
        return xml_p
    first = no_lines(seg[:i] + _mark(lines[0]) + seg[j + 1:])
    out = pad(first, pw + _cjk_width(lines[0], h) + (tw if len(lines) == 1 else 0))
    for x in lines[1:]:
        out += pad(f"{open_m.group(0)}{blank}{_mark(x)}</{ns}t></{ns}run></{ns}p>", pw + _cjk_width(x, h))
    return out


def _shrink_tail(tail_xml: str, cut: int) -> str:
    """값 뒤 글('      (인)   ' — 첫 조각은 이미 열린 글 조각 안)에서 빈칸을 cut개까지 뺌: 줄 끝 빈칸 먼저, 그다음 값과 다음 글 사이(한 칸은 남김)."""
    parts = re.split(r"(<[^>]+>)", tail_xml)
    texts, in_t = [], True
    for k, part in enumerate(parts):
        if part.startswith("<"):
            if re.match(r"<(?:[\w.-]+:)?t\b", part):
                in_t = True
            elif re.match(r"</(?:[\w.-]+:)?t>", part):
                in_t = False
        elif in_t and part:
            texts.append(k)
    for k in reversed(texts):  # 줄 끝 빈칸
        if cut <= 0:
            break
        keep = parts[k].rstrip(" ")
        n = min(cut, len(parts[k]) - len(keep))
        parts[k] = parts[k][:len(parts[k]) - n]
        cut -= n
        if keep:
            break
    left_keep = 1
    for k in texts:  # 값과 다음 글 사이 — 한 칸은 남김
        if cut <= 0:
            break
        body = parts[k]
        lead = len(body) - len(body.lstrip(" "))
        n = min(cut, max(0, lead - left_keep))
        parts[k] = body[n:]
        cut -= n
        left_keep = max(0, left_keep - (lead - n))
        if body.strip(" "):
            break
    return "".join(parts)


def _line_width(xml: str, s: int, cells: list[tuple[int, int]]) -> int | None:
    """s 위치 문단의 줄 너비(HWPUNIT) — 표 칸 안이면 칸 너비 − 칸 여백, 아니면 용지 너비 − 왼쪽·오른쪽 여백. 모르면 None."""
    box = min(((cs, ce) for cs, ce in cells if cs <= s < ce), key=lambda x: x[1] - x[0], default=None)
    if box is not None:
        seg = xml[box[0]:box[1]]
        w = re.findall(r'cellSz\b[^>]*\bwidth="(\d+)"', seg)
        mg = re.findall(r'cellMargin\b[^>]*\bleft="(\d+)"[^>]*\bright="(\d+)"', seg)
        return int(w[-1]) - (int(mg[-1][0]) + int(mg[-1][1]) if mg else 0) if w else None
    page = re.search(r'<(?:[\w.-]+:)?pagePr\b[^>]*\bwidth="(\d+)".*?<(?:[\w.-]+:)?margin\b([^>]*)>', xml, re.S)
    if not page:
        return None
    mg = dict(re.findall(r'\b(left|right)="(\d+)"', page.group(2)))
    return int(page.group(1)) - sum(int(v) for v in mg.values()) if len(mg) == 2 else None


_MULTI_KEYS = {key for _words, key in LABELS if not key.startswith("_")}
_MULTI_LABEL = r"[^:：\s](?:[^:：]{0,14}[^:：\s])?"


def _multi_labels(text: str) -> list[tuple[str, str]] | None:
    """'이름표 : (빈칸) 이름표 : (빈칸) [(인)]'만 있는 줄 → [(이름표, 항목)] — 이름표가 둘 이상이고 모두 회사 정보 항목일 때만."""
    if not re.fullmatch(rf"\s*(?:{_MULTI_LABEL}\s*[:：]\s*)+(?:{_SEAL_TAIL})?\s*", text):
        return None
    labels = re.findall(rf"({_MULTI_LABEL})\s*[:：]", text)
    # '주 소 :      연 락 처 :'(12/22 사용자 '주소를 우선해서 기입') — '연락처' 때문에 주소까지 비었음: 주소 줄의 '연락처'는 건너뛰고(안 채움) 나머지는 채움
    keys = [_label_key(lab) for lab in labels]
    if "주소" in keys:
        keys = ["_skip" if k is None and _sq(lab) == "연락처" else k for lab, k in zip(labels, keys)]
    if len(labels) < 2 or not all(k in _MULTI_KEYS or k == "_skip" for k in keys) or len(set(keys)) != len(keys):
        return None
    return list(zip(labels, keys))


def _keep_next_column(seg: str, multi: list[tuple[str, str]], vault, chars: "_Chars | None", line_w: int | None) -> str | None:
    """'주 소 : (빈칸·탭) 연 락 처 :' 줄 — '연 락 처'를 원래 가로 자리에 두고 주소는 그 앞까지, 넘는 만큼은 값 시작 자리의 다음 문단으로
    (12/23 사용자 — 긴 주소 뒤에 탭이 그대로 남아 '연 락 처'가 다음 줄로 밀림). 글자는 줄이지 않음. 이 모양이 아니거나 너비를 모르면 None."""
    value = _value("주소", vault)
    open_m = re.match(r'<([\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"[^>]*>', seg)
    colon = _colon_cut(seg)
    label = re.compile(r"연(?:\s|<[^<>]*>)*락(?:\s|<[^<>]*>)*처").search(seg, colon or 0)
    if [k for _, k in multi] != ["주소", "_skip"] or not (value and chars and line_w and open_m and colon and label):
        return None
    prefix = seg[open_m.end():colon]
    blank = _blank_prefix(prefix, chars)
    if blank is None:
        return None
    pw, cur = _prefix_width(prefix, chars)
    column = _prefix_width(seg[open_m.end():label.start()], chars)[0]  # 채우기 전 '연 락 처' 시작 자리
    h, sw = max(chars.height(cur), FILL_HEIGHT), chars.char_width(cur, " ") or 1

    def width(t: str) -> float:
        return max(_cjk_width(t, h), sum(chars.char_width(cur, ch) for ch in t) * h / max(1, chars.height(cur)))
    full = line_w - chars.margins(open_m.group(2))[1] - pw
    lines, avail = [""], column - pw - 2 * sw  # 첫 줄은 '연 락 처' 앞까지(값 앞뒤 한 칸)
    for word in value.split(" "):
        test = f"{lines[-1]} {word}".strip()
        if lines[-1] and width(test) > avail:
            lines.append(word)
            avail = full * 0.95
        else:
            lines[-1] = test
    gap = max(1, round((column - pw - sw - width(lines[0])) / sw))
    # 사이의 빈칸·탭은 걷어내고(태그는 그대로) 원래 자리만큼 빈칸
    middle = "".join(x for x in re.split(r"(<[^>]+>)", seg[colon:label.start()])
                     if x.startswith("<") and not re.match(r"<(?:[\w.-]+:)?(?:tab|fwSpace|nbSpace)\b", x))
    first = seg[:colon] + " " + _mark(lines[0]) + " " * gap + middle + seg[label.start():]
    ns = open_m.group(1) or ""
    again = re.sub(r'\b(pageBreak|columnBreak)="1"', r'\1="0"', open_m.group(0))
    rest = "".join(f"{again}{blank} {_mark(x)}</{ns}t></{ns}run></{ns}p>" for x in lines[1:])
    return re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", first, flags=re.S) + rest


def _fill_multi(seg: str, multi: list[tuple[str, str]], vault) -> tuple[str, list[str]]:
    """_multi_labels 줄의 이름표마다 쌍점 뒤에 값 — 빈칸 수는 값 길이만큼 줄여 줄 모양 유지."""
    todo = list(multi)
    done: list[str] = []
    over = [0]  # 값이 빈칸보다 넓어 늘어난 칸 수 — 다음 이름표 앞 빈칸에서 빼 이름표 자리를 지킴(12/22 '법인 E-mail'이 세 칸 밀림)

    def fill_t(m):
        # 줄에 이름표·빈칸뿐이라 n번째 ':' = n번째 이름표 — 이름표가 글자 조각 여러 개로 나뉘어 있어도 됨(12/22 '연락처' + '(일반전화)' + ' :')
        parts = re.split(r"(<[^>]*>)", m.group(2))  # 태그(<hp:fwSpace/>) 속 ':'는 안 봄
        for i, body in enumerate(parts):
            at = 0
            if over[0] and not body.startswith("<"):
                lead = len(body) - len(body.lstrip(" "))
                cut = min(over[0], max(0, lead - 1))
                body, over[0] = body[cut:], over[0] - cut
            while todo and not body.startswith("<"):
                mm = re.compile(r"([:：])( *)").search(body, at)
                if not mm:
                    break
                lab, key = todo.pop(0)
                if key == "_skip":
                    at = mm.end()
                    continue
                value = _value(key, vault)
                pad = max(2, len(mm.group(2)) - len(value) - 1) if mm.end() < len(body) or i + 1 < len(parts) else 0
                put = f"{mm.group(1)} {_mark(value)}" + " " * pad
                over[0] = max(0, 1 + _span(value) + pad - len(mm.group(2))) if todo else 0
                body = body[:mm.start()] + put + body[mm.end():]
                at = mm.start() + len(put)
                done.append(f"{_sq(lab)} {value[:20]}")
            parts[i] = body
        body = "".join(parts)
        return m.group(1) + body + m.group(3)
    new = _edit_t(seg, fill_t)
    if done:
        new = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", new, flags=re.S)
    return new, done


_LEAF_P = re.compile(r"<(?:[\w.-]+:)?p\b[^>]*>(?:(?!<(?:[\w.-]+:)?p\b).)*?</(?:[\w.-]+:)?p>", re.S)
_PLEDGE_FOR = re.compile(r"\(\s*([^()]{1,10}?)\s*용\s*\)")  # '보안서약서(업체대표용)'·'(참여인력용)'
_SIGNER_INLINE = [(r"소\s*속", "회사명"), (r"직급\s*/\s*직위|직\s*위", "_rank"), (r"성\s*명(?:\s*\(\s*대\s*표\s*자\s*\))?", "대표자"),
                  (r"생\s*년\s*월\s*일", "_birth")]  # 생년월일 = 대표자 주민번호 앞 6자리(11/26 사용자 제보)


def _company_sign_block(paras: list, i: int) -> bool:
    """i번째 줄이 회사 서명 묶음의 첫 줄인지 — '업체명(회사명·상호) : …' 뒤에 직위 줄만 거쳐 '성 명 : … (인)'. 바로 위가 대리인·담당자·
    공동수급 쪽 묶음이면 아님."""
    line = lambda n: _sq(_text(paras[n].group(0)))
    if not re.match(r"(?:업체명|기업명|회사명|상호)[:：]", line(i)):
        return False
    if any(re.search(r"대리인|담당|작성|확인|공동|구성원|수임", line(n)) for n in range(max(0, i - 2), i + 1)):
        return False
    for t in [x for x in (line(n) for n in range(i + 1, min(i + 6, len(paras)))) if x][:3]:
        if re.match(r"성명[:：].*(?:인\)|\(인|서명|㉿|㊞)", t):
            return True
        if not re.match(r"(?:직위|직급|직급/직위)[:：]", t):
            return False
    return False


def _fill_pledge_signer(xml: str, vault, rep: FillReport) -> str:
    """보안 서약서 서약자 칸(11/13 사용자 요청 — 한국산업단지공단 별첨 보안 서류):
    ① 표 칸 '서 약 자 (업체 대표) | 소 속 : / 직 위 : / 성 명 :' ② 서명 줄 '서약자  소속 ……  직급/직위 ……  성 명 …… (인)'
    → 소속 = 회사명, 직위 = 대표이사(회사정보 '대표자 직위'가 있으면 그 값), 성명 = 대표자. 이미 적힌 값('직급/직위 대표이사')은 그대로.
    '(참여인력용)' 서약서는 사람마다 쓰는 것이라, '확인자'(발주기관) 줄은 남의 것이라 비움."""
    info = vault.info
    vals = {"회사명": str(info.get("회사명") or ""), "대표자": str(info.get("대표자") or ""),
            "_rank": str(info.get("대표자 직위") or "대표이사"),
            "_birth": _birth(next((str(v) for k, v in info.items() if "주민" in k and v), ""))}
    paras = list(_LEAF_P.finditer(xml))
    pledge = bool(re.search(r"각\s*서|서\s*약\s*서|확\s*약\s*서", _text(xml)))
    edits: list[tuple[int, int, str]] = []
    mode, left, done = "", 0, set()
    joiner = False  # '서약서(참여자)' 서식 안(12/22 고려대 세종 서식 12) — 업체명 칸·빈 칸 처리는 여기서만
    for i, m in enumerate(paras):
        seg = m.group(0)
        text = _text(seg)
        sq = _sq(text)
        if re.match(r"[\[【<〔]?(?:서식|양식|별지|붙임)", sq):
            mode, joiner = "", False  # 다음 서식으로 넘어가면 앞 서식의 '누구용'은 끝
        f = _PLEDGE_FOR.search(text)
        if f:
            mode = _sq(f.group(1))
        if re.search(r"(?:서약서|확약서|각서)\((?:업체)?참여자\)", sq):
            joiner = True
        if sq.startswith(("확인자", "서약집행자", "집행자")) or "공무원" in sq[:14] or sq == "접수자":
            # 접수증 '접 수 자'·보안 서약서 '서약 집행자 (담당 공무원)' 줄은 발주기관이 적음(11/30)
            left = 0
            continue
        # 접수증 '제 출 자' 줄은 비움(11/25 사용자: 누가 제출하는지 모름 — 같은 날 '제출자 = 대표자'를 되돌림)
        if sq == "제출자":
            left = 0
            continue
        if sq.startswith("서약자"):
            left, done = 6, set()  # '년 월 일' 줄이 끼어도 마지막 '생년월일' 줄까지(11/26)
        elif re.fullmatch(r"소속[:：]직위[:：]성명\(대표자\)(?:\(인\))?", sq):
            left, done, mode = 1, set(), ""  # 앞에 '서약자'가 없는 한 줄 서명 '소속:   직위:   성명(대표자)   (인)'(12/21 전남도청 조형물 서식)
        elif left <= 0 and pledge and _company_sign_block(paras, i):
            # '서약자' 머리 없는 '업 체 명 : / 직 위 : / 성 명 : (인)' 묶음(12/22 사용자 — 각서는 당사자인 회사 대표가 씀)
            left, done = 4, set()
        if left <= 0 or (joiner and re.fullmatch(r"(?:\([^()]*\))?", sq)):  # 이 서식은 표의 빈 칸·'(서명)' 칸을 줄 수에 안 셈(생년월일까지)
            continue
        left -= 1
        if re.search(r"인력|직원|개인", mode):
            continue
        new = seg
        colon = re.fullmatch(r"\s*(업\s*체\s*명|기\s*업\s*명|소\s*속|직\s*위|직급\s*/\s*직위|성\s*명|생\s*년\s*월\s*일)\s*[:：]\s*", text)
        if colon and _sq(colon.group(1)) in ("업체명", "기업명"):  # '(참여자)' 서명 표의 '업 체 명 :' 한 번만 — 다른 서식의 구성원·공동제안자 칸은 건드리지 않음
            after = next((t for t in (_sq(_text(n.group(0))) for n in paras[i + 1:i + 4]) if t), "")
            if joiner and "회사명" not in done and vals["회사명"]:
                if after != _sq(vals["회사명"]):  # 옆 칸에 이미 넣었으면 그대로
                    new = _after_colon(seg, vals["회사명"], False) or seg
                done.add("회사명")
        elif colon:  # ① 칸 안 '소 속 :' 문단
            key = next(k for rx, k in _SIGNER_INLINE if re.fullmatch(rx, colon.group(1).strip()))
            if key not in done and vals[key]:
                new = _after_colon(seg, vals[key], False) or seg
                done.add(key)
        else:  # ② 서명 줄 — 이름표 뒤 빈칸에 값(빈칸은 값 너비만큼 줄임)
            def put_t(tm):
                body = tm.group(2)
                for rx, key in _SIGNER_INLINE:
                    if key in done or not vals[key]:
                        continue
                    # 이름표 뒤에 ':'가 있으면 값은 ':' 오른쪽에(11/13 사용자 지적 — '직 위 대표이사 :'처럼 사이에 들어갔고, '성 명 :'은 건너뛰어 비었음)
                    lm = re.search(rf"({rx})(\s*[:：])?( +|$)", body)
                    if not lm:
                        continue
                    if re.match(rf"\s*(?:{re.escape(vals[key])}|대표)" if key == "_rank" else rf"\s*{re.escape(vals[key])}",
                                re.sub("[\ue000-\uf8ff]", "", body[lm.end():])):  # 앞 단계가 넣은 값의 표시 글자는 빼고 봄
                        done.add(key)  # 이미 적힌 값('직급/직위 대표이사')은 그대로
                        continue
                    if lm.group(3) == "" and lm.end() < len(body):
                        continue  # 이름표 뒤에 빈칸 없이 다른 글이 이어짐 — 이름표 아님
                    room = len(lm.group(3))
                    need = _span(vals[key]) + 2
                    at = lm.end(2) if lm.group(2) else lm.end(1)
                    body = body[:at] + " " + _mark(vals[key]) + " " * max(3, room - need) + body[lm.end(3):]
                    done.add(key)
                return tm.group(1) + body + tm.group(3)
            new = _edit_t(seg, put_t)
            if new != seg:
                new = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", new, flags=re.S)
        if new != seg:
            edits.append((m.start(), m.end(), new))
            rep.filled.append(f"보안 서약서 서약자 → {_text(new).strip()[:40]}")
    for a, b, new in reversed(edits):
        xml = xml[:a] + new + xml[b:]
    return xml


_PH = r"[○ｏoOㅇ◯0０](?:[ \u3000]*[○ｏoOㅇ◯0０]){1,}"  # 서명 줄 자리표시 '○○○'·'o o o'·'00회사 대표 000'(숫자 0 — 11/13), 사이 빈칸은 몇 개든(12/22 '○  ○  ○')


def _block_colons(xml: str, cands: list, chars: "_Chars | None", cells: list[tuple[int, int]]) -> dict[int, float]:
    """가운데 정렬 서명 묶음('주 소 : / 업 체 명 : / 대 표 자 :  (인)') 줄마다 원본 ':' 자리 → 묶음끼리 하나로 맞춘 값(문단 시작 → 자리).
    원본은 줄마다 빈칸으로 길이를 맞춰 ':'가 한 줄로 서 있음 — 빈칸·'(인)' 너비 어림이 줄마다 조금씩 틀려도(11/16 '대 표 자:' 줄이
    1.5글자 밀림) 잇달아 놓인 가운데 정렬 줄(문단 6개 안 — 문단 모양이 달라도, 11/16 '대 표 자:' 줄만 모양이 달랐을 수 있음)은 글자 4개 너비 안이면 한 묶음, 묶음 값은 가운데 값."""
    if chars is None:
        return {}
    rows = []
    for s, _e, _label, _seal, bare, n in cands:
        if bare:
            continue
        pm = re.match(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', xml[s:_e])
        if not pm or chars.align(pm.group(1)) != "CENTER":
            continue
        lw = _line_width(xml, s, cells)
        x, xt = _orig_colon_x(xml[s:_e], chars, lw), _orig_colon_x(xml[s:_e], chars, lw, trim=True)
        if x is not None:
            h = max(chars.height(re.search(r'charPrIDRef="(\d+)"', xml[s:_e]).group(1)) if re.search(r'charPrIDRef="(\d+)"', xml[s:_e]) else 1000, 1000)
            _i, left = chars.margins(pm.group(1))
            rows.append((n, max(left, 0), s, x + max(left, 0), h, xt + max(left, 0)))  # 문단 모양이 달라도(왼쪽 여백 포함) 같은 잣대로 비교
    # 원본은 ':'가 나란함 — 줄 끝 빈칸을 넣고 센 자리와 빼고 센 자리 중 잇단 줄의 ':'가 더 모이는 쪽을 그 묶음의 원본 자리로
    # (12/22 고려대 세종 서식 10 '회 사 명 / 주 소 / 대 표 자': 빼고 세야 나란한데 넣고 세서 '대 표 자'만 오른쪽에 남았음)
    runs: list[list] = []
    for row in sorted(rows):
        (runs[-1].append(row) if runs and row[0] - runs[-1][-1][0] <= 6 else runs.append([row]))
    spread = lambda run, k: max(r[k] for r in run) - min(r[k] for r in run)
    picked = []
    for run in runs:
        k = 5 if spread(run, 5) < spread(run, 3) else 3
        picked += [(r[0], r[1], r[2], r[k], r[4]) for r in run]
    out, groups = {}, []
    for row in picked:
        g = next((g for g in groups if row[0] - g[-1][0] <= 6
                  and abs(sorted(r[3] for r in g)[len(g) // 2] - row[3]) <= 4 * row[4]), None)
        (g.append(row) if g is not None else groups.append([row]))
    for g in groups:
        xs = sorted(r[3] for r in g)
        mid = xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2
        if len(xs) >= 3:  # 셋 이상이면 가운데 값(어긋난 한 줄이 끌어당기지 않게), 둘이면 평균
            mid = xs[len(xs) // 2]
        for r in g:
            out[r[2]] = mid - r[1]  # 그 줄 왼쪽 여백 기준으로 되돌림
    return out


_EMP_LABELS = [  # 재직증명서 칸 이름표 → 지정 임원 값(11/25 사용자 — 그리다 정선 제출본 [서식 10])
    (r"성명|이름|성함", lambda a, v: a.get("성명", "")),
    (r"주민등록번호", lambda a, v: a.get("주민등록번호", "")),
    (r"생년월일", lambda a, v: _birth(a.get("주민등록번호", ""))),
    (r"부서/?직위|부서·직위|소속/?직위", lambda a, v: "/".join(x for x in (a.get("부서", ""), a.get("직위", "")) if x)),
    (r"직위|직책|직급", lambda a, v: a.get("직위", "")),
    (r"부서", lambda a, v: a.get("부서", "")),
    (r"소속|회사명|업체명|기업명", lambda a, v: _value("회사명", v)),
    (r"주소|현주소|자택주소", lambda a, v: a.get("주소", "")),
    (r"재직기간|근무기간|입사일", lambda a, v: f"{a['입사일']}~" if a.get("입사일") else ""),
]


_EMP_SLOT = re.compile(r"[.\-~～/년월일부터까지현재]*")


def _fill_employment(xml: str, vault, rep: FillReport) -> str:
    """재직증명서 표('성 명 | __ | 생년월일 | __ / 소 속 / 직 위 / 주 소 / 재직기간')를 위임장 대리인(지정 임원 — vault.agent)으로.
    지일은 vault.agent가 없어 그대로(11/05 직접 기입 서식)."""
    agent = getattr(vault, "agent", None) or {}
    if not agent.get("성명"):
        return xml
    edits = []
    for tbl in _all_tables(xml):
        cells = _cells(xml, tbl)
        labels = {_sq(c.text) for c in cells}
        if not any(re.fullmatch(r"재직(?:기간|일자|사항)?|근무기간|입사(?:일|일자|년월일)", re.sub(r"[()（）]", "", t)) for t in labels):
            continue
        by_pos = {(c.row, c.col): c for c in cells}
        for c in cells:
            lab = re.sub(r"[()（）]", "", _sq(c.text))
            fn = next((f for rx, f in _EMP_LABELS if re.fullmatch(rx, lab)), None)
            target = by_pos.get((c.row, c.col + c.colspan))
            # 빈 칸 또는 날짜 자리표시만 적힌 칸('    .   .   ~ 현재', '년 월 일 부터')도 채움(11/25 — 해남 재직증명서가 빔)
            if fn is None or target is None or not (target.blank or _EMP_SLOT.fullmatch(_sq(target.text))):
                continue
            val = fn(agent, vault)
            if val:
                edits.append((target, val))
                rep.filled.append(f"재직증명서 {lab} → 지정 임원")
    for c, val in sorted(edits, key=lambda e: e[0].start, reverse=True):
        xml = xml[:c.start] + _set_cell(xml[c.start:c.end], [_mark(val)]) + xml[c.end:]
    return xml


def _seal_need(value: str) -> int:
    """서명 줄에 값을 넣을 때 빼야 할 빈칸 수 — 한글 2칸 + 11pt 여유(11/25 사용자 고정 규칙: '(인)'은 절대 다음 줄로 넘기지 않음)."""
    w = _span(value)
    return w + -(-w // 10)


_SIGNER = r"(?:서\s*약\s*자|서\s*약\s*인|확\s*약\s*자|각\s*서\s*인|신\s*청\s*(?:인|자)|제\s*안\s*자|입\s*찰\s*자|제\s*출\s*자)\s*[:：]?"
_CO_PH_ONLY = re.compile(rf"\s*{_SIGNER}\s*{_PH}\s*(?:회\s*사|업\s*체)\s*")  # '서약자 : OOO회사'만 있는 칸·줄


_SIGNER_ANY = r"(?:서\s*약\s*자|서\s*약\s*인|확\s*약\s*자|각\s*서\s*인|신\s*청\s*(?:인|자)|제\s*안\s*자|입\s*찰\s*자|위\s*임\s*(?:자|인))(?:\s*\([^()]{1,10}\))?\s*[:：]?"
_CO_WORD = r"(?:회\s*사\s*명|업\s*체\s*명|기\s*업\s*명|상\s*호\s*명?|법\s*인\s*명)"
_REP_WORD = r"(?:성\s*명|이\s*름|대\s*표\s*자\s*명)"
_REP_LAB2 = r"대\s*표(?:\s*자|\s*이\s*사)?(?:\s*성\s*명)?\s*[:：]?"
_SEALISH = rf"(?:{_SEAL_TAIL}|[(（]\s*(?:서\s*명|날\s*인)[^()（）]{{0,12}}[)）]|(?<![가-힣])인\s*(?:[(（][^()（）]{{0,8}}[)）]\s*)*$)"


def _sign_slots(seg: str, text: str, vault):
    """서명 줄 안의 자리표시 칸(회사·대표)을 찾아 값으로 바꿈 — 바꾼 seg와 넣은 값 목록, 없으면 None(12/03)."""
    if not (re.search(_SEALISH, text) or re.match(rf"\s*{_SIGNER_ANY}", text)):
        return None
    company, name = _value("회사명", vault), _value("대표자", vault)
    brk = lambda w: rf"[\[(（<]\s*{w}\s*[\])）>]"
    co_pats = [  # (패턴, 바꿀 묶음 번호) — 묶음 1은 남기는 이름표
        rf"()({_PH})(?=\s*(?:회\s*사|업\s*체)(?!\s*명))", 
        rf"()({_PH}\s*[(（]\s*{_CO_WORD}\s*[)）])",  # '○○○(업체명)' — 괄호 글까지 회사명으로(12/29)
        rf"({_CO_WORD}\s*[:：]?\s*)({_PH}|{brk(_CO_WORD)})",
        rf"({_SIGNER_ANY}\s*(?<=[:：])\s*)({brk(_CO_WORD)}|{_CO_WORD}(?!\s*[:：]))",  # 쌍점 뒤 값 자리의 낱말만('신청인 업체명'은 이름표)
        rf"([:：]\s*)({brk(_CO_WORD)})",
    ]
    rep_pats = [
        rf"({_REP_LAB2}\s*)({_PH}|{brk(_REP_WORD)})",
        rf"({_SIGNER_ANY}\s*)({_PH}|{brk(_REP_WORD)})(?=\s*{_SEALISH})",
    ]
    st = {"c": False, "n": False}

    def put(body, pats, val, key):
        for pat in pats:
            m = re.search(pat, body)
            if not m:
                continue
            slot = m.group(2)
            if key == "c" and re.fullmatch(_PH, slot.strip()) and re.match(r"\s*(?:회\s*사|업\s*체)", body[m.end():]):
                tail = re.match(r"\s*(?:회\s*사|업\s*체)", body[m.end():])
                end = m.end() + tail.end()
                slot = body[m.start(2):end]
            else:
                end = m.end()
            after = body[end:]
            lead = len(after) - len(after.lstrip(" "))
            cut = min(max(0, _span(val) - _span(re.sub(r"[○◯ㅇ]", "가", slot))), max(0, lead - 1))  # ○는 한글 한 글자 너비
            pad = " " if lead == 0 and after and after[0] not in ")）" else ""
            st[key] = True
            return body[:m.start(2)] + _mark(val) + pad + after[cut:]
        return body

    def each(mm):
        body = mm.group(2)
        if company and not st["c"]:
            body = put(body, co_pats, company, "c")
        if name and not st["n"]:
            body = put(body, rep_pats, name, "n")
        return mm.group(1) + body + mm.group(3)
    out = _edit_t(seg, each)
    # 회사 자리도 서약자 등 이름표도 없는 '대표이사 ○○○ (인)'은 봉투 예시라 그대로(11/04 결정)
    if out == seg or not (st["c"] or re.match(rf"\s*{_SIGNER_ANY}", text)):
        return None
    return out, [v for k, v in (("c", company), ("n", name)) if st[k]]


def _repeated_blocks(xml: str, order: list[tuple[int, int]]) -> set[int]:
    """똑같은 서명 묶음('주 소 : / 업 체 명 : / 성명(대표) : (인)')이 빈 줄만 두고 또 나오면 뒤 묶음의 문단 시작 자리 —
    값은 첫 묶음에만(12/22 사용자 — 국립경주박물관 합의각서·서약서가 두 번 채워짐)."""
    skip: set[int] = set()
    block: list[tuple[int, str]] = []
    prev: list[str] = []
    for s, e in [*order, (-1, -1)]:
        seg = xml[s:e] if s >= 0 else ""
        if re.search(r"<(?:[\w.-]+:)?tbl\b", seg):
            continue
        line = _sq(_text(seg))
        if line:
            block.append((s, line))
            continue
        if not block:
            continue
        lines = [t for _s, t in block]
        if lines == prev and len(lines) >= 2 and any(re.match(r"(?:업체명|기업명|회사명|상호)[^:：]{0,10}[:：]", t) for t in lines):
            skip.update(st for st, _t in block)
        prev, block = lines, []
    return skip


def _repeat_of_filled(xml: str, order: list[tuple[int, int]]) -> set[int]:
    """채운 뒤 글에서, 값이 든 서명 묶음 바로 다음의 같은 이름표 묶음(일부러 비운 것 — `_repeated_blocks`)의 문단 시작 자리.
    긴 값이 다음 줄로 넘어가 줄 수가 달라지므로 쌍점 앞 이름표만 견줌."""
    skip: set[int] = set()
    block: list[tuple[int, str]] = []
    prev, filled = [], False
    for s, e in [*order, (-1, -1)]:
        seg = xml[s:e] if s >= 0 else ""
        if re.search(r"<(?:[\w.-]+:)?tbl\b", seg):
            continue
        line = _sq(_text(seg))
        if line:
            block.append((s, line))
            continue
        if not block:
            continue
        labels = [re.split(r"[:：]", t)[0] for _s, t in block if re.search(r"[:：]", t)]
        if filled and labels == prev and len(labels) >= 2:
            skip.update(st for st, _t in block)
        else:
            filled = any(m and re.sub(rf"[(（][)）]|{_SEAL_TAIL}", "", m.group(1))  # 빈 괄호·'(인)'만 남은 것은 빈 값
                         for m in (re.match(r"(?:업체명|기업명|회사명|상호)[^:：]{0,10}[:：](.*)", t) for _s, t in block))
            prev = labels
        block = []
    return skip


# 쌍점·괄호 없이 '대표'를 붙여 쓴 서명 줄 '신청인 대표        (인)'(12/30 국립공주대 통합서식) — 서명자 낱말 뒤에서만.
# 서명자 없는 '대표        (인)'은 다른 쪽 서명 줄일 수 있어 넣지 않음
_SIGNER_REP = (r"(?:서\s*약\s*[자인]|확\s*약\s*자|각\s*서\s*인|신\s*청\s*[인자]|제\s*안\s*자|입\s*찰\s*자|제\s*출\s*자)"
               r"\s+대\s*표(?:\s*(?:자|이\s*사))?")


def _fill_label_paragraphs(xml: str, vault, rep: FillReport, chars: "_Chars | None" = None, sign_only: bool = False) -> str:
    """표 밖 '업 체 명 :'처럼 이름표만 있는 문단 끝에 값을 붙임(11/04 당진 실적 서식)."""
    tbls = _spans(xml, "tbl")
    # 표 안이어도 여러 줄짜리 칸(서식 본문 칸)의 줄은 채움 — 한 줄짜리 칸은 이름표 칸이라 표 채우기가 옆 칸에 씀(11/04 서식 8·9 서명 줄)
    cells = _all_spans(xml, "tc")  # 표 안 표의 칸도(11/13 — 안쪽 표 이름표 칸 뒤에도 값이 한 번 더 들어갔음)
    single = [(cs, ce) for cs, ce in cells if len(_spans(xml, "p", cs, ce)) <= 1
              and not _CO_PH_ONLY.fullmatch(_text(xml[cs:ce]))]  # '서약자 : OOO회사' 한 칸은 아래 자리표시 규칙이(11/27)
    edits = []
    paras, stack = [], []  # 모든 문단(표 칸 안 문단 포함) — _spans는 맨 바깥만 줌
    for m in re.finditer(r"<(/?)(?:[\w.-]+:)?p\b[^>]*?(/?)>", xml):
        if m.group(2):
            continue
        if not m.group(1):
            stack.append(m.start())
        elif stack:
            paras.append((stack.pop(), m.end()))
    other = _other_party_cells(xml)
    cands = []  # (s, e, 이름표, 서명 줄?, 쌍점 없는 이름표?, 문단 순번)
    party: str | None = None  # 지금 묶음: 'own'(대표사) / 'other'(공동참여자·구성원 — 비움) / None
    multi_done: set[str] = set()  # 한 줄 여러 이름표로 이미 채운 항목 — 아래 묶음(공동참여 구성원 칸)의 같은 줄은 비움
    pair_lines: set[str] = set()  # 이미 본 '회사명 … 대표자' 줄 — 같은 줄이 또 나오면 공동수급 구성원용이라 비움(11/16)
    sign_at: set[int] = set()  # 쌍점 없는 서명 줄('대표자      ㉿') 문단 순번 — 바로 위 '신청인 업체명' 줄도 서명 묶음으로 봄
    # 표 밖 서명 줄은 '발행자 상호 :'처럼 다른 쪽 이름표가 붙어도 채움(11/05 사용자 요청: 서식 28 확약서 포함, 대표자 서명이 있는 서식엔 자동 기재 —
    # 11/04의 '발행자 서명 줄 비움'을 바꿈). 표 안 발행자·제조사 줄(_other_party_cells)은 그대로 비움.
    order = sorted(paras)
    repeated = _repeated_blocks(xml, order)
    open_lines: list[tuple[int, int, str]] = []  # 회사 쪽 줄(마지막 '대표자 :' 채우기 대상)
    lab_ph_at = -9  # 바로 앞에서 채운 '서 약 자: 회사명 ○○○' 줄 차례 — 다음 줄 '대 표 ○○○ (인)'을 같은 묶음으로(11/20)
    for n, (s, e) in enumerate(order):
        if s in repeated or any(ts >= s and te <= e for ts, te in tbls) or any(cs <= s and e <= ce for cs, ce in single + other):
            continue
        if sign_only:
            # 직접 기입 서식은 표 안(사람별 칸)은 건드리지 않음 — 단 회사 서명 묶음('업체명 : / 주소 : / 대표자 : (인)')이 든 칸은 채움
            # (11/06 과거 제안요청서 검사: 재직증명서 아래 발급 회사 서명 묶음이 표 칸 안이라 비어 있었음)
            box = next(((cs, ce) for cs, ce in cells if cs <= s and e <= ce), None)
            if box is not None:
                bt = _text(xml[box[0]:box[1]])
                if not (re.search(_SEAL_TAIL, bt) and re.search(r"업\s*체\s*명|기\s*업\s*명|회\s*사\s*명|상\s*호", bt)):
                    continue
        text = _text(xml[s:e])
        # 위탁·수탁 서명란 머리 줄 '위탁자' / '수탁자'(11/13 사용자 제보 — 두 칸에 같은 지일 주소가 들어감):
        # 위탁자 = 일을 맡기는 발주기관 → 비움, 수탁자 = 맡아 하는 지일 → 채움. 머리 줄 아래 이름표 줄은 다음 머리까지 같은 묶음
        role = re.fullmatch(r"\s*(?:[○●◦□■▪·\-]\s*)?(위\s*탁|수\s*탁)\s*(?:자|기\s*관|업\s*체|사)\s*(?:\([^()]{0,20}\))?\s*[:：]?\s*", text)
        if role:
            party = "other" if _sq(role.group(1)) == "위탁" else "own"
            continue
        # '○○원장 (발주자)' / '(업체명) 대표 (계약자)' 머리 — 발주자 묶음은 비움(12/30 국립중앙의료원 비밀유지 계약서)
        role = re.search(r"[(（]\s*(발\s*주\s*(?:자|기\s*관)|계\s*약\s*(?:상\s*대\s*)?자)\s*[)）]\s*$", text)
        if role and not re.search(r"[:：]", text):
            party = "other" if _sq(role.group(1)).startswith("발주") else "own"
            continue
        # '○ 대 표 사      업 체 명 :' / '○ 공동참여자      업 체 명 :'처럼 묶음 머리가 앞에 붙은 이름표 줄(11/06 청주 서식) —
        # 머리는 떼고 이름표만 보고, 공동참여자·구성원 묶음 아래 줄(업체명·주소·대표자)은 다른 회사 칸이라 비움
        got = _party_head(text)
        if got:
            party = got[0] or party
            text = got[1] or text
        elif _sq(text) and not re.search(r"[:：]", text) and not re.search(_SEAL_TAIL, text):
            party = None  # 이름표 아닌 글 줄('청주시장 귀하')에서 묶음이 끝남
        if party == "other":
            continue
        # 표 밖이나 한 칸 안에 '회사명:      대표자:      (인)' 줄이 똑같이 또 나오면 공동수급 구성원용 — 첫 줄에만(11/16 사용자 요청)
        if _PARTY_PAIR.search(_sq(text)):
            if _sq(text) in pair_lines:
                continue
            pair_lines.add(_sq(text))
        open_lines.append((s, e, text))
        # 본문 '당사는 서울특별시에서 시행하는            계약업체로서'의 빈칸 = 공고명(11/13 사용자 요청, 별지서식 24)
        if not sign_only and _value("_title", vault) and re.search(r"(?:시행|발주)하는\s{5,}(?:계약업체|사업|용역|공사)", text):
            title = _value("_title", vault)
            seg = _sub_t(xml[s:e], r"((?:시행|발주)하는)( {5,})", lambda mm: f"{mm.group(1)} {_mark(title)} ")
            if seg != xml[s:e]:
                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                edits.append((s, e, seg))
                rep.filled.append(f"본문 사업명 빈칸 → {title[:40]}")
                continue
        if sign_only and not re.search(_SEAL_TAIL, text) and not re.search(r"업\s*체\s*명|기\s*업\s*명|상\s*호|회\s*사\s*명|주\s*소|제\s*안\s*사", text):
            continue
        # 쌍점 없는 서명 줄 '서 약 자 상 호          대표자          (인)'(11/16 사용자 지적 — 상호·대표자 둘 다 빔:
        # 쌍점 있는 '업체명 : … 대표자 :' 규칙과 '서 약 자      (인)' 규칙 어느 쪽에도 안 맞았음) → 상호 뒤 회사명, 대표자 뒤 대표자 이름
        sign3 = re.fullmatch(rf"\s*(?:서\s*약\s*(?:자|인)|확\s*약\s*자|각\s*서\s*인|신\s*청\s*(?:인|자)|제\s*안\s*자|입\s*찰\s*자|제\s*출\s*자)\s+"
                             rf"(?:상\s*호|업\s*체\s*명|기\s*업\s*명|회\s*사\s*명)\s*대\s*표\s*(?:자|이\s*사)\s*{_SEAL_TAIL}.*", text, re.S)  # 빈칸이 탭이면 글이 붙어 읽힘
        # '회사명:          대표이사          (인)'(12/22 사용자 — 대표이사 뒤 ':'이 없어 줄 전체를 건너뜀)
        sign3 = sign3 or re.fullmatch(rf"\s*(?:상\s*호|업\s*체\s*명|기\s*업\s*명|회\s*사\s*명)\s*[:：]\s{{2,}}대\s*표\s*(?:자|이\s*사)\s{{2,}}{_SEAL_TAIL}\s*", text, re.S)
        if sign3 and _value("회사명", vault) and _value("대표자", vault):
            sign_at.add(n)
            company, name = _value("회사명", vault), _value("대표자", vault)

            def put3(mm, st):
                body = mm.group(2)
                for key, lab, val in (("c", r"(?:상\s*호|업\s*체\s*명|기\s*업\s*명|회\s*사\s*명)", company), ("n", r"대\s*표\s*(?:자|이\s*사)", name)):
                    if st[key]:
                        continue
                    body, k = re.subn(rf"({lab}(?:\s*[:：])?)( {{2,}}|$)",
                                      lambda m2, v=val: m2.group(1) + (" " if m2.group(1)[-1] in ":：" else "  ") + _mark(v)
                                      + (" " * max(2, len(m2.group(2)) - _span(v) - 2) if m2.group(2) else ""),
                                      body, count=1)
                    st[key] = bool(k)
                return mm.group(1) + body + mm.group(3)
            seg = _edit_t(xml[s:e], lambda mm, st={"c": False, "n": False}: put3(mm, st))
            if seg != xml[s:e]:
                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                edits.append((s, e, seg))
                rep.filled.append(f"서명 줄 → {company} · 대표자 {name}")
            continue
        # 한 줄에 회사 이름표와 대표자 이름표가 같이 — '업체명 :      대표자 :      (인)'·'제안업체 :      대표자 :'(11/06 과거 제안요청서 검사)
        two = re.fullmatch(rf"\s*(?:업\s*체\s*명|기\s*업\s*명|상\s*호|회\s*사\s*명|제\s*안\s*업\s*체)\s*(?:[:：]\s{{2,}}|\s{{2,}}/\s*)대\s*표\s*(?:자|이\s*사)\s*[:：]\s*(?:{_SEAL_TAIL}|[(（])?\s*", text)  # '업체명      / 대표자 :   (인)'도(11/10 경남교육청 서약서)
        if two and _value("회사명", vault) and _value("대표자", vault):
            company, name = _value("회사명", vault), _value("대표자", vault)

            def put_two(mm, state={"c": False, "n": False}):
                body = mm.group(2)
                if not state["c"]:
                    body, k = re.subn(r"((?:업\s*체\s*명|기\s*업\s*명|상\s*호|회\s*사\s*명|제\s*안\s*업\s*체)\s*[:：]?)( {2,})(?=\S)",
                                      lambda m2: f"{m2.group(1)} {_mark(company)}" + " " * max(2, len(m2.group(2)) - _seal_need(company) - 1), body, count=1)
                    state["c"] = bool(k)
                if not state["n"]:
                    body, k = re.subn(r"(대\s*표\s*(?:자|이\s*사)\s*[:：])( *)",
                                      lambda m2: f"{m2.group(1)} {_mark(name)}" + " " * max(1, len(m2.group(2)) - _seal_need(name) - 1), body, count=1)
                    state["n"] = bool(k)
                return mm.group(1) + body + mm.group(3)
            seg = _edit_t(xml[s:e], lambda mm, st={"c": False, "n": False}: put_two(mm, st))
            if seg != xml[s:e]:
                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                edits.append((s, e, seg))
                rep.filled.append(f"서명 줄 → {company} · 대표자 {name}")
            continue
        # 한 줄에 회사 정보 이름표가 둘 이상 — '주    소 :      전화번호 :'·'대표업체명:      대표자:      (인)'(11/10 과거 제안요청서 검사)
        multi = _multi_labels(text)
        if multi and all(_value(k, vault) for _, k in multi if k != "_skip") and not any(k in multi_done for _, k in multi):
            seg, done = _fill_multi(xml[s:e], multi, vault)
            if done:
                seg = _keep_next_column(xml[s:e], multi, vault, chars, _line_width(xml, s, cells)) or seg
                multi_done.update(k for _, k in multi if k != "_skip")
                edits.append((s, e, seg))
                rep.filled.append("한 줄 이름표 → " + " · ".join(done))
            continue
        # 쌍점 없는 서명 줄 '서 약 자          (인) (사용인감)'(서식 18 보안서약서) — 이름표와 (인) 사이 빈칸에 대표자 이름
        # '신청인(대표사)          (인)'(11/13 운리단길 별지서식 1 입찰참가신청서)도 같은 모양
        bare = re.fullmatch(rf"\s*((?:{_SIGNER_REP}|서\s*약\s*자|서\s*약\s*인|확\s*약\s*자|각\s*서\s*인|대\s*표\s*(?:자|이\s*사)(?:\s*성\s*명)?|(?:신\s*청\s*(?:인|자)|제\s*안\s*자|입\s*찰\s*자|제\s*출\s*자)(?:\s*\([^()]{{1,10}}\))?)(?:\s*\(\s*대\s*표\s*(?:자|이\s*사)?\s*\))?(?:\s*[:：])?)(\s{{3,}})((?:{_SEAL_TAIL}|인(?=\s*(?:[(（][^()（）]{{1,8}}[)）]\s*)*$)).*)", text, re.S)  # 괄호 없는 '서 약 자      인'(11/13 제천)·'인(사용인감)'(11/23 안성시)
        if bare and re.search(r"[:：]\s*$", bare.group(1)) and not bare.group(3).startswith("인"):
            bare = None  # 쌍점 + '(인)' 줄은 쌍점 서명 줄 규칙(_after_colon — ':' 자리·(인) 자리 고정)이 맡음. 쌍점 + 괄호 없는 '인'만 여기(12/03)
        if bare:
            sign_at.add(n)
        if bare and _value("대표자", vault):
            name = _value("대표자", vault)
            gap = bare.group(2)

            def put_name(mm, done=[]):
                body = mm.group(2)
                if done:
                    return mm.group(0)
                m2 = re.search(r"((?:" + _SIGNER_REP + r"|서\s*약\s*자|서\s*약\s*인|확\s*약\s*자|각\s*서\s*인|대\s*표\s*(?:자|이\s*사)(?:(?:\s|<[^<>]*/>)*성\s*명)?|(?:신\s*청\s*(?:인|자)|제\s*안\s*자|입\s*찰\s*자|제\s*출\s*자)(?:\s*\((?!\s*(?:인|서명|날인|직인|서명\s*또는\s*(?:날)?인)\s*\))[^()]{1,10}\))?)(?:\s*\(\s*대\s*표\s*(?:자|이\s*사)?\s*\))?(?:\s*[:：])?)( {3,})", body)  # '(인)'은 덧붙임 괄호 아님
                if not m2:
                    return mm.group(0)
                done.append(1)
                # '(인)'은 절대 다음 줄로 넘기지 않음(11/25 사용자 고정 규칙 — '신청인   이가은' / '(인)'으로 나뉨):
                # 넣는 너비는 글자 수가 아니라 한글 2칸 + 11pt 여유로 셈, 빈칸이 모자라면 (인) 뒤 → 줄 앞 빈칸 순으로 줄임
                room = len(m2.group(2))
                need = 2 + _span(name) + -(-_span(name) // 10)
                cut = max(0, need + 1 - room)
                tail = body[m2.end():]
                if cut:
                    t = len(tail) - len(tail.rstrip(" "))
                    tail = tail[:len(tail) - min(t, cut)] if t else tail
                    cut -= min(t, cut)
                head = body[:m2.end(1)]
                if cut:
                    lead = len(head) - len(head.lstrip(" "))
                    head = head[min(lead, cut):]
                # 쌍점 뒤면 ': 이름'(값은 ':' 바로 옆 — 12/03 안전보건관리 준수 서약서 '대표자 :      인')
                body = head + (" " if head.rstrip().endswith((":", "：")) else "  ") + _mark(name) + " " * max(1, room - need) + tail
                return mm.group(1) + body + mm.group(3)
            seg = _edit_t(xml[s:e], put_name)
            if seg != xml[s:e]:
                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                edits.append((s, e, seg))
                rep.filled.append(f"서명 줄 {_sq(bare.group(1))} → {name}")
            del gap
            continue
        # 쌍점 뒤에 '업체 대표'·'대표이사'가 미리 적힌 서명 줄 '서 약 자 : 업체 대표          (인)'(11/11 사용자 제보 — 성명이 비었음)
        # → 그 글 뒤 빈칸에 대표자 이름(빈칸은 이름 너비만큼 뺌, 모자라면 줄 앞 들여쓰기를 줄임)
        pre = re.fullmatch(rf"\s*(?:서\s*약\s*자|서\s*약\s*인|확\s*약\s*자|각\s*서\s*인|신\s*청\s*(?:인|자)|제\s*안\s*자|입\s*찰\s*자|제\s*출\s*자)"
                           # 쌍점 없이 '서약자      회사 대표          (인)'(12/30 사용자 제보)은 '업체·회사'가 적혀 있을 때만
                           rf"(?:\s*[:：]\s*|\s{{2,}}(?=업\s*체|회\s*사))((?:업\s*체|회\s*사)?\s*대\s*표(?:\s*자|\s*이\s*사)?)\s{{3,}}{_SEAL_TAIL}.*", text)
        if pre and _value("대표자", vault):
            name = _value("대표자", vault)

            def put_pre(mm, done=[]):
                body = mm.group(2)
                m2 = None if done else re.search(r"((?:업\s*체|회\s*사)?\s*대\s*표(?:\s*자|\s*이\s*사)?)( {3,})", body)
                if not m2:
                    return mm.group(0)
                done.append(1)
                need = _span(name) + 1 + -(-_span(name) // 10)
                room = len(m2.group(2))
                body = body[:m2.end(1)] + " " + _mark(name) + " " * max(2, room - need) + body[m2.end():]
                cut = max(0, need + 2 - room)
                if cut:
                    lead = len(body) - len(body.lstrip(" "))
                    body = body[min(lead, cut):]
                return mm.group(1) + body + mm.group(3)
            seg = _edit_t(xml[s:e], put_pre)
            if seg != xml[s:e]:
                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                edits.append((s, e, seg))
                rep.filled.append(f"서명 줄 {_sq(pre.group(1))} → {name}")
                continue
        # '신청인 : 대표자 (주)        대표자 성명 :        (인)' — '(주)' 뒤·'성명 :' 뒤가 빈 서명 줄(11/04 서식 2)
        if re.search(r"\(주\)\s{3,}", text) and re.search(rf"성\s*명\s*[:：]\s{{3,}}(?:{_SEAL_TAIL})?\s*$", text) \
                and re.match(r"\s*(?:신청인|제안자|입찰자|신청자|대표자)", text):
            company, name = _value("회사명", vault), _value("대표자", vault)
            if company and name:
                corp = company if company.startswith("(주)") else f"(주){re.sub(r'^주식회사\s*', '', company)}"

                def fill_t(mm):
                    body = mm.group(2)
                    body = re.sub(r"\(주\)( {3,})", lambda m2: _mark(corp) + " " * max(3, len(m2.group(1)) - _seal_need(corp) + 3), body, count=1)
                    body = re.sub(r"(성\s*명\s*[:：])( {3,})", lambda m2: f"{m2.group(1)} {_mark(name)}" + " " * max(1, len(m2.group(2)) - _seal_need(name) - 1), body, count=1)
                    return mm.group(1) + body + mm.group(3)
                seg = _edit_t(xml[s:e], fill_t)
                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                edits.append((s, e, seg))
                rep.filled.append(f"서명 줄 → {corp} 대표자 성명 {name}")
            continue
        # 이름표 뒤에 자리표시가 오는 서명 묶음 '서 약 자:  회사명  ○ ○ ○' / '대  표  ○ ○ ○  (인)'(11/20 군산 청렴계약 이행서약서 —
        # 예전 규칙은 '○○○회사 대표 ○○○'처럼 자리표시가 앞인 한 줄만 알았음). 회사 줄은 서약자·신청인 등 이름표가 붙을 때만,
        # 대표 줄은 같은 줄이나 바로 앞 두 줄 안에서 회사 줄을 채웠을 때만(봉투 예시 '대표이사 ○○○ (인)'은 그대로 — 11/04 결정)
        signer = r"(?:서\s*약\s*자|서\s*약\s*인|확\s*약\s*자|각\s*서\s*인|신\s*청\s*(?:인|자)|제\s*안\s*자|입\s*찰\s*자|제\s*출\s*자)\s*[:：]?"
        # '서약자:          대    표 :          (서명 또는 날인)'(11/23 사용자 — 띄어쓰기 무시하고 서명란에 '대표'가 있으면 대표자 성함):
        # 서약자 뒤 = 회사명, '대 표 :' 뒤 = 대표자. 한 글 조각 안에 있을 때만(빈칸·탭)
        seal2 = r"(?:" + _SEAL_TAIL + r"|[(（]\s*서\s*명\s*또\s*는\s*날\s*인\s*[)）])"
        if re.fullmatch(rf"\s*{signer}\s+대\s*표\s*[:：]\s+{seal2}\s*", text) and _value("대표자", vault):
            company, name = _value("회사명", vault), _value("대표자", vault)

            def two(mm):
                body = mm.group(2)
                m2 = re.fullmatch(rf"(\s*{signer})([ \t]+)(대\s*표\s*[:：])([ \t]+)({seal2}.*)", body, re.S)
                if not m2:
                    return mm.group(0)
                g1 = " " * max(2, len(m2.group(2)) - _span(company) - 1) if company else m2.group(2)
                g2 = " " * max(2, len(m2.group(4)) - _span(name) - 1)
                body = (m2.group(1) + (" " + _mark(company) if company else "") + g1 + m2.group(3) + " " + _mark(name) + g2 + m2.group(5))
                return mm.group(1) + body + mm.group(3)
            seg = _edit_t(xml[s:e], two)
            if seg != xml[s:e]:
                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                edits.append((s, e, seg))
                rep.filled.append(f"서명 줄 → {company} · 대표 {name}")
                continue
        co_lab = r"(?:회\s*사\s*명|업\s*체\s*명|기\s*업\s*명|상\s*호|회\s*사)\s*[:：]?"
        rep_lab = r"대\s*표(?:\s*자|\s*이\s*사)?\s*[:：]?"
        co_ph = re.fullmatch(rf"\s*{signer}\s*{co_lab}\s*{_PH}\s*(?:{rep_lab}\s*{_PH}\s*(?:{_SEAL_TAIL}|인)?(?:\s*{_SEAL_TAIL})*\s*)?", text)
        rep_ph = re.fullmatch(rf"\s*{rep_lab}\s*{_PH}\s*(?:{_SEAL_TAIL}|인)?(?:\s*{_SEAL_TAIL})*\s*", text) if n - lab_ph_at <= 2 else None
        if co_ph or rep_ph:
            company, name = _value("회사명", vault), _value("대표자", vault)
            vals = ([(co_lab, company)] if co_ph else []) + ([(rep_lab, name)] if rep_ph or (co_ph and re.search(rf"{rep_lab}\s*{_PH}", text)) else [])
            seg = xml[s:e]
            for lab, val in vals:
                if not val:
                    continue
                seg = re.sub(rf"({lab}\s*)({_PH})", lambda mm: mm.group(1) + _mark(val) + " " * max(1, _span(mm.group(2)) - _span(val)),
                             seg, count=1)
            if seg != xml[s:e]:
                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                edits.append((s, e, seg))
                rep.filled.append(f"서명 줄 자리표시 → {' · '.join(v for _l, v in vals if v)}")
                if co_ph:
                    lab_ph_at = n
            continue
        # '서약자 : OOO회사'만 있는 칸·줄(11/27 사용자 지적 — 대표가 옆 칸 '대 표 : | (서명 또는 날인)'이라 아래 한 줄 규칙에 안 맞음)
        co_only = _CO_PH_ONLY.fullmatch(text)
        if co_only and _value("회사명", vault):
            company = _value("회사명", vault)
            seg = _sub_t(xml[s:e], rf"{_PH}\s*(?:회\s*사|업\s*체)", lambda mm: _mark(company))
            if seg != xml[s:e]:
                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                edits.append((s, e, seg))
                rep.filled.append(f"서명 줄 자리표시 → {company}")
                lab_ph_at = n
            continue
        # 서약자 줄 회사 자리표시 '○○○사'·'제안업체명'(12/03 충북수학체험센터 청렴서약서·서약서 — '○○○회사·업체'만 알았음)
        co_word = re.fullmatch(rf"\s*{signer}\s*({_PH}\s*사|제\s*안\s*업\s*체\s*명)\s+대\s*표(?:\s*자|\s*이\s*사)?\s*[:：]?\s*(?:{_PH}|[가-힣]{{2,4}})\s*(?:{_SEAL_TAIL}|[(（]서명[^()（）]*[)）])?\s*", text)
        if co_word and _value("회사명", vault):
            company, name = _value("회사명", vault), _value("대표자", vault)
            seg = _sub_t(xml[s:e], rf"{_PH}\s*사(?=\s)|제\s*안\s*업\s*체\s*명", lambda mm: _mark(company))
            if name:
                seg = _sub_t(seg, rf"(대\s*표(?:\s*자|\s*이\s*사)?(?:\s*[:：])?\s*){_PH}", lambda mm: mm.group(1) + _mark(name))
            if seg != xml[s:e]:
                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                edits.append((s, e, seg))
                rep.filled.append(f"서명 줄 자리표시 → {company}")
            continue
        # 서약 문장 첫머리 빈 괄호 '(          )는 본 용역을 수행함에 있어 …'(12/03 안전보건관리 준수 서약서)·'○○○(업체명)은 …'(12/29) = 회사명
        blank = rf"(?:[(（]\s{{3,}}[)）]|{_PH}\s*[(（]\s*{_CO_WORD}\s*[)）])"
        if re.match(rf"\s*{blank}\s*(?:은|는|이|가)\s", text) and re.search(r"서약|확약|이행|준수", text) and _value("회사명", vault):
            company = _value("회사명", vault)
            last = re.sub(r"[^가-힣]", "", company)[-1:] or "가"
            batchim = (ord(last) - 0xAC00) % 28 != 0  # 받침이면 '은·이'('(주)지일은'), 아니면 '는·가'('(주)그리다는')
            pick = {"은": "은" if batchim else "는", "는": "은" if batchim else "는", "이": "이" if batchim else "가", "가": "이" if batchim else "가"}
            seg = _sub_t(xml[s:e], rf"{blank}(\s*)(은|는|이|가)(?=\s)", lambda mm: _mark(company) + mm.group(1) + pick[mm.group(2)])
            if seg != xml[s:e]:
                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                edits.append((s, e, seg))
                rep.filled.append(f"서약 문장 회사 자리 → {company}")
            continue
        # 서식에 '○○○업체 대표자 :   ○○○ (인)'처럼 자리표시가 미리 적힌 서명 줄(11/04 서식 19)
        # (11/13 사용자 요청) 앞에 이름표가 붙고 쌍점 없는 '서 약 자 : ○○○회사    대표 ○○○ (서명 또는 날인)'도
        # 자리표시 글자는 ○ 말고도 'o o o'(영문 o 띄어 씀 — 11/13 별지서식 24 근로자 권리보호 이행 서약서)·ｏ·ㅇ·◯
        ph = re.fullmatch(rf"\s*(?:[^:：○]{{1,16}}[:：])?\s*{_PH}\s*(?:업체|회사)\s*(대\s*표(?:\s*자|\s*이\s*사)?)\s*[:：]?\s*{_PH}\s*({_SEAL_TAIL}|인)?\s*", text)
        if ph:
            company, name = _value("회사명", vault), _value("대표자", vault)
            if company and name:
                seg = _sub_t(xml[s:e], rf"{_PH}(\s*)(?=업체|회사)(?:업체|회사)", lambda mm: _mark(company) + mm.group(1))
                # 이름은 쌍점 바로 옆에(11/11 사용자 요청 — 예전엔 자리표시 앞 빈칸을 그대로 둬서 '대표자 :         이운봉 (인)'),
                # 쌍점 뒤 빈칸은 이름 뒤로 옮겨 줄 길이·(인) 자리 유지
                # '000(인)'처럼 자리표시에 '(인)'이 붙어 있으면 이름 뒤 한 칸
                seg = _sub_t(seg, rf"(대\s*표(?:\s*자|\s*이\s*사)?(?:\s*[:：])?)(\s*){_PH}",
                             lambda mm: f"{mm.group(1)} {_mark(name)}" + " " * max(0, len(mm.group(2)) - 1)
                             + (" " if len(mm.group(2)) <= 1 and mm.string[mm.end():mm.end() + 1] in ("(", "（") else ""))
                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                edits.append((s, e, seg))
                rep.filled.append(f"서명 줄 자리표시 → {company} 대표자 {name}")
            continue
        # (12/03 사용자 '어떤 서식이든') 서명 줄의 자리표시 칸은 모양에 상관없이 — 위 규칙들이 못 잡은 줄만.
        # 회사 자리 = '○○○회사'·'회사명 ○○○'·값 자리에 이름표 낱말이 적힌 '서약자 : 업체명'·'[업체명]',
        # 대표 자리 = '대표(자·이사) ○○○'·'대표자 [성명]'·'서약자 : ○○○ (인)' → 자리표시를 지우고 회사명·대표자(빈칸은 넣은 너비만큼 줄임)
        got = _sign_slots(xml[s:e], text, vault)
        if got:
            seg, done = got
            seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
            edits.append((s, e, seg))
            rep.filled.append("서명 줄 자리표시 → " + " · ".join(done))
            lab_ph_at = n
            continue
        # 한 줄에 이름표가 둘 이상인 '전화번호 :      (FAX :      )'(11/05 국민안전체험관 서식 12) — 빈자리마다 값
        # 괄호 안 '(전화 :      )'도(11/20 사용자 제보 — 일반현황 소재지 칸 '(전화 : ) / (FAX : …)'에서 FAX만 들어감) — '(인)' 붙은 줄(증명서 발급기관)은 빼고
        if len(_INLINE_LOOSE.findall(text)) >= 2 or re.search(r"[(（]\s*(?:FAX|Fax|팩스|E-?mail|이메일)\s*(?:번\s*호\s*)?[:：]", text) \
                or re.search(r"[(（]\s*(?:전\s*화(?:\s*번\s*호)?|TEL|Tel)\s*[:：]\s*[)）]?\s*$", text) and not re.search(r"[(（]\s*인\s*[)）]", text):
            seg, done = _fill_inline(xml[s:e], vault, loose=True)
            if done:
                edits.append((s, e, seg))
                rep.filled += done
            continue
        # '업 체 명:          (전화번호)'처럼 쌍점 뒤 빈칸 끝에 다른 항목 이름을 괄호로 적어 둔 줄(11/12 당진 서식 — 업체명·전화 둘 다 비었음)
        # → 쌍점 뒤에 앞 항목 값, 괄호 안에 괄호 항목 값('(031-…)'). 두 항목 다 회사 정보로 알아볼 때만.
        slot = re.fullmatch(r"\s*(.{2,16}?)\s*[:：]\s{2,}[(（]\s*([^()（）:：]{2,12}?)\s*[)）]\s*", text)
        if slot:
            k1, k2 = _label_key(slot.group(1)), _label_key(slot.group(2))
            v1, v2 = (_value(k1, vault) if k1 else ""), (_value(k2, vault) if k2 else "")
            if v1 and v2 and k1 != k2:
                inner = r"\s*".join(re.escape(ch) for ch in re.sub(r"\s+", "", slot.group(2)))

                def put_slot(mm, st={"a": False, "b": False}):
                    body = mm.group(2)
                    if not st["a"]:
                        body, k = re.subn(r"([:：])( {2,})", lambda m2: f"{m2.group(1)} {_mark(v1)}"
                                          + " " * max(2, len(m2.group(2)) - _span(v1) - 1), body, count=1)
                        st["a"] = bool(k)
                    if not st["b"]:
                        body, k = re.subn(rf"([(（])\s*{inner}\s*([)）])", lambda m2: f"{m2.group(1)}{_mark(v2)}{m2.group(2)}", body, count=1)
                        st["b"] = bool(k)
                    return mm.group(1) + body + mm.group(3)
                seg = _edit_t(xml[s:e], lambda mm, st={"a": False, "b": False}: put_slot(mm, st))
                if seg != xml[s:e]:
                    seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                    edits.append((s, e, seg))
                    rep.filled.append(f"이름표 + 괄호 자리 → {_sq(slot.group(1))} {v1[:20]} · {_sq(slot.group(2))} {v2[:20]}")
                    continue
        # '제안사 : 회사명 기입'·'대표자 : 법인대표자명 기입      (인)'(12/30 사용자 — 대전 통합서식) — 값 자리의 작성 안내는 지우고 값
        hint = re.fullmatch(rf"\s*(?:[○●◦□■▪·\-❍]\s*)?(제\s*안\s*사|회\s*사\s*명|업\s*체\s*명|상\s*호|대\s*표\s*(?:자|이\s*사))\s*[:：]\s*"
                            rf"([가-힣() ]{{2,16}}?기\s*(?:입|재))\s*(?:{_SEAL_TAIL})?\s*", text)
        if hint:
            key = "대표자" if _sq(hint.group(1)).startswith("대표") else "회사명"
            guide, value = hint.group(2), _value(key, vault)
            if value and re.search("대표" if key == "대표자" else "회사|업체|상호|법인(?!대표)", _sq(guide)):
                def put_hint(mm, guide=guide, value=value):
                    pad = len(mm.group(3)) + _span(guide) - _span(value)  # '(인)'은 원래 자리
                    return mm.group(1) + _mark(value) + (" " * max(2, pad) if mm.group(3) else "")
                seg = _sub_t(xml[s:e], rf"([:：]\s*)({re.escape(guide)})( *)", put_hint)
                if seg != xml[s:e]:
                    seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                    edits.append((s, e, seg))
                    rep.filled.append(f"작성 안내 → {_sq(hint.group(1))} {value[:40]}")
                    continue
        # '업 체 명 :' 또는 서명 줄 '대표자 :          (인)'(11/04 서식 8·9) · '신청인(대표자) :      (인 또는 서명)'(서식 1)
        # 쌍점 뒤에 '(대표사)'가 미리 적힌 줄 '업 체 명 :  (대표사)'(11/13 사용자 지적: 부산 업사이클센터 — 업체명이 빔)도 — 값은 '(대표사)' 앞에
        # (인) 뒤 덧붙인 괄호 '대 표 자 :      (인)(사용인감)'(11/20 사용자 제보 — 대표자 이름이 빠졌음)도 서명 줄
        m = re.fullmatch(rf"\s*(.{{2,16}}?)\s*[:：]\s*({_SEAL_TAIL}(?:\s*[(（][^()（）]{{1,8}}[)）])*|[(（]\s*(?:공\s*동\s*)?대\s*표\s*사\s*[)）]|[(（][^()（）]{{1,8}}[)）])?\s*", text)
        # '대 표 자 :      (인)  * 반드시 법인인감 날인' — 도장 글 뒤 '*'·'※' 안내는 있어도 됨(12/30 사용자 제보)
        m = m or re.fullmatch(rf"\s*(.{{2,16}}?)\s*[:：]\s*({_SEAL_TAIL})\s*[*＊∗※].{{0,30}}", text)
        # 쌍점 뒤에 짧은 괄호 덧붙임('(법인인감)'·'(대표사)' …)만 있어도 이름표 줄 — 12/21 전남도청 조형물 사용인감계 '대 표 자 :      (법인인감)'
        if m:
            cands.append((s, e, m.group(1), bool(m.group(2)) and bool(re.match(_SEAL_TAIL, m.group(2))), False, n))
        elif _bare_label(text):  # 표 칸 안 줄은 머리글일 수 있어 — 칸 안이면 바로 옆 줄이 서명 줄일 때만(아래에서 거름)
            in_cell = any(cs <= s and e <= ce for cs, ce in cells)
            cands.append((s, e, _bare_label(text), False, "cell" if in_cell else True, n))
    bare_at = {c[5] for c in cands if c[4]} | sign_at
    # 대표자가 서명하는 보안각서(11/16 사용자 결정) — 참여인력용 각서는 사람마다 다르니 그대로 비움
    memo = re.search(r"보\s*안\s*각\s*서", _text(xml)) and not re.search(r"참\s*여\s*인\s*력", _text(xml))
    colon_at = _block_colons(xml, cands, chars, cells)
    order_text = [_text(xml[a:b]) for a, b in order]
    pledge_for, mode = [], ""  # 문단마다 '(○○용)' 서약서의 ○○ — 다음 서식 머리에서 끝
    for text in order_text:
        if re.match(r"[\[【<〔]?(?:서식|양식|별지|붙임|첨부)", _sq(text)):
            mode = ""
        f = _PLEDGE_FOR.search(text)
        mode = _sq(f.group(1)) if f else mode
        pledge_for.append(mode)

    def company_pair(n: int, s: int) -> bool:
        """'상 호 : / 성 명 : (인)' 묶음(12/31 한국관광공사 입찰유의서) — 상호 바로 아래 도장 줄의 성명은 대표자.
        대표자 줄이 따로 있거나 대리인·발급기관·참여인력 묶음이면 아님."""
        keys = {n2: _label_key(l2) for _s2, _e2, l2, _sl2, _b2, n2 in cands if abs(n2 - n) <= 3}
        near = _sq("".join(order_text[max(0, n - 3):n + 1]))
        return keys.get(n - 1) == "회사명" and "대표자" not in keys.values() \
            and not re.search(r"대리|수임|위임|발급|발행|확인|참여|담당|재직|공동|구성원|인력|직원", near + pledge_for[n]) \
            and not _in_certificate(xml, s)

    for s, e, label, seal, bare, n in cands:
        if bare == "cell" and not ({n - 1, n + 1} & sign_at):
            continue  # 표 칸 안 쌍점 없는 이름표는 서명 묶음('신청인 업체명' / '대표자     ㉿')일 때만(11/06 청주 신청서)
        if bare and not ({n - 1, n + 1} & bare_at):
            continue  # 혼자 있는 '주소' 같은 줄은 제목일 수 있음
        key = _BARE_LABELS[label] if bare else _label_key(label)
        # '제안사 :' 서명 줄 = 회사명(12/30 사용자). 표 이름표 칸은 평가표의 '제안사' 열이 있어 여기(쌍점 줄)에서만
        if not key and not bare and re.sub(r"[\s□■○●❍◦•▪·\-]", "", label) == "제안사":
            key = "회사명"
        if not key and _sq(label) == "기관명" and re.search(r"각\s*서|확\s*약\s*서|서\s*약\s*서", _text(xml)) \
                and not any(cs <= s and e <= ce for cs, ce in single):
            key = "회사명"  # 각서·확약서 끝 '기관명 :  / 대표자 : (인)' = 입찰자(11/05 창업진흥원 서식 7) — 증명서 발급기관 칸(한 줄 칸)은 아님
        if not key and seal and _sq(label) == "대표":
            key = "대표자"  # 서명 묶음 '업체명 : / 대    표 :      (인)'('자' 없이 — 11/20 사용자 제보)
        if not key and seal and re.fullmatch(r"신청(?:인|자)|제안(?:자|인)|입찰(?:자|인)|응모(?:자|인)", _sq(label)):
            key = "대표자"  # 서명 줄 '신 청 인 :        (인)'(11/10 경남교육청 입찰참가신청서) — (인)이 붙은 줄만, 대표자 이름
        # 보안각서 끝 서명 묶음 '주 소 : / 생 년 월 일 : / 기 술 분 야 : / 성 명 :  (인)'(11/16 사용자 결정: 대표자가 서명) —
        # '성명'은 개인 칸 비움 규칙에 걸려 비었음 → 보안각서의 (인) 붙은 '성명' 줄 = 대표자, 같은 묶음 '생년월일' = 대표자 생년월일, '기술분야'는 비움
        memo_signer = lambda l2, sl2: sl2 and _sq(l2) == "성명" and bool(memo)
        if not key and memo_signer(label, seal) and not any(cs <= s and e <= ce for cs, ce in single):
            key = "대표자"
        # 서명 묶음 '기 관 명 : / … / 연 락 처 : / 대 표 자 : (인)'의 연락처 = 회사 전화(12/30 사용자 — 확약서)
        if not key and not bare and _sq(label) == "연락처" \
                and any(abs(n2 - n) <= 2 and sl2 and _label_key(l2) == "대표자" for _s2, _e2, l2, sl2, _b2, n2 in cands):
            key = "전화번호"
        # '(대표자용)' 서약서(12/31 사용자 — 보안서약서)의 성명 = 대표자. 참여인력용은 그대로 비움
        rep_form = "대표" in pledge_for[n]
        # 앞 단계(서약자 묶음)가 이미 이름을 넣은 줄은 빼고 — 쌍점 뒤가 도장 글뿐인 줄만
        if not key and seal and _sq(label) == "성명" and re.search(rf"[:：]\s*(?:{_SEAL_TAIL})\s*$", order_text[n]) \
                and (rep_form or company_pair(n, s)):
            key = "대표자"
        value = _value(key, vault) if key else ""
        if not value and rep_form and _sq(label) == "사업명(프로젝트명)":
            label, value = "사업명", _value("_title", vault)
        # '○ 계 약 명 :' 줄 = 공고명(12/30 사용자 — 퇴직자 재직여부 확인서). 실적증명서의 계약명은 과거 사업 이름이라 비움
        if not value and re.fullmatch(r"\s*(?:[○●◦□■▪·\-❍]\s*)?계\s*약\s*명\s*[:：]\s*", _text(xml[s:e])) and not _in_certificate(xml, s):
            label, value = "계약명", _value("_title", vault)
        # 공고번호 줄 바로 옆 '○ 사 업 명 :'·'2. 사 업 명 :' = 공고명(12/22 접수증, 12/23 번호 머리). 그 밖의 '사업명'은 실적 이름일 수 있어 그대로 비움
        if not value and re.fullmatch(r"\s*(?:[○●◦□■▪·\-❍①-⑳]|\(?\s*(?:\d{1,2}|[가-하])\s*[.)])?\s*사\s*업\s*명\s*[:：]\s*", _text(xml[s:e])) \
                and any(0 <= i < len(order) and re.search(_NOTICE_NO_LABEL, _text(xml[order[i][0]:order[i][1]])) for i in (n - 1, n + 1)):
            label, value = "사업명", _value("_title", vault)
        if not value and re.fullmatch(r"\s*(?:[○●◦□■▪·\-❍①-⑳]|\(?\s*(?:\d{1,2}|[가-하])\s*[.)])?\s*(?:공\s*고\s*)?건\s*명\s*[:：]\s*", _text(xml[s:e])) \
                and not _in_certificate(xml, s):
            label, value = "건명", _value("_title", vault)
        agent = getattr(vault, "agent", None) or {}
        if not key and seal and agent.get("성명") and re.sub(r"[^가-힣]", "", label) in ("대리인", "수임인"):
            value = agent["성명"]  # 위임장 끝 '○ 대 리 인 :      (인)'(11/25 그리다 샘플) — 지정 임원, 지일은 vault.agent가 없어 그대로 비움
        # 줄 끝에 '(서명)'이 미리 적힌 '성     명 :      (서명)'도(11/26 사용자 제보 — 해남 그리다 대리인 성명이 빔)
        # ('- 성       명 :'은 머리 떼기(_party_head)가 '성'을 머리로 보고 '명'만 남겨 원래 줄 글로 봄)
        raw_lab = re.fullmatch(rf"\s*[-·○◦]?\s*((?:성|생년월일|주소|주민등록번호)[\s가-힣]{{0,12}}?)\s*[:：]\s*(?:{_SEAL_TAIL})?\s*", _text(xml[s:e]))
        raw_lab = re.sub(r"[^가-힣]", "", raw_lab.group(1)) if raw_lab else ""
        if not key and agent.get("성명") and raw_lab in ("성명", "생년월일", "주소", "주민등록번호"):
            # 입찰참가신청서 '대리인(사용인감) | 본 입찰에 관한 일체의 권한을 다음의 자에게 위임합니다. / - 성 명 :'(11/25 사용자 — 해남 그리다)
            # — 위임 문장이 든 같은 칸 안의 줄만 지정 임원 값(그 밖의 '성명' 줄은 개인 칸이라 그대로 비움)
            box = min(((cs, ce) for cs, ce in cells if cs <= s and e <= ce), key=lambda x: x[1] - x[0], default=None)
            if box and re.search(r"위\s*임\s*(?:합\s*니\s*다|함)", _text(xml[box[0]:box[1]])):
                lab = raw_lab
                value = {"성명": agent["성명"], "주소": agent.get("주소", ""), "주민등록번호": agent.get("주민등록번호", ""),
                         "생년월일": _birth(agent.get("주민등록번호", ""))}[lab]
        if not key and _sq(label) == "생년월일" and (rep_form or any(
                n - 3 <= n2 < n and (_label_key(l2) == "대표자" or _BARE_LABELS.get(l2) == "대표자") or abs(n2 - n) <= 4 and memo_signer(l2, sl2)
                for _s2, _e2, l2, sl2, _b2, n2 in cands)):
            # 서명 묶음 '대 표 자 :  (인)' 바로 아래 '생 년 월 일 :'(11/12 당진 서식) = 대표자 생년월일 — 주민등록번호 앞 6자리로(표 칸 규칙과 같게)
            value = _birth(next((str(v) for k, v in vault.info.items() if "주민" in k and v), ""))
            key = "생년월일"
        if not value:
            continue
        seg = _after_colon(xml[s:e], value, seal, chars)
        if seg is None:
            continue
        seg = re.sub(rf"({_VE})([(（]\s*(?:공\s*동\s*)?대\s*표\s*사)", r"\1 \2", seg, count=1)  # '(주)지일 (대표사)' — 붙지 않게 한 칸
        if bare:  # 쌍점 없는 서식은 쌍점 없이 — ' : 값'을 '   값'으로
            seg = seg.replace(f" : {_mark(value)}", f"   {_mark(value)}", 1)
        # (11/27 사용자 '원래 자리로') 서명 줄 바로 아래 문단이 '(인)'뿐이어도 이름 줄로 올리지 않음 — '(인)'은 원래 줄 그대로
        # (11/11 '이름 줄로 올림'을 대체)
        pid = re.match(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', xml[s:e])
        if chars is not None and pid and chars.align(pid.group(1)) == "CENTER":
            seg = _center_keep(xml[s:e], seg, chars, _line_width(xml, s, cells), colon_at.get(s))  # 가운데 정렬 서명 묶음은 이름표 자리 그대로(11/13)
        else:
            seg = _break_value(seg, chars, _line_width(xml, s, cells))
        edits.append((s, e, seg))
        rep.filled.append(f"{_sq(label)} → {value[:40]}")
    edits = _trailing_rep(xml, open_lines, edits, vault, rep)
    for s, e, seg in sorted(edits, key=lambda x: x[0], reverse=True):  # 뒤에서부터 — 문단 순서대로 모이지 않은 고침도 있어 정렬(11/05 서식 3 줄 겹침)
        xml = xml[:s] + seg + xml[e:]
    return xml


# 줄 끝이 '대표(자·이사) [성명] [:] 빈칸 (인)·(서명)' 또는 '대표자 :'인 서명 줄 — 앞말은 따지지 않음(12/22 사용자 '서명 줄 규칙 하나로' —
# 앞말·모양마다 규칙을 따로 적어 '입찰자 : …  대표이사  (인)'이 빠짐)
# 줄에 ':'가 있을 때만(12/22 사용자)
_REP_SIGN = rf"(?<![가-힣])(대\s*표(?:\s*(?:자|이\s*사))?(?:\s*성\s*명)?)(\s*[:：])?( *)(?=(?:{_SEAL_TAIL}|[(（]\s*서\s*명\s*또\s*는\s*날\s*인\s*[)）])(?:\s*[(（][^()（）]{{0,8}}[)）])*\s*$)"
_REP_OPEN = r"(?<![가-힣])(대\s*표\s*(?:자|이\s*사)(?:\s*성\s*명)?)(\s*[:：])( *)(?=$)"
_NOT_OUR_LINE = re.compile(r"확\s*인|발\s*급|발\s*행|대\s*리|담\s*당|공\s*동|구\s*성\s*원|발\s*주|소\s*속|제\s*조|감\s*리|수\s*탁|위\s*탁|감\s*독|검\s*사|접\s*수")


def _trailing_rep(xml: str, lines: list, edits: list, vault, rep: FillReport) -> list:
    """서명 줄의 대표자 빈칸을 마지막에 한 번 더 채움 — 앞 규칙이 그 줄을 이미 고쳤으면(회사명만 넣음 등) 그 결과에 이어서.
    확인자·발급기관·대리인·담당자 등 다른 사람이 적는 줄은 그대로, 같은 줄이 되풀이되면 첫 줄만. 고친 목록을 돌려줌."""
    name = _value("대표자", vault)
    if not name:
        return edits
    out = {x[0]: x for x in edits}
    seen: set[str] = set()
    pledge = bool(re.search(r"각\s*서|확\s*약\s*서|서\s*약\s*서", _text(xml)))  # 각서·확약서의 '기관명'은 입찰자(11/05)
    company = _value("회사명", vault)
    for i, (s, e, text) in enumerate(lines):
        # 증명서 발급기관 서명란 — '위 사실을 증명함' 아래, '증명기관', (각서가 아닌 서식의) '기관명'
        issuer = any(re.search(r"증\s*명\s*(?:함|합니다)", t) for _s, _e, t in lines[max(0, i - 3):i + 1]) \
            or re.search(r"증\s*명\s*기\s*관", text) or (not pledge and re.search(r"기\s*관\s*명", text))
        # 줄에 ':'가 하나도 없으면 이 규칙은 안 넣음(12/22 사용자 "':' 유무는 따져야지" — '입찰자 : …  대표이사 (인)'은 넣음)
        if not re.search(r"[:：]", _text(xml[s:e])) or _NOT_OUR_LINE.search(text) or issuer:
            continue
        # 도장 글 없이 '대표자 :'로 끝나는 줄은 앞에 다른 항목(':')이 있을 때만 — '3. 대 표 자 성 명 :' 한 줄(공동수급 협정 조문)은 그대로
        om = re.search(_REP_OPEN, text)
        rx = _REP_SIGN if re.search(_REP_SIGN, text) else _REP_OPEN if om and re.search(r"[:：]", text[:om.start()]) else None
        cur = out[s][2] if s in out else xml[s:e]
        now = _text(cur).replace(_VS, "").replace(_VE, "")
        if rx is None or _sq(name) in _sq(now) or _sq(text) in seen:
            continue
        seen.add(_sq(text))

        def put(m):
            colon = m.group(2) or ""
            left = len(m.group(3)) - _seal_need(name) - 1
            tail = " " * max(1, left) if m.group(3) or rx == _REP_SIGN else ""
            return m.group(1) + colon + (" " if colon else "  ") + _mark(name) + tail

        seg = _sub_t(cur, rx, put)
        if seg == cur and rx == _REP_SIGN:  # '대표이사<탭>(인)' — 도장 글이 탭 너머 다른 조각이면 이름표 끝(탭 앞)에
            # 탭 태그는 같은 글 조각 안에 있음
            seg = _sub_t(cur, rf"(?<![가-힣])(대\s*표(?:\s*(?:자|이\s*사))?(?:\s*성\s*명)?)(\s*[:：])?( *)(?=(?:<[^<>]*>| )*(?:{_SEAL_TAIL})|$)",
                         lambda m: m.group(1) + (m.group(2) or "") + (" " if m.group(2) else "  ") + _mark(name) + " ")
        if seg != cur and company:  # '업체명          대표이사 (인)' — 회사명 자리도 비었으면 같이
            seg = _sub_t(seg, r"^(\s*(?:업\s*체\s*명|기\s*업\s*명|회\s*사\s*명|상\s*호)(?:\s*[:：])?)( {2,})(?=대\s*표)",
                         lambda m: m.group(1) + " " + _mark(company) + " " * max(2, len(m.group(2)) - _seal_need(company) - 1))
        if seg != cur:
            seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
            out[s] = (s, out[s][1] if s in out else e, seg)
            rep.filled.append(f"서명 줄 대표자 → {name}")
    return list(out.values())


# ── 못 채운 칸 찾기(11/06 사용자 결정: 규칙 + 검사 묶음 + 남은 빈칸 알림) ────────────────────────
# 채운 뒤의 서식에서 '회사 정보 이름표가 있는데 값이 빈 자리'를 찾는다 — 읽어보기 '확인 필요'와 과거 제안요청서 검사(scripts/quant_fill_check.py)가 같이 씀.
# 다른 쪽이 적는 칸(발행자·제조사 줄, 대리인·공동참여자 묶음)은 빼고 셈.
_SLOT_KEYS = {"회사명", "대표자", "주소", "전화번호", "사업자등록번호", "법인등록번호", "_notice_no", "_title"}
_PARA_SLOT = re.compile(
    r"\s*(?:[○●◦□■▪·\-]\s*)?(?:\S.{0,14}?\s{3,})?"
    r"(업\s*체\s*명|기\s*업\s*명|상\s*호(?:\s*또\s*는\s*법\s*인\s*명(?:\s*칭)?)?|회\s*사\s*명|대\s*표\s*(?:자|이\s*사)|주\s*소|소\s*재\s*지|"
    r"전\s*화(?:\s*번\s*호)?|공\s*고\s*번\s*호|입\s*찰\s*건\s*명)\s*[:：]\s*(?:" + _SEAL_TAIL + r")?\s*")


# 채우기 규칙과 따로 보는 빈칸 검사(12/22 '대표자 ___(서명)'·'법인 E-mail :'이 비었는데 알림이 없었음) — 규칙이 몰라서 못 채운 줄도 알림
_CHECK_KEYS = {"회사명", "대표자", "주소", "전화번호", "팩스번호", "이메일", "사업자등록번호", "법인등록번호", "_notice_no", "_title"}
_CHECK_WORDS = {w: key for words, key in LABELS if key in _CHECK_KEYS for w in words}
_CHECK_WORDS.update({"연락처": "전화번호", "전화번호": "전화번호", "팩스번호": "팩스번호", "공고번호": "_notice_no"})
_SIGNER_WORDS = ("서약자", "서약인", "확약자", "각서인", "신청인", "신청자", "제안자", "입찰자")


def _blank_labels(text: str) -> list[str]:
    """채운 뒤 문단에서 값이 비어 있는 이름표 — '이름표 :' 뒤가 끝·서명 글·다음 이름표이거나, '이름표      (인)'."""
    words = lambda ws: "|".join(r"\s*".join(map(re.escape, w)) for w in sorted(ws, key=len, reverse=True))
    labs = words(_CHECK_WORDS)
    paren = r"(?:\s*[(（](?!\s*(?:인|서명|날인|직인))[^()（）]{0,12}[)）])?"  # '(서명)'은 덧붙임이 아님
    seal = rf"(?:{_SEAL_TAIL}|[(（]\s*서\s*명\s*또\s*는\s*날\s*인\s*[)）])"
    out = []
    for m in re.finditer(rf"(?<![가-힣A-Za-z])(?:(?P<lab>(?i:{labs}))|(?P<signer>{words(_SIGNER_WORDS)})){paren}", text):
        rest = text[m.end():]
        colon = re.match(r"\s*[:：]", rest)
        if colon and m.group("lab"):
            after = rest[colon.end():]
            blank = re.fullmatch(rf"\s*(?:{seal}.*)?", after, re.S) \
                or re.match(rf"\s{{2,}}(?:{seal}|[(（]?\s*(?:[가-힣]{{1,4}}\s)?(?i:{labs}){paren}\s*[:：])", after)
        else:
            blank = not colon and re.match(rf"\s{{3,}}{seal}\s*$", rest)
        if blank:
            out.append(_sq(m.group("lab") or m.group("signer")))
    return out


def _party_head(text: str) -> tuple[str | None, str] | None:
    """묶음 머리가 앞에 붙은 줄 → (묶음 'own'/'other'/None, 머리 뗀 나머지). 머리가 없으면 None.
    '○ 대 표 사      업 체 명 :'·'○ 공동참여자'·'서 약 자   업 체 명 :'·'공동수급체 구성원  상 호 :'(11/06 청주·과거 제안요청서 검사)."""
    hm = re.fullmatch(r"\s*[○●◦□■▪·\-]\s*(\S(?:.{0,14}?\S)?)(?:\s{3,}(.*))?", text, re.S) or re.fullmatch(
        r"\s*(대\s*표\s*(?:회\s*사|업\s*체)|공\s*동\s*(?:참\s*여|참\s*가|수\s*급|이\s*행|도\s*급)\s*(?:회\s*사|업\s*체)|"
        r"(?:공\s*동\s*수\s*급\s*체\s*)?(?:대\s*표(?!\s*(?:자|이\s*사))|구\s*성\s*원)|서\s*약\s*자|제\s*출\s*자|신\s*청\s*(?:자|인)(?:\s*\([^)]{0,20}\))?|"
        r"입\s*찰\s*자|제\s*안\s*자|확\s*약\s*자|대\s*표\s*자|작\s*성\s*자)\s{2,}(\S.*[:：].*)", text, re.S)  # '작성자   업체명 : … 대표자 : (인)'(12/22 당인리 서식 15)
    if not hm or re.search(r"[:：]", hm.group(1)):
        return None
    head = _sq(hm.group(1))
    # '공동제안자'(대표 아님)도 다른 회사 칸 — '공동제안 대표자'만 지일(11/20 사용자 제보, 식약처 청렴계약 이행서약서 둘째 쪽)
    if re.search(r"구성원|참여사|분담|공동참여자|공동참가자|공동응모자|공동제안자|공동수급인|공동도급인|대리인|수임인|발행자|제조사", head):
        party = "other"
    elif re.search(r"대표|주관사|주계약자|입찰자|신청|제출자|서약자|제안자|확약자", head):
        party = "own"
    elif re.search(r"공동(?:참여|수급|이행|도급|참가)", head):
        party = "other"
    else:
        party = None
        # 글자를 넓게 띄운 이름표 '○ 주     소 :'(11/23)를 머리 '주' + '소 :'로 나누지 않음 — 이어 붙이면 아는 이름표면 머리 없음
        lab = re.split(r"[:：]", hm.group(2) or "")[0]
        if lab.strip() and _label_key(head + _sq(lab)) and not _label_key(_sq(lab)):
            return None
    return party, (hm.group(2) or "")


def unfilled_slots(xml: str, sign_only: bool = False) -> list[str]:
    """채운 서식 구역 XML에서 회사 정보 이름표가 있는데 값이 빈 자리 — ['표: 업체명', '문단: 대표자 :'] 같은 목록."""
    out: list[str] = []
    xml = _stash_memos(xml)[0]  # 메모 글은 빈칸 판단에서 뺌
    tbls = _spans(xml, "tbl")
    if not sign_only:
        seen_party: set = set()
        for tbl in tbls:
            cells = _cells(xml, tbl)
            if re.search(r"<(?:[\w.-]+:)?tbl\b", xml[tbl[0] + 4:tbl[1]]):
                cells = [c for c in cells if not re.search(r"<(?:[\w.-]+:)?tbl\b", xml[c.start:c.end])]
            # 채우기가 일부러 비우는 공동수급 구성원용 사본 표·되풀이된 회사·대표자 줄은 '못 채운 칸'이 아님
            # (11/16 사용자 제보: 정보 비공개 동의서 — 둘째 표부터 상호·주소·대표자·계약상대자등록번호가 경고로 뜸)
            sig = _party_table_sig(cells)
            if sig is not None:
                if sig in seen_party:
                    continue
                seen_party.add(sig)
            by_pos = {(c.row, c.col): c for c in cells}
            other_rows = _other_rows(cells) | _repeat_party_rows(cells)
            agent = _agent_rows(xml, cells)
            for c in cells:
                if c.row in other_rows or c.row in agent:
                    continue
                group = _row_group(cells, c)
                if group == "대리인":
                    continue
                key = _label_key(c.text)
                if group == "대표자" and re.fullmatch(r"(?:대표자)?(?:성명|이름|성함)|연락처|전화|전화번호", _sq(c.text)):
                    key = "대표자"
                if key not in _SLOT_KEYS:
                    continue
                if re.search(r"[:：]\s*[(（]?\d{2,4}[-)）]", c.text):  # '(주)지일 (전화번호 : 031-…)'처럼 번호가 든 값 칸은 이름표가 아님(12/22)
                    continue
                right = by_pos.get((c.row, c.col + c.colspan))
                if right is not None and _sq(right.text) in (":", "："):  # '이름표 | : | 값' — 값 칸은 그 다음(12/22 접수증)
                    right = by_pos.get((right.row, right.col + right.colspan)) or right
                if right is not None and right.blank and _label_key(right.text) is None:
                    out.append(f"표: {_sq(c.text)[:14]}")
    single = [(cs, ce) for cs, ce in _spans(xml, "tc") if len(_spans(xml, "p", cs, ce)) <= 1]
    # 값이 옆 칸에 들어간 이름표 칸은 빈칸이 아님 — 바깥 테두리 표 안의 서명 표까지(12/22 서식 12 '업 체 명 : | (주)…'를 빈칸으로 알렸음)
    beside: list[tuple[int, int]] = []
    for tbl in _all_tables(xml):
        cells = _cells(xml, tbl)
        by_pos = {(c.row, c.col): c for c in cells}
        for c in cells:
            right = by_pos.get((c.row, c.col + c.colspan))
            val = _sq(right.text) if right is not None else ""
            if (val and not _SEAL_ONLY.fullmatch(val) and not val.endswith((":", "：")) and _label_key(right.text) is None
                    and len(_spans(xml, "p", c.start, c.end)) == 1):
                beside.append((c.start, c.end))
    party = None
    paras, stack = [], []
    for m in re.finditer(r"<(/?)(?:[\w.-]+:)?p\b[^>]*?(/?)>", xml):
        if m.group(2):
            continue
        if not m.group(1):
            stack.append(m.start())
        elif stack:
            paras.append((stack.pop(), m.end()))
    repeated = _repeat_of_filled(xml, sorted(paras))
    person = False  # '(참여인력용)' 서약서 — 사람마다 쓰는 것이라 일부러 비움
    for s, e in sorted(paras):
        sq = _sq(_text(xml[s:e]))
        if re.match(r"[\[【<〔]?(?:서식|양식|별지|붙임)", sq):
            person = False
        for who in _PLEDGE_FOR.findall(sq):
            person = bool(re.search(r"인력|직원|개인", who))
        if s in repeated or any(ts >= s and te <= e for ts, te in tbls) or any(cs <= s and e <= ce for cs, ce in single):
            continue
        text = _text(xml[s:e])
        got = _party_head(text)
        if got:
            party = got[0] or party
            text = got[1] or text
        elif _sq(text) and not re.search(r"[:：]", text) and not re.search(_SEAL_TAIL, text):
            party = None
        if re.search(r"발\s*급|기\s*관\s*명|증\s*명\s*기\s*관|확\s*인\s*기\s*관|발\s*주\s*처|소\s*속\s*[:：]", text):
            party = "other"  # 증명서 발급기관·담당 부서, 위임받는 사람(소속) 묶음 — 다른 쪽이 적는 칸
            continue
        if party == "other" or re.search(r"대\s*리\s*인|발\s*행\s*자|제\s*조\s*사|수\s*입\s*원", text):
            continue
        if any(cs <= s and e <= ce for cs, ce in beside) or re.search(r"담\s*당\s*자|확\s*인\s*자|접\s*수\s*자|작\s*성\s*자\s*성\s*명", text) or person:
            continue
        m = _PARA_SLOT.fullmatch(text)
        names = _blank_labels(text)
        if m and not any(_CHECK_WORDS.get(n) == _CHECK_WORDS.get(_sq(m.group(1)), "?") or n == _sq(m.group(1)) for n in names):
            names.insert(0, _sq(m.group(1)))
        out += [f"문단: {n}" for n in names]
    return out


# ── 채운 글 크기(11/05 사용자 결정: 채운 글은 전부 11pt — 서식에 원래 적힌 글자는 그대로) ─────────────
# 칸에 한 줄로 안 들어가면 11pt 그대로 두 줄로(칸이 늘어남). 줄 간격이 100% 미만·고정값인 칸만 두 줄이면 글이 겹쳐서(11/04 필암서원 주소 칸)
# 한 줄에 들어가게 같은 글꼴에서 크기만 줄인 글자 모양을 header.xml에 더해 씀(최소 7pt). 글꼴·장평·색은 칸의 원래 글자 모양 그대로.
FILL_HEIGHT = 1100  # 11pt
# 채운 값의 글꼴 — 늘 휴먼명조 보통 굵기(11/11 사용자 결정: '값을 기입할 때는 일반 명조체로 고정' — 11/10의 '이름표 글꼴 따르기'를 대체).
# 문서 글꼴 목록에 없으면 언어마다 끝 번호로 더함(같은 원본에서 자른 서식은 같은 번호가 되어 통합서식에서도 맞음 — forms_cut.merge도 더함).
FILL_FACE = "휴먼명조"


def ensure_font(header: str, face: str = FILL_FACE) -> str:
    """header.xml 글꼴 목록(fontface 언어마다)에 face가 없으면 끝 번호로 더하고 fontCnt를 올림."""
    def add(m):
        open_tag, body, close = m.group(1), m.group(2), m.group(3)
        fonts = re.findall(r'<((?:[\w.-]+:)?)font\b[^>]*\bid="(\d+)"[^>]*\bface="([^"]*)"', body)
        if any(f == face for _, _, f in fonts):
            return m.group(0)
        pre = fonts[0][0] if fonts else re.match(r"<((?:[\w.-]+:)?)", open_tag).group(1)
        nid = max([int(i) for _, i, _ in fonts] or [-1]) + 1
        open_tag = re.sub(r'\bfontCnt="(\d+)"', lambda c: f'fontCnt="{int(c.group(1)) + 1}"', open_tag, count=1)
        return f'{open_tag}{body}<{pre}font id="{nid}" face="{face}" type="TTF" isEmbedded="0"/>{close}'
    return re.sub(r'(<(?:[\w.-]+:)?fontface\b[^>]*>)(.*?)(</(?:[\w.-]+:)?fontface>)', add, header, flags=re.S)
MIN_HEIGHT = 700  # 7pt


class _Chars:
    def __init__(self, header: str, face: str = ""):
        self.font_added = ensure_font(header) != header  # 채운 값 글꼴(휴먼명조)을 글꼴 목록에 더했는지
        header = ensure_font(header)
        self.header = header
        self.face = face          # 채운 글에 쓸 한글 글꼴 이름(통합서식 첫 서식의 채운 글 글꼴, 11/10) — 비면 그 글 조각의 글꼴
        self.used_face = ""       # 이 서식에서 처음 채운 글의 글꼴 이름
        self.cur_height = 0       # 지금 채우는 칸의 이름표 글자 크기 — 11pt보다 크면 값도 그 크기('나'안을 표 칸에도, 11/10)
        self.cur_face = ""        # 지금 채우는 칸의 이름표 글꼴(11/10 사용자 요청: 양식 글꼴과 같게) — 있으면 이것이 먼저
        self.blocks = {m.group(1): m.group(0) for m in
                       re.finditer(r'<(?:[\w.-]+:)?charPr\b[^>]*\bid="(\d+)".*?</(?:[\w.-]+:)?charPr>', header, re.S)}
        self.paras = {m.group(1): m.group(0) for m in
                      re.finditer(r'<(?:[\w.-]+:)?paraPr\b[^>]*\bid="(\d+)".*?</(?:[\w.-]+:)?paraPr>', header, re.S)}
        self.added: dict[tuple[str, int | None, str, bool], str] = {}  # (원래 모양, 크기, 글꼴, 밑줄 남김) → 사본 id
        self.added_para: dict[str, str] = {}  # 문단 모양 id → 가운데 정렬로 바꾼 사본 id
        self.added_left: dict[str, str] = {}  # 문단 모양 id → 왼쪽 정렬로 바꾼 사본 id(양쪽·배분 정렬 칸)
        self.added_hang: dict[tuple[str, int], str] = {}  # (문단 모양 id, 내어쓰기 너비) → 사본 id
        self.added_left_hang: dict[tuple[str, int], str] = {}  # (문단 모양 id, 내어쓰기 너비) → 왼쪽 정렬 + 내어쓰기 사본 id(연혁 칸, 11/11)
        self.added_left_at: dict[tuple[str, int], str] = {}  # (문단 모양 id, 왼쪽 여백) → 왼쪽 정렬 + 그 왼쪽 여백 사본 id(가운데 정렬 서명 묶음, 11/16)
        # 언어별 글꼴 목록 {LATIN: {id: 이름}} — 채운 글의 숫자·영문을 한글과 같은 글꼴로(11/04 사용자 제보: 숫자 글꼴이 다름)
        self.faces = {m.group(1).upper(): dict(re.findall(r'<(?:[\w.-]+:)?font\b[^>]*\bid="(\d+)"[^>]*\bface="([^"]*)"', m.group(2)))
                      for m in re.finditer(r'<(?:[\w.-]+:)?fontface\b[^>]*\blang="(\w+)"[^>]*>(.*?)</(?:[\w.-]+:)?fontface>', header, re.S)}

    def _block(self, cid: str) -> str:
        """글자 모양 정의 — 채우면서 더한 사본(11pt·줄인 크기)이면 원래 모양에 그 크기를 넣고, 저장할 때처럼 좁은 자간은 푼 것
        (12/22 — 원본 자간 -11로 재고 0으로 써서 '이운봉 (인)'의 (인)이 다음 줄로)."""
        if cid in self.blocks:
            return self.blocks[cid]
        for (orig, h, _f, _u), new in self.added.items():
            if new == cid and orig in self.blocks:
                b = _untighten(self.blocks[orig])
                return re.sub(r'\bheight="\d+"', f'height="{h}"', b, count=1) if h is not None else b
        return ""

    def height(self, cid: str) -> int:
        m = re.search(r'\bheight="(\d+)"', self._block(cid))
        return int(m.group(1)) if m else 1000

    def ratio(self, cid: str) -> float:
        m = re.search(r'<(?:[\w.-]+:)?ratio\b[^>]*\bhangul="(\d+)"', self._block(cid))
        return int(m.group(1)) / 100 if m else 1.0

    def _next_para_id(self) -> str:
        ids = [int(x) for x in self.paras] + [int(x) for x in self.added_para.values()] + [int(x) for x in self.added_hang.values()] \
            + [int(x) for x in self.added_left.values()] + [int(x) for x in self.added_left_hang.values()] \
            + [int(x) for x in self.added_left_at.values()]
        return str(max(ids) + 1)

    def centered(self, pid: str) -> str:
        """pid 문단 모양을 가운데 정렬로 바꾼 사본 id(이미 가운데거나 모르면 pid 그대로)."""
        if pid not in self.paras or self.align(pid) in ("CENTER", ""):
            return pid
        if pid not in self.added_para:
            self.added_para[pid] = self._next_para_id()
        return self.added_para[pid]

    def left(self, pid: str) -> str:
        """양쪽·배분 정렬 문단 모양의 왼쪽 정렬 사본 id — 채운 값이 줄을 넘기면 첫 줄 글자 사이가 벌어져서(11/05 제보: 법인등록번호
        '1 1 0 1 1 1 - …'). 다른 정렬이면 pid 그대로."""
        if pid not in self.paras or self.align(pid) not in ("JUSTIFY", "DISTRIBUTE", "DISTRIBUTE_SPACE"):
            return pid
        if pid not in self.added_left:
            self.added_left[pid] = self._next_para_id()
        return self.added_left[pid]

    def left_any(self, pid: str) -> str:
        """어떤 정렬이든 왼쪽 정렬 사본 id(이미 왼쪽이거나 모르면 pid 그대로) — 표 칸 '이름 … (인)'(11/11)."""
        if pid not in self.paras or self.align(pid) in ("LEFT", ""):
            return pid
        if pid not in self.added_left:
            self.added_left[pid] = self._next_para_id()
        return self.added_left[pid]

    def para_gap(self, pid: str) -> int:
        """문단 위·아래 간격(prev + next) HWPUNIT — 첫 margin 묶음(hp:case가 있으면 그것). 연혁 줄마다 붙는 '문단 위 1000' 등."""
        block = self._para(pid)
        m = re.search(r"<(?:[\w.-]+:)?margin\b.*?</(?:[\w.-]+:)?margin>", block, re.S)
        if not m:
            return 0
        return sum(int(v) for v in re.findall(r'<(?:[\w.-]+:)?(?:prev|next)\b[^>]*value="(-?\d+)"', m.group(0)) if int(v) > 0)

    def margins(self, pid: str) -> tuple[int, int]:
        """(들여쓰기 intent, 왼쪽 여백) HWPUNIT — 문단 모양의 첫 margin 묶음(hp:case가 있으면 그것)."""
        block = self.paras.get(pid, "")
        m = re.search(r"<(?:[\w.-]+:)?margin\b.*?</(?:[\w.-]+:)?margin>", block, re.S)
        get = lambda k: int(re.search(rf'<(?:[\w.-]+:)?{k}\b[^>]*value="(-?\d+)"', m.group(0)).group(1)) \
            if m and re.search(rf'<(?:[\w.-]+:)?{k}\b[^>]*value="', m.group(0)) else 0
        return get("intent"), get("left")

    def no_indent(self, pid: str) -> str:
        """pid 문단 모양에서 들여쓰기·내어쓰기를 뺀(정렬은 그대로) 어절 단위 줄바꿈 사본 id — 실적 표 글 칸(11/12). 이미 둘 다 없으면 pid."""
        base = self._para(pid) and pid if pid in self.paras else next(
            (o for o, n in list(self.added_para.items()) + list(self.added_left.items()) if n == pid), None)
        if base is None:
            return pid
        intent, _left = self.margins(base)
        if not intent and 'breakNonLatinWord="BREAK_WORD"' not in self.paras[base]:
            return pid
        if pid != base:  # 가운데·왼쪽 정렬로 바꾼 사본이면 그 정렬은 사본 쪽 — 원래 모양에서 다시 만들지 않고 그대로 둠
            return pid
        key = (pid, 0)
        if key not in self.added_hang:
            self.added_hang[key] = self._next_para_id()
        return self.added_hang[key]

    def left_hang(self, pid: str, width: int) -> str:
        """pid 문단 모양을 왼쪽 정렬 + 내어쓰기 width로 바꾼 사본 id — 연혁 칸(11/11 사용자 요청: 가운데 정렬이라 날짜가 들쭉날쭉,
        둘째 줄은 날짜 뒤 내용 시작 위치에 맞춰). 모르는 모양이면 pid 그대로."""
        if pid not in self.paras:
            return pid
        key = (pid, width)
        if key not in self.added_left_hang:
            self.added_left_hang[key] = self._next_para_id()
        return self.added_left_hang[key]

    def left_at(self, pid: str, left: int) -> str:
        """pid 문단 모양을 왼쪽 정렬 + 왼쪽 여백 left(들여쓰기 없음)로 바꾼 사본 id — 가운데 정렬 서명 묶음의 이름표를 원래 자리에 고정(11/16)."""
        if pid not in self.paras:
            return pid
        key = (pid, int(left))
        if key not in self.added_left_at:
            self.added_left_at[key] = self._next_para_id()
        return self.added_left_at[key]

    def _at_block(self, pid: str, left_val: int, new: str) -> str:
        block = re.sub(r'\bid="\d+"', f'id="{new}"', self.paras[pid], count=1)
        block = re.sub(r'\bhorizontal="\w+"', 'horizontal="LEFT"', block, count=1)
        _intent, left = self.margins(pid)
        first = re.search(r"<(?:[\w.-]+:)?margin\b.*?</(?:[\w.-]+:)?margin>", block, re.S)
        first_end = first.end() if first else 0

        def margin(mm):  # hp:default 묶음은 값이 hp:case의 두 배(한글 저장 형식)
            seg = mm.group(0)
            cur = re.search(r'<(?:[\w.-]+:)?left\b[^>]*value="(-?\d+)"', seg)
            factor = (int(cur.group(1)) / left) if cur and left else (2 if mm.start() > first_end else 1)
            seg = re.sub(r'(<(?:[\w.-]+:)?intent\b[^>]*value=")-?\d+', r"\g<1>0", seg, count=1)
            return re.sub(r'(<(?:[\w.-]+:)?left\b[^>]*value=")-?\d+', lambda x: f"{x.group(1)}{round(left_val * factor)}", seg, count=1)
        return re.sub(r"<(?:[\w.-]+:)?margin\b.*?</(?:[\w.-]+:)?margin>", margin, block, flags=re.S)

    def _hang_block(self, pid: str, width: int, new: str) -> str:
        block = re.sub(r'\bid="\d+"', f'id="{new}"', self.paras[pid], count=1)
        intent, left = self.margins(pid)
        start = left + max(intent, 0)  # 첫 줄이 시작하는 곳 — 새 모양에서도 첫 줄은 그대로

        def margin(mm):  # hp:default 묶음은 값이 hp:case의 두 배(한글 저장 형식) — 원래 비율대로
            seg = mm.group(0)
            cur = re.search(r'<(?:[\w.-]+:)?left\b[^>]*value="(-?\d+)"', seg)
            factor = (int(cur.group(1)) / left) if cur and left else (2 if mm.start() > first_end else 1)
            seg = re.sub(r'(<(?:[\w.-]+:)?intent\b[^>]*value=")-?\d+', lambda x: f"{x.group(1)}{round(-width * factor)}", seg, count=1)
            return re.sub(r'(<(?:[\w.-]+:)?left\b[^>]*value=")-?\d+', lambda x: f"{x.group(1)}{round(start * factor)}", seg, count=1)
        first = re.search(r"<(?:[\w.-]+:)?margin\b.*?</(?:[\w.-]+:)?margin>", block, re.S)
        first_end = first.end() if first else 0
        return re.sub(r"<(?:[\w.-]+:)?margin\b.*?</(?:[\w.-]+:)?margin>", margin, block, flags=re.S)

    def char_width(self, cid: str, ch: str) -> float:
        """글자 하나 너비 어림(HWPUNIT). 빈칸은 '글꼴에 어울리는 빈칸'이 꺼져 있으면 글자 크기의 절반(한글 기본)."""
        h, ratio, block = self.height(cid), self.ratio(cid), self._block(cid)
        sp = re.search(r'<(?:[\w.-]+:)?spacing\b[^>]*\bhangul="(-?\d+)"', block)
        extra = 1 + (int(sp.group(1)) / 100 if sp else 0)
        if ch == " ":
            # 장평도 빈칸에 적용(11/16 제천 서명 묶음 — 장평 90% 글자에서 빈칸을 100%로 셈해, 앞 빈칸 27개인 '대 표 자:' 줄만 ':'가 1글자쯤 왼쪽)
            return h * (0.3 if 'useFontSpace="1"' in block else 0.5) * ratio * extra
        # 한글·한자·전각 + ❍○□※①· 같은 기호(한글 글꼴에서 한 글자 너비)
        if "가" <= ch <= "힣" or "一" <= ch <= "鿿" or "　" <= ch <= "ヿ" or "＀" <= ch <= "￯" \
                or "\u2460" <= ch <= "\u27bf" or ch in "※·ㆍ":
            return h * ratio * extra
        return h * ratio * (0.5 if ch.isalnum() else 0.45) * extra

    def geom(self, pid: str) -> tuple[str, int, int, int]:
        """문단 모양의 (정렬, 왼쪽 여백, 들여쓰기, 오른쪽 여백) — 채우면서 더한 사본(가운데·왼쪽·내어쓰기·왼쪽 여백 고정)도(11/27 (인) 자리 검사)."""
        def right(p: str) -> int:
            m = re.search(r'<(?:[\w.-]+:)?right\b[^>]*value="(-?\d+)"', self.paras.get(p, ""))
            return int(m.group(1)) if m else 0
        if pid in self.paras:
            intent, left = self.margins(pid)
            return self.align(pid), left, intent, right(pid)
        for kind, table in (("CENTER", self.added_para), ("LEFT", self.added_left)):
            for orig, new in table.items():
                if new == pid:
                    intent, left = self.margins(orig)
                    return kind, left, intent, right(orig)
        for (orig, left), new in self.added_left_at.items():
            if new == pid:
                return "LEFT", left, 0, right(orig)
        for kind, table in ((None, self.added_hang), ("LEFT", self.added_left_hang)):
            for (orig, w), new in table.items():
                if new == pid:
                    intent, left = self.margins(orig)
                    return kind or self.align(orig), left + max(intent, 0), -w, right(orig)
        return "LEFT", 0, 0, 0

    def align(self, pid: str) -> str:
        m = re.search(r'<(?:[\w.-]+:)?align\b[^>]*\bhorizontal="(\w+)"', self.paras.get(pid, ""))
        return m.group(1) if m else ""

    def _para(self, pid: str) -> str:
        """문단 모양 정의 — 채우면서 더한 사본(가운데 정렬·내어쓰기)이면 원래 모양(줄 간격 등은 같음)."""
        if pid in self.paras:
            return self.paras[pid]
        for orig, new in list(self.added_para.items()) + list(self.added_left.items()):
            if new == pid:
                return self.paras.get(orig, "")
        for (orig, _w), new in list(self.added_hang.items()) + list(self.added_left_hang.items()) + list(self.added_left_at.items()):
            if new == pid:
                return self.paras.get(orig, "")
        return ""

    def spacing(self, pid: str) -> float | None:
        """줄 간격 비율(160% → 1.6). 비율이 아닌 줄 간격(고정값 등)·문단 모양을 모르면 None."""
        block = self._para(pid)
        if not block:
            return 1.6
        m = re.search(r'<(?:[\w.-]+:)?lineSpacing\b[^>]*type="PERCENT"[^>]*value="(\d+)"', block)
        return int(m.group(1)) / 100 if m else None

    def _font_ref(self, cid: str) -> str:
        m = re.search(r"<(?:[\w.-]+:)?fontRef\b[^>]*>", self.blocks.get(cid, ""))
        return m.group(0) if m else ""

    def _face_of(self, cid: str) -> str:
        hangul = re.search(r'\bhangul="(\d+)"', self._font_ref(cid))
        return self.faces.get("HANGUL", {}).get(hangul.group(1), "") if hangul else ""

    def _target_face(self, cid: str) -> str:
        """채운 글의 한글 글꼴 — 칸 옆 이름표 글꼴(cur_face) → 통합서식 글꼴(self.face) → 그 글 조각의 글꼴 순(문서 글꼴 목록에 있을 때만)."""
        known = self.faces.get("HANGUL", {}).values()
        if FILL_FACE in known:  # 11/11 사용자 결정: 채운 값은 늘 휴먼명조
            return FILL_FACE
        for f in (self.cur_face, self.face):
            if f and f in known:
                return f
        return self._face_of(cid)

    def _unified_ref(self, cid: str, face: str | None = None) -> str:
        """fontRef에서 한글 말고 다른 언어(영문·숫자·기호 등)도 한글과 같은 글꼴을 가리키게 — 문서 글꼴 목록에 그 글꼴이 있는 언어만.
        통합서식 글꼴(self.face)이 정해져 있으면 한글도 그 글꼴로(11/10 사용자 요청: 5쪽만 채운 글 글꼴이 달랐음).
        (글꼴을 새로 더하지 않음: 통합서식으로 이을 때 원본 머리의 글꼴 목록을 그대로 쓰기 때문)"""
        ref = self._font_ref(cid)
        face = self._target_face(cid) if face is None else face
        if not face:
            return ref

        def swap(m):
            lang, cur = m.group(1), m.group(2)
            ids = [i for i, f in self.faces.get(lang.upper(), {}).items() if f == face]
            return f'{lang}="{ids[0] if ids else cur}"'
        return re.sub(r'\b(hangul|latin|hanja|japanese|other|symbol|user)="(\d+)"', swap, ref)

    def variant(self, cid: str, height: int | None = None, keep_under: bool = False) -> str:
        """채운 글에 쓸 글자 모양: 숫자·영문도 한글 글꼴로, height를 주면 그 크기로. 바꿀 게 없으면 cid 그대로."""
        if cid in self.blocks and not self.used_face:
            self.used_face = self._target_face(cid)
        if cid not in self.blocks or (height is None and self._unified_ref(cid) == self._font_ref(cid) and not self._grey(cid)):
            return cid
        key = (cid, height, self._target_face(cid), keep_under)
        if key not in self.added:
            ids = [int(x) for x in self.blocks] + [int(x) for x in self.added.values()]
            self.added[key] = str(max(ids) + 1)
        return self.added[key]

    def _grey(self, cid: str) -> bool:
        """채운 값에 물려주면 안 되는 꾸밈이 있는 모양 — 검정 아닌 글자색(회색 작성 안내)·굵게·기울임·밑줄(11/06 사용자 요청:
        새로 기입하는 글은 늘 기본 글꼴 모양으로)."""
        b = self.blocks.get(cid, "")
        m = re.search(r'\btextColor="#([0-9A-Fa-f]{6})"', b)
        return (bool(m) and m.group(1).upper() != "000000") or bool(re.search(r"<(?:[\w.-]+:)?(?:bold|italic)\s*/>", b)) \
            or bool(re.search(r'<(?:[\w.-]+:)?underline\b[^>]*\btype="(?!NONE)', b)) or _tight(b) \
            or bool(re.search(r'<(?:[\w.-]+:)?strikeout\b[^>]*\bshape="(?!NONE)', b))

    def underlined(self, cid: str) -> bool:
        return bool(re.search(r'<(?:[\w.-]+:)?underline\b[^>]*\btype="(?!NONE)', self.blocks.get(cid, "")))

    def smaller(self, cid: str, height: int) -> str:
        return self.variant(cid, height)

    @property
    def changed(self) -> bool:
        return bool(self.added or self.added_para or self.added_hang or self.added_left or self.added_left_hang or self.added_left_at
                    or self.font_added)

    def finish(self) -> str:
        header = self.header
        if self.added_para or self.added_hang or self.added_left or self.added_left_hang or self.added_left_at:
            def aligned(pid, new, how):
                return re.sub(r'\bhorizontal="\w+"', f'horizontal="{how}"', re.sub(r'\bid="\d+"', f'id="{new}"', self.paras[pid], count=1))
            extra = "".join(aligned(pid, new, "CENTER") for pid, new in self.added_para.items())
            extra += "".join(aligned(pid, new, "LEFT") for pid, new in self.added_left.items())
            extra += "".join((self._hang_block(pid, w, new) if w else
                              self._hang_block(pid, w, new).replace('breakNonLatinWord="BREAK_WORD"', 'breakNonLatinWord="KEEP_WORD"'))
                             for (pid, w), new in self.added_hang.items())
            extra += "".join(re.sub(r'\bhorizontal="\w+"', 'horizontal="LEFT"', self._hang_block(pid, w, new), count=1)
                             for (pid, w), new in self.added_left_hang.items())
            extra += "".join(self._at_block(pid, left, new) for (pid, left), new in self.added_left_at.items())
            n = len(self.added_para) + len(self.added_hang) + len(self.added_left) + len(self.added_left_hang) + len(self.added_left_at)
            header = re.sub(r"(</(?:[\w.-]+:)?paraProperties>)", lambda m: extra + m.group(1), header, count=1)
            header = re.sub(r'(<(?:[\w.-]+:)?paraProperties\b[^>]*\bitemCnt=")(\d+)"',
                            lambda m: f'{m.group(1)}{int(m.group(2)) + n}"', header, count=1)
        if not self.added:
            return header

        def block(cid: str, h: int | None, new: str, face: str, keep_under: bool) -> str:
            b = re.sub(r'\bid="\d+"', f'id="{new}"', self.blocks[cid], count=1)
            if h is not None:
                b = re.sub(r'\bheight="\d+"', f'height="{h}"', b, count=1)
            b = re.sub(r'\btextColor="#[0-9A-Fa-f]{6}"', 'textColor="#000000"', b, count=1)  # 채운 값은 검은 글씨
            b = re.sub(r"<(?:[\w.-]+:)?(?:bold|italic)\s*/>", "", b)  # 굵게·기울임 없이(11/06)
            if not keep_under:
                b = re.sub(r'(<(?:[\w.-]+:)?underline\b[^>]*\btype=")\w+(")', r"\g<1>NONE\2", b, count=1)
            # 취소선도 없이(11/13 사용자 지적: 부산 업사이클센터 일반현황 '주소' 빈 칸 글자 모양에 취소선이 걸려 있어 — 빈 칸이라 안 보였음 — 주소에 줄이 그어짐)
            b = re.sub(r'(<(?:[\w.-]+:)?strikeout\b[^>]*\bshape=")\w+(")', r"\g<1>NONE\2", b, count=1)
            b = _untighten(b)
            ref = self._font_ref(cid)
            return b.replace(ref, self._unified_ref(cid, face), 1) if ref else b
        extra = "".join(block(cid, h, new, face, under) for (cid, h, face, under), new in self.added.items())
        h = re.sub(r"(</(?:[\w.-]+:)?charProperties>)", lambda m: extra + m.group(1), header, count=1)
        return re.sub(r'(<(?:[\w.-]+:)?charProperties\b[^>]*\bitemCnt=")(\d+)"',
                      lambda m: f'{m.group(1)}{int(m.group(2)) + len(self.added)}"', h, count=1)


TIGHT_SPACING = -10  # 자간이 이보다 좁으면 채운 값은 자간 0 — 11/12 당진 실적 표 첫 줄 '단독'이 원래 칸의 자간 -34%를 물려받아 글자가 겹침


def _spacing_tag(b: str) -> re.Match | None:
    return re.search(r"<(?:[\w.-]+:)?spacing\b[^>]*/>", b)


def _tight(b: str) -> bool:
    tag = _spacing_tag(b)
    return bool(tag) and any(int(v) < TIGHT_SPACING for v in re.findall(r'="(-?\d+)"', tag.group(0)))


def _untighten(b: str) -> str:
    tag = _spacing_tag(b)
    if not tag:
        return b
    fixed = re.sub(r'="(-?\d+)"', lambda m: '="0"' if int(m.group(1)) < TIGHT_SPACING else m.group(0), tag.group(0))
    return b[:tag.start()] + fixed + b[tag.end():]


def _text_width(text: str, height: int, ratio: float) -> float:
    """글 너비 어림(HWPUNIT): 한글·한자·전각 = 글자 크기 × 장평, 숫자·영문 0.55, 공백 0.3, 문장부호 0.4."""
    w = 0.0
    for ch in text:
        if "가" <= ch <= "힣" or "一" <= ch <= "鿿" or "　" <= ch <= "ヿ" or "＀" <= ch <= "￯":
            w += 1.0 * ratio
        elif ch == " ":
            w += 0.3
        elif ch.isalnum():
            w += 0.55
        else:
            w += 0.4
    return w * height


def _cjk_width(text: str, height: int) -> float:
    """실적 표 줄 나눔용 너비 어림 — 휴먼명조 기준으로 넉넉히: 한글·가운뎃점(·)·전각 1, 빈칸 0.5(글꼴 빈칸 꺼짐 = 글자 크기의 절반),
    숫자·영문 0.55, 그 밖의 부호 0.5. `_text_width`는 '·'를 0.4로 봐서 '실내건축·'가 들어간다고 셈 → 한글에선 '실내건/축·'(11/12)."""
    w = 0.0
    for ch in text:
        if "가" <= ch <= "힣" or "一" <= ch <= "鿿" or "　" <= ch <= "ヿ" or "＀" <= ch <= "￯" or ch in "·ㆍ•∙":
            w += 1.0
        elif ch == " ":
            w += 0.5
        elif ch.isalnum():
            w += 0.55
        else:
            w += 0.5
    return w * height


def _label_face(xml: str, cell: "Cell", chars: "_Chars") -> tuple[str, int]:
    """값을 넣을 칸의 이름표 칸(같은 줄 왼쪽 칸, 없으면 바로 위 칸) (글꼴 이름, 글자 크기) — 값도 양식 글꼴로(11/10 사용자 요청)."""
    tbl = None
    # 칸이 든 가장 안쪽 표 — 바깥(쪽 테두리) 표만 보면 그 표의 제목 칸('확 약 서' 21pt)을 이름표로 읽어 값이 21pt였음(11/23 한가람 확약서 회사명)
    for t in _all_tables(xml):
        if t[0] <= cell.start < t[1] and (tbl is None or t[0] > tbl[0]):
            tbl = t
    if tbl is None:
        return "", 0
    cells = [c for c in _cells(xml, tbl) if not (c.start == cell.start)]
    left = next((o for o in cells if o.col + o.colspan == cell.col and o.row <= cell.row < o.row + o.rowspan), None)
    # 왼쪽이 연번 숫자('1')뿐이거나 비었으면 이름표가 아님 — 같은 열 위로 올라가 처음 글이 있는 칸(실적 표의 '사업명' 머리)
    # (11/11 사용자 제보: 실적 표 사업명 글꼴이 줄마다 다름 — 연번이 미리 적힌 줄은 연번 칸 글꼴, 빈 줄은 다른 글꼴을 따랐음)
    if left is not None and re.fullmatch(r"\d*\.?", _sq(left.text)):
        left = None
    above = None
    for o in sorted((o for o in cells if o.col == cell.col and o.row + o.rowspan <= cell.row), key=lambda o: -o.row):
        if _sq(o.text) and not re.fullmatch(r"\d+\.?", _sq(o.text)):
            above = o
            break
    for o in (left, above):
        if o is not None and _sq(o.text):
            run = re.search(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', xml[o.start:o.end])
            if run:
                return chars._face_of(run.group(1)), chars.height(run.group(1))
    return "", 0


def _fill_variant(chars: "_Chars", cid: str) -> str:
    """cid 글자 모양의 11pt 사본(숫자·영문도 한글 글꼴로). 이미 11pt면 크기는 그대로 두고 글꼴만."""
    want = max(FILL_HEIGHT, chars.cur_height or 0)  # 이름표가 11pt보다 크면 이름표 크기
    return chars.variant(cid, None if chars.height(cid) == want else want)


def _label_variant(chars: "_Chars", cid: str, keep_under: bool = False) -> str:
    """이름표 뒤에 끼워 넣은 값의 글자 모양 — 11pt, 다만 이름표가 11pt보다 크면 이름표 크기(11/10 사용자 결정 '나':
    '서 약 자 :'처럼 큰 서명 줄에서 값만 작아 보였음). 굵게·기울임·색은 늘 뺌."""
    h = chars.height(cid)
    return chars.variant(cid, None if h >= FILL_HEIGHT else FILL_HEIGHT, keep_under)


def _fit_char(cell_xml: str, line: str, chars: "_Chars", one_line: bool = False) -> tuple[str | None, str]:
    """(채운 글에 쓸 글자 모양 id, 알림). 늘 11pt — 줄 간격이 100% 미만·고정값인 칸에서 한 줄에 안 들어갈 때만 줄임.
    one_line이면 줄 간격과 상관없이 한 줄에 들어가게 줄임(실적 금액 — 11/12 사용자 요청: 숫자가 두 줄로 잘려 읽기 어려움)."""
    run = re.search(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', cell_xml)
    cid = run.group(1) if run else "0"
    first_p = re.search(r'<(?:[\w.-]+:)?p\b[^>]*paraPrIDRef="(\d+)"', cell_xml)
    spacing = chars.spacing(first_p.group(1)) if first_p else 1.6
    size = re.search(r'<(?:[\w.-]+:)?cellSz\b[^>]*width="(\d+)"[^>]*height="(\d+)"', cell_xml)
    if not size or (spacing is not None and spacing >= 1.0 and not one_line):  # 두 줄로 넘어가도 되는 칸
        return _fill_variant(chars, cid), ""
    tag = re.search(r'<(?:[\w.-]+:)?cellMargin\b[^>]*>', cell_xml)
    mg = dict(re.findall(r'\b(left|right|top|bottom)="(\d+)"', tag.group(0) if tag else ""))
    width = int(size.group(1)) - int(mg.get("left", 141)) - int(mg.get("right", 141))
    ratio = chars.ratio(cid)

    def fits(h: int) -> bool:  # 한 줄에 들어가나
        return _text_width(line, h, ratio) <= width * 0.95

    if width <= 0 or fits(max(FILL_HEIGHT, chars.cur_height or 0)):
        return _fill_variant(chars, cid), ""
    new_h = next((h for h in range(FILL_HEIGHT - 10, MIN_HEIGHT - 1, -10) if fits(h)), MIN_HEIGHT)
    why = "칸보다 길어" if one_line else "줄 간격이 좁은 칸이라"
    note = f"{why} 글자 11→{new_h / 100:g}pt로 줄여 한 줄에 맞춤"
    if not fits(new_h):
        note += "(7pt로도 넘쳐 글이 겹칠 수 있음 — 확인)"
    return chars.smaller(cid, new_h), note


def _move_overflow_values(xml: str, chars: "_Chars | None", rep: FillReport) -> str:
    """':' 뒤에 넣은 값은 늘 ': ' 바로 옆(12/22 사용자 규칙 — 고려대 세종 서식 12 '직 위 : | (빈 칸)'에서 '대표이사'가 좁은 이름표 칸 안 다음 줄로 밀림).
    이름표 칸에 '이름표: 값'이 한 줄에 안 들어가고 바로 오른쪽 칸이 비어 있으면, 이름표는 그대로 두고 값을 그 칸 왼쪽에 넣음."""
    if chars is None:
        return xml
    edits: dict[tuple[int, int], str] = {}
    for tbl in _all_tables(xml):
        cells = _cells(xml, tbl)
        for c in cells:
            seg = xml[c.start:c.end]
            if seg.count(_VS) != 1 or _spans(seg, "tbl") or len([1 for a, b in _spans(seg, "p") if _text(seg[a:b]).strip()]) != 1:
                continue
            m = re.search(f"[ ]?{_VS}(.*?){_VE}", seg, re.S)
            before, _, after = _text(seg).partition(_VS)
            if not m or not before.rstrip().endswith((":", "：")) or after.partition(_VE)[2].strip():
                continue
            right = next((o for o in cells if o.row == c.row and o.col == c.col + c.colspan and not o.text.strip()), None)
            run = re.search(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', seg)
            room = _inner_width(xml, c, chars)
            if right is None or not run or room is None:
                continue
            value = html.unescape(m.group(1))
            rseg = xml[right.start:right.end]
            rrun = re.search(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', rseg)
            # 값은 채운 글자 모양(_apply_marks와 같은 것)으로 셈, 어림이라 5% 여유
            width = lambda text, cid: sum(chars.char_width(cid, ch) for ch in text) * 1.05
            need = width(f"{before.rstrip()} ", run.group(1)) + width(value, _label_variant(chars, run.group(1)))
            vw = width(value, _label_variant(chars, rrun.group(1) if rrun else run.group(1)))
            if need <= room or vw > (_inner_width(xml, right, chars) or 0):
                continue
            pm = re.search(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', rseg)
            new = _set_cell(rseg, [value], para_id=chars.left_any(pm.group(1)) if pm else None)
            new = new.replace(escape(value), _mark(value), 1)
            if new == rseg:
                continue
            edits[(right.start, right.end)] = new
            edits[(c.start, c.end)] = seg[:m.start()] + seg[m.end():]
            rep.filled.append(f"{_sq(before)[:20]} → 오른쪽 칸")
    for (a, b), new in sorted(edits.items(), reverse=True):
        xml = xml[:a] + new + xml[b:]
    return xml


def _apply_marks(xml: str, chars: "_Chars | None") -> str:
    """이름표 뒤에 끼워 넣은 값(_mark)을 그 글 조각만 11pt 글자 모양으로 떼어 냄 — 같은 줄의 이름표·빈칸은 원래 글자 모양 그대로."""
    if _VS not in xml:
        return xml
    out, pos = [], 0
    for m in re.finditer(f"{_VS}(.*?){_VE}", xml, re.S):
        before = xml[max(0, m.start() - 20000):m.start()]
        runs = list(re.finditer(r'<([\w.-]+:)?run\b[^>]*?charPrIDRef="(\d+)"[^>]*>', before))
        ts = list(re.finditer(r"<(?:[\w.-]+:)?t\b[^>]*>", before))
        value = m.group(1)
        if chars is not None and runs and ts:
            r, t = runs[-1], ts[-1]
            # 밑줄 그은 빈칸 조각('      (서명)')에 넣은 값은 밑줄을 그대로 — 이름표가 앞 조각에 있고 이 조각의 값 앞은 빈칸뿐일 때만
            head = before[t.end():]
            para = before[max([pm.start() for pm in re.finditer(r"<(?:[\w.-]+:)?p\b", before)] or [0]):r.start()]
            under = (not head.strip() and bool(head or xml[m.end():m.end() + 1] == " ") and bool(_sq(_text(para)))
                     and chars.underlined(r.group(2)))
            new = _label_variant(chars, r.group(2), under)
            if new != r.group(2):
                p = r.group(1) or ""
                value = (f'</{p}t></{p}run><{p}run charPrIDRef="{new}"><{p}t>{value}</{p}t></{p}run>'
                         f"{r.group(0)}{t.group(0)}")
        out.append(xml[pos:m.start()] + value)
        pos = m.end()
    return "".join(out) + xml[pos:]


_NUMERIC_LINE = re.compile(r"[\d,.\-~]+")


def _wrap_track_cell(xml: str, c, lines: list[str], keep: bool, rep: FillReport, chars: "_Chars | None" = None) -> tuple:
    """실적 표 글 칸(사업명·업무수행 내용)을 낱말 단위로 줄을 나눠 넣음 — 한글은 칸 끝에서 글자 단위로 잘려
    '공간디자' / '인 및'처럼 낱말 가운데가 갈렸음(11/12 사용자). 칸 너비(열 넓히기 뒤)에 11pt로 들어가는 만큼 낱말을 이어 붙이고,
    낱말 하나가 칸보다 넓으면('실내건축·') 그 칸 글자를 줄여 한 줄에(`rep.one_line`)."""
    if keep or not lines or all(_NUMERIC_LINE.fullmatch(x.strip() or "0") for x in lines):
        return c, lines, keep
    seg = xml[c.start:c.end]
    sizes = re.findall(r'<(?:[\w.-]+:)?cellSz\b[^>]*\bwidth="(\d+)"', seg)
    tag = re.findall(r'<(?:[\w.-]+:)?cellMargin\b[^>]*>', seg)
    mg = dict(re.findall(r'\b(left|right)="(\d+)"', tag[-1] if tag else ""))
    if not sizes:
        return c, lines, keep
    room = (int(sizes[-1]) - int(mg.get("left", 141)) - int(mg.get("right", 141))) * 0.95
    height = FILL_HEIGHT
    if chars is not None:  # 이름표(머리글) 글자가 11pt보다 크면 값도 그 크기로 들어감(11/10) — 그 크기로 셈
        height = max(FILL_HEIGHT, _label_face(xml, c, chars)[1] or 0)
    out: list[str] = []
    too_wide = False
    for line in lines:
        cur = ""
        for word in line.split():
            w = _cjk_width(word, height)
            # 낱말이 칸보다 조금 넓으면('실내건축·') 글자를 줄여 한 줄에 — 9pt로도 안 들어가는 긴 낱말(띄어쓰기 없는 사업명)은
            # 줄이지 않고 칸 끝에서 넘어가게 둠(7pt까지 작아져 못 읽음)
            if w > room and _cjk_width(word, 900) <= room:
                too_wide = True
            trial = f"{cur} {word}" if cur else word
            if cur and _cjk_width(trial, height) > room:
                out.append(cur)
                cur = word
            else:
                cur = trial
        if cur:
            out.append(cur)
    if too_wide:
        rep.one_line.add(c.start)
    rep.word_cells.add(c.start)
    return c, out or lines, keep


def _widen_track_cols(xml: str, tbl: tuple[int, int], tracks: list[dict], chars: "_Chars | None" = None) -> str:
    """실적 표 값이 11pt로 읽기 좋게 들어가도록 열 너비를 다시 나눔 — 표 전체 너비는 그대로.
    받는 열(먼저 받는 순서): ① 금액(한 줄 — 11/12 사용자: 줄일 거면 연도를 줄이고 금액은 크게) ② '단독'·'전시·체험'처럼 짧은 낱말
    (낱말이 칸보다 넓으면 글자가 겹쳐 보임) ③ 사업명 같은 글(두 줄 안에) ④ 사업기간(남는 몫만 — 모자라면 글자를 줄여 한 줄에, `rep.one_line`).
    내주는 열: 실적을 넣지 않아 비는 열(발주처 기관명·주소·전화번호 등 — 머리글이 들어갈 만큼, 원래 너비의 절반까지, 11/12 당진)
    → 그다음 가장 넓은 열의 남는 너비(원래 너비의 60% 밑으로는 안 줄임). 여러 열을 합친 칸은 덮는 열의 증감을 더함."""
    cells = _cells(xml, tbl)
    probe = FillReport("x")
    edits = _fill_tracks(xml, cells, tracks, probe)
    value_h = FILL_HEIGHT  # 머리글이 11pt보다 크면 값도 그 크기로 들어감(11/10) — 그 크기로 셈(11/12 당진: 12pt)
    if chars is not None:
        for c, _l, _k in edits[:12]:
            value_h = max(value_h, _label_face(xml, c, chars)[1] or 0)

    def tw(x: str, h: int | None = None) -> float:
        return _cjk_width(x, h or value_h)

    def width(seg: str) -> int | None:
        m = re.findall(r'<(?:[\w.-]+:)?cellSz\b[^>]*\bwidth="(\d+)"', seg)
        return int(m[-1]) if m else None

    def margin(seg: str) -> int:
        tag = re.findall(r'<(?:[\w.-]+:)?cellMargin\b[^>]*>', seg)
        mg = dict(re.findall(r'\b(left|right)="(\d+)"', tag[-1] if tag else ""))
        return int(mg.get("left", 141)) + int(mg.get("right", 141))

    need: dict[int, tuple[int, float]] = {}  # 열 → (받는 순서, 필요한 글 너비)
    filled: set[int] = set()
    rows_filled: set[int] = set()
    for c, lines, _keep in edits:
        lines = [x.strip() for x in lines if x and x.strip()]
        if c.colspan != 1 or not lines:
            continue
        filled.add(c.col)
        rows_filled.add(c.row)
        if all(_NUMERIC_LINE.fullmatch(x) for x in lines):
            # 금액 먼저, 사업기간('~' 두 줄)은 맨 뒤, 연번 같은 숫자는 그 사이
            rank = -1 if c.start in probe.one_line and len(lines) == 1 else 3 if len(lines) > 1 else 0
            want = (rank, max(tw(x) for x in lines))
        else:
            words = [w for x in lines for w in x.split()]
            short = [w for w in words if len(w) <= 6]
            longest = max(tw(x) for x in lines)
            # 짧은 낱말 몇 개('단독'·'전시·/체험')만 낱말 단위로 — 사업명처럼 긴 글은 두 줄 안에(11/12: 사업명이 4~5글자씩 줄바꿈)
            if all(len(w) <= 6 for w in words) and sum(len(x) for x in lines) <= 10:
                want = (1, max(tw(w) for w in words))
            else:
                want = (2, max(longest / 2, max((tw(w) for w in short), default=0.0)))
        old_want = need.get(c.col)
        need[c.col] = want if old_want is None else (min(old_want[0], want[0]), max(old_want[1], want[1]))
    if not need:
        return xml
    base: dict[int, int] = {}
    marg: dict[int, int] = {}
    head_need: dict[int, float] = {}  # 비는 열이 머리글은 들어갈 만큼 남김
    for c in cells:
        seg = xml[c.start:c.end]
        w = width(seg)
        if c.colspan == 1 and w:
            base[c.col] = min(base.get(c.col, w), w)
            marg[c.col] = max(marg.get(c.col, 0), margin(seg))
            if c.row not in rows_filled and c.text.strip():
                word = max((tw(x, 1000) for x in re.split(r"\s+", c.text.strip()) if x), default=0.0)
                # 머리글의 긴 낱말('고(단독/공동)'·'전화번호')은 두 줄로 나뉘어도 됨 — 3글자 너비까지만 지킴, 비는 열은 2글자(11/12 당진:
                # 값이 12pt라 금액·분야가 더 넓어야 해서 사업명 몫이 모자랐음)
                head_need[c.col] = max(head_need.get(c.col, 0.0), word)
    if not base:
        return xml
    def want_w(col: int, h: int = 0) -> int:
        h = h or value_h
        return int(need[col][1] * h / value_h * 1.06) + marg.get(col, 282)
    # 내주는 열과 내줄 수 있는 너비: ① 비는 열(머리글이 들어갈 만큼, 절반까지) ② 값이 칸보다 좁은 열의 남는 너비(원래 너비의 60%는 남김)
    # ③ 사업기간 — 9pt로 한 줄에 들어갈 만큼까지(남는 몫이 모자라면 글자를 줄여 한 줄에)
    cap: dict[int, int] = {}
    order: dict[int, int] = {}
    for col in head_need:
        head_need[col] = min(head_need[col], 3000.0 if col in filled else 2000.0)
    noted = {c.col for c in cells if _TOP_NOTE.fullmatch(_sq(c.text))}  # '최대실적'이 적힌 비고 열은 비는 열이 아님 — 안 줄임(12/22)
    for col, w in base.items():
        if col not in filled and col not in noted:
            cap[col], order[col] = max(0, min(int(w * 0.5), int(w - head_need.get(col, 0.0) * 1.06 - marg.get(col, 282)))), 0
        elif col in need:
            keep = max(int(w * 0.6), int(head_need.get(col, 0.0) * 1.06) + marg.get(col, 282))  # 머리글('연번')은 한 줄에
            if need[col][0] == 3:
                cap[col], order[col] = max(0, w - max(want_w(col, 900), keep)), 2
            elif want_w(col) < w:
                cap[col], order[col] = max(0, w - max(want_w(col), keep)), 1
    delta: dict[int, int] = {}
    for col in sorted(need, key=lambda k: (need[k][0], k)):
        if col not in base or delta.get(col, 0) < 0:  # 이미 내준 열(사업기간)은 다시 받지 않음
            continue
        d = want_w(col) - base[col]
        if d <= 0:
            continue
        got = 0
        for k in sorted(cap, key=lambda k: (order[k], -cap[k])):
            take = min(cap[k], d - got)
            if k == col or take <= 0 or (need[col][0] == 3 and order[k] == 2):
                continue
            cap[k] -= take
            delta[k] = delta.get(k, 0) - take
            got += take
            if got >= d:
                break
        if got:
            delta[col] = delta.get(col, 0) + got
    if not any(delta.values()):
        return xml

    def shift(seg: str, c) -> str:
        dd = sum(delta.get(k, 0) for k in range(c.col, c.col + c.colspan))
        if not dd:
            return seg
        sizes = list(re.finditer(r'(<(?:[\w.-]+:)?cellSz\b[^>]*\bwidth=")(\d+)(")', seg))
        if not sizes:
            return seg
        last = sizes[-1]  # 칸 안 표가 있어도 맨 마지막 cellSz가 이 칸 것
        return seg[:last.start(2)] + str(int(last.group(2)) + dd) + seg[last.end(2):]
    for c in sorted(_cells(xml, tbl), key=lambda c: c.start, reverse=True):
        xml = xml[:c.start] + shift(xml[c.start:c.end], c) + xml[c.end:]
    return xml


def _split_tall_rows(xml: str, tbl: tuple[int, int], need: int) -> str:
    """실적표 아래가 세로로 긴 빈 칸 한 줄뿐이면(11/04 필암서원 서식16 — 17.8cm 한 줄) 그 줄을 실적 수만큼(칸 높이가 허락하는 만큼)
    같은 높이의 줄로 나눔 — 표 전체 높이는 그대로, 줄마다 실적 하나. 세로로 합친 칸('②기타실적')은 나눈 줄만큼 더 걸치게 함
    (12/31 — 예전엔 합친 칸이 있는 표를 안 나눠 기타실적에 1건만 들어감). '최대실적' 줄은 1건 자리라 안 나눔."""
    seg = xml[tbl[0]:tbl[1]]
    trs = _spans(seg, "tr")
    cells = _cells(xml, tbl)
    rows: dict[int, list[Cell]] = {}
    for c in cells:
        rows.setdefault(c.row, []).append(c)
    head = next((r for r in sorted(rows) if any(re.search(r"사업명|용역명|공사명", _bare_head(_sq(c.text))) for c in rows[r])
                 and any("금액" in _sq(c.text) for c in rows[r])), None)
    if head is None or len(trs) != len(rows):
        return xml
    def merged(tc: str) -> int:  # 그 칸(안쪽 표 말고 바깥 것 — 마지막 cellSpan)이 걸친 줄 수
        return int((re.findall(r'cellSpan\b[^>]*\browSpan="(\d+)"', tc) or ["1"])[-1])

    def heights(tr: str) -> list[int]:  # 합치지 않은 칸들의 높이
        return [int(x) for s, e in _spans(tr, "tc") if merged(tr[s:e]) == 1 for x in re.findall(r'cellSz\b[^>]*height="(\d+)"', tr[s:e])]

    def widen(part: str, row: int, more: int) -> str:  # part(row째 줄들) 안에서 r줄을 걸치는 합친 칸을 more줄 더
        for s, e in reversed(_spans(part, "tc")):
            tc = part[s:e]
            at = re.findall(r'cellAddr\b[^>]*\browAddr="(\d+)"', tc)
            if at and merged(tc) > 1 and int(at[-1]) <= row < int(at[-1]) + merged(tc):
                tc = re.sub(r'(cellSpan\b[^>]*\browSpan=")\d+"', lambda m: f'{m.group(1)}{merged(part[s:e]) + more}"', tc)
                part = part[:s] + tc + part[e:]
        return part

    head_h = max(heights(seg[trs[head][0]:trs[head][1]]) or [0])
    name_col = next((c.col for c in rows[head] if re.search(r"사업명|용역명|공사명", _bare_head(_sq(c.text)))), None)

    def slot(r: int) -> bool:  # 실적을 넣을 빈 줄 — 왼쪽 '구분' 같은 세로로 합친 칸의 글은 상관없음
        own = [c for c in rows[r] if c.rowspan == 1]
        return (all(c.blank or _note_only(c.text) for c in own) and any(c.col == name_col for c in own))

    empty = [r for r in sorted(rows) if r > head and slot(r)]
    for r in empty:
        if any(_TOP_ROW.fullmatch(_sq(c.text)) for c in rows[r]):
            continue
        tr = seg[trs[r][0]:trs[r][1]]
        hs = heights(tr)
        if not hs or not head_h:
            continue
        # 연번 '1'만 미리 적힌 줄도 실적 한 줄 자리(11/18 봉평) — 그만큼 덜 나눔
        numbered = sum(1 for rr in sorted(rows) if rr > head and rr not in empty and all(
            c.blank or _note_only(c.text) or (c.col == min(x.col for x in rows[rr]) and re.fullmatch(r"\d+\.?", _sq(c.text)))
            for c in rows[rr]))
        k = min(need - (len(empty) - 1) - numbered, max(hs) // max(head_h, 2000))  # 한 줄 높이 = 머리줄 높이(최소 약 7mm)
        if k < 2:
            continue
        new_h = max(hs) // k
        copies = []
        for i in range(k):
            t = tr
            for s, e in reversed(_spans(tr, "tc")):
                tc = tr[s:e]
                if merged(tc) == 1:
                    tc = re.sub(r'(cellSz\b[^>]*height=")\d+"', lambda m: f'{m.group(1)}{new_h}"', tc)
                elif i:  # 합친 칸은 첫 줄에만 두고 걸친 줄 수를 늘림
                    tc = ""
                t = t[:s] + tc + t[e:]
            if not i:
                t = widen(t, r, k - 1)
            t = re.sub(r'(cellAddr\b[^>]*rowAddr=")(\d+)"', lambda m: f'{m.group(1)}{int(m.group(2)) + i}"', t)
            if i < k - 1:  # '※ 간략하게 기재' 안내는 맨 아래 줄에만 남김(줄마다 되풀이되지 않게, 11/18)
                t = re.sub(r"(<(?:[\w.-]+:)?t\b[^>]*>)([^<]*※[^<]*)(</(?:[\w.-]+:)?t>)", r"\1\3", t)
            copies.append(t)
        after = seg[trs[r][1]:]
        after = re.sub(r'(cellAddr\b[^>]*rowAddr=")(\d+)"', lambda m: f'{m.group(1)}{int(m.group(2)) + k - 1}"', after)
        seg = widen(seg[:trs[r][0]], r, k - 1) + "".join(copies) + after
        seg = re.sub(r'(<(?:[\w.-]+:)?tbl\b[^>]*\browCnt=")(\d+)"', lambda m: f'{m.group(1)}{int(m.group(2)) + k - 1}"', seg, count=1)
        return xml[:tbl[0]] + seg + xml[tbl[1]:]  # 한 번에 한 줄만(나눈 뒤 위치가 바뀜)
    return xml


_NUMBER = re.compile(r"[\d*][\d\-*~.() ]{5,}")


def _align_numbers(xml: str, edits: list, chars: "_Chars", override: dict[int, str]) -> None:
    """같은 표·같은 열에 넣은 번호(전화·FAX·등록번호) 칸 중 하나가 가운데 정렬이면 나머지 번호 칸도 가운데로
    (11/04 사용자 요청: 서식 1에서 FAX만 가운데, 법인등록번호·전화는 왼쪽이라 어긋나 보임)."""
    by_col: dict[int, list[tuple[Cell, str]]] = {}
    for cell, lines, _keep in edits:
        # '031-000-0000 (mail@…)'(전화(전자우편) 칸, 11/11)도 번호 칸으로 — 같은 열 FAX가 가운데면 같이 가운데
        if not lines or len(lines) != 1 or not _NUMBER.fullmatch(re.sub(r"\s*\([^()]*@[^()]*\)$", "", lines[0].strip())):
            continue
        m = re.search(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', xml[cell.start:cell.end])
        if m:
            by_col.setdefault(cell.col, []).append((cell, m.group(1)))
    for group in by_col.values():
        center = next((pid for _c, pid in group if chars.align(pid) == "CENTER"), None)
        if center is None or len(group) < 2:
            continue
        for cell, pid in group:
            if chars.align(pid) != "CENTER" and cell.start not in override:  # 앞서 정한 칸(연혁 연월 왼쪽 — 11/23)은 그대로
                override[cell.start] = center


def _align_right_cells(xml: str, edits: list, chars: "_Chars", override: dict[int, str], names: tuple = ()) -> None:
    """같은 표에 넣은 값 칸 대부분이 가운데 정렬인데 홀로 오른쪽 정렬인 칸은 가운데로(11/13 사용자 제보: 위임장 '소 속 (업체명)' 칸의
    '(주)지일'만 오른쪽으로 치우침 — 원본 문단이 오른쪽 정렬). 금액처럼 오른쪽이 맞는 칸이 많은 표는 그대로.
    **회사명·대표자 이름이 든 칸은 오른쪽 정렬로 두지 않음**(11/16 사용자: '성명이나 상호명은 우측 정렬할 일이 절대 없어' —
    제천 대표자 선임계 '대표자명 | 이운봉'이 원본 칸 정렬대로 오른쪽에 붙었음) — 표 값 칸 대부분이 가운데면 가운데, 아니면 왼쪽."""
    names = tuple(n for n in names if n)
    pids = []
    for cell, lines, _keep in edits:
        if cell.start in override or not lines:
            continue
        m = re.search(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', xml[cell.start:cell.end])
        if m:
            pids.append((cell, m.group(1)))
    aligns = [chars.align(pid) for _c, pid in pids]
    mostly_center = aligns.count("CENTER") >= 2 and aligns.count("CENTER") > aligns.count("RIGHT")
    for cell, pid in pids:
        if chars.align(pid) != "RIGHT" or cell.start in override:
            continue
        value = " ".join(next(e[1] for e in edits if e[0] is cell))
        if names and any(n in value for n in names):
            override[cell.start] = chars.centered(pid) if mostly_center else chars.left_any(pid)
    if not mostly_center:
        return
    for cell, pid in pids:
        if cell.start in override:
            continue
        if chars.align(pid) == "RIGHT" and not _NUMBER.fullmatch(" ".join(next(e[1] for e in edits if e[0] is cell)).strip()):
            override[cell.start] = chars.centered(pid)


_SEAL_RX = re.compile(_SEAL_TAIL)


def _seal_spots(xml: str, chars: "_Chars") -> list[tuple[float | None, str, int]]:
    """'(인)' 등 도장 글이 든 문단마다 (도장 글이 시작하는 가로 자리 어림, 그 앞 글, 도장 글 크기) — 문서 순서.
    자리는 줄(표 칸 안이면 칸 안쪽) 왼쪽 끝부터 HWPUNIT. 줄이 여럿이거나 줄 너비를 모르면 None."""
    return [(x, lab, h) for x, lab, h, _at, _al, _cid in _seal_spots_at(xml, chars)]


def _seal_spots_at(xml: str, chars: "_Chars", tail: bool = True) -> list[tuple]:
    """`_seal_spots`와 같고, 끝에 (도장 글이 시작하는 글자 자리, 문단 정렬, 그 글 조각 글자 모양 id)도.
    tail=False면 줄 끝 빈칸은 너비에 안 셈(넘침 판정 — 끝 빈칸은 줄을 안 넘김)."""
    cells = _all_spans(xml, "tc")
    out = []
    for ps, pe in _all_spans(xml, "p"):
        para = xml[ps:pe]
        if re.search(r"<(?:[\w.-]+:)?(?:p|tbl)\b", para[2:]):  # 안에 문단·표가 든 바깥 문단은 건너뜀(안쪽 문단을 따로 봄)
            continue
        hit = None
        for t in re.finditer(r"(<(?:[\w.-]+:)?t\b[^>/]*>)(.*?)(</(?:[\w.-]+:)?t>)", para, re.S):
            m = _SEAL_RX.search(t.group(2))
            if m:
                hit = t.start(2) + m.start()
                break
        if hit is None:
            continue
        runs = re.findall(r'<(?:[\w.-]+:)?run\b[^>]*?charPrIDRef="(\d+)"', para[:hit])
        seal_cid = runs[-1] if runs else "0"
        open_end = para.index(">") + 1
        close = para.rfind("</")
        # 문단 안 줄바꿈(lineBreak)이 있으면 도장 글이 든 줄만 셈 — 위임장 '(빈 줄) ⏎ 대리인 :      (인)'(11/27)
        breaks = list(re.finditer(r"<(?:[\w.-]+:)?lineBreak\b[^>]*/>", para))
        line_s = max([b.end() for b in breaks if b.end() <= hit], default=open_end)
        line_e = min([b.start() for b in breaks if b.start() >= hit], default=close)
        lead = "" if line_s == open_end else f'<hp:run charPrIDRef="{_prefix_width(para[open_end:line_s], chars)[1]}"><hp:t>'
        pw, cur = _prefix_width(lead + para[line_s:hit], chars)
        label = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", para[line_s:hit])).replace(_VS, "").replace(_VE, "")).strip()
        h = chars.height(cur)
        line_w = _line_width(xml, ps, cells)
        pm = re.match(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', para)
        align0 = chars.geom(pm.group(1))[0] if pm else "LEFT"
        cs = max((s0 for s0, e0 in cells if s0 <= ps < e0), default=None)
        split = cs is not None and _SPLIT in xml[cs:xml.index(">", cs)]
        if split:
            align0 = "SPLIT"
        if line_w is None:
            out.append((None, label, h, ps + hit, align0, seal_cid))
            continue
        line = para[line_s:line_e]
        while not tail:
            line, cut = re.subn(r" +((?:<[^>]*>)*)$", r"\1", line)
            if not cut:
                break
        tw, _c = _prefix_width(lead + line, chars)
        align, left, intent, right = chars.geom(pm.group(1)) if pm else ("LEFT", 0, 0, 0)
        kind = "SPLIT" if split else align  # 두 줄로 나눈 칸은 자리 맞춤(빈칸·글자 줄이기) 대상 아님
        ind = max(intent, 0) if line_s == open_end else max(-intent, 0)  # 첫 줄은 들여쓰기, 다음 줄은 내어쓰기
        start = left + ind
        area = line_w - left - right - ind
        if area <= 0 or tw > area * 1.02:  # 한 줄에 안 듦 — 자리를 어림할 수 없음
            out.append((None, label, h, ps + hit, kind, seal_cid))
            continue
        x = start + pw + {"CENTER": (area - tw) / 2, "RIGHT": area - tw}.get(align, 0)
        out.append((x, label, h, ps + hit, kind, seal_cid))
    return out


def _shrink_seal_values(before: str, after: str, chars: "_Chars | None") -> str:
    """빈칸을 한 칸까지 줄여도 '(인)'이 오른쪽으로 밀린 줄(원래 빈칸보다 회사명·이름이 넓음)은 그 줄의 채운 값 글자만 줄여 '(인)'을 원래 자리에
    (11/27 사용자 '서식과 다르면 같게' — 서명 칸 '이름 (서명 또는 날인)' 한 줄 규칙(11/23)처럼 7pt까지). 줄인 뒤 빈칸을 다시 맞춤."""
    if chars is None:
        return after
    for _round in range(3):
        base = {new: (cid, face) for (cid, _h, face, _u), new in chars.added.items()}
        b, a = _seal_spots_at(before, chars), _seal_spots_at(after, chars)
        if len(a) != len(b):
            return after
        paras = _all_spans(after, "p")
        todo = []
        for (xb, *_r), (xa, _l, _h, at, align, cid) in zip(b, a):
            sp = chars.char_width(cid, " ")
            if xb is None or xa is None or align not in ("LEFT", "JUSTIFY", "DISTRIBUTE", "CENTER") or sp <= 0 or xa - xb <= sp * 0.6:
                continue
            ps, pe = min(((s0, e0) for s0, e0 in paras if s0 <= at < e0), key=lambda x: x[1] - x[0], default=(None, None))
            if ps is None:
                continue
            runs = [m for m in re.finditer(r'(<(?:[\w.-]+:)?run\b[^>]*?charPrIDRef=")(\d+)("[^>]*>)(.*?)(</(?:[\w.-]+:)?run>)',
                                           after[ps:pe], re.S) if m.group(2) in base and ps + m.start() < at]
            text = lambda m: unescape(re.sub(r"<[^>]+>", "", m.group(4)))
            width = sum(sum(chars.char_width(m.group(2), ch) for ch in text(m)) for m in runs)
            if not runs or width <= 0:
                continue
            if re.search(r"<(?:[\w.-]+:)?tab\b", after[ps + runs[-1].end():at]):
                continue  # 값 뒤 탭이 '(서명)' 자리를 맞추는 줄 — 탭 멈춤 자리라 값 너비와 상관없음(11/30 보안 서약서 성명 7pt로 줄던 것)
            need = (xa - xb) * (2 if align == "CENTER" else 1)  # 가운데 정렬은 줄인 만큼의 반만 옮겨 감(빈칸 맞춤이 나머지를 채움)
            todo.append((ps, runs, max(0.0, (width - need) / width)))
        if not todo:
            return after
        for ps, runs, scale in sorted(todo, key=lambda x: -x[0]):
            for m in reversed(runs):
                cid, face = base[m.group(2)]
                h = chars.height(m.group(2))
                new_h = max(MIN_HEIGHT, int(h * scale) // 10 * 10)
                if new_h >= h:
                    continue
                nid = chars.variant(cid, new_h)
                s0 = ps + m.start(2)
                after = after[:s0] + nid + after[s0 + len(m.group(2)):]
        after = restore_seals(before, after, chars)
    return after


def _drop_seal_tabs(before: str, after: str, chars: "_Chars | None") -> str:
    """이름을 넣어 줄을 넘게 된 '(인)' 줄이 (인) 앞을 빈칸이 아니라 탭으로 띄웠으면 (인) 쪽 탭부터 하나씩 빼 한 줄로(12/29 사용자 — 위임장
    '대표자  : [탭 3개](인)'에 이름을 넣자 (인)이 다음 줄로). 빼는 것은 값 뒤의 탭만(줄 앞 들여쓰기·':' 자리는 그대로), 다 빼도
    안 들어가면 원래 둠(넘침 알림)."""
    if chars is None:
        return after
    b = _seal_spots_at(before, chars, tail=False)
    for _round in range(200):
        a = _seal_spots_at(after, chars, tail=False)
        if len(a) != len(b):
            return after
        cut = None
        for (xb, lab_b, *_r), (xa, lab_a, _h, at, _al, _cid) in zip(b, a):
            if xb is None or xa is not None or lab_a == lab_b:  # 원래도 못 어림했거나, 안 넘었거나, 채운 게 없는 줄
                continue
            ps = max((s0 for s0, e0 in _all_spans(after, "p") if s0 <= at < e0), default=None)
            if ps is None:
                continue
            tabs, in_t = [], False  # 마지막 글자 뒤의 탭들(값과 '(인)' 사이)
            for m in re.finditer(r"<[^>]+>|[^<]+", after[ps:at]):
                part = m.group(0)
                if re.match(r"<(?:[\w.-]+:)?tab\b", part):
                    tabs.append((ps + m.start(), ps + m.end()))
                elif re.match(r"<(?:[\w.-]+:)?t\b[^>/]*>", part):
                    in_t = True
                elif re.match(r"</(?:[\w.-]+:)?t>", part):
                    in_t = False
                elif not part.startswith("<") and in_t and unescape(part).replace(_VS, "").replace(_VE, "").strip():
                    tabs = []
            if tabs:
                cut = tabs[-1]
                trial = after[:cut[0]] + after[cut[1]:]
                break
        if cut is None:
            return after
        after = trial
    return after


def restore_seals(before: str, after: str, chars: "_Chars | None") -> str:
    """채운 뒤 '(인)'이 원래 자리에서 빈칸 반 칸 넘게 옮겨 갔으면 '(인)' 바로 앞 빈칸 수를 고쳐 원래 자리로(11/27 사용자 '서식과 다르면 같게 하면
    되잖아' — 이름·회사명이 원래 빈칸보다 넓거나 좁아 어긋난 줄). 왼쪽·양쪽 정렬은 앞 빈칸만 늘이고 줄임, 가운데 정렬은 앞 빈칸을 '(인)' 뒤로
    옮겨(줄 길이 그대로 — 이름표 자리도 그대로). 이름과 '(인)' 사이는 한 칸까지만 줄임 — 그래도 모자라면 남은 만큼 옮겨 간 채로(공통 검사가 알림).
    오른쪽 정렬·자리를 어림 못 한 줄은 그대로."""
    if chars is None:
        return after
    b = _seal_spots_at(before, chars)
    for _round in range(4):
        a = _seal_spots_at(after, chars)
        if len(a) != len(b):
            return after
        fixes, room = [], {}
        for (xb, _lb, _hb, _pb, _ab, _cb), (xa, _la, _ha, at, align, cid) in zip(b, a):
            if xb is None or xa is None or align not in ("LEFT", "JUSTIFY", "DISTRIBUTE", "CENTER"):
                continue
            sp = chars.char_width(cid, " ")
            if sp <= 0 or abs(xa - xb) <= sp * 0.6:
                continue
            line_w = _line_width(after, at, _all_spans(after, "tc"))
            if line_w is not None:
                seal = _SEAL_RX.match(after[at:after.find("<", at)])
                pm = re.match(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', after[max(after.rfind("<hp:p ", 0, at), 0):])
                right = chars.geom(pm.group(1))[3] if pm else 0
                seal_w = sum(chars.char_width(cid, ch) for ch in (seal.group(0) if seal else ""))
                room[at] = max(0, int((line_w - right - xa - seal_w - sp * 0.5) // sp))  # 어림 오차 몫 빈칸 반 칸
            fixes.append((at, int(round((xa - xb) / sp)), align == "CENTER"))
        if not fixes:
            return after
        for at, n, center in sorted(fixes, reverse=True):
            t_start = after.rfind(">", 0, at) + 1  # 도장 글이 든 글 조각의 글 시작
            t_end = after.find("<", at)
            head, tail = after[t_start:at], after[at:t_end]
            lead = len(head) - len(head.rstrip(" "))
            m = _SEAL_RX.match(tail)
            seal_end = m.end() if m else 0
            trail = len(tail) - len(tail.rstrip(" "))
            k = n  # 가운데 정렬도 빈칸을 앞↔뒤로 옮기면 줄 길이가 그대로라 한 칸씩 옮겨 감
            if k > 0:  # 오른쪽으로 갔음 — 앞 빈칸을 줄임(한 칸은 남김)
                k = min(k, max(0, lead - 1))
                if not k:
                    continue
                head = head[:len(head) - k]
                if center:
                    tail = tail[:seal_end] + " " * k + tail[seal_end:] if seal_end else tail + " " * k
            else:  # 왼쪽으로 갔음 — 앞 빈칸을 늘림
                k = -k
                if not center:  # 늘려서 (인)이 줄을 넘지 않게(12/22 — 줄바꿈 금지가 원래 자리보다 먼저)
                    k = min(k, room.get(at, k))
                    if k <= 0:
                        continue
                head = head + " " * k
                if center:
                    cut = min(k, trail)
                    if cut:
                        tail = tail[:len(tail) - cut]
                    head = head + " " * (k - cut)  # 뒤 빈칸이 모자라면 앞에 더(가운데 정렬은 반 칸씩 옮겨 감)
            after = after[:t_start] + head + tail + after[t_end:]
    return after


def seal_moves(before: str, after: str, chars: "_Chars | None") -> list[str]:
    """채우기 전·후 같은 구역에서 '(인)' 자리가 도장 글 한 글자 너비보다 많이 달라진 줄(그 앞 글) — 11/27 공통 검사
    (사용자 '서식은 건들지 않는다' — 서명 줄을 채우는 길이 여럿이라 어느 길로 채웠든 마지막에 한 번 봄). 도장 글 수가 다르면 비교 안 함."""
    if chars is None:
        return []
    b, a = _seal_spots_at(before, chars), _seal_spots_at(after, chars)
    if len(a) != len(b):
        return []
    return [lab_a or lab_b for (xb, lab_b, hb, *_r), (xa, lab_a, ha, _at, kind, _cid) in zip(b, a)
            if kind != "SPLIT" and xb is not None and xa is not None and abs(xa - xb) > max(hb, ha) * 1.2]


def seal_wraps(before: str, after: str, chars: "_Chars | None") -> list[str]:
    """원래는 한 줄이던 '(인)' 줄이 채운 뒤 줄을 넘는 것(그 앞 글) — '(인)'은 절대 줄바꿈 안 됨(11/25). 자리 비교(`seal_moves`)는
    넘친 줄을 건너뛰므로 따로 봄(12/22)."""
    if chars is None:
        return []
    b, a = _seal_spots_at(before, chars, tail=False), _seal_spots_at(after, chars, tail=False)
    if len(a) != len(b):
        return []
    return [y[1] or x[1] for x, y in zip(b, a) if x[0] is not None and y[0] is None]


def _seal_keep(cell: str, name: str, chars: "_Chars", label_h: int = 0, colon: bool = False) -> tuple[str, int] | None:
    """'(인)'만 있던 표 칸에 이름을 넣을 때 '(인)'을 원래 자리에 두는 (문단 모양 id, 이름 뒤 빈칸 수) — 왼쪽 정렬 + 왼쪽 여백 사본으로
    이름이 (인) 바로 앞 두 칸에서 끝나게(11/27 사용자 '원래 자리로' — 11/11 '(인)은 칸 오른쪽 끝'·11/04 '가운데 정렬'을 대체).
    **'(인)'은 절대 줄바꿈 안 됨(11/25)이 원래 자리보다 먼저** — 원래 자리에 두면 칸을 넘을 땐 왼쪽으로 당김(12/22).
    colon(이름표가 ':'로 끝남)이면 이름은 ':' 옆(칸 왼쪽 끝)에, '(인)'만 원래 자리에(12/22 사용자 — '대 표 자 :' 옆 이름만 밀려 보임).
    이름·빈칸·도장 글은 실제로 쓰는 모양(좁은 자간은 0)으로 잼. 칸 너비·글자 모양을 모르면 None."""
    spots = _seal_spots(cell, chars)
    pm = re.search(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', cell)
    run = re.search(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', cell)
    if not spots or spots[0][0] is None or not pm or not run:
        return None
    cid = run.group(1)
    scale = max(FILL_HEIGHT, label_h) / max(1, chars.height(cid))  # 채운 글은 11pt, 이름표가 크면 이름표 크기(_fill_variant)
    tag = _spacing_tag(chars._block(cid))
    hangul = re.search(r'hangul="(-?\d+)"', tag.group(0)) if tag else None
    if hangul and int(hangul.group(1)) < TIGHT_SPACING:  # 채운 글은 좁은 자간을 풀어 씀
        scale /= 1 + int(hangul.group(1)) / 100
    width = lambda text: sum(chars.char_width(cid, ch) for ch in text) * scale
    space = width(" ")
    if space <= 0:
        return None
    gap = 2
    margin = spots[0][0] - width(name) - gap * space
    area = _line_width(cell, pm.start(), [(0, len(cell))])
    if area is not None:
        seal = re.sub(r"<[^>]+>", "", "".join(re.findall(r"<(?:[\w.-]+:)?t\b[^>/]*>(.*?)</(?:[\w.-]+:)?t>", cell, re.S))).strip()
        right = chars.geom(pm.group(1))[3]
        margin = min(margin, area - right - width(name + seal) - (gap + 0.5) * space)  # 어림 오차 몫 빈칸 반 칸
    if colon:
        return chars.left_at(pm.group(1), 0), gap + max(0, int(margin // space))
    return chars.left_at(pm.group(1), max(0, int(round(margin)))), gap


def _para_need(para: str, avail: int, chars: "_Chars") -> tuple[int, int, int]:
    """너비 avail에 놓인 문단의 (높이 어림, 줄 수, 한 줄 높이)."""
    pm = re.search(r'paraPrIDRef="(\d+)"', para)
    spacing = chars.spacing(pm.group(1)) if pm else 1.6
    width, cur, in_t, tallest = 0.0, "0", False, 0
    for part in re.split(r"(<[^>]+>)", para):
        if part.startswith("<"):
            run = re.match(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', part)
            if run:
                cur = run.group(1)
                tallest = max(tallest, chars.height(cur))
            elif re.match(r"<(?:[\w.-]+:)?t\b", part):
                in_t = True
            elif re.match(r"</(?:[\w.-]+:)?t>", part):
                in_t = False
            elif re.match(r"<(?:[\w.-]+:)?tab\b", part):
                tw = re.search(r'\bwidth="(\d+)"', part)
                width += int(tw.group(1)) if tw else chars.height(cur) * 2
        elif in_t:
            width += sum(chars.char_width(cur, ch) for ch in unescape(part))
    lines = max(1, -(-int(width) // avail))
    one = int((tallest or 1000) * (spacing if spacing else 1.0))
    return lines * one + (chars.para_gap(pm.group(1)) if pm else 0), lines, one


def _cell_need(cell: str, chars: "_Chars") -> int | None:
    """칸 안 글이 차지할 높이 어림(HWPUNIT) — 문단마다 (줄 수 × 가장 큰 글자 × 줄 간격) + 칸 위아래 여백. 표가 든 칸은 None."""
    if re.search(r"<(?:[\w.-]+:)?tbl\b", cell[cell.find(">") + 1:]):
        return None
    size = re.search(r'<(?:[\w.-]+:)?cellSz\b[^>]*width="(\d+)"', cell)
    tag = re.search(r'<(?:[\w.-]+:)?cellMargin\b[^>]*>', cell)
    mg = dict(re.findall(r'\b(left|right|top|bottom)="(\d+)"', tag.group(0) if tag else ""))
    avail = (int(size.group(1)) if size else 0) - int(mg.get("left", 141)) - int(mg.get("right", 141))
    if avail <= 0:
        return None
    need = int(mg.get("top", 141)) + int(mg.get("bottom", 141))
    for ps, pe in _spans(cell, "p"):
        need += _para_need(cell[ps:pe], avail, chars)[0]
    return need


def _row_parts(tbl_xml: str) -> list[list[tuple[int, int]]]:
    return [[(ts + cs, ts + ce) for cs, ce in _spans(tbl_xml[ts:te], "tc")] for ts, te in _spans(tbl_xml, "tr")]


_ROWSPAN = re.compile(r'rowSpan="([2-9]|\d\d+)"')


def _row_info(tbl_xml: str, chars: "_Chars") -> list[tuple[int, int]] | None:
    """줄마다 (칸 높이, 글이 차지할 높이 어림). 세로로 합친 칸은 그 줄 계산에서 뺌. 어림이 안 되는 칸(표가 든 칸)이 있으면 None."""
    out = []
    for cells in _row_parts(tbl_xml):
        height, need = 0, 0
        for cs, ce in cells:
            cell = tbl_xml[cs:ce]
            h = re.search(r'<(?:[\w.-]+:)?cellSz\b[^>]*height="(\d+)"', cell)
            if not h:
                return None
            if _ROWSPAN.search(cell):
                continue
            n = _cell_need(cell, chars)
            if n is None:
                return None
            height, need = max(height, int(h.group(1))), max(need, n)
        out.append((height, need))
    return out


def _page_slack(xml: str, tbl_end: int) -> int | None:
    """표가 든 문단의 원본 줄 배치(linesegarray)로 본 그 쪽에 남는 높이(HWPUNIT) — 쪽 본문 높이 − (줄 위치 + 줄 높이). 모르면 None."""
    page = re.search(r'<(?:[\w.-]+:)?pagePr\b[^>]*\bheight="(\d+)".*?<(?:[\w.-]+:)?margin\b([^>]*)>', xml, re.S)
    seg = re.match(r'(?:<(?:[\w.-]+:)?t\s*/>|</(?:[\w.-]+:)?run>|\s)*<(?:[\w.-]+:)?linesegarray>(.*?)</(?:[\w.-]+:)?linesegarray>',
                   xml[tbl_end:tbl_end + 2000], re.S)
    if not page or not seg:
        return None
    mg = dict(re.findall(r'\b(header|footer|top|bottom)="(\d+)"', page.group(2)))
    lines = re.findall(r'vertpos="(\d+)" vertsize="(\d+)"', seg.group(1))
    if len(mg) < 4 or not lines:
        return None
    body = int(page.group(1)) - sum(int(v) for v in mg.values())
    vp, vs = map(int, lines[-1])
    return body - vp - vs


_HIST_DATE_HEAD = re.compile(r"(?:년월일|연월일|년월|연월|일자|일시|날짜)")


def _head_sq(text: str) -> str:
    """표 머리 칸 글자 — 빈칸과 점·가운뎃점·빗금·괄호·쌍점을 뺀 것('연.월.일'·'년/월/일'·'(연월일)' → '연월일')."""
    return re.sub(r"[.·・ㆍ/,()\[\]〔〕<>:：]", "", _sq(text))


HIST_GAP = 567  # 이름표 아래 연혁 칸 위·아래 여백(HWPUNIT, 2mm)


def _titled_before(xml: str, ts: int) -> bool:
    """표 바로 앞 글(표 밖 문단 — 앞 표가 끝난 뒤, 400자 안)에 '연혁'이 있는지. '2. 회사연혁' 문단 아래 '연월일 | 내 용 | 비 고' 표(11/23 안성시 —
    제목이 표 칸이 아니라 표 밖 문단이라 연혁 표로 못 봤음)."""
    prev = max((te for tts, te in _all_tables(xml) if te <= ts), default=0)
    text = _sq(re.sub(r"<[^>]+>", " ", xml[max(prev, ts - 6000):ts]))
    return "연혁" in text[-40:]


def _history_grid(cells: list[Cell], titled: bool = False) -> tuple[Cell, Cell, list[int]] | None:
    """연혁을 줄마다 적는 표('년 월 일 | 내 용 | 비 고' 머리 + 빈 줄) — (날짜 머리 칸, 내용 머리 칸, 빈 줄 번호들).
    머리 줄 바로 위가 '주요연혁'·'연혁' 칸일 때만(11/23 사용자 요청: 창원산업진흥원 별지 제5호 일반현황 — 연혁을 '주요연혁' 칸에 통째로 넣었음),
    또는 표 바로 앞 문단이 연혁 제목일 때(titled — `_titled_before`, 11/23 안성시 '2. 회사연혁')."""
    for date in cells:
        # 머리 칸 글자의 점·가운뎃점·빗금·괄호는 빼고 비교(11/27 사용자 — 태백 LED전광판 서식 8 '연.월.일 | 내 용 | 비 고' 표가 빔:
        # 붙여 쓴 '연월일'만 알았음)
        if not _HIST_DATE_HEAD.fullmatch(_head_sq(date.text)):
            continue
        body = next((c for c in cells if c.row == date.row and c.col > date.col and _head_sq(c.text) == "내용"), None)
        if body is None:
            continue
        above = [c for c in cells if c.row + c.rowspan == date.row]
        if not titled and not any("연혁" in _sq(c.text) for c in above):
            continue
        rows = []
        r = date.row + 1
        # 머리 바로 아래 '※ 작성 시 …' 안내만 적힌 줄은 그대로 두고 다음 줄부터(12/22 사용자 — 첫 줄 안내 때문에 연혁 표가 통째로 빔)
        while (line := [c for c in cells if c.row == r]) and any(not c.blank for c in line) \
                and all(c.rowspan == 1 and (c.blank or re.match(r"\s*※", c.text)) for c in line):
            r += 1
        while True:
            line = [c for c in cells if c.row == r]
            if not line or not all(c.blank and c.rowspan == 1 for c in line):
                break
            if not any(c.col == date.col for c in line) or not any(c.col == body.col for c in line):
                break
            rows.append(r)
            r += 1
        if rows:
            return date, body, rows
    # 머리 줄 없이 '주요연혁 | (연월) | (내용) | (비고)' 줄 + 같은 모양 빈 줄(11/23 사용자 지적: 장수군 일반현황 — 연혁 21줄을 이름표 옆 좁은 칸
    # 하나에 몰아넣었음). 이름표 줄부터 같은 열 모양의 빈 줄이 이어지면 첫째 빈 칸 = 연월, 둘째 = 내용
    for lab in cells:
        if "연혁" not in _sq(lab.text) or lab.rowspan != 1 or len(_sq(lab.text)) > 8:
            continue
        right = sorted((c for c in cells if c.row == lab.row and c.col > lab.col), key=lambda c: c.col)
        if len(right) < 2 or not all(c.blank and c.rowspan == 1 for c in right):
            continue
        shape = [(c.col, c.colspan) for c in sorted((c for c in cells if c.row == lab.row), key=lambda c: c.col)]
        rows, r = [lab.row], lab.row + 1
        while True:
            line = sorted((c for c in cells if c.row == r), key=lambda c: c.col)
            if not line or [(c.col, c.colspan) for c in line] != shape or not all(c.blank and c.rowspan == 1 for c in line):
                break
            rows.append(r)
            r += 1
        if len(rows) >= 2:
            # (11/23 사용자 — 주황 동그라미) 연혁은 이름표 아래 줄부터: 연월 = 이름표 아래 칸, 내용 = 그 오른쪽 칸(이름표 줄·맨 오른쪽 칸은 비움)
            return lab, right[0], rows[1:]
    return None


def _expand_history_rows(xml: str, need: int) -> tuple[str, bool]:
    """연혁 표의 빈 줄이 연혁보다 적으면 가운데 빈 줄을 같은 모양으로 늘림(원래 넣던 연혁을 빼지 않게 — 11/13 규칙). 칸은 지우거나 합치지 않음
    (11/23 사용자: '칸 자체를 없애면 안 되지' — 합친 칸은 한글에서 깨졌음). 마지막 줄은 아래 테두리가 있어서 복사하면 중간에 가로선이 생김 —
    빈 줄이 둘 이상이면 끝에서 둘째 줄을 복사해 마지막 줄 앞에 넣음. 뒤 줄 번호·표 줄 수·표 높이를 함께 고침. 늘렸으면 (새 xml, True)."""
    for ts, te in _all_tables(xml):
        cells = _cells(xml, (ts, te))
        grid = _history_grid(cells, _titled_before(xml, ts))
        if grid is None or len(grid[2]) >= need:
            continue
        last = grid[2][-2] if len(grid[2]) >= 2 else grid[2][-1]  # 복사할 줄(그 뒤에 사본을 넣음)
        trs = _spans(xml, "tr", ts + 1, te)
        own = [(s0, e0) for s0, e0 in trs if not any(a < s0 and e0 < b for a, b in trs if (a, b) != (s0, e0))]
        row_of = lambda seg: int(re.findall(r'rowAddr="(\d+)"', seg)[-1]) if re.search(r'rowAddr="\d+"', seg) else -1
        tr = next(((s0, e0) for s0, e0 in own if row_of(xml[s0:e0]) == last), None)
        if tr is None:
            continue
        add = need - len(grid[2])
        tbl = xml[ts:te]
        src = xml[tr[0]:tr[1]]
        src = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", src, flags=re.S)
        h = max((int(x) for x in re.findall(r'<(?:[\w.-]+:)?cellSz\b[^>]*\bheight="(\d+)"', src)), default=0)
        # 복사할 줄 뒤 줄들(마지막 빈 줄 포함)의 번호를 add만큼 밀고, 그 자리에 사본 줄을 넣음
        rel = tr[1] - ts
        head, tail = tbl[:rel], tbl[rel:]
        tail = re.sub(r'rowAddr="(\d+)"', lambda m: f'rowAddr="{int(m.group(1)) + add if int(m.group(1)) > last else int(m.group(1))}"', tail)
        copies = "".join(re.sub(r'rowAddr="\d+"', f'rowAddr="{last + k}"', src) for k in range(1, add + 1))
        tbl = head + copies + tail
        tbl = re.sub(r'(<(?:[\w.-]+:)?tbl\b[^>]*\browCnt=")(\d+)(")', lambda m: f"{m.group(1)}{int(m.group(2)) + add}{m.group(3)}", tbl, count=1)
        tbl = re.sub(r'(<(?:[\w.-]+:)?tbl\b[^>]*>\s*<(?:[\w.-]+:)?sz\b[^>]*\bheight=")(\d+)(")',
                     lambda m: f"{m.group(1)}{int(m.group(2)) + add * h}{m.group(3)}", tbl, count=1)
        xml = xml[:ts] + tbl + xml[te:]
        # 줄을 늘린 표는 쪽 끝에서 나뉘게(연혁이 많으면 한 쪽을 넘음 — 11/05 연혁 표 규칙과 같게)
        return _make_breakable(xml, ts, ts + len(tbl)), True
    return xml, False


def _make_breakable(xml: str, ts: int, te: int) -> str:
    """표(xml[ts:te])를 쪽 경계에서 나뉘게 — '글자처럼 취급'을 풀고 '나눔'(TABLE), 표가 든 문단 줄 배치는 지워 한글이 다시 계산."""
    tbl = xml[ts:te]
    head = re.match(r"<[^>]+>", tbl).group(0)
    new_head = re.sub(r'\bpageBreak="(?!CELL")\w+"', 'pageBreak="TABLE"', head) if "pageBreak=" in head else head[:-1] + ' pageBreak="TABLE">'
    tbl = new_head + tbl[len(head):]
    tbl = re.sub(r'(<(?:[\w.-]+:)?pos\b[^>]*\btreatAsChar=")1(")', r"\g<1>0\2", tbl, count=1)
    tbl = re.sub(r'(<(?:[\w.-]+:)?pos\b[^>]*\baffectLSpacing=")1(")', r"\g<1>0\2", tbl, count=1)  # 한글이 쓰는 '나눔' 표 모양 그대로
    xml = xml[:ts] + tbl + xml[te:]
    pe = xml.find("</hp:p>", ts + len(tbl))
    if pe > 0:
        tail = xml[ts + len(tbl):pe]
        tail = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", tail, flags=re.S)
        xml = xml[:ts + len(tbl)] + tail + xml[pe:]
    return xml


def _page_body(xml: str) -> int | None:
    """쪽 본문 높이(HWPUNIT) = 용지 높이 − 머리말·꼬리말·위·아래 여백. 모르면 None."""
    page = re.search(r'<(?:[\w.-]+:)?pagePr\b[^>]*\bheight="(\d+)".*?<(?:[\w.-]+:)?margin\b([^>]*)>', xml, re.S)
    if not page:
        return None
    mg = dict(re.findall(r'\b(header|footer|top|bottom)="(\d+)"', page.group(2)))
    return int(page.group(1)) - sum(int(v) for v in mg.values()) if len(mg) == 4 else None


def _unmerge_label_cells(tbl: str) -> str:
    """첫 열의 세로로 합친 머리 칸(rowSpan 4 이상, 글이 있는 칸 — '수행실적')을 줄마다 칸으로 나눔: 첫 줄 칸은 글 그대로 rowSpan 1,
    아래 줄에는 같은 모양의 빈 칸을 더함(칸을 지우지 않음). 합친 칸은 쪽을 넘을 때 한글이 줄을 통째로 밀어 표가 어색하게 나뉘었음."""
    trs = _spans(tbl, "tr")
    for ri, (a, b) in enumerate(trs):
        for cs, ce in _spans(tbl[a:b], "tc"):
            cell = tbl[a + cs:a + ce]
            m = re.search(r'<(?:[\w.-]+:)?cellSpan\b[^>]*\browSpan="(\d+)"', cell)
            addr = re.search(r'<(?:[\w.-]+:)?cellAddr\b[^>]*\bcolAddr="(\d+)"', cell)
            if not m or not addr or addr.group(1) != "0" or int(m.group(1)) < 4 or not _text(cell).strip():
                continue
            span = int(m.group(1))
            heights = []
            for k in range(span):
                row = tbl[trs[ri + k][0]:trs[ri + k][1]] if ri + k < len(trs) else ""
                hs = [int(h) for c2s, c2e in _spans(row, "tc") if not _ROWSPAN.search(row[c2s:c2e])
                      for h in re.findall(r'<(?:[\w.-]+:)?cellSz\b[^>]*\bheight="(\d+)"', row[c2s:c2e])]
                heights.append(max(hs, default=0))
            if ri + span > len(trs) or not all(heights):
                continue
            def reshape(c, row_no, height):
                c = re.sub(r'(<(?:[\w.-]+:)?cellSpan\b[^>]*\browSpan=")\d+(")', r"\g<1>1\2", c, count=1)
                c = re.sub(r'(<(?:[\w.-]+:)?cellAddr\b[^>]*\browAddr=")\d+(")', rf"\g<1>{row_no}\2", c, count=1)
                return re.sub(r'(<(?:[\w.-]+:)?cellSz\b[^>]*\bheight=")\d+(")', rf"\g<1>{height}\2", c, count=1)
            row0 = int(re.search(r'rowAddr="(\d+)"', cell).group(1))
            blank = re.sub(r"(<(?:[\w.-]+:)?t\b[^>]*>).*?(</(?:[\w.-]+:)?t>)", r"\1\2", cell, flags=re.S)
            blank = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", blank, flags=re.S)
            edits = [(a + cs, a + ce, reshape(cell, row0, heights[0]))]
            for k in range(1, span):
                ra = trs[ri + k][0]
                tr_open = re.match(r"<[^>]+>", tbl[ra:])
                at = ra + tr_open.end()
                edits.append((at, at, reshape(blank, row0 + k, heights[k])))
            # 위치가 어긋나지 않게 원본 tbl 기준으로 뒤에서부터 한 번에 바꿈
            res = tbl
            for x0, x1, new in sorted(edits, key=lambda e: e[0], reverse=True):
                res = res[:x0] + new + res[x1:]
            return _unmerge_label_cells(res)  # 다른 합친 칸도 같은 방식으로
    return tbl


def _split_track_tables(xml: str, chars: "_Chars", rep: FillReport, markers: list[str]) -> str:
    """실적을 넣은 표가 한 쪽보다 길면 쪽에서 나뉘게(11/12 사용자 제보: 실적 표가 쪽 끝에서 잘림 — 원본 표가 '글자처럼 취급' +
    '나누지 않음'이라 한 쪽을 넘는 부분이 안 보였음). 한 쪽 안에 드는 표는 그대로(쪽 배치를 안 바꿈)."""
    body = _page_body(xml)
    if not body or not markers:
        return xml
    for ts, te in reversed(_spans(xml, "tbl")):
        tbl = xml[ts:te]
        if re.search(r"<(?:[\w.-]+:)?tbl\b", tbl[4:]) or not any(m in tbl for m in markers):
            continue
        head = re.match(r"<[^>]+>", tbl).group(0)
        rows = _row_info(tbl, chars)
        if rows is None:
            continue
        height = sum(max(h, n) for h, n in rows)
        if height < body * 0.9:  # 글자 너비 어림 오차를 생각해 쪽 높이의 90%부터
            continue
        # 한 쪽을 넘는 표의 '수행실적' 같은 세로로 합친 머리 칸은 줄마다 나눔 — 합친 칸이 쪽을 넘으면 한글이 그 칸이 든 줄을 통째로 다음 쪽으로 밀어
        # 첫 쪽에 머리 줄만 남고 표가 세 쪽으로 나뉘었음(12/21 전남도청 조형물 서식 10)
        new_tbl = _unmerge_label_cells(tbl)
        if new_tbl != tbl:
            xml = xml[:ts] + new_tbl + xml[te:]
            te = ts + len(new_tbl)
            rep.filled.append("실적 표 '수행실적' 합친 칸을 줄마다 나눔(쪽이 넘어가도 줄이 이어지게) — 한글에서 확인")
        # '나눔'이 켜져 있어도 '글자처럼 취급'이면 한글이 안 나눔(12/30 사용자 제보 — 다음 쪽으로 못 넘어가 쪽 번호를 침범)
        pos = re.search(r"<(?:[\w.-]+:)?pos\b[^>]*>", tbl)  # 첫 pos = 표 자신(칸 안 그림의 pos가 뒤에 올 수 있음)
        inline = bool(pos and 'treatAsChar="1"' in pos.group(0))
        if ('pageBreak="TABLE"' in head or 'pageBreak="CELL"' in head) and not inline:
            continue
        xml = _make_breakable(xml, ts, te)
        rep.filled.append(f"실적 표가 한 쪽보다 길어(약 {height / 2834.6:.0f}cm) 쪽에서 나뉘게 함 — 한글에서 확인")
    return xml


def _split_long_tables(xml: str, chars: "_Chars", rep: FillReport, marker: str) -> str:
    """채운 글(연혁 등)이 칸 높이보다 1cm 넘게 길면 그 표를 쪽에서 나뉘게 — '글자처럼 취급'을 풀고 쪽 경계에서 '나눔'(11/05 사용자 요청:
    연혁이 길어 쪽 끝에서 잘림 — 쪽을 넘겨 모두 보이게). marker: 채운 글 중 한 줄(그 글이 든 표만)."""
    for ts, te in reversed(_spans(xml, "tbl")):
        tbl = xml[ts:te]
        if marker not in tbl or re.search(r"<(?:[\w.-]+:)?tbl\b", tbl[4:]):
            continue
        over = 0
        for cs, ce in _spans(tbl, "tc"):
            cell = tbl[cs:ce]
            if marker not in cell:
                continue
            h = re.search(r'<(?:[\w.-]+:)?cellSz\b[^>]*height="(\d+)"', cell)
            need = _cell_need(cell, chars)
            if h and need:
                over = max(over, need - int(h.group(1)))
        if over < 2835:
            continue
        xml = _make_breakable(xml, ts, te)
        rep.filled.append(f"연혁이 칸보다 {over / 2834.6:.1f}cm 길어 표가 쪽에서 나뉘게 함(글자처럼 취급 풀고 '나눔') — 한글에서 확인")
    return xml


def _keep_table_heights(before: str, after: str, chars: "_Chars", rep: FillReport) -> str:
    """채운 글 때문에 줄이 높아지면 같은 표에서 여유가 가장 많은 줄(연혁 빈 칸 등)을 그만큼 줄여 표 전체 높이를 원래대로(11/05 사용자 요청).
    계기: 필암서원 서식 12 — 원본도 쪽 끝까지 0.2mm만 남는 표인데 업태·종목이 두 줄이 되며 '글자처럼 취급' 표가 통째로 다음 쪽으로 넘어가
    제목만 남음(서식 2·16도 남는 공간 0.6mm 이하). 어림 오차를 줄이려 채우기 전 같은 표와 비교해 늘어난 만큼만 셈."""
    old_tbls, new_tbls = _spans(before, "tbl"), _spans(after, "tbl")
    if len(old_tbls) != len(new_tbls):
        return after
    for (os_, oe), (ns, ne) in reversed(list(zip(old_tbls, new_tbls))):
        old, new = before[os_:oe], after[ns:ne]
        if old == new or re.search(r"<(?:[\w.-]+:)?tbl\b", new[4:]) or 'pageBreak="TABLE"' in new[:new.find(">")]:
            continue  # 쪽에서 나뉘게 한 표(연혁이 긴 표)는 줄이지 않음
        r_old, r_new = _row_info(old, chars), _row_info(new, chars)
        if r_old is None or r_new is None or len(r_old) != len(r_new):
            continue
        grow = [max(0, n - h) - max(0, no - ho) for (ho, no), (h, n) in zip(r_old, r_new)]
        extra = sum(grow)  # 늘어난 줄 − 줄어든 줄(빈칸이 값으로 바뀌며 짧아진 줄)
        slack = _page_slack(before, oe)  # 원본에서 그 쪽에 남던 높이 — 그만큼은 늘어나도 쪽이 안 넘어감(0.5mm 남김)
        if slack is not None:
            extra -= max(0, slack - 150)
        if extra <= 0:
            continue
        extra += 300  # 글자 너비는 어림이라 1mm 더 줄여 둠
        # 여유 = 칸 높이 − 글 높이 − 0.5mm 남김(어림 오차) — 여유가 큰 줄부터 필요한 만큼 줄임
        rows = _spans(new, "tr")
        # 1cm 넘게 비는 줄만(11/05 국민안전체험관 서식 4: 면허 칸이 길어 주소·전화 같은 보통 줄까지 빠듯하게 줄였음)
        free = sorted(((h - n - 500, i) for i, (h, n) in enumerate(r_new) if grow[i] <= 0 and h - n >= 2835), reverse=True)
        cuts: dict[int, int] = {}
        for room, i in free:
            if extra <= 0 or room <= 0:
                break
            if _ROWSPAN.search(new[rows[i][0]:rows[i][1]]):
                continue
            cuts[i] = min(room, extra)
            extra -= cuts[i]
        if not cuts:
            rep.filled.append("⚠ 채운 글로 표가 길어졌는데 줄일 여유 칸이 없음 — 제목과 표가 다른 쪽이면 확인")
            continue
        for i in sorted(cuts, reverse=True):
            ts, te = rows[i]
            tr = re.sub(r'(cellSz\b[^>]*height=")(\d+)"', lambda m: f'{m.group(1)}{int(m.group(2)) - cuts[i]}"', new[ts:te])
            new = new[:ts] + tr + new[te:]
        total = sum(cuts.values())
        new = re.sub(r'(<(?:[\w.-]+:)?sz\b[^>]*\bheight=")(\d+)"', lambda m: f'{m.group(1)}{max(0, int(m.group(2)) - total)}"', new, count=1)
        after = after[:ns] + new + after[ne:]
        names = ", ".join(f"'{_sq(_text(new[slice(*_spans(new, 'tr')[i])]))[:10]}'" for i in sorted(cuts))
        rep.filled.append(f"채운 글로 표가 길어져 쪽을 넘지 않게 {names} 줄을 {total / 283.46:.1f}mm 줄임")
        if extra > 300:
            rep.filled.append(f"⚠ 줄일 여유가 모자라 표가 쪽을 넘을 수 있음({(extra - 300) / 283.46:.1f}mm) — 제목과 표가 다른 쪽이면 확인")
    return after


def _form_chunks(xml: str) -> list[list[tuple[int, int]]]:
    """바깥 문단을 새 쪽('pageBreak=1')마다 나눈 덩어리."""
    from .forms_cut import _top_paragraphs
    chunks: list[list[tuple[int, int]]] = [[]]
    for p in _top_paragraphs(xml):
        if re.match(r'<(?:[\w.-]+:)?p\b[^>]*\bpageBreak="1"', xml[p.start:p.end]) and chunks[-1]:
            chunks.append([])
        chunks[-1].append((p.start, p.end))
    return chunks


def _table_lines(tbl: str, chars: "_Chars") -> list[int] | None:
    """표 줄마다 높이 — 적힌 높이와 글 높이 중 큰 쪽. 모르면 None."""
    rows = _row_info(tbl, chars)
    return None if rows is None else [max(h, n) for h, n in rows]


def _absorb_growth(before: str, after: str, chars: "_Chars", rep: FillReport) -> str:
    """값을 넣어 서식이 길어진 만큼 그 서식의 빈 문단을 뺌(12/23 사용자 고정 규칙 — 표지 용역명이 두 줄이 되며 아래 '제안업체명'이
    다음 쪽으로). 쪽 가늠 도구 없이 채우기 전·후 높이 차이만 봄 — 줄이 안 늘었으면 그대로. 글자는 줄이지 않음."""
    from .forms_cut import _blank_para
    from .pagefit import _FIXED_OBJ
    width = _line_width(before, 0, [])
    old, new = _form_chunks(before), _form_chunks(after)
    if not width or len(old) != len(new):
        return after
    drop: list[tuple[int, int]] = []
    for before_form, form in zip(old, new):
        segs = [after[a:b] for a, b in form]
        if any(_FIXED_OBJ.search(x) for x in segs):
            continue

        def measure(xml: str, spans: list[tuple[int, int]]) -> tuple[int, int, list]:
            text, lines, tables = 0, 0, []
            for a, b in spans:
                seg = xml[a:b]
                tbls = _spans(seg, "tbl")
                if tbls:
                    tables += [seg[x:y] for x, y in tbls]
                else:
                    need, n, _one = _para_need(seg, width, chars)
                    text, lines = text + need, lines + n
            return text, lines, tables

        t0, n0, tb0 = measure(before, before_form)
        t1, n1, tb1 = measure(after, form)
        grown = max(0, t1 - t0) if n1 > n0 else 0  # 글자만 커진 차이는 무시 — 줄 수가 늘었을 때만
        if len(tb0) == len(tb1):
            for x, y in zip(tb0, tb1):
                head = y[:y.find(">")]
                if x == y or 'pageBreak="TABLE"' in head or len(_spans(x, "tr")) != len(_spans(y, "tr")):
                    continue  # 연혁·실적처럼 줄을 늘린 표, 쪽에서 나뉘게 한 표는 빼고
                r0, r1 = _table_lines(x, chars), _table_lines(y, chars)
                if r0 and r1:
                    grown += max(0, sum(r1) - sum(r0))
        if grown < 500:
            continue
        blank = [_blank_para(x) and not re.match(r'<(?:[\w.-]+:)?p\b[^>]*\bpageBreak="1"', x) for x in segs]
        was = {_text(before[a:b]) for a, b in before_form}
        first = next((i for i, x in enumerate(segs) if _text(x) not in was), 0)
        runs, i = [], 0
        while i < len(segs):
            j = i
            while j < len(segs) and blank[j]:
                j += 1
            if j - i >= 2:
                runs.append(list(range(i + 1, j)))  # 묶음마다 하나는 남김
            i = j + 1
        runs.sort(key=lambda r: (r[0] < first, -len(r)))  # 늘어난 곳 아래, 긴 묶음부터
        need = grown
        for run in runs:
            for k in reversed(run):
                high = _para_need(segs[k], width, chars)[0]
                if need < max(500, high // 2):  # 반 줄이 안 되게 남으면 더 안 뺌(한 줄 더 빼 위로 당겨지지 않게)
                    break
                drop.append(form[k])
                need -= high
        taken = len([1 for x in drop if form[0][0] <= x[0] <= form[-1][0]])
        if taken:
            rep.filled.append(f"값을 넣어 늘어난 만큼 빈 줄 {taken}개 뺌")
        if need >= 2000:  # 한 줄(약 7mm) 넘게 남으면 알림
            rep.filled.append(f"⚠ 값을 넣어 {need / 283.46:.1f}mm 늘었는데 뺄 빈 줄이 모자람 — 쪽 넘어감 확인")
    for a, b in sorted(drop, reverse=True):
        after = after[:a] + after[b:]
    return after


_NO_SLOT = re.compile(r"\s*(?:(?:공\s*고\s*)?제\s*(?:\d{4}\s*)?(?:[-–]\s*)?|20\d{2}\s*[-–]\s*)호\s*")  # 서식에 미리 적힌 '제 2026 - 호'·'공고 제   호'(11/06 청주)


# 기관 이름이 앞에 붙고 번호·'호'가 빈 자리표시 '평창군 공고 제2026-'(11/18 봉평) — 글은 그대로 두고 '-' 뒤에 번호만
_REF_TEXT = re.compile(r"(?:[가-힣]{2,12}공고)?제\d{4}[-–]호?")  # 기관 이름 없는 '제2026-   호'도(11/18 '입찰(제안) 공고' 칸)
_REF_SLOT = re.compile(r"(제\s*\d{4}\s*[-–])\s*(호?)(?=\s*</(?:[\w.-]+:)?t>)")


def agency_notice_no(texts: dict[str, str]) -> tuple[str, str] | None:
    """공고문의 기관 공고번호('장성군 공고 제2026 - 1129 호') → ('2026', '1129'). 이름에 '공고'가 든 문서 먼저."""
    for name in sorted(texts, key=lambda n: "공고" not in n):
        m = re.search(r"공\s*고\s*제\s*(\d{4})\s*[-–]\s*(\d{1,6})\s*호", texts[name] or "")
        if m:
            return m.group(1), m.group(2)
    # 나라장터 참조번호는 '공고 제'를 안 적기도 함 — '화성시 공원녹지사업소 2026-214호'(12/04 사용자 제보: 접수번호 칸 '제2026-   호'가 비었음).
    # 앞뒤 글은 상관없이 '-' 앞 연도(4자리)·뒤 번호(12/04 사용자 — '-'는 늘 들어가니 그 앞뒤 숫자로)
    m = re.search(r"(?<!\d)(20\d{2})\s*[-–]\s*(\d{1,6})(?!\d)", texts.get("참조번호") or "")
    if m:
        return m.group(1), m.group(2)
    return None


# ── 입찰보증금 지급 확약서(11/05 사용자 요청) ─────────────────────────
# 입찰 금액 = 제안요청서의 기초금액(없으면 사업비·사업예산 — 공고문), 보증금 = 그 금액 × BOND_RATE, '금 20,000,000원(금 이천만원)'
BOND_RATE = 0.05  # 기초금액 × 0.05(11/11 사용자 요청 — 4억이면 2천만원; 11/05의 × 1.05를 대체)
_BASIS = re.compile(r"(?:" + "|".join(r"\s*".join(w) for w in ("기초금액", "사업비", "용역비", "용역금액", "사업예산", "사업금액", "소요예산", "배정예산", "용역예산")) + r")(?:\([^)]{0,12}\))?[^\d\n]{0,60}?([\d]{1,3}(?:,\d{3}){2,})\s*원")


def basis_amount(texts: dict[str, str]) -> tuple[int, str] | None:
    """(기초금액, 읽은 문서). 제안요청서 먼저, 그다음 공고문·나머지."""
    order = sorted(texts, key=lambda n: (0 if "제안요청" in n else 1 if "공고" in n else 2))
    for name in order:
        t = re.sub(r"\s+", " ", texts[name] or "")
        m = _BASIS.search(t)
        if m:
            return int(m.group(1).replace(",", "")), name
    return None


_KD = "영일이삼사오육칠팔구"


def kor_money(n: int) -> str:
    """400000000 → '사억', 1500000 → '백오십만', 20000000 → '이천만'."""
    if n <= 0:
        return "영"
    out = []
    for gi, unit in enumerate(["", "만", "억", "조", "경"]):
        g = (n // 10 ** (4 * gi)) % 10000
        if not g:
            continue
        part = ""
        for d, u in ((g // 1000, "천"), (g // 100 % 10, "백"), (g // 10 % 10, "십"), (g % 10, "")):
            if d:
                part += ("" if d == 1 and u else _KD[d]) + u
        out.append(part + unit)
    return "".join(reversed(out))


def _won_text(n: int) -> str:
    return f"{n:,}원(금 {kor_money(n)}원)"


_BOND_AMOUNT = r"입\s*찰\s*보\s*증\s*금\s*액"
_BID_AMOUNT = r"입\s*찰\s*금\s*액"
_BID_NAME = r"입\s*찰\s*건\s*명"
_BID_PRICE = r"입\s*찰\s*가\s*격"
# '• 보    증    액:        원'(12/22 고려대 세종 입찰참가 신청서) — 줄 머리(글머리 기호)에서만: '하자 보증액' 등 다른 보증은 안 건드림
_BOND_SHORT = re.compile(r"^(\s*[^\w\s]{0,3}\s*(?:입\s*찰\s*)?보\s*증\s*액\s*[:：]?)\s+(원)(?!\s*\(\s*금)")


_P_END = re.compile(r"</(?:[\w.-]+:)?p>")
_NOTICE_NO_LABEL = r"(?:입\s*찰\s*)?(?:\(\s*제\s*안\s*\)\s*|제\s*안\s*)?공\s*고\s*(?:\(\s*지\s*명\s*\)\s*)?번\s*호"


def _rest_of_para(xml: str, pos: int) -> str:
    """pos 뒤로 그 문단 끝까지의 글(값이 이미 뒤 run에 있는지 보려고)."""
    m = _P_END.search(xml, pos)
    return _sq(_text(xml[pos:m.start() if m else len(xml)]))


_P_START = re.compile(r"<(?:[\w.-]+:)?p\b[^>]*>")


def _para_before(xml: str, pos: int) -> str:
    """그 문단 시작부터 pos 앞까지의 글 — 이름표가 앞 run에 따로 있을 때('입찰보증금' | ' : 금   원 (￦   )')."""
    lo = max(0, pos - 6000)
    starts = list(_P_START.finditer(xml, lo, pos))
    return _sq(_text(xml[starts[-1].end() if starts else lo:pos]))


def _fill_notice_no_para(xml: str, number: str, rep: FillReport, agency: tuple[str, str] | None = None) -> str:
    """표 밖·칸 안 문단 '○ 공 고 번 호 :'(뒤가 비었을 때) — 나라장터 공고번호(11/06 제보: 청주 입찰보증금 지급각서).
    쌍점 뒤에 '입찰공고 제2026-   호'처럼 자리표시가 미리 적혀 있으면(12/07 수원 입찰보증금 지급각서) 표 칸 규칙(11/18)과 같게:
    기관 공고번호(나라장터 참조번호)가 있고 연도가 같으면 서식 글은 그대로 두고 '-' 뒤에 번호만, 없으면 자리표시를 나라장터 번호로."""
    if not number and not agency:
        return xml
    done = []
    slot = re.compile(rf"({_NOTICE_NO_LABEL}\s*[:：]\s*)((?:[가-힣]{{2,12}}\s*공\s*고\s*)?제\s*(\d{{4}})\s*[-–])(\s*)(호?)(\s*)$")

    guide = re.compile(rf"({_NOTICE_NO_LABEL}\s*[:：])\s*[(（<\[][^:：]{{0,40}}?(?:기\s*입|기\s*재|입\s*력)(?:\s*(?:요망|바람|할\s*것|하세요))?\s*[)）>\]]\s*$")

    def fill_t(m):
        body = m.group(2)
        if re.search(rf"{_NOTICE_NO_LABEL}\s*[:：]\s*$", body) and not _rest_of_para(xml, m.end()):
            if number:
                body = re.sub(rf"({_NOTICE_NO_LABEL}\s*[:：])\s*$", lambda mm: f"{mm.group(1)} {_mark(number)}", body, count=1)
                done.append(number)
        elif number and (gm := guide.search(body)) and not _rest_of_para(xml, m.end()):
            # '입찰공고번호 : (나라장터(G2B) 입찰공고번호 기입)'(12/22 접수증) — 작성 안내는 지우고 번호(표 칸 11/25 규칙과 같게)
            body = body[:gm.end(1)] + " " + _mark(number)
            done.append(number)
        elif (sm := slot.search(body)) and not _rest_of_para(xml, m.end()):
            if agency and agency[0] == sm.group(3):
                body = body[:sm.end(2)] + _mark(agency[1]) + " " + (sm.group(5) or "호") + sm.group(6)
                done.append(f"제{agency[0]}-{agency[1]}호(서식 글 그대로)")
            elif number:
                body = body[:sm.end(1)] + _mark(number) + sm.group(6)
                done.append(number)
        return m.group(1) + body + m.group(3)
    new = _edit_t(xml, fill_t)
    if done:
        new = re.sub(r"(<(?:[\w.-]+:)?p\b[^>]*>(?:(?!</(?:[\w.-]+:)?p>).)*?\ue000(?:(?!</(?:[\w.-]+:)?p>).)*?)"
                     r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", r"\1", new, flags=re.S)
        rep.filled.append(f"공고번호(문단) → {done[0]}")
    return new


def _title_before(title: str, word: str) -> str:
    """'『      용역』'처럼 빈칸 뒤에 '용역'·'사업'이 적힌 자리에 넣을 공고명 — 끝말이 같으면 뗌('… 조성 용역 용역' 방지)."""
    return re.sub(rf"\s*{word}\s*$", "", title.strip())


# 여는 괄호 뒤 긴 빈칸 + (닫는 괄호 안이나 바로 뒤의) '용역'·'사업' — '사업자'·'사업수행'은 아님
_TITLE_BLANK = re.compile(r"(?<=[『「｢“])[ \u3000]{5,}(?=[』」｣”]?\s*(?:용\s*역|사업(?!자|수행)))")


# '건 명' 하나만 적힌 칸·줄 = 공고명(12/23 사용자 — 가격제안서 '건 명 | __'). LABELS에 넣지 않음: 낱말 포함으로 '사건명·조건명·계약건명'까지
# 걸리고, 실적증명서·실적표의 '건명'은 과거 사업 이름이라 비워야 함(쓰는 곳마다 확인)
_CASE_NAME = r"(?:공고(?:\(건\))?)?건명"


def _certificate_line(inside: bool, sq: str) -> bool:
    """문단 글(빈칸 뺌)을 차례로 넣어 '실적증명서' 서식 안인지 따라감 — 다음 서식 머리에서 끝남."""
    if re.match(r"[\[【<〔]?(?:서식|양식|별지|붙임)", sq):
        inside = False
    return inside or re.fullmatch(r".{0,20}실적.{0,6}증명(?:서|원)(?:\(.*\))?", sq) is not None


def _in_certificate(xml: str, pos: int) -> bool:
    inside = False
    for m in _LEAF_P.finditer(xml):
        if m.start() >= pos:
            break
        inside = _certificate_line(inside, _sq(_text(m.group(0))))
    return inside


def _fill_quoted_title(xml: str, title: str, rep: FillReport) -> str:
    """본문·표지의 '『      용역』'·'｢      ｣ 용역' 빈칸 = 공고명(12/23 사용자 — 서약서·이행각서·보안각서·동의서).
    실적증명서의 그 자리는 과거 실적 이름이라 비움."""
    if not title:
        return xml
    edits, certificate = [], False
    for m in _LEAF_P.finditer(xml):
        seg = m.group(0)
        certificate = _certificate_line(certificate, _sq(_text(seg)))
        if certificate:
            continue

        def put(mm):
            after = re.match(r"([』」｣”]?)\s*(용\s*역|사업)", mm.string[mm.end():])
            word = r"용\s*역" if after.group(2).startswith("용") else "사업"
            return _mark(_title_before(title, word)) + ("" if after.group(1) else " ")
        new = _sub_t(seg, _TITLE_BLANK.pattern, put)
        if new != seg:
            new = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", new, flags=re.S)
            edits.append((m.start(), m.end(), new))
    for a, b, new in reversed(edits):
        xml = xml[:a] + new + xml[b:]
    if edits:
        rep.filled.append(f"괄호 안 사업명 빈칸 {len(edits)}곳 → {title[:40]}")
    return xml


def _plain_title(xml: str, title: str) -> str:
    """서식에 이미 적힌 '입 찰 건 명 :' 뒤 공고 이름(굵게 등) — 그 글 조각을 값 표시로 감싸 기본 모양(11pt, 꾸밈 없음)으로(11/06 청주 각서)."""
    if not title:
        return xml
    want = _sq(title)
    out, pos = [], 0
    for m in re.finditer(r"(<(?:[\w.-]+:)?t\b[^>]*>)([^<]*)(</(?:[\w.-]+:)?t>)", xml):
        if _sq(m.group(2)) != want or _VS in m.group(2):
            continue
        before = _para_before(xml, m.start())
        if not re.search(r"입찰건명[:：]?$", before):
            continue
        out.append(xml[pos:m.start()] + m.group(1) + _mark(html.unescape(m.group(2))) + m.group(3))
        pos = m.end()
    return "".join(out) + xml[pos:] if out else xml


def _next_line_is_bond(xml: str, pos: int) -> bool:
    """pos가 든 문단 다음의 첫 글 있는 문단이 '□ 입찰보증금…' 줄인가."""
    end = re.search(r"</(?:[\w.-]+:)?p>", xml[pos:])
    if not end:
        return False
    rest = xml[pos + end.end():pos + end.end() + 20000]
    for p in re.finditer(r"<(?:[\w.-]+:)?p\b[^>]*>.*?</(?:[\w.-]+:)?p>", rest, re.S):
        t = _sq(_text(p.group(0)))
        if t:
            return re.match(r"\W{0,3}입찰보증금", t) is not None
    return False


def _fill_bond(xml: str, basis: int | None, rep: FillReport, title: str = "") -> str:
    """'입 찰 금 액 : 금     원(금     원)'·'입찰 보증금 : 금     원(금     원)' — 보증금 확약서·각서에서만(가격제안서의 입찰금액은 지일이 정함).
    '입찰금액 :      원 * 부가세 포함'·'입찰보증금액 :      원'(금액 칸만 빈 모양)엔 숫자만, 비어 있는 '입찰건명 :'엔 공고 이름(11/05 창업진흥원 서식 7 —
    PDF를 OCR로 다시 만든 서식은 쌍점이 빠지고 빈칸이 한 칸뿐이라 쌍점 없이도 봄)."""
    flat = _sq(_text(xml))
    if not basis or "보증금" not in flat or not re.search(r"확약|각서|지급", flat):
        return xml
    # 보증금율은 서식에 적힌 값('100분의 N'·'보증금율 : 2.5%이상')을 먼저, 없으면 BOND_RATE(11/18 봉평 입찰참가 신청서 — 2.5%)
    pm = (re.search(r"100분의(\d{1,2}(?:\.\d+)?)", flat) or re.search(r"보증금[율률][:：]?(\d{1,2}(?:\.\d+)?)%", flat)
          or re.search(r"입찰금액의(\d{1,2}(?:\.\d+)?)%", flat))  # '일금   원정(입찰금액의 5%)'(11/25 무안 입찰보증금 지급각서)
    pct = float(pm.group(1)) if pm else BOND_RATE * 100
    pct_txt = f"{pct:g}"
    bond = int(round(basis * pct / 100))
    blank = r"(금)\s+(원\s*\(\s*금)\s+(원\s*\))"
    # '금        원 (￦        )'(11/06 청주 입찰보증금 지급각서)·'금      원정(￦      )'(11/13 운리단길 입찰참가신청서)
    won_sign = r"금\s+원(정?)\s*\(\s*[￦₩]\s*\)"
    # '일금          원정(입찰금액의 5%)'(11/25 무안 입찰보증금 지급각서 — '일금' 뒤 빈칸, (￦ ) 자리 없음)
    il_geum = r"일금\s+원(정?)(?!\s*\(\s*[￦₩])"
    done = []
    # 이름표만 든 표 칸('입 찰 건 명 :' | 값 칸)엔 끼워 넣지 않음 — 오른쪽 값 칸이 따로 채워져 공고 이름이 두 번 들어갔음(11/06 필암서원 서식 5)
    label_only = [(a, b) for a, b in _spans(xml, "tc") if re.fullmatch(rf"{_BID_NAME}[:：]?", _sq(_text(xml[a:b])))]

    def fill_t(m):
        body = m.group(2)
        for label, value in ((_BID_AMOUNT, basis), (r"(?:보\s*증\s*금(?:\s*액)?|(?<![가-힣])(?<![가-힣]\s)보\s*증\s*액)", bond)):  # '보증금액 : 금   원정(￦   )'(11/18 봉평)
            rx = re.compile(rf"({label}\s*[:：]\s*){blank}")
            if rx.search(body):
                body = rx.sub(lambda mm: f"{mm.group(1)}금 {_mark(_won_text(value))}", body, count=1)
                done.append(value)
            # 이름표가 앞 run에 따로 있으면('입찰보증금' | ' : 금   원 (￦   )') 이 조각은 쌍점부터
            lead = rf"({label}\s*[:：]\s*)" if re.search(label, body) else (
                r"^(\s*[:：]\s*)" if re.search(rf"{label}$", _para_before(xml, m.start())) else None)
            if value in done or lead is None:
                continue
            for pat, make in ((blank, lambda mm, v=value: f"{mm.group(1)}금 {_mark(_won_text(v))}"),
                              (won_sign, lambda mm, v=value: f"{mm.group(1)}금 {_mark(kor_money(v))} 원{mm.group(2)} (￦ {_mark(f'{v:,}')} )"),
                              (il_geum, lambda mm, v=value: f"{mm.group(1)}일금 {_mark(kor_money(v))} 원{mm.group(2)} (￦ {_mark(f'{v:,}')} )")):
                rx = re.compile(lead + pat)
                if rx.search(body):
                    body = rx.sub(make, body, count=1)
                    done.append(value)
                    break
        # 밑줄 빈칸 '입찰가격 : ______원'·'입찰보증금액 : ______원'(12/22 고려대 세종 확약서). '입찰가격'은 바로 다음 줄이 입찰보증금인 확약서에서만
        # — 가격제안서의 '입찰가격'은 지일이 정함
        um = re.match(r"(.*?)_{3,}(\s*원.*)$", body, re.S)
        if um:
            head = _para_before(xml, m.start()) + um.group(1)
            for label, value in ((_BID_PRICE, basis), (_BOND_AMOUNT, bond)):
                if not re.search(rf"{label}\s*[:：]?\s*$", head) or (label == _BID_PRICE and not _next_line_is_bond(xml, m.end())):
                    continue
                body = f"{um.group(1).rstrip()} {_mark(f'{value:,}')}{um.group(2).lstrip()}"
                done.append(value)
                break
        for label, value in ((_BID_AMOUNT, basis), (_BOND_AMOUNT, bond)):  # '입찰금액 :      원' — 숫자만
            rx = re.compile(rf"((?:^|[\s.])({label})\s*[:：]?)\s+(원)(?!\s*\(\s*금)")
            if value not in done and rx.search(body):
                body = rx.sub(lambda mm: f"{mm.group(1)} {_mark(f'{value:,}')} {mm.group(3)}", body, count=1)
                done.append(value)
        if bond not in done and "입찰보증" in flat and _BOND_SHORT.match(body) and not _para_before(xml, m.start()):
            body = _BOND_SHORT.sub(lambda mm: f"{mm.group(1)} {_mark(f'{bond:,}')} {mm.group(2)}", body, count=1)
            done.append(bond)
        # '○ 보증금율 :'(빈칸, 11/13 제천 입찰참가 신청서) — 서식에 적힌 '100분의 N'(없으면 5)을 'N%'로
        if "rate" not in done and re.search(r"보\s*증\s*금\s*율\s*[:：]\s*%?\s*$", body) and not _rest_of_para(xml, m.end()):
            body = re.sub(r"(보\s*증\s*금\s*율\s*[:：])\s*%?\s*$",
                          lambda mm: f"{mm.group(1)} {_mark(f'{pct_txt}%')}", body, count=1)  # 율만 '5%'(11/13 사용자 요청 — 원본에 없는 금액은 안 붙임)
            done.append("rate")
        in_label_cell = any(a <= m.start() < b for a, b in label_only)
        if title and not in_label_cell and re.search(rf"{_BID_NAME}\s*[:：]?\s*$", body) \
                and not _rest_of_para(xml, m.end()):  # 비어 있는 '입찰건명 :' — 뒤 run에 이미 이름이 있으면 안 넣음(11/06 청주 각서 중복)
            body = re.sub(rf"({_BID_NAME})\s*([:：]?)\s*$",
                          lambda mm: f"{mm.group(1)} {mm.group(2) or ':'} {_mark(title)}", body, count=1)
            done.append(0)
        return m.group(1) + body + m.group(3)
    new = _edit_t(xml, fill_t)
    if done:  # 값을 넣은 문단은 줄 배치를 다시 계산하게
        new = re.sub(r"(<(?:[\w.-]+:)?p\b[^>]*>(?:(?!</(?:[\w.-]+:)?p>).)*?\ue000(?:(?!</(?:[\w.-]+:)?p>).)*?)"
                     r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", r"\1", new, flags=re.S)
        if basis in done or bond in done:
            rep.filled.append(f"입찰 금액 → {basis:,}원(기초금액) · 입찰 보증금 → {bond:,}원(기초금액 × {pct_txt}%)")
        if 0 in done:
            rep.filled.append(f"입찰건명 → {title}")
        if "rate" in done:
            rep.filled.append(f"보증금율 → {pct_txt}%")
    return new


def _deduction_edits(cells: list[Cell], rep: FillReport, tally: dict | None = None) -> list[tuple[Cell, list[str], bool]]:
    """감점 칸 = 늘 0(11/13 사용자 결정: 사업수행능력 평가에서 지일은 감점 사유(임금체불·고용개선조치 미이행 등)가 없음).
    머리 칸이 '감점'(·'감점점수'·'감점(점)')인 열의 빈 칸마다 '0' — 합계·계 줄은 뺌."""
    plain = lambda t: re.sub(r"\([^)]*\)", "", _sq(t))
    head = next((c for c in cells if plain(c.text) in ("감점", "감점점수", "감점액")), None)
    if head is None:
        return []
    col = head.col
    out = []
    for c in cells:
        if c.row < head.row + head.rowspan or not (c.col <= col < c.col + c.colspan) or not c.blank:
            continue
        label = next((o for o in cells if o.col == 0 and o.row <= c.row < o.row + o.rowspan), None)
        if label is not None and re.fullmatch(r"(?:합|소|총)?계|총점", _sq(label.text)):
            continue
        out.append((c, ["0"], False))
    if out:
        rep.filled.append(f"감점 칸 {len(out)}곳 → 0 (감점 사유 없음)")
        # 감점이 없으면 그 항목은 배점 만점 — 따로 놓인 합계 표에 더함(11/13 사용자 지적: 14.25가 아니라 14.25 + 5.0 = 19.25)
        pts_head = next((c for c in cells if plain(c.text) in ("배점", "총배점")), None)
        if tally is not None and pts_head is not None:
            rows = {e[0].row for e in out}
            seen, pts = set(), 0.0
            for c in cells:
                if c.start in seen or not (c.col <= pts_head.col < c.col + c.colspan):
                    continue
                if any(c.row <= r < c.row + c.rowspan for r in rows):  # 세로로 합친 '5.0' 칸은 한 번만
                    m = re.fullmatch(r"([\d.]+)\s*점?", _sq(c.text))
                    if m:
                        seen.add(c.start)
                        pts += float(m.group(1))
            if pts:
                tally["sum"] += pts
                tally["n"] += 1
                tally["extra"] = tally.get("extra", 0.0) + pts
    return out


def _total_edits(cells: list[Cell], tally: dict, rep: FillReport) -> list[tuple[Cell, list[str], bool]]:
    """자기평가표 아래 따로 놓인 합계 표('합 계 | 20 점 | __' — 11/13 사용자 요청: 국립아시아문화전당 서식 14호)에 합계 점수.
    같은 서식에서 넣은 점수(자기평점 줄·감점 0)를 더한 값 — 비운 줄은 빼고 더함(11/16 사용자 요청: 합산 점수는 늘 기입). 옆 배점 칸이 'N 점'이면 같은 모양으로."""
    from .selfscore import fmt

    if not tally.get("n") or tally.get("sum") is None or not (tally.get("got") or tally.get("extra")):
        return []  # 넣은 점수가 하나도 없으면 합계 '0'을 쓰지 않음(12/22 사용자)
    rows: dict[int, list[Cell]] = {}
    for c in cells:
        rows.setdefault(c.row, []).append(c)
    for r in sorted(rows):
        line = sorted(rows[r], key=lambda c: c.col)
        if not line or not re.fullmatch(r"(?:합|총)계|총점|계", _sq(line[0].text)):
            continue
        blank = next((c for c in line[1:] if c.blank), None)
        if blank is None and len(line) > 1 and re.fullmatch(r"\s*0(?:\.0+)?\s*점?\s*", line[-1].text or ""):
            blank = line[-1]  # 원본부터 합계 칸에 '0'(11/18 사용자 제보)
        if blank is None:
            continue
        unit = " 점" if any(re.fullmatch(r"[\d.]+점", _sq(c.text)) for c in line[1:]) else ""
        value = round(tally["sum"], 2)
        rep.filled.append(f"합계 → {fmt(value)}점 (감점 없는 항목 배점 {fmt(tally.get('extra', 0.0))}점 포함)")
        return [(blank, [fmt(value) + unit], False)]
    return []


def _one_dec(v: float) -> str:
    """배점 칸 모양대로 소수 한 자리('2.0')."""
    t = f"{round(v, 2):g}"
    return t if "." in t else t + ".0"


def _paren_slot_edits(cells: list[Cell], vault, rep: FillReport) -> list[tuple[Cell, None, str]]:
    """평가표 '내용' 칸의 '(     ) 등급' = 신용평가등급(신용 줄), '(     ) 명' = 화면에서 고른 기술인력 수(인력 줄)
    (12/22 사용자). '( ) 건'(실적)은 담당자 직접."""
    if not any(re.search(r"배점|평가", _sq(c.text)) for c in cells):
        return []
    grade = str(vault.info.get("신용평가등급") or "").strip()
    count = len(getattr(vault, "staff", None) or []) if getattr(vault, "staff_pick_from_screen", False) else 0
    out = []
    for c in cells:
        m = re.fullmatch(r"\s*[(（]\s*[)）]\s*(등\s*급|명)\s*", c.text)
        if not m:
            continue
        line = _sq("".join(o.text for o in cells if o.row <= c.row < o.row + o.rowspan))
        if m.group(1) == "명":
            value = str(count) if count and re.search(r"인력|인원|기술자", line) else ""
        else:
            value = grade if "신용" in line else ""
        if value:
            out.append((c, None, value))
    return out


def _staff_count_edits(cells: list[Cell], vault, rep: FillReport) -> list[tuple[Cell, list[str], bool]]:
    """기술자 보유현황 표 '계' 열 — 등급별 인원(화면에서 고른 사람, 안 골랐으면 인력목록 재직자), '계' 줄 = 합(11/23 사용자 요청).
    분야별 칸(정보통신·소프트웨어 …)은 인력 자료에 분야가 없어 비움. 기술사 줄이 없으면 기술사는 특급에 셈."""
    from .selfscore import headcount_table, staff_count_table, staff_status

    found = staff_count_table(cells)
    heads = None if found else headcount_table(cells)
    if (found is None and heads is None) or not (getattr(vault, "staff", None) or getattr(vault, "staff_pick_from_screen", False)):
        return []
    grades = [g for g in found[1] if g != "계"] if found else list(heads[0])
    count = {g: 0 for g in grades}
    for p in staff_status(None, vault, date.today()):
        if not p["counted"]:
            continue
        g = p["등급"] if p["등급"] in count else ("특급" if p["등급"] == "기술사" and "특급" in count else None)
        if g:
            count[g] += 1
    total = sum(count.values())
    out = []
    if heads:  # '평가배점×인원 | 총합(전체인원)' 표 — 'N명'(12/30)
        cells_by_grade, total_cell = heads
        out = [(cell, [f"{count[g]}명"], False) for g, cell in cells_by_grade.items()]
        if total_cell is not None:
            out.append((total_cell, [f"{total}명"], False))
        title = "기술인력 인원"
    else:
        col, rows = found
        by_pos = {(c.row, c.col): c for c in cells}
        for g, r in rows.items():
            cell = by_pos.get((r, col))
            if cell is not None and cell.blank:
                out.append((cell, [str(total if g == "계" else count[g])], False))
        title = "기술자 보유현황 계"
    if out:
        rep.filled.append(f"{title} → " + " · ".join(f"{g} {n}명" for g, n in count.items()) + f" (계 {total}명{'' if heads else ', 분야별 칸은 직접'})")
    return out


def _self_score_edits(cells: list[Cell], ctx, rep: FillReport, tally: dict | None = None) -> list[tuple[Cell, list[str], bool]]:
    """자기평가 심사표('자기평점'·'평점' 칸)에 점수 — 제안요청서 배점표·계산 조건대로, 서식 배점 기준과 다르면 서식 기준,
    계산식끼리 다르면 유리한 쪽(11/05 사용자 결정, `selfscore.score_form`). '계' = 모든 줄 점수가 있을 때만 합계."""
    from .selfscore import fmt, read_form, score_form

    rows = read_form(cells)
    if not rows:
        return []
    out = []
    scored = score_form(rows, ctx.criteria, ctx.vault, ctx.ref)
    for row, item in scored:
        name = _sq(row.label)[:16]
        rep.self_rows.append([row.label, fmt(row.points), fmt(item.score), item.basis, "\n".join(item.notes)])
        if tally is not None:  # 따로 놓인 합계 표에 쓸 합(11/13)
            tally["n"] += 1
            tally["sum"] += item.score or 0
            tally["got"] = tally.get("got", 0) + (item.score is not None)
            tally["missing"] = tally["missing"] or item.score is None
        if item.score is None:
            rep.filled.append(f"자기평점 '{name}' 비움 — " + "; ".join(item.notes[:2]))
            continue
        none_cells = row.none_cells if item.kind == "sanction" else []
        # 기술인력 등급 줄이 있으면 합계는 상한 줄 칸(row.cell) — 등급 줄 배점과 같은 값이어도 그 줄로 안 감(11/16)
        cell = row.by_points.get(item.score, row.cell) if row.by_points and not row.grade_cells else row.cell  # 구간 줄마다 평점 칸이면 맞는 줄에
        if not any(cell is nc for nc, _p in none_cells):
            out.append((cell, [fmt(item.score)], False))
        # 상한점수 줄 평점 칸에도 항목 점수(11/16 사용자 요청: 경영상태 '2.85점' 줄엔 들어가고 '상 한 점 수 | 3점' 칸은 빔)
        if row.cap_cell is not None and row.cap_cell is not cell:
            out.append((row.cap_cell, [fmt(item.score)], False))
        if item.kind == "credit" and item.score in row.col_cells:  # 가로형 표 — 맞는 등급 열 아래 '점수' 칸에도(11/18)
            out.append((row.col_cells[item.score], [fmt(item.score)], False))
        for zc in row.zero_cells:  # 가로형 감점 표 '점수' 칸 — 감점 사유 없음 → 0(11/13 '감점 칸은 늘 0')
            out.append((zc, ["0"], False))
        for nc, pts in none_cells:  # 신인도 '없음' 줄마다 그 줄 배점(11/16 사용자 요청) — 상한점수 줄엔 위대로 합(상한까지)
            out.append((nc, [_one_dec(pts)], False))
        rep.filled.append(f"자기평점 '{name}' → {fmt(item.score)}점 ({item.basis})")
        # 경영상태 줄 '(해당등급 표기)' 칸 = 신용평가등급(11/18 사용자 요청: 봉평 서식 20 정량적 평가 요약서 — 'BB+')
        grade = str(ctx.vault.info.get("신용평가등급") or "").strip()
        if item.kind == "credit" and grade:
            for c in cells:
                if c.row == row.cell.row and re.fullmatch(r"\(?해당(?:신용)?등급(?:표기|기재)\)?", _sq(c.text)):
                    out.append((c, [grade], False))
                    rep.filled.append(f"'{name}' 등급 표기 칸 → {grade}")
            # 점수를 넣은 줄의 '비고' 칸에도 등급(11/25 사용자 요청 — 경영상태 '4.5 | __' 줄 비고 = 'BB+')
            heads = [h for h in cells if _sq(h.text) == "비고" and h.row < cell.row]
            if heads:
                h = max(heads, key=lambda x: x.row)
                note = next((c for c in cells if c.row == cell.row and h.col <= c.col < h.col + h.colspan and c is not cell), None)
                if note is not None and note.blank and not any(note is e[0] for e in out):
                    out.append((note, [grade], False))
                    rep.filled.append(f"'{name}' 비고 → {grade}")
        # 기술인력 등급 줄마다 그 등급 점수 + 비고 '명 × 점 = 점'(11/13 사용자 요청: 부산 업사이클센터 '특급기술자 | 1.0점 | __ | 명 × 점 = 점')
        if row.grade_cells and row.crit is not None and item.kind == "staff":
            one = lambda v: (lambda t: t if "." in t else t + ".0")(f"{round(v, 2):g}")
            for gs, (sc, nc, *kc) in row.grade_cells.items():
                gs = (gs,) if isinstance(gs, str) else gs  # 한 줄에 등급 여럿('기술사 또는 특급기술자')이면 인원을 더함(11/16)
                per = row.crit.per_grade.get(gs[0])
                if per is None:
                    continue
                g = "·".join(gs)
                n = sum(item.counts.get(x, 0) for x in gs)
                v = n * per
                if sc is not None:
                    out.append((sc, [one(v)], False))
                if nc is not None:
                    out.append((nc, [f"{n}명 × {one(per)}점 = {one(v)}점"], False))
                if kc and kc[0] is not None:  # '인원' 칸 — 사람 수만(11/26)
                    out.append((kc[0], [str(n)], False))
                rep.filled.append(f"자기평점 '{name}' {g} {n}명 × {one(per)}점 = {one(v)}점")
    total = next((r for r in rows if r.total), None)
    done = [it for _, it in scored if it.score is not None]
    if done:
        # 합계 = 넣은 점수의 합(11/16 사용자 요청: 최하단 합산 점수도 계산해 기입 — 11/13 '비운 줄이 있으면 합계도 비움'을 대체).
        # 비운 줄(담당자 직접 채점)은 안 더함 — 읽어보기에 알림
        value = round(sum(it.score for it in done), 2)
        blank = [r.label for r, it in scored if it.score is None]
        if total is not None:
            out.append((total.cell, [fmt(value)], False))
            rep.filled.append(f"자기평점 계 → {fmt(value)}점" + (f" (비운 줄 {', '.join(_sq(b)[:12] for b in blank)} 빼고 — 직접 채점 뒤 고칠 것)" if blank else ""))
        rep.self_rows.append(["계", fmt(sum(r.points or 0 for r, _ in scored)), fmt(value), "서식 줄 합계", ""])
    return out


def fill_hwpx(src: Path, dst: Path, vault, tracks: list[dict] | None = None, title: str = "",
              notice_no: tuple[str, str] | None = None, g2b_no: str = "", self_scores=None,
              basis: int | None = None, sign_only: bool = False, face: str = "", ref_no: str = "") -> FillReport:
    """src 서식(HWPX)을 채워 dst에 저장. tracks: 실적집계표에 넣을 실적(후보 순서대로). title: 공고 이름(입찰명 칸).
    sign_only: 직접 기입 서식(재직증명서 등) — 표는 건드리지 않고 표 밖 서명 줄('업 체 명 :'·'주 소 :'·'대 표 자 : (인)')만(11/05).
    face: 채운 글의 한글 글꼴 이름(통합서식 첫 서식의 채운 글 글꼴 — 11/10). 돌려주는 rep.face = 이 서식에서 쓴 글꼴."""
    rep = FillReport(Path(dst).name)
    # 묶음은 그대로 두고 이번 서식에만 공고 이름·공고번호를 더함(11/04 사용자 요청 — 공고마다 자동)
    # 공고번호 = 공고문의 기관 공고번호('제2026-1129호'), 못 찾으면 나라장터 공고번호
    # 공고번호 = 나라장터 입찰공고번호('R26BK01806620-000', 11/04 사용자 정정 — 기관 공고번호를 넣었더니 오기입),
    # 나라장터 번호를 모를 때만 공고문의 기관 공고번호('제2026-1129호')
    no_text = g2b_no or (f"제{notice_no[0]}-{notice_no[1]}호" if notice_no else "")
    if title or no_text or ref_no:
        extra = {"_title": title, "_notice_no": no_text,
                 # 기관공고번호 칸 = 나라장터 참조번호 그대로('전시사업부-1363' — 11/23 사용자, '제Y-N호' 모양이 아니어도),
                 # 없으면 공고문의 기관 공고번호
                 "_agency_no": ref_no.strip() or (f"제{notice_no[0]}-{notice_no[1]}호" if notice_no else "")}
        # 묶음의 다른 값(지정 임원 agent·인력 staff 등)도 그대로 — 예전엔 info·docs·history만 옮겨, 공고 이름을 넘기는 실제 만들기에선
        # 위임장 대리인·재직증명서(11/25 해남)·기술자 보유현황 '계' 열(staff)이 늘 비었음(시험은 공고 이름 없이 불러 통과했음)
        vault = SimpleNamespace(**{**vars(vault), "info": {**vault.info, **extra}})
    zin = zipfile.ZipFile(src)
    out_entries = {}
    chars = _Chars(zin.read("Contents/header.xml").decode("utf-8"), face) if "Contents/header.xml" in zin.namelist() else None
    for name in zin.namelist():
        data = zin.read(name)
        if re.fullmatch(r"Contents/section\d+\.xml", name):
            xml, memos = _stash_memos(data.decode("utf-8"))
            orig_sec = xml
            xml, n_click = _drop_click_here(xml, title)
            xml = _fill_employment(xml, vault, rep)  # 재직증명서 = 지정 임원(그리다, 11/25) — 다른 칸 규칙보다 먼저
            if n_click:
                rep.filled.append(f"누름틀 안내 글(붉은 글씨) {n_click}곳을 지움 — 공고명 자리는 공고명, 나머지는 칸 규칙대로 채움")
            edits: list[tuple[Cell, list[str], bool]] = []
            valign: dict[int, str] = {}  # 칸 시작 위치 → 세로 정렬(TOP/BOTTOM) — ':' 이름표 옆 값 칸(11/13)
            para_override: dict[int, str] = {}  # 칸 시작 위치 → 쓸 문단 모양(번호 칸 가운데 정렬 맞춤)
            base_char: dict[int, str] = {}  # 칸 시작 위치 → 쓸 글자 모양(안내 글 칸은 이름표 칸 모양으로)
            track_marks: list[str] = []  # 실적을 넣은 칸의 글 — 그 표가 한 쪽보다 길면 쪽에서 나뉘게(11/12)
            hist_gap: set[int] = set()  # 이름표 아래 연혁 칸 — 위 정렬 + 칸 위·아래 여백(연혁마다 간격, 11/23)
            hist_at: set[int] = set()  # 연혁을 넣은 칸 시작 위치 — 왼쪽 정렬 + 날짜 뒤에 맞춘 내어쓰기(11/11)
            rep.one_line.clear()  # 칸 위치는 구역마다 다름
            rep.split.clear()
            rep.word_cells.clear()
            if tracks:  # 세로로 긴 빈 칸 한 줄인 실적표는 먼저 줄을 나눔
                # 쪽 테두리 표 안에 든 실적표도(11/18 봉평 서식 16 — 바깥 표만 봐서 큰 빈 줄을 안 나눴음)
                for i in range(len(_all_tables(xml))):
                    xml = _split_tall_rows(xml, _all_tables(xml)[i], len(tracks))
                for i in range(len(_all_tables(xml))):  # 사업기간·금액 열이 좁으면 가장 넓은 열에서 너비를 받아 옴(11/12)
                    xml = _widen_track_cols(xml, _all_tables(xml)[i], tracks, chars)
            hist_grown = False
            if vault.history and not sign_only:  # 연혁 표 빈 줄이 모자라면 늘림(11/23)
                xml, hist_grown = _expand_history_rows(xml, len(vault.history))
            before_fill = xml
            # 서식이 '해당 사항이 없을 경우 "해당 없음" 기재'라고 적었으면 빈 표 첫 칸에 '해당 없음'(11/04 사용자 요청 — 행정처분내용 등)
            # '해당사항이 없으면 "해당 없음" 표기'(11/12 당진 서식 10호 행정처분 확인서)도 같은 뜻
            # 앞 조건 없이 '“해당 없음”을 기재'·'‘해당없음’으로 표기'만 적힌 안내도(11/20 사용자 요청 — 문구에 '해당 없음 기재'가 있으면 위 표에)
            none_rule = _none_rule_text(_text(xml))
            # (11/27 사용자 지적 — 태백 서식 13 '경영상태 및 행정처분 내용': 행정처분 표 아래 안내 때문에 위 경영상태 표에도 '해당 없음')
            # 안내 문구가 붙은 표에만 — 그 표 칸 안, 또는 표 바로 뒤(다음 표 전) 글. 첫 표는 바로 앞 글도
            none_tables = _none_rule_tables(xml) if none_rule else set()
            sinindo = "신인도" in _sq(_text(xml))  # 신인도 서식 — '해당 없음'은 첫 열을 건너뜀(11/20)
            tally = {"sum": 0.0, "n": 0, "missing": False}  # 이 서식에서 넣은 자기평점 합(따로 놓인 합계 표용, 11/13)
            seen_party: set = set()  # 회사 정보 표 모양 — 같은 모양이 또 나오면 공동수급 구성원용 사본이라 비움(11/13)
            person_form = any(re.search(r"인력|직원|개인", w) for w in _PLEDGE_FOR.findall(_sq(_text(xml))))  # '(참여인력용)' 서약서는 비움
            for tbl in _all_tables(xml):
                cells = _cells(xml, tbl)
                # 공동수급 때 구성원마다 쓰라고 같은 '상호(법인명) / 주소 / 대표자 (인) / 계약상대자등록번호' 표를 여러 번 둔 서식
                # (11/13 사용자 요청: 국립아시아문화전당 정보 비공개 동의서 — 4개 모두 지일 정보가 들어감) — 우리 회사 정보는 첫 표에만
                sig = _party_table_sig(cells)
                if sig is not None:
                    if sig in seen_party:
                        if not any("같은 회사 정보 표" in x for x in rep.filled):
                            rep.filled.append("같은 회사 정보 표가 또 있음(공동수급 구성원용) — 첫 표에만 지일 정보, 나머지는 비움")
                        continue
                    seen_party.add(sig)
                # 직접 기입 서식(실적증명서 등)은 표 안을 건드리지 않음 — 단 '신청인' 묶음 줄(업체명·대표자·사업자번호·소재지·전화)은 채움
                # (11/10 경남교육청 사업이행 실적증명서 — 증명 내용은 발주처가, 신청인 칸은 지일이)
                # 그리다 위임장 대리인 표('대표자 | … / 대리인 | …')는 직접 기입 서식으로 잘려도 채움(11/25 — 해남 '위임장 및 재직증명서'
                # 한 서식이 제목의 '재직' 때문에 직접 기입 서식이 되어 대리인·대표자 칸이 모두 비었음)
                deleg = bool(getattr(vault, "agent", None)) and any(
                    re.fullmatch(r"대리인|수임인|위임받는자|위임받은자|피위임인", _sq(x.text)) for x in cells)
                if sign_only and not deleg and not any(_row_group(cells, x) == "신청인" for x in cells):
                    continue
                by_pos = {(c.row, c.col): c for c in cells}
                colon_vals: dict[int, str] = {}  # ':'로 끝나는 이름표 옆 값 칸 → 원래 문단 모양(11/23 줄맞춤)
                col_heads = _column_heads(cells, by_pos)  # 이름표 줄 → 바로 아래 값 칸(11/23)
                hist_grid = _history_grid(cells, _titled_before(xml, tbl[0])) if vault.history else None  # '년 월 일 | 내 용' 연혁 표(11/23)
                if hist_grid is not None and not any("연혁" in _sq(x.text) for x in cells):
                    # 표 안에 '연혁' 칸이 없고 제목이 표 밖 문단('2. 회사연혁')인 표(11/23 안성시) — 칸 규칙(아래 '연혁' 이름표)을 안 거치므로 여기서 줄마다
                    date_h, body_h, grid_rows = hist_grid
                    for h, r in zip(vault.history, grid_rows):
                        for head, val in ((date_h, _fmt_ymd(h.get("연월일"))), (body_h, str(h.get("내용") or "").strip())):
                            cell = by_pos.get((r, head.col))
                            if cell is not None and val:
                                edits.append((cell, [val], False))
                                pm = re.search(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', xml[cell.start:cell.end])
                                if pm and chars is not None:
                                    para_override[cell.start] = chars.left_any(pm.group(1))
                    rep.filled.append(f"연혁 표(표 앞 제목) → {min(len(vault.history), len(grid_rows))}줄")
                other_rows = _other_rows(cells)
                repeat_rows = _repeat_party_rows(cells)
                if repeat_rows and not any("되풀이된 회사·대표자 줄" in x for x in rep.filled):
                    rep.filled.append("되풀이된 회사·대표자 줄(공동수급 구성원용) — 첫 줄에만 지일 정보, 나머지는 비움")
                cells = [c for c in cells if c.row not in other_rows | repeat_rows]  # 발행자·제조사 줄·되풀이된 구성원 줄은 안 채움
                check_cols = _check_cols(cells)
                qty_cols = _qty_cols(cells)

                # 하도급계약의 적정성 판단 자기평가표('수급인 관련 사항 | 하수급인 관련 사항' — 11/13 사용자 결정 2번):
                # 지일 = 수급인이라 왼쪽만 채움(사업명 = 공고명, 수급인 = 회사명 + 전화), 하수급인(하도급 받는 다른 회사) 쪽·점수·사유는 비움
                sub_head = next((c for c in cells if "하수급인관련" in _sq(c.text)), None)
                if sub_head is not None:
                    cells = [c for c in cells if c.col < sub_head.col]
                    for c in cells:
                        right = by_pos.get((c.row, c.col + c.colspan))
                        if right is None or right.col >= sub_head.col:
                            continue
                        if _sq(c.text) == "수급인" and re.fullmatch(r"\s*(?:[(（]\s*전\s*화\s*[)）]\s*[:：]?\s*)?", right.text):
                            company, tel = _value("회사명", vault), _value("전화번호", vault)
                            if company:
                                line = f"{company}   (전화) {tel}".rstrip() if right.text.strip() else company
                                edits.append((right, [line], False))
                                rep.filled.append(f"하도급 자기평가표 수급인 → {line}")
                    cells = [c for c in cells if _sq(c.text) != "수급인"]
                # 하도급 계약 승인신청서 '하도급 거래 계약 당사자'(11/13 사용자 제보) — 세로로 묶은 '하수급인'·'재하수급인' 줄은
                # 지일이 하도급 주는 다른 회사 칸이라 비움(예전엔 '대표자 :'·'소재지 :'에 지일 정보가 들어감)
                sub_rows = set()
                for o in cells:
                    if o.rowspan >= 2 and re.fullmatch(r"재?하수급인", _sq(o.text)):
                        sub_rows.update(range(o.row, o.row + o.rowspan))
                if sub_rows:
                    cells = [c for c in cells if c.row not in sub_rows]
                for c in cells:
                    # 이름표와 값 자리가 한 칸인 '상호 | 대표자 : __' — 오른쪽 칸도 이름표 칸이라 값을 그 칸 안에.
                    # 상호는 이름표 뒤에, 사업자등록번호는 아래 빈 줄에(11/13 사용자 요청)
                    key = _label_key(c.text)
                    right = by_pos.get((c.row, c.col + c.colspan))
                    if key not in ("회사명", "사업자등록번호") or right is None or right.blank or ":" in c.text or "：" in c.text:
                        continue
                    # 오른쪽이 '(전화번호 :      )' 빈자리인 내역 칸(12/22 사용자 — 이름표 칸으로 착각해 '업 체 명   (주)지일', 전화번호는 빔):
                    # 회사명은 괄호 앞, 전화·팩스는 괄호 안
                    slot = re.fullmatch(r"\s*[(（]\s*(전\s*화(?:\s*번\s*호)?|연\s*락\s*처|팩\s*스(?:\s*번\s*호)?|(?i:FAX))\s*[:：]\s*[)）]\s*", right.text)
                    if slot:
                        value = _value(key, vault)
                        number = _value("팩스" if re.search(r"(?i)팩|fax", slot.group(1)) else "전화번호", vault)
                        if not value:
                            continue
                        seg = _sub_t(xml[right.start:right.end], r"\A( *)(?=[(（])",
                                     lambda m: _mark(value) + " " * max(2, len(m.group(1)) - _seal_need(value)))
                        if number:
                            seg = _sub_t(seg, r"([:：])( *)(?=[)）])",
                                         lambda m: m.group(1) + " " + _mark(number) + " " * max(1, len(m.group(2)) - _span(number) - 1))
                        edits.append((right, None, seg))
                        rep.filled.append(f"{_sq(c.text)} → {value}" + (f" (전화·팩스 {number})" if number else ""))
                        continue
                    if not re.match(r"(?!\s*[(（])\s*[^:：]{1,12}[:：]", right.text) or len(_spans(xml, "p", c.start, c.end)) != 1:
                        continue
                    value = _value(key, vault)
                    if value:
                        edits.append((c, [value], True) if key == "사업자등록번호" else (c, [f"{c.text.strip()}   {value}"], False))
                        rep.filled.append(f"{_sq(c.text)} → {value}")
                agent_rows = _agent_rows(xml, cells)  # 위임장 '대리인' 칸이 세로로 묶은 줄 — 주소는 비움(11/05 사용자 요청)
                if tracks:
                    track_edits = [_wrap_track_cell(xml, c, lines, keep, rep, chars)
                                   for c, lines, keep in _fill_tracks(xml, cells, tracks, rep)]
                    edits += track_edits
                    track_marks += [escape(lines[0]) for _c, lines, _k in track_edits if lines and len(lines[0]) >= 4]
                scored = _self_score_edits(cells, self_scores, rep, tally) if self_scores else []
                edits += scored
                # 자기평가표 점수 칸엔 회사 정보를 안 넣음(11/18 사용자 지적: '자체평가 | 배점' 칸에 'BB+'가 들어감 —
                # 옆 '신용평가등급(회사채)…' 기준표 칸을 이름표로 읽었음)
                from .selfscore import read_form as _rf
                score_cells = {id(e[0]) for e in scored} | {id(r.cell) for r in _rf(cells) if r.cell is not None}
                if not sign_only:
                    edits += _deduction_edits(cells, rep, tally)
                    edits += _staff_count_edits(cells, vault, rep)  # 기술자 보유현황 표 '계' 열(11/23)
                    for c, _none, value in _paren_slot_edits(cells, vault, rep):
                        seg = _sub_t(xml[c.start:c.end], r"([(（])( *)([)）])", lambda m, v=value: m.group(1) + " " + _mark(v) + " " + m.group(3))
                        edits.append((c, None, seg))
                        rep.filled.append(f"평가표 '( )' 칸 → {value}")
                    if not scored:  # 자기평가표 아래 따로 놓인 '합 계 | 20 점 | __' 표
                        edits += _total_edits(cells, tally, rep)
                for c in cells:
                    if sign_only and not deleg and _row_group(cells, c) != "신청인":
                        continue
                    key = _label_key(c.text)
                    # 한 줄 서명 표 '서약자: | __ | 대 표 : | (서명 또는 날인)'(11/23 사용자: 띄어쓰기 무시하고 서명란에 '대표'가 있으면 대표자 성함) —
                    # '대 표 :' 칸 = 대표자, 같은 줄 서약자·신청인 등 칸 = 회사명(대표자 이름이 두 번 들어가지 않게)
                    row_rep = any(o.row == c.row and _SIGN_REP.fullmatch(_sq(o.text)) for o in cells)
                    if row_rep and _SIGN_REP.fullmatch(_sq(c.text)):
                        key = "대표자"
                    elif row_rep and key == "대표자" and _SIGNER_LAB.fullmatch(_sq(c.text)):
                        key = "회사명"
                    # 왼쪽 세로 묶음 칸('대 표 자' | 성명 / 주소 / 연락처)의 사람 칸(11/06 제보: 청주 위임장 대표자 성명·연락처가 빔)
                    group = _row_group(cells, c)
                    if group == "대표자":
                        lab = _sq(c.text)
                        if re.fullmatch(r"(?:대표자)?(?:성명|이름|성함)", lab):
                            key = "대표자"
                        elif re.fullmatch(r"연락처|전화|전화번호|연락처\(전화\)", lab) and not (
                                lab == "연락처" and (rt := by_pos.get((c.row, c.col + c.colspan))) is not None and not rt.blank
                                and re.search(r"휴대(?:폰|전화)|핸드폰", _sq(rt.text))):
                            # 값 칸에 '회 사 / 휴대폰'이 미리 적혀 있으면 아래 '연락처 | 회 사 / 휴대폰' 규칙으로(12/03 진주 서식 5 — '응모자(대표자)' 묶음이라
                            # 여기서 키가 정해져 그 규칙을 못 타고 칸이 비었음)
                            # (11/18 사용자 요청) 위임장 '응모 대표자 | … | 연 락 처 | __' = 대표자 개인 번호(QUANT_REP_MOBILE), 없으면 회사 전화
                            key = "대표자 휴대폰" if _value("대표자 휴대폰", vault) else "전화번호"
                    # 대표자 줄의 휴대폰 칸 = 대표자 휴대폰(.env QUANT_REP_MOBILE — 11/16 사용자 요청). 대표자 묶음 칸 아래이거나 같은 줄에
                    # 대표자 이름표가 있을 때만 — 대리인·담당자·참여인력 휴대폰 칸은 그대로 비움(개인 번호)
                    if key is None and _value("대표자 휴대폰", vault) and c.row not in agent_rows and group != "대리인" \
                            and re.fullmatch(r"(?:대표자)?(?:휴대(?:폰|전화)(?:번호)?|핸드폰|이동전화)", _sq(c.text)) \
                            and (group == "대표자" or _sq(c.text).startswith("대표자")
                                 or any(o.row == c.row and o is not c and re.fullmatch(r"대표자(?:명|성명)?|대표이사|대표", _sq(o.text)) for o in cells)):
                        key = "대표자 휴대폰"
                    if key is None and c.start in col_heads and group != "대리인" and c.row not in agent_rows \
                            and re.fullmatch(r"(?:전화번호|연락처)?\(?(?:휴대(?:폰|전화)(?:번호)?|핸드폰)\)?", _sq(c.text)):
                        # 이름표 줄 '전화번호(휴대폰) | 전자메일 / __ | __'(11/23 사용자 결정: 서식 29 신청인 연락처) — 휴대폰 칸 = 회사 전화
                        # (11/20 '대표님 개인 번호는 어느 서식에도 안 넣음 — 휴대폰 칸은 회사 전화'와 같음)
                        key = "전화번호"
                    if key is None and _sq(c.text) == "사업명" and (sub_head is not None or any(re.match(r"서약자", _sq(x.text)) for x in cells)):
                        key = "_title"  # 보안특약 서약서 '사 업 명 | __'(11/13 사용자 요청) — 실적증명서의 '사업명'(실적 이름)과 달리 서약 표에서만 공고명
                    if key is None and re.fullmatch(_CASE_NAME, _sq(c.text)) and c.start not in col_heads:
                        right = by_pos.get((c.row, c.col + c.colspan))  # 옆 값 칸이 비었거나 '    용역'일 때만 — 머리 줄은 아님
                        if right is not None and (right.blank or re.fullmatch(r"[ \u3000]{3,}(용\s*역|사업)\s*", right.text)) \
                                and not any(re.fullmatch(r"발주(?:처|기관|자)(?:명)?", _sq(x.text)) for x in cells) \
                                and not _in_certificate(xml, tbl[1]):
                            key = "_title"
                    applicant = False
                    if key is None and re.fullmatch(r"신청인|신청\(보고\)인", _sq(c.text)):
                        # 하도급 계약 승인신청서 끝 '신청인 | (서명 또는 인)'(11/13) — 서명 칸에 회사명 + 대표자
                        right = by_pos.get((c.row, c.col + c.colspan))
                        if right is not None and _SEAL_ONLY.match(_sq(right.text)):
                            key, applicant = "회사명", True
                    if key is None and _sq(c.text) == "성명" and group is None \
                            and any(_sq(o.text) == "접수번호" for o in cells) and any(_label_key(o.text) == "회사명" for o in cells):
                        key = "대표자"  # 접수증 '접수번호 | 2026 - | 업체명 | __ / 주 소 / 성 명 | __ | 제출자'(11/18 사용자 요청 — 성명 = 대표자, 제출자는 비움)
                    if key is None and _sq(c.text).rstrip(":：") == "성명" and group is None and c.row not in agent_rows \
                            and not person_form and _sealed_name_row(cells, c):
                        key = "대표자"  # 서약서 끝 서명 표 '상 호 | : (주)… / 성 명 | : | (인)'(12/03 진주 서식 6) — 같은 줄에 도장 칸, 같은 표에 상호가 있으면 성명 = 대표자
                    if re.fullmatch(r"(?:직위|직급|직급/직위)[:：]", _sq(c.text)) and group is None and c.row not in agent_rows \
                            and not person_form \
                            and any(_sq(o.text).rstrip(":：") == "성명" and _sealed_name_row(cells, o) for o in cells):
                        # '업 체 명 : | __ / 직 위 : | __ / 성 명 : | (인)' 각서 표(12/23 사용자 — 보안각서) — 대표자가 씀
                        right = by_pos.get((c.row, c.col + c.colspan))
                        if right is not None and right.blank:
                            edits.append((right, [str(vault.info.get("대표자 직위") or "대표이사")], False))
                            rep.filled.append("서명 표 직위 → 대표자 직위")
                            continue
                    if key is None and _sq(c.text) == "접수번호" and notice_no:
                        # '접 수 번 호 | 안성시 2026-'(11/23 사용자 요청) — 나라장터 참조번호 '안성시 공고 제2026-3071호'의 번호를 '-' 뒤에(서식 글 그대로, 연도가 같을 때만)
                        right = by_pos.get((c.row, c.col + c.colspan))
                        seg_r = xml[right.start:right.end] if right is not None else ""
                        rm = re.search(r"(\d{4})(\s*[-–])\s*(?=(?:호\s*)?</(?:[\w.-]+:)?t>)", seg_r)
                        if rm and rm.group(1) == notice_no[0] and re.fullmatch(r"\s*[가-힣()]{0,12}\s*(?:제\s*)?\d{4}\s*[-–]\s*호?\s*", right.text):
                            edits.append((right, None, seg_r[:rm.end(2)] + _mark(notice_no[1]) + seg_r[rm.end():]))
                            rep.filled.append(f"접수번호 → {right.text.strip()}{notice_no[1]}(서식 글 그대로)")
                            continue
                        if right is not None and right.blank:
                            # 빈 접수번호 칸 = 기관 공고번호(12/07 사용자 결정, 수원 — 11/25 '접수번호는 비움'을 대체). 기관 번호를 모르면 그대로 비움
                            line = f"제{notice_no[0]}-{notice_no[1]}호"
                            edits.append((right, [line], False))
                            rep.filled.append(f"접수번호 → {line}")
                            continue
                    if key is None and re.fullmatch(r"기관명|대표", _sq(c.text)) and _sign_table(cells, by_pos):
                        # 각서·신청서 끝 서명 표 '제 출 일 | 2026년 월 일 / 기 관 명 | __ / 대    표 | (인)'(11/18 봉평) — 기관명 = 지일(입찰자), 대표 = 대표자
                        key = "회사명" if _sq(c.text) == "기관명" else "대표자"
                    if key is None and _pledge_affiliation(c, cells, by_pos):
                        key = "회사명"
                    agent = getattr(vault, "agent", None) or {}
                    if agent and (group == "대리인" or c.row in agent_rows):
                        # (11/25 사용자 결정 — 그리다 위임장 샘플) 대리인 칸 = .env 지정 임원(그리다만 — 지일은 vault.agent가 없어 예전대로 업체명만):
                        # 성 명 · 주민등록번호(앞 6자리 + 첫 숫자) · 주 소 · 업체명(직 위) = '회사명 / 직위' · 연 락 처 = '☎ 회사 전화 / H.P: 휴대폰'
                        lab = _sq(c.text)
                        target = by_pos.get((c.row, c.col + c.colspan))
                        val = None
                        if re.fullmatch(r"(?:대리인)?(?:성명|이름|성함)", lab):
                            val = [agent.get("성명", "")]
                        elif "주민등록번호" in lab or lab == "생년월일":
                            val = [agent.get("주민등록번호", "") if "주민" in lab else _birth(agent.get("주민등록번호", ""))]
                        elif re.fullmatch(r"주소|자택주소|현주소", lab):
                            val = [agent.get("주소", "")]
                        elif key == "회사명" or re.match(r"(?:업체명|기업명|소속|회사명)", lab):
                            val = [_value("회사명", vault)] + ([agent["직위"]] if "직위" in lab and agent.get("직위") else [])
                        elif re.fullmatch(r"직위|직급|직책", lab):
                            val = [agent.get("직위", "")]
                        elif re.fullmatch(r"연락처|전화|전화번호|휴대(?:폰|전화)(?:번호)?", lab):
                            tel, mob = _value("전화번호", vault), agent.get("휴대폰", "")
                            val = ([f"☎ {tel}"] if tel and "휴대" not in lab else []) + ([f"H.P: {mob}"] if mob else [])
                        val = [x for x in (val or []) if x]
                        if val and target is not None and target.blank:
                            edits.append((target, val, False))
                            rep.filled.append(f"대리인 {lab} → 지정 임원")
                        elif target is not None and not target.blank and re.fullmatch(r"연락처|전화|전화번호", lab):
                            # 연락처 칸에 '사무실 : / 휴대폰 :'이 미리 적힌 모양(11/25 해남 그리다 위임장) — 사무실 = 회사 전화, 휴대폰 = 지정 임원
                            new_seg = _agent_contact(xml[target.start:target.end], _value("전화번호", vault), agent.get("휴대폰", ""))
                            if new_seg != xml[target.start:target.end]:
                                edits.append((target, None, new_seg))
                                rep.filled.append("대리인 연락처 → 지정 임원")
                        if val is not None or key not in ("회사명", None):
                            continue
                    if group == "대리인" and key not in ("회사명", None):
                        continue  # 대리인 줄은 업체명만(성명·주민번호·주소·연락처는 개인 정보라 비움 — 10/28·11/05 결정)
                    core = re.sub(r"\(.*?\)|[^\w]", "", c.text)  # '〈 주요연혁(요약) 〉' → '주요연혁'
                    if "연혁" not in core and re.fullmatch(r"(?:주요)?이력\(연혁\)", _sq(c.text)):
                        core = "주요연혁"  # '주요 이력(연혁)'(11/18 봉평 서식 12 — 괄호를 떼면 '연혁'이 사라져 연혁을 못 넣었음)
                    if "연혁" in core and len(core) <= 8 and vault.history and hist_grid is not None \
                            and any(x.row in (c.row, c.row + c.rowspan) for x in hist_grid[:2]):  # 머리 줄 아래 / 이름표 줄 옆(11/23)
                        # '주요연혁' 칸 아래 '년 월 일 | 내 용 | 비 고' 표 — 연혁은 줄마다 그 표에(11/23 사용자 요청), 제목 칸엔 안 넣음
                        date_h, body_h, grid_rows = hist_grid
                        for h, r in zip(vault.history, grid_rows):
                            for head, val in ((date_h, _fmt_ymd(h.get("연월일"))), (body_h, str(h.get("내용") or "").strip())):
                                cell = by_pos.get((r, head.col))
                                if cell is not None and val:
                                    edits.append((cell, [val], False))
                                    pm = re.search(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', xml[cell.start:cell.end])
                                    if pm and chars is not None:  # 연월·내용 칸은 왼쪽 정렬(11/23 사용자 — 가운데면 줄마다 시작 위치가 달라 보임)
                                        para_override[cell.start] = chars.left_any(pm.group(1))
                                    if date_h.start == c.start:  # 이름표 아래 모양 — 연혁마다 간격(11/23 사용자 '가독성 좋게')
                                        hist_gap.add(cell.start)
                        rep.filled.append(f"연혁 표 → {min(len(vault.history), len(grid_rows))}줄")
                        continue
                    if "연혁" in core and len(core) <= 8 and vault.history:
                        lines = [f"{_fmt_ymd(h.get('연월일'))}  {h.get('내용') or ''}".strip() for h in vault.history]
                        right = by_pos.get((c.row, c.col + c.colspan))
                        below = by_pos.get((c.row + c.rowspan, c.col))
                        if right is not None and right.blank:
                            edits.append((right, lines, False))
                            hist_at.add(right.start)
                        elif below is not None and below.blank and below.colspan == c.colspan:
                            # 이름표 칸 바로 아래 같은 너비의 빈 칸 = 답 칸(11/10 경남교육청 서식 14 — 이름표 칸에 붙여 상자 밖에 적혔음)
                            edits.append((below, lines, False))
                            hist_at.add(below.start)
                        else:  # 한 줄 전체 칸 — 이름표 아래에 붙임
                            edits.append((c, lines, True))
                            hist_at.add(c.start)
                        rep.filled.append(f"연혁 → {len(lines)}줄")
                        continue
                    if not key and _sq(c.text) == "생년월일" and c.row not in agent_rows and (group == "대표자" or any(
                            o.row == c.row and _sq(o.text).startswith("대표자") for o in cells)):
                        # 신청인 '대 표 자 | 이름 | 생년월일 | __'(11/10 경남교육청 입찰참가신청서) — 대표자 주민등록번호 앞 6자리로, 대리인 줄은 비움
                        birth = _birth(next((str(v) for k, v in vault.info.items() if "주민" in k and v), ""))
                        target = col_heads.get(c.start) or by_pos.get((c.row, c.col + c.colspan))
                        if birth and target is not None and target.blank:
                            edits.append((target, [birth], False))
                            rep.filled.append(f"대표자 생년월일 → {birth}")
                        continue
                    if not key and re.fullmatch(r"대표(?:자|이사)\(주민등록번호\)", _sq(c.text)) and c.row not in agent_rows:
                        # '대 표 자 (주민등록번호) | (인)'(11/27 사용자 — 태백 LED전광판 서식 5 제안서 접수증, 통째로 비었음) —
                        # 첫 줄 '대표자 이름 … (인)'(한 줄), 다음 줄 '(주민등록번호)'
                        target = by_pos.get((c.row, c.col + c.colspan))
                        rep_nm = _value("대표자", vault)
                        rrn = _masked(next((str(v) for k, v in vault.info.items() if "주민" in k and v), ""))
                        if rep_nm and target is not None and (target.blank or _SEAL_ONLY.match(_sq(target.text))):
                            first = rep_nm
                            if not target.blank:
                                seal_text = target.text.strip()
                                keep = _seal_keep(xml[target.start:target.end], rep_nm, chars, _label_face(xml, target, chars)[1]) if chars is not None else None
                                first = f"{rep_nm}{' ' * (keep[1] if keep else 3)}{seal_text}"
                                if keep:  # '(인)'은 원래 자리(11/27)
                                    para_override[target.start] = keep[0]
                                rep.one_line.add(target.start)
                            edits.append((target, [first] + ([f"({rrn})"] if rrn else []), False))
                            rep.filled.append(f"대표자(주민등록번호) → {rep_nm}" + (f" ({rrn})" if rrn else ""))
                        continue
                    if not key and "주민등록번호" in _sq(c.text):
                        # 대표자 줄의 주민등록번호만(위임장 '대 표 자 | 이름 | 주민등록번호 | __') — 대리인 줄은 비움, 뒷자리는 '*'
                        if c.row not in agent_rows and (group == "대표자" or any(o.row == c.row and _sq(o.text).startswith("대표자") for o in cells)):
                            rrn = _masked(next((str(v) for k, v in vault.info.items() if "주민" in k and v), ""))
                            target = by_pos.get((c.row, c.col + c.colspan))
                            if rrn and target is not None and target.blank:
                                edits.append((target, [rrn], False))
                                rep.filled.append(f"대표자 주민등록번호 → {rrn}")
                        continue
                    if not key and _sq(c.text) == "연락처" and (c.row in agent_rows or group == "대리인"):
                        # (11/24 사용자 지적 — 해남 위임장) 대리인 줄 '연락처 | 사무실 / 휴대폰'은 비움 — 회사 대표 전화·대표자 휴대폰은
                        # 대리인 연락처가 아님(11/16 '대리인 줄이어도 휴대폰 = 대표님 번호'를 대체)
                        continue
                    if not key and _sq(c.text) == "연락처" and _value("전화번호", vault):
                        # '연 락 처 | 회 사 / 휴대폰'(11/13 제천 서식 5 대표자 선임계) — '회 사' 줄 옆에 회사 전화, 휴대폰은 비움(개인 번호)
                        target = by_pos.get((c.row, c.col + c.colspan))
                        if target is not None and not target.blank and re.search(r"휴대(?:폰|전화)|핸드폰", _sq(target.text)):
                            # (11/16 사용자 지적 두 번째) 번호는 '회  사' 글자 바로 오른쪽에 — 문단 끝에 붙이면 '회  사' 뒤 줄바꿈(lineBreak)·
                            # 탭·빈칸 뒤로 가서 다음 줄로 밀렸음. 칸 글에서 '회 사'(또는 '사무실') 낱말 끝을 찾아 그 뒤 빈칸·탭만 걷어내고 두 칸 띄워 넣음
                            # (뒤에 오는 줄바꿈·'휴대폰' 줄은 그대로)
                            seg = xml[target.start:target.end]
                            sp = r"(?:[ \u3000\t]|&#160;|<(?:[\w.-]+:)?(?:fwSpace|nbSpace|tab)\b[^>]*/>)"
                            lab = re.search(rf"(?<=>)({sp}*)(회{sp}*사|사{sp}*무{sp}*실(?:{sp}*전{sp}*화)?)(?=(?:{sp}|<(?:[\w.-]+:)?lineBreak\b[^>]*/>|</(?:[\w.-]+:)?t>))", seg) \
                                or re.search(rf"(회{sp}*사|사{sp}*무{sp}*실)(?={sp}*(?:<(?:[\w.-]+:)?lineBreak\b[^>]*/>|</(?:[\w.-]+:)?t>))", seg)
                            if lab:
                                after = re.match(rf"{sp}*", seg[lab.end():])
                                seg = seg[:lab.end()] + "  " + _mark(_value("전화번호", vault)) + seg[lab.end() + after.end():]
                                popen = [m for m in re.finditer(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', seg) if m.start() < lab.start()]
                                pm = popen[-1] if popen else None  # '회 사'가 든 문단 — 양쪽·배분·오른쪽 정렬이면 왼쪽 사본(칸 끝까지 안 벌어지게)
                                if pm and chars is not None and chars.align(pm.group(1)) in ("JUSTIFY", "DISTRIBUTE", "DISTRIBUTE_SPACE", "RIGHT"):
                                    seg = seg[:pm.start(1)] + chars.left_any(pm.group(1)) + seg[pm.end(1):]
                                mob = _value("대표자 휴대폰", vault)
                                if mob:
                                    # '휴대폰' 글자 바로 오른쪽에 대표자 휴대폰 — '회 사' 옆에 회사 전화를 넣는 칸이면 대리인 줄이어도
                                    # (11/16 사용자 요청: 위임장 대리인 '연락처 | 회 사 / 휴대폰' — '휴대폰'이라 적혀 있으면 대표님 번호. 처음엔 대표자 줄에서만이었음)
                                    mm = re.search(rf"(휴{sp}*대{sp}*(?:폰|전{sp}*화)|핸{sp}*드{sp}*폰)(?=(?:{sp}|<(?:[\w.-]+:)?lineBreak\b[^>]*/>|</(?:[\w.-]+:)?t>))", seg)
                                    if mm:
                                        after = re.match(rf"{sp}*", seg[mm.end():])
                                        seg = seg[:mm.end()] + "  " + _mark(mob) + seg[mm.end() + after.end():]
                                        rep.filled.append("연락처 휴대폰 → 대표자 휴대폰")
                                seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                                edits.append((target, None, seg))
                                rep.filled.append(f"연락처 회사 → {_value('전화번호', vault)}")
                        continue
                    if not key:
                        continue
                    if _LIST_ITEM.match(c.text) and len(_sq(c.text)) > 6:
                        continue  # 목록 줄 항목 이름('- 인터넷 전화 보안') — 이름표 아님
                    if key == "주소" and c.row in agent_rows:
                        continue
                    target = col_heads.get(c.start) or by_pos.get((c.row, c.col + c.colspan))
                    if target is None and key == "신용평가등급":
                        # 머리 칸 '기업신용 평가등급' 아래 빈 칸이 값 칸(11/10 경남교육청 서식 19)
                        below = by_pos.get((c.row + c.rowspan, c.col))
                        target = below if below is not None and below.blank and below.colspan == c.colspan else None
                    value = _value(key, vault)
                    if key == "전화번호" and re.search(r"FAX|Fax|팩스", c.text) and _value("팩스번호", vault) and value:
                        value = f"{value} / {_value('팩스번호', vault)}"  # '전화번호(FAX번호)' 한 칸(11/05 국민안전체험관 서식 2)
                    co_rep = None  # 한 칸에 회사명 + 대표자를 같이 넣을 때 (회사명, 대표자)
                    if key == "_co_rep" and _value("회사명", vault) and _value("대표자", vault):
                        co_rep = (_value("회사명", vault), _value("대표자", vault))
                    if key == "회사명" and "대표" in _sq(c.text) and not _sq(c.text).startswith("대표사") and _value("대표자", vault):
                        co_rep = (value, _value("대표자", vault))
                        value = f"{value} {_value('대표자', vault)}".strip()  # '상호·법인명(대표성명)'
                    if applicant and _value("대표자", vault):
                        co_rep = (value, f"대표자 {_value('대표자', vault)}")
                        value = f"{value} 대표자 {_value('대표자', vault)}"
                    if not value:
                        continue
                    below = by_pos.get((c.row + c.rowspan, c.col))
                    head_cell = below is not None and below.blank and below.colspan == c.colspan and c.colspan == 1 \
                        and any(o.row == c.row and o.col < c.col and not o.blank for o in cells)
                    if target is None and head_cell:
                        continue  # 맨 오른쪽 머리 칸('업체명 | 대표자 | 주 소' / 빈 줄) — 이름표 칸엔 값을 붙이지 않음(11/23 사용자 지적)
                    if target is None and not any(o.row == c.row and o.col > c.col for o in cells) \
                            and len(_spans(xml, "p", c.start, c.end)) == 1 \
                            and re.fullmatch(r"[^:：]{1,20}[:：]?", c.text.strip()):  # 이름표 하나뿐('TEL : FAX :'는 칸 안 채우기가 함)
                        # 줄 전체를 차지하는 '◦대표자 :'·'제안업체명' 칸(서식 11 표지) — 그 칸 안 이름표 뒤에
                        seg = _after_colon(xml[c.start:c.end], value, False)
                        if seg is not None:
                            edits.append((c, None, seg))
                            rep.filled.append(f"{_sq(c.text)} → {value[:40]}")
                        continue
                    if target is None or id(target) in score_cells:
                        continue
                    if check_cols and target.col in check_cols:
                        continue  # 점검표 '적용·해당없음' 열 — 회사 정보 칸이 아님(11/13)
                    if key == "신용평가등급" and any(
                            o.row < target.row and o.col <= target.col < o.col + o.colspan
                            and re.sub(r"\(.*?\)", "", _sq(o.text)) in ("배점", "총배점", "배점한도", "평점", "자기평점", "자체평점", "점수", "평가점수")
                            for o in cells):
                        continue  # 평가표 '배점·평점' 열엔 등급 글자를 넣지 않음 — 배점 칸은 비우고 평점은 자기평점이 채움(11/20 사용자 지적: 배점 칸에 'BB+')
                    if target.col in qty_cols and not _QTY_KEY.search(key) and target.row > min(x.row for x in cells):
                        continue  # '건수·금액·점수' 열에 누리집·주소·이름 같은 글을 넣지 않음(11/13)
                    if key in ("종업원 수", "자본금") and not target.blank:
                        hit = _unit_slot(xml[target.start:target.end], key, vault)
                        if hit:
                            edits.append((target, None, hit[0]))
                            rep.filled.append(f"{_sq(c.text)} → {hit[1]}")
                            continue
                    blank_word = re.fullmatch(r"[ \u3000]{3,}(용\s*역|사업)\s*", target.text) if key == "_title" else None
                    if blank_word:  # '입 찰 건 명 |        용역'(12/23 이행각서) — 빈칸만 공고명으로(칸 안 조판 부호는 그대로)
                        word = r"용\s*역" if blank_word.group(1).startswith("용") else "사업"
                        head = _mark(_title_before(value, word)) + " "
                        edits.append((target, None, _sub_t(xml[target.start:target.end], r"^[ \u3000]{3,}", lambda mm, h=head: h)))
                        rep.filled.append(f"{_sq(c.text)} → {value[:40]}")
                        continue
                    if chars is not None and re.fullmatch(r"\s*[:：]\s*", target.text):
                        beside = by_pos.get((target.row, target.col + target.colspan))
                        width = _inner_width(xml, target, chars)
                        if beside is not None and _SEAL_ONLY.match(_sq(beside.text)) and width is not None and width < 2 * FILL_HEIGHT:
                            target = beside  # '대표자 | : | (인)' — ':' 좁은 칸은 두고 이름은 '(인)' 칸에(12/29 사용자 — 이름이 ':' 칸에 세로로 쌓임)
                    seal = _sq(target.text)
                    ref = _REF_SLOT.search(xml[target.start:target.end])
                    # 기관 이름 없는 '제2026-   호'는 이름표에 '번호'가 없는 칸('입찰(제안) 공고' — 11/18)만 — '…공고번호 | 제 2026 - 호'는 11/04대로 나라장터 번호
                    ref_ok = ref and _REF_TEXT.fullmatch(_sq(target.text)) and (
                        not re.match(r"제\d", _sq(target.text)) or "번호" not in _sq(c.text))
                    if key == "_notice_no" and ref_ok and notice_no \
                            and notice_no[0] == re.sub(r"\D", "", ref.group(1))[-4:]:
                        # '입찰(지명)공고 | 평창군 공고 제2026-'(11/18 사용자: 서식 글은 그대로 — 나라장터 참조번호의 번호만 '-' 뒤에)
                        seg = xml[target.start:target.end]
                        # '…제2026- 호'처럼 '호'가 이미 있으면 번호만 그 앞에(빈칸은 번호 자리), 없으면 번호 + '호'
                        seg = (seg[:ref.end(1)] + _mark(notice_no[1]) + " " + seg[ref.start(2):] if ref.group(2)
                               else seg[:ref.end(1)] + _mark(f"{notice_no[1]}호") + seg[ref.end(1):])
                        edits.append((target, None, seg))
                        rep.filled.append(f"{_sq(c.text)} → 공고 제{notice_no[0]}-{notice_no[1]}호(서식 글 그대로)")
                        continue
                    if key == "_notice_no" and _NO_SLOT.fullmatch(target.text) and (g2b_no or notice_no):
                        # 서식에 미리 적힌 '제 2026 - 호' — 나라장터 번호면 칸을 그 번호로, 기관 번호면 모양 그대로 번호만
                        line = g2b_no or f"제 {notice_no[0]} - {notice_no[1]} 호"
                        edits.append((target, [line], False))
                        rep.filled.append(f"{_sq(c.text)} → {line}")
                        continue
                    if key == "대표자" and not target.blank and re.fullmatch(r"[ \u3000]*제\s*출\s*(?:자|인)\s*[:：]\s*", target.text):
                        # 접수증 '대 표 자 | (빈칸) 제출자 :'(11/24 해남 공룡박물관) — 대표자 이름은 칸 앞 빈칸 자리에, '제출자 :'는 그대로
                        # (접수자는 발주기관이 적는 칸이라 비움)
                        seg = xml[target.start:target.end]
                        rep_name = value
                        m = re.search(r"(<(?:[\w.-]+:)?t>)([ \u3000]*)(제)", seg)
                        if m:
                            pad = m.group(2)
                            keep = max(4, len(pad) - _span(rep_name) - 2)
                            seg = seg[:m.start(2)] + " " + _mark(rep_name) + " " * keep + seg[m.start(3):]
                            # '제출자 :'는 비움(11/25 사용자: 누가 제출하는지 모름)
                            seg = re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", seg, flags=re.S)
                            edits.append((target, None, seg))
                            rep.filled.append(f"{_sq(c.text)} → {rep_name}")
                        continue
                    if key == "회사명" and not target.blank and _value("대표자", vault) and re.fullmatch(
                            rf"\s*대\s*표\s*(?:자|이\s*사)\s*[:：]\s*(?:{_SEAL_TAIL})?\s*", target.text):
                        # '회사명 | 대표자 :      (인)' — 값 칸에 대표자 서명 줄이 미리 적힌 칸(11/05 국민안전체험관 서식 1 질의서)
                        seg = _after_colon(xml[target.start:target.end], _value("대표자", vault), True)
                        own = _after_colon(xml[c.start:c.end], value, False) if re.search(r"[:：]\s*$", c.text) else None
                        if seg is not None and own is not None:
                            # '회사명: | 대표자:   (인)'(11/13 제천 서식 6 서약서) — 이름표 칸이 ':'로 끝나면 회사명은 그 ':' 옆, 값 칸엔 대표자만
                            edits.append((c, None, own))
                            edits.append((target, None, seg))
                            rep.filled.append(f"{_sq(c.text)} {value} · 대표자 {_value('대표자', vault)}")
                        elif seg is not None:
                            # 끼운 회사명만큼 앞 빈칸을 빼 '대표자 :'와 '(인)'은 제자리(12/22 — 빈칸 35개 앞에 회사명을 더해 '(인)'이 넘침)
                            need = _seal_need(value)
                            seg = re.sub(r"(<(?:[\w.-]+:)?t\b[^>/]*>)( *)",
                                         lambda m: m.group(1) + _mark(value) + " " * (max(1, len(m.group(2)) - need) if len(m.group(2)) > 3 else 3),
                                         seg, count=1)
                            edits.append((target, None, seg))
                            rep.filled.append(f"{_sq(c.text)} → {value} · 대표자 {_value('대표자', vault)}")
                        continue
                    if not target.blank:
                        if not _SEAL_ONLY.match(seal):
                            continue
                        seal_text = target.text.strip()
                        # 회사명 + 대표자가 한 줄에 안 들어가면 글자를 줄이지 않고 두 줄로 — '(주)지일' / '이운봉 (인)'(12/29 사용자
                        # '각 값이 꼭 한 줄에 기입되지 않아도 돼' — 7pt로 줄었음). '(인)'은 대표자 이름과 같은 줄
                        width = _inner_width(xml, target, chars) if co_rep and chars is not None else None
                        size = max(FILL_HEIGHT, _label_face(xml, target, chars)[1]) if width is not None else 0
                        if width is not None and _text_width(f"{value} {seal_text}", size, 1.0) > width:
                            second = f"{co_rep[1]} {seal_text}"  # 빈칸은 한 칸 — '(인)'이 다음 줄로 넘어가지 않게
                            edits.append((target, [co_rep[0], second], False))
                            rep.split.add(target.start)
                            if _text_width(second, size, 1.0) > width:
                                rep.one_line.add(target.start)  # 이름 줄도 칸보다 길면 그때만 글자를 줄임('(인)' 줄바꿈 금지가 먼저)
                            rep.filled.append(f"{_sq(c.text)} → {value}")
                            continue
                        # (11/27 사용자 '원래 자리로') '(인)'은 원래 서식 자리 그대로 — 이름은 그 바로 앞에(11/11 '(인)은 칸 오른쪽 끝'·
                        # 11/04 '가운데 정렬'을 대체). 칸 너비를 모르면 예전처럼 이름 뒤 빈칸 셋.
                        keep = _seal_keep(xml[target.start:target.end], value, chars, _label_face(xml, target, chars)[1],
                                          colon=bool(re.search(r"[:：]\s*$", c.text))) if chars is not None else None
                        gap = keep[1] if keep else None
                        value = f"{value}{' ' * (gap or 3)}{seal_text}"
                        if keep:
                            para_override[target.start] = keep[0]
                        # 이름 + '(서명 또는 날인)'·'(인)' 칸은 두 줄로 넘기지 않고 글자를 줄여 한 줄에(11/23 사용자 — '(이름) (서명 또는 날' / '인)'으로
                        # 나뉘어 형식이 무너졌음). 빈칸이 모자라면 이름과 도장 글 사이 한 칸
                        rep.one_line.add(target.start)
                        if gap is None and re.search(r"cellSz\b[^>]*width=", xml[target.start:target.end]):
                            value = f"{value.split(seal_text)[0].rstrip()}  {seal_text}"  # 칸 너비를 아는데 빈칸이 모자람
                    lines = [value]
                    lead = re.fullmatch(r"\s*([:：])\s*", target.text)
                    right = by_pos.get((target.row, target.col + target.colspan)) if lead else None
                    if lead and chars is not None and right is not None and right.blank and _sq(right.text) == "":
                        tw, rw = _inner_width(xml, target, chars), _inner_width(xml, right, chars)
                        if tw is not None and rw is not None and tw < 2 * FILL_HEIGHT and rw > tw:
                            # ':'만 든 좁은 칸(11/27 사용자 '이거 왜 이래' — 0.3cm 칸에 값을 넣어 한 글자씩 세로로 쌓임) —
                            # ':'는 그 칸에 두고 값은 바로 오른쪽 빈 칸에
                            lines, _lab_v, _val_v = _colon_layout(xml, target, right, value, chars)
                            edits.append((right, lines, False))
                            rep.filled.append(f"{_sq(c.text)} → {value}")
                            continue
                    slot = lead and right is not None and key == "회사명" and chars is not None \
                        and re.fullmatch(r"\s*[(（]\s*대\s*표\s*(?:자|이\s*사)?\s*(?:[:：]\s*)?[)）]\s*", right.text)
                    if slot and (_inner_width(xml, target, chars) or 10**9) < 2 * FILL_HEIGHT:
                        # ':' 좁은 칸 옆 '(대표자      )'(12/22 접수증 — 빈 칸이 아니라고 회사명을 ':' 칸에 넣어 세로로 쌓임):
                        # 회사명은 괄호 앞, 대표자는 괄호 안
                        rep_nm = _value("대표자", vault)
                        seg = _sub_t(xml[right.start:right.end], r"\A( *)(?=[(（])",
                                     lambda m: _mark(value) + " " * max(2, len(m.group(1)) - _seal_need(value)))
                        if rep_nm:
                            seg = _sub_t(seg, r"(대\s*표(?:\s*(?:자|이\s*사))?(?:\s*[:：])?)( *)(?=[)）])",
                                         lambda m: m.group(1) + " " + _mark(rep_nm) + " " * max(1, len(m.group(2)) - _seal_need(rep_nm) - 1))
                        edits.append((right, None, seg))
                        rep.filled.append(f"{_sq(c.text)} → {value}" + (f" · 대표자 {rep_nm}" if rep_nm else ""))
                        continue
                    if lead:
                        # 값 칸에 ':'만 미리 적힌 표('상호(법인명) | : | ' — 11/13 사용자 지적: ':'를 지우고 값을 넣었음) — ':'는 두고 그 옆에
                        if chars is not None:
                            lines, lab_v, val_v = _colon_layout(xml, c, target, value, chars, lead=lead.group(1) + " ")
                            if lab_v:
                                valign[c.start] = lab_v
                                edits.append((c, None, _set_valign(xml[c.start:c.end], lab_v)))
                            if val_v:
                                valign[target.start] = val_v
                        else:
                            lines = [f"{lead.group(1)} {value}"]
                    elif chars is not None and target.col == c.col + c.colspan and target.row == c.row \
                            and re.search(r"[:：]\s*$", c.text):
                        # 이름표가 ':'로 끝나는 칸 옆 값 칸(11/13 사용자 요청 '값은 늘 : 옆에, 길면 첫 줄 시작 위치에 맞춰 줄바꿈') —
                        # 낱말 사이에서 줄을 나누고, 값 첫 줄(또는 한 줄 값)이 이름표의 ':' 줄과 같은 높이에 오게 칸 세로 정렬을 맞춤
                        lines, lab_v, val_v = _colon_layout(xml, c, target, value, chars)
                        vm = re.search(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', xml[target.start:target.end])
                        if vm:
                            colon_vals[target.start] = vm.group(1)
                        if lab_v:
                            valign[c.start] = lab_v
                            edits.append((c, None, _set_valign(xml[c.start:c.end], lab_v)))
                        if val_v:
                            valign[target.start] = val_v
                    edits.append((target, lines, False))
                    if key == "신용평가등급" and chars is not None:
                        # 신용평가등급은 칸 정중앙에(11/16 사용자 요청: '기업 신용 등급' 머리 아래 세로로 긴 칸에 'BB+'가 왼쪽에 붙음)
                        pm = re.search(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', xml[target.start:target.end])
                        if pm:
                            para_override[target.start] = chars.centered(pm.group(1))
                        valign[target.start] = "CENTER"
                    if _GUIDE_TEXT.fullmatch(_sq(target.text)):
                        # 회색·기울임 안내 글이 있던 칸 — 그 글자 모양 대신 이름표 칸 글자 모양으로(11/06 사용자 요청: 기본 폰트와 같게)
                        lm = re.search(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', xml[c.start:c.end])
                        if lm:
                            base_char[target.start] = lm.group(1)
                    rep.filled.append(f"{_sq(c.text)} → {value[:40]}")
                targets = {e[0].start for e in edits}
                filled_at = {(e[0].row, e[0].col) for e in edits}
                for c in cells:  # '(회사)☎ / (H.P)☎'·'자본금      매출액'(쌍점 없는 칸 안 이름표, 11/18 봉평)
                    if c.start in targets:
                        continue
                    # 자리표시 '총 ○○명'(11/20 사용자 요청: 일반현황 '인력 구성현황 | 총 ○○명 / ※ 보유인력 내역서 별도첨부') = 종업원 수
                    left = by_pos.get((c.row, c.col - 1)) or next((o for o in cells if o.row == c.row and o.col + o.colspan == c.col), None)
                    staff_n = re.sub(r"명$", "", _value("종업원 수", vault) or "")
                    if staff_n and re.search(rf"총\s*{_PH}\s*명", c.text) and (
                            re.search(r"인력|직원|종업원|근로자", _sq(left.text) if left else "") or re.search(r"인력|직원|종업원", _sq(c.text))):
                        new_seg = _sub_t(xml[c.start:c.end], rf"(총\s*){_PH}(\s*명)", lambda mm: mm.group(1) + _mark(staff_n) + mm.group(2))
                        if new_seg != xml[c.start:c.end]:
                            edits.append((c, None, re.sub(r"<(?:[\w.-]+:)?linesegarray\b.*?</(?:[\w.-]+:)?linesegarray>", "", new_seg, flags=re.S)))
                            targets.add(c.start)
                            rep.filled.append(f"총 인원 → {staff_n}명")
                            continue
                    # '□ 주요연혁 <간략기재>' 아래 글머리만 있는 '○' 문단(같은 칸에 '□ 회사소개 / ○'도 있음, 11/20 사용자 지적 — 연혁이 빠짐)
                    # → 그 '○' 자리에 연혁을 한 줄씩('○ 2009. 09  설립'), 회사소개는 그대로
                    if vault.history and "연혁" in _sq(c.text):
                        seg = xml[c.start:c.end]
                        ps = _spans(seg, "p")
                        for i in range(len(ps) - 1):
                            head_t, next_t = _text(seg[ps[i][0]:ps[i][1]]), _text(seg[ps[i + 1][0]:ps[i + 1][1]])
                            if re.fullmatch(r"\s*[□■◇◆▣○●]?\s*(?:주\s*요\s*)?연\s*혁.{0,20}", head_t) and re.fullmatch(r"\s*[○●◦]\s*", next_t):
                                tmpl = seg[ps[i + 1][0]:ps[i + 1][1]]
                                bullet = next_t.strip()
                                open_tag = re.match(r"<(?:[\w.-]+:)?p\b[^>]*>", tmpl).group()
                                pre = re.match(r"<([\w.-]+:)?p\b", tmpl).group(1) or ""
                                ch = re.search(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', tmpl)
                                ch = ch.group(1) if ch else "0"
                                lines = [f"{_fmt_ymd(h.get('연월일'))}  {h.get('내용') or ''}".strip() for h in vault.history]
                                paras = "".join(f'{open_tag}<{pre}run charPrIDRef="{ch}"><{pre}t> {bullet} {_mark(ln)}</{pre}t></{pre}run></{pre}p>' for ln in lines)
                                seg = seg[:ps[i + 1][0]] + paras + seg[ps[i + 1][1]:]
                                edits.append((c, None, seg))
                                targets.add(c.start)
                                rep.filled.append(f"연혁 → {len(lines)}줄")
                                break
                        if c.start in targets:
                            continue
                    new_seg, done = _fill_marks(xml[c.start:c.end], vault)
                    if done:
                        edits.append((c, None, new_seg))
                        targets.add(c.start)
                        rep.filled += done
                for c in cells:  # 'TEL :      FAX :'처럼 칸 안에 이름표와 빈자리가 같이 있는 칸
                    if c.start in targets or c.start in col_heads or ":" not in c.text and "：" not in c.text:
                        continue  # 이름표 줄 칸('전화번호(회사) :')엔 값을 안 붙임 — 값은 아래 칸(11/23)
                    if _INLINE_RE.fullmatch(c.text.strip()) and (c.row, c.col + 1) in filled_at:
                        continue  # '전 화 :' 이름표만 있는 칸 — 값은 이미 오른쪽 칸에(같은 번호가 두 번 들어가지 않게)
                    new_seg, done = _fill_inline(xml[c.start:c.end], vault)
                    if done:
                        edits.append((c, None, new_seg))
                        rep.filled += done
                if chars is not None:
                    before = set(para_override)
                    _align_numbers(xml, [e for e in edits if tbl[0] <= e[0].start < tbl[1]], chars, para_override)
                    _align_right_cells(xml, [e for e in edits if tbl[0] <= e[0].start < tbl[1]], chars, para_override,
                                       (_value("회사명", vault), _value("대표자", vault)))
                    if len(colon_vals) >= 2:
                        # '소 속 : | 값 / 주 소 : | 값 …' 묶음(11/23 사용자 지적 — 값 칸이 원본부터 가운데 정렬이라 줄마다 시작 위치가 다르고,
                        # 세 줄로 나눈 주소도 줄마다 가운데로 모였음, '(인)' 줄만 왼쪽) — 값 칸은 모두 왼쪽 정렬(값은 ':' 옆에서 시작, 11/13 규칙).
                        # 앞서 정한 칸(신용평가등급 가운데·'(인)' 칸)은 그대로
                        for start, pid in colon_vals.items():
                            if start not in before and chars.align(pid) != "LEFT":
                                para_override[start] = chars.left_any(pid)
                if none_rule and tbl in none_tables and not any(tbl[0] <= e[0].start < tbl[1] for e in edits):
                    head = [c for c in cells if c.row == 0]
                    body = [c for c in cells if c.row > 0]
                    # '계 | __ | __' 합계 줄은 빼고 봄(11/18 사용자 제보 — 행정처분 내용 표 아래 '계' 줄 때문에 빈 표로 안 봐 '해당 없음'이 빠짐)
                    sums = {c.row for c in body if re.fullmatch(r"(?:합|소|총)?계", _sq(c.text))}
                    sums = {r for r in sums if all(c.blank or re.fullmatch(r"(?:합|소|총)?계", _sq(c.text))
                                                   for c in body if c.row == r)}
                    if sums and any(c.row not in sums for c in body):
                        body = [c for c in body if c.row not in sums]
                    if head and any(_sq(c.text) for c in head) and body and all(c.blank for c in body):
                        first = min(body, key=lambda c: (c.row, c.col))
                        # 머리에 용역명·사업명·공사명·계약명 칸이 있으면 그 열 첫 빈 줄에(11/18 사용자 요청: 행정처분 표 '용 역 명' 칸)
                        tcol = next((h.col for h in sorted(head, key=lambda h: h.col)
                                     if re.search(r"용역명|사업명|공사명|계약명|건명", _sq(h.text))), None)
                        if tcol is not None:
                            first = next((c for c in sorted(body, key=lambda c: c.row) if c.col == tcol), first)
                        elif sinindo:
                            # 신인도 서식은 첫 열(참여분야 등 구분 칸)엔 안 넣고 다음 칸에(11/20 사용자 요청 —
                            # '참여분야 | 성 명 | 처분기관 …' 기술자격정지 표에서 '해당 없음'이 참여분야 칸에 들어갔음 → 성명 칸)
                            lead = min(c.col for c in body)
                            first = next((c for c in sorted(body, key=lambda c: (c.row, c.col)) if c.col > lead), first)
                        edits.append((first, ["해당 없음"], False))
                        rep.filled.append("표가 비어 '해당 없음' 기재 — 해당 사항이 있으면 고칠 것")
                    elif head and any(_sq(c.text) for c in head) and body:
                        # 줄 이름표(임금체불·제재처분 …) 뒤 값 칸이 모두 빈 표 — 줄마다 첫 빈 칸에 '해당 없음'(11/12 당진 서식 10호 행정처분 확인서)
                        rows: dict[int, list[Cell]] = {}
                        for c in body:
                            rows.setdefault(c.row, []).append(c)
                        picks = []
                        for r in sorted(rows):
                            line = sorted(rows[r], key=lambda c: c.col)
                            blanks = [c for c in line if c.blank]
                            labels = [c for c in line if not c.blank]
                            if not blanks:
                                continue  # 머리글 줄
                            if not labels and r not in {c2.row + k for c2 in body if not c2.blank for k in range(c2.rowspan)}:
                                picks = []
                                break  # 이름표 없는 빈 줄 — 목록 표로 보고 손대지 않음
                            if labels and max(c.col for c in labels) > min(c.col for c in blanks):
                                picks = []
                                break  # 값이 이미 적힌 줄
                            picks.append(blanks[0])
                        if picks:
                            edits += [(c, ["해당 없음"], False) for c in picks]
                            rep.filled.append(f"표 {len(picks)}줄에 '해당 없음' 기재 — 해당 사항이 있으면 고칠 것")
            # 바깥 표 칸 고침이 안쪽 표 칸 고침을 감싸면(칸 안 빈자리 채우기 등) 바깥 쪽은 버림 — 안쪽 고침이 덮이지 않게(11/13)
            edits = [e for e in edits if not any(o is not e and e[0].start <= o[0].start and o[0].end <= e[0].end
                                                 and (o[0].start, o[0].end) != (e[0].start, e[0].end) for o in edits)]
            for cell, lines, keep in sorted(edits, key=lambda e: e[0].start, reverse=True):
                seg = xml[cell.start:cell.end]
                if lines is None:  # 칸 안 빈자리 채우기 — 바꾼 칸 그대로
                    xml = xml[:cell.start] + keep + xml[cell.end:]
                    continue
                if cell.start in valign:
                    seg = _set_valign(seg, valign[cell.start])
                if cell.start in hist_gap:
                    # 연월이 내용 첫 줄과 같은 높이에 오게 위 정렬, 칸 위·아래 여백 2mm씩(연혁 사이 4mm) — 이 칸만 따로 여백(hasMargin)
                    seg = _set_valign(seg, "TOP")
                    seg = re.sub(r'(<(?:[\w.-]+:)?tc\b[^>]*\bhasMargin=")\d(")', r"\g<1>1\2", seg, count=1)
                    seg = re.sub(r'(<(?:[\w.-]+:)?cellMargin\b[^>]*\btop=")\d+("[^>]*\bbottom=")\d+(")',
                                 rf"\g<1>{HIST_GAP}\g<2>{HIST_GAP}\3", seg, count=1)
                if cell.start in para_override:
                    seg = re.sub(r'(<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef=")\d+(")', rf"\g<1>{para_override[cell.start]}\2", seg, count=1)
                elif chars is not None and cell.start in rep.word_cells:
                    # 실적 표 글 칸 — 원래 문단의 내어쓰기(당진 −1.9cm)를 빼고 어절 단위 줄바꿈인 사본(넘친 줄이 안쪽에서 시작하지 않게, 11/12)
                    seg = re.sub(r'(<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef=")(\d+)(")',
                                 lambda m: m.group(1) + chars.no_indent(chars.left(m.group(2))) + m.group(3), seg, count=1)
                elif chars is not None:  # 양쪽·배분 정렬 칸은 왼쪽 정렬 사본으로 — 넘친 줄의 글자 사이가 벌어지지 않게
                    seg = re.sub(r'(<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef=")(\d+)(")', lambda m: m.group(1) + chars.left(m.group(2)) + m.group(3),
                                 seg, count=1)
                if cell.start in base_char:
                    seg = re.sub(r'(<(?:[\w.-]+:)?run\b[^>]*\bcharPrIDRef=")\d+(")', rf"\g<1>{base_char[cell.start]}\2", seg)
                char_id = None
                if chars is not None:
                    chars.cur_face, chars.cur_height = _label_face(xml, cell, chars)
                if chars is not None and len(lines) == 1 and not keep:
                    char_id, note = _fit_char(seg, lines[0], chars, one_line=cell.start in rep.one_line)
                    if note:
                        rep.filled.append(f"  ↳ '{lines[0][:20]}' {note}")
                elif chars is not None and cell.start in rep.one_line and lines and not keep:
                    # 사업기간 '2023.11.23~' / '2026.05.30' — 가장 긴 줄이 한 줄에 들어가게(11/12 사용자 요청: 줄일 거면 연도를 줄이기)
                    longest = max(lines, key=lambda x: _text_width(x, FILL_HEIGHT, 1.0))
                    char_id, note = _fit_char(seg, longest, chars, one_line=True)
                    if note:
                        rep.filled.append(f"  ↳ '{longest[:20]}' {note}")
                elif chars is not None:  # 여러 줄(연혁 등)도 11pt, 숫자·영문은 한글 글꼴로
                    run = re.search(r'<(?:[\w.-]+:)?run\b[^>]*charPrIDRef="(\d+)"', seg)
                    char_id = _fill_variant(chars, run.group(1) if run else "0")
                hist_para = None
                if chars is not None and cell.start in hist_at and lines:
                    # 연혁: 왼쪽 정렬, 둘째 줄은 날짜('2020.06  ') 뒤 내용 시작 위치에 맞춰 내어쓰기(11/11 사용자 요청)
                    sub = _spans(seg, "subList")
                    ps = _spans(seg, "p", *sub[0]) if sub else []
                    pm = re.search(r'<(?:[\w.-]+:)?p\b[^>]*\bparaPrIDRef="(\d+)"', seg[ps[0][0]:ps[0][1]]) if ps else None
                    dm = re.match(r"\S+\s+", lines[0])
                    if pm and dm:
                        width = int(round(sum(chars.char_width(char_id or "0", ch) for ch in dm.group(0))))
                        hist_para = chars.left_hang(pm.group(1), width)
                if chars is not None:
                    chars.cur_face, chars.cur_height = "", 0
                new = _set_cell(seg, lines, keep, char_id, hist_para)
                if cell.start in rep.split:
                    new = re.sub(r"\A<(?:[\w.-]+:)?tc\b", lambda m: m.group(0) + _SPLIT, new)
                xml = xml[:cell.start] + new + xml[cell.end:]
            xml = _fill_bond(xml, basis, rep, title)
            xml = _fill_notice_no_para(xml, no_text, rep, notice_no)
            xml = _plain_title(xml, title)
            if not sign_only:
                xml = _fill_quoted_title(xml, title, rep)
            xml = _fill_label_paragraphs(xml, vault, rep, chars, sign_only)
            xml = _fill_pledge_signer(xml, vault, rep)
            xml = _move_overflow_values(xml, chars, rep)
            xml = _apply_marks(xml, chars)
            if chars is not None:
                if vault.history:
                    first = f"{_fmt_ymd(vault.history[0].get('연월일'))}  {vault.history[0].get('내용') or ''}".strip()
                    xml = _split_long_tables(xml, chars, rep, escape(first))
                xml = _split_track_tables(xml, chars, rep, track_marks)
                xml = _keep_table_heights(before_fill, xml, chars, rep)
                xml = _drop_seal_tabs(orig_sec, xml, chars)  # 탭으로 띄운 줄이 넘치면 값 뒤 탭을 뺌(12/29)
                xml = restore_seals(orig_sec, xml, chars)  # 어긋난 '(인)'은 앞 빈칸으로 원래 자리에(11/27)
                xml = _shrink_seal_values(orig_sec, xml, chars)  # 빈칸이 모자라면 그 줄의 채운 값 글자를 줄여서(11/27)
                rep.seal_moved += seal_moves(orig_sec, xml, chars)  # 그래도 남은 줄은 알림(11/27 공통 검사)
                rep.seal_wrapped += seal_wraps(orig_sec, xml, chars)
                xml = xml.replace(_SPLIT, "")
                xml = _absorb_growth(orig_sec, xml, chars, rep)  # 값 때문에 늘어난 줄만큼 빈 줄을 뺌(12/23)
            data = _unstash_memos(xml, memos).encode("utf-8")
        out_entries[name] = data
    if chars is not None:
        rep.face = chars.used_face
    if chars is not None and chars.changed:  # 칸에 맞춰 줄인 글자 모양·가운데 정렬 문단 모양을 머리 정보에 더함
        out_entries["Contents/header.xml"] = chars.finish().encode("utf-8")
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dst, "w") as zout:
        for info in zin.infolist():
            ctype = zipfile.ZIP_STORED if info.filename == "mimetype" else zipfile.ZIP_DEFLATED
            zout.writestr(zipfile.ZipInfo(info.filename, date_time=info.date_time), out_entries[info.filename],
                          compress_type=ctype)
    return rep


def _fmt_ymd(v) -> str:
    if isinstance(v, (datetime, date)):
        return f"{v:%Y.%m.%d}"
    return str(v or "")[:10].replace("-", ".")
