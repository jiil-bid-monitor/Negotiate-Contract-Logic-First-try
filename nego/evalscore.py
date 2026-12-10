"""협상 계약 '제안서 평가결과(공개용)' 첨부 → 심사위원별·업체별 점수표 읽기 + 이상 점수 찾기.

2026-12-10 사용자 요청 — 심사위원과 업체 사이 비리(특정 업체만 비정상적으로 높게, 다른 업체는 터무니없이 낮게)를
잡아내려고 심사위원 점수 배점표를 모은다. 이 모듈은 판정하지 않고 '살펴볼 것'만 표시한다(근거 숫자와 함께).

읽는 모양(행안부 「지방자치단체 협상에 의한 계약 체결기준」 붙임 1 서식 — 2026-01 충남의병기념관 공개본으로 확인):
    □ 심사위원 : A          ← 심사위원마다 한 표
    평가부문* | 입찰참가 업체명 | 비고
                | A | B | C …   ← 업체 기호(익명) 또는 업체명
    사업이해도 및 기획 | 6 | 5 | …
    …
    합계 | 32 | 29 | …
    (붙임 2) 평가위원 명단: 연번 | 성명 | 소속   ← 위원 기호와 명단 순서가 같다는 보장은 없음

HWP는 칸마다 한 줄, HWPX는 한 줄에 ' | '로 이어져 나오므로 둘 다 낱말 목록으로 풀어서 읽는다.
"""

from __future__ import annotations

import re
import statistics as st
from dataclasses import dataclass, field

_NUM = re.compile(r"^-?\d+(?:\.\d+)?$")
_EVAL_HEAD = re.compile(r"(?:심사|평가)\s*위\s*원\s*(?:명)?\s*[❶-❿①-⑳\d]*\s*[:：]\s*(.+)$")
_CO_HEAD = re.compile(r"업\s*체\s*명|업\s*체|제안\s*사|참가\s*자")
_TOTAL = re.compile(r"^(?:합\s*계|총\s*점|계|소\s*계|총\s*계)(?:\(\d+(?:\.\d+)?점?\))?$")
_CO_SLOT = re.compile(r"^(?:(?:제안사|제안업체|업체|참가업체|입찰자)\s*[A-Z0-9가-하]{1,2}|\d{4}-\d{1,2})$")
_STOP = re.compile(r"^(?:※|\(붙임|붙임\s*\d|\[붙임)")


@dataclass
class Sheet:
    """심사위원 한 명의 점수표."""
    evaluator: str
    companies: list[str]
    items: list[tuple[str, list[float]]] = field(default_factory=list)   # (평가 항목, 업체별 점수)
    total: list[float] | None = None                                     # 합계 줄(없으면 None)

    def totals(self) -> list[float]:
        if self.total is not None:
            return self.total
        return [round(sum(v[i] for _, v in self.items), 3) for i in range(len(self.companies))]


@dataclass
class EvalDoc:
    title: str = ""
    sheets: list[Sheet] = field(default_factory=list)
    roster: list[dict] = field(default_factory=list)     # [{연번, 성명, 소속}]
    problems: list[str] = field(default_factory=list)

    @property
    def companies(self) -> list[str]:
        return self.sheets[0].companies if self.sheets else []


def _tokens(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        for part in re.split(r"\s*\|\s*|\t", line):
            part = part.strip()
            if part:
                out.append(part)
    return out


def _read_sheet(evaluator: str, tokens: list[str], n_companies: int | None) -> tuple[Sheet | None, str]:
    """심사위원 머리 뒤 낱말들 → Sheet. 실패하면 (None, 이유)."""
    start = next((i for i, t in enumerate(tokens) if _CO_HEAD.search(t)), None)
    if start is None:
        return None, f"심사위원 {evaluator}: '업체명' 머리를 못 찾음"
    j = start + 1
    if j < len(tokens) and tokens[j] == "비고":
        j += 1
    companies: list[str] = []
    while j < len(tokens) and not _NUM.match(tokens[j]):
        t = tokens[j]
        if n_companies and len(companies) >= n_companies:
            break
        # 업체 기호(A·가·1)·'제안사 1' 또는 짧은 업체명 — 평가 항목 이름이 시작되면 멈춤
        if companies and len(t) > 2 and not n_companies and not _CO_SLOT.match(t):
            break
        companies.append(t)
        j += 1
    if n_companies and len(companies) > n_companies:
        companies = companies[:n_companies]
    # 업체 기호 뒤에 붙은 항목 이름 조각은 되돌림
    if not n_companies:
        while companies and len(companies[-1]) > 2 and not _CO_SLOT.match(companies[-1]):
            companies.pop()
            j -= 1
    n = len(companies)
    if n < 2:
        return None, f"심사위원 {evaluator}: 업체 칸을 못 읽음"
    sheet = Sheet(evaluator, companies)
    label: list[str] = []
    while j < len(tokens):
        t = tokens[j]
        if _STOP.match(t):
            break
        if _NUM.match(t):
            vals = tokens[j:j + n]
            if len(vals) < n or not all(_NUM.match(v) for v in vals):
                return None, f"심사위원 {evaluator}: '{' '.join(label)}' 줄의 점수 수가 업체 수({n})와 다름"
            name = " ".join(label).strip()
            nums = [float(v) for v in vals]
            if _TOTAL.match(name.replace(" ", "")) or _TOTAL.match(name):
                sheet.total = nums
            else:
                sheet.items.append((name or f"항목{len(sheet.items) + 1}", nums))
            label = []
            j += n
            continue
        label.append(t)
        j += 1
    if not sheet.items:
        return None, f"심사위원 {evaluator}: 평가 항목 줄이 없음"
    if sheet.total is not None:
        calc = [round(sum(v[i] for _, v in sheet.items), 3) for i in range(n)]
        bad = [sheet.companies[i] for i in range(n) if abs(calc[i] - sheet.total[i]) > 0.051]
        if bad:
            return sheet, f"심사위원 {evaluator}: 항목 합과 합계가 다른 업체 {', '.join(bad)}"
    return sheet, ""


def _read_roster(lines: list[str]) -> list[dict]:
    """(붙임 2) 평가위원 명단 — '연번 성명 소속 비고' 다음 번호·이름·소속."""
    toks = _tokens(lines)
    try:
        k = next(i for i, t in enumerate(toks) if t.replace(" ", "") in ("소속", "소속기관"))
    except StopIteration:
        return []
    j = k + 1
    if j < len(toks) and toks[j] == "비고":
        j += 1
    out: list[dict] = []
    while j + 2 < len(toks) + 1 and j < len(toks):
        if not re.fullmatch(r"\d{1,2}", toks[j]):
            break
        name = toks[j + 1] if j + 1 < len(toks) else ""
        org = toks[j + 2] if j + 2 < len(toks) and not re.fullmatch(r"\d{1,2}", toks[j + 2]) else ""
        out.append({"연번": int(toks[j]), "성명": name, "소속": org})
        j += 3 if org else 2
    return out


def parse(text: str, n_companies: int | None = None) -> EvalDoc:
    """평가결과 문서 → EvalDoc. 위원 블록 모양(_parse_blocks)을 먼저, 안 되면 줄 단위(parse_lines)."""
    if len(re.sub(r"\s", "", text or "")) < 40:
        return EvalDoc(problems=["스캔본(글이 없음 — 손글씨·그림) — 직접 확인"])
    a = _parse_blocks(text, n_companies)
    if len(a.sheets) >= 3 and not a.problems:
        return a
    b = parse_lines(text, n_companies)
    if n_companies and len(b.sheets) < 3:
        b2 = parse_lines(text, None)
        b = b2 if len(b2.sheets) > len(b.sheets) else b
    best = b if len(b.sheets) > len(a.sheets) else a
    best.title = best.title or a.title
    best.roster = best.roster or a.roster
    if not best.sheets:
        c = parse_matrix(text)
        if len(c.sheets) >= 3:
            c.title = c.title or a.title
            c.roster = c.roster or a.roster
            return c
        best.problems = b.problems + a.problems + c.problems
    return best


def _parse_blocks(text: str, n_companies: int | None = None) -> EvalDoc:
    """평가결과 문서 글 → EvalDoc. n_companies(참가 업체 수)를 알면 업체 칸 읽기가 더 정확함."""
    doc = EvalDoc()
    lines = text.splitlines()
    m = next((re.search(r"(.+?)\s*제안서\s*평가\s*결과", ln) for ln in lines if "평가결과" in ln.replace(" ", "")), None)
    if m:
        doc.title = m.group(1).strip()
    heads = [(i, _EVAL_HEAD.search(ln.strip())) for i, ln in enumerate(lines)]
    heads = [(i, h.group(1).strip()) for i, h in heads if h and not re.match(r"\d+\s*명", h.group(1).strip())]
    roster_at = next((i for i, ln in enumerate(lines) if re.search(r"붙임\s*2", ln) and i > (heads[-1][0] if heads else -1)), None)
    for k, (i, name) in enumerate(heads):
        end = heads[k + 1][0] if k + 1 < len(heads) else (roster_at if roster_at is not None else len(lines))
        sheet, problem = _read_sheet(name, _tokens(lines[i + 1:end]), n_companies)
        if sheet:
            doc.sheets.append(sheet)
        if problem:
            doc.problems.append(problem)
    if roster_at is not None:
        doc.roster = _read_roster(lines[roster_at:])
    if not heads:
        doc.problems.append("'심사위원 :' 머리를 못 찾음 — 다른 모양의 평가결과")
    if doc.sheets and len({tuple(s.companies) for s in doc.sheets}) > 1:
        doc.problems.append("심사위원마다 업체 칸이 다름")
    return doc




# ── 다른 모양의 표(줄 단위) ──────────────────────────────────
# 2026-12-10 실제 공개본 11건으로 본 모양:
#   ① 위원마다 블록 + '합계 n n n' 줄(PDF 한 줄에 점수가 이어짐 — 대전 국민안전체험관, 엘리베이터 등급표)
#   ② 위원 한 줄씩 'A 위원 | 68 | 70 …'(경남도립미술관 hwpx)
#   ③ 업체별 합계만('정성평가 65.75점 73.33점 …' — 위원별 점수 없음, 국립광주과학관)
_NUMTOK = re.compile(r"^-?\d+(?:\.\d+)?점?$")
_EVAL_ROW = re.compile(r"^(?:평가)?위원\s*[A-Za-z가-힣0-9①-⑳❶-❿]{1,3}$|^[A-Za-z가-힣①-⑳❶-❿]\s*위원$|^[A-Z]$|^위원\s*\d{1,2}$")


def _num_tail(line: str) -> tuple[str, list[float]]:
    toks = [t for t in re.split(r"\s*\|\s*|\s+", line.strip()) if t]
    nums: list[float] = []
    while toks and _NUMTOK.match(toks[-1]):
        nums.insert(0, float(toks.pop().rstrip("점")))
    return " ".join(toks), nums


def parse_lines(text: str, n_companies: int | None = None) -> EvalDoc:
    doc = EvalDoc()
    lines = [ln for ln in text.splitlines() if ln.strip()]
    rows = [(i,) + _num_tail(ln) for i, ln in enumerate(lines)]
    rows = [r for r in rows if len(r[2]) >= 2]
    if not rows:
        doc.problems.append("점수 줄을 못 찾음")
        return doc
    if n_companies is None:
        from collections import Counter
        n_companies = Counter(len(r[2]) for r in rows).most_common(1)[0][0]
    n = n_companies
    letters = [chr(65 + k) for k in range(n)]
    # ② 위원 한 줄씩
    ev_any = [r for r in rows if _EVAL_ROW.match(r[1].strip())]
    # '전체 합산 | 최저·최고 제외' 칸이 업체마다 짝인 표(R26BK01456318) — 각 업체의 전체 합산만(12/10 사용자)
    pairs = len(re.findall(r"전체\s*합산", text))
    if pairs >= 2 and re.search(r"최저\W*최고\s*제외|최고\W*최저\s*제외", text) and ev_any:
        k = pairs
        fixed = []
        for i, lab, v in ev_any:
            if len(v) == 2 * k:
                fixed.append((i, lab, v[0::2]))
            elif len(v) == k:          # 최고·최저로 빠진 위원 — 전체 합산 칸만 적혀 있음
                fixed.append((i, lab, v))
        if len(fixed) == len(ev_any) and len(fixed) >= 3:
            head = next((ln for ln in lines if "전체" not in ln and len(ln.split()) == k and
                         any(w in ln for w in ("(주)", "㈜", "주식회사", "(유)"))), "")
            names = head.split() if head else [chr(65 + j) for j in range(k)]
            for _, lab, v in fixed:
                doc.sheets.append(Sheet(lab.strip(), names, [], v))
            return doc
    if ev_any and len({len(r[2]) for r in ev_any}) > 1:
        doc.problems.append("위원 줄마다 점수 수가 다름(합산·최고최저 제외 칸이 섞인 표) — 직접 확인")
        return doc
    ev_rows = [r for r in ev_any if len(r[2]) == n]
    # 첫 칸이 배점이면(항목 n+1칸) 떼고 봄 — OCR 표 '경영상태 | 5 | 4.75 | …'
    rows = [(i, lab, v[1:]) if len(v) == n + 1 else (i, lab, v) for i, lab, v in rows]
    totals = [r for r in rows if _TOTAL.match(r[1].replace(" ", "").strip("|")) and len(r[2]) == n]
    if len(ev_rows) >= 3 and len(ev_rows) >= len(totals):
        for _, label, nums in ev_rows:
            doc.sheets.append(Sheet(label.strip(), letters, [], nums))
        return doc
    # ① 블록마다 '합계' 줄
    if len(totals) >= 3:
        prev = -1
        names = [(i, h.group(1).strip()) for i, ln in enumerate(lines) if (h := _EVAL_HEAD.search(ln.strip()))]
        for k, (i, _, nums) in enumerate(totals):
            items = [(lab.strip() or f"항목{j}", v) for j, (ii, lab, v) in enumerate(rows)
                     if prev < ii < i and len(v) == n and not _TOTAL.match(lab.replace(" ", ""))]
            name = next((nm for ii, nm in reversed(names) if prev < ii < i), f"위원{k + 1}")
            sh = Sheet(name, letters, items, nums)
            doc.sheets.append(sh)
            prev = i
        return doc
    if any("정성" in r[1] for r in rows):
        doc.problems.append("업체별 합계만 공개 — 위원별 점수 없음")
    else:
        doc.problems.append("위원별 점수 표를 못 찾음")
    return doc


# ── 위원·업체가 표의 줄·칸으로 놓인 표(2025 공개본 — 12/10 사용자가 올려 준 9건) ──────────
#   ⓐ 업체마다 블록 '업 체 명 : ㈜○○' + 칸 '평가위원1 … 7', 항목 줄마다 위원 점수(병영체험관)
#   ⓑ 업체 한 줄씩 '1 | 아이디시에스 | 총점 | 정량 | A … I | 평균'(IBK·정읍 집계표) — 위원 칸 =
#      뒤에 그 칸들의 '최고·최저 뺀 평균(또는 합)'이 오는 연속된 숫자 칸
#   ⓒ 위원 한 줄씩 '비공개 | 50.2 | 68.4 …', 업체명은 머리 줄(진주시 두 공고)
_CO_START = re.compile(r"^(?:㈜|\(주\)|주식회사|\(유\)|㈔|\(사\))")
_EVAL_LABEL = re.compile(r"^(?:[A-Z]|(?:평가)?위원\s*\d{1,2})$")


def _flat(text: str) -> list[str]:
    return [t for ln in text.splitlines() for t in re.split(r"\s*\|\s*|\s+", ln.strip()) if t]


def _company_names(parts: list[str]) -> list[str]:
    """'㈜에이아이 / 미디어 / ㈜프리다츠' → ['㈜에이아이미디어', '㈜프리다츠'] (칸 안에서 줄이 바뀐 업체명 잇기)."""
    out: list[str] = []
    for p in parts:
        if out and not _CO_START.match(p):
            out[-1] += p
        else:
            out.append(p)
    return out


def _by_company(per_co: dict[str, dict[str, list[float]]], evaluators: list[str], total_key: str | None) -> EvalDoc:
    """업체 → 항목 → 위원별 점수 를 위원별 Sheet로 뒤집음."""
    doc = EvalDoc()
    cos = list(per_co)
    for k, ev in enumerate(evaluators):
        items = [(item, [per_co[c][item][k] for c in cos]) for item in per_co[cos[0]] if item != total_key]
        total = [per_co[c][total_key][k] for c in cos] if total_key else None
        doc.sheets.append(Sheet(ev, cos, items, total))
    return doc


def _blocks_per_company(text: str) -> EvalDoc:
    lines = [ln.strip() for ln in text.splitlines()]
    heads = [(i, m.group(1).strip()) for i, ln in enumerate(lines) if (m := re.search(r"업\s*체\s*명\s*[:：]\s*(.+)$", ln))]
    if len(heads) < 2:
        return EvalDoc()
    per_co: dict[str, dict[str, list[float]]] = {}
    evaluators: list[str] = []
    total_key = None
    for k, (i, co) in enumerate(heads):
        toks = _flat("\n".join(lines[i + 1:heads[k + 1][0] if k + 1 < len(heads) else len(lines)]))
        evs = [t for t in toks if re.fullmatch(r"(?:평가)?위원\s*\d{1,2}|[A-Z]", t)]
        if len(evs) < 3:
            return EvalDoc()
        evaluators = evaluators or evs
        n = len(evaluators)
        j = max(idx for idx, t in enumerate(toks) if t in evs) + 1
        rows: dict[str, list[float]] = {}
        label: list[str] = []
        while j < len(toks):
            if _NUM.match(toks[j]):
                vals = toks[j:j + n]
                if len(vals) < n or not all(_NUM.match(v) for v in vals):
                    break
                name = "".join(label) or f"항목{len(rows) + 1}"
                rows[name] = [float(v) for v in vals]
                if _TOTAL.match(name):
                    total_key = name
                    break
                label = []
                j += n
                continue
            label.append(toks[j])
            j += 1
        if len(rows) < 2:
            return EvalDoc()
        per_co[co] = rows
    keys = list(next(iter(per_co.values())))
    if any(list(r) != keys for r in per_co.values()):
        return EvalDoc(problems=["업체마다 평가 항목이 다름 — 직접 확인"])
    return _by_company(per_co, evaluators, total_key)


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 0.051


def _rows_per_company(text: str) -> EvalDoc:
    toks = _flat(text)
    labels: list[str] = []
    start = 0
    for i, t in enumerate(toks):
        if _EVAL_LABEL.match(t):
            run = [t]
            for u in toks[i + 1:]:
                if _EVAL_LABEL.match(u):
                    run.append(u)
                else:
                    break
            if len(run) >= 3:
                labels, start = run, i + len(run)
                break
    n = len(labels)
    if n < 3:
        return EvalDoc()
    rows: list[tuple[str, list[float]]] = []
    name: list[str] = []
    j = start
    while j < len(toks):
        t = toks[j]
        if _STOP.match(t) or t.startswith("*") and rows:
            break
        if _NUM.match(t) and name:
            nums = []
            while j < len(toks) and _NUM.match(toks[j]):
                nums.append(float(toks[j]))
                j += 1
            nm = "".join(x for x in name if x != "-")
            name = []
            for s in range(0, len(nums) - n + 1):
                w = nums[s:s + n]
                tm = sorted(w)[1:-1]
                if min(w) <= 0 or max(w) / min(w) > 2.5:     # 총점·정량 칸이 섞인 자리
                    continue
                if any(_close(x, sum(tm) / len(tm)) or _close(x, sum(tm)) for x in nums[s + n:s + n + 4]):
                    rows.append((nm, w))
                    break
            continue
        if not _NUM.match(t):
            name.append(t)
        j += 1
    if len(rows) < 2:
        return EvalDoc()
    doc = EvalDoc()
    cos = [r[0] for r in rows]
    for k, ev in enumerate(labels):
        doc.sheets.append(Sheet(ev, cos, [], [r[1][k] for r in rows]))
    return doc


def _rows_per_evaluator(text: str) -> EvalDoc:
    toks = _flat(text)
    i = next((k for k, t in enumerate(toks) if t == "비공개"), None)
    if i is None:
        return EvalDoc()
    h = max((k for k in range(i) if re.search(r"^점$|평\s*점|대표사|업체", toks[k])), default=None)
    if h is None:
        return EvalDoc()
    head = [t for t in toks[h + 1:i] if not re.fullmatch(r"\(?(?:대표사명|평\s*점|점)\)?", t)]
    j, evals = i, []
    while j < len(toks) and toks[j] == "비공개":
        nums = []
        j += 1
        while j < len(toks) and _NUM.match(toks[j]):
            nums.append(float(toks[j]))
            j += 1
        evals.append(nums)
    n = len(evals[0]) if evals else 0
    if len(evals) < 3 or n < 2 or any(len(v) != n for v in evals):
        return EvalDoc()
    cos = _company_names(head)
    if len(cos) != n:
        cos = [chr(65 + k) for k in range(n)]
    doc = EvalDoc()
    for k, v in enumerate(evals):
        doc.sheets.append(Sheet(f"위원{k + 1}", cos, [], v))
    return doc


def parse_matrix(text: str) -> EvalDoc:
    for f in (_blocks_per_company, _rows_per_evaluator, _rows_per_company):
        d = f(text)
        if len(d.sheets) >= 3:
            return d
    return EvalDoc(problems=["위원·업체 표(줄·칸 모양)도 못 읽음"])


def from_rows(rows: list[dict]) -> EvalDoc:
    """사람이 옮겨 적은 점수 [{심사위원, 업체, 평가항목, 점수}] → EvalDoc(스캔본·손글씨 — 12/10 사용자가 직접 알려 줌).
    평가항목이 비었거나 '합계'면 그 위원의 합계, 아니면 항목 점수(합계가 없으면 항목 합)."""
    doc = EvalDoc()
    companies: list[str] = []
    evaluators: list[str] = []
    for r in rows:
        c, e = str(r["업체"]).strip(), str(r["심사위원"]).strip()
        if c not in companies:
            companies.append(c)
        if e not in evaluators:
            evaluators.append(e)
    for e in evaluators:
        mine = [r for r in rows if str(r["심사위원"]).strip() == e]
        items: dict[str, dict[str, float]] = {}
        total: dict[str, float] = {}
        for r in mine:
            item = str(r.get("평가항목") or "").strip()
            v = float(str(r["점수"]).replace(",", ""))
            if not item or _TOTAL.match(item.replace(" ", "")):
                total[str(r["업체"]).strip()] = v
            else:
                items.setdefault(item, {})[str(r["업체"]).strip()] = v
        sh = Sheet(e, companies, [(k, [v.get(c, 0.0) for c in companies]) for k, v in items.items()],
                   [total.get(c, float("nan")) for c in companies] if total else None)
        if sh.total and any(v != v for v in sh.total):
            doc.problems.append(f"심사위원 {e}: 합계가 빠진 업체 있음")
            continue
        doc.sheets.append(sh)
    return doc


# ── 집계·이상 점수 ────────────────────────────────────────────

def trimmed_mean(vals: list[float], trim: bool | None = None) -> float:
    """최고·최저 하나씩 뺀 평균(위원 5명 이상일 때 — 협상 계약 기준의 흔한 방식), 아니면 그냥 평균."""
    if (len(vals) >= 5 if trim is None else trim) and len(vals) >= 3:
        s = sorted(vals)[1:-1]
        return sum(s) / len(s)
    return sum(vals) / len(vals)


def final_scores(doc: EvalDoc, drop: int | None = None) -> list[float]:
    """업체별 정성 점수(최고·최저 뺀 평균). drop = 빼고 셀 심사위원 순서(빼도 원래 위원 수의 방식 그대로)."""
    trim = len(doc.sheets) >= 5
    sheets = [s for k, s in enumerate(doc.sheets) if k != drop]
    n = len(doc.companies)
    return [round(trimmed_mean([s.totals()[i] for s in sheets], trim), 3) for i in range(n)]


def _rank(vals: list[float]) -> list[int]:
    return [1 + sum(1 for w in vals if w > v) for v in vals]


def map_companies(doc: EvalDoc, bidders: list[dict]) -> tuple[dict[str, dict], str]:
    """익명 업체 기호 → 참가업체 행. bidders = [{name, tech, ...}].

    기술평가점수 = 정성(최고·최저 뺀 평균) + 정량 점수. 정성 점수 순위와 기술평가점수 순위를 맞추고,
    '기술평가점수 − 정성 점수'(정량 점수)가 업체마다 같으면 '확실', 다르면 '짐작'.
    """
    letters = doc.companies
    scored = [b for b in bidders if b.get("tech") is not None]
    if not letters or not scored:
        return {}, "기술평가점수 없음"
    if any(len(c) > 2 and not _CO_SLOT.match(c) for c in letters):     # 업체명이 그대로 적힌 표
        by_name = {re.sub(r"[\s(주)㈜주식회사]", "", b.get("name", "")): b for b in bidders}
        out = {c: by_name[k] for c in letters if (k := re.sub(r"[\s(주)㈜주식회사]", "", c)) in by_name}
        return out, "업체명" if len(out) == len(letters) else "업체명 일부"
    if len(scored) != len(letters):
        return {}, f"업체 수 다름(표 {len(letters)} · 기술점수 {len(scored)})"
    q = final_scores(doc)
    qa = sorted(range(len(letters)), key=lambda i: -q[i])
    tb = sorted(scored, key=lambda b: -b["tech"])
    out = {letters[i]: b for i, b in zip(qa, tb)}
    diffs = [round(b["tech"] - q[i], 2) for i, b in zip(qa, tb)]
    sure = max(diffs) - min(diffs) <= 0.05 and min(diffs) >= -0.05
    return out, ("확실" if sure else "짐작") + f"(정량 {min(diffs):g}~{max(diffs):g})"


def _std(vals: list[float]) -> float:
    return st.pstdev(vals) if len(vals) > 1 else 0.0


def within(doc: EvalDoc) -> list[list[float]]:
    """위원 e의 업체 c 점수가 그 위원이 '다른 업체들'에 준 점수에서 얼마나 떨어졌나 — (점수 − 다른 업체 평균) / 다른 업체 표준편차.
    표준편차는 0.5점 아래로는 안 내림(모든 업체에 같은 점수를 준 위원이 반 점만 달라도 튀지 않게)."""
    out = []
    for s in doc.sheets:
        t = s.totals()
        row = []
        for c in range(len(t)):
            rest = t[:c] + t[c + 1:]
            m, sd = sum(rest) / len(rest), max(_std(rest), 0.5)
            row.append((t[c] - m) / sd)
        out.append(row)
    return out


def anomalies(doc: EvalDoc, strong: float = 3.0, watch: float = 2.0) -> list[dict]:
    """한 위원이 여러 업체에 준 배점 경향에서 특정 업체만 튀게 높거나 낮은 배점 찾기(12/10 사용자).

    ① 위원 안: 그 업체 점수를 그 위원이 '다른 업체들'에 준 점수 분포와 비교 — '위원 안 이상 정도'(위 within).
       strong 이상이면 '주목', watch 이상이면 '살펴봄'.
    ② 다른 위원들의 같은 업체 이상 정도(중앙값·흩어짐)와 비교 — 이 위원 값이 다른 위원들 흩어짐의 2배 넘게 벗어날 때만
       (다들 비슷하게 튀게 줬으면 업체 자체가 뛰어나거나 모자란 것이라 뺌).
    업체가 셋 미만이면 위원 안 분포를 못 잡아 건너뜀. 그 위원을 빼면 1등이 바뀌는 경우도 표시. 판정이 아니라 살펴볼 후보.
    """
    sheets = doc.sheets
    n = len(doc.companies)
    if len(sheets) < 2 or n < 3:
        return []
    w = within(doc)
    tot = [s.totals() for s in sheets]
    base = final_scores(doc)
    winner = max(range(n), key=lambda i: base[i])
    out = []
    for e, s in enumerate(sheets):
        t = tot[e]
        without = final_scores(doc, drop=e) if len(sheets) >= 3 else base
        w2 = max(range(n), key=lambda i: without[i])
        ranks = _rank(t)
        for c in range(n):
            score = w[e][c]
            others = [w[o][c] for o in range(len(sheets)) if o != e]
            oth = st.median(others)
            kinds = []
            # 다른 위원들도 그 업체를 비슷하게 튀게 줬으면(업체 자체가 뛰어나거나 모자람) 빼고 봄 —
            # 이 위원 값이 다른 위원들 값의 흩어짐(중앙절대편차, 1 아래로는 안 내림)보다 2배 넘게 벗어날 때만
            spread = max(st.median(abs(v - oth) for v in others) * 1.4826, 1.0)
            apart = (score - oth) / spread
            if abs(score) >= watch and abs(apart) >= 2 and (apart > 0) == (score > 0):
                kinds.append(("주목 · " if abs(score) >= strong else "살펴봄 · ")
                             + ("특정 업체만 높게" if score > 0 else "특정 업체만 낮게"))
            if w2 != winner and c in (winner, w2) and ((c == winner) == (score > 0)):
                kinds.append("빼면 1등 바뀜")
            if not kinds:
                continue
            rest = t[:c] + t[c + 1:]
            out.append({
                "심사위원": s.evaluator, "업체": doc.companies[c], "구분": " · ".join(kinds),
                "위원 안 이상 정도": round(score, 2), "이 위원 점수": t[c],
                "이 위원의 다른 업체 평균": round(sum(rest) / len(rest), 2),
                "이 위원의 다른 업체 폭": round(_std(rest), 2),
                "다른 위원의 같은 업체 이상 정도(중간)": round(oth, 2),
                "다른 위원과 차이": round(apart, 2),
                "이 위원 순위": ranks[c], "다른 위원 순위(중간)": st.median(_rank(tot[o])[c] for o in range(len(sheets)) if o != e),
                "최종 1등": doc.companies[winner], "이 위원 빼면 1등": doc.companies[w2],
            })
    return sorted(out, key=lambda r: -abs(r["위원 안 이상 정도"]))
