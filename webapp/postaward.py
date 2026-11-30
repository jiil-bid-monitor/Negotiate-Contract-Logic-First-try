"""낙찰 후 서류 — 1단계: 낙찰 여부 확인 목록.

투찰 기록(bid_log.json)에 있는 공고와 사람이 직접 넣은 공고를 지켜보다가, 나라장터 낙찰현황에 낙찰자가 뜨면
지일이면 '낙찰', 다른 업체면 '다른 업체 낙찰'로 바꾼다. 매일 22시 밤 작업(bidnightly)이 부르고, 화면에서 바로 확인할 수도 있다.
개찰 1순위는 적격심사에서 바뀔 수 있어 쓰지 않는다 — 낙찰현황(심사 끝난 뒤 낙찰자)만 본다.

실측(2026-11-10): 낙찰현황은 공사·용역·물품 오퍼레이션이 따로, 공고 하나는 inqryDiv=4 + bidNtceNo.
개찰부터 낙찰 확정까지 20일 걸린 공사가 있어 GIVE_UP_DAYS를 넉넉히 둔다.
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from nego import fields as F
from nego.nodash import no_dash
from nego.region import sido_of

from . import xlsxfit

KST = timezone(timedelta(hours=9))
STATE_FILE = "postaward.json"
GIVE_UP_DAYS = 60  # 추가(개찰)한 뒤 이만큼 지나도 낙찰자가 없으면 '결과 없음'
WORKS = ("공사", "용역", "물품")
GROUPS = {"공사": "공사", "용역": "물품·용역", "물품": "물품·용역"}  # 화면·폴더 구분(사용자 결정 11/10)
_NO_RE = re.compile(r"^[A-Z0-9]{8,14}$")


def _now() -> datetime:
    return datetime.now(KST)


def _digits(text: Any) -> str:
    return re.sub(r"\D", "", str(text or ""))


def split_no(text: str) -> tuple[str, str]:
    """'R26BK01800345-000' → (번호, 차수). 차수가 없으면 ''."""
    raw = re.sub(r"\s", "", str(text or "")).upper()
    no, _, ord_ = raw.partition("-")
    if not _NO_RE.match(no):
        raise ValueError("공고번호 형식이 맞지 않습니다 (예: R26BK01800345-000)")
    return no, ord_[:3]


def group_of(work: str) -> str:
    return GROUPS.get(work or "", "업무 미확인")


# 표준틀이 만드는 서류(시험본 v4 탭 이름에서) — 틀이 정해지면 이 목록만 바꾼다. 서류 이름에 이 낱말이 있으면 '틀에 있음'
TEMPLATE_DOCS = ("공문", "착수계", "착공계", "준공계", "납품계", "완료계", "청구서", "조직도", "선임신고서", "보안각서", "재직증명서", "참여기술자")


# 단계별 제출서류(11/20 사용자 '첨부를 처음부터 끝까지 읽으라 했잖아' — 광양 조달청 공고서가 '제출서류 목록 못 찾음'이었음):
# 조달청 공고서는 '3-1. 제출서류' 아래 구분선(-----) 뒤에 '입찰참여 시 제출할 서류' / '적격(계약이행능력)심사 시 제출할 서류: …'
# 소제목 + ①② 항목으로 적어서 정량평가서의 제출서류 읽기(제목 바로 아래 목록)로는 안 읽혔음. 과업지시서는 '준공계 제출 시 … 제출하여야'.
_STAGE_HEAD = re.compile(r"^(?P<when>[^:：○]{2,30}?)\s*시\s*제출할\s*서류\s*[:：]?\s*(?P<rest>.*)$")
_STAGE_ITEM = re.compile(r"^(?:[①-⑳]|\d{1,2}\))\s*(?P<text>.+)$")
_STAGE_SENT = re.compile(r"(?P<when>착수|착공|준공|납품|완료|기성)\S*\s*제출\s*시")


def stage_docs(text: str) -> list[tuple[str, str]]:
    """[(언제, 서류)] — '○○ 시 제출할 서류' 소제목 아래 ①·1) 항목('1) 제출서류 : …'은 그 값), 항목이 없으면 바로 다음 짧은 줄.
    과업지시서의 '준공계 제출 시에는 …을 제출하여야 한다' 같은 문장도(그 문장 그대로)."""
    lines = [ln.strip() for ln in text.splitlines()]
    out: list[tuple[str, str]] = []
    for i, ln in enumerate(lines):
        m = _STAGE_HEAD.match(ln)
        if not m:
            continue
        when, items, short = re.sub(r"\s+", " ", m.group("when")).strip(" -·"), [], ""
        for s in lines[i + 1:i + 20]:
            if not s:
                continue
            if s in ("○", "●", "◦") or _STAGE_HEAD.match(s) or re.match(r"^\d+-\d+\.", s) or re.fullmatch(r"[-=_─━]+", s):
                break
            mi = _STAGE_ITEM.match(s)
            if mi:
                body = mi.group("text")
                kv = re.match(r"^제출서류\s*[:：]\s*(.+)$", body)
                if kv:
                    items.append(kv.group(1))
                elif not re.match(r"^(제출기한|제출방법|접수담당자|제출처)\s*[:：]", body):
                    items.append(body)
                continue
            if not items and not short and len(s) <= 30 and not s.startswith(("※", "*", "-")):
                short = s  # '단체표준인증 확인서류'
        out += [(when, x) for x in (items or ([short] if short else []))]
    for ln in lines:
        if _STAGE_SENT.search(ln) and re.search(r"제출하여야|제출한다|제출할 것", ln) and len(ln) <= 160:
            out.append((_STAGE_SENT.search(ln).group("when"), re.sub(r"^\s*(?:\d+\)|[가-하]\.|[①-⑳])\s*", "", ln)))
    return out


def required_docs(files: list[Path]) -> list[dict]:
    """첨부가 요구하는 제출서류 — 정량평가서의 제출서류 읽기(quantdocs.notice.read_submit_items) + 단계별 제출서류(stage_docs). 같은 이름은 한 번."""
    from quantdocs.notice import doc_text, read_submit_items

    out, seen = [], set()
    # 같은 문서가 한글·PDF로 함께 오면 한글 쪽을 먼저(PDF는 띄어쓰기가 흐트러짐)
    for f in sorted(files, key=lambda f: f.suffix.lower() == ".pdf"):
        if f.suffix.lower() not in (".hwp", ".hwpx", ".pdf", ".docx"):
            continue
        try:
            text = doc_text(f)
            items = read_submit_items(text, f.name, [])
        except Exception:  # noqa: BLE001 — 한 첨부를 못 읽어도 나머지로
            continue
        for when, body in stage_docs(text):
            name = re.sub(r"\s+", "", body)
            if name[:20] not in seen:
                seen.add(name[:20])
                out.append({"text": f"[{when} 시] {body}", "source": f.name, "covered": any(w in name for w in TEMPLATE_DOCS)})
        for it in items:
            name = re.sub(r"\s+", "", it.text)
            if not re.search(r"[가-힣A-Za-z]", name) or name[:20] in seen:  # 구분선 '-----', 한글·PDF 같은 줄
                continue
            seen.add(name[:20])
            out.append({"text": it.text, "source": f.name, "covered": any(w in name for w in TEMPLATE_DOCS)})
    return out


REISSUE_SHEET = "⚠새로발급"


def attachment_texts(files: list[Path]) -> list[str]:
    """첨부 문서 글(정량평가서와 같은 읽기). 못 읽는 첨부는 건너뜀."""
    from quantdocs.notice import doc_text

    out = []
    for f in files:
        if f.suffix.lower() in (".hwp", ".hwpx", ".pdf", ".docx"):
            try:
                out.append(doc_text(f))
            except Exception:  # noqa: BLE001
                continue
    return out


def company_docs_dir(company: str = "") -> Path | None:
    """그 회사 서류 폴더(회사서류_최신/지일·그리다 — 2026-11-26 나눔). company = 회사 이름, 비면 지일. 나누기 전이면 한 폴더."""
    from under100m.docs import LATEST
    from webapp.docexpiry import docs_dir

    root = docs_dir()
    sub = root / (company or "지일")
    d = sub if (sub / LATEST).is_dir() else root
    return d if d.is_dir() else None


def reissue_needed(texts: list[str], company_docs: Path | None) -> list[tuple[str, str]]:
    """첨부 글에 이름이 나온 '공고 때 새로 발급' 서류(under100m.docs.PER_NOTICE) — [(종류, 보유본 발급일 또는 '보유본 없음')].
    11/19 사용자: 낙찰 공고가 새로 발급할 서류를 요구하면 담당자가 여는 엑셀에 바로 보이게(서류_확인.txt만으론 아무도 안 봄)."""
    from under100m.docs import GRIDA_PREFIX, LIST_JSON, PER_NOTICE

    text = re.sub(r"\s+", "", " ".join(texts))
    # PER_NOTICE 낱말('납세증명' 등)은 국세·지방세가 함께 걸려 너무 넓음 — 어느 서류인지 가리는 꼴로 찾음(띄어쓰기 뺀 글)
    pattern = {"국세 납세증명서": r"국세.{0,12}(납세|완납)증명", "지방세 납세증명서": r"지방세.{0,12}(납세|완납)증명|(납세|완납)증명서?\(?[^)]{0,6}지방세",
               "4대보험 완납증명서": r"(4대|사회)보험.{0,12}완납", "4대보험 가입증명": r"(4대|사회)보험.{0,12}가입(증명|자명부)|가입자명부",
               "법인등기사항전부증명서": r"법인등기", "사업자등록증명": r"사업자등록증명"}
    try:
        records = json.loads((company_docs / LIST_JSON).read_text(encoding="utf-8")) if company_docs else []
    except (OSError, ValueError):
        records = []
    # 그리다 서류는 '(그리다) 국세 납세증명서'·'(그리다) 4대보험 가입증명(고용·산재)'처럼 앞머리·덧붙임이 있음(11/26) — 앞머리 떼고 앞부분으로 맞춤
    issued = {str(r.get("종류") or "").removeprefix(GRIDA_PREFIX).strip(): r.get("발급일") for r in records}

    def held(kind: str) -> str:
        return issued.get(kind) or next((d for k, d in issued.items() if k.startswith(kind) and d), "") or "보유본 없음"
    return [(kind, held(kind)) for kind in PER_NOTICE if re.search(pattern.get(kind, re.escape(kind)), text)]


def _has_sheet(xlsx: Path, name: str) -> bool:
    import zipfile
    from xml.sax.saxutils import escape
    try:
        return f'name="{escape(name)}"' in zipfile.ZipFile(xlsx).read("xl/workbook.xml").decode("utf-8")
    except (OSError, KeyError, zipfile.BadZipFile):
        return False


def add_reissue_sheet(xlsx: Path, rows: list[tuple[str, str]]) -> None:
    """기본사항 바로 뒤에 '⚠새로발급' 탭 — 공고문이 요구한 새로 발급할 서류와 보유본 날짜(인쇄 안 함)."""
    from .xlsxread import load_workbook
    from openpyxl.styles import Font, PatternFill

    wb = load_workbook(xlsx)
    if REISSUE_SHEET in wb.sheetnames:
        del wb[REISSUE_SHEET]
    ws = wb.create_sheet(REISSUE_SHEET, 1 if "기본사항" in wb.sheetnames else 0)
    ws.sheet_properties.tabColor = "FFC00000"
    ws["A1"] = "⚠ 공고문이 요구한 '새로 발급할 서류'. 제출 전에 새로 발급받으세요 (이 탭은 제출 안 함)"
    ws["A1"].font = Font(b=True, sz=12, color="FFC00000")
    ws["A3"], ws["B3"], ws["C3"] = "서류", "가지고 있는 것(발급일)", "할 일"
    for c in ("A3", "B3", "C3"):
        ws[c].font, ws[c].fill = Font(b=True), PatternFill("solid", fgColor="FFFCE4D6")
    for i, (kind, have) in enumerate(rows, 4):
        ws.cell(i, 1, kind), ws.cell(i, 2, have), ws.cell(i, 3, "공고문의 발급 기준(예: 공고일 이후 발급)을 확인해 새로 발급")
    ws.cell(len(rows) + 5, 1, "공고문에 서류 이름이 나와서 표시함(자동). 제출 요구인지는 공고문 원문과 대조")
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width, ws.column_dimensions["C"].width = 26, 24, 60
    wb.save(xlsx)
    xlsxfit.fit(xlsx)  # 넣은 값이 칸보다 길면 줄 높이·줄바꿈 맞춤(11/20 사용자 '글씨 잘림 없게')


# 착공·착수 표준틀 v5(차장님 확인 11/11) — 회사 정보가 들어 있어 저장소 밖 NAS 공유 폴더 '낙찰후서류/_표준틀' 한 곳에 둠
NAS_TEMPLATES = Path(r"\\jiilserver\jiil-webapp\낙찰후서류\_표준틀")


def template_dir(root: Path, company: str = "") -> Path:
    """표준틀 폴더 — POSTAWARD_TEMPLATE_DIR > NAS 공유 폴더(서버 PC도 여기서 읽어 틀을 따로 복사하지 않음, 11/11) > root/_표준틀(NAS 컨테이너 안).
    지일 말고 다른 회사(company = 회사 이름)는 그 안 <회사 이름>/ 폴더(2026-11-26 그리다 — 로고·회사 정보가 그 회사 것)."""
    env = os.environ.get("POSTAWARD_TEMPLATE_DIR", "").strip()
    for d in ([Path(env)] if env else []) + [NAS_TEMPLATES]:
        try:
            if d.is_dir():
                return d / company if company else d
        except OSError:  # 공유 폴더가 안 닿으면 다음 후보로
            pass
    return Path(root) / "_표준틀" / company if company else Path(root) / "_표준틀"


# 착수 틀은 물품·용역 하나(11/18 사용자 — 회사 원본은 물품·용역 서식이 같아 나눈 의미가 없음, 업무 칸으로 조직도 칸 이름만 바뀜)
START = ("표준틀_착수서류(물품·용역).xlsx", "2_착수", "착수서류.xlsx")
TEMPLATES = {"공사": ("표준틀_착공서류(공사).xlsx", "2_착공", "착공서류.xlsx"), "물품": START, "용역": START}
# 준공·청구 표준틀(11/18) — 업무 3개로 고름(공사 준공계 · 물품 납품계 · 용역 완료계, 폴더 구분 2개와 따로), 청구서는 공통.
# 기본사항 A열 이름으로 채움(틀마다 줄 위치가 달라도 코드 하나). 파란 칸(계약서 값)을 자동으로.
# 단계 폴더 이름도 업무대로 — 물품 3_납품, 용역 3_완료(11/20 사용자). 예전에 만든 3_준공 폴더는 그대로 씀(done_dir)
DONE_TEMPLATES = {"공사": ("표준틀_준공계.xlsx", "3_준공", "준공계.xlsx"),
                  "물품": ("표준틀_납품계.xlsx", "3_납품", "납품계.xlsx"),
                  "용역": ("표준틀_완료계.xlsx", "3_완료", "완료계.xlsx")}
DONE_DIRS = {"3_준공", "3_납품", "3_완료"}


def done_dir(folder: Path, work: str) -> str:
    """준공(납품·완료) 단계 폴더 이름 — 예전 폴더에 3_준공이 있으면 그것, 없으면 업무대로."""
    new = DONE_TEMPLATES[work][1]
    return "3_준공" if not (folder / new).exists() and (folder / "3_준공").exists() else new
CLAIM_TEMPLATE = ("표준틀_대금청구서.xlsx", "4_청구", "청구서.xlsx")
DONE_LABELS = {"to": ("수신자",), "title": ("공사명", "사업명", "용역명"), "amount": ("계약금액",), "total": ("준공금액",),
               "contract": ("계약년월일",), "start": ("착공년월일",), "due": ("준공예정년월일", "완료기한"),
               "gwiha": ("귀하", "귀하(재무관)"), "nap": ("납품서 붙임",)}
# 착공·착수서류 기본사항(담당자가 계약 때 채움) A열 이름 → 값 이름
FROM_START = {"계약건명": "title", "공사명": "title", "계약금액(금차)": "amount", "도급액": "amount", "준공금액(총액)": "total",
              "금액2": "total", "계약일": "contract", "착수일": "start", "착공일": "start", "준공예정일": "due", "수신": "gwiha"}

# 나라장터 계약정보(11/18 사용자 "붙여 줘") — 공고번호 → 계약과정통합공개(계약번호·계약일) → 계약정보 목록(등록일 기준 하루씩)에서
# 같은 공고·계약번호를 찾아 계약일·착수일·준공예정일·계약금액·담당부서. 찾은 건은 통합계약번호로 기억해 다음엔 한 번에.
# 실측(홍천 설계용역 R25TE02018742): 계약기관+담당부서 = 완료계 수신자, wbgnDate = 착수일. 날짜 칸은 inqryBgnDt(년월일시분).
CNTRCT_BASE_URL = "https://apis.data.go.kr/1230000/ao/CntrctInfoService"
CNTRCT_OPS = {"용역": "getCntrctInfoListServc", "공사": "getCntrctInfoListCnstwk", "물품": "getCntrctInfoListThng"}
INTG_BASE_URL = "https://apis.data.go.kr/1230000/ao/CntrctProcssIntgOpenService"
INTG_OP = "getCntrctProcssIntgOpenServc"
CONTRACT_SCAN_DAYS = 10  # 계약일부터 나라장터 등록일까지 며칠 걸릴 수 있음(홍천: 계약 3/12 → 등록 3/14)


def _date(text: Any) -> datetime | None:
    try:
        return datetime.strptime(str(text or "").strip()[:10], "%Y-%m-%d")
    except ValueError:
        return None


def _contract_info(row: dict) -> dict[str, str]:
    """postaward.json에 남길 계약 — 통합계약번호(다음 조회를 한 번에)·상세 주소·계약일(화면 단계 '착공·착수')."""
    d = _date(row.get("cntrctDate") or row.get("cntrctCnclsDate"))
    due = _date(row.get("thtmScmpltDate"))  # 준공(완료)예정일(물품 계약은 비어 있을 때가 많음)
    return {"no": str(row.get("untyCntrctNo") or ""), "url": str(row.get("cntrctDtlInfoUrl") or ""),
            "date": d.strftime("%Y-%m-%d") if d else "", "due": due.strftime("%Y-%m-%d") if due else "",
            # 변경계약 따라가기(11/20 사용자) — 금액·변경일이 바뀌면 준공·청구 서류 파란 칸을 고침
            "amount": _digits(row.get("thtmCntrctAmt") or row.get("totCntrctAmt")), "chg": str(row.get("chgDt") or "")[:16]}


def read_progress(xlsx: Path, label: str) -> str:
    """서류 기본사항에서 그 이름 칸(제출일·청구일)이 채워졌으면 'YYYY-MM-DD' — 담당자가 서류를 다 써서 낸 것으로 봄(11/20 사용자
    '착공·준공·청구는 사람이 확인하기 전엔 모름' → 서류 날짜로 단계). 수식·빈칸이면 ''."""
    from .xlsxread import load_workbook

    try:
        wb = load_workbook(xlsx, read_only=True)
    except Exception:  # noqa: BLE001 — 열려 있거나 깨진 파일은 다음에
        return ""
    try:  # 읽기 전용은 파일을 잡고 있음 — 꼭 닫아야 담당자가 그 파일을 저장할 수 있음
        if "기본사항" not in wb.sheetnames:
            return ""
        for row in wb["기본사항"].iter_rows(min_row=1, max_row=80, max_col=2, values_only=True):
            if str(row[0] or "").strip() == label:
                v = row[1]
                if isinstance(v, datetime):
                    return v.strftime("%Y-%m-%d")
                d = _date(v) if isinstance(v, str) and not v.startswith("=") else None
                return d.strftime("%Y-%m-%d") if d else ""
        return ""
    finally:
        wb.close()


def contract_values(row: dict, notice_inst: str = "") -> dict[str, Any]:
    """계약정보 한 줄 → 준공·청구 틀 값 이름. 빈 값은 뺌. notice_inst = 공고의 수요기관 이름 — 계약기관이 같은 기관이면
    (끝말이 같으면 — '전라남도 광양시' ↔ '전남광주통합특별시 광양시') 공고에 나온 이름을 씀(11/20 사용자 '공고 나온 대로')."""
    amt = lambda k: int(_digits(row.get(k)) or 0) or None  # noqa: E731
    inst, dept = str(row.get("cntrctInsttNm") or "").strip(), str(row.get("cntrctInsttChrgDeptNm") or "").strip()
    ni = (notice_inst or "").strip()
    if len(ni.split()) >= 2 and inst and inst != ni and inst.split()[-1] == ni.split()[-1]:  # 공고 이름이 '홍천군'처럼 짧으면 계약 이름 그대로
        inst = ni
    to = inst if dept and dept in inst else " ".join(x for x in (inst, dept) if x)  # 에코팜랜드: 기관 이름에 부서 이름이 이미 있음
    out = {"title": str(row.get("cntrctNm") or "").strip(), "amount": amt("thtmCntrctAmt"), "total": amt("totCntrctAmt"),
           "contract": _date(row.get("cntrctDate") or row.get("cntrctCnclsDate")), "start": _date(row.get("wbgnDate")),
           "due": _date(row.get("thtmScmpltDate")),
           # 조달청 대행 계약은 계약기관이 조달청 — 준공·납품 신고 수신은 수요기관이라 그대로 둠(공고의 수요기관)
           "to": "" if "조달청" in inst else to,
           # '○○ 귀하' — 계약기관 이름(홍천 실제 완료계 '강원특별자치도 홍천군 귀하'). 분임재무관 등은 담당자가 고침(11/18 사용자 '일단 적어두고')
           "gwiha": "" if "조달청" in inst else inst}
    return {k: v for k, v in out.items() if v not in (None, "")}


def find_contract(client: Any, no: str, work: str, own_bizno: str, known: str = "", since: str = "") -> dict | None:
    """공고의 나라장터 계약정보 한 줄(없으면 None — 아직 계약 전). known = 지난번 찾은 통합계약번호.
    since = 낙찰일 — 조달청이 대신 맺은 계약(계약번호 R…TA…)은 계약과정 통합공개에 안 나와 계약일을 몰라서, 그때는
    낙찰일부터 계약 목록을 봄(11/20 시험: 광양 교통안전체험관 낙찰 11/25 → 계약 11/26, 목록의 공고번호로 찾음)."""
    op = CNTRCT_OPS.get(work)
    if not op:
        return None
    if known:
        rows = client.fetch_all_pages(CNTRCT_BASE_URL, op, {"inqryDiv": "2", "untyCntrctNo": known}, "계약정보")
        if rows:
            return rows[-1]
    refs, days = set(), []
    for r in client.fetch_all_pages(INTG_BASE_URL, INTG_OP, {"inqryDiv": "1", "bidNtceNo": no}, "계약과정통합공개"):
        for entry in re.findall(r"\[([^\]]*)\]", str(r.get("cntrctInfoList") or "")):
            parts = entry.split("^")  # [순번^계약번호^계약명^계약기관^수요기관^방법^금액^계약일]
            if len(parts) >= 8:
                refs.add(parts[1].strip())
                if (d := _date(parts[7])) is not None:
                    days.append(d)
    refs.discard("")
    today = datetime.now()
    if not days and (d := _date(since)) is not None:
        # 계약일을 모름 — since(낙찰일, 또는 지난번까지 찾아본 다음 날 — check_contracts가 contractScan에 남김)부터 CONTRACT_SCAN_DAYS일
        days.append(d)
    if not days:
        return None
    own = _digits(own_bizno)
    dates = [min(days) + timedelta(days=n) for n in range(CONTRACT_SCAN_DAYS + 1)]
    dates = [d for d in dates if d <= today]  # 앞날 목록은 비어 있음

    def day_rows(d):
        day = d.strftime("%Y%m%d")
        return client.fetch_all_pages(CNTRCT_BASE_URL, op, {"inqryDiv": "1", "inqryBgnDt": day + "0000", "inqryEndDt": day + "2359"}, "계약정보")

    def mine(row):
        return (str(row.get("ntceNo") or "") == no or ({str(row.get("cntrctRefNo") or ""), str(row.get("dcsnCntrctNo") or "")} & refs))             and (not own or own in _digits(row.get("corpList")))

    # 하루 목록이 수천 건이라 하루씩 차례로 보면 15초 넘게 걸렸음(11/20 광양) — 4일씩 같이 받고, 앞날짜부터 확인
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        for i in range(0, len(dates), 4):
            for rows in pool.map(day_rows, dates[i:i + 4]):
                hit = next((r for r in rows if mine(r)), None)
                if hit:
                    return hit
    return None


DONE_NAMES = {"to": "수신자", "title": "건명", "amount": "계약금액", "total": "준공금액", "contract": "계약년월일",
              "start": "착공(착수)년월일", "due": "준공예정일(완료기한)", "gwiha": "귀하", "nap": "납품서 붙임"}


def _labels(xlsx: Path) -> set[str]:
    """기본사항 A열 이름들."""
    from .xlsxread import load_workbook

    ws = load_workbook(xlsx)["기본사항"]
    return {str(ws.cell(r, 1).value or "").strip() for r in range(1, ws.max_row + 1)}


def done_todo(xlsx: Path, auto: dict[str, str]) -> tuple[list[str], list[list[str]]]:
    """준공·청구 서류 기본사항에서 (빈 노랑·파랑 칸 이름 — 안내에 '비우면'·'때만'이 있는 칸은 뺌, [자동으로 채운 칸 이름, 값])."""
    from .xlsxread import load_workbook

    ws = load_workbook(xlsx)["기본사항"]
    names = {label: key for key, labels in DONE_LABELS.items() for label in labels}
    todo, filled = [], []
    for r in range(5, ws.max_row + 1):
        name, cell = str(ws.cell(r, 1).value or "").strip(), ws.cell(r, 2)
        if not name:
            continue
        if cell.value in (None, ""):
            hint = str(ws.cell(r, 3).value or "")
            if cell.fill.fgColor.rgb in (_YELLOW, _BLUE) and "비우면" not in hint and "때만" not in hint:
                todo.append(name)
        elif names.get(name) in auto and _key(cell.value) == auto[names[name]]:
            filled.append([name, f"{cell.value:,}" if isinstance(cell.value, int) else _key(cell.value)])
    return todo, filled


def start_values(xlsx: Path, auto: dict[str, str] | None = None) -> dict[str, Any]:
    """착공·착수서류 기본사항에서 담당자가 넣은 계약 값(빈 칸·수식, 웹앱이 넣은 값 그대로인 칸은 뺌 — auto = {행: 넣은 값})."""
    auto = auto or {}
    from .xlsxread import load_workbook

    ws = load_workbook(xlsx)["기본사항"]
    out: dict[str, Any] = {}
    for r in range(4, 22):
        key = FROM_START.get(str(ws.cell(r, 1).value or "").strip())
        val = ws.cell(r, 2).value
        if key and val not in (None, "") and not (isinstance(val, str) and val.startswith("=")) and auto.get(str(r)) != _key(val):
            out.setdefault(key, val)
    return out


def _key(value: Any) -> str:
    """같은 값인지 비교용 글(날짜·숫자 모양이 달라도)."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, float) and value == int(value):
        value = int(value)
    return "" if value is None else str(value).strip()


def fill_done(source: Path, target: Path, values: dict[str, Any], prev: dict[str, str]) -> tuple[dict[str, str], bool]:
    """준공·청구 틀(source)을 target에 복사해 기본사항의 이름이 맞는 칸(B열)에 값. target이 이미 있으면 그 파일에서
    빈 칸·틀 기본 수식·지난번 자동 값 그대로인 칸만 씀 —
    담당자가 고친 칸은 안 건드림. (이번에 자동으로 둔 값 {값 이름: 글}, 파일을 바꿨는지)."""
    from .xlsxread import load_workbook

    from openpyxl.styles import PatternFill

    fresh = not target.exists()  # 처음(틀에서 복사) — 틀 기본값(예: 납품서 붙임 '예')도 자동 값으로 바꿈
    wb = load_workbook(source if fresh else target)
    ws = wb["기본사항"]
    names = {label: key for key, labels in DONE_LABELS.items() for label in labels}
    done, changed = {}, False
    for r in range(1, ws.max_row + 1):
        key = names.get(str(ws.cell(r, 1).value or "").strip())
        if not key or values.get(key) in (None, ""):
            continue
        cell, new = ws.cell(r, 2), values[key]
        cur = cell.value
        if not (fresh or cur in (None, "") or (isinstance(cur, str) and cur.startswith("=")) or _key(cur) == prev.get(key)):
            continue  # 담당자가 고친 값
        if _key(cur) != _key(new) or (isinstance(cur, str) and cur.startswith("=")):
            cell.value, changed = new, True
            if cell.fill.fgColor.rgb == _YELLOW:  # 노란 칸(계약일 등 — 보통 담당자가 적음)을 자동으로 채웠으면 파랑으로(11/18 사용자)
                cell.fill = PatternFill("solid", fgColor=_BLUE)
        done[key] = _key(new)
    if changed or fresh:
        target.parent.mkdir(parents=True, exist_ok=True)
        wb.save(target)
        xlsxfit.fit(target)  # 넣은 값이 칸보다 길면 줄 높이·줄바꿈 맞춤(11/20 사용자 '글씨 잘림 없게')
    return done, changed


_SITE = re.compile(r"공\s*사\s*(?:위\s*치|장\s*소|현\s*장)\s*[:：]\s*([^\n]{4,60})")
_PERIOD = re.compile(r"(?:착\s*공|착\s*수|계\s*약)\s*일\s*(?:로\s*)?부\s*터\s*(\d{1,4})\s*일")
_LONG = re.compile(r"장\s*기\s*계\s*속\s*(?:계\s*약|공\s*사)")


SUMMARY = "공고정보_요약.pdf"


def write_summary(path: Path, key: str, v: dict, nf) -> bool:
    """공고문서/공고정보_요약.pdf — 1억 미만 폴더와 같은 모양(기본 정보 + 참가 자격·제출 서류·유의사항 원문, 11/11 사용자)."""
    from under100m.__main__ import read_docs
    from under100m.sections import find_sections
    from under100m.summary import won, write_award_summary_pdf

    win = v.get("winner") or {}
    amount = _digits(str(win.get("amount") or "").split(".")[0])
    rows = [("공고기관·수요기관", nf.institution or v.get("institution")), ("업무", nf.work_type or v.get("work")),
            ("계약방법", nf.contract_method), ("낙찰방법", nf.award_method), ("공고일", nf.posted),
            ("배정예산", won(nf.budget) if nf.budget and nf.budget >= 1000 else "비공개 또는 찾지 못함 — 공고문 확인"),
            ("면허제한", " / ".join(nf.licenses)),
            ("낙찰", f"{win.get('name') or '-'} · {won(int(amount))}" if amount else "아직 모름(낙찰 확인 전)")]
    docs = read_docs(nf.files)
    sections = find_sections([(f.name, text) for f, text in docs])
    return write_award_summary_pdf(path, key, nf.title, rows, sections, [f.name for f, _ in docs], datetime.now())


def basic_values(v: dict, title: str, institution: str, contract_method: str, texts: list[str]) -> tuple[dict, list[str]]:
    """기본사항 행 → (값, 출처) — 표준틀 v5 칸 위치(4 업무·5 발주기관·8 건명·11 계약 형태·12 금액·17 준공예정일 메모·21 공사위치).
    계약번호·계약일·수신·문서번호·인력은 계약 뒤에 정해지거나 사람이 고르는 값이라 비움. 돌려주는 줄 = 서류_확인.txt 안내."""
    work, gong = v.get("work", ""), v.get("work") == "공사"
    joined = "\n".join(texts)
    out: dict[int, tuple[Any, str]] = {}
    if work in WORKS:
        out[4] = (work, "나라장터 업무")
    if institution:
        out[5] = (institution, "나라장터 수요기관")
        out[6] = (institution, "나라장터 수요기관 — '○○ 귀하' 자리, 분임재무관 등으로 바꿔야 하면 고침")
    if title:
        out[8] = (title, "나라장터 공고명 — 계약서 건명과 대조")
    amount = _digits(str((v.get("winner") or {}).get("amount") or "").split(".")[0])
    if amount:
        out[12] = (int(amount), "나라장터 낙찰금액 — 계약금액과 대조")
    if not gong and ("장기" in contract_method or _LONG.search(joined)):
        out[11] = ("장기계속", "계약방법·공고문의 '장기계속' — 차수 금액 확인")
    site = _SITE.search(joined) if gong else None
    if site:
        out[21] = (site.group(1).strip(" ,."), "공고문 공사위치")
    notes = []
    period = _PERIOD.search(joined)
    if period:
        notes.append(f"준공예정일: 공고문에 '{re.sub(chr(10), ' ', period.group(0))}' — 계약일·착수일을 넣고 계산하세요")
    if not amount:
        notes.append("낙찰금액을 아직 모름 — 낙찰 확인 뒤 다시 만들거나 직접 넣으세요")
    # 착수서류엔 '해당 시' 서류가 없음 — 선임 서류는 업무 칸으로 하나(물품 = 현장대리인, 용역 = 용역 책임자, 11/19 차장님)
    for word, tab in (("안전관리자", "안전관리자 선임계"), ("품질관리자", "품질관리자 선임계")) if gong else ():
        if re.search(r"\s*".join(word), joined):
            notes.append(f"공고문에 '{word}'가 있음 — {tab} 탭도 제출할지 확인")
    return out, notes


def fill_basic(template: Path, target: Path, values: dict) -> None:
    """표준틀을 복사해 기본사항 B열에 값, C열에 '[자동] 출처'. 채운 칸은 하늘색(사람이 넣는 노란 칸과 구분)."""
    from .xlsxread import load_workbook
    from openpyxl.styles import PatternFill

    wb = load_workbook(template)
    ws = wb["기본사항"]
    blue = PatternFill("solid", fgColor="FFDDEBF7")
    for row, (value, source) in values.items():
        ws.cell(row, 2).value = value
        ws.cell(row, 2).fill = blue
        ws.cell(row, 3).value = no_dash(f"[자동] {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    wb.save(target)
    xlsxfit.fit(target)  # 넣은 값이 칸보다 길면 줄 높이·줄바꿈 맞춤(11/20 사용자 '글씨 잘림 없게')


# 적격심사 표준틀(11/16 — 공사·물품 × 추정가격 10억 미만/이상, 11/17 용역 = 지역·분야·금액별) → 0_적격심사/적격심사서류.xlsx.
# 기본사항 A열 이름으로 칸을 찾음(틀이 바뀌어 줄이 밀려도 맞게). 틀의 칸 색: 파랑 = 공고·개찰 값(여기서 채움), 노랑 = 담당자.
QUAL_DOC = "적격심사서류.xlsx"
QUAL_LABELS = {"no": ("입찰공고번호", "입찰등록번호", "관리번호"), "title": ("공사명", "입찰 대상 물품명", "용역명"),
               "institution": ("수요기관",), "basis": ("기초금액",),
               "opening": ("입찰일시",), "bid": ("입찰금액",), "planned": ("예정가격",), "a": ("A값",), "posted": ("입찰공고일",),
               "est": ("추정가격",), "classno": ("정부물품 분류번호",), "qty": ("수량",), "site": ("공사현장 시·군",),
               "trade": ("업종",), "rate": ("업종평가비율(%)",), "to": ("수신(발주기관)", "수신"), "kind": ("업종 구분", "업종구분")}
# 종합공사업(건설산업기본법) — 그 밖(실내건축·정보통신·전기·소방 등)은 '전문·그밖'
GENERAL_TRADES = ("토목공사업", "건축공사업", "토목건축공사업", "산업환경설비공사업", "조경공사업")
_YELLOW = "FFFFF4C2"
_BLUE = "FFDDEBF7"  # 준공·청구 틀 파란 칸(계약서 값)
# 기본사항 C열(안내)이 비어 있으면 넣는 설명 — 틀에 안내가 없는 칸만
QUAL_NOTES = {"구매관리번호": "보통 비워서 냄(2023 강서구 실물모형 제출본도 빈칸) — 조달청 대행 공고처럼 공고문에 구매관리번호가 있을 때만 적음"}


def qual_template(templates: Path, work: str, estimate: float | None) -> Path | None:
    """업무·추정가격에 맞는 적격심사 표준틀. 금액을 모르면 10억 미만 틀."""
    kind = "공사" if work == "공사" else "물품" if work == "물품" else ""
    tier = "10억이상" if (estimate or 0) >= 1_000_000_000 else "10억미만"
    path = Path(templates) / f"표준틀_적격심사_{kind}_{tier}.xlsx"
    return path if kind and path.exists() else None


def service_template(templates: Path, sido: str | None, estimate: float | None, it: bool, procure: bool, sw: bool = False,
                     tech: bool = False, pq: bool = False) -> Path | None:
    """용역 틀 '표준틀_적격심사_용역_{지역}_{분야}_{금액}.xlsx' — 조달청 공고면 조달청 틀, 아니면 수요기관 시·도·분야·추정가격 구간.
    기술용역(나라장터 용역구분)은 행안부 예규 제393호 제2장의2 틀 — P.Q 공고면 PQ_, 아니면 기술_(학술연구는 나라장터가 안 가려 담당자가 바꿈).
    조달청 기술용역은 맞는 틀이 없어 None(조달청 틀은 일반용역 세부기준).
    분야: 정보통신 업종이면 정보통신, 아니면 SW 사업이면 SW 틀 먼저(경기 2~5억만 SW/일반이 따로), 없으면 일반.
    금액 구간은 이름의 'N억이상'·'N억미만'으로 읽음. 금액을 모르면 2억 미만으로. 맞는 틀이 없으면 None."""
    won = estimate or 0
    hits = []
    for p in sorted(Path(templates).glob("표준틀_적격심사_용역_*.xlsx")):
        region, *rest = p.stem.split("_")[3:]
        if tech:
            if procure or region != "행안부" or len(rest) != 2 or rest[0] != ("PQ" if pq else "기술"):
                continue
        elif procure:
            if region == "조달청":
                return p
            continue
        elif region != sido or len(rest) != 2 or ("정보통신" in rest[0]) != it:
            continue
        lo, hi = re.search(r"(\d+)억이상", rest[1]), re.search(r"(\d+)억미만", rest[1])
        if (lo or hi) and (not lo or won >= int(lo[1]) * 1e8) and (not hi or won < int(hi[1]) * 1e8):
            hits.append((("SW" in rest[0]) != sw, p))  # 원하는 분야(SW/일반)가 먼저
    return min(hits)[1] if hits else None


def fill_qual(template: Path, target: Path, values: dict[str, Any]) -> list[str]:
    """표준틀을 복사해 기본사항의 이름이 맞는 칸(B열)에 값. 채운 칸 이름을 돌려줌."""
    from .xlsxread import load_workbook

    wb = load_workbook(template)
    ws = wb["기본사항"]
    names = {label: key for key, labels in QUAL_LABELS.items() for label in labels}
    done = []
    for r in range(1, ws.max_row + 1):
        key = names.get(str(ws.cell(r, 1).value or "").strip())
        if key and values.get(key) not in (None, ""):
            ws.cell(r, 2).value = values[key]
            done.append(str(ws.cell(r, 1).value).strip())
        note = QUAL_NOTES.get(str(ws.cell(r, 1).value or "").strip())
        if note and not ws.cell(r, 3).value:
            ws.cell(r, 3).value = no_dash(note)
    target.parent.mkdir(parents=True, exist_ok=True)
    wb.save(target)
    xlsxfit.fit(target)  # 넣은 값이 칸보다 길면 줄 높이·줄바꿈 맞춤(11/20 사용자 '글씨 잘림 없게')
    return done


def qual_todo(xlsx: Path) -> tuple[list[str], list[list[str]]]:
    """적격심사서류 기본사항에서 (빈 노란 칸 이름 — 안내에 '비우면'·'때만'이 있는 선택 칸은 뺌, [파란 칸 이름, 값])."""
    from .xlsxread import load_workbook

    ws = load_workbook(xlsx)["기본사항"]
    labels = {label for group in QUAL_LABELS.values() for label in group}
    todo, auto = [], []
    for r in range(1, ws.max_row + 1):
        name, cell = str(ws.cell(r, 1).value or "").strip(), ws.cell(r, 2)
        if not name:
            continue
        if cell.value in (None, ""):
            hint = str(ws.cell(r, 3).value or "")
            if (cell.fill.fgColor.rgb == _YELLOW or name in labels) and "비우면" not in hint and "때만" not in hint:
                todo.append(name)
        elif name in labels:
            auto.append([name, f"{cell.value:,}" if isinstance(cell.value, int) else str(cell.value)])
    return todo, auto


# 서류 현황(화면 '서류 현황' 칸) — 단계 폴더마다 무엇이 만들어졌는지. 표준틀은 착공·착수만, 나머지는 샘플을 받은 뒤(11/11)
STAGE_NAME = {"0_적격심사": "적격심사", "1_계약": "계약", "2_착공": "착공", "2_착수": "착수", "3_준공": "준공", "3_납품": "납품", "3_완료": "완료", "4_청구": "청구"}
READY_STAGES = {"2_착공", "2_착수", "3_준공", "3_납품", "3_완료", "4_청구"}  # 표준틀이 있는 단계(3·4는 11/18)
# 기본사항에서 담당자가 꼭 넣을 칸(행 번호 — 이름은 A열에서 읽어 틀 이름이 바뀌어도 맞음). 공사는 21행 공사위치도
REQUIRED_ROWS = (6, 8, 9, 10, 12, 15, 16, 17, 18, 19, 20)


def share_path(path: Path | str) -> str:
    """화면에 보일 폴더 주소 — NAS 컨테이너(/work = \\\\jiilserver\\jiil-webapp)면 윈도우 탐색기에 붙여 넣을 수 있는 주소로."""
    s = str(path)
    return "\\\\jiilserver\\jiil-webapp\\" + s[len("/work/"):].replace("/", "\\") if s.startswith("/work/") else s


def project_path(v: dict, folder: Path, company: str = "") -> str:
    """적격심사 서류를 만든 공고부터 사업 폴더 주소(POSTAWARD_PROJECT_ROOT가 있을 때, 맞추는 일은 서버 PC awardsync — 11/30 사용자:
    NAS 웹앱 폴더는 개발자만 열 수 있음). 그리다는 그리다 서버 폴더. 없으면 ''."""
    from .awardsync import BID_DIR, GRIDA, GRIDA_PROJECT_ROOT, grida_target, in_project

    root = os.environ.get("POSTAWARD_PROJECT_ROOT", "").strip().rstrip("\\/")
    if not root or not in_project(folder):
        return ""
    if company != GRIDA:
        return "\\".join([root.replace("/", "\\"), BID_DIR, folder.name])
    groot = Path(os.environ.get("POSTAWARD_GRIDA_PROJECT_ROOT", "").strip() or GRIDA_PROJECT_ROOT)
    if groot.is_dir():
        return str(grida_target(groot, folder.name))
    # shortcut: NAS 웹앱은 그리다 서버 폴더를 못 봐서 올해 '[진행중]' 이름으로 어림 — 해를 넘긴 사업·'[진행완료]'로 옮긴 사업은 실제와 다름
    return "\\".join([str(groot).replace("/", "\\").rstrip("\\"), f"[진행중]_{_now().year}_공사진행_그리다", folder.name])


# 착수서류 인력 줄 이름(표준틀 build_v5 SWITCH와 같게 — 11/19, 조직도 칸 이름)
START_ROLES = {"물품": {1: "현장대리인", 3: "디자인·설계", 4: "제작·설치", 5: "공무·관리지원"},
               "용역": {1: "용역 책임자", 3: "기획", 4: "디자인", 5: "설계"}}


def sheet_todo(xlsx: Path, gong: bool) -> tuple[list[str], list[list[str]]]:
    """착공·착수서류 기본사항에서 (아직 빈 필수 칸 이름, [자동으로 채운 칸 이름, 값]). 숨긴 줄은 안 봄."""
    from .xlsxread import load_workbook

    ws = load_workbook(xlsx)["기본사항"]
    todo, auto = [], []
    for r in REQUIRED_ROWS + ((21,) if gong else ()):
        if ws.row_dimensions[r].hidden or not ws.cell(r, 1).value:
            continue
        if ws.cell(r, 2).value in (None, ""):
            todo.append(str(ws.cell(r, 1).value))
    # 인력 — 이름을 적은 사람은 9칸 전부(성명~주민등록번호·주소·입사일·연락처, 11/11 사용자 결정 — '빨간 칸만'·'주민번호·주소는 틀에 안 적음'(11/09)을 대체).
    # 필수 줄(공사 1, 착수 1·3~5)은 이름이 비어도 셈, 나머지(참여기술자·안전·품질관리자)는 이름을 적었을 때만
    heads = {c: str(ws.cell(23, c).value or "") for c in range(2, 11)}
    required = (1,) if gong else (1, 3, 4, 5)  # 참여기술자 줄은 인원이 공고마다 달라 이름을 적었을 때만(11/11 사용자)
    for n in range(1, 7):
        r = 23 + n
        if n not in required and ws.cell(r, 2).value in (None, ""):
            continue
        empty = [heads[c] or str(c) for c in range(2, 11) if ws.cell(r, c).value in (None, "")]
        if empty:
            label = str(ws.cell(r, 1).value or f"{n}번")
            if label.startswith("="):  # 착수 틀 v1.5: 이름표가 업무(B4)에 따라 바뀌는 수식 — 같은 표로 이름을 만듦(openpyxl은 계산 값을 모름)
                work = "물품" if ws.cell(4, 2).value == "물품" else "용역"
                label = f"{n} · {START_ROLES[work].get(n, '참여기술자')}"
            todo.append(f"{label}: " + "·".join(empty))
    for r in range(4, 22):
        if str(ws.cell(r, 3).value or "").startswith("[자동]") and ws.cell(r, 2).value not in (None, ""):
            value = ws.cell(r, 2).value
            auto.append([str(ws.cell(r, 1).value), f"{value:,}" if isinstance(value, int) else str(value)])
    return todo, auto


def lookup(client: Any, base_url: str, no: str, ord_: str, work: str) -> tuple[str, dict | None]:
    """낙찰현황에서 공고 하나의 낙찰자. (확인한 업무, 줄 또는 None). 업무를 모르면 공사·용역·물품 순으로."""
    for w in ([work] if work in WORKS else list(WORKS)):
        rows = client.fetch_all_pages(base_url, F.SCSBID_OPERATIONS[f"낙찰현황/{w}"],
                                      {"inqryDiv": "4", "bidNtceNo": no}, f"낙찰현황/{w}")
        rows = [r for r in rows if not ord_ or str(r.get("bidNtceOrd") or "") == ord_] or rows
        if rows:
            return w, max(rows, key=lambda r: str(r.get("bidNtceOrd") or ""))
    return work, None


_LOCKED = "열려 있어 채우지 못함"
LOST_DAYS = 30  # 탈락 폴더를 이만큼 두었다가 지움(11/25 사용자)
FIRST_READ = "폴더_안내.txt"


def first_read(work: str) -> str:
    """낙찰돼 처음 생긴 폴더에 넣는 안내(11/25 사용자 — 짧게, 회사 문서 말투)."""
    start = "2_착공" if work == "공사" else "2_착수"
    done = DONE_TEMPLATES[work][1] if work in DONE_TEMPLATES else "3_준공"
    return "\r\n".join([
        "[폴더 안내]", "", "낙찰된 공고의 서류를 보관하는 폴더입니다.", "",
        "1. 진행 순서",
        "  ① 웹앱 '낙찰 후 서류'에서 '계약 후 서류 만들기'를 눌러 주시기 바랍니다.",
        "  ② 만들어진 엑셀의 노란 칸을 작성해 주시기 바랍니다.",
        "  ③ 작성한 뒤 저장해 주시기 바랍니다.", "",
        "2. 폴더 구성",
        "  1_계약: 계약서", f"  {start}: {start[2:]} 서류", f"  {done}: {done[2:]} 서류", "  4_청구: 청구서", "  공고문서: 공고문", "",
        "3. 유의 사항",
        "  폴더 이름은 변경하지 않도록 주의해 주시기 바랍니다.",
        "  사업이 끝나면 해당 연도 프로젝트의 '실행완료' 폴더로 옮겨 주시기 바랍니다.", ""])


LOST_READ = "\r\n".join(["[폴더 안내]", "", "다른 업체가 낙찰된 공고의 폴더를 보관하는 곳입니다.",
                         f"옮겨진 날부터 {LOST_DAYS}일 뒤 자동으로 삭제됩니다.", "",
                         "보관이 필요한 파일은 그 전에 다른 곳에 복사해 주시기 바랍니다.", ""])


def _memo(path: Path, text: str) -> None:
    if not path.exists():
        path.write_bytes(text.encode("utf-8-sig"))  # 메모장에서 한글이 깨지지 않게


class PostAward:
    def __init__(self, data_dir: Path, bidlog=None, own_bizno: str = "", now=_now, company: str = ""):
        self._prog_cache: dict[str, tuple[float, str]] = {}
        self.company = company  # 회사 이름 — 비면 지일. 다른 회사는 표준틀·회사 서류를 그 회사 폴더에서(2026-11-26 그리다)
        self.path = Path(data_dir) / STATE_FILE
        self.bidlog = bidlog
        self.own = _digits(own_bizno)
        self.now = now
        self._lock = threading.Lock()
        self.root: Path | None = None  # 공고 폴더를 만드는 곳 — 낙찰되면 바로 폴더를 만듦(서버가 정함, 없으면 안 만듦)

    def _read(self) -> dict[str, dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, items: dict[str, dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def items(self) -> list[dict]:
        """화면용 — 공사 / 물품·용역 / 업무 미확인 순, 그 안에선 최근 추가 먼저."""
        order = {"공사": 0, "물품·용역": 1}
        opened, bids = self._opened(), self._bids()
        rows = [{**v, "group": group_of(v.get("work", "")), **({"progress": self._progress(v)} if v.get("folder") and not v.get("qualOnly") else {}),
                 **({"opening": opened[k]} if k in opened else {}),
                 **({"bid": bids.get(k) or bids.get(v.get("no", ""))} if bids.get(k) or bids.get(v.get("no", "")) else {})}
                for k, v in self._read().items() if not v.get("hidden")]
        return sorted(rows, key=lambda v: (order.get(v["group"], 2), v.get("added", "")), reverse=False)

    def _progress(self, v: dict) -> dict[str, str]:
        """착수(착공)·납품(준공·완료)·청구 서류의 제출일·청구일 — 파일 저장 시각이 같으면 지난번 값(목록을 자주 그려서)."""
        folder = Path(v["folder"])
        out = {}
        work = v.get("work", "")
        docs = []
        if work in TEMPLATES:
            _, st, doc = TEMPLATES[work]
            docs.append(("start", folder / st / doc, "제출일"))
        if work in DONE_TEMPLATES:
            docs.append(("done", folder / done_dir(folder, work) / DONE_TEMPLATES[work][2], "제출일"))
        docs.append(("claim", folder / CLAIM_TEMPLATE[1] / CLAIM_TEMPLATE[2], "청구일"))
        for k, f, label in docs:
            try:
                m = f.stat().st_mtime
            except OSError:
                continue
            hit = self._prog_cache.get(str(f))
            if not hit or hit[0] != m:
                hit = (m, read_progress(f, label))
                self._prog_cache[str(f)] = hit
            if hit[1]:
                out[k] = hit[1]
        return out

    def _opened(self) -> dict[str, dict]:
        """투찰 기록의 개찰 결과 중 지일 등수 — 낙찰자 확정 전에도 탈락·등수를 보이게(11/12 사용자 요청). 표시만, 상태는 안 바꿈."""
        out: dict[str, dict] = {}
        for e in (self.bidlog.entries() if self.bidlog is not None else []):  # 최근 기록 먼저 — 같은 공고는 첫 것만
            res = e.get("result") or {}
            own = res.get("own")
            if res.get("status") != "완료" or not own or not e.get("noticeNo"):
                continue
            o = {"rank": own.get("rank"), "underRank": own.get("underRank"), "bidders": res.get("bidderCount"),
                 "remark": own.get("remark") or "", "at": (e.get("openingAt") or "")[:10]}  # 개찰일 — 2등 기다림이 길어지는지(11/20)
            out.setdefault(f'{e["noticeNo"]}-{(e.get("noticeOrd") or "")[:3]}', o)
            out.setdefault(e["noticeNo"], o)
        return out

    def _bids(self) -> dict[str, dict]:
        """투찰 기록의 투찰금액·기록일(개찰 전 공고도) — 화면이 투찰내역과 같은 '공고 → 투찰금액 → 결과' 순서로 보이게(11/19)."""
        out: dict[str, dict] = {}
        for e in (self.bidlog.entries() if self.bidlog is not None else []):  # 최근 기록 먼저
            if not e.get("noticeNo") or not e.get("bid"):
                continue
            b = {"amount": e.get("bid"), "at": (e.get("recordedAt") or "")[:10], "method": e.get("contractMethod") or ""}
            out.setdefault(f'{e["noticeNo"]}-{(e.get("noticeOrd") or "")[:3]}', b)
            out.setdefault(e["noticeNo"], b)
        return out

    def _add(self, items: dict, no: str, ord_: str, **info) -> bool:
        key = f"{no}-{ord_}" if ord_ else no
        if key in items or (not ord_ and any(k.startswith(no + "-") for k in items)):
            for k, v in items.items():  # 목록에서 뺀 공고 — 번호를 직접 넣을 때만 되살림(투찰 기록으로는 안 올라옴)
                if info.get("source") == "직접 입력" and (k == key or (not ord_ and k.startswith(no + "-"))):
                    v.pop("hidden", None)
            return False
        items[key] = {"no": no, "ord": ord_, "status": "대기", "added": self.now().isoformat(timespec="seconds"), **info}
        return True

    def add(self, text: str, title: str = "", work: str = "") -> dict:
        """공고번호 직접 입력(협상·규격가격동시입찰도 여기로)."""
        no, ord_ = split_no(text)
        with self._lock:
            items = self._read()
            self._add(items, no, ord_, title=title[:200], work=work if work in WORKS else "", source="직접 입력")
            self._write(items)
        return items.get(f"{no}-{ord_}" if ord_ else no, {})

    def remove(self, key: str) -> None:
        with self._lock:
            items = self._read()
            if key in items:  # 지우면 투찰 기록에서 다시 올라와 숨김 표시만 남김(11/25 사용자)
                items[key]["hidden"] = True
            self._write(items)

    def sync_bidlog(self) -> int:
        """투찰 기록의 공고를 목록에 올림(이미 있으면 그대로). 올린 수."""
        if self.bidlog is None:
            return 0
        with self._lock:
            items = self._read()
            added = sum(self._add(items, e["noticeNo"], (e.get("noticeOrd") or "")[:3], title=e.get("title", ""),
                                  institution=e.get("institution", ""), work=e.get("workType", ""), source="투찰 기록",
                                  **({"private": True} if "수의" in (e.get("contractMethod") or "") else {}))
                        for e in self.bidlog.entries() if e.get("noticeNo"))
            self._write(items)
        return added

    @staticmethod
    def _folder_of(key: str, v: dict, root: Path) -> Path:
        if v.get("folder") and Path(v["folder"]).is_dir():
            return Path(v["folder"])  # 정정으로 공고명이 바뀌어도 쓰던 폴더 그대로
        name = re.sub(r'[\\/:*?"<>|\s]+', " ", f"{key}_{v.get('title') or ''}").strip()[:90].rstrip(" ._")
        return Path(root) / group_of(v.get("work", "")) / name

    def make_folder(self, key: str, root: Path, qual_only: bool = False) -> Path:
        """공고 폴더 — root/공사|물품·용역/번호-차수_공고명/ 아래 단계별 폴더. 이미 있으면 빈 폴더만 채우고 파일은 안 건드림.
        `qual_only`(낙찰 전 적격심사 단계)면 0_적격심사·공고문서만 — 나머지 단계는 낙찰 뒤에 더함."""
        with self._lock:
            items = self._read()
            v = items.get(key)
            if v is None:
                raise ValueError("목록에 없는 공고입니다")
            folder = self._folder_of(key, v, root)
            stages = ["0_적격심사", "1_계약", "2_착공" if v.get("work") == "공사" else "2_착수",
                      done_dir(folder, v["work"]) if v.get("work") in DONE_TEMPLATES else "3_준공", "4_청구", "공고문서"]
            if qual_only:
                stages = ["0_적격심사", "공고문서"]
            elif v.get("private"):  # 수의계약 — 적격심사 없이 바로 계약(11/12 사용자 결정)
                stages = stages[1:]
            for s in stages:
                (folder / s).mkdir(parents=True, exist_ok=True)
            v["folder"] = str(folder)
            v.pop("wonOnly", None)
            v["qualOnly"] = qual_only  # 화면: 낙찰되면 '계약 후 서류 만들기'를 다시 보임
            self._write(items)
        return folder

    def prepare(self, key: str, root: Path, fetch=None, templates: Path | None = None, qual_only: bool = False,
                contract_lookup=None, refetch: bool = False) -> tuple[Path, list[dict]]:
        """공고 폴더 만들기 — 나라장터에서 공고 정보·첨부를 받아(정량평가서와 같은 quantdocs.g2b.fetch_notice) 업무를 정하고,
        첨부는 공고문서/에 두고, 첨부가 요구하는 제출서류를 읽어 표준틀에 없는 것을 '서류_확인.txt'에 적는다.
        표준틀(templates, 기본 root/_표준틀)이 있으면 착공·착수서류를 복사해 기본사항을 채운다(시험판 11/11).
        refetch('서류 다시 만들기', 11/25)면 정정된 공고를 위해 첨부를 나라장터에서 다시 받음 — 내용이 바뀐 첨부는 예전 것 옆에 '_정정날짜'로."""
        import glob
        import shutil
        import tempfile
        import time

        started = time.time() - 120  # NAS 시계가 조금 달라도 이번에 만든 파일로 봄
        reissue: list[tuple[str, str]] = []
        new_docs: list[str] = []
        if fetch is None:
            from quantdocs.g2b import fetch_notice as fetch
        v = {**(self._read().get(key) or {})}
        if not v:
            raise ValueError("목록에 없는 공고입니다")
        # 이미 만든 폴더(적격심사 서류를 받은 공고 등)면 받아 둔 공고문서를 다시 씀 — 첨부를 또 받지 않게(11/20 사용자 '느림')
        old_docs = Path(v["folder"]) / "공고문서" if v.get("folder") else None
        reuse = [f for f in sorted(old_docs.iterdir()) if f.is_file() and f.name not in (SUMMARY, "서류_확인.txt") and not f.name.startswith("~$")]             if old_docs and old_docs.is_dir() else []
        with tempfile.TemporaryDirectory(prefix="postaward_") as tmp:
            nf = None
            if reuse and not refetch:
                try:
                    nf = fetch(key, Path(tmp), skip_files=True, work=v.get("work", ""), licenses=False)
                    nf.files = reuse
                except TypeError:  # skip_files를 모르는 fetch(시험용)
                    nf = None
            if nf is None:
                try:  # 업무를 알면 그것부터 찾음(공사·용역·물품 차례로 묻지 않게)
                    nf = fetch(key, Path(tmp), work=v.get("work", ""))
                except TypeError:
                    nf = fetch(key, Path(tmp))
            if refetch and reuse and (getattr(nf, "skipped", None) or not nf.files):
                nf.files = [*nf.files, *(f for f in reuse if f.name not in {x.name for x in nf.files})]  # 못 받은 첨부는 있던 것으로
            private = "수의" in (getattr(nf, "contract_method", "") or "")
            with self._lock:
                items = self._read()
                items[key]["private"] = private
                self._write(items)
            if private and qual_only:
                raise ValueError("수의계약 공고입니다. 적격심사 없이 바로 계약하므로 낙찰이 확인되면 '계약 후 서류 만들기'를 쓰세요")
            if nf.title:
                with self._lock:
                    items = self._read()
                    items[key].update(title=nf.title, institution=nf.institution or items[key].get("institution", ""),
                                      work=nf.work_type or items[key].get("work", ""), method=nf.award_method)
                    self._write(items)
            folder = self.make_folder(key, root, qual_only)
            docs = required_docs(nf.files)
            for f in nf.files:
                target = folder / "공고문서" / f.name
                if refetch and target != f and target.exists():
                    body = f.read_bytes()
                    if any(x.read_bytes() == body for x in (target, *target.parent.glob(f"{glob.escape(target.stem)}_정정*{target.suffix}"))):
                        continue
                    target = target.with_name(f"{target.stem}_정정{self.now():%Y%m%d_%H%M}{target.suffix}")
                if not target.exists():  # 담당자가 고쳤을 수 있어 덮어쓰지 않음
                    shutil.copyfile(f, target)
                    if refetch and reuse:
                        new_docs.append(target.name)
            tdir = Path(templates) if templates else template_dir(root, self.company)
            with self._lock:  # 서류 현황에서 착공·착수 값을 준공·청구로 옮길 때 같은 표준틀을 씀(시험 폴더엔 _표준틀이 없음)
                items = self._read(); items[key]["templates"] = str(tdir); self._write(items)
            basic = [] if private else self._fill_qual(key, folder, nf, tdir)
            basic += (["[적격심사] 낙찰 전 — 0_적격심사·공고문서만 만듦(계약·착공 서류는 낙찰 뒤 '계약 후 서류 만들기')"] if qual_only
                      else self._fill_both(key, folder, nf, tdir, contract_lookup))
            reissue = reissue_needed(attachment_texts(nf.files), company_docs_dir(self.company)) if nf.title else []
            if reissue:  # 이번에 만든 엑셀(적격심사서류·착공/착수서류 등)마다 '⚠새로발급' 탭 — 담당자가 고친 예전 파일은 안 건드림
                for x in folder.rglob("*.xlsx"):
                    if "공고문서" in x.parts or x.name.startswith("~$") or x.stat().st_mtime < started or _has_sheet(x, REISSUE_SHEET):
                        continue  # 이미 탭이 있는 파일(먼저 만든 적격심사서류 등)은 다시 안 건드림 — 다음 zip에 또 들어가지 않게(11/20)
                    try:
                        add_reissue_sheet(x, reissue)
                    except Exception as err:  # noqa: BLE001 — 탭을 못 넣어도 폴더·서류는 그대로
                        basic.append(f"[새로 발급] {x.name}에 탭을 넣지 못함({err.__class__.__name__})")
                basic.append("[새로 발급] 공고문이 요구: " + ", ".join(f"{k}({h})" for k, h in reissue) + " — 엑셀 '⚠새로발급' 탭")
            summary = folder / "공고문서" / SUMMARY
            if new_docs:
                basic.append(f"  정정된 첨부를 새로 받음: {', '.join(new_docs)} — 이미 만든 서류는 그대로이니 바뀐 내용을 확인하세요")
            if nf.title and (new_docs or not summary.exists()):
                try:
                    write_summary(summary, key, v, nf)
                except Exception as err:  # noqa: BLE001 — 요약을 못 만들어도 폴더·서류는 그대로
                    basic.append(f"[공고요약] {SUMMARY}를 만들지 못함({err.__class__.__name__})")
        lines = [f"⚠ 새로 발급 필요: {k} ({h if h.startswith('보유본') else '보유본 ' + h})" for k, h in reissue] + ([""] if reissue else [])  # 맨 위(11/19 사용자)
        # 받은 엑셀은 '보호된 보기'로 열려 수식 칸이 비어 보임 — 계산은 엑셀에 맡김(11/20 사용자: NAS에서 미리 계산하면 자원을 많이 씀)
        lines += ["※ 엑셀을 처음 열면 맨 위 노란 줄의 '편집 사용'을 누르세요 — 그래야 서식 칸(제목·건명·금액·점수)이 계산되어 보입니다.", ""]
        lines += [f"{key} {v.get('title') or nf.title} — 첨부에서 읽은 제출서류 (자동, 원문과 대조하세요)", ""]
        lines += basic + [""]
        if not nf.title:
            lines.append("나라장터에서 공고를 찾지 못해 첨부를 받지 못했습니다.")
        elif not docs:
            lines.append("첨부에서 '제출서류' 목록을 찾지 못했습니다 — 공고문을 직접 확인하세요.")
        for d in docs:
            lines.append(f"[{'틀에 있음' if d['covered'] else '틀에 없음 — 따로 준비'}] {d['text']}  ({d['source']})")
        lines += [""] + [f"첨부를 받지 못함: {s}" for s in nf.skipped]
        (folder / "공고문서" / "서류_확인.txt").write_text(no_dash("\n".join(lines)) + "\n", encoding="utf-8")
        with self._lock:
            items = self._read()
            items[key]["docs"] = {"found": len(docs), "missing": sum(not d["covered"] for d in docs), "files": len(nf.files)}
            # 서류 현황 화면용 — 첨부 제출서류(틀에 있음/없음)와 기본사항 안내(공고문 기간·해당 시 서류)
            items[key]["docList"] = [{"text": d["text"][:200], "covered": d["covered"], "source": d["source"]} for d in docs][:40]
            items[key]["notes"] = [n.strip() for n in basic if n.startswith("  ") and "직접 넣으세요" not in n]
            items[key]["reissue"] = [{"kind": k, "have": h} for k, h in reissue]
            self._write(items)
        return folder, docs

    def carry_start(self, key: str) -> bool:
        """담당자가 착공·착수서류를 고쳐 저장했으면 그 값을 준공·청구 서류 파란 칸으로 옮김 — '첨부 다시 받기'를 따로 누르지 않아도
        (11/20 사용자 '일 두 번 만들지 말고'). 착공·착수서류 저장 시각이 지난번과 같으면 안 함. 담당자가 고친 칸은 그대로(fill_done 규칙).
        shortcut: 사내 공유 폴더에서 막 고친 준공·청구 파일이 1분 맞추기 전이면 NAS 쪽이 더 새 파일이 되어 그 고침이 밀릴 수 있음 — 리빌드로 한 폴더가 되면 사라짐."""
        from types import SimpleNamespace

        v = self._read().get(key) or {}
        folder = Path(v["folder"]) if v.get("folder") else None
        if folder is None or v.get("qualOnly") or v.get("work") not in TEMPLATES or not v.get("templates"):
            return False
        _, stage0, doc0 = TEMPLATES[v["work"]]
        start = folder / stage0 / doc0
        if not start.exists() or not Path(v["templates"]).is_dir():
            return False
        mtime = round(start.stat().st_mtime, 1)
        if v.get("startMtime") == mtime:
            return False
        nf = SimpleNamespace(title=v.get("title", ""), institution=v.get("institution", ""), raw={})
        lines = self._fill_done(key, folder, nf, Path(v["templates"]), carry=True)
        if any(_LOCKED in x for x in lines):  # 준공·청구 엑셀이 열려 있음 — 다음에 현황을 열 때 다시
            return False
        with self._lock:
            items = self._read(); items[key]["startMtime"] = mtime; self._write(items)
        return True

    def status(self, key: str) -> dict:
        """서류 현황 — 단계 폴더마다 파일, 착공·착수서류의 빈 필수 칸·자동 칸, 첨부 제출서류, 확인할 것."""
        try:
            self.carry_start(key)
        except Exception:  # noqa: BLE001 — 옮기지 못해도 현황은 보임(파일이 열려 있는 등)
            pass
        v = self._read().get(key) or {}
        folder = Path(v["folder"]) if v.get("folder") else None
        if folder is None or not folder.is_dir():
            return {"folder": None}
        gong = v.get("work") == "공사"
        stages = []
        for d in sorted(p for p in folder.iterdir() if p.is_dir() and p.name in STAGE_NAME):
            files = sorted(f.name for f in d.iterdir() if f.is_file() and not f.name.startswith("~$"))
            stage = {"dir": d.name, "name": STAGE_NAME[d.name], "files": files, "ready": d.name in READY_STAGES}
            qual, done = d.name == "0_적격심사", d.name in DONE_DIRS | {"4_청구"}
            doc = d / (QUAL_DOC if qual else CLAIM_TEMPLATE[2] if d.name == "4_청구"
                       else DONE_TEMPLATES.get(v.get("work", ""), ("", "", "-"))[2] if done else TEMPLATES["공사" if gong else "용역"][2])
            if (qual or d.name in READY_STAGES) and doc.is_file():
                try:
                    stage["todo"], stage["auto"] = (qual_todo(doc) if qual else sheet_todo(doc, gong) if not done
                                                    else done_todo(doc, (v.get("autoFill") or {}).get(f"{d.name}/{doc.name}", {})))
                    stage["doc"] = doc.name
                except Exception as err:  # noqa: BLE001 — 엑셀이 열려 있거나 깨졌어도 나머지는 보임
                    stage["error"] = f"{doc.name}을 읽지 못함({err.__class__.__name__}) — 엑셀에서 닫고 다시 보세요"
            stages.append(stage)
        notice = folder / "공고문서"
        attach = sorted(f.name for f in notice.iterdir() if f.is_file()) if notice.is_dir() else []
        return {"folder": project_path(v, folder, self.company) or share_path(folder), "stages": stages, "attach": attach,
                "docList": v.get("docList") or [], "notes": v.get("notes") or [], "reissue": v.get("reissue") or []}

    def file(self, key: str, rel: str) -> Path:
        """공고 폴더 안 파일 하나(내려받기용). 폴더 밖을 가리키면 오류."""
        v = self._read().get(key) or {}
        if not v.get("folder"):
            raise ValueError("폴더를 아직 만들지 않은 공고입니다")
        folder = Path(v["folder"]).resolve()
        target = (folder / rel).resolve()
        if folder not in target.parents or not target.is_file():
            raise ValueError("파일을 찾지 못했습니다")
        return target

    def hwpx(self, key: str, rel: str) -> tuple[str, bytes]:
        """담당자가 저장한 엑셀 서류를 한글로(11/25 사용자) — (파일 이름, 내용)."""
        from webapp import hwpxout

        xlsx = self.file(key, rel)
        if xlsx.suffix.lower() != ".xlsx":
            raise ValueError("엑셀 서류만 한글로 바꿉니다")
        return xlsx.stem + ".hwpx", hwpxout.convert(xlsx)

    def zip(self, key: str, rel: str, since: float | None = None) -> tuple[str, bytes]:
        """단계 폴더 하나(rel이 비면 공고 폴더 전체 — 폴더 만들기 때 묶음, 11/17)를 zip으로 — (파일 이름, 내용). 폴더 밖·빈 폴더면 오류.
        since(초)를 주면 그 뒤에 바뀐 파일만 — 적격심사 서류를 받은 공고에서 낙찰 서류를 만들 때 더해진 것만(11/20 사용자 'zip 두 번 받지 않게')."""
        import io
        import zipfile

        v = self._read().get(key) or {}
        if not v.get("folder"):
            raise ValueError("폴더를 아직 만들지 않은 공고입니다")
        folder = Path(v["folder"]).resolve()
        target = (folder / rel).resolve() if rel else folder
        if (target != folder and folder not in target.parents) or not target.is_dir():
            raise ValueError("폴더를 찾지 못했습니다")
        files = [f for f in sorted(target.rglob("*")) if f.is_file() and not f.name.startswith(("~$", "."))  # '.awardsync' 같은 표시 파일 빼고
                 and (since is None or f.stat().st_mtime >= since)]
        if not files:
            raise ValueError("폴더가 비어 있습니다" if since is None else "새로 더해진 파일이 없습니다")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            # zip 안은 공고 폴더 이름 아래 — '_전체.zip'·'_추가.zip'을 같은 곳에 풀면 한 폴더로 합쳐짐(11/20 사용자)
            for f in files:
                z.write(f, f"{folder.name}/{f.relative_to(folder).as_posix()}")
        # 파일 이름도 폴더 이름(공고번호_공고명) — 받은 zip만 봐도 어느 공고인지(11/20 사용자)
        return f"{folder.name}_{STAGE_NAME.get(target.name, target.name) if rel else '추가' if since is not None else '전체'}.zip", buf.getvalue()

    def _fill_qual(self, key: str, folder: Path, nf, templates: Path) -> list[str]:
        """적격심사 표준틀을 0_적격심사에 복사하고 공고·투찰 기록 값을 채움. 이미 있으면 담당자 파일이라 그대로. 안내 줄을 돌려줌."""
        v = self._read().get(key) or {}
        target = folder / "0_적격심사" / QUAL_DOC
        if target.exists():
            return [f"[적격심사] 0_적격심사/{QUAL_DOC}가 이미 있어 그대로 둠(다시 채우려면 그 파일을 지우고 폴더 만들기)"]
        e = next((e for e in (self.bidlog.entries() if self.bidlog is not None else []) if e.get("noticeNo") == v.get("no")), {})
        res = e.get("result") or {}
        raw = getattr(nf, "raw", None) or {}

        def num(name):
            try:
                n = float(str(raw.get(name) or "").replace(",", ""))
            except ValueError:
                return None
            return (int(n) if n == int(n) else n) or None

        basis = e.get("basis") or getattr(nf, "budget", None)
        est = num("presmptPrce")  # 나라장터 추정가격 — 없으면 기초금액 ÷ 1.1로 틀만 고름
        # 물품 업종구분 — 낙찰방법 이름 끝 '(물품제조)'·'(물품구매)'로(모르면 틀 기본값 그대로)
        method = str(raw.get("sucsfbidMthdNm") or getattr(nf, "award_method", "") or "")
        goods_kind = "제조" if "제조" in method else "공급" if "구매" in method else None
        licenses = [re.sub(r"\s*[/(]\s*\d{4}\)?\s*$", "", name) for name in getattr(nf, "licenses", None) or []]
        service = v.get("work") == "용역"
        procure = "조달청" in str(raw.get("ntceInsttNm") or "")
        sido = next((s for s in (sido_of(str(raw.get(k) or "")) for k in ("dminsttNm", "ntceInsttNm")) if s), None) \
            or sido_of(nf.institution or v.get("institution"))
        tech = service and str(raw.get("srvceDivNm") or "").strip() == "기술용역"
        pq = str(raw.get("pqEvalYn") or "").upper() == "Y"
        if service:
            template = service_template(templates, sido, est or (basis / 1.1 if basis else None),
                                        any("정보통신" in n for n in licenses), procure,
                                        str(raw.get("swBizObjYn") or "").upper() == "Y" or any("소프트웨어" in n for n in licenses),
                                        tech, pq)
            if template is None:
                return [f"[적격심사] 용역 적격심사 표준틀 중 맞는 것이 없어 만들지 않음 — 용역구분 {raw.get('srvceDivNm') or '모름'}, "
                        f"조달청 공고 {'예' if procure else '아니오'}, 수요기관 시·도 {sido or '모름'}, "
                        f"추정가격 {f'{est:,.0f}원' if est else '모름'}(틀: 일반용역 강원·경기·경남·조달청 / 기술용역 행안부 — 조달청 기술용역 틀은 없음)"]
        else:
            template = qual_template(templates, v.get("work", ""), est or (basis / 1.1 if basis else None))
        if template is None:
            return [f"[적격심사] {v.get('work') or '업무 미확인'} 적격심사 표준틀이 {templates}에 없어 만들지 않음"]
        a = res.get("aValue") if res.get("aValue") is not None else e.get("aValue")
        done = fill_qual(template, target, {
            "no": key, "title": nf.title or v.get("title"), "institution": nf.institution or v.get("institution"), "basis": basis,
            "opening": (e.get("openingAt") or str(raw.get("opengDt") or ""))[:16], "bid": e.get("bid"), "planned": res.get("plannedPrice"),
            "a": round(a) if a else None, "posted": (nf.posted or "")[:10], "est": est,
            "classno": str(raw.get("dtilPrdctClsfcNo") or ""), "qty": " ".join(str(raw.get(k) or "").strip() for k in ("prdctQty", "prdctUnit")).strip(),
            "site": (str(raw.get("cnstrtsiteRgnNm") or "").split() or [""])[-1],
            "trade": licenses[0] if len(licenses) == 1 else None,  # 업종이 여럿이면 담당자가 고름
            "kind": goods_kind if v.get("work") == "물품" else None if service else
                    (("종합공사" if licenses[0].replace("·", "") in GENERAL_TRADES else "전문·그밖") if len(licenses) == 1 else None),
            # 발주기관 = 공고기관(조달청 대행이면 조달청) — 조달청 용역 틀은 기본값 '조달청장' 그대로
            "to": None if service and procure else str(raw.get("ntceInsttNm") or "") or nf.institution,
            "rate": num("indstrytyEvlRt")})
        return [f"[적격심사] 0_적격심사/{QUAL_DOC} ← {template.name} — 자동으로 채운 칸: " + ", ".join(done)] + \
            (["  용역 틀은 수요기관 시·도로 골랐음 — 공고문이 인용한 적격심사 세부기준(별표)과 틀 이름이 같은지 확인"] if service and not tech else []) +             ([f"  기술용역이라 행안부 예규 제393호 제2장의2 {'[별표 1] P.Q' if pq else '[별표 2] 기술용역'} 틀로 골랐음 — "
              "학술연구용역이면 학술 틀로 바꾸고, 공고문이 인용한 기준·별표와 같은지 확인"] if tech else []) + [
                "  제출일·작성자 등 노란 칸과 구매관리번호는 직접 넣으세요" + ("" if est else " — 추정가격을 못 받아 금액 구간 틀을 기초금액으로 골랐으니 대조")] +             (["  구매관리번호: " + QUAL_NOTES["구매관리번호"]] if v.get("work") == "물품" else [])

    def _fill_both(self, key: str, folder: Path, nf, templates: Path, contract_lookup) -> list[str]:
        cv, notes = self._contract(key, contract_lookup)
        return self._fill_template(key, folder, nf, templates, cv) + self._fill_done(key, folder, nf, templates, cv, notes)

    def _fill_template(self, key: str, folder: Path, nf, templates: Path, cv: dict | None = None) -> list[str]:
        """착공(공사)·착수(물품·용역)서류를 단계 폴더에 복사하고 기본사항을 채움. 이미 있으면 담당자 파일이라 그대로. 안내 줄을 돌려줌."""
        v = self._read().get(key) or {}
        work = v.get("work", "")
        if work not in TEMPLATES:
            return ["[기본사항] 업무(공사/물품/용역)를 몰라 착공·착수서류를 만들지 않음"]
        name, stage, doc = TEMPLATES[work]
        target = folder / stage / doc
        if target.exists():
            return [f"[기본사항] {stage}/{doc}가 이미 있어 그대로 둠(다시 채우려면 그 파일을 지우고 폴더 만들기)"]
        if not (templates / name).exists():
            return [f"[기본사항] 표준틀 '{name}'이 {templates}에 없어 만들지 않음"]
        from quantdocs.notice import doc_text

        texts = []
        for f in nf.files:
            if f.suffix.lower() in (".hwp", ".hwpx", ".pdf", ".docx"):
                try:
                    texts.append(doc_text(f))
                except Exception:  # noqa: BLE001 — 한 첨부를 못 읽어도 나머지로
                    pass
        values, notes = basic_values(v, nf.title or v.get("title", ""), nf.institution or v.get("institution", ""),
                                     nf.contract_method, texts)
        cv = cv or {}
        if cv.get("gwiha"):
            values[6] = (cv["gwiha"], "나라장터 계약기관 — '○○ 귀하' 자리, 분임재무관 등으로 바꿔야 하면 고침")
        raw = getattr(nf, "raw", None) or {}
        # 조달청이 대신 계약한 물품·용역 — 착수계는 조달청장에게(광양 물품 실제 착수계 2025-12, 11/20 사용자).
        # 공사 착공계는 확인한 실제 서류가 없어 그대로(수요기관)
        if work != "공사" and "조달청" in str(raw.get("ntceInsttNm") or ""):
            values[6] = ("조달청장", "조달청 대행 계약 — 착수계 수신은 조달청장")
        for row, k, what in ((15, "contract", "계약일"), (16, "start", "착수일"), (17, "due", "준공예정일")):
            if cv.get(k):  # 폴더 만들 때 나라장터에 계약이 이미 있으면 한 번에(11/18 사용자 — 두 번 받기는 비효율)
                values[row] = (cv[k], f"나라장터 계약정보 {what}")
        fill_basic(templates / name, target, values)
        with self._lock:
            items = self._read()
            items[key].setdefault("autoFill", {})[f"{stage}/{doc}"] = {str(r): _key(val) for r, (val, _) in values.items()}
            self._write(items)
        return ([f"[기본사항] {stage}/{doc} — 자동으로 채운 칸(하늘색): " + ", ".join(src.split(" — ")[0] for _, src in values.values()),
                 "  계약번호·" + ("" if cv.get("contract") else "계약일·착수일·") + "문서번호·제출일·인력은 직접 넣으세요"
                 + " — 수신(○○ 귀하)은 나라장터 기관 이름으로 넣어 둠, 분임재무관 등이면 고치세요"] + [f"  {n}" for n in notes])

    def _contract(self, key: str, contract_lookup) -> tuple[dict[str, Any], list[str]]:
        """나라장터 계약정보(계약 뒤에 생김) 한 번 조회 → (틀 값, 안내 줄). 착공·착수서류와 준공·청구 서류가 같이 씀(11/18)."""
        if contract_lookup is None:
            return {}, []
        v = self._read().get(key) or {}
        try:
            row = contract_lookup(v)
        except Exception as err:  # noqa: BLE001 — 나라장터가 안 돼도 나머지는 그대로
            return {}, [f"  나라장터 계약정보를 받지 못함({err.__class__.__name__}) — 날짜는 계약서 보고 노란 칸에 적으세요"]
        if not row:
            return {}, ["  나라장터 계약정보: 아직 계약이 등록되지 않음 — 계약일·착수일·준공예정일은 계약서 보고 노란 칸에 적으세요"]
        with self._lock:
            items = self._read()
            items[key]["contract"] = _contract_info(row)
            self._write(items)
        return contract_values(row, v.get("institution", "")), [f"  나라장터 계약정보 찾음(통합계약번호 {row.get('untyCntrctNo')}) — 계약일·착수일·준공예정일 등을 채움(파란 칸)"]

    def _fill_done(self, key: str, folder: Path, nf, templates: Path, cv: dict | None = None, contract_notes=None,
                   force: set[str] | frozenset = frozenset(), carry: bool = False) -> list[str]:
        """3_준공(준공계·납품계·완료계)·4_청구(청구서) 기본사항 파란 칸 — 공고·낙찰 값(수요기관·공고명·낙찰금액) <
        나라장터 계약정보(contract_lookup(공고) → 계약정보 한 줄: 계약일·착수일·준공예정일·금액·담당부서, 계약 뒤에 생김) <
        담당자가 착공·착수서류에 적은 값 순으로(11/18). 담당자가 고친 칸은 안 건드림. 안내 줄을 돌려줌.
        carry(서류 현황을 열 때)면 착공·착수서류에서 바뀐 값만 옮김 — 공고·낙찰 값으로 계약 값을 되돌리지 않게(11/25)."""
        v = self._read().get(key) or {}
        work = v.get("work", "")
        if work not in DONE_TEMPLATES:
            return ["[준공·청구] 업무(공사/물품/용역)를 몰라 준공·청구 서류를 만들지 않음"]
        raw = getattr(nf, "raw", None) or {}
        title = nf.title or v.get("title", "")
        inst = str(raw.get("dminsttNm") or "").strip() or nf.institution or v.get("institution", "")
        amount = _digits(str((v.get("winner") or {}).get("amount") or "").split(".")[0])
        values: dict[str, Any] = {"to": inst, "title": title, "amount": int(amount) if amount else None, "gwiha": inst}
        if work == "용역":  # 설계 용역이면 공문 붙임에 납품서(11/18 사용자)
            values["nap"] = "예" if "설계" in title else "아니오"
        lines = list(contract_notes or [])
        cv = cv or {}
        known = v.get("contract") or {}  # 지난번에 찾은 계약 — 이번에 나라장터를 못 봐도 낙찰금액으로 되돌아가지 않게
        values.update({k: x for k, x in (("amount", int(known["amount"]) if known.get("amount") else None),
                                         ("contract", _date(known.get("date"))), ("due", _date(known.get("due")))) if x})
        values.update(cv)
        _, stage0, doc0 = TEMPLATES.get(work, TEMPLATES["용역"])
        start = folder / stage0 / doc0
        got: dict[str, Any] = {}
        if start.exists():
            try:
                got = start_values(start, (v.get("autoFill") or {}).get(f"{stage0}/{doc0}"))
            except Exception as err:  # noqa: BLE001 — 착공·착수서류를 못 읽어도 나라장터 값으로
                lines.append(f"  {stage0}/{doc0}을 읽지 못함({err.__class__.__name__}) — 나라장터 값만 넣음")
        # 담당자가 착공·착수서류에 적은 값이 우선(계약서 보고 적음). 나라장터 계약정보와 다르면 알림(홍천: 계약일 하루·완료기한 다름)
        for k, val in got.items():
            if k in cv and k != "gwiha" and _key(cv[k]) != _key(val):
                lines.append(f"  확인: {DONE_NAMES[k]} — {stage0}/{doc0} '{_key(val)}', 나라장터 계약정보 '{_key(cv[k])}' (계약서로 확인)")
        # 변경계약이 들어온 뒤엔 착공·착수서류(원계약)에서 새로 고친 값만 — 안 고친 옛 금액이 새 계약 금액을 되돌리지 않게
        last = v.get("startGot") or {}
        if carry or v.get("changes"):
            got = {k: x for k, x in got.items() if _key(x) != last.get(k)}
        seen = {**last, **{k: _key(x) for k, x in got.items()}}
        if carry:
            values = {}
        values.update(got)
        values.update({k: cv[k] for k in force if cv.get(k) not in (None, "")})  # 변경계약 — 착수서류(원계약) 값보다 새 계약 값
        auto, head = dict(v.get("autoFill") or {}), []
        name0, _, doc0d = DONE_TEMPLATES[work]
        for name, stage, doc in ((name0, done_dir(folder, work), doc0d), CLAIM_TEMPLATE):
            rel = f"{stage}/{doc}"
            if not (templates / name).exists():
                head.append(f"[준공·청구] 표준틀 '{name}'이 {templates}에 없어 {rel}를 만들지 않음")
                continue
            try:
                done, _ = fill_done(templates / name, folder / stage / doc, values, auto.get(rel, {}))
            except PermissionError:
                head.append(f"[준공·청구] {rel}이 {_LOCKED} — 엑셀에서 닫고 '서류 다시 만들기'")
                continue
            auto[rel] = {**auto.get(rel, {}), **done}  # 이번에 안 넣은 칸의 자동 기록은 남김(지우면 '담당자가 고친 칸'으로 잘못 봄)
            kept = [DONE_NAMES[k] for k in values if values[k] not in (None, "") and k not in done
                    and any(lab in DONE_LABELS[k] for lab in _labels(folder / stage / doc))]
            head.append(f"[준공·청구] {rel} — 자동으로 채운 파란 칸: " + ", ".join(DONE_NAMES[k] for k in done)
                         + (f" · 담당자가 고친 칸은 그대로: {', '.join(kept)}" if kept else ""))
            if stage == CLAIM_TEMPLATE[1]:  # 11/16 회의 — 청구 때 추가되는 서류, 그때그때 발급이라 파일은 미리 넣지 않음
                head.append("  청구할 때 국세·지방세 완납증명서를 새로 발급해 같이 냄 (미리 넣어 두지 않음)")
        if got:
            lines.append(f"  {stage0}/{doc0}에 담당자가 적은 값이 있으면 그 값을 먼저 씀")
        with self._lock:
            items = self._read()
            items[key]["autoFill"] = auto
            if not any(_LOCKED in x for x in head):
                items[key]["startGot"] = seen
            self._write(items)
        return head + lines

    def check_contracts(self, contract_lookup) -> int:
        """낙찰한 공고의 계약이 나라장터 계약정보에 올라왔는지 — 올라오면 계약일을 남겨 화면 단계가 '착공·착수'로 넘어감(11/20 사용자).
        계약 등록 전엔 그대로(담당자에게 따로 알리지 않음). 찾은 공고 수."""
        if contract_lookup is None:
            return 0
        found = 0
        for key, v in self._read().items():
            if v.get("hidden"):
                continue
            if v.get("status") != "낙찰":
                continue
            if (v.get("contract") or {}).get("date"):
                self._follow_change(key, v, contract_lookup)
                continue
            try:
                row = contract_lookup(v)
            except Exception:  # noqa: BLE001 — 나라장터가 안 되면 다음 확인 때
                continue
            with self._lock:
                items = self._read()
                if row:
                    items[key]["contract"] = _contract_info(row)
                    items[key].pop("contractScan", None)
                    found += 1
                else:  # 못 찾음 — 다음엔 그다음 날부터(낙찰 뒤 늦게 맺은 계약도, 오래된 낙찰도 차례로 찾게, 오늘을 넘지 않음)
                    start = _date(v.get("contractScan") or (v.get("winner") or {}).get("date"))
                    if start is not None:
                        nxt = min(start + timedelta(days=CONTRACT_SCAN_DAYS + 1), datetime.now())
                        items[key]["contractScan"] = nxt.strftime("%Y-%m-%d")
                self._write(items)
        return found

    def _follow_change(self, key: str, v: dict, contract_lookup) -> bool:
        """계약이 올라온 공고 — 나라장터 계약정보를 다시 보고 계약금액·준공예정일이 바뀌었으면(변경계약) 남기고 준공·청구 서류
        파란 칸을 새 값으로(담당자가 고친 칸은 그대로), 서류_확인.txt에 한 줄(11/20 사용자 '변경계약도 자동으로')."""
        old = v.get("contract") or {}
        try:
            row = contract_lookup(v)
        except Exception:  # noqa: BLE001
            return False
        if not row:
            return False
        new = _contract_info(row)
        if "amount" not in old:  # 예전 기록 — 이번 값을 기준으로 남기기만
            with self._lock:
                items = self._read(); items[key]["contract"] = {**old, **new}; self._write(items)
            return False
        changed = {k: (old.get(k, ""), new[k]) for k in ("amount", "due") if new.get(k) and new[k] != old.get(k, "")}
        if not changed:
            return False
        today = datetime.now().strftime("%Y-%m-%d")
        say = {"amount": "계약금액", "due": "준공예정일"}
        fmt = lambda k, x: f"{int(x):,}원" if k == "amount" and x else (x or "-")  # noqa: E731
        line = f"변경계약 반영 {today}: " + ", ".join(f"{say[k]} {fmt(k, a)} → {fmt(k, b)}" for k, (a, b) in changed.items())
        with self._lock:
            items = self._read()
            items[key]["contract"] = {**old, **new}
            items[key].setdefault("changes", []).append({"at": today, **{k: b for k, (_, b) in changed.items()}})
            self._write(items)
        folder = Path(v["folder"]) if v.get("folder") else None
        if folder and folder.is_dir() and not v.get("qualOnly") and v.get("templates") and Path(v["templates"]).is_dir():
            from types import SimpleNamespace
            nf = SimpleNamespace(title=v.get("title", ""), institution=v.get("institution", ""), raw={})
            cv = contract_values(row, v.get("institution", ""))
            force = {"amount", "total"} if "amount" in changed else set()
            force |= {"due"} if "due" in changed else set()
            try:
                self._fill_done(key, folder, nf, Path(v["templates"]), cv, [f"  {line}"], force=force)
            except Exception:  # noqa: BLE001 — 서류를 못 고쳐도 계약 값은 남김
                line += " — 서류는 못 고침(파일이 열려 있으면 닫고 '서류 다시 만들기')"
            note = folder / "공고문서" / "서류_확인.txt"
            try:
                with note.open("a", encoding="utf-8") as f:
                    f.write("\n" + no_dash(line) + ". 준공·청구 서류 파란 칸을 새 값으로(직접 고친 칸은 그대로). 착수서류는 원계약 그대로.\n")
            except OSError:
                pass
        return True

    def check(self, client: Any, base_url: str, keys: list[str] | None = None) -> dict[str, int]:
        """'대기' 공고의 낙찰자를 확인. keys를 주면 그 공고만(상태와 상관없이 다시)."""
        now = self.now()
        out = {"won": 0, "lost": 0, "waiting": 0, "gaveUp": 0}
        with self._lock:
            items = self._read()
            for key, v in items.items():
                if keys is not None and key not in keys:
                    continue
                if keys is None and (v.get("status") != "대기" or v.get("hidden")):
                    continue
                work, row = lookup(client, base_url, v["no"], v.get("ord", ""), v.get("work", ""))
                v["checkedAt"] = now.isoformat(timespec="seconds")
                if row:
                    mine = bool(self.own) and _digits(row.get("bidwinnrBizno")) == self.own
                    v.update(work=work, status="낙찰" if mine else "다른 업체 낙찰",
                             winner={"name": row.get("bidwinnrNm") or "", "amount": row.get("sucsfbidAmt") or "",
                                     "rate": row.get("sucsfbidRate") or "", "date": row.get("fnlSucsfDate") or ""})
                    v["title"] = v.get("title") or row.get("bidNtceNm") or ""
                    v["institution"] = v.get("institution") or row.get("dminsttNm") or ""
                    out["won" if mine else "lost"] += 1
                elif now - datetime.fromisoformat(v["added"]) > timedelta(days=GIVE_UP_DAYS):
                    v["status"] = "결과 없음"
                    out["gaveUp"] += 1
                else:
                    out["waiting"] += 1
            self._write(items)
        self.archive_lost()
        self.purge_lost()
        self.open_won()
        return out

    def open_won(self) -> int:
        """낙찰된 공고의 폴더를 바로 만듦(11/25 사용자 '낙찰이 됐을 때 폴더가 생기도록') — 1_계약 + 폴더_안내.txt. 사업 폴더로는
        적격심사 서류(0_적격심사)부터 맞추므로(awardsync) 이때 사내 공유에도 생김. 서류는 '계약 후 서류 만들기' 때. 만든 수."""
        made = 0
        for key, v in self._read().items():
            if self.root is None or v.get("status") != "낙찰" or v.get("hidden") or v.get("wonAt") or v.get("work") not in WORKS:
                continue
            folder = self._folder_of(key, v, self.root)
            try:
                back = Path(v["lostFolder"]) if v.get("lostFolder") else None
                if back is not None and back.is_dir() and not folder.exists():  # 판정이 뒤집혀 낙찰됨 — 탈락에서 되살림
                    folder.parent.mkdir(parents=True, exist_ok=True)
                    back.rename(folder)
                (folder / "1_계약").mkdir(parents=True, exist_ok=True)
                _memo(folder / FIRST_READ, first_read(v["work"]))
            except OSError:  # 공유 폴더가 안 보임 등 — 다음 확인 때
                continue
            with self._lock:
                items = self._read()
                if key not in items:
                    continue
                x = items[key]
                if not x.get("folder"):  # 서류를 아직 안 만든 폴더 — '계약 후 서류 만들기'를 그대로 보임
                    x["qualOnly"] = True
                    x["wonOnly"] = True
                x.update(folder=str(folder), wonAt=self.now().isoformat(timespec="seconds"))
                x.pop("lostFolder", None); x.pop("lostAt", None)
                self._write(items)
            made += 1
        return made

    def purge_lost(self) -> int:
        """탈락 폴더로 옮긴 지 30일이 지난 것을 지움(11/25 사용자). 웹앱이 옮긴 것(lostAt)이고 '탈락' 폴더 바로 아래일 때만. 지운 수."""
        import shutil

        from .awardsync import LOST_DIR

        gone = 0
        for key, v in self._read().items():
            folder = Path(v["lostFolder"]) if v.get("lostFolder") else None
            if folder is None or not v.get("lostAt") or folder.parent.name != LOST_DIR:
                continue
            if self.now() - datetime.fromisoformat(v["lostAt"]) < timedelta(days=LOST_DAYS) or folder.is_symlink():
                continue
            try:
                if folder.is_dir():
                    shutil.rmtree(folder)
            except OSError:  # 열려 있음 — 다음 확인 때 이어서
                continue
            with self._lock:
                items = self._read()
                if key in items:
                    items[key]["lostFolder"] = ""
                    items[key]["lostGone"] = self.now().isoformat(timespec="seconds")
                    self._write(items)
            gone += 1
        return gone

    def archive_lost(self) -> int:
        """적격심사 서류까지 만들었는데 다른 업체가 낙찰된 공고의 폴더를 탈락으로 옮김(11/25 사용자 '탈락하면 폴더가 사라지게').
        30일 동안은 되살릴 수 있게 둠(purge_lost). 계약 서류까지 만든 폴더는 안 건드림. 옮긴 수."""
        from .awardsync import LOST_DIR, free_path

        moved = 0
        for key, v in self._read().items():
            folder = Path(v["folder"]) if v.get("folder") else None
            if v.get("status") != "다른 업체 낙찰" or "lostFolder" in v or not v.get("qualOnly") or folder is None or not folder.is_dir():
                continue
            try:
                lost = folder.parent.parent / LOST_DIR
                lost.mkdir(exist_ok=True)
                _memo(lost / FIRST_READ, LOST_READ)
                to = free_path(lost / folder.name)
                folder.rename(to)  # 같은 드라이브 — 열려 있으면 통째로 실패(반만 옮겨지지 않게 shutil.move 안 씀)
            except OSError:  # 엑셀에서 열려 있음 — 다음 확인 때
                continue
            with self._lock:
                items = self._read()
                if key in items:
                    items[key].pop("folder", None)
                    items[key].update(lostFolder=str(to), lostAt=self.now().isoformat(timespec="seconds"))
                    self._write(items)
            moved += 1
        return moved


def selfcheck() -> None:
    """가짜 낙찰현황 응답으로 목록·판정 확인(tests/test_postaward.py, python -m webapp.postaward)."""
    import tempfile

    class _Log:
        def entries(self):
            return [{"noticeNo": "R26BK00000001", "noticeOrd": "000", "title": "A 공사", "workType": "공사"},
                    {"noticeNo": "R26BK00000002", "noticeOrd": "000", "title": "B 물품", "workType": "물품",
                     "result": {"status": "완료", "bidderCount": 422, "own": {"rank": None, "underRank": -108, "remark": "낙찰하한선 미달"}}}]

    class _Client:
        def fetch_all_pages(self, url, op, params, label):
            if params["bidNtceNo"] == "R26BK00000001" and op.endswith("Cnstwk"):
                return [{"bidNtceOrd": "000", "bidwinnrBizno": "206-86-36338", "bidwinnrNm": "(주)지일"}]
            if params["bidNtceNo"] == "R26BK00000003" and op.endswith("Servc"):
                return [{"bidNtceOrd": "000", "bidwinnrBizno": "1112233333", "bidwinnrNm": "다른곳"}]
            return []

    with tempfile.TemporaryDirectory() as d:
        pa = PostAward(Path(d), _Log(), "2068636338")
        assert pa.sync_bidlog() == 2 and pa.sync_bidlog() == 0
        pa.add("R26BK00000003-000")
        r = pa.check(_Client(), "u")
        assert r == {"won": 1, "lost": 1, "waiting": 1, "gaveUp": 0}, r
        by = {v["no"]: v for v in pa.items()}
        assert by["R26BK00000001"]["status"] == "낙찰" and by["R26BK00000001"]["group"] == "공사"
        assert by["R26BK00000003"]["status"] == "다른 업체 낙찰" and by["R26BK00000003"]["group"] == "물품·용역"
        assert by["R26BK00000002"]["status"] == "대기"
        assert by["R26BK00000002"]["opening"]["underRank"] == -108 and "opening" not in by["R26BK00000001"]
        f = pa.make_folder("R26BK00000001-000", Path(d) / "out")
        assert f.parent.name == "공사" and (f / "2_착공").is_dir(), f
        f = pa.make_folder("R26BK00000003-000", Path(d) / "out")
        assert f.parent.name == "물품·용역" and (f / "2_착수").is_dir(), f

        # 적격심사 표준틀: 이름이 맞는 칸만 채우고, 빈 노란 칸·추정가격은 '채울 칸'(선택 칸 '비우면'은 뺌)
        from openpyxl import Workbook
        from openpyxl.styles import PatternFill

        wb = Workbook()
        ws = wb.active
        ws.title = "기본사항"
        for r, (name, hint) in enumerate([("입찰공고번호", ""), ("공사명", ""), ("추정가격", ""), ("제출일", "날짜"), ("작성자 전화", "비우면 회사 전화")], 4):
            ws.cell(r, 1).value, ws.cell(r, 3).value = name, hint
            ws.cell(r, 2).fill = PatternFill("solid", fgColor=_YELLOW if r >= 7 else "FFDDEBF7")
        (Path(d) / "qtpl").mkdir()
        wb.save(Path(d) / "qtpl" / "표준틀_적격심사_공사_10억미만.xlsx")
        assert qual_template(Path(d) / "qtpl", "공사", 5e8) and not qual_template(Path(d) / "qtpl", "공사", 2e9) and not qual_template(Path(d) / "qtpl", "용역", 1)
        out = Path(d) / "q.xlsx"
        assert fill_qual(qual_template(Path(d) / "qtpl", "공사", None), out, {"no": "R1-000", "title": "A 공사", "bid": None}) == ["입찰공고번호", "공사명"]
        assert qual_todo(out) == (["추정가격", "제출일"], [["입찰공고번호", "R1-000"], ["공사명", "A 공사"]]), qual_todo(out)
        # 용역 틀(11/17) — 조달청 공고면 조달청 틀, 아니면 시·도·정보통신·금액 구간
        for n in ("용역_강원_일반_2억미만", "용역_강원_일반_10억이상", "용역_경남_정보통신_2억이상5억미만", "용역_경남_정보통신_5억이상",
                  "용역_경기_SW_2억이상5억미만", "용역_경기_일반_2억이상5억미만", "용역_경기_SW·일반_5억이상10억미만", "용역_조달청_수요기관지정형"):
            wb.save(Path(d) / "qtpl" / f"표준틀_적격심사_{n}.xlsx")
        st = lambda *a: (service_template(Path(d) / "qtpl", *a) or Path("없음")).stem
        assert st("강원", 1e8, False, False).endswith("강원_일반_2억미만") and st("강원", 3e8, False, False) == "없음"
        assert st("강원", 2e9, False, False, True).endswith("강원_일반_10억이상")  # SW 사업이어도 강원은 일반 틀
        assert st("경남", 3e8, True, False).endswith("정보통신_2억이상5억미만") and st("경남", 1e8, False, False) == "없음"
        assert st("경남", 9e8, True, False).endswith("정보통신_5억이상")
        assert st("경기", 3e8, False, False, True).endswith("경기_SW_2억이상5억미만")
        assert st("경기", 3e8, False, False).endswith("경기_일반_2억이상5억미만")
        assert st("경기", 6e8, False, False, True).endswith("SW·일반_5억이상10억미만") and st("경기", 6e8, False, False).endswith("SW·일반_5억이상10억미만")
        assert st(None, None, False, True).endswith("조달청_수요기관지정형") and st("경기", None, False, False) == "없음"
        # 기술용역(11/17) — 행안부 틀, P.Q 여부·금액 구간, 조달청이면 없음, 일반용역 고르기엔 안 끼어듦
        for n in ("용역_행안부_기술_1억미만", "용역_행안부_기술_2억이상5억미만", "용역_행안부_PQ_5억미만", "용역_행안부_학술_1억미만"):
            wb.save(Path(d) / "qtpl" / f"표준틀_적격심사_{n}.xlsx")
        assert st("강원", 5e7, False, False, False, True).endswith("행안부_기술_1억미만")
        assert st("경남", 3e8, True, False, False, True).endswith("행안부_기술_2억이상5억미만")
        assert st("강원", 3e8, False, False, False, True, True).endswith("행안부_PQ_5억미만")
        assert st(None, 3e8, False, True, False, True) == "없음" and st("강원", 6e8, False, False, False, True) == "없음"
        assert st("강원", 5e7, False, False).endswith("강원_일반_2억미만")

        import io as _io
        import zipfile as _zip

        zf = pa.make_folder("R26BK00000001-000", Path(d) / "out")
        (zf / "0_적격심사" / "a.txt").write_text("x", encoding="utf-8")
        name, body = pa.zip("R26BK00000001-000", "0_적격심사")
        assert name == f"{zf.name}_적격심사.zip" and _zip.ZipFile(_io.BytesIO(body)).namelist() == [f"{zf.name}/0_적격심사/a.txt"], name
        name, body = pa.zip("R26BK00000001-000", "")  # 공고 폴더 전체 묶음(폴더 만들기 때, 11/17)
        assert name == f"{zf.name}_전체.zip" and f"{zf.name}/0_적격심사/a.txt" in _zip.ZipFile(_io.BytesIO(body)).namelist(), name
        (zf / "0_적격심사" / "a.txt").unlink()
        try:
            pa.zip("R26BK00000001-000", "..")
            raise AssertionError("폴더 밖은 막아야 함")
        except ValueError:
            pass

        # 기본사항 채우기(시험판) — 공고문 글에서 공사위치·기간·안전관리자, 낙찰금액은 낙찰현황 값
        vals, notes = basic_values({"work": "공사", "winner": {"amount": "184131570"}}, "A 공사", "정선군", "",
                                   ["3. 공사위치 : 강원특별자치도 정선군 고한읍 1\n착공일로부터 60일 이내\n안전관리자 선임"])
        assert vals[12][0] == 184131570 and vals[21][0] == "강원특별자치도 정선군 고한읍 1" and 11 not in vals, vals
        assert any("60일" in n for n in notes) and any("안전관리자 선임계" in n for n in notes), notes
        vals, notes = basic_values({"work": "용역"}, "B 용역", "아산시", "장기계속계약", ["현장대리인을 선임"])
        assert vals[11][0] == "장기계속" and 12 not in vals and not any("현장대리인 서류" in n for n in notes), (vals, notes)

        from openpyxl import Workbook, load_workbook

        tpl = Path(d) / "tpl"
        tpl.mkdir()
        for name, _, _ in TEMPLATES.values():
            wb = Workbook()
            wb.active.title = "기본사항"
            wb.active["A6"], wb.active["A8"] = "수신", "공사명"
            wb.active["H1"] = name  # 어느 틀에서 복사했는지 확인용
            wb.save(tpl / name)

        class _NF:
            title, institution, contract_method, files = "A 공사", "정선군", "", []
            work_type, award_method, skipped = "공사", "", []

        # 낙찰 전 적격심사 단계: 0_적격심사·공고문서만, 낙찰 뒤 같은 폴더에 나머지 단계를 더함
        class _NF2(_NF):
            title, work_type = "B 물품", "물품"

        q, _ = pa.prepare("R26BK00000002-000", Path(d) / "out", fetch=lambda k, t: _NF2(), templates=tpl, qual_only=True)
        assert sorted(x.name for x in q.iterdir()) == ["0_적격심사", "공고문서"] and pa._read()["R26BK00000002-000"]["qualOnly"] is True
        q, _ = pa.prepare("R26BK00000002-000", Path(d) / "out", fetch=lambda k, t: _NF2(), templates=tpl)
        assert (q / "2_착수").is_dir() and pa._read()["R26BK00000002-000"]["qualOnly"] is False
        # 착수 틀은 물품·용역 하나(11/18)
        assert load_workbook(q / "2_착수" / "착수서류.xlsx")["기본사항"]["H1"].value == "표준틀_착수서류(물품·용역).xlsx"
        # 서류 다시 만들기(refetch): 정정된 첨부는 예전 것 옆에 새 이름으로, 같은 내용이면 안 늘림
        (Path(d) / "dl").mkdir()
        att = Path(d) / "dl" / "공고문.txt"

        def refetch_run(text, skipped=False):
            att.write_text(text, encoding="utf-8")
            nf9 = _NF2()
            nf9.title, nf9.files = "B 물품(정정)", [] if skipped else [att]
            return pa.prepare("R26BK00000002-000", Path(d) / "out", fetch=lambda k, t: nf9, templates=tpl, refetch=True)[0]

        assert refetch_run("원본") == q and (q / "공고문서" / "공고문.txt").read_text(encoding="utf-8") == "원본"
        assert "정정된 첨부" not in (q / "공고문서" / "서류_확인.txt").read_text(encoding="utf-8")
        refetch_run("정정본")
        fixed = list((q / "공고문서").glob("공고문_정정*.txt"))
        assert len(fixed) == 1 and fixed[0].read_text(encoding="utf-8") == "정정본"
        assert (q / "공고문서" / "공고문.txt").read_text(encoding="utf-8") == "원본"
        assert "정정된 첨부를 새로 받음" in (q / "공고문서" / "서류_확인.txt").read_text(encoding="utf-8")
        refetch_run("정정본")
        refetch_run("", skipped=True)  # 나라장터에서 못 받으면 있던 첨부 그대로
        assert len(list((q / "공고문서").glob("공고문*.txt"))) == 2
        # 수의계약: 적격심사 폴더는 막고, 낙찰 서류엔 0_적격심사 단계가 없음
        class _NF3(_NF):
            title, contract_method = "C 공사", "수의계약"

        pa.add("R26BK00000004-000")
        try:
            pa.prepare("R26BK00000004-000", Path(d) / "out", fetch=lambda k, t: _NF3(), templates=tpl, qual_only=True)
            raise AssertionError("수의계약은 적격심사 폴더를 막아야 함")
        except ValueError:
            assert pa._read()["R26BK00000004-000"]["private"] is True
        p3, _ = pa.prepare("R26BK00000004-000", Path(d) / "out", fetch=lambda k, t: _NF3(), templates=tpl)
        assert not (p3 / "0_적격심사").exists() and (p3 / "1_계약").is_dir()
        pa.remove("R26BK00000004-000")
        folder, _ = pa.prepare("R26BK00000001-000", Path(d) / "out", fetch=lambda k, t: _NF(), templates=tpl)
        ws = load_workbook(folder / "2_착공" / "착공서류.xlsx")["기본사항"]
        assert ws["B8"].value == "A 공사" and ws["B5"].value == "정선군" and ws["C8"].value.startswith("[자동]"), ws["C8"].value
        assert "자동으로 채운 칸" in (folder / "공고문서" / "서류_확인.txt").read_text(encoding="utf-8")
        _, _ = pa.prepare("R26BK00000001-000", Path(d) / "out", fetch=lambda k, t: _NF(), templates=tpl)  # 두 번째는 담당자 파일이라 그대로
        assert "이미 있어 그대로" in (folder / "공고문서" / "서류_확인.txt").read_text(encoding="utf-8")

        # 서류 현황 — 착공 단계는 채울 칸(비어 있는 '수신', 인력 1번)과 자동 칸, 준공은 아직 틀 없음
        st = pa.status("R26BK00000001-000")
        by_dir = {s["dir"]: s for s in st["stages"]}
        assert by_dir["2_착공"]["doc"] == "착공서류.xlsx" and "수신" not in by_dir["2_착공"]["todo"], by_dir["2_착공"]
        assert ["수신", "정선군"] in by_dir["2_착공"]["auto"], by_dir["2_착공"]["auto"]
        assert "공사명" not in by_dir["2_착공"]["todo"] and ["공사명", "A 공사"] in by_dir["2_착공"]["auto"]
        todo = by_dir["2_착공"]["todo"]   # 인력: 필수 줄 1번은 이름이 없어도 9칸 전부, 참여기술자 2번·해당 시 5번은 이름이 없으면 안 셈
        assert any(t.startswith("1번: ") and t.count("·") == 8 for t in todo), todo
        assert not any(t.startswith(("2번", "5번")) for t in todo), todo
        assert by_dir["3_준공"]["ready"] is True and by_dir["3_준공"]["files"] == []  # 준공 틀이 tpl에 없어 안 만듦
        assert "표준틀_준공계.xlsx" in (folder / "공고문서" / "서류_확인.txt").read_text(encoding="utf-8")
        assert pa.file("R26BK00000001-000", "2_착공/착공서류.xlsx").name == "착공서류.xlsx"
        for bad in ("../../postaward.json", "공고문서/없는파일.hwp"):
            try:
                pa.file("R26BK00000001-000", bad)
                raise AssertionError("폴더 밖·없는 파일은 막아야 함: " + bad)
            except ValueError:
                pass
        # 준공·청구(11/18) — 처음엔 나라장터 값, 착수서류를 채운 뒤 다시 하면 계약 값으로. 담당자가 고친 칸은 그대로
        from openpyxl.styles import PatternFill as _PF

        tpl2 = Path(d) / "tpl2"
        tpl2.mkdir()
        for name, _, _ in TEMPLATES.values():
            (tpl2 / name).write_bytes((tpl / name).read_bytes())

        def fake(path, rows):
            wb = Workbook()
            ws = wb.active
            ws.title = "기본사항"
            for r, (a, b) in enumerate(rows, 5):
                ws.cell(r, 1, a), ws.cell(r, 2, b)
                ws.cell(r, 2).fill = _PF("solid", fgColor=_YELLOW if a in ("제출일", "납품서 붙임", "계약년월일", "착공년월일", "완료기한") else _BLUE)
            wb.save(path)

        fake(tpl2 / "표준틀_완료계.xlsx", [("납품서 붙임", "예"), ("수신자", None), ("용역명", None), ("계약금액", None),
                                       ("준공금액", '=IF(B8="","",B8)'), ("계약년월일", None), ("착공년월일", None),
                                       ("완료기한", None), ("제출일", None), ("귀하", None)])
        fake(tpl2 / "표준틀_대금청구서.xlsx", [("수신자", None), ("사업명", None), ("계약금액", None), ("귀하(재무관)", None)])

        class _NF4(_NF):
            title, work_type, institution, raw = "D 설계 용역", "용역", "홍천군", {"dminsttNm": "강원특별자치도 홍천군"}

        k5 = "R26BK00000005-000"
        pa.add(k5)
        items = pa._read()
        items[k5]["winner"] = {"amount": "19710000"}
        pa._write(items)
        f5, _ = pa.prepare(k5, Path(d) / "out", fetch=lambda k, t: _NF4(), templates=tpl2, contract_lookup=lambda v: None)
        assert "아직 계약이 등록되지 않음" in (f5 / "공고문서" / "서류_확인.txt").read_text(encoding="utf-8")
        ws = load_workbook(f5 / "3_완료" / "완료계.xlsx")["기본사항"]
        assert [ws.cell(r, 2).value for r in (5, 6, 7, 8, 14)] == ["예", "강원특별자치도 홍천군", "D 설계 용역", 19710000, "강원특별자치도 홍천군"]
        assert ws["B10"].value is None and ws["B9"].value.startswith("=")
        # 담당자: 착수서류에 계약 값, 완료계 수신자는 손으로 고침
        sx = load_workbook(f5 / "2_착수" / "착수서류.xlsx")
        s = sx["기본사항"]
        for r, (a, b) in {6: ("수신", "홍천군 분임재무관"), 12: ("계약금액(금차)", 19700000), 15: ("계약일", datetime(2025, 3, 11)),
                          16: ("착수일", datetime(2025, 3, 12)), 17: ("준공예정일", datetime(2025, 8, 18))}.items():
            s.cell(r, 1, a), s.cell(r, 2, b)
        sx.save(f5 / "2_착수" / "착수서류.xlsx")
        w = load_workbook(f5 / "3_완료" / "완료계.xlsx")
        w["기본사항"]["B6"] = "홍천군 세무회계과"
        w.save(f5 / "3_완료" / "완료계.xlsx")
        row5 = {"untyCntrctNo": "R25TE1", "cntrctNm": "D 설계 용역", "thtmCntrctAmt": "19700000", "cntrctDate": "2025-03-12",
                "wbgnDate": "2025-03-12", "thtmScmpltDate": "2025-07-09", "cntrctInsttNm": "강원특별자치도 홍천군", "cntrctInsttChrgDeptNm": "세무회계과"}
        pa.prepare(k5, Path(d) / "out", fetch=lambda k, t: _NF4(), templates=tpl2, contract_lookup=lambda v: row5)
        ws = load_workbook(f5 / "3_완료" / "완료계.xlsx")["기본사항"]
        assert ws["B6"].value == "홍천군 세무회계과" and ws["B8"].value == 19700000 and ws["B14"].value == "홍천군 분임재무관"
        assert [ws.cell(r, 2).value.date().isoformat() for r in (10, 11, 12)] == ["2025-03-11", "2025-03-12", "2025-08-18"]
        assert ws["B9"].value.startswith("=") and ws["B13"].value is None
        c = load_workbook(f5 / "4_청구" / "청구서.xlsx")["기본사항"]
        assert c["B6"].value == "D 설계 용역" and c["B7"].value == 19700000 and c["B8"].value == "홍천군 분임재무관"
        text = (f5 / "공고문서" / "서류_확인.txt").read_text(encoding="utf-8")
        assert "담당자가 고친 칸은 그대로: 수신자" in text and "통합계약번호 R25TE1" in text, text
        assert "국세·지방세 완납증명서" in text, text  # 청구 때 함께 내는 서류 안내(11/18)
        # 착수서류(담당자)가 우선 — 나라장터 계약정보와 다른 날짜는 알림
        assert "확인: 계약년월일" in text and "'2025-03-11', 나라장터 계약정보 '2025-03-12'" in text and "확인: 준공예정일" in text, text
        assert pa._read()[k5]["contract"]["no"] == "R25TE1"
        # 계약이 올라오면 계약일을 남김(화면 단계 '착공·착수') — 낙찰한 공고만, 이미 있으면 다시 안 부름
        items = pa._read(); items[k5]["status"] = "낙찰"; items[k5]["contract"].pop("date", None); pa._write(items)
        calls = []
        look = lambda v: (calls.append(v["no"]), row5 if k5.startswith(v["no"]) else None)[1]  # noqa: E731 — 다른 낙찰 공고는 아직 계약 없음
        assert pa.check_contracts(look) == 1 and pa._read()[k5]["contract"]["date"] == "2025-03-12"
        n = len(calls)
        # 계약일이 생긴 공고도 다시 봄 — 변경계약(금액·준공예정일)을 따라가려고(11/20). 같으면 아무것도 안 바꿈
        assert pa.check_contracts(look) == 0 and len(calls) == 2 * n and "changes" not in pa._read()[k5]
        assert pa.check_contracts(None) == 0
        # 착수서류를 안 채워도 나라장터 계약정보로 날짜·수신자(계약기관+담당부서), 조달청 대행이면 수신자는 그대로
        k6 = "R26BK00000006-000"
        pa.add(k6)
        f6, _ = pa.prepare(k6, Path(d) / "out", fetch=lambda k, t: _NF4(), templates=tpl2, contract_lookup=lambda v: row5)
        ws = load_workbook(f6 / "3_완료" / "완료계.xlsx")["기본사항"]
        assert ws["B6"].value == "강원특별자치도 홍천군 세무회계과" and ws["B8"].value == 19700000, ws["B6"].value
        assert [ws.cell(r, 2).value.date().isoformat() for r in (10, 11, 12)] == ["2025-03-12", "2025-03-12", "2025-07-09"]
        assert ws["B10"].fill.fgColor.rgb == _BLUE and ws["B13"].fill.fgColor.rgb == _YELLOW  # 자동으로 채운 노란 칸만 파랑
        sx = load_workbook(f6 / "2_착수" / "착수서류.xlsx")["기본사항"]  # 계약정보 한 번 조회로 착수서류 날짜도
        assert [sx.cell(r, 2).value.date().isoformat() for r in (15, 16, 17)] == ["2025-03-12", "2025-03-12", "2025-07-09"]
        assert sx["C15"].value == "[자동] 나라장터 계약정보 계약일" and sx["B15"].fill.fgColor.rgb == _BLUE
        assert sx["B6"].value == "강원특별자치도 홍천군" and sx["C6"].value.startswith("[자동] 나라장터 계약기관")
        assert "to" not in contract_values({**row5, "cntrctInsttNm": "조달청"}) and "gwiha" not in contract_values({**row5, "cntrctInsttNm": "조달청"})
        assert contract_values({"cntrctInsttNm": "경기도 경기도축산진흥센터", "cntrctInsttChrgDeptNm": "경기도축산진흥센터"})["to"] == "경기도 경기도축산진흥센터"
        def boom(v):
            raise RuntimeError("down")
        pa.prepare(k6, Path(d) / "out", fetch=lambda k, t: _NF4(), templates=tpl2, contract_lookup=boom)
        assert "계약정보를 받지 못함(RuntimeError)" in (f6 / "공고문서" / "서류_확인.txt").read_text(encoding="utf-8")

        # 계약 찾기 — 공고번호 → 통합공개(계약번호·계약일) → 계약정보 목록(하루씩)에서 같은 공고, 다음엔 통합계약번호로
        class _CC:
            calls = []

            def fetch_all_pages(self, url, op, params, label):
                self.calls.append((op, dict(params)))
                if op == INTG_OP:
                    return [{"cntrctInfoList": "[1^R25TA0001^D^홍천군^홍천군^수의계약^19710000^2025-03-12]"}] if params["bidNtceNo"] == "R25BK1" else []
                if params.get("inqryDiv") == "2":
                    return [{"untyCntrctNo": params["untyCntrctNo"], "cntrctNm": "D"}]
                if params["inqryBgnDt"].startswith("20250314"):
                    return [{"untyCntrctNo": "X", "ntceNo": "", "cntrctRefNo": ""},
                            {"untyCntrctNo": "R25TE9", "ntceNo": "", "cntrctRefNo": "R25TA0001", "corpList": "[1^주계약업체^단독^㈜지일^^^^^^2068636338]"}]
                return [{"untyCntrctNo": "Y", "ntceNo": "", "cntrctRefNo": ""}]

        cc = _CC()
        assert find_contract(cc, "R25BK1", "용역", "206-86-36338")["untyCntrctNo"] == "R25TE9"
        assert [p["inqryBgnDt"][:8] for op, p in cc.calls if op != INTG_OP] == ["20250312", "20250313", "20250314"]
        assert find_contract(cc, "R25BK2", "용역", "") is None and find_contract(cc, "R25BK1", "모름", "") is None
        assert find_contract(cc, "R25BK1", "용역", "", known="R25TE9")["cntrctNm"] == "D"
        by5 = {x["dir"]: x for x in pa.status(k5)["stages"]}
        assert by5["3_완료"]["doc"] == "완료계.xlsx" and by5["3_완료"]["todo"] == ["제출일"], by5["3_완료"]
        assert ["계약금액", "19,700,000"] in by5["3_완료"]["auto"] and "수신자" not in [a for a, _ in by5["3_완료"]["auto"]]
        assert by5["4_청구"]["doc"] == "청구서.xlsx" and by5["4_청구"]["todo"] == []
        # 탈락: 적격심사만 만든 폴더는 탈락으로, 계약까지 만든 폴더는 그대로
        lost = PostAward(Path(d) / "lost")
        qf, cf = Path(d) / "lroot" / "공사" / "R9_q", Path(d) / "lroot" / "공사" / "R8_c"
        qf.mkdir(parents=True); cf.mkdir(parents=True)
        (qf / "a.txt").write_text("담당자", encoding="utf-8")
        lost._write({"R9": {"no": "R9", "status": "다른 업체 낙찰", "qualOnly": True, "folder": str(qf)},
                     "R8": {"no": "R8", "status": "다른 업체 낙찰", "qualOnly": False, "folder": str(cf)},
                     "R7": {"no": "R7", "status": "대기", "qualOnly": True, "folder": str(cf)}})
        assert lost.archive_lost() == 1 and lost.archive_lost() == 0
        assert not qf.exists() and (Path(d) / "lroot" / "탈락" / "R9_q" / "a.txt").is_file() and cf.is_dir()
        assert "folder" not in lost._read()["R9"]
        assert lost.purge_lost() == 0  # 30일 전엔 그대로
        real_now, lost.now = lost.now, lambda: _now() + timedelta(days=LOST_DAYS + 1)
        keep = Path(d) / "lroot" / "탈락" / "담당자가둔것"
        keep.mkdir()
        assert lost.purge_lost() == 1 and not (Path(d) / "lroot" / "탈락" / "R9_q").exists() and keep.is_dir()  # 웹앱이 옮긴 것만
        assert lost.purge_lost() == 0 and lost.archive_lost() == 0
        lost.now = real_now
        # 낙찰: 폴더·메모가 바로 생기고 '계약 후 서류 만들기'는 그대로, 두 번 안 만듦
        won = PostAward(Path(d) / "won"); won.root = Path(d) / "wroot"
        won._write({"R5-000": {"no": "R5", "ord": "000", "status": "낙찰", "work": "공사", "title": "시험"},
                    "R6-000": {"no": "R6", "ord": "000", "status": "대기", "work": "공사", "title": "대기"}})
        assert won.open_won() == 1 and won.open_won() == 0
        wf = won.root / "공사" / "R5-000_시험"
        assert (wf / "1_계약").is_dir() and "노란 칸" in (wf / FIRST_READ).read_text(encoding="utf-8-sig") and not (won.root / "공사" / "R6-000_대기").exists()
        assert won._read()["R5-000"]["qualOnly"] and won._read()["R5-000"]["wonOnly"]
        won.make_folder("R5-000", won.root)
        assert not won._read()["R5-000"]["qualOnly"] and "wonOnly" not in won._read()["R5-000"] and (wf / "4_청구").is_dir()
        assert share_path("/work/낙찰후서류/공사/A") == "\\\\jiilserver\\jiil-webapp\\낙찰후서류\\공사\\A"


if __name__ == "__main__":
    selfcheck()
    print("ok")
