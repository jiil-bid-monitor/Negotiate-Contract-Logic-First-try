"""공고 자료 + 회사 자료(잠금 묶음) → 정량평가서 묶음(zip).

    analyze(files, vault)  → 화면에 보일 요약(서식·제출서류·자격·실적 후보)
    build(files, vault, out_zip) → 채운 서식 + 첨부할 회사 서류 + 준비표 + 공고 원문을 zip 하나로

옛 한글(.hwp)은 환경변수 HWP2HWPX_CMD(예: `java -jar C:/tools/hwp2hwpx-cli.jar "{src}" "{dst}"`)로 HWPX로 바꿔 자른다.
설정이 없거나 실패하면 그 문서의 서식은 못 자르고 준비표에 이유를 적는다.
범위: 회사 연혁·실적·보유 자격(직접생산 포함)만 채운다(11/03 사용자 결정) — 나머지 서류는 준비표에 '준비 필요'.
대상: 협상뿐 아니라 정량 서류를 내는 공고 전반(적격심사·사업수행능력평가·종합심사·규격가격동시입찰 — 11/03 사용자 결정으로 넓힘).
평가 점수는 계산하지 않는다.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .bundle import Pick, merge, pick
from .catalog import load_catalog
from .selfscore import AUTO_KINDS, Criterion as SelfCriterion, SelfScore, fmt, form_staff_grades, has_staff_count_table, patent_scope, patent_status, read_criteria, score as score_items, staff_status
from .fill import FillReport, agency_notice_no, basis_amount, fill_hwpx, unfilled_slots
from .forms_cut import cut, find_forms, merge as merge_forms, page_titles
from .g2b import qualification_rows
from .kinds import detect, guide
from .notice import Form, classify, form_tracks, read_notice, track_candidates, unfinished, write_sheet

SCOPE_DOCS = {"history", "track_record", "qualification", "direct_production"}  # 이번 단계에서 채우는 서류 종류


@dataclass
class Analysis:
    sheet: object
    quals: list[dict]
    candidates: list[dict]  # 첫 실적 요건 기준 후보
    converted: dict[str, str] = field(default_factory=dict)  # .hwp 이름 → 바꾼 .hwpx 경로
    notes: list[str] = field(default_factory=list)
    kind: str = "other"  # 공고 유형(kinds.detect)
    picks: list = field(default_factory=list)  # 통합본에 넣을 회사 서류(bundle.Pick, 파일 이름 키워드로 고름)
    pick_missing: list[str] = field(default_factory=list)
    staff: list[dict] = field(default_factory=list)  # 기술인력 고르기(화면) — staff_status
    staff_rule: str = ""  # 이 공고 기술인력 배점 기준 한 줄(등급별 점수·재직 조건)
    staff_on: bool = False  # 제안요청서에 기술인력 배점 기준(등급별 점수)이 있는 공고 — 화면 칸은 이때만 보임(11/05)
    patents: list[dict] = field(default_factory=list)  # 보유기술(특허) 고르기(화면) — patent_status
    patent_rule: str = ""  # 이 공고 보유기술 배점 기준 한 줄(건수 구간·인정 분야)
    patent_on: bool = False  # 제안요청서에 보유기술 배점식(건수 구간)이 있는 공고 — 화면 칸은 이때만(11/06 사용자 요청)
    hwp_needed: bool = False  # 서식이 PDF에만 있음 — 통합서식을 못 만들어 '한글 파일 필요' 표시(11/05 사용자 결정)


HWP_NEEDED_NOTE = ("⚠ 한글 파일 필요 — 이 공고는 서식이 PDF에만 있어 통합서식(한글)을 만들지 않았습니다. "
                   "나라장터·발주기관에서 한글(HWP/HWPX) 서식을 받아 직접 작성하세요")


def _hwp_needed(forms, files, converted: dict | None = None) -> bool:
    """서식 목록은 있는데 서식을 잘라 낼 한글 파일이 없음 — 한글 첨부(.hwp·.hwpx)가 하나도 없거나,
    있어도 그 안에 서식 머리('[서식 N]' 등)가 하나도 없음(11/13 사용자 요청: 옛길박물관 R26BK01810510 — 서식은 PDF 제안요청서에만,
    다른 한글 첨부가 있어 경고 없이 통합서식이 빠졌음).
    서식 목록을 어느 파일에서 읽었는지로 보지 않음 — 11/06 필암서원: 나라장터 공고문 변환본 PDF에서 목록이 먼저 읽혀
    제안요청서가 한글인데도 '한글 파일 필요'가 떴음."""
    if not forms:
        return False
    hwps = [Path(f) for f in files if Path(f).suffix.lower() in (".hwp", ".hwpx")]
    if not hwps:
        return True
    if converted is None:  # 어느 한글 파일을 잘라 볼지 모르면 예전처럼 '한글 첨부가 있음'으로 봄
        return False
    if any(f.suffix.lower() == ".hwp" and f.name not in converted for f in hwps):
        return False  # 옛 한글을 못 바꿔 안을 못 봄 — 변환 실패 안내가 따로 나감
    return not any(_form_heads(Path(converted.get(f.name, f))) for f in hwps)


def _form_heads(path: Path) -> int:
    """한글(HWPX) 파일 안 서식 머리 수 — 자르기(`forms_cut.cut`)와 같은 규칙. 읽지 못하면 0."""
    if path.suffix.lower() != ".hwpx" or not _is_hwpx(path):
        return 0
    try:
        with zipfile.ZipFile(path) as z:
            secs = {n: z.read(n).decode("utf-8") for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)}
        from .forms_cut import split_inline_heads

        split_inline_heads(secs)
        return len(find_forms(secs))
    except (zipfile.BadZipFile, OSError, UnicodeDecodeError, KeyError):
        return 0


def _is_hwpx(p: Path) -> bool:
    try:
        with zipfile.ZipFile(p) as z:
            return any(n.startswith("Contents/section") for n in z.namelist())
    except (zipfile.BadZipFile, OSError):
        return False


def convert_hwp(src: Path, work: Path) -> tuple[Path | None, str]:
    """HWP2HWPX_CMD로 .hwp → .hwpx. (결과, 실패 이유).

    명령은 먼저 낱말로 나눈 뒤 {src}·{dst}를 넣고 셸 없이 실행.
    자바가 윈도우에서 한글 경로를 깨뜨려(11/03 서버 PC 실측 — FileNotFoundException) 영문 이름 임시 폴더에
    in.hwp로 복사해 변환하고 결과만 옮겨 온다."""
    from .vault import read_env

    tmpl = read_env("HWP2HWPX_CMD").strip().strip("'")
    if not tmpl:
        return None, "변환기 미설정"
    dst = work / (src.stem + ".hwpx")
    tmp = Path(tempfile.mkdtemp(prefix="hwp2hwpx_"))
    try:
        t_src, t_dst = tmp / "in.hwp", tmp / "out.hwpx"
        shutil.copyfile(src, t_src)
        try:
            args = [a.replace("{src}", str(t_src)).replace("{dst}", str(t_dst)) for a in shlex.split(tmpl)]
        except ValueError as err:
            return None, f"HWP2HWPX_CMD 형식 오류: {err}"
        try:
            r = subprocess.run(args, capture_output=True, timeout=180)
        except subprocess.TimeoutExpired:
            return None, "3분 안에 끝나지 않음"
        except OSError as err:
            return None, f"실행 못 함({args[0]}): {err}"
        if t_dst.exists() and zipfile.is_zipfile(t_dst):
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(t_dst), dst)
            return dst, ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    raw = r.stderr or r.stdout or b""
    try:
        err = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        err = raw.decode("cp949", "replace").strip()
    lines = [ln.strip() for ln in err.splitlines() if ln.strip() and not ln.strip().startswith("at ")]
    return None, (lines[0][:200] if lines else f"종료 코드 {r.returncode}")


def main_docs(files: list[Path]) -> tuple[list[Path], list[Path]]:
    """첨부 중 공고문·제안요청서·서식 파일만(11/05 사용자 요청 — 과업지시서·도면·내역서 등은 안 읽음). 하나도 없으면 전부.
    돌려줌: (읽을 것, 뺀 것)."""
    # 서식만 따로 담은 첨부('붙임2. 제안서 작성 서식', '별지 서식', '제출 양식')도 — 공고마다 서식이 다른 곳에 있음(11/05)
    # 이름에 '제안서'가 든 첨부도('…_제안서 및 과업지시서' — 진주 어린이과학관 12/03, 제안요청서 내용·서식·배점이 다 든 파일)
    keep = [f for f in files if re.search(r"공고|제안\s*요청|제안서|서식|양식|별지", re.sub(r"\s+", "", Path(f).name))]
    if not keep:
        return list(files), []
    return keep, [f for f in files if f not in keep]


def _use_page_titles(sheet, hwpx_files: list[Path], source: str) -> None:
    """서식 이름 = 서식 페이지의 제목(가장 큰 글씨) 그대로(11/04 사용자 결정 — 목록·목차·'다음 줄' 짐작보다 우선).
    공고 목록에 없던 서식도 더함. 한글 파일(HWPX·변환본)이 있을 때만 — 없으면 목록에서 읽은 이름 그대로."""
    by_no = {f.no: f for f in sheet.forms}
    for p in hwpx_files:
        if p.suffix.lower() != ".hwpx" or not p.exists():
            continue
        try:
            titles = page_titles(p, source)
        except (zipfile.BadZipFile, KeyError, ValueError):
            continue
        for no, title in titles.items():
            doc = classify(title, load_catalog())
            if no in by_no:
                f = by_no[no]
                f.name, f.doc, f.weak = title, doc, False
            else:
                by_no[no] = Form(no, title, p.name, False, doc)
    sheet.forms = sorted(by_no.values(), key=lambda f: f.no)


def analyze(files: list[Path], vault, notice_date: date | None = None, work: Path | None = None,
            award_method: str = "", contract_method: str = "", licenses: list[str] | None = None,
            license_groups: list | None = None) -> Analysis:
    files = [Path(f) for f in files]
    work = Path(work or tempfile.mkdtemp(prefix="quantdocs_"))
    work.mkdir(parents=True, exist_ok=True)  # 웹앱이 넘기는 작업 폴더(data/jobs/<id>/work)는 아직 없을 수 있음
    from .importer import enrich_vault

    notes, converted, readable = enrich_vault(vault), {}, []  # 연혁·등록증 PDF에서 빈 회사정보·연혁 채움
    for f in files:
        if f.suffix.lower() == ".hwp" and _is_hwpx(f):
            # 이름만 .hwp이고 속은 HWPX(zip)인 첨부 — 변환 없이 그대로(11/03 삼척선 동준교 공고)
            hx = work / (f.stem + ".hwpx")
            shutil.copyfile(f, hx)
            converted[f.name] = str(hx)
        elif f.suffix.lower() == ".hwpx" and not _is_hwpx(f):
            # 이름만 .hwpx이고 속은 옛 한글(.hwp) — 그대로 자르면 'File is not a zip file'로 만들기가 통째로 멈췄음(11/06)
            old = work / (f.stem + "_원본.hwp")
            shutil.copyfile(f, old)
            hx, why = convert_hwp(old, work)
            if hx:
                converted[f.name] = str(hx)
            else:
                notes.append(f"{f.name}: 이름은 .hwpx인데 한글 파일 모양이 아님({why}) — 서식을 자르지 못함")
        elif f.suffix.lower() == ".hwp":
            hx, why = convert_hwp(f, work)
            if hx:
                converted[f.name] = str(hx)
            elif why == "변환기 미설정":
                notes.append(f"{f.name}: 옛 한글(.hwp) — 변환기가 설정되지 않아 서식을 자르지 못함(목록 읽기는 됨) — 서버 PC에서 bash tools/install_hwp2hwpx.sh")
            else:
                notes.append(f"{f.name}: HWPX 변환 실패({why}) — 서식을 자르지 못함(목록 읽기는 됨)")
        readable.append(f)
    from . import notice as _notice
    _notice.OCR_USED.clear()
    sheet = read_notice(readable, load_catalog())
    _use_page_titles(sheet, [Path(converted.get(f.name, f)) for f in files], " ".join(f.name for f in files))
    quals = qualification_rows(readable, vault.held_codes(), vault, licenses, license_groups)
    notes += list(dict.fromkeys(_notice.OCR_USED))
    ref = notice_date or date.today()
    candidates = []
    if sheet.track_reqs:
        req = next((t for t in sheet.track_reqs if t.kind == "제출 요건"), sheet.track_reqs[0])
        candidates = track_candidates(req, vault.tracks, ref)
        left = unfinished(vault.tracks, ref)
        if left:  # 수행실적은 준공된 것만 — 진행 중·준공일 없는 실적은 후보에서 뺐다고 알림
            notes.append(f"준공 전(준공일이 없거나 {ref:%Y-%m-%d} 뒤)이라 실적 후보에서 뺀 실적 {len(left)}건: "
                         + ", ".join(left[:5]) + (" 외" if len(left) > 5 else ""))
        candidates.sort(key=lambda t: -(t.get("인정 금액(원)") or 0))
    kind = detect(award_method, contract_method, sheet.texts)
    if kind != "negotiation" and not sheet.forms:
        notes.append(f"{guide(kind)['name']} 공고 — 첨부에서 서식 목록을 찾지 못함. 서식은 {guide(kind)['source']}")
    picks, pick_missing = pick(list(vault.files), [it.text for it in sheet.submit_items], quals, with_history=bool(vault.history))
    a = Analysis(sheet, quals, candidates, converted, notes, kind, picks, pick_missing)
    a.hwp_needed = _hwp_needed(sheet.forms, readable, converted)
    crits = read_criteria(_rfp_first(files, converted))
    # 보유기술(특허)을 평가하는 공고면 특허증 원본을 통합본 끝에(11/05 사용자 결정 (가)) — 공고 인정 분야에 맞는(또는 화면에서 고른) 특허만(11/06)
    pcrit = next((c for c in crits if c.kind == "patent"), None)
    a.patents = patent_status(pcrit, vault)
    a.patent_on = bool(pcrit is not None and pcrit.bands)
    if pcrit is not None:
        scope, _ = patent_scope(pcrit)
        a.patent_rule = f"{pcrit.name} {pcrit.points:g}점 — " + ", ".join(b.text for b in pcrit.bands) + (f" · 인정: {scope}" if scope else "")
        from .vault import patent_files
        chosen = getattr(vault, "patent_pick", None)
        if chosen is None:
            chosen = {p["key"] for p in a.patents if p["counted"]}
        have = {p.path for p in a.picks}
        sheet_files = {str(p.get("파일")) for p in (getattr(vault, "patents", None) or []) if p.get("파일")}
        a.picks += [Pick("전문기술(특허) 보유 증빙", k) for k in patent_files(vault)
                    if k not in have and (k in chosen or (k not in sheet_files and not sheet_files))]
    # 기술인력 고르기(11/05 사용자 요청 (나)) — 이 공고 배점 기준으로 인력목록 사람마다 들어가는지
    crit = next((c for c in crits if c.kind == "staff"), None)
    # 자기평가표 서식의 등급별 점수가 먼저(11/12 사용자 — 서식은 '특급기술자 | 1.0점/인'으로 잘 나뉘어 있음, 채점도 서식 기준),
    # 본문 표에서 읽은 등급은 서식에 없는 것만 보탬
    form_grades, form_points = form_staff_grades(_rfp_first(files, converted))
    if form_grades:
        if crit is None:
            crit = SelfCriterion("기술인력", form_points, "staff")
        crit.per_grade = {**form_grades, **{g: p for g, p in crit.per_grade.items() if g not in form_grades}}
    a.staff = staff_status(crit, vault, ref)
    a.staff_on = bool(crit is not None and crit.per_grade)
    if not a.staff_on and has_staff_count_table(_rfp_first(files, converted)):
        # 배점 기준이 없어도 서식에 '기술자 보유현황' 표(구분 | 계 | … / 특급기술자 …)가 있으면 고르기 칸(11/23 사용자 요청) — 고른 인원은 표 '계' 칸에
        a.staff_on = True
        a.staff_rule = "기술자 보유현황 표 — 고른 인원을 등급별 '계' 칸에 넣음(분야별 칸은 직접)"
        return a
    if crit is not None:
        rule = ", ".join(f"{g} {p:g}점" for g, p in crit.per_grade.items())
        months = re.search(r"\d+\s*개월\s*이상", crit.note)
        a.staff_rule = f"{crit.name} {crit.points:g}점 — 1인당 {rule}" + (f" · {months.group(0)} 재직" if months else "") + (
            " · ⚠ 배점 기준에 '투입·참여' 표현이 있음 — 이 사업에 투입할 사람만 고르세요" if re.search(r"투입|참여\s*(?:인력|기술자)", crit.note) else "")
    return a


def _rfp_first(files: list[Path], converted: dict[str, str]) -> list[Path]:
    """한글 첨부(HWPX·변환본) — 제안요청서 먼저, 그다음 과업지시서·나머지."""
    paths = [Path(converted.get(f.name, f)) for f in files]
    return sorted((p for p in paths if p.suffix.lower() == ".hwpx"),
                  key=lambda p: (0 if "제안요청" in p.name else 1 if "과업" in p.name else 2))


# 화면에서 뺀 알림(11/04 사용자 요청) — 읽어보기.txt엔 그대로 남음
# (11/06 사용자 요청) 11/05에 더한 자료 읽기 안내도 — 묶음 밖 PDF·특허증 건수·실적/인력 엑셀·신용평가등급·연혁 줄 수. '⚠' 경고는 그대로 보임
_SCREEN_HIDDEN = re.compile(r"회사정보 빈 칸을 서류 PDF에서 읽어 채움|글이 없는 스캔본인데 글자 인식 도구|스캔본이라 글자 인식\(OCR\)으로 읽은 서류|준공 전\("
                            r"|회사 자료 묶음 밖 PDF도 읽음|특허 건수는 특허증 파일|실적목록은 jiil-quant-docs 폴더|기술인력은 jiil-quant-docs 폴더"
                            r"|신용평가등급 \S+\(.*에서 읽음|연혁 \d+줄을 ")


def summary(a: Analysis) -> dict:
    """화면용 JSON."""
    sh = a.sheet
    g = guide(a.kind)
    by_id = {d.id: d for d in load_catalog()}
    return {
        "kind": {"id": a.kind, "name": g["name"], "when": g["when"], "source": g["source"],
                 "docs": [{"name": by_id[i].name, "auto": i in SCOPE_DOCS} for i in g["docs"] if i in by_id]},
        "forms": [{"no": f.no, "name": f.name, "quant": f.in_quant, "kind": f.doc.name if f.doc else "공고 서식(직접 작성)",
                   "manual": is_manual(f.name),
                   "auto": not is_manual(f.name) and (bool(f.doc and f.doc.id in SCOPE_DOCS) or _is_basic(f.name))}
                  for f in sh.forms],
        "submit": [{"text": it.text, "kind": it.doc.name if it.doc else ""} for it in sh.submit_items],
        "quals": a.quals,
        "tracks": [{"text": t.text, "kind": t.kind, "years": t.years, "min": t.min_amount, "per": t.per_project}
                   for t in sh.track_reqs],
        "candidates": [{"name": c.get("사업명"), "org": c.get("발주기관"), "done": str(c.get("준공일") or "")[:10],
                        "amount": c.get("인정 금액(원)"), "check": c.get("확인할 것")} for c in a.candidates[:20]],
        "deadlines": [[k, f"{w:%Y-%m-%d %H:%M}"] for k, w, _ in sh.deadlines],
        "notes": [n for n in a.notes if not _SCREEN_HIDDEN.match(n)],
        "bundle": [{"section": p.section, "file": _pick_name(p.path), "note": p.note} for p in a.picks],
        "bundle_missing": a.pick_missing,
        "staff": [{"name": p["이름"], "grade": p["등급"], "joined": p["입사일"], "ok": p["counted"], "why": p["why"]} for p in a.staff],
        "staff_rule": a.staff_rule,
        "staff_on": a.staff_on,
        "patents": [{"key": p["key"], "name": p["명칭"], "ok": p["counted"], "why": p["why"]} for p in a.patents],
        "patent_rule": a.patent_rule,
        "patent_on": a.patent_on,
        "hwp_needed": a.hwp_needed,
    }


# 공고마다 사람이 정하는 값(담당 PM·투입 인력·조직·경력·자기평가 점수)을 적는 서식 — 회사 자료로 채우지 않고 제안요청서 양식 그대로 넣음
# (11/03 사용자 요청: 통합본 받은 뒤 직접 기입). 이 서식의 '주소·전화' 같은 칸은 사람 것이라 회사 값을 넣으면 틀림.
# 자기평가 심사표는 회사 정보 칸 + 자기평점(제안요청서 본문 배점기준으로 계산 — 11/05 사용자 요청, `selfscore`)
# '퇴직자 재직여부 확인서'는 회사가 내는 확인서라 채움(12/30 사용자) — '재직증명서'만 직접 기입
_MANUAL_FORM = re.compile(r"인력|인원|PM|책임자|투입|이력|경력|참여자|조직|재직(?!\s*여부)|자격\s*사항|실적\s*증명")


# 공란으로 두는 서식(11/05 사용자 요청) — 서면질의서(질의할 때 직접)·공동수급 관련 서류(공동수급할 때만 직접)
_BLANK_FORM = re.compile(r"질\s*의|공동\s*수급|공동\s*이행|분담\s*이행|공동\s*도급|합\s*의\s*각\s*서|공동\s*(?:참가|응모|참여)\s*(?:협정|합의|계약)")


def _note_seal(a: "Analysis", form, rep) -> None:
    """(인) 자리 공통 검사(rep.seal_moved)는 시험에서만 씀 — '자리가 다름' 알림은 안 띄움(11/30 사용자 요청).
    '(인)'이 다음 줄로 넘어간 것(rep.seal_wrapped)만 알림(12/22 — 11/25 '절대 줄바꿈 안 됨')."""
    if rep.seal_wrapped:
        a.notes.append(f"⚠ 확인 필요 — 서식 {form.no} {form.title[:30]}: '(인)'이 다음 줄로 넘어감 — "
                       + ", ".join(f"'{x[:20]}'" for x in rep.seal_wrapped[:3]))


def _note_unfilled(a: "Analysis", form, path: Path, sign_only: bool) -> None:
    """채운 서식에 회사 정보 이름표가 있는데 빈 자리가 남았으면 '⚠ 확인 필요' 알림(11/06 사용자 결정 — 담당자가 볼 곳을 바로 알게)."""
    from .fill import _all_tables, _cells
    from .selfscore import score_column_empty

    try:
        with zipfile.ZipFile(path) as z:
            xmls = [z.read(n).decode("utf-8") for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)]
    except (zipfile.BadZipFile, OSError, KeyError):
        return
    slots = [s for x in xmls for s in unfilled_slots(x, sign_only)]
    # 자기평가표인데 점수를 하나도 못 넣었으면 알림(11/26 사용자 '재발하지 않도록' — 예전엔 조용히 빈 채로 나감)
    if not sign_only and any(score_column_empty(_cells(x, t)) for x in xmls for t in _all_tables(x)):
        a.notes.append(f"⚠ 확인 필요 — 서식 {form.no} {form.title[:30]}: 자기평가 점수를 하나도 못 넣음 (한글에서 직접 기입)")
    if slots:
        names = list(dict.fromkeys(s.split(": ", 1)[-1] for s in slots))
        a.notes.append(f"⚠ 확인 필요 — 서식 {form.no} {form.title[:30]}: 채우지 못한 칸 " + ", ".join(names[:6])
                       + (" 외" if len(names) > 6 else "") + " (회사 정보 이름표가 있는데 빈칸 — 한글에서 직접 기입)")


# 서식 뒤에 붙은 별표('【별표 3】 안전관리 서약서') 머리 — 서식 머리가 없어 앞 서식(서면 질의서)과 한 조각으로 잘림(11/13)
_APPENDIX = re.compile(r"[【\[〔<]\s*별\s*표\s*\d+\s*[】\]〕>]")


def _fill_appendix(src: Path, dst: Path, vault, title: str):
    """공란으로 두는 서식(질의서 등) 조각 뒤에 【별표 N】이 붙어 있으면 — 국립아시아문화전당 서식 16호 서면 질의서 뒤
    별표 1 정성평가표·별표 2 안전 관리 준수 서약서·별표 3 안전관리 서약서(11/13 사용자 제보: 서약서 서명이 비었음) —
    별표부터는 다른 서식처럼 채우고 그 앞(질의서)은 원본 그대로. 별표가 없으면 None."""
    from .fill import _spans, _text, fill_hwpx

    def cut_at(xml: str) -> int | None:
        return next((ps for ps, pe in _spans(xml, "p") if _APPENDIX.search(_text(xml[ps:pe]))), None)

    with zipfile.ZipFile(src) as z:
        secs = {n: z.read(n).decode("utf-8") for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)}
    if not any(cut_at(x) is not None for x in secs.values()):
        return None
    tmp = dst.with_name(dst.stem + "_별표채움.hwpx")
    rep = fill_hwpx(src, tmp, vault, title=title)
    with zipfile.ZipFile(tmp) as zf, zipfile.ZipFile(src) as zs:
        out = {}
        for info in zs.infolist():
            data = zf.read(info.filename) if info.filename in zf.namelist() else zs.read(info.filename)
            if info.filename in secs:
                orig, filled = secs[info.filename], data.decode("utf-8")
                po, pf = cut_at(orig), cut_at(filled)
                if po is None or pf is None:  # 별표가 없는 구역은 원본 그대로
                    data = orig.encode("utf-8")
                else:
                    data = (orig[:po] + filled[pf:]).encode("utf-8")
            out[info.filename] = data
        dst.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dst, "w") as zo:
            for info in zs.infolist():
                ctype = zipfile.ZIP_STORED if info.filename == "mimetype" else zipfile.ZIP_DEFLATED
                zo.writestr(zipfile.ZipInfo(info.filename, date_time=info.date_time), out[info.filename], compress_type=ctype)
    tmp.unlink(missing_ok=True)
    rep.filled.insert(0, "앞 서식(질의서 등)은 공란 그대로, 뒤에 붙은 별표부터 채움")
    return rep


# 이름엔 '공동수급'이 없어도 본문이 공동수급 서류인 서식(11/20 사용자 '공동수급 관련 문서는 기입 대상이 아니야' — 장성 '대표자 선임계':
# '…참여업체의 대표자를 … 선임하고 모든 권한을 공동수급체 대표자에게 위임합니다. ※ 단독 참가시는 필요 없음.')
# (11/26 사용자 '공동수급 관련 서식은 무조건 공란') 본문에 공동수급체 참여회사 명단 표가 있는 서식도 — '□ 참여회사 명단 | 공동수급체 | 업체명 …'
_JOINT_BODY = re.compile(r"공동수급체(?:의)?대표자에게위임|공동수급체대표자로선임|단독(?:으로)?참가(?:시|하는경우|할경우)(?:는|에는)?(?:제출)?(?:이)?필요(?:가)?없")


def _joint_body(path: Path) -> bool:
    from .fill import _text

    try:
        with zipfile.ZipFile(path) as z:
            text = "".join(_text(z.read(n).decode("utf-8")) for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n))
    except (OSError, zipfile.BadZipFile, KeyError):
        return False
    return bool(_JOINT_BODY.search(re.sub(r"\s+", "", text)))


# 제목은 '합의각서'뿐이고 본문이 '…입찰에 공모함에 있어 … 공동수급체를 결성할 경우에는 …'인 것은 단독 참가자도 내는 서약이라 채움
# (12/22 사용자 — 국립경주박물관 합의각서 '공동수급 하지 않더라도 참가업체로서 작성'). 이름에 '공동…'이 있는 합의각서는 그대로 공란
_EVERY_BIDDER = re.compile(r"입찰에(?:공모|참가|참여)함에있어.*공동수급(?:체)?를?(?:결성|구성)(?:할|하는|한)(?:경우|때)")


def _blank_form(title: str, path: Path) -> bool:
    if not _BLANK_FORM.search(title or ""):
        return False
    pledge = r"합\s*의\s*각\s*서"  # 제목을 '합 의 각 서'로 띄어 쓰기도 함(12/30)
    if re.search(pledge, title) and not _BLANK_FORM.search(re.sub(pledge, "", title)):
        from .fill import _text

        try:
            with zipfile.ZipFile(path) as z:
                body = "".join(_text(z.read(n).decode("utf-8")) for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n))
        except (OSError, zipfile.BadZipFile, KeyError):
            return True
        return not _EVERY_BIDDER.search(re.sub(r"\s+", "", body)) or _joint_body(path)
    return True


def is_manual(name: str) -> bool:
    return bool(_MANUAL_FORM.search(name or "") or _BLANK_FORM.search(name or ""))


def _is_basic(name: str) -> bool:
    """회사 기본 정보만 채우면 되는 서식(신청서·제출서·표지 등) — 회사명·대표자 칸이 있음."""
    return bool(re.search(r"신청서|제출서|표지|일반현황|위임장|선임계|서약서", name))


def _form_text(p: Path) -> str:
    """잘라 낸 서식의 글(작성 안내의 '최근 3년 이내' 등을 보려고)."""
    from .fill import _text

    try:
        z = zipfile.ZipFile(p)
        return re.sub(r"\s+", " ", " ".join(_text(z.read(n).decode("utf-8")) for n in z.namelist() if n.startswith("Contents/section")))
    except (zipfile.BadZipFile, OSError, KeyError):
        return ""


def _pick_name(path: str) -> str:
    from .bundle import HISTORY
    return "연혁 표(회사 자료로 만듦)" if path == HISTORY else Path(path).name


def _safe(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", str(name)).strip() or "파일"


_SEAL_FORM = re.compile(r"사\s*용\s*인\s*감")
_JIIL_VAULT: list = []  # 그리다 사용인감계에 쓸 지일 자료(작업마다 한 번 읽음)


# 서식 이름에 '사용인감'이 없어도 본문이 사용인감계 모양이면(11/25 해남 — '사 용 인 감 | 인 적 사 항' 표). '(사용인감)' 서명 줄만 있는 서약서는 아님.
# 제목('사용인감계·사용인감 신고')은 서식 머리 바로 뒤에 있을 때만 — 위임장 안내 '※ … 사용인감계에 등록된 사용인감'은 아님(11/27 운리단길)
_SEAL_TITLE = re.compile(r"사용인감(?:계|신고)")
_SEAL_TABLE = re.compile(r"사용인감.{0,6}인적사항")
_FORM_HEAD = re.compile(r"^[^\w\s]?(?:별[지첨])?(?:서식|양식|붙임)?(?:제)?[\d-]*호?(?:서식)?[^\w\s]?")


def _seal_body(path: Path | None) -> bool:
    from .fill import _text

    if path is None:
        return False
    try:
        with zipfile.ZipFile(path) as z:
            text = "".join(_text(z.read(n).decode("utf-8")) for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n))
    except (OSError, zipfile.BadZipFile, KeyError):
        return False
    sq = re.sub(r"\s+", "", text)
    head = sq[len(_FORM_HEAD.match(sq).group(0)):][:20]
    return bool(_SEAL_TITLE.search(head) or _SEAL_TABLE.search(sq))


def _seal_vault(title: str, vault, path: Path | None = None):
    """(11/25 사용자 결정) 지일이 아닌 회사(그리다)도 사용인감계는 지일 회사 정보(업체명·주소·대표자·전화)로 채움 — 다른 서식은 그 회사 것."""
    from . import company as co_mod

    if co_mod.current() == co_mod.DEFAULT or not (_SEAL_FORM.search(title or "") or _seal_body(path)):
        return vault
    if not _JIIL_VAULT:
        from .importer import enrich_vault
        from .vault import load

        mine = co_mod.current()
        co_mod.use(co_mod.DEFAULT)
        try:
            jv = load()
            enrich_vault(jv)
            _JIIL_VAULT.append(jv)
        except Exception:  # noqa: BLE001 — 지일 자료를 못 읽으면 그 회사 것 그대로
            _JIIL_VAULT.append(None)
        finally:
            co_mod.use(mine)
    return _JIIL_VAULT[0] or vault


class BuildCancelled(Exception):
    """화면에서 '취소'를 눌러 만들기를 그만둠."""


def build(files: list[Path], vault, out_zip: Path, notice_title: str = "", notice_date: date | None = None,
          award_method: str = "", contract_method: str = "", licenses: list[str] | None = None,
          notice_no: str = "", staff_pick: list[str] | None = None, license_groups: list | None = None,
          patent_pick: list[str] | None = None, budget: int | None = None, warnings: list[str] | None = None,
          ref_no: str = "", extras: bool = False, stop=None) -> Path:
    """extras: 공고별_준비표.xlsx·읽어보기.txt도 묶음에 넣음 — 12/01 사용자 요청으로 기본은 안 넣음(시험이 내용을 볼 때만).
    warnings: 주면 화면에 띄울 경고(⚠)를 여기에 담음 — 통합서식을 못 만든 이유 등(11/13).
    staff_pick: 화면에서 고른 기술인력 이름 — 주면 그 사람만 자기평점 기술인력 점수에(None이면 인력목록 전체).
    patent_pick: 화면에서 고른 특허(파일 경로 등 key) — 주면 그 특허만 자기평점·통합본에(None이면 공고 인정 분야에 이름이 맞는 특허)."""
    import copy

    def check():  # stop()이 참이면 다음 단계로 안 넘어감(12/29 만들기 취소)
        if stop and stop():
            raise BuildCancelled()

    files = [Path(f) for f in files]
    vault = copy.copy(vault)
    if staff_pick is not None:
        picked = set(staff_pick)
        vault.staff = [r for r in vault.staff if str(r.get("이름") or "").strip() in picked]
        vault.staff_pick_from_screen = True  # 0명을 고른 것도 '자료 없음'이 아니라 0명으로 채점(11/11 — 30점 미만 구간 2.0점)
    if patent_pick is not None:
        vault.patent_pick = set(patent_pick)
        vault.patent_pick_from_screen = True
    base_vault = vault
    _JIIL_VAULT.clear()
    work = Path(tempfile.mkdtemp(prefix="quantdocs_build_"))
    try:
        a = analyze(files, vault, notice_date, work, award_method, contract_method, licenses, license_groups)
        check()
        forms_dir, filled_dir = work / "cut", work / "서식"
        reports: list[FillReport] = []
        manual: list[str] = []  # 양식 그대로 넣은 서식 파일
        manual_dir = work / "서식_직접기입"
        merged_forms: list[Path] = []  # 공고 문서마다 서식 전체를 이은 한글 파일
        merge_failed = False  # 잇지 못한 문서가 있으면 서식별 파일도 묶음에 넣음
        cut_names = {str(f.no): f.name for f in a.sheet.forms}
        # 서식이 PDF에만 있으면 통합서식을 만들지 않고 '한글 파일 필요'만 알림(11/05 사용자 결정 — OCR로 한글 서식 다시 만들기(pdfforms)는 쓰지 않음)
        if a.hwp_needed:
            a.notes.append(HWP_NEEDED_NOTE)
        agency_no = agency_notice_no(a.sheet.texts)  # 공고문의 기관 공고번호 — 서식 공고번호 칸에(11/04 사용자 요청)
        if ref_no:  # 나라장터 참조번호 '평창군 공고 제2026-1703호'(11/18 사용자 — 공고문보다 먼저)
            agency_no = agency_notice_no({"참조번호": ref_no}) or agency_no
        # 정량평가 자기평점 — 제안요청서 본문 배점기준(11/05 사용자 요청). 제안요청서를 먼저 봄
        criteria = read_criteria(_rfp_first(files, a.converted))
        if getattr(vault, "patent_pick", None) is None:  # 화면에서 안 골랐으면 공고 인정 분야에 이름이 맞는 특허만(통합본과 같게)
            vault.patent_pick = {p["key"] for p in a.patents if p["counted"]}
        self_scores = score_items(criteria, vault, notice_date or date.today()) if criteria else []
        for s in self_scores:  # 실적·보유기술 등은 담당자가 직접 채점(11/05 사용자 결정 — 기술인력·경영상태·신인도만 자동)
            if s.kind not in AUTO_KINDS:
                s.score, s.basis, s.notes = None, "", ["담당자가 직접 채점"]
        score_ctx = SelfScore(criteria, vault, notice_date or date.today())
        # 입찰보증금 지급 확약서의 입찰 금액 = 제안요청서 기초금액(사업비) — 11/05 사용자 요청
        basis = basis_amount(a.sheet.texts)
        if not basis and budget:  # 제안요청서·공고문에 기초금액 글이 없으면 나라장터 배정예산(11/06 제보: 청주 각서 보증금 빈칸)
            basis = (int(budget), "나라장터 배정예산")
        if basis:
            a.notes.append(f"입찰보증금 확약서 입찰 금액 = {basis[0]:,}원 ({basis[1]}에서 읽음)")
        if a.patent_on:
            got = [p["명칭"] for p in a.patents if p["key"] in vault.patent_pick]
            a.notes.append(f"보유기술(특허) 점수·통합본 증빙은 {'화면에서 고른' if patent_pick is not None else '공고 인정 분야에 이름이 맞는'} "
                           f"{len(got)}건: " + (", ".join(got[:10]) or "없음"))
        if staff_pick is not None:
            names = sorted({str(r.get("이름")).strip() for r in vault.staff})
            a.notes.append(f"기술인력 점수는 화면에서 고른 {len(names)}명으로 계산: " + ", ".join(names[:20]))
        for f in files:
            src = Path(a.converted.get(f.name, f))
            if src.suffix.lower() != ".hwpx":
                continue
            parts = []
            if not _is_hwpx(src):  # 변환에 실패한 .hwpx 등 — 이 첨부만 건너뜀(만들기 전체가 멈추지 않게)
                a.notes.append(f"{f.name}: 한글(HWPX) 파일이 아니라 서식을 자르지 못함 — 원본을 한글에서 HWPX로 저장해 확인")
                continue
            for c in sorted(cut(src, forms_dir, cut_names), key=lambda c: [int(n) for n in re.findall(r"\d+", c.no)]):
                check()
                vault = _seal_vault(c.title, base_vault, forms_dir / c.file)
                joint = not _BLANK_FORM.search(c.title) and _joint_body(forms_dir / c.file)
                blank = _blank_form(c.title, forms_dir / c.file)
                if blank or _MANUAL_FORM.search(c.title) or joint:  # 양식 그대로 — 내려받은 뒤 직접 기입
                    manual_dir.mkdir(parents=True, exist_ok=True)
                    if blank or joint:  # 질의서·공동수급 서식은 공란(11/05, 본문으로 알아본 공동수급 서식도 — 11/20)
                        rep = _fill_appendix(forms_dir / c.file, manual_dir / c.file, vault, notice_title)
                        if rep is None:
                            shutil.copyfile(forms_dir / c.file, manual_dir / c.file)
                        else:  # 뒤에 붙은 【별표】(안전관리 서약서 등)는 채움 — 질의서 부분만 공란(11/13)
                            reports.append(rep)
                            _note_seal(a, c, rep)
                    else:  # 재직증명서 등도 표 밖 서명 줄(업체명·주소·대표자 (인))은 채움(11/05 사용자 요청)
                        reports.append(fill_hwpx(forms_dir / c.file, manual_dir / c.file, vault, title=notice_title, sign_only=True))
                        _note_seal(a, c, reports[-1])
                        _note_unfilled(a, c, manual_dir / c.file, True)
                    manual.append(c.file)
                    parts.append((c, manual_dir / c.file))
                    continue
                # 실적 서식 — '사업수행 실적집계표'·'최근 5년간 사업수행실적'·'체험물 제작·설치 실적'(실적증명서는 발주처가 씀)
                is_track = bool(re.search(r"실적", c.title)) and not re.search(r"증명", c.title)
                rows = a.candidates
                body = _form_text(forms_dir / c.file) if is_track else ""
                if is_track and (not rows or re.search(r"최근\s*\d+\s*(?:개\s*)?년", c.title + body)):
                    # 서식(제목·작성 안내)의 '최근 N년' 기간 안 준공 실적 전부(11/05 사용자 요청 — 분야·금액으로 안 거름)
                    years = re.search(r"최근\s*\d+\s*(?:개\s*)?년", c.title) or re.search(r"최근\s*\d+\s*(?:개\s*)?년", body)
                    rows, why = form_tracks(years.group(0) if years else c.title, vault.tracks, notice_date or date.today())
                    a.notes += [f"{c.file}: {w}" for w in why]
                rep = fill_hwpx(forms_dir / c.file, filled_dir / c.file, vault, rows if is_track else None, notice_title,
                                agency_no, notice_no, score_ctx, basis[0] if basis else None, ref_no=ref_no)
                reports.append(rep)
                _note_seal(a, c, rep)
                _note_unfilled(a, c, filled_dir / c.file, False)
                parts.append((c, filled_dir / c.file))
            if parts:  # 서식 전체(채운 것 + 직접 기입)를 한글 파일 하나로 — 담당자가 이 파일 하나에서 기입(11/03 사용자 요청)
                parts.sort(key=lambda x: [int(n) for n in re.findall(r"\d+", x[0].no)])
                try:
                    merged_forms.append(merge_forms(src, parts, work / "통합서식" / f"통합서식_{_safe(Path(f.name).stem)[:40]}.hwpx"))
                except (ValueError, zipfile.BadZipFile, KeyError) as err:
                    merge_failed = True
                    a.notes.append(f"{f.name}: 서식을 한 파일로 잇지 못함({err}) — 서식별 파일을 쓰세요")
        vault = base_vault  # 사용인감계에 쓴 지일 자료는 서식 채우기에만
        check()
        per_form = merge_failed or not merged_forms
        # 서식을 하나도 못 만들었으면 이유를 늘 알림(11/13 사용자 요청 — 옛길박물관: 통합서식이 경고 없이 빠졌음)
        if not reports and not manual and not merged_forms:
            if a.hwp_needed:
                why = "서식이 PDF에만 있음 — 한글 서식 파일을 받아야 만들 수 있음(나라장터 첨부·발주처 홈페이지 확인)"
            elif not any(Path(a.converted.get(f.name, f)).suffix.lower() == ".hwpx" for f in files):
                why = "한글(.hwp·.hwpx) 첨부가 없거나 HWPX로 바꾸지 못함 — 위 변환 실패 안내 확인"
            elif not a.sheet.forms:
                why = "첨부에서 서식 목록·'[서식 N]' 머리를 찾지 못함 — 공고번호를 알려 주면 확인"
            else:
                why = "한글 첨부 안에서 '[서식 N]' 같은 서식 머리를 찾지 못함 — 공고번호를 알려 주면 확인"
            a.notes.insert(0, f"⚠ 통합서식을 만들지 못함 — {why}")
        if warnings is not None:
            warnings += [n for n in a.notes if n.startswith("⚠")]
        # 첨부할 회사 서류: 파일 이름 키워드로 고른 것(통합본 순서대로 번호) + 연혁·실적 증빙(양식에 적힌 파일 이름)
        attach: list[tuple[str, str, bytes]] = []  # (폴더, 이름, 내용)
        missing: list[str] = list(a.pick_missing)

        def add(folder: str, fname, why: str) -> None:
            data = vault.file(fname)
            if data is None:
                missing.append(f"{why}: 파일 '{fname}'을 묶음에서 못 찾음")
                return
            name = _safe(str(fname).replace("\\", "/").rsplit("/", 1)[-1])
            if all(n != name or fo != folder for fo, n, _ in attach):
                attach.append((folder, name, data))

        # 제출 파일은 둘(11/04 사용자 결정): 회사 서류 원본을 그대로 이은 통합본.pdf + 직접 기입할 한글 통합서식.hwpx.
        # 서류 원본은 PDF에 못 넣은 것만 첨부/통합본_순서에.
        in_pdf: set = set()
        merged, skipped = merge(a.picks, vault, work / "통합본.pdf", f"{notice_title or '정량평가서'} — 제출 서류 통합본",
                                in_pdf) if a.picks else (None, [])
        missing += skipped
        for i, p in enumerate(a.picks, 1):
            if p.path not in in_pdf and p.path in vault.files:
                attach.append(("첨부/통합본_순서", f"{i:02d}_{_safe(Path(p.path).name)}", vault.files[p.path]))
            if p.note:
                missing.append(f"{Path(p.path).name}: {p.note}")
        for h in vault.history:
            if h.get("증빙 파일 이름"):
                add("첨부/연혁", h["증빙 파일 이름"], "연혁 증빙")
        for t in a.candidates:
            if t.get("증빙 파일 이름"):
                add("첨부/실적", t["증빙 파일 이름"], f"실적 {t.get('사업명')}")

        def extra(wb, table):
            q_rows = []
            for i, q in enumerate(a.quals, 1):
                for it in q["items"]:
                    q_rows.append([i, q["kind"], (f"{it['name']}({it['code']})" if it["code"] else it["name"]) + (f" — {it['need']}" if it.get("need") else ""),
                                   "보유" if it["held"] else "미보유", ", ".join(it["docs"]), q["source"]])
            table(wb.create_sheet("자격요건"), ["묶음", "조건", "자격", "지일", "첨부 서류", "출처"],
                  q_rows or [["", "", "첨부 공고문에서 코드로 적힌 자격을 찾지 못함 — 원문 확인", "", "", ""]],
                  [6, 10, 40, 8, 40, 30])
            f_rows = [[r.file, "\n".join(r.filled) or "-", r.rows or "",
                       (f"{r.overflow}건 (금액이 작은 것): " + ", ".join(r.overflow_names[:10])) if r.overflow_names
                       else (r.overflow or "")] for r in reports]
            table(wb.create_sheet("통합본 순서"), ["순서", "구분", "파일", "확인"],
                  [[i, p.section, _pick_name(p.path), p.note] for i, p in enumerate(a.picks, 1)]
                  or [["", "파일 이름이 맞는 회사 서류가 없음", "", ""]], [6, 40, 40, 36])
            form_rows = [r for rep in reports for r in rep.self_rows]  # 자기평가표에 실제로 넣은 점수(서식 기준)
            table(wb.create_sheet("자기평가"), ["항목", "배점", "자기평점", "근거", "확인할 것"],
                  form_rows or [[s.name, fmt(s.points), fmt(s.score), s.basis, "\n".join(s.notes)] for s in self_scores]
                  + ([["계", fmt(sum(s.points for s in self_scores)),
                       fmt(sum(s.score for s in self_scores)) if all(s.score is not None for s in self_scores) else "",
                       "제안요청서 본문 정량평가 배점기준으로 계산", ""]] if self_scores and not form_rows else [])
                  or [["", "", "", "제안요청서에서 정량평가 배점기준(정량적 평가 : N점)을 찾지 못함", ""]], [24, 8, 10, 60, 60])
            table(wb.create_sheet("자동입력"), ["서식 파일", "채운 칸 (확인 필요)", "넣은 실적", "줄 모자라 못 넣은 실적"],
                  f_rows or [["서식을 자르지 못함", "", "", ""]], [40, 60, 10, 14])
            g = guide(a.kind)
            table(wb.create_sheet("공고 유형"), ["항목", "내용"],
                  [["유형", g["name"]], ["제출 시점", g["when"]], ["서식이 있는 곳", g["source"]],
                   ["기본 준비 서류", ", ".join(d.name for d in load_catalog() if d.id in g["docs"])],
                   ["안내", "공고문·세부기준이 우선 — 위는 공고에서 못 찾을 때의 출발점"]], [16, 90])
            todo = [[d.name, d.human or "-", "이번 단계 범위 밖 — 직접 준비"] for d in load_catalog()
                    if d.id not in SCOPE_DOCS and d.id in g["docs"] + ["reissue"]]
            todo += [[(f"서식_직접기입/{m}" if per_form else f"통합서식.hwpx — {m.rsplit('.', 1)[0]}"),
                      "제안요청서 양식 그대로 — 담당 PM·투입 인력 등 직접 기입", "직접 기입"] for m in manual]
            todo += [[m, "", "묶음 확인"] for m in missing] + [[n, "", "참고"] for n in a.notes]
            table(wb.create_sheet("준비 필요"), ["서류", "할 일", "비고"], todo, [40, 40, 30])

        sheet_path = write_sheet(a.sheet, work, ref=notice_date, tracks=vault.tracks, extra=extra) if extras else None
        check()
        out_zip = Path(out_zip)
        out_zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
            if sheet_path:
                z.write(sheet_path, "공고별_준비표.xlsx")
            if merged:
                z.write(merged, "통합본.pdf")
            for p in merged_forms:  # 문서가 하나면 '통합서식.hwpx'
                z.write(p, "통합서식.hwpx" if len(merged_forms) == 1 else p.name)
            if per_form:  # 통합서식을 못 만든 경우만 서식별 파일(11/04 사용자 결정: 한글 통합본만)
                for p in sorted(filled_dir.glob("*.hwpx")) if filled_dir.exists() else []:
                    z.write(p, f"서식/{p.name}")
                for p in sorted(manual_dir.glob("*.hwpx")) if manual_dir.exists() else []:
                    z.write(p, f"서식_직접기입/{p.name}")
            for folder, name, data in attach:
                z.writestr(f"{folder}/{name}", data)
            for f in files:
                z.write(f, f"공고문/{f.name}")
            from nego.nodash import no_dash
            if extras:
                z.writestr("읽어보기.txt", no_dash(_readme(f"{notice_title} [{guide(a.kind)['name']}]", reports, attach, missing, a.notes, manual,
                                              per_form, bool(merged_forms))))
        return out_zip
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _readme(title: str, reports, attach, missing, notes, manual=(), per_form: bool = True, has_merged: bool = True) -> str:
    # 11/17 사용자 요청: 한눈에 — 먼저 확인 / 할 일 / 파일 / 참고 구역, 한 줄씩 짧게.
    # 경고(⚠)는 맨 위(셋째 줄), 묶음에 실제로 있는 파일만 설명(11/13), 일상 안내(_SCREEN_HIDDEN)는 빼고 준비표 '준비 필요'에만.
    warn = [n for n in notes if n.startswith("⚠")]
    lines = [f"정량평가서 준비 묶음 — {title}".strip(), ""] + warn + [f"⚠ {m}" for m in missing]
    if len(lines) > 2:
        lines += [""]
    form = "통합서식.hwpx" if has_merged else "서식/"
    lines += ["■ 할 일",
              f"  1. {form} 열어 빈 칸 채우기" + (f" (직접 기입 서식 {len(manual)}개)" if manual else ""),
              "  2. 자동으로 채운 칸 확인 — 준비표 '자동입력' 시트",
              "  3. 제출할 실적 고르기 — 준비표 '실적후보'",
              "  4. 통합본.pdf 서류 유효기간 확인",
              "", "■ 파일"]
    if has_merged:
        lines += ["  통합서식.hwpx       서식 전체 (회사 정보 채움)"]
    if per_form and reports:
        lines += ["  서식/               서식별 파일" + (" (통합서식에 못 이은 것)" if has_merged else "")]
    if per_form and manual:
        lines += ["  서식_직접기입/      직접 적을 서식"]
    lines += ["  통합본.pdf          회사 서류 원본 모음",
              "  첨부/               연혁·실적 증빙, 통합본에 못 넣은 서류",
              "  공고별_준비표.xlsx  서식·서류·자격·실적 목록",
              "", f"  채운 서식 {len(reports)}개 · 직접 기입 {len(manual)}개 · 첨부 {len(attach)}개",
              "  ※ 회사 서류가 들어 있음 — 사내에서만 보관"]
    rest = [n for n in notes if not n.startswith("⚠") and not _SCREEN_HIDDEN.match(n)]
    if rest:
        lines += ["", "■ 참고"] + [f"  · {n}" for n in rest]
    return "\r\n".join(lines)
