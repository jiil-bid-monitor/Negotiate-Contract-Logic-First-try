import re
import datetime as dt
import io
import json
import os
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest
from openpyxl import load_workbook

from quantdocs import vault
from quantdocs.fill import _label_key
from quantdocs.templates import build as make_template

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "attachments"
PW = "test-pass-123456"
needs_sample = pytest.mark.skipif(not (FIXTURES / "jeongseon_culture_center_rfp.hwpx").exists(), reason="프로젝트 1 공고 표본 없음")


def _blank_pdf(n: int = 1) -> bytes:
    from pypdf import PdfWriter

    w = PdfWriter()
    for _ in range(n):
        w.add_blank_page(100, 100)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _company(tmp: Path) -> Path:
    """가짜 회사자료 폴더(시험용 — 실제 자료 아님)."""
    src = tmp / "회사자료"
    (src / "files").mkdir(parents=True)
    p = make_template(src)
    wb = load_workbook(p)
    ws = wb["회사정보"]
    vals = {"회사명": "(가상)시험회사", "대표자": "(가상)대표", "주소": "가상시 가상로 1", "설립일": "2009-09-23"}
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, 1).value in vals:
            ws.cell(r, 2, vals[ws.cell(r, 1).value])
    wb["연혁"].append([dt.date(2009, 9, 23), "(가상) 법인 설립", "연혁.pdf"])
    wb["서류상태"].append([1, "공고가 요구하는 자격 서류", "(가상) 등록증", "4990, 4442", None, None, None, "사용", "실내건축공사업등록증.pdf"])
    wb["실적목록"].append([1, "공사", "(가상) 전시관", "(가상) 시", dt.date(2024, 1, 1), dt.date(2024, 6, 30),
                       250_000_000, "포함", 100, "전시·체험", "실적1.pdf"])
    wb.save(p)
    for f in ("연혁.pdf", "실내건축공사업등록증.pdf", "실적1.pdf"):
        (src / "files" / f).write_bytes(_blank_pdf())
    return src


def test_vault_roundtrip_and_wrong_password(tmp_path: Path):
    out = vault.seal_folder(_company(tmp_path), PW, tmp_path / "c.enc")
    raw = out.read_bytes()
    assert raw.startswith(vault.MAGIC) and "(가상)시험회사".encode() not in raw
    v = vault.load(PW, out)
    assert v.info["회사명"] == "(가상)시험회사" and v.held_codes() == {"4990", "4442"}
    assert v.file("실내건축공사업등록증.pdf").startswith(b"%PDF") and v.tracks[0]["사업명"] == "(가상) 전시관"
    with pytest.raises(vault.VaultError):
        vault.load("wrong-password!!", out)
    with pytest.raises(vault.VaultError):
        vault.seal_bytes(b"x", "short")


def test_vault_rekey_keeps_content_changes_password(tmp_path):
    """11/16 보안 검토 3번 — 원본 폴더 없이 묶음 비밀번호만 바꿈, 예전 묶음은 백업."""
    enc = vault.seal_folder(_company(tmp_path), PW, tmp_path / "c.enc")
    before = vault.load(PW, enc).files
    new = "새-비밀번호-2026-rekey"
    out, backup, count = vault.rekey(PW, new, enc, tmp_path / "bak")
    assert out == enc and count == len(before)
    assert vault.load(new, enc).files == before
    with pytest.raises(vault.VaultError):
        vault.load(PW, enc)
    assert vault.load(PW, backup).files == before  # 백업은 예전 비밀번호로 열림
    with pytest.raises(vault.VaultError):  # 짧은 비밀번호·예전 비밀번호 틀림 → 그대로
        vault.rekey(new, "short", enc, tmp_path / "bak")
    with pytest.raises(vault.VaultError):
        vault.rekey("틀린-비밀번호-입니다", "또-다른-새-비밀번호", enc, tmp_path / "bak")
    assert vault.load(new, enc).files == before


def test_label_keys():
    assert _label_key("홈페이지주소") == "홈페이지" and _label_key("주        소") == "주소"
    assert _label_key("상호 또는 법인명칭") == "회사명" and _label_key("주민(법인)등록번호") is None
    assert _label_key("대리인 성명") is None


@needs_sample
def test_build_package(tmp_path: Path):
    from quantdocs.build import build

    v = vault.load(PW, vault.seal_folder(_company(tmp_path), PW, tmp_path / "c.enc"))
    out = build([FIXTURES / "jeongseon_culture_center_rfp.hwpx"], v, tmp_path / "o.zip", "정선", dt.date(2026, 8, 20), extras=True)
    z = zipfile.ZipFile(out)
    names = z.namelist()
    assert "공고별_준비표.xlsx" in names and "통합본.pdf" in names and "첨부/실적/실적1.pdf" in names
    # 11/04 사용자 결정: 제출 파일 둘 — 통합본.pdf(원본 그대로) + 통합서식.hwpx, 서류 원본은 PDF에 못 넣은 것만
    assert not any(n.startswith("첨부/통합본_순서/") for n in names)
    from pypdf import PdfReader
    assert len(PdfReader(io.BytesIO(z.read("통합본.pdf"))).outline) >= 1
    # 11/04 사용자 결정: 한글은 통합서식.hwpx 하나만 — 서식별 파일은 통합서식을 못 만들 때만
    assert not any(n.startswith(("서식/", "서식_직접기입/")) for n in names)
    # 통합서식.hwpx: 서식 31개가 한 한글 파일에 순서대로(채운 값 포함) — 다시 잘라도 31개
    merged = tmp_path / "m.hwpx"
    merged.write_bytes(z.read("통합서식.hwpx"))
    from quantdocs.forms_cut import cut as recut
    parts = recut(merged, tmp_path / "recut")
    assert len(parts) == 31
    sec = "".join(zipfile.ZipFile(merged).read(n).decode() for n in zipfile.ZipFile(merged).namelist()
                  if n.startswith("Contents/section"))
    assert "(가상)시험회사" in sec and "(가상) 법인 설립" in sec  # 서식14 일반현황·연혁
    assert "(가상) 전시관" in sec and "250,000,000" in sec  # 서식16 실적집계표
    readme = z.read("읽어보기.txt").decode()
    assert "통합서식.hwpx" in readme and "서식_직접기입/" not in readme
    wb = load_workbook(io.BytesIO(z.read("공고별_준비표.xlsx")))
    assert {"자격요건", "통합본 순서", "자동입력", "준비 필요"} <= set(wb.sheetnames)


@needs_sample
def test_web_flow(tmp_path: Path, monkeypatch):
    from http.server import ThreadingHTTPServer

    from quantdocs import web

    enc = vault.seal_folder(_company(tmp_path), PW, tmp_path / "c.enc")
    off = tmp_path / "off"
    off.mkdir()
    (off / "rfp.hwpx").write_bytes((FIXTURES / "jeongseon_culture_center_rfp.hwpx").read_bytes())
    monkeypatch.setattr(vault, "SEALED", enc)
    monkeypatch.setattr(vault, "ENV_FILE", tmp_path / "없는.env")
    monkeypatch.setattr(web, "JOBS", tmp_path / "jobs")
    monkeypatch.setattr(web, "TOKEN", "tok")
    monkeypatch.setenv(vault.ENV, PW)
    monkeypatch.setenv("QUANT_OFFLINE_NOTICE_DIR", str(off))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(path, body=None, token=True):
        url = base + path + ("?t=tok" if token else "")
        req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read(), r.headers

    def wait(job, state):
        for _ in range(240):
            j = json.loads(call(f"/api/job/{job}")[0])
            if j["state"] != state:
                return j
            time.sleep(0.5)
        raise AssertionError("시간 초과")

    try:
        # 회사 자료가 없어도 서식·자격 목록은 보이고, 만들기만 막힘
        monkeypatch.delenv(vault.ENV)
        job0 = json.loads(call("/api/analyze", {"no": "R26BK01790000"})[0])["id"]
        j0 = wait(job0, "running")
        assert j0["state"] == "ready" and j0["vault_ok"] is False and j0["summary"]["forms"], j0
        with pytest.raises(urllib.error.HTTPError):
            call(f"/api/build/{job0}", {})
        monkeypatch.setenv(vault.ENV, PW)
        with pytest.raises(urllib.error.HTTPError):
            call("/api/meta", token=False)
        job = json.loads(call("/api/analyze", {"no": "R26BK01790000"})[0])["id"]
        j = wait(job, "running")
        assert j["state"] == "ready", j
        assert any(f["no"] == 16 for f in j["summary"]["forms"])
        assert j["summary"]["kind"]["id"] == "negotiation" and j["summary"]["kind"]["docs"]
        assert j["notice"]["ref_date"] and j["notice"]["ref_from"].startswith("오늘")  # 오프라인 시험은 게시일 없음
        assert any(it["code"] == "4990" and it["held"] for q in j["summary"]["quals"] for it in q["items"])
        # 만들기 중 취소(12/29): 바로 '불러온 상태'로, 늦게 끝난 작업은 버리고 다시 만들 수 있음
        token = json.loads(call(f"/api/build/{job}", {})[0])["token"]
        call(f"/api/cancel/{job}", {"token": token - 1})  # 지난 만들기의 늦은 취소는 무시
        assert json.loads(call(f"/api/job/{job}")[0])["state"] != "ready"
        call(f"/api/cancel/{job}", {"token": token})
        j = json.loads(call(f"/api/job/{job}")[0])
        assert j["state"] == "ready" and not j["download"] and not web.busy(), j
        with web._build_lock:  # 앞 작업이 끝난 뒤
            pass
        j = json.loads(call(f"/api/job/{job}")[0])
        assert j["state"] == "ready" and not j["download"], j
        call(f"/api/build/{job}", {})
        j = wait(job, "building")
        assert j["state"] == "built" and j["download"], j
        data, headers = call(j["download"])
        assert "통합본.pdf" in zipfile.ZipFile(io.BytesIO(data)).namelist()
        assert any(b["file"] == "실내건축공사업등록증.pdf" for b in j["summary"]["bundle"])
        assert "filename*=UTF-8''" in headers["Content-Disposition"]
    finally:
        srv.shutdown()


def test_detect_kind_and_guide():
    from quantdocs.kinds import detect, guide

    assert detect("협상에의한계약") == "negotiation"
    assert detect("적격심사(지방자치단체)") == "qualified"
    assert detect("", "", {"a": "본 용역은 건설기술용역 사업수행능력평가 기준에 따라"}) == "pq"
    assert detect("", "", {"a": "사업수행능력 평가자료(정량적 지표) 2부 … 협상에 의한 계약"}) == "negotiation"
    assert detect("최저가낙찰") == "other"
    assert "개찰" in guide("qualified")["when"] and "track_record" in guide("qualified")["docs"]


def test_passphrase_from_env_file(tmp_path: Path, monkeypatch):
    """.env 값을 글자 그대로 — '$'·따옴표가 있어도, 윈도우 줄 끝(CRLF)이어도."""
    f = tmp_path / ".env"
    f.write_bytes(b"APP_TOKEN=x\r\nQUANT_VAULT_PASSPHRASE=ab$cd \"ef\"gh12\r\n")
    monkeypatch.setattr(vault, "ENV_FILE", f)
    monkeypatch.setenv(vault.ENV, "bash-mangled")
    assert vault.read_passphrase() == 'ab$cd "ef"gh12'
    monkeypatch.setattr(vault, "ENV_FILE", tmp_path / "none")
    assert vault.read_passphrase() == "bash-mangled"


def test_bundle_pick_by_file_name_and_merge(tmp_path: Path):
    """회사 서류 내용은 안 읽고 파일 이름 키워드로만 골라 원본을 이어 붙임."""
    from pypdf import PdfReader

    from quantdocs.bundle import merge, pick

    pdf = _blank_pdf

    files = {"회사자료_양식.xlsx": b"x", "files/법인/사업자등록증.pdf": pdf(1), "files/법인/인감증명서.pdf": pdf(2),
             "files/법인/실내건축공사업-가상.pdf": pdf(1), "files/직접생산/조형물(~27.6.17).pdf": pdf(3),
             "files/직접생산/책상(~20.1.1).pdf": pdf(1)}
    quals = [{"kind": "필수", "items": [{"name": "실내건축공사업", "code": "4990", "held": True}]},
             {"kind": "필수", "items": [{"name": "조형물", "code": "6012100201", "held": True}]},
             {"kind": "필수", "items": [{"name": "책상", "code": "5610170301", "held": True}]},
             {"kind": "필수", "items": [{"name": "라운지용의자", "code": "5611210501", "held": True}]}]
    submit = ["사업자등록증 사본 1부", "법인 등기부 등본 1부", "직접생산확인증명서", "인감증명서 1부"]
    picks, missing = pick(files, submit, quals, today=dt.date(2026, 11, 3))
    assert [p.path.rsplit("/", 1)[-1] for p in picks] == [
        "사업자등록증.pdf", "조형물(~27.6.17).pdf", "책상(~20.1.1).pdf", "인감증명서.pdf", "실내건축공사업-가상.pdf"]
    assert "지남" in picks[2].note and not picks[1].note
    assert any("등기" in m for m in missing) and any("라운지용의자" in m for m in missing)
    out, skipped = merge(picks, vault.Vault(files), tmp_path / "통합본.pdf")
    toc_pages = 0 if any("목차" in x for x in skipped) else 1  # 목차 장은 한글 글꼴이 있을 때만
    assert len(PdfReader(str(out)).pages) == 8 + toc_pages  # 원본 8쪽
    assert len(PdfReader(str(out)).outline) == 5


def test_manual_forms():
    from quantdocs.build import is_manual

    for n in ("참여인력 자격사항(총괄)", "참여인력 개인별 이력사항", "수행조직 및 인원현황", "사업책임자(PM) 경력",
              "재직증명서", "실적증명서"):
        assert is_manual(n), n
    # 자기평가 심사표는 회사 정보 칸만 채움(점수 칸은 비움, 11/04 서식 24)
    for n in ("입찰참가신청서", "일반현황 및 연혁", "사업수행실적 집계표", "위임장", "청렴계약이행서약서", "사업수행능력평가 자기평가표"):
        assert not is_manual(n), n


def _hp_cell(col, row, text, colspan=1):
    return (f'<hp:tc><hp:subList><hp:p><hp:run charPrIDRef="1"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
            f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{colspan}" rowSpan="1"/></hp:tc>')


def test_track_form_dangjin_shape(tmp_path: Path):
    """11/04 당진 '전시분야 최근 3년간 사업수행실적' — 연번 '1'만 적힌 첫 줄도 채움, 백만원 단위, 비고(단독/공동),
    표 밖 '업 체 명 :' 문단, '계 | 총 실적 금액 : 백만원' 줄."""
    from quantdocs.fill import FillReport, _apply_marks, _cells, _fill_label_paragraphs, _fill_tracks, _set_cell, _spans

    head = ["연번", "① 사업명", "사업기간", "② 계약금액 (단위 : 백만원)", "발주처", "③ 구체적 업무수행 내용", "비고 (단독/공동)"]
    rows = [[_hp_cell(i, 0, h) for i, h in enumerate(head)]]
    rows.append([_hp_cell(i, 1, "1" if i == 0 else "") for i in range(7)])
    rows.append([_hp_cell(i, 2, "") for i in range(7)])
    rows.append([_hp_cell(0, 3, "계"), _hp_cell(1, 3, "총 실적 금액 :          백만원", 6)])
    tbl = "<hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    xml = ('<hs:sec><hp:p><hp:run charPrIDRef="1"><hp:t>업 체 명 :</hp:t></hp:run><hp:linesegarray/></hp:p>'
           f'<hp:p><hp:run>{tbl}</hp:run></hp:p></hs:sec>')
    tracks = [{"사업명": "가상 전시물 제작 설치", "계약일": dt.date(2024, 1, 1), "준공일": dt.date(2024, 6, 30),
               "계약금액(원)": 123_400_000, "분야": "전시·체험"},
              {"사업명": "가상 체험관 조성", "준공일": dt.date(2025, 3, 1), "계약금액(원)": 50_000_000, "지분율(%)": 60}]
    rep = FillReport("x")
    edits = _fill_tracks(xml, _cells(xml, _spans(xml, "tbl")[0]), tracks, rep)
    for cell, lines, keep in sorted(edits, key=lambda e: e[0].start, reverse=True):
        xml = xml[:cell.start] + _set_cell(xml[cell.start:cell.end], lines, keep) + xml[cell.end:]

    class V:
        info = {"회사명": "(주)가상회사"}
    from quantdocs import fill as fill_mod
    orig = fill_mod._value
    fill_mod._value = lambda key, vault: vault.info.get(key, "")
    try:
        xml = _apply_marks(_fill_label_paragraphs(xml, V(), rep), None)
    finally:
        fill_mod._value = orig
    assert rep.rows == 2
    # 11/05 사용자 요청: 금액은 머리글 단위(백만원)와 상관없이 원 단위 전체 — 단위는 담당자가 고침
    for want in ("가상 전시물 제작 설치", "123,400,000", "2024.01.01~<", ">2024.06.30<", "단독", "공동(60%)", ">2<",
                 "총 실적 금액 : 173,400,000 원", "업 체 명 : (주)가상회사"):
        assert want in xml, want
    assert "2024.01.01~2024.06.30" not in xml  # 사업기간은 '~' 뒤에서 줄을 나눔(11/12 사용자 요청)


def test_form_tracks_by_title(monkeypatch):
    from quantdocs import notice
    monkeypatch.setattr(notice, "track_field", lambda n: "전시·체험" if "전시" in n else "기타")
    ref = dt.date(2026, 11, 4)
    tracks = [{"사업명": "전시 A", "준공일": dt.date(2025, 1, 1)}, {"사업명": "전시 B", "준공일": dt.date(2022, 1, 1)},
              {"사업명": "창호 C", "준공일": dt.date(2025, 5, 1)}, {"사업명": "전시 D", "준공일": None},
              {"사업명": "전시 E", "준공일": dt.date(2024, 2, 1)}]
    got, notes = notice.form_tracks("전시분야 최근 3년간 사업수행실적", tracks, ref)
    # 11/05 사용자 요청: 기간 조건만 — 분야로 거르지 않음(창호 C도 넣음), 3년 밖(B)은 뺌, 오래된 것부터
    assert [t["사업명"] for t in got] == ["전시 E", "전시 A", "창호 C"]
    assert notes and "전시 D" in notes[0]


def test_track_rows_keep_largest_when_short():
    from quantdocs.fill import FillReport, _cells, _fill_tracks, _spans

    head = ["연번", "사업명", "계약금액"]
    rows = [[_hp_cell(i, 0, h) for i, h in enumerate(head)]] + [[_hp_cell(i, r, "") for i in range(3)] for r in (1, 2)]
    xml = "<hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    tracks = [{"사업명": n, "계약금액(원)": a} for n, a in (("옛 큰 것", 900), ("작은 것", 100), ("새 큰 것", 800))]
    rep = FillReport("x")
    names = [l[0] for c, l, _ in _fill_tracks(xml, _cells(xml, _spans(xml, "tbl")[0]), tracks, rep) if c.col == 1]
    assert names == ["옛 큰 것", "새 큰 것"] and rep.overflow == 1 and rep.overflow_names == ["작은 것"]


@needs_sample
def test_page_titles_by_font_size():
    """서식 이름 = 페이지에서 가장 큰 글씨(11/04 사용자 결정). 절취선·'정선군수 귀하'·날짜·공고명은 빼고, 줄이 넘어간 제목은 이음."""
    from quantdocs.forms_cut import page_titles

    t = page_titles(FIXTURES / "jeongseon_culture_center_rfp.hwpx", "공고문(정선군 복합문화센터 공간디자인 및 전시물 제작설치).hwpx")
    assert t[1] == "입찰참가 신청서" and t[3] == "공동수급체 합의각서" and t[6] == "청렴계약이행 서약서"
    assert t[13] == "사업수행능력평가자료(표지)" and t[14] == "일반현황 및 연혁"
    assert t[23] == "보안서약서" and t[25] == "가격제안입찰서" and t[31] == "제안서"
    assert 4 not in t  # 하위 서식(4-1·4-2)만 있는 번호는 뺌


def _sz_cell(col, row, text, w, h, run='<hp:run charPrIDRef="1">'):
    body = f"{run}<hp:t>{text}</hp:t></hp:run>" if text else run + "</hp:run>"
    return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0">{body}</hp:p></hp:subList>'
            f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
            f'<hp:cellSz width="{w}" height="{h}"/><hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')


def test_tall_track_row_is_split_and_text_fits():
    """11/04 필암서원 서식16 — 머리줄 아래 '계' 줄 + 세로로 긴 빈 칸 한 줄: 그 줄을 실적 수만큼 나눠 채우고(표 높이 그대로),
    '계' 줄은 넣은 뒤 합계. 칸보다 긴 글은 같은 글꼴에서 크기만 줄인 글자 모양을 머리 정보에 더해 씀."""
    from quantdocs.fill import FillReport, _Chars, _fit_char, _split_tall_rows, _cells, _fill_tracks, _spans

    rows = [[_sz_cell(0, 0, "연번", 2000, 3000), _sz_cell(1, 0, "사업명", 9000, 3000), _sz_cell(2, 0, "계약금액(천원)", 6000, 3000)],
            [_sz_cell(0, 1, "계", 2000, 3000), _sz_cell(1, 1, "", 9000, 3000), _sz_cell(2, 1, "", 6000, 3000)],
            [_sz_cell(0, 2, "", 2000, 30000), _sz_cell(1, 2, "", 9000, 30000), _sz_cell(2, 2, "", 6000, 30000)]]
    xml = '<hp:tbl rowCnt="3" colCnt="3">' + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    tracks = [{"사업명": f"가상 사업 {i}", "계약금액(원)": 10_000_000 * (i + 1)} for i in range(3)]
    xml = _split_tall_rows(xml, _spans(xml, "tbl")[0], len(tracks))
    assert 'rowCnt="5"' in xml
    cells = _cells(xml, _spans(xml, "tbl")[0])
    assert sum(int(re.search(r'height="(\d+)"', xml[c.start:c.end][xml[c.start:c.end].find("cellSz"):]).group(1))
               for c in cells if c.col == 0) == 3000 + 3000 + 30000  # 표 높이 그대로
    rep = FillReport("x")
    vals = {(c.row, c.col): l[0] for c, l, _ in _fill_tracks(xml, cells, tracks, rep)}
    assert rep.rows == 3 and vals[(2, 1)] == "가상 사업 0" and vals[(4, 2)] == "30,000,000" and vals[(1, 2)] == "60,000,000"

    header = ('<hh:charProperties itemCnt="2"><hh:charPr id="0" height="1000"><hh:ratio hangul="100"/></hh:charPr>'
              '<hh:charPr id="1" height="1300"><hh:ratio hangul="100"/></hh:charPr></hh:charProperties>')
    chars = _Chars(header)
    # 11/05 사용자 결정: 채운 글은 11pt — 줄 간격이 보통인 칸은 넘쳐도 줄이지 않고 두 줄로
    cid, note = _fit_char(_sz_cell(1, 0, "", 6000, 1600), "강원특별자치도 정선군 남면 무릉2로 64(공장1층)", chars)
    assert cid == "2" and note == ""
    out = chars.finish()
    assert 'itemCnt="3"' in out and re.search(r'<hh:charPr id="2" height="1100"', out)


def test_track_table_in_frame_with_note_row_is_split():
    """11/18 사용자 제보: 봉평 서식 16 '최근 3년간 사업수행실적' — 쪽 테두리 표 안에 실적표가 있고, 아래 큰 빈 줄의 사업개요 칸에
    '※ 간략하게 기재'가 적혀 있어 빈 줄로 안 보고 나누지도 않음 → 실적 한 건만 들어감. 안쪽 표도 나누고, 안내 칸은 빈 칸으로 봄."""
    from quantdocs.fill import FillReport, _all_tables, _cells, _fill_tracks, _split_tall_rows

    rows = [[_sz_cell(0, 0, "연번", 2000, 3000), _sz_cell(1, 0, "사 업 명", 9000, 3000),
             _sz_cell(2, 0, "계약금액(천원)", 6000, 3000), _sz_cell(3, 0, "사업개요", 6000, 3000)],
            [_sz_cell(0, 1, "1", 2000, 3000), _sz_cell(1, 1, "", 9000, 3000), _sz_cell(2, 1, "", 6000, 3000), _sz_cell(3, 1, "", 6000, 3000)],
            [_sz_cell(0, 2, "", 2000, 30000), _sz_cell(1, 2, "", 9000, 30000), _sz_cell(2, 2, "", 6000, 30000),
             _sz_cell(3, 2, "※ 간략하게 기재", 6000, 30000)]]
    inner = '<hp:tbl rowCnt="3" colCnt="4">' + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    xml = ('<hp:tbl rowCnt="1" colCnt="1"><hp:tr><hp:tc><hp:subList><hp:p><hp:run><hp:t>[서식 16]</hp:t></hp:run></hp:p>'
           f'<hp:p><hp:run>{inner}</hp:run></hp:p></hp:subList><hp:cellAddr colAddr="0" rowAddr="0"/>'
           '<hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc></hp:tr></hp:tbl>')
    tracks = [{"사업명": f"가상 사업 {i}", "계약금액(원)": 100_000_000 * (i + 1)} for i in range(4)]
    for i in range(len(_all_tables(xml))):
        xml = _split_tall_rows(xml, _all_tables(xml)[i], len(tracks))
    tbl = _all_tables(xml)[1]
    assert 'rowCnt="5"' in xml[tbl[0]:tbl[1]] and xml.count("※ 간략하게 기재") == 1
    rep = FillReport("x")
    _fill_tracks(xml, _cells(xml, tbl), tracks, rep)
    assert rep.rows == 4 and rep.overflow == 0


def test_circled_heads_credit_merged_score_and_limit_form(tmp_path: Path):
    """11/18 사용자 제보: 봉평 — 배점기준 머리가 '② 경영상태 평가(5점)'·'③ 기술능력평가(5점)'(원 번호, 쌍점 없음)라 못 읽었고,
    신용등급 표는 머리 '①회사채에 대한 신용평가등급'·점수 칸이 세 줄을 세로로 합침, 등급 글 '①의 BB+, BB°에 준하는 등급'.
    서식 20 정량적 평가 요약서는 '배점한도 | 배점'(빈 '배점' 칸이 자기평점)."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore, read_criteria

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                           f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    tb = lambda rows: "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    credit = tb([[c(0, 0, "①회사채에 대한 신용평가등급"), c(1, 0, "②기업어음에 대한 신용평가등급"), c(2, 0, "③기업신용평가등급"), c(3, 0, "평점")],
                 [c(0, 1, "A+, A°, A-"), c(1, 1, "A2+"), c(2, 1, "①의 A+, A°, A-에 준하는 등급"), c(3, 1, "5")],
                 [c(0, 2, "BBB+, BBB°, BBB-"), c(1, 2, "A3+"), c(2, 2, "①의 BBB+, BBB°, BBB-에 준하는 등급"), c(3, 2, "4", 1, 2)],
                 [c(0, 3, "BB+, BB°"), c(1, 3, "B+"), c(2, 3, "①의 BB+, BB°에 준하는 등급")]])
    staff = tb([[c(0, 0, "특급기술자"), c(1, 0, "고급기술자"), c(2, 0, "중급기술자"), c(3, 0, "초급기술자")],
                [c(0, 1, "1"), c(1, 1, "0.8"), c(2, 1, "0.6"), c(3, 1, "0.4")]])
    rfp = (p("- 기술능력평가 : 90점(정량적 평가 20점, 정성적 평가 70점)") + p("② 경영상태 평가(5점)") + credit
           + p("③ 기술능력평가(5점)") + staff + p("③-1 기술능력평가:(5점)") + p("❍ 정성적 평가 (70점) : 기술제안 평가"))
    src = _mini_hwpx(tmp_path / "r.hwpx", rfp)
    crit = {x.kind: x for x in read_criteria([src])}
    assert crit["credit"].points == 5 and crit["staff"].points == 5
    assert crit["staff"].per_grade == {"특급": 1.0, "고급": 0.8, "중급": 0.6, "초급": 0.4}
    form = tb([[c(0, 0, "항목"), c(1, 0, "세부항목"), c(2, 0, "배점한도"), c(3, 0, "배점")],
               [c(0, 1, "경영상태"), c(1, 1, "(해당등급 표기)"), c(2, 1, "5점"), c(3, 1, "")],
               [c(0, 2, "기술능력"), c(1, 2, "(해당등급 및 인원표기)"), c(2, 2, "5점"), c(3, 2, "")]])
    fsrc = _mini_hwpx(tmp_path / "f.hwpx", form)
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+", "신용평가 종류": "기업신용평가등급"},
                    staff=[{"이름": "가상1", "등급": "특급", "입사일": "2015-01-01"}, {"이름": "가상2", "등급": "고급", "입사일": "2015-01-01"}])
    fill_hwpx(fsrc, tmp_path / "o.hwpx", v, self_scores=SelfScore(list(crit.values()), v, _dt.date(2026, 11, 18)))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {tuple(map(int, re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', m).groups())): re.sub(r"<[^>]+>", "", m)
           for m in re.findall(r"<hp:tc>.*?</hp:tc>", sec, re.S)}
    assert got[(3, 1)] == "4" and got[(3, 2)] == "1.8", got
    assert got[(1, 1)] == "BB+" and got[(1, 2)] == "(해당등급 및 인원표기)", got  # 경영상태 등급 표기 칸 = 등급(11/18 사용자 요청)


def test_qualification_rows_merge_docs_and_name_only(tmp_path: Path, monkeypatch):
    """11/04 필암서원: 공고문·제안요청서의 '또는' 묶음을 하나로, 이름만 적힌 중소기업확인서도 한 줄, 통합본에 코드 서류 그대로."""
    from nego import attachments
    from quantdocs import g2b
    from quantdocs.bundle import pick

    texts = {
        "공고문.hwpx": "3. 입찰참가자격\n가. 아래의 자격을 모두 갖춘 자\n"
                      "1) 정보통신공사업(업종코드 0036) 입찰참가자격으로 등록한 업체\n"
                      "2) 산업디자인전문회사(환경디자인 : 업종코드 4442 또는 종합디자인 : 업종코드 4444) 입찰참가자격으로 등록한 업체\n"
                      "3) 실물모형및전시물(6010989901)을 등록하고 직접생산확인증명서(세부품명번호 6010989901)를 소지한 업체\n"
                      "4) 「중소기업기본법」에 따른 중소기업자로서 중소기업·소상공인확인서를 소지한 업체\n"
                      "4. 입찰방법\n가. 전자입찰",
        "제안요청서.hwpx": "1. 입찰참가자격\n가. 아래의 자격을 모두 갖춘 자\n"
                         "1) 산업디자인전문회사(환경디자인 : 업종코드 4442 또는 종합디자인 : 업종코드 4444) 또는 "
                         "공공디자인전문회사 (업종코드 6484) 입찰참가자격으로 등록한 업체\n2. 과업 내용\n가. 기획",
    }
    paths = []
    for name in texts:
        (tmp_path / name).write_bytes(name.encode())
        paths.append(tmp_path / name)
    monkeypatch.setattr(attachments, "extract_text", lambda data, ext: texts[data.decode()])
    v = vault.Vault({"files/정보통신공사업등록증.pdf": b"", "files/중소기업확인서(~27.3.31).pdf": b"", "files/직접생산_실물.pdf": b""},
                    docs=[{"서류 이름": "직접생산확인증명서", "파일 이름": "직접생산_실물.pdf", "업종코드·세부품명번호": "6010989901"},
                          {"서류 이름": "정보통신공사업 등록증", "파일 이름": "정보통신공사업등록증.pdf", "업종코드·세부품명번호": "0036"}])
    rows = g2b.qualification_rows(paths, v.held_codes(), v, ["정보통신공사업", "엔지니어링사업"])
    kinds = [(r["kind"], [i["code"] or i["name"] for i in r["items"]]) for r in rows]
    assert ("이 중 하나", ["4442", "4444", "6484"]) in kinds
    assert sum(1 for k in kinds if "4442" in k[1]) == 1  # 문서별로 두 줄 나오지 않음
    assert ("필수", ["0036"]) in kinds and ("필수", ["6010989901"]) in kinds
    assert ("필수 서류", ["중소기업·소상공인 확인서"]) in kinds
    assert ("나라장터 면허제한", ["엔지니어링사업"]) in [(k, [n.split("(")[0] for n in c]) for k, c in kinds]
    assert not any(k == "나라장터 면허제한" and "0036" in c for k, c in kinds)  # 첨부에 있는 업종은 다시 안 넣음
    prod = next(i for r in rows for i in r["items"] if i["code"] == "6010989901")
    assert prod["need"] == "직접생산확인증명서" and prod["paths"] == ["files/직접생산_실물.pdf"]
    sme = next(i for r in rows for i in r["items"] if i["name"].startswith("중소기업"))
    assert sme["held"] and sme["paths"] == ["files/중소기업확인서(~27.3.31).pdf"]
    picks, _ = pick(list(v.files), [], rows, dt.date(2026, 11, 4))
    got = [p.path for p in picks]
    assert "files/직접생산_실물.pdf" in got and "files/중소기업확인서(~27.3.31).pdf" in got and "files/정보통신공사업등록증.pdf" in got


def test_bundle_pick_one_of_group():
    """'이 중 하나' 묶음은 서류가 있는 첫 자격 하나만 통합본에(11/04)."""
    from quantdocs.bundle import pick

    files = ["files/환경디자인.pdf", "files/종합디자인.pdf", "files/공공디자인.pdf"]
    quals = [{"kind": "이 중 하나", "items": [
        {"name": "산업디자인전문회사(환경디자인분야)", "code": "4442", "held": True, "paths": []},
        {"name": "산업디자인전문회사(종합디자인분야)", "code": "4444", "held": True, "paths": ["files/종합디자인.pdf"]},
        {"name": "공공디자인 전문회사", "code": "6484", "held": True, "paths": ["files/공공디자인.pdf"]}]}]
    picks, missing = pick(files, [], quals, dt.date(2026, 11, 4))
    assert [p.path for p in picks] == ["files/종합디자인.pdf"] and not missing
    picks, missing = pick([], [], quals, dt.date(2026, 11, 4))
    assert not picks and len(missing) == 1 and " 또는 " in missing[0]


def test_fit_one_line_when_line_spacing_below_100():
    """11/04 필암서원 주소 칸 — 줄 간격 50% 문단에 12pt 주소가 두 줄로 넘어가 글이 겹쳤음 → 한 줄에 들어가게 글자를 줄임.
    (11/05 채운 글 11pt 결정 뒤에도 이런 칸만 예외로 줄임)"""
    from quantdocs.fill import _Chars, _fit_char, _text_width

    addr = "강원특별자치도 정선군 남면 무릉2로 64(공장1층)"
    header = ('<hh:charProperties itemCnt="2"><hh:charPr id="0" height="1000"><hh:ratio hangul="100"/></hh:charPr>'
              '<hh:charPr id="1" height="1200"><hh:ratio hangul="100"/></hh:charPr></hh:charProperties>'
              '<hh:paraProperties itemCnt="2"><hh:paraPr id="0"><hh:lineSpacing type="PERCENT" value="50" unit="HWPUNIT"/></hh:paraPr>'
              '<hh:paraPr id="1"><hh:lineSpacing type="PERCENT" value="160" unit="HWPUNIT"/></hh:paraPr></hh:paraProperties>')
    chars = _Chars(header)
    cid, note = _fit_char(_sz_cell(1, 0, "", 19477, 2397), addr, chars)  # 실제 칸 크기
    assert cid and "줄여" in note
    h = int(re.search(rf'<hh:charPr id="{cid}" height="(\d+)"', chars.finish()).group(1))
    assert _text_width(addr, h, 1.0) <= (19477 - 282) * 0.95  # 한 줄에 들어감
    assert h < 1100
    # 줄 간격 160%인 칸은 11pt 그대로 두 줄로(칸 높이가 모자라도 줄이지 않음 — 11/05 사용자 결정)
    tall = _sz_cell(1, 0, "", 19477, 1500).replace('paraPrIDRef="0"', 'paraPrIDRef="1"')
    cid2, note2 = _fit_char(tall, addr, chars)
    assert note2 == "" and re.search(rf'<hh:charPr id="{cid2}" height="1100"', chars.finish())


def test_amount_cell_shrinks_to_one_line_even_with_normal_spacing():
    """11/12 필암 실적 표 '계약금액(천원)' 칸 — 원 단위 금액 '1,210,000,000'이 좁은 칸에서 두 줄로 잘림 →
    금액 칸만 줄 간격이 보통(160%)이어도 한 줄에 들어가게 글자를 줄임(사용자 결정: 원 단위는 그대로)."""
    from quantdocs.fill import _Chars, _fit_char, _text_width

    amount, width = "1,210,000,000", 7000
    header = ('<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"><hh:ratio hangul="100"/></hh:charPr></hh:charProperties>'
              '<hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:lineSpacing type="PERCENT" value="160" unit="HWPUNIT"/></hh:paraPr>'
              '</hh:paraProperties>')
    chars = _Chars(header)
    assert _text_width(amount, 1100, 1.0) > (width - 282) * 0.95  # 11pt면 넘침
    cell = _sz_cell(1, 0, "", width, 1600, run='<hp:run charPrIDRef="0">')
    _cid, note = _fit_char(cell, amount, chars)
    assert note == ""  # 보통 칸은 예전처럼 줄이지 않음
    cid, note = _fit_char(cell, amount, chars, one_line=True)
    h = int(re.search(rf'<hh:charPr id="{cid}" height="(\d+)"', chars.finish()).group(1))
    assert "줄여" in note and "겹칠" not in note and h < 1100 and _text_width(amount, h, 1.0) <= (width - 282) * 0.95


def test_unfinished_tracks_are_never_counted(monkeypatch):
    """11/04 사용자 확인: 수행실적은 준공된 것만 — 기간 요건이 없는 서식·공고여도 진행 중(준공일이 기준일 뒤)·준공일 없는 실적은 뺌."""
    from quantdocs import notice
    from quantdocs.notice import TrackReq, track_candidates, unfinished

    monkeypatch.setattr(notice, "track_field", lambda n: "전시·체험")
    ref = dt.date(2026, 11, 4)
    tracks = [{"사업명": "끝난 것", "준공일": dt.date(2026, 3, 1), "계약금액(원)": 3e8},
              {"사업명": "진행 중", "준공일": dt.date(2027, 2, 28), "계약금액(원)": 5e8},
              {"사업명": "날짜 없음", "준공일": None, "계약금액(원)": 2e8}]
    got, notes = notice.form_tracks("전시분야 사업수행실적", tracks, ref)  # 제목에 기간 없음
    assert [t["사업명"] for t in got] == ["끝난 것"]
    assert any("진행 중" in n and "준공 전" in n for n in notes) and any("날짜 없음" in n for n in notes)
    assert [t["사업명"] for t in track_candidates(TrackReq("", "", None, None, False), tracks, ref)] == ["끝난 것"]
    assert unfinished(tracks, ref) == ["진행 중", "날짜 없음"]


def test_filled_digits_use_hangul_font():
    """11/04 제보: 서식 글자 모양이 한글 휴먼명조·영문 HCI Poppy라 채운 사업자번호·주소의 숫자 글꼴이 달라 보임
    → 채운 글은 숫자·영문도 한글과 같은 글꼴(문서 글꼴 목록에 있는 것만 — 새로 더하지 않음)."""
    from quantdocs.fill import _Chars

    header = ('<hh:fontfaces><hh:fontface lang="HANGUL" fontCnt="1"><hh:font id="0" face="휴먼명조" type="TTF"/></hh:fontface>'
              '<hh:fontface lang="LATIN" fontCnt="2"><hh:font id="0" face="HCI Poppy" type="TTF"/><hh:font id="1" face="휴먼명조" type="TTF"/></hh:fontface>'
              '<hh:fontface lang="SYMBOL" fontCnt="1"><hh:font id="0" face="HCI Poppy" type="TTF"/></hh:fontface></hh:fontfaces>'
              '<hh:charProperties itemCnt="2"><hh:charPr id="0" height="1300"><hh:fontRef hangul="0" latin="0" hanja="0" symbol="0"/>'
              '<hh:ratio hangul="90"/></hh:charPr>'
              '<hh:charPr id="1" height="1000"><hh:fontRef hangul="0" latin="1" symbol="0"/></hh:charPr></hh:charProperties>')
    chars = _Chars(header)
    new = chars.variant("0")
    assert new == "2" and chars.variant("1") == "3"  # 11/11: 기호 목록에도 휴먼명조를 더해 기호까지 휴먼명조
    small = chars.variant("0", 900)
    out = chars.finish()
    assert re.search(r'<hh:charPr id="2" height="1300"><hh:fontRef hangul="0" latin="1" hanja="0" symbol="1"/>', out)
    assert re.search(rf'<hh:charPr id="{small}" height="900"><hh:fontRef hangul="0" latin="1"', out)
    assert 'itemCnt="5"' in out and out.count("<hh:font ") == 5  # 기호 목록에만 휴먼명조 하나 더함(이미 있는 언어는 그대로)


def test_read_history_formats():
    from quantdocs.importer import read_history

    text = ("회사 연혁\n2005. 03. 15 (주)가상 법인 설립\n2010년 7월 실내건축공사업 등록\n- 2012.11 산업디자인전문회사 신고\n"
            "2018\n03. 직접생산확인 취득\n11월 공장 이전\n주요 실적은 별첨\n2099.13 잘못된 달")
    got = read_history(text)
    assert [h["내용"] for h in got] == ["(주)가상 법인 설립", "실내건축공사업 등록", "산업디자인전문회사 신고", "직접생산확인 취득", "공장 이전"]
    assert got[0]["연월일"] == dt.date(2005, 3, 15) and got[1]["연월일"] == "2010.07" and got[3]["연월일"] == "2018.03"


def test_enrich_vault_from_pdfs_and_fill_bracketed_history_label(tmp_path: Path, monkeypatch):
    """11/04 제보: 연혁 칸 '〈 주요연혁(요약) 〉'이 양식만 보임 — 이름표가 괄호 때문에 8자를 넘어 건너뜀 + 연혁·전화번호를
    회사 서류 PDF(연혁·경쟁입찰참가자격등록증)에서 읽어 채움. 회사정보 시트 값이 먼저, 스캔본은 알림."""
    from quantdocs import importer
    from quantdocs.fill import fill_hwpx

    texts = {b"hist": "2005.03.15 법인 설립\n2010.07 실내건축공사업 등록\n2019.05 본사 이전",
             b"reg": "경쟁입찰참가자격등록증\n상호 (주)가상\n전 화 번 호 033-123-4567\n팩 스 번 호 033-123-4568",
             b"scan": ""}
    monkeypatch.setattr(importer, "_TEXT_CACHE", {})
    monkeypatch.setattr(importer, "_bytes_pdf_text", lambda data: texts[data])
    v = vault.Vault({"files/회사연혁.pdf": b"hist", "files/경쟁입찰참가자격등록증.pdf": b"reg", "files/입찰참가 스캔.pdf": b"scan",
                     "files/책상.pdf": b"scan"},
                    info={"회사명": "(주)가상", "팩스번호": "02-000-0000"},
                    history=[{"연월일": dt.date(2005, 3, 15), "내용": "법인 설립"}])
    notes = importer.enrich_vault(v)
    assert v.info["전화번호"] == "033-123-4567" and v.info["팩스번호"] == "02-000-0000"  # 시트 값이 먼저
    assert len(v.history) == 3 and any("연혁 3줄" in n for n in notes)
    assert any("입찰참가 스캔.pdf" in n for n in notes) and not any("책상" in n for n in notes)

    cell = lambda col, row, text, span=1: (
        f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
        f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="1"/></hp:tc>')
    tbl = ('<hp:tbl rowCnt="2" colCnt="2"><hp:tr>' + cell(0, 0, "전 화 번 호") + cell(1, 0, "") + "</hp:tr><hp:tr>"
           + cell(0, 1, "〈 주요연혁(요약) 〉", 2) + "</hp:tr></hp:tbl>")
    src = tmp_path / "f.hwpx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/section0.xml", f'<hs:sec><hp:p><hp:run>{tbl}</hp:run></hp:p></hs:sec>')
    rep = fill_hwpx(src, tmp_path / "o.hwpx", v)
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    assert "033-123-4567" in xml and "2010.07  실내건축공사업 등록" in xml and "〈 주요연혁(요약) 〉" in xml
    assert any(f.startswith("연혁 → 3줄") for f in rep.filled)


def _mini_hwpx(path: Path, body: str) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/section0.xml", f"<hs:sec>{body}</hs:sec>")
    return path


def _c(col, row, text, span=1):
    return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
            f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="1"/></hp:tc>')


def _tbl(rows):
    return "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"


def test_proxy_form_phone_fax_rrn_and_none_rule(tmp_path: Path):
    """11/04 제보(위임장·참가신청서·공동수급 대표자 선임계·행정처분내용): 전화·팩스(시트 항목 이름이 달라도), '사무실' 칸,
    대표자 줄 주민등록번호는 뒷자리 '*', 대리인 줄·휴대폰 칸은 비움, '해당 없음' 안내가 있는 빈 표엔 '해당 없음'."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "대표전화": "033-111-2222", "FAX": "033-111-3333",
                              "대표자 주민등록번호": "800101-1234567"})
    proxy = _tbl([
        [_c(0, 0, "대 표 자"), _c(1, 0, "홍길동"), _c(2, 0, "주민등록번호"), _c(3, 0, "")],
        [_c(0, 1, "전 화 번 호"), _c(1, 1, "")],
        [_c(0, 2, "성 명"), _c(1, 2, ""), _c(2, 2, "주민등록번호"), _c(3, 2, "")],
        [_c(0, 3, "전 화 번 호(휴대폰번호)"), _c(1, 3, "")],
        [_c(0, 4, "사무실"), _c(1, 4, ""), _c(2, 4, "FAX"), _c(3, 4, "")]])
    rep = fill_hwpx(_mini_hwpx(tmp_path / "p.hwpx", proxy), tmp_path / "po.hwpx", v)
    xml = zipfile.ZipFile(tmp_path / "po.hwpx").read("Contents/section0.xml").decode()
    assert xml.count("800101-1******") == 1 and "1234567" not in xml  # 대표자 줄만, 뒷자리 없음
    assert xml.count("033-111-2222") == 2 and xml.count("033-111-3333") == 1  # 신청인 전화·사무실 / FAX, 휴대폰 칸은 비움
    assert any("주민등록번호" in f for f in rep.filled)

    sanction = ('<hp:p><hp:run charPrIDRef="0"><hp:t>※ 해당사항이 없을 경우에는 “해당 없음”을 기재</hp:t></hp:run></hp:p>'
                + _tbl([[_c(i, 0, h) for i, h in enumerate(["업 체 명", "용 역 명", "지정기관"])]]
                       + [[_c(i, r, "") for i in range(3)] for r in (1, 2)]))
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", sanction), tmp_path / "so.hwpx", v)
    xml = zipfile.ZipFile(tmp_path / "so.hwpx").read("Contents/section0.xml").decode()
    assert xml.count("해당 없음") == 2  # 안내 문구 + 첫 칸
    # 안내가 없는 서식의 빈 표는 그대로
    fill_hwpx(_mini_hwpx(tmp_path / "n.hwpx", sanction.split("</hp:p>", 1)[1]), tmp_path / "no.hwpx", v)
    assert "해당 없음" not in zipfile.ZipFile(tmp_path / "no.hwpx").read("Contents/section0.xml").decode()


def test_enrich_ocr_scanned_and_masked_rrn(monkeypatch):
    from quantdocs import importer

    monkeypatch.setattr(importer, "_TEXT_CACHE", {})
    monkeypatch.setattr(importer, "_bytes_pdf_text", lambda data: "")  # 모두 스캔본
    ocr = {b"seal": "법인인감증명서\n상 호 : 주식회사 가상\n대표이사 홍길동\n(800101-1234567)",
           b"hist": "사업연혁\n2005.03.15 법인 설립\n2012.11 산업디자인전문회사 신고"}
    monkeypatch.setattr(importer, "_ocr_pdf", lambda data: ocr[data])
    v = vault.Vault({"files/인감증명서.pdf": b"seal", "files/사업연혁.pdf": b"hist"})
    notes = importer.enrich_vault(v)
    assert v.info["대표자 주민등록번호"] == "800101-1******"  # 뒷자리는 남기지 않음
    assert [h["내용"] for h in v.history] == ["법인 설립", "산업디자인전문회사 신고"]
    assert any("OCR" in n for n in notes)
    monkeypatch.setattr(importer, "_ocr_pdf", lambda data: None)  # 도구 없음
    notes = importer.enrich_vault(vault.Vault({"files/사업연혁.pdf": b"hist"}))
    assert any("Tesseract" in n for n in notes)


def test_enrich_recognizes_registration_by_content(monkeypatch):
    """11/04 제보: 등록증 PDF에 전화·팩스·대표자 주민번호(뒷자리 가림)가 다 적혀 있는데 못 읽음 — 파일 이름에 '참가자격'이 없어서.
    글 내용('경쟁입찰참가자격등록증')으로 서류 종류를 알아봄. OCR 필요 없음(글이 있는 PDF)."""
    from quantdocs import importer

    text = ("1 / 3\n경쟁입찰참가자격등록증\n한글상호 주식회사 가상\n전 화 번 호 031-000-1111 팩 스 번 호 02-000-2222\n"
            "대표자 정보\n성명 주민등록번호 E - Mail 대표자휴대폰 대표\n대표자여부\n대표자구분\n공동 각자\n홍길동 800101-1******")
    monkeypatch.setattr(importer, "_TEXT_CACHE", {})
    monkeypatch.setattr(importer, "_bytes_pdf_text", lambda data: text if data == b"reg" else "견적서 내용")
    monkeypatch.setattr(importer, "_ocr_pdf", lambda data: (_ for _ in ()).throw(AssertionError("OCR 쓰면 안 됨")))
    v = vault.Vault({"files/나라장터 출력.pdf": b"reg", "files/견적.pdf": b"etc"})
    importer.enrich_vault(v)
    assert v.info["전화번호"] == "031-000-1111" and v.info["팩스번호"] == "02-000-2222"
    assert v.info["대표자 주민등록번호"] == "800101-1******"


def test_inline_tel_fax_and_seal_placeholders(tmp_path: Path):
    """11/04 제보(제안 제출서·참가신청서): 값 칸에 'TEL :      FAX :'·'(인)'이 미리 적혀 있어 '빈 칸 아님'으로 건너뜀
    → 빈자리에 전화·팩스를 넣고, '(인)' 앞에 대표자·회사명(대표성명)을 씀."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "전화번호": "033-111-2222", "팩스번호": "033-111-3333"})
    body = _tbl([
        [_c(0, 0, "대 표 자"), _c(1, 0, "                 (인)")],
        [_c(0, 1, "전화번호"), _c(1, 1, "TEL :              FAX : ")],
        [_c(0, 2, "상호·법인명(대표성명)"), _c(1, 2, "(인)"), _c(2, 2, "(인)")],
        [_c(0, 3, "비 고"), _c(1, 3, "기타 : 없음")]])
    rep = fill_hwpx(_mini_hwpx(tmp_path / "f.hwpx", body), tmp_path / "o.hwpx", v)
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    assert re.search(r"TEL : 033-111-2222 +FAX : 033-111-3333", xml)
    assert "홍길동   (인)" in xml and "(주)가상 홍길동   (인)" in xml
    assert xml.count("(인)") == 3  # 공동참여자 칸 '(인)'은 그대로
    assert "기타 : 없음" in xml and any("TEL" in f for f in rep.filled)


def test_signature_lines_inside_body_cell_and_rrn_not_corporate(tmp_path: Path):
    """11/04 제보(서식 2·8): 서식 본문 칸 안 '대표자 :      (인)' 줄(글 안 탭 포함)도 채움, 한 줄짜리 이름표 칸엔 안 씀.
    대표자 주민번호에 법인등록번호(110111-…)를 잡지 않음."""
    from quantdocs.fill import fill_hwpx
    from quantdocs.importer import masked_rrn

    assert masked_rrn("대 표 자 : 홍길동\n법인등록번호 : 110111-4182971") == ""
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    body_cell = ('<hp:tc><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>위와 같이 위임합니다.</hp:t></hp:run></hp:p>'
                 '<hp:p><hp:run charPrIDRef="0"><hp:t><hp:tab width="4000"/>대표자 :                (인)</hp:t></hp:run></hp:p></hp:subList>'
                 '<hp:cellAddr colAddr="0" rowAddr="1"/><hp:cellSpan colSpan="2" rowSpan="1"/></hp:tc>')
    xml = ("<hp:p><hp:run><hp:tbl><hp:tr>" + _c(0, 0, "업체명 :") + _c(1, 0, "") + "</hp:tr><hp:tr>" + body_cell
           + "</hp:tr></hp:tbl></hp:run></hp:p>")
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", xml), tmp_path / "so.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "so.hwpx").read("Contents/section0.xml").decode()
    assert re.search(r"대표자 : 홍길동 +\(인\)", out)
    assert out.count("(주)가상") == 1  # 이름표 칸 '업체명 :'은 그대로, 옆 칸에만


def test_enrich_warns_when_phone_or_rrn_missing(monkeypatch):
    """11/04 제보: 서버에서 전화번호·주민번호 칸이 계속 비어도 이유가 안 보임 → 못 찾으면 이유·할 일을 알림, 점검 보고(report)도 줌."""
    from quantdocs import importer

    monkeypatch.setattr(importer, "_TEXT_CACHE", {})
    monkeypatch.setattr(importer, "_bytes_pdf_text", lambda data: "" if data == b"scan" else "견적서 — 전시물 제작 설치 비용 내역 합계 금액 확인")
    v = vault.Vault({"files/스캔1.pdf": b"scan", "files/견적.pdf": b"etc"}, info={"회사명": "(주)가상"})
    rows: list = []
    notes = importer.enrich_vault(v, rows)
    assert any("전화번호를 찾지 못해" in n and "등록증으로 알아본 PDF가 없음" in n and "스캔본 1개" in n for n in notes)
    assert any("주민등록번호" in n for n in notes)
    assert ("스캔1.pdf", "스캔본(이름으로 종류를 몰라 안 읽음)", "") in rows
    v2 = vault.Vault({}, info={"대표전화": "02-1", "대표자 주민등록번호": "800101-*******"})
    assert not any("⚠" in n for n in importer.enrich_vault(v2))


def test_loose_pdf_in_quant_docs_folder(tmp_path: Path, monkeypatch):
    """11/04 사용자 요청: 묶음에 안 넣은 jiil-quant-docs 폴더의 '경쟁입찰참가등록증.pdf'도 읽음 — 서식 채우기·통합본 둘 다.
    같은 이름이 묶음에 있으면 묶음 것, 하위 폴더는 안 봄."""
    from quantdocs import importer
    from quantdocs.bundle import pick

    loose = tmp_path / "jiil-quant-docs"
    (loose / "vault").mkdir(parents=True)
    (loose / "경쟁입찰참가등록증.pdf").write_bytes(b"reg")
    (loose / "사업자등록증.pdf").write_bytes(b"other")
    (loose / "vault" / "안쪽.pdf").write_bytes(b"x")
    v = vault.Vault({"files/사업자등록증.pdf": b"inner"})
    vault.add_loose(v, loose)
    assert v.loose == ["경쟁입찰참가등록증.pdf"] and v.files["files/사업자등록증.pdf"] == b"inner"
    monkeypatch.setattr(importer, "_TEXT_CACHE", {})
    monkeypatch.setattr(importer, "_bytes_pdf_text", lambda data: "경쟁입찰참가자격등록증\n전 화 번 호 031-000-1111 팩 스 번 호 02-000-2222"
                        if data == b"reg" else "사업자등록증 내용이 들어 있는 문서입니다 확인용")
    notes = importer.enrich_vault(v)
    assert v.info["전화번호"] == "031-000-1111" and any("묶음 밖 PDF" in n for n in notes)
    picks, _ = pick(list(v.files), ["입찰참가자격 등록증"], [], dt.date(2026, 11, 4))
    assert "files/경쟁입찰참가등록증.pdf" in [p.path for p in picks]


def test_fill_tagged_labels_bare_lines_title_and_biz_kind(tmp_path: Path):
    """11/04 필암서원 비교: '상호<fwSpace/>또는 법인명' 이름표, '대표사 업체명'·'생년월일(사업자등록번호)', 줄 전체 칸 '◦대표자 :',
    '대표이사 :  (인)'·'신청인(대표자) :  (인 또는 서명)', 쌍점 없는 '주  소 / 상  호 / 대표자' 줄, 입찰명, 업태·종목."""
    from quantdocs.fill import fill_hwpx
    from quantdocs.importer import read_bizreg

    biz = read_bizreg("사 업 의 종 류 :\n:\n업태 사업시설 관리, 사업지원 및 임대 서\n비스업\n제조\n"
                      "종목 전시, 컨벤션 및 행사 대행업\n실물모형제작\n(별지 출력)발 급 사 유 : 정정")
    assert biz["업태"] == "사업시설 관리, 사업지원 및 임대 서비스업" and biz["종목"] == "전시, 컨벤션 및 행사 대행업"
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선", "사업자등록번호": "123-45-67890",
                              "업태": "서비스업", "종목": "행사대행"})

    def para(t):
        return f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    tbl = ("<hp:p><hp:run><hp:tbl><hp:tr>" + _c(0, 0, "상호<hp:fwSpace/>또는<hp:fwSpace/>법인명") + _c(1, 0, "")
           + _c(2, 0, "대표사 업체명") + _c(3, 0, "") + "</hp:tr><hp:tr>" + _c(0, 1, "생년월일(사업자등록번호)") + _c(1, 1, "")
           + _c(2, 1, "사업분야") + _c(3, 1, " 업태 :          종목 : ") + "</hp:tr><hp:tr>" + _c(0, 2, "입 찰 건 명") + _c(1, 2, "")
           + "</hp:tr></hp:tbl></hp:run></hp:p>")
    cover = "<hp:p><hp:run><hp:tbl><hp:tr>" + _c(0, 0, "◦대표자 : ") + "</hp:tr></hp:tbl></hp:run></hp:p>"
    body = (tbl + cover + para("대표이사 :            (인)") + para("신청인(대표자) :          (인 또는 서명)")
            + para("   주  소   ") + para("   상  호   ") + para("   대표자 ") + para("귀하") + para("주소"))
    fill_hwpx(_mini_hwpx(tmp_path / "t.hwpx", body), tmp_path / "to.hwpx", v, title="가상 전시 제작")
    out = zipfile.ZipFile(tmp_path / "to.hwpx").read("Contents/section0.xml").decode()
    assert out.count("(주)가상") == 3  # 상호 칸 · 대표사 업체명 칸 · 상  호 줄
    assert "123-45-67890" in out and "가상 전시 제작" in out
    assert "업태 : 서비스업" in out and "종목 : 행사대행" in out
    assert "◦대표자 : 홍길동" in out
    assert re.search(r"대표이사 : 홍길동 +\(인\)", out) and re.search(r"신청인\(대표자\) : 홍길동 +\(인 또는 서명\)", out)
    assert "주  소   강원 정선" in out and "대표자   홍길동" in out
    assert "<hp:t>주소</hp:t>" in out  # 혼자 있는 '주소' 줄(제목일 수 있음)은 그대로


def test_number_cells_follow_centered_sibling(tmp_path: Path):
    """11/04 사용자 요청(서식 1): 같은 열 번호 칸 중 FAX만 가운데 정렬 → 법인등록번호·전화도 가운데로. 주소(글)는 그대로."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties>'
              '<hh:paraPr id="0"><hh:align horizontal="JUSTIFY"/></hh:paraPr>'
              '<hh:paraPr id="7"><hh:align horizontal="CENTER"/></hh:paraPr></hh:head>')
    fax = ('<hp:tc><hp:subList><hp:p paraPrIDRef="7"><hp:run charPrIDRef="0"><hp:t></hp:t></hp:run></hp:p></hp:subList>'
           '<hp:cellAddr colAddr="1" rowAddr="3"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    body = _tbl([[_c(0, 0, "법인등록번호"), _c(1, 0, "")], [_c(0, 1, "주소"), _c(1, 1, "")],
                 [_c(0, 2, "전 화"), _c(1, 2, "")], [_c(0, 3, "FAX"), fax]])
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"법인등록번호": "110111-1234567", "주소": "강원 정선", "전화번호": "033-111-2222", "팩스번호": "033-111-3333"})
    fill_hwpx(src, tmp_path / "ao.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "ao.hwpx").read("Contents/section0.xml").decode()
    para = {t: re.search(rf'paraPrIDRef="(\d+)"(?:(?!paraPrIDRef).)*?{re.escape(t)}', out, re.S).group(1)
            for t in ("110111-1234567", "강원 정선", "033-111-2222", "033-111-3333")}
    # 주소(글)는 가운데로 안 바꿈 — 원래 양쪽 정렬이라 왼쪽 정렬 사본(11/05: 넘친 줄 글자 사이 벌어짐 방지)
    assert para == {"110111-1234567": "7", "강원 정선": "8", "033-111-2222": "7", "033-111-3333": "7"}
    # 11/11 '접수자전화(전자우편)' = '전화 (이메일)'도 번호 칸처럼 가운데
    body = _tbl([[_c(0, 0, "FAX"), fax.replace('rowAddr="3"', 'rowAddr="0"')], [_c(0, 1, "접수자전화(전자우편)"), _c(1, 1, "")]])
    src = _mini_hwpx(tmp_path / "b.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v.info["이메일"] = "a@b.kr"
    fill_hwpx(src, tmp_path / "bo.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "bo.hwpx").read("Contents/section0.xml").decode()
    assert re.search(r'paraPrIDRef="7"(?:(?!paraPrIDRef).)*?033-111-2222 \(a@b\.kr\)', out, re.S)


def test_seal_cell_seal_stays_in_place(tmp_path: Path):
    """'(인)'만 있던 표 칸에 이름을 넣어도 '(인)'은 원래 서식 자리 그대로(11/27 사용자 '원래 자리로' — 11/11 '(인)은 칸 오른쪽 끝'·
    11/04 '가운데 정렬'을 대체). 오른쪽·가운데 정렬 칸 모두 — 왼쪽 정렬 + 왼쪽 여백 사본으로 이름이 (인) 바로 앞에서 끝남."""
    from quantdocs.fill import _Chars, _seal_spots, fill_hwpx

    mg = lambda left: ('<hh:margin><hc:intent value="0" unit="HWPUNIT"/><hc:left value="%d" unit="HWPUNIT"/>'
                       '<hc:right value="0" unit="HWPUNIT"/></hh:margin>' % left)
    for align, margin in (("RIGHT", mg(100)), ("CENTER", mg(0))):
        header = ('<hh:head><hh:paraProperties itemCnt="2"><hh:paraPr id="0"><hh:align horizontal="JUSTIFY"/></hh:paraPr>'
                  f'<hh:paraPr id="5"><hh:align horizontal="{align}"/>{margin}</hh:paraPr></hh:paraProperties>'
                  '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
        seal = ('<hp:tc><hp:subList><hp:p paraPrIDRef="5"><hp:run charPrIDRef="0"><hp:t>(인)</hp:t></hp:run></hp:p></hp:subList>'
                '<hp:cellAddr colAddr="1" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="20000" height="2000"/>'
                '<hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
        body = _tbl([[_c(0, 0, "상호·법인명(대표성명)"), seal]])
        src = _mini_hwpx(tmp_path / f"s{align}.hwpx", body)
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Contents/header.xml", header)
        rep = fill_hwpx(src, tmp_path / f"o{align}.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
        zo = zipfile.ZipFile(tmp_path / f"o{align}.hwpx")
        out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
        assert re.search(r"\(주\)가상 홍길동 +\(인\)", re.sub(r"<[^>]+>", "", out)), out
        chars = _Chars(head)
        (x0, _l, _h), = [s for s in _seal_spots("<hs:sec>" + body + "</hs:sec>", chars) if s[0] is not None]
        (x1, _l, _h), = [s for s in _seal_spots(out, chars) if s[0] is not None]
        assert abs(x1 - x0) < 600, (align, x0, x1)
        assert rep.seal_moved == [], rep.seal_moved


def test_other_party_zone_and_placeholder_signature(tmp_path: Path):
    """11/04 사용자 요청: 서식 28 발행자(제조사·공식 수입원) 칸은 비우고(서명 줄은 11/05부터 채움) '제안업체(공급받는 자)'에 회사명,
    서식 19 '○○○업체 대표자 : ○○○ (인)' 자리표시는 회사명·대표자로. 봉투 예시('대표이사 ○○○ (인)', 쌍점 없음)는 그대로."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선", "전화번호": "033-111-2222"})

    def para(t):
        return f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    two = ('<hp:tc><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>상호 :</hp:t></hp:run></hp:p>'
           '<hp:p><hp:run charPrIDRef="0"><hp:t>전화 :</hp:t></hp:run></hp:p></hp:subList>'
           '<hp:cellAddr colAddr="1" rowAddr="1"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    tbl = ("<hp:p><hp:run><hp:tbl><hp:tr>" + _c(0, 0, "제안업체(공급받는 자)") + _c(1, 0, "") + "</hp:tr><hp:tr>"
           + _c(0, 1, "발 행 자 (제조사 / 공식 수입원)") + two + "</hp:tr></hp:tbl></hp:run></hp:p>")
    body = (tbl + para("발행자   상호 :") + para("대표자 :            (인)") + para("본문")
            + para("   ○○○업체 대표자 :      ○○○ (인)") + para("대표이사 ○○○     (인)"))
    fill_hwpx(_mini_hwpx(tmp_path / "o.hwpx", body), tmp_path / "oo.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "oo.hwpx").read("Contents/section0.xml").decode()
    assert "<hp:t>상호 :</hp:t>" in out and "<hp:t>전화 :</hp:t>" in out  # 발행자 칸은 그대로
    # 11/05 사용자 요청: 표 밖 서명 줄은 서식 28 '발행자 상호 :'·'대표자 : (인)'도 채움(표 안 발행자 칸은 그대로 비움)
    assert "<hp:t>발행자   상호 : (주)가상</hp:t>" in out and re.search(r"<hp:t>대표자 : 홍길동 +\(인\)</hp:t>", out)
    assert re.search(r"\(주\)가상 대표자 : 홍길동 +\(인\)", out)  # 이름은 쌍점 바로 옆(11/11 사용자 요청)
    assert "대표이사 ○○○     (인)" in out
    assert out.count("(주)가상") == 3  # 제안업체 칸 + 서식 28 서명 줄 + 서식 19 줄


def test_notice_number_autofill(tmp_path: Path):
    """11/04 사용자 요청: 공고번호는 공고마다 자동 — 나라장터 입찰공고번호('R26BK…-000')가 먼저(사용자 정정),
    모를 때만 공고문 기관 공고번호('제2026-1129호', '제 2026 - 호' 칸은 모양 유지). 공고명 칸 = 공고 이름."""
    from quantdocs.fill import agency_notice_no, fill_hwpx

    assert agency_notice_no({"제안요청서.hwpx": "…", "공고문.hwpx": "장성군 공고 제2026 - 1129 호\n…"}) == ("2026", "1129")
    assert agency_notice_no({"공고문.pdf": "공고 없음"}) is None
    v = vault.Vault({}, info={"회사명": "(주)가상"})
    body = _tbl([[_c(0, 0, "입  찰   공  고 (지 명)  번  호"), _c(1, 0, "제 2026 -     호")],
                 [_c(0, 1, "입찰공고번호"), _c(1, 1, "")], [_c(0, 2, "공 고 명"), _c(1, 2, "")]])
    fill_hwpx(_mini_hwpx(tmp_path / "n.hwpx", body), tmp_path / "no.hwpx", v, title="가상 전시", notice_no=("2026", "1129"),
              g2b_no="R26BK00000001")
    out = zipfile.ZipFile(tmp_path / "no.hwpx").read("Contents/section0.xml").decode()
    # 나라장터 번호가 있으면 그 번호(11/04 사용자 정정) — 자리표시 칸·빈 칸 모두
    assert out.count("R26BK00000001") == 2 and "1129" not in out and "가상 전시" in out
    fill_hwpx(_mini_hwpx(tmp_path / "m.hwpx", body), tmp_path / "mo.hwpx", v, notice_no=("2026", "1129"))
    out = zipfile.ZipFile(tmp_path / "mo.hwpx").read("Contents/section0.xml").decode()
    assert "제 2026 - 1129 호" in out and "제2026-1129호" in out  # 나라장터 번호를 모를 때만 기관 공고번호


def test_screen_hides_routine_notes():
    """11/04 사용자 요청: 화면 알림에서 'PDF에서 읽어 채움'·'Tesseract 없음'·'준공 전 실적 뺌' 문구를 뺌(읽어보기엔 남음)."""
    from quantdocs.build import _SCREEN_HIDDEN

    for n in ("회사정보 빈 칸을 서류 PDF에서 읽어 채움: 전화번호(등록증.pdf)",
              "글이 없는 스캔본인데 글자 인식 도구(Tesseract)가 없어 읽지 못한 서류: 인감증명서.pdf",
              "준공 전(준공일이 없거나 2026-11-03 뒤)이라 실적 후보에서 뺀 실적 12건: …",
              "스캔본이라 글자 인식(OCR)으로 읽은 서류: 인감증명서.pdf — 채운 값(특히 숫자·연혁) 원본과 대조"):
        assert _SCREEN_HIDDEN.match(n)
    assert not _SCREEN_HIDDEN.match("⚠ 회사 전화번호를 찾지 못해 서식의 전화번호 칸이 비어 있음")
    # 11/06 사용자 요청: 11/05에 더한 자료 읽기 안내도 숨김, '⚠' 경고는 그대로
    for n in ("회사 자료 묶음 밖 PDF도 읽음(jiil-quant-docs 폴더): 정량서류/연혁/연혁.pdf",
              "특허 건수는 특허증 파일 8개로 셈(특허목록 시트가 비어 있음) — 파일 하나 = 1건",
              "실적목록은 jiil-quant-docs 폴더의 '정량서류/공사수주현황/공사수주현황.xlsx'에서 읽음(114건) — 묶음 실적의 발주기관·지분율 등은 사업명으로 살림",
              "기술인력은 jiil-quant-docs 폴더의 '정량서류/기술인력/인력목록.xlsx'에서 읽음(10명) — 회사 자료 묶음의 인력목록보다 먼저",
              "신용평가등급 BB+(기업신용평가등급, 평가일 2026-06-16)을 '신용평가(27.6.15).pdf'에서 읽음 — 자기평점 경영상태에 씀",
              "연혁 21줄을 '주식회사 지일 일반현황 및 연혁.hwp'에서 읽어 넣음 — 줄 확인"):
        assert _SCREEN_HIDDEN.match(n), n
    assert not _SCREEN_HIDDEN.match("⚠ 신용평가등급 확인서 유효기간(2026-06-15)이 지났음 — 새 확인서로 바꾸세요")


def test_g2b_notice_number_with_order():
    from quantdocs.web import _g2b_no

    assert _g2b_no({"no": "R26BK01806620", "ord": "000"}, "x") == "R26BK01806620-000"
    assert _g2b_no({"no": "R26BK01806620", "ord": "1"}, "x") == "R26BK01806620-001"
    assert _g2b_no({}, "R26BK01806620") == "R26BK01806620"


def test_applicant_line_with_corp_and_name_blanks(tmp_path: Path):
    """11/04 사용자 요청(서식 2 하단): '신청인 : 대표자 (주)     대표자 성명 :     (인)' → (주)회사 · 성명 대표자."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    body = '<hp:p><hp:run charPrIDRef="0"><hp:t>신청인 : 대표자 (주)             대표자<hp:fwSpace/> 성명 :           (인)</hp:t></hp:run></hp:p>'
    fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", body), tmp_path / "ao.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "ao.hwpx").read("Contents/section0.xml").decode()
    assert re.search(r"대표자 \(주\)가상 +대표자<hp:fwSpace/> 성명 : 홍길동 +\(인\)", out) and out.count("(주)") == 1


def test_filled_text_is_11pt(tmp_path: Path):
    """11/05 사용자 요청: 채운 글은 전부 11pt. 칸 전체를 채운 글·이름표 뒤에 끼워 넣은 값('TEL :'·'대표자 :') 모두 —
    같은 줄의 이름표·서식 글자는 원래 크기 그대로, 이미 11pt인 글자 모양은 새로 만들지 않음."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties itemCnt="2"><hh:charPr id="0" height="1000"><hh:ratio hangul="100"/></hh:charPr>'
              '<hh:charPr id="1" height="1100"><hh:ratio hangul="100"/></hh:charPr></hh:charProperties></hh:head>')
    inline = ('<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>TEL :          FAX :</hp:t></hp:run></hp:p>'
              '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>둘째 줄</hp:t></hp:run></hp:p></hp:subList>'
              '<hp:cellAddr colAddr="0" rowAddr="1"/><hp:cellSpan colSpan="2" rowSpan="1"/></hp:tc>')
    addr11 = _c(1, 2, "").replace('charPrIDRef="0"', 'charPrIDRef="1"')
    body = (_tbl([[_c(0, 0, "주 소"), _c(1, 0, "")], [inline], [_c(0, 2, "상호"), addr11]])
            + '<hp:p><hp:run charPrIDRef="0"><hp:t>대표자 :          (인)</hp:t></hp:run></hp:p>')
    src = _mini_hwpx(tmp_path / "e.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)",
                              "전화번호": "033-111-2222", "팩스번호": "033-111-3333"})
    fill_hwpx(src, tmp_path / "eo.hwpx", v)
    zo = zipfile.ZipFile(tmp_path / "eo.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    assert "\ue000" not in out and "\ue001" not in out
    sizes = dict(re.findall(r'<hh:charPr id="(\d+)" height="(\d+)"', head))

    def size_of(text):
        return sizes[re.findall(r'charPrIDRef="(\d+)"><hp:t>' + re.escape(text), out)[-1]]
    assert size_of("강원특별자치도") == "1100"  # 칸 전체를 채운 주소
    assert size_of("033-111-2222") == "1100" and size_of("033-111-3333") == "1100"  # 'TEL :' 뒤에 끼워 넣은 값
    assert size_of("홍길동") == "1100"  # 서명 줄
    assert size_of("TEL :") == "1000" and size_of("둘째 줄") == "1000"  # 서식 글자는 그대로
    assert re.search(r'charPrIDRef="1"><hp:t>\(주\)가상', out)  # 이미 11pt인 칸은 새 글자 모양 없이
    assert 'charProperties itemCnt="3"' in head  # 10pt → 11pt 사본 하나만 더함


def test_label_paragraph_value_wraps_under_value(tmp_path: Path):
    """11/05 사용자 요청: '          주  소 : 강원특별자치도 … (공장1층)'이 둘째 줄로 넘어가면 값 시작 위치에 맞춰 이어지게.
    11/13 사용자 요청으로 방법을 바꿈 — 서명란 문단 모양은 그대로 두고(내어쓰기 사본 안 만듦), 값을 낱말 사이에서 끊어
    같은 문단 모양의 다음 문단으로 넘김(앞부분은 탭은 그대로·글자는 같은 너비 빈칸). 양쪽 정렬이어도 각 문단의 마지막 줄이라 낱말 사이가 안 벌어짐."""
    from quantdocs.fill import fill_hwpx

    margin = lambda f: (f'<hh:margin><hc:intent value="0" unit="HWPUNIT"/><hc:left value="{1000 * f}" unit="HWPUNIT"/>'
                        f'<hc:right value="0" unit="HWPUNIT"/></hh:margin>')
    header = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000" useFontSpace="0"><hh:ratio hangul="100"/>'
              '<hh:spacing hangul="0"/></hh:charPr></hh:charProperties>'
              '<hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="JUSTIFY"/><hp:switch><hp:case>'
              f'{margin(1)}</hp:case><hp:default>{margin(2)}</hp:default></hp:switch></hh:paraPr></hh:paraProperties></hh:head>')
    page = ('<hp:p><hp:run><hp:secPr><hp:pagePr width="59528" height="84188"><hp:margin header="2834" footer="2834" left="5669" '
            'right="5669" top="5669" bottom="5669"/></hp:pagePr></hp:secPr></hp:run></hp:p>')
    body = page + ('<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t><hp:tab width="20000" leader="0" type="1"/>주  소 :</hp:t></hp:run></hp:p>'
                   '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t><hp:tab width="20000" leader="0" type="1"/>상  호 :</hp:t></hp:run></hp:p>')
    src = _mini_hwpx(tmp_path / "h.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "ho.hwpx", vault.Vault({}, info={"주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)", "회사명": "(주)가상"}))
    zo = zipfile.ZipFile(tmp_path / "ho.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    paras = re.findall(r'<hp:p paraPrIDRef="(\d+)">((?:(?!</hp:p>).)*)</hp:p>', out, re.S)
    text = lambda x: re.sub(r"<[^>]+>", "", x)
    got = [(pid, text(x)) for pid, x in paras]
    i = next(k for k, (_p, t) in enumerate(got) if "강원특별자치도" in t)
    assert got[i][1].rstrip().endswith("무릉2로") and got[i + 1][1].strip() == "64(공장1층)", got
    # (11/23 사용자 무조건 규칙) 두 문단 모두 같은 '왼쪽 정렬 + 내어쓰기(앞부분 너비)' 사본 — 한글이 줄을 넘겨도 ':' 오른쪽에서 이어짐
    assert got[i][0] == got[i + 1][0] != "0"
    assert '<hp:tab width="20000"' in paras[i + 1][1] and re.search(r"<hp:t><hp:tab[^>]*/> {6,}<", paras[i + 1][1])  # 값 시작 위치에 맞춤 — 한글 자리는 빈칸 둘(11/23, 11/16 전각 빈칸을 대체)
    assert 'paraProperties itemCnt="2"' in head and "intent value=\"-" in head
    assert any("(주)가상" in t for _p, t in got)


def test_table_keeps_height_when_filled_text_wraps(tmp_path: Path):
    """11/05 필암서원 서식 12: 쪽 끝까지 0.2mm만 남는 '글자처럼 취급' 표에서 업태·종목이 두 줄이 되자 표가 통째로 다음 쪽으로 넘어가
    제목만 남음 → 늘어난 만큼 같은 표의 여유 많은 줄(주요연혁 빈 칸)을 줄여 표 전체 높이를 원래대로. 쪽에 여유가 넉넉한 표는 그대로."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1300" useFontSpace="0"><hh:ratio hangul="100"/>'
              '</hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="JUSTIFY"/>'
              '<hh:lineSpacing type="PERCENT" value="170"/></hh:paraPr></hh:paraProperties></hh:head>')

    def form(lineseg_bottom):
        rows = [[_sz_cell(0, 0, "사 업 분 야", 12622, 2912).replace('charPrIDRef="1"', 'charPrIDRef="0"'),
                 _sz_cell(1, 0, "", 35341, 2912).replace('charPrIDRef="1"', 'charPrIDRef="0"')],
                [_sz_cell(0, 1, "〈주요연혁(요약)〉", 47963, 43823).replace('charPrIDRef="1"', 'charPrIDRef="0"')]]
        tbl = ('<hp:tbl rowCnt="2" colCnt="2"><hp:sz width="47963" height="46735"/>'
               + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>")
        return ('<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:secPr><hp:pagePr height="84188"><hp:margin header="1417" footer="1417" '
                'top="4252" bottom="4252" left="5669" right="5669"/></hp:pagePr></hp:secPr></hp:run></hp:p>'
                f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0">{tbl}<hp:t/></hp:run><hp:linesegarray>'
                f'<hp:lineseg textpos="0" vertpos="5880" vertsize="{lineseg_bottom - 5880}"/></hp:linesegarray></hp:p>')
    v = vault.Vault({}, info={"사업분야": "사업시설 관리, 사업지원 및 임대 서비스업 / 전시, 컨벤션 및 행사 대행업 / 가상 업종 하나 더"})
    heights = {}
    for name, bottom in (("tight", 72850 - 150), ("roomy", 72850 - 20000)):
        src = _mini_hwpx(tmp_path / f"{name}.hwpx", form(bottom))
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Contents/header.xml", header)
        rep = fill_hwpx(src, tmp_path / f"{name}_o.hwpx", v)
        out = zipfile.ZipFile(tmp_path / f"{name}_o.hwpx").read("Contents/section0.xml").decode()
        assert "가상 업종" in out
        heights[name] = [int(h) for h in re.findall(r'cellSz width="47963" height="(\d+)"', out)][0]
        if name == "tight":
            assert any("주요연혁" in x and "줄임" in x for x in rep.filled), rep.filled
    assert heights["roomy"] == 43823  # 쪽에 여유가 있으면 건드리지 않음
    assert 43823 - 6000 < heights["tight"] < 43823  # 늘어난 만큼(+1mm)만 줄임


def test_merge_drops_blank_paragraphs_before_page_break():
    """11/05 제보: 통합서식에 빈 쪽 — 서식 끝 빈 문단이 다음 쪽으로 넘어가 혼자 한 쪽을 차지. 서식 끝·'새 쪽' 앞 빈 문단은 지우고,
    글·표가 있는 문단과 서식 중간의 빈 문단은 그대로."""
    from quantdocs.forms_cut import _drop_blank_tail

    def p(t="", brk="0", extra=""):
        run = f'<hp:run charPrIDRef="0"><hp:t>{t}</hp:t>{extra}</hp:run>' if t or extra else '<hp:run charPrIDRef="0"/>'
        return f'<hp:p paraPrIDRef="0" pageBreak="{brk}">{run}<hp:linesegarray><hp:lineseg vertpos="0"/></hp:linesegarray></hp:p>'
    body = p("〈서식 5〉") + p() + p("장성군수 귀하") + p() + p() + p("둘째 쪽", "1") + p() + p("", extra="<hp:tbl/>") + p() + p()
    out = _drop_blank_tail(body)
    assert out.count("<hp:p ") == 6  # 서식 5·가운데 빈 문단·귀하·둘째 쪽·표 문단 + 맨 앞은 남김
    assert out.startswith(p("〈서식 5〉") + p() + p("장성군수 귀하") + p("둘째 쪽", "1"))
    assert out.endswith("<hp:tbl/></hp:run><hp:linesegarray><hp:lineseg vertpos=\"0\"/></hp:linesegarray></hp:p>")


def _score_doc(tmp_path: Path) -> Path:
    """필암서원 제안요청서 〈별표1〉 주1) 정량적평가 모양을 줄인 가짜 문서(표 구조·글은 원문과 같은 꼴)."""
    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    track = _tbl([[_c(0, 0, "평 가 요 소", 7), _c(7, 0, "배점")],
                  [_c(0, 1, "사업 수행 실적"), _c(1, 1, "누 계 실 적"), _c(2, 1, "누계실적 (최근 5년간 기준/부가세 포함)", 5), _c(7, 1, "6")],
                  [_c(2, 2, "5.5억 이상"), _c(3, 2, "4억 이상 ~ 5.5억 미만"), _c(4, 2, "2.5억 이상 ~ 4억 미만"),
                   _c(5, 2, "1억 이상 ~ 2.5억 미만"), _c(6, 2, "1억 미만")],
                  [_c(2, 3, "6.0"), _c(3, 3, "5.0"), _c(4, 3, "4.0"), _c(5, 3, "3.0"), _c(6, 3, "2.0")]])
    staff = _tbl([[_c(0, 0, "기술 능력"), _c(1, 0, "특급기술자"), _c(2, 0, "고급기술자"), _c(3, 0, "중급기술자"), _c(4, 0, "초급기술자")],
                  [_c(1, 1, "1점"), _c(2, 1, "0.5점"), _c(3, 1, "0.3점"), _c(4, 1, "0.2점")]])
    patent = _tbl([[_c(0, 0, "배점 기준"), _c(1, 0, "2건 이상"), _c(2, 0, "2.0")], [_c(1, 1, "1건 이상 ~ 2건 미만"), _c(2, 1, "1.0")],
                   [_c(1, 2, "0건"), _c(2, 2, "0")]])
    credit = _tbl([[_c(0, 0, "평가 요소"), _c(1, 0, "신용평가등급", 2), _c(3, 0, "배점")],
                   [_c(1, 1, "회사채"), _c(2, 1, "기업신용평가등급")],
                   [_c(0, 2, "경영 상태"), _c(1, 2, "A- 이상"), _c(2, 2, "A- 이상"), _c(3, 2, "4")],
                   [_c(1, 3, "BBB+, BBB0, BBB-, BB+, BB0, BB-"), _c(2, 3, "BBB+, BBB0, BBB-, BB+, BB0, BB-"), _c(3, 3, "3.5")],
                   [_c(1, 4, "CCC+ 이하"), _c(2, 4, "CCC+ 이하"), _c(3, 4, "2")]])
    sanction = _tbl([[_c(0, 0, "신인도"), _c(1, 0, "부정당업자 제재처분"), _c(2, 0, "해당없음"), _c(3, 0, "해 당")],
                     [_c(2, 1, "2"), _c(3, 1, "0")]])
    body = (para("주1) 정량적평가 : 15점") + para("1) 사업수행실적 : 6점") + track
            + para("※ 1. 누계실적이 본 사업 사업비(400백만원) 이상인 경우 만점으로 함")
            + para("2. 미디어아트, 실감영상관·전시관 조성 등 단일계약 1건의 수주·준공 금액이 5천만원 이상(부가세포함)의 것을 유사 사업으로 인정함")
            + para("3. 기성실적은 인정하지 않고, 별건으로 진행된 설계용역 실적은 인정하지 않음")
            + para("2) 기술인력 보유상태 : 3점") + staff + para("※ 1. 공고일 기준 6개월 이상 해당업체에 근무하고 있는 기술자만 해당")
            + para("3) 보유 전문기술 현황 : 2점") + patent + para("4) 경영상태 평가 : 4점") + credit
            + para("5) 신인도 : 2점") + sanction + para("주2) 정성적평가 : 70점") + para("6) 사업의 이해 : 10점"))
    return _mini_hwpx(tmp_path / "rfp.hwpx", body)


def test_self_score_from_rfp_criteria(tmp_path: Path):
    """11/05 사용자 요청: 자기평점은 제안요청서 본문 배점기준으로 계산 — 실적(최근 5년·준공·유사사업·단일 5천만 이상·설계용역 제외·
    지분율)·기술인력(6개월 이상 재직, 한 사람은 가장 높은 등급 하나, 최고 배점)·특허 건수·신용등급·제재처분. 자료가 없으면 비움.
    주석 '사업비 이상이면 만점'과 배점표가 다르면 배점표대로 + 알림(사용자 결정)."""
    from quantdocs.selfscore import read_criteria, score

    crit = read_criteria([_score_doc(tmp_path)])
    assert [(c.kind, c.points) for c in crit] == [("track", 6), ("staff", 3), ("patent", 2), ("credit", 4), ("sanction", 2)]
    v = vault.Vault({}, info={"신용평가등급": "BB+", "부정당업자 제재처분": "없음"},
                    tracks=[{"사업명": "가상 실감영상관 조성", "준공일": dt.date(2024, 5, 1), "계약금액(원)": 300_000_000},
                            {"사업명": "가상 미디어아트 전시 제작설치", "준공일": dt.date(2023, 3, 1), "계약금액(원)": 200_000_000, "지분율(%)": 60},
                            {"사업명": "가상 홍보관 전시설계 용역", "준공일": dt.date(2025, 1, 1), "계약금액(원)": 90_000_000},
                            {"사업명": "가상 체험관 소품", "준공일": dt.date(2024, 1, 1), "계약금액(원)": 30_000_000},
                            {"사업명": "가상 전시관 조성", "준공일": dt.date(2020, 1, 1), "계약금액(원)": 500_000_000},
                            {"사업명": "가상 전시 진행 중", "준공일": dt.date(2027, 1, 1), "계약금액(원)": 500_000_000}],
                    staff=[{"이름": "갑", "입사일": dt.date(2020, 1, 1), "등급": "특급"}, {"이름": "갑", "입사일": dt.date(2020, 1, 1), "등급": "중급"},
                           {"이름": "을", "입사일": dt.date(2022, 1, 1), "등급": "고급기술자"}, {"이름": "병", "입사일": dt.date(2026, 9, 1), "등급": "고급"},
                           {"이름": "정", "입사일": dt.date(2019, 1, 1), "재직": "퇴사", "등급": "특급"}],
                    patents=[{"명칭": "가상 특허", "등록번호": "10-1"}])
    got = {s.kind: s for s in score(crit, v, dt.date(2026, 11, 3))}
    # 3억 + 2억×60% = 4.2억 → 배점표로는 '4억 이상 ~ 5.5억 미만' 5점, 주석 '사업비(4억) 이상이면 만점' — 계산식끼리 다르면 유리한 쪽(11/05)
    assert got["track"].score == 6.0
    assert any("주석" in n and "만점" in n for n in got["track"].notes)
    assert got["staff"].score == 1.5 and got["patent"].score == 1.0 and got["credit"].score == 3.5 and got["sanction"].score == 2
    empty = {s.kind: s for s in score(crit, vault.Vault({}), dt.date(2026, 11, 3))}
    assert all(s.score is None and any("자료 없음" in n for n in s.notes) for k, s in empty.items() if k != "sanction")
    assert empty["sanction"].score == 2  # 신인도는 늘 배점 만점(11/05 사용자 결정)


def test_self_score_fills_form_by_rfp(tmp_path: Path):
    """서식 24(자기평가 심사표) '자기평점' 칸 — 11/05 사용자 결정: 서식 배점이 본문과 다르면 서식 기준(본문 점수를 서식 배점에 맞춰 환산),
    본문에 없는 '단일최대' 줄은 본문 구간을 단일 최대 실적에 적용, 띄어 쓴 '신 인 도'도 맞춤(늘 만점), 계."""
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore, read_criteria

    crit = read_criteria([_score_doc(tmp_path)])
    v = vault.Vault({}, info={"신용평가등급": "BB+", "부정당업자 제재처분": "없음"},
                    tracks=[{"사업명": "가상 실감영상관 조성", "준공일": dt.date(2024, 5, 1), "계약금액(원)": 600_000_000}],
                    staff=[{"이름": "갑", "입사일": dt.date(2020, 1, 1), "등급": "특급"}], patents=[{"명칭": "가상", "등록번호": "1"}])
    rows = [["구 분", "배 점", "자기평점", "심사평점"], ["계", "20", "", ""], ["최근 5년 수행실적(누계)", "4", "", ""],
            ["최근5년 단일최대 수행실적", "2", "", ""], ["관련 기술인력 보유현황", "6", "", ""], ["전문기술(특허) 보유", "2", "", ""],
            ["경영상태(신용평가등급)", "4", "", ""], ["신 인 도", "2", "", ""]]
    src = _mini_hwpx(tmp_path / "f24.hwpx", _tbl([[_c(col, r, t) for col, t in enumerate(row)] for r, row in enumerate(rows)]))
    rep = fill_hwpx(src, tmp_path / "o24.hwpx", vault.Vault({}), self_scores=SelfScore(crit, v, dt.date(2026, 11, 3)))
    out = zipfile.ZipFile(tmp_path / "o24.hwpx").read("Contents/section0.xml").decode()
    from quantdocs.fill import _cells, _spans
    got = {c.row: c.text for c in _cells(out, _spans(out, "tbl")[0]) if c.col == 2}
    # 11/05 사용자 결정: 기술인력·경영상태·신인도·특허만 자동 — 실적은 담당자가 직접(비움), 그래서 계도 비움
    # 인력 특급 1명 1점(본문 3점) × 6/3 = 2, 특허 1건 1점, 경영 3.5, 신인도 2
    # 계 = 넣은 점수 합(11/16 사용자 요청: 비운 실적 줄은 빼고 늘 기입)
    assert got == {0: "자기평점", 1: "8.5", 2: "", 3: "", 4: "2", 5: "1", 6: "3.5", 7: "2"}
    assert any("직접" in r[4] for r in rep.self_rows if r[0].startswith("최근"))


def test_self_score_form_with_own_criteria(tmp_path: Path):
    """국민안전체험관 서식 6 모양 — 서식 표 안에 구간·등급·신용등급이 적힌 자기평가표는 서식 기준으로 계산(11/05 사용자 결정),
    인력은 '미보유 시 4.2점'(서식)과 '4.2 + ∑'(본문 주석)처럼 식이 다르면 유리한 쪽, 신인도는 만점 고정."""
    from quantdocs.fill import _cells, _spans
    from quantdocs.selfscore import Criterion, read_form, score_form

    def r(row, *cols):
        return [_c(col, row, t) for col, t in cols]
    rows = [r(0, (0, "항 목"), (1, "세 부 항 목"), (2, "배 점"), (3, "평 점"), (4, "비 고")),
            r(1, (0, "사업수행실적(최근3년)"), (1, "70억 이상"), (2, "6.0"), (3, ""), (4, "부가세 포함10억이상 실적")),
            r(2, (1, "50억 이상"), (2, "4.8")), r(3, (1, "50억 미만"), (2, "4.2")), r(4, (1, "상한 점수"), (2, "6.0")),
            r(5, (0, "기술인력"), (1, "특급기술자"), (2, "0.8/인"), (3, ""), (4, "※ 최고 6점 - 미보유 시 4.2점")),
            r(6, (1, "고급기술자"), (2, "0.6/인")), r(7, (1, "상한 점수"), (2, "6.0")),
            r(8, (0, "신인도"), (1, "해당없음"), (2, "2.0"), (3, "")), r(9, (1, "해당"), (2, "1.4"))]
    xml = _tbl(rows)
    form = read_form(_cells(xml, _spans(xml, "tbl")[0]))
    assert [(f.points, bool(f.crit)) for f in form] == [(6.0, True), (6.0, True), (2.0, True)]
    body = [Criterion("기술인력", 6, "staff", note="※ 평점= 4.2+∑(점수×인원) / 최고 6점")]
    v = vault.Vault({}, tracks=[{"사업명": "가상 전시관", "준공일": dt.date(2025, 1, 1), "계약금액(원)": 5_500_000_000},
                                {"사업명": "가상 작은 것", "준공일": dt.date(2025, 2, 1), "계약금액(원)": 500_000_000}],
                    staff=[{"이름": "갑", "입사일": dt.date(2020, 1, 1), "등급": "특급"}])
    got = [it.score for _, it in score_form(form, body, v, dt.date(2026, 11, 3))]
    # 실적은 담당자가 직접(비움), 인력: 0.8 → 본문 식 4.2 + 0.8 = 5.0, 신인도 2
    assert got == [None, 5.0, 2.0]


def test_package_lists_match_kept_sections(tmp_path: Path):
    """11/05 제보: 구역이 둘인 제안요청서(국민안전체험관)로 만든 통합서식이 한글에서 '파일이 손상되었습니다' — 서식 없는 구역을
    content.hpf에서만 지우고 META-INF/container.rdf·머리 정보 secCnt는 그대로였음. 서식이 둘째 구역에만 있어도 section0으로 다시 이름 붙임."""
    from quantdocs import forms_cut

    def sec(body):
        return f'<hs:sec><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:secPr/></hp:run></hp:p>{body}</hs:sec>'
    para = lambda t, brk="0": f'<hp:p paraPrIDRef="0" pageBreak="{brk}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    rdf = ('<rdf:RDF xmlns:rdf="r"><rdf:Description rdf:about=""><ns0:hasPart xmlns:ns0="p" rdf:resource="Contents/header.xml"/></rdf:Description>'
           + "".join(f'<rdf:Description rdf:about=""><ns0:hasPart xmlns:ns0="p" rdf:resource="Contents/section{i}.xml"/></rdf:Description>'
                     f'<rdf:Description rdf:about="Contents/section{i}.xml"><rdf:type rdf:resource="p#SectionFile"/></rdf:Description>' for i in (0, 1))
           + "</rdf:RDF>")
    hpf = ('<opf:package xmlns:opf="o"><opf:manifest><opf:item id="header" href="Contents/header.xml"/>'
           '<opf:item id="section0" href="Contents/section0.xml"/><opf:item id="section1" href="Contents/section1.xml"/></opf:manifest>'
           '<opf:spine><opf:itemref idref="header"/><opf:itemref idref="section0"/><opf:itemref idref="section1"/></opf:spine></opf:package>')
    src = tmp_path / "rfp.hwpx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/header.xml", '<hh:head xmlns:hh="h" secCnt="2"><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
        z.writestr("Contents/section0.xml", sec(para("본문 — 서식 없음")))
        z.writestr("Contents/section1.xml", sec(para("〈서식 1〉 참가신청서", "1") + para("내용") + para("〈서식 2〉 서약서", "1") + para("내용")))
        z.writestr("Contents/content.hpf", hpf)
        z.writestr("META-INF/container.rdf", rdf)
    forms = forms_cut.cut(src, tmp_path / "cut")
    assert [f.no for f in forms] == ["1", "2"]
    for f in forms:
        part = zipfile.ZipFile(tmp_path / "cut" / f.file)
        assert forms_cut.section_names(part.namelist()) == ["Contents/section0.xml"]
        assert "section1" not in part.read("META-INF/container.rdf").decode() + part.read("Contents/content.hpf").decode()
        assert 'secCnt="1"' in part.read("Contents/header.xml").decode()
    out = forms_cut.merge(src, [(f, tmp_path / "cut" / f.file) for f in forms], tmp_path / "merged.hwpx")
    z = zipfile.ZipFile(out)
    assert forms_cut.section_names(z.namelist()) == ["Contents/section0.xml"]
    rdf_out, hpf_out = z.read("META-INF/container.rdf").decode(), z.read("Contents/content.hpf").decode()
    assert re.findall(r"Contents/section\d\.xml", rdf_out) == ["Contents/section0.xml"] * 2
    assert re.findall(r"Contents/section\d\.xml", hpf_out) == ["Contents/section0.xml"]
    assert re.findall(r'idref="([^"]+)"', hpf_out) == ["header", "section0"] and "section1" not in hpf_out
    assert 'secCnt="1"' in z.read("Contents/header.xml").decode()
    assert "서식 2" in z.read("Contents/section0.xml").decode()


def test_inline_phone_fax_paragraph_and_company_seal_cell(tmp_path: Path):
    """11/05 제보(국민안전체험관): ① 표 밖 '전화번호 :      (FAX :      )' 한 줄이 비어 있음 ② 질의서 '회사명 | 대표자 :     (인)' 칸이 빔
    ③ '전화번호(FAX번호)' 칸에 FAX가 빠짐. 증명서 발급기관 칸 '기관 명 : (인) (전화 : )'(표 칸)은 다른 쪽이 적는 곳이라 그대로.
    또 이름표 문단 고침이 문서 순서대로 모이지 않아 채운 줄이 엉뚱한 곳에 한 번 더 들어가던 것(줄 겹침)도 함께."""
    from quantdocs.fill import fill_hwpx

    para = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = (_tbl([[_c(0, 0, "회사명"), _c(1, 0, "대표자 :          (인)")], [_c(0, 1, "전화번호(FAX번호)"), _c(1, 1, "")],
                  [_c(0, 2, "기 관 명 :      (인)   (전화 :          )", 2)]])
            + para("        업 체 명 :           ") + para("        대 표 자 :                  (인)")
            + para("        주    소 :") + para("        전화번호 :                  (FAX :              )") + para("        작 성 자 :      "))
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선", "전화번호": "033-111-2222", "팩스번호": "033-111-3333"})
    fill_hwpx(_mini_hwpx(tmp_path / "p.hwpx", body), tmp_path / "po.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "po.hwpx").read("Contents/section0.xml").decode()
    from quantdocs.fill import _text
    t = re.sub(r"\s+", " ", _text(out))
    assert "(주)가상 대표자 : 홍길동 (인)" in t
    assert "033-111-2222 / 033-111-3333" in t
    assert "(전화 : )" in t  # 발급기관 칸은 그대로
    assert re.search(r"업 체 명 : \(주\)가상 대 표 자 : 홍길동 \(인\) 주 소 : 강원 정선 전화번호 : 033-111-2222 \(FAX : 033-111-3333 \) 작 성 자 :", t)
    assert t.count("전화번호 :") == 1  # 한 번만(겹치지 않음)


def test_bond_pledge_signature_agent_and_corp_numbers(tmp_path: Path):
    """11/05 사용자 요청 묶음 — ③ 입찰보증금 확약서: 입찰 금액 = 제안요청서 기초금액(숫자 + 괄호 안 한글), 보증금 = × 0.05(11/11 사용자 요청)
    ② 청렴계약 '서 약 자 : (인)' = 대표자 ④ 위임장 대리인 주소는 비움 ⑧ '생년월일(사업자등록번호)' = 법인등록번호 (사업자등록번호)."""
    from quantdocs.fill import _cells, _spans, basis_amount, fill_hwpx, kor_money

    assert kor_money(400_000_000) == "사억" and kor_money(20_000_000) == "이천만" and kor_money(350_000_000) == "삼억오천만"
    assert basis_amount({"공고문.hwpx": "기초금액 금 7,000,000,000원", "제안요청서.hwpx": "마. 사 업 비 : 금 400,000,000원(부가가치세 포함)"}) \
        == (400_000_000, "제안요청서.hwpx")
    assert basis_amount({"공고문.hwpx": "기초금액(A=B+C)추정가격(B)부가가치세(C)비고7,000,000,000원6,363,636,364원"})[0] == 7_000_000_000

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run><hp:linesegarray><hp:lineseg/></hp:linesegarray></hp:p>'
    body = (para("입찰보증금 지급 확약서") + para(" 2. 입 찰 금 액 : 금              원(금            원)")
            + para(" 3. 입찰 보증금 : 금              원(금            원)") + para("입찰보증금을 납입할 것을 확약하고")
            + para("서 약 자 :           (인)")
            + _tbl([[_c(0, 0, "대리인", 1).replace('rowSpan="1"', 'rowSpan="2"'), _c(1, 0, "성 명"), _c(2, 0, "")],
                    [_c(1, 1, "주 소"), _c(2, 1, "")],
                    [_c(0, 2, "주 소"), _c(1, 2, "", 2)],
                    [_c(0, 3, "생년월일(사업자등록번호)"), _c(1, 3, "", 2)]]))
    src = _mini_hwpx(tmp_path / "b.hwpx", body)
    v = vault.Vault({}, info={"대표자": "홍길동", "주소": "가상시 가상로 1", "법인등록번호": "110111-0000000", "사업자등록번호": "123-45-67890"})
    rep = fill_hwpx(src, tmp_path / "o.hwpx", v, basis=400_000_000)
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    flat = re.sub(r"<[^>]+>", "", xml)
    assert "입 찰 금 액 : 금 400,000,000원(금 사억원)" in flat and "입찰 보증금 : 금 20,000,000원(금 이천만원)" in flat
    assert "서 약 자 : 홍길동" in flat
    got = {(c.row, c.col): c.text for c in _cells(xml, _spans(xml, "tbl")[0])}
    assert got[(1, 2)] == "" and got[(2, 1)] == "가상시 가상로 1"  # 대리인 묶음의 주소는 비움, 회사 주소 줄은 채움
    assert got[(3, 1)] == "110111-0000000 (123-45-67890)"
    assert any("보증금" in x for x in rep.filled)
    # 가격제안서처럼 보증금 글이 없는 서식의 '입찰금액'엔 넣지 않음(지일이 정할 금액)
    src2 = _mini_hwpx(tmp_path / "c.hwpx", para("가격 제안서") + para(" 입 찰 금 액 : 금              원(금            원)"))
    fill_hwpx(src2, tmp_path / "o2.hwpx", v, basis=400_000_000)
    assert "400,000,000" not in zipfile.ZipFile(tmp_path / "o2.hwpx").read("Contents/section0.xml").decode()


def test_main_docs_blank_forms_and_fax_override(tmp_path: Path, monkeypatch):
    """11/05 사용자 요청 — ① 첨부는 공고문·제안요청서만 ⑬⑭ 서면질의서·공동수급 서류는 공란 ⑤ FAX는 .env QUANT_FAX가 먼저."""
    from quantdocs import importer
    from quantdocs.build import is_manual, main_docs

    files = [Path(n) for n in ("공고문(가상).hwpx", "제안요청서(가상).hwp", "과업지시서(가상).hwpx", "도면.pdf")]
    keep, dropped = main_docs(files)
    assert [p.name for p in keep] == ["공고문(가상).hwpx", "제안요청서(가상).hwp"] and len(dropped) == 2
    assert main_docs([Path("과업지시서.hwpx")]) == ([Path("과업지시서.hwpx")], [])  # 둘 다 없으면 전부
    # 서식만 따로 담은 첨부도 읽음(11/05 — 공고마다 서식이 다른 곳에 있음)
    assert [p.name for p in main_docs([Path("과업지시서.hwp"), Path("붙임2_제안서 작성 서식.hwp"), Path("별지 양식.hwpx")])[0]] \
        == ["붙임2_제안서 작성 서식.hwp", "별지 양식.hwpx"]
    # 12/03 — 이름에 '제안서'가 든 첨부('…_제안서 및 과업지시서')도 처음부터 읽음(나머지 첨부로 다시 찾기에 기대지 않게)
    assert [p.name for p in main_docs([Path("공고문.hwpx"), Path("전시 설계 용역_제안서 및 과업지시서.hwpx"), Path("긴급입찰사유서.hwpx")])[0]] \
        == ["공고문.hwpx", "전시 설계 용역_제안서 및 과업지시서.hwpx"]
    assert all(is_manual(n) for n in ("서면질의서", "질의서", "공동수급표준협정서(분담이행방식)", "공동수급 대표자 선임계", "공동수급체 합의각서"))
    assert not is_manual("입찰보증금 지급 확약서") and not is_manual("사업수행능력 자기평가 심사표")
    monkeypatch.setattr(vault, "ENV_FILE", tmp_path / "none.env")
    monkeypatch.setenv("QUANT_FAX", "000-000-0000")
    monkeypatch.setenv("QUANT_EMAIL", "mail@example.com")  # 11/11 이메일·홈페이지도 .env로
    monkeypatch.setenv("QUANT_HOMEPAGE", "https://example.com/")
    v = vault.Vault({}, info={"팩스번호": "111-111-1111"})
    importer.enrich_vault(v)
    assert v.info["팩스번호"] == "000-000-0000"
    assert v.info["이메일"] == "mail@example.com" and v.info["홈페이지"] == "https://example.com/"


def test_track_form_delivery_amount_and_total_cells(tmp_path: Path):
    """국민안전체험관 서식 7 '체험물 제작·설치 실적' — '납품(도급)액(천원)'·'남품(준공)년 월 일' 머리, '실적 누계 | 건 | 천원' 줄(11/05)."""
    from quantdocs.fill import FillReport, _cells, _fill_tracks, _spans

    head = ["남품(준공)년 월 일", "사업명", "발주기관", "납품(도급)액 (천원)", "비고"]
    rows = [[_hp_cell(i, 0, h) for i, h in enumerate(head)], [_hp_cell(0, 1, "실적 누계"), _hp_cell(1, 1, "건"), _hp_cell(2, 1, "  "),
                                                               _hp_cell(3, 1, "     천원"), _hp_cell(4, 1, "")]]
    rows += [[_hp_cell(i, r, "") for i in range(5)] for r in (2, 3)]
    xml = "<hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    tracks = [{"사업명": "가상 A", "준공일": dt.date(2024, 7, 1), "계약금액(원)": 345_678_912, "발주기관": "가상시"},
              {"사업명": "가상 B", "준공일": dt.date(2025, 3, 1), "계약금액(원)": 2_100_000_000}]
    rep = FillReport("x")
    vals = {(c.row, c.col): l[0] for c, l, _ in _fill_tracks(xml, _cells(xml, _spans(xml, "tbl")[0]), tracks, rep)}
    assert vals[(2, 0)] == "2024.07.01" and vals[(2, 1)] == "가상 A" and vals[(2, 3)] == "345,678,912"
    assert vals[(1, 1)] == "2건" and vals[(1, 3)] == "2,445,678,912"  # 합계도 숫자만(11/12)
    # 금액 칸은 한 줄에 맞춰 글자를 줄이는 칸으로 표시(11/12 사용자 요청)
    amount_cells = {c.start for c in _cells(xml, _spans(xml, "tbl")[0]) if c.col == 3 and c.row >= 1}
    assert amount_cells <= rep.one_line


def test_hangul_history_table_date_line_then_content(tmp_path: Path, monkeypatch):
    """11/05 받은 연혁은 한글(.hwp) '일반현황 및 연혁' 표 — 날짜만 한 줄, 내용은 다음 줄(두 줄로 넘어가기도), 앞쪽 일반현황 표는 이름표/값 줄.
    jiil-quant-docs 폴더 맨 위의 .hwp도 읽음."""
    from quantdocs import importer
    from quantdocs.importer import read_history, read_overview

    text = "\n".join(["(가상)회사 일반현황 및 연혁", "1. 일반현황", "회 사 명", "(가상)회사", "대표자명", "(가상)대표",
                      "팩스번호", "000-000-0000", "총종업원수", "7명", "2. 회사연혁", "연 월 일", "내         용", "비  고",
                      "2009.09", "(가상) 법인설립", "2020.06", "(가상) 플랫폼", "(가상) 과제 선정", "2024.12", "(가상) 인증"])
    got = read_history(text)
    assert [(h["연월일"], h["내용"]) for h in got] == [("2009.09", "(가상) 법인설립"), ("2020.06", "(가상) 플랫폼 (가상) 과제 선정"),
                                                     ("2024.12", "(가상) 인증")]
    assert read_overview(text) == {"회사명": "(가상)회사", "대표자": "(가상)대표", "팩스번호": "000-000-0000", "종업원 수": "7명"}
    from quantdocs.fill import _label_key, _value
    assert _label_key("총직원수") == "종업원 수" and _label_key("총 종업원 수") == "종업원 수"
    assert _label_key("총 종사자수") == "종업원 수" and _label_key("참여 종사자수") != "종업원 수"  # 11/27 태백 일반현황
    assert _value("종업원 수", vault.Vault({}, info={"종업원 수": "7"})) == "7명"
    # 예전 모양('2005.03 법인 설립' 한 줄)도 그대로
    assert read_history("2005.03 (가상) 법인 설립")[0]["내용"] == "(가상) 법인 설립"

    (tmp_path / "연혁.hwp").write_bytes(b"x")
    v = vault.Vault({}, info={"회사명": "(가상)시트 값"})
    vault.add_loose(v, tmp_path)
    assert "files/연혁.hwp" in v.files
    monkeypatch.setattr(vault, "ENV_FILE", tmp_path / "none.env")
    monkeypatch.setattr(importer, "_cached_text", lambda path, data: text)
    importer.enrich_vault(v)
    assert len(v.history) == 3 and v.info["회사명"] == "(가상)시트 값" and v.info["대표자"] == "(가상)대표"


def test_justified_value_cell_gets_left_aligned_copy(tmp_path: Path):
    """11/05 제보: 양쪽 정렬 칸에 넣은 '법인등록번호 (사업자등록번호)'가 두 줄로 넘어가 첫 줄 숫자 사이가 벌어짐 → 그 칸은 왼쪽 정렬 사본."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head xmlns:hh="h"><hh:refList><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"><hh:ratio hangul="100"/>'
              '</hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="JUSTIFY"/>'
              '</hh:paraPr></hh:paraProperties></hh:refList></hh:head>')
    src = _mini_hwpx(tmp_path / "j.hwpx", _tbl([[_c(0, 0, "법인등록번호(사업자등록번호)"), _c(1, 0, "")]]))
    with zipfile.ZipFile(src) as z:
        items = {n: z.read(n) for n in z.namelist()}
    items["Contents/header.xml"] = header.encode()
    with zipfile.ZipFile(src, "w") as z:
        for n, d in items.items():
            z.writestr(n, d)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"법인등록번호": "000000-0000000", "사업자등록번호": "000-00-00000"}))
    out = zipfile.ZipFile(tmp_path / "o.hwpx")
    sec, head = out.read("Contents/section0.xml").decode(), out.read("Contents/header.xml").decode()
    cell = re.findall(r"<hp:tc.*?</hp:tc>", sec, re.S)[1]
    pid = re.search(r'paraPrIDRef="(\d+)"', cell).group(1)
    assert pid != "0" and re.search(rf'<hh:paraPr id="{pid}"><hh:align horizontal="LEFT"/>', head) and 'itemCnt="2"' in head


def test_long_history_table_splits_across_pages(tmp_path: Path):
    """11/05 사용자 요청: 연혁이 칸보다 길어 쪽 끝에서 잘림 → 그 표만 '글자처럼 취급'을 풀고 쪽 경계에서 '나눔'(pageBreak=TABLE),
    문단 위 간격(prev)도 높이 어림에 넣음. 짧은 연혁이면 그대로."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head xmlns:hh="h"><hh:refList><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"><hh:ratio hangul="100"/>'
              '</hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="LEFT"/>'
              '<hh:margin><hc:prev value="1000"/></hh:margin><hh:lineSpacing type="PERCENT" value="160"/></hh:paraPr></hh:paraProperties>'
              '</hh:refList></hh:head>')
    cell = ('<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>주요연혁</hp:t></hp:run></hp:p></hp:subList>'
            '<hp:cellAddr colAddr="0" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="40000" height="10000"/></hp:tc>')
    body = ('<hp:p><hp:run><hp:tbl pageBreak="NONE" rowCnt="1" colCnt="1"><hp:sz width="40000" height="10000"/>'
            '<hp:pos treatAsChar="1" affectLSpacing="1"/><hp:tr>' + cell + '</hp:tr></hp:tbl></hp:run>'
            '<hp:linesegarray><hp:lineseg/></hp:linesegarray></hp:p>')

    def run(n):
        src = _mini_hwpx(tmp_path / f"h{n}.hwpx", body)
        with zipfile.ZipFile(src) as z:
            items = {k: z.read(k) for k in z.namelist()}
        items["Contents/header.xml"] = header.encode()
        with zipfile.ZipFile(src, "w") as z:
            for k, d in items.items():
                z.writestr(k, d)
        v = vault.Vault({}, history=[{"연월일": f"20{10 + i}.01", "내용": f"(가상) 연혁 {i}"} for i in range(n)])
        rep = fill_hwpx(src, tmp_path / f"o{n}.hwpx", v)
        return zipfile.ZipFile(tmp_path / f"o{n}.hwpx").read("Contents/section0.xml").decode(), rep
    sec, rep = run(20)
    assert 'pageBreak="TABLE"' in sec and 'treatAsChar="0"' in sec and "<hp:linesegarray>" not in sec.split("</hp:tbl>")[-1]
    assert any("나뉘게" in x for x in rep.filled)
    sec, _ = run(2)
    assert 'pageBreak="NONE"' in sec and 'treatAsChar="1"' in sec


def test_staff_excel_in_folder_and_pick(tmp_path: Path):
    """11/05 사용자 요청: 기술인력 엑셀을 jiil-quant-docs 폴더에서 바로 읽음(묶음 다시 잠그지 않게, 등급이 '업무' 칸·입사일 '2011.09.01' 글자여도),
    화면에서 고른 사람만 자기평점 기술인력 점수에(staff_status — 조건에 안 맞는 사람은 이유와 함께 빠짐)."""
    from openpyxl import Workbook

    from quantdocs.selfscore import Criterion, score, staff_status

    wb = Workbook()
    ws = wb.active
    ws.append(["이름", "입사일", "업무"])
    for r in (["(가)갑", "2011.09.01", "특급"], ["(가)을", "2020.02.17", "고급"], ["(가)병", "2026.10.01", "초급"], ["(가)정", "2019.01.01", ""]):
        ws.append(r)
    wb.save(tmp_path / "기술인력.xlsx")
    (tmp_path / "~$기술인력.xlsx").write_bytes(b"lock")  # 엑셀이 열어 둔 임시 파일은 안 읽음
    v = vault.Vault({}, staff=[{"이름": "(가)옛 사람", "등급": "특급", "입사일": dt.date(2010, 1, 1)}])
    vault.add_loose(v, tmp_path)
    assert v.staff_src == "기술인력.xlsx" and [r["이름"] for r in v.staff] == ["(가)갑", "(가)을", "(가)병", "(가)정"]
    c = Criterion("기술인력", 6, "staff", note="※ 공고일 기준 6개월 이상 근무", per_grade={"특급": 1.0, "고급": 0.5, "초급": 0.2})
    st = {p["이름"]: (p["counted"], p["why"]) for p in staff_status(c, v, dt.date(2026, 11, 5))}
    assert st == {"(가)갑": (True, ""), "(가)을": (True, ""), "(가)병": (False, "재직 6개월 미만·입사일 없음"), "(가)정": (False, "등급 없음")}
    assert score([c], v, dt.date(2026, 11, 5))[0].score == 1.5
    v.staff = [r for r in v.staff if r["이름"] in {"(가)갑"}]  # 화면에서 갑만 고름 — build(staff_pick=)가 하는 일
    assert score([c], v, dt.date(2026, 11, 5))[0].score == 1.0


def test_staff_zero_picked_gets_lowest_band():
    """11/11 사용자 제보: 화면에서 0명을 고르면 '자료 없음'으로 점수가 비었음 — 0명 = 0점 → '점수 30점 미만' 구간 2.0점이어야 함.
    (화면에서 고르지 않았는데 인력 자료가 없으면 예전처럼 '자료 없음')"""
    from quantdocs.selfscore import Band, Criterion, score

    c = Criterion("참여기술자", 5, "staff", per_grade={"특급": 10.0, "고급": 8.0, "중급": 6.0, "초급": 4.0})
    c.unit = "점"
    c.bands = [Band(50, None, 5.0, "점수 50점 이상"), Band(40, 50, 4.0, "점수 50점 미만 40점 이상"),
               Band(30, 40, 3.0, "점수 40점 미만 30점 이상"), Band(None, 30, 2.0, "점수 30점 미만")]
    v = vault.Vault({}, staff=[])
    assert score([c], v, dt.date(2026, 11, 11))[0].score is None  # 자료 없음
    v.staff_pick_from_screen = True  # build(staff_pick=[])가 하는 일
    got = score([c], v, dt.date(2026, 11, 11))[0]
    assert got.score == 2.0 and "0명" in got.basis and "30점 미만" in got.basis


def test_signature_lines_without_colon_and_manual_form(tmp_path: Path):
    """11/05 사용자 요청: 대표자 서명이 있는 서식엔 자동 기재 — 쌍점 없는 '서 약 자      (인) (사용인감)'(보안서약서),
    직접 기입 서식(재직증명서)은 표는 그대로 두고 표 밖 서명 줄만(sign_only)."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선"})

    def para(t):
        return f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", para("서 약 자                 (인) (사용인감)")), tmp_path / "ao.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "ao.hwpx").read("Contents/section0.xml").decode()
    assert re.search(r"서 약 자  홍길동 +\(인\) \(사용인감\)", out)
    body = (_tbl([[_c(0, 0, "주     소"), _c(1, 0, "")]]) + para("업 체 명 :") + para("주    소 :") + para("대 표 자 :                (인)"))
    fill_hwpx(_mini_hwpx(tmp_path / "b.hwpx", body), tmp_path / "bo.hwpx", v, sign_only=True)
    out = zipfile.ZipFile(tmp_path / "bo.hwpx").read("Contents/section0.xml").decode()
    assert "업 체 명 : (주)가상" in out and "주    소 : 강원 정선" in out and re.search(r"대 표 자 : 홍길동 +\(인\)", out)
    assert out.count("강원 정선") == 1  # 표 안 '주소' 칸(직원 주소)은 그대로


def test_staff_box_only_when_rfp_has_staff_criteria(tmp_path: Path):
    """11/05 사용자 요청: 기술인력 칸은 제안요청서에 기술인력 배점 기준이 있는 공고에서만 — summary.staff_on."""
    from quantdocs.build import analyze, summary

    v = vault.Vault({}, staff=[{"이름": "(가)갑", "등급": "특급", "입사일": dt.date(2020, 1, 1)}])
    rfp = _score_doc(tmp_path)  # 기술인력 배점표 있음
    on = summary(analyze([rfp], v, dt.date(2026, 11, 3), tmp_path / "w1"))
    assert on["staff_on"] and on["staff"] and "특급 1점" in on["staff_rule"]
    plain = _mini_hwpx(tmp_path / "plain.hwpx", '<hp:p><hp:run charPrIDRef="0"><hp:t>가상 공고문</hp:t></hp:run></hp:p>')
    assert summary(analyze([plain], v, dt.date(2026, 11, 3), tmp_path / "w2"))["staff_on"] is False


def test_patent_folder_counts_and_bundle(tmp_path: Path):
    """11/05 사용자 결정 (가): jiil-quant-docs 폴더의 '특허증' 하위 폴더 PDF — 특허목록 시트가 비면 파일 수로 건수를 세어 자기평점(보유기술)을
    자동으로, 보유기술을 평가하는 공고면 특허증 원본을 통합본 끝에."""
    from quantdocs.build import analyze
    from quantdocs.selfscore import AUTO_KINDS, read_criteria, score

    (tmp_path / "특허증").mkdir()
    for i in range(3):  # 내용이 다른 PDF(같으면 한 번만 읽음)
        (tmp_path / "특허증" / f"(가상)특허{i}.pdf").write_bytes(_blank_pdf(i + 1))
    (tmp_path / "기타폴더").mkdir()
    (tmp_path / "기타폴더" / "무관.pdf").write_bytes(_blank_pdf(5))
    v = vault.Vault({}, patents=[])
    vault.add_loose(v, tmp_path)
    # 하위 폴더도 모두 읽지만(11/05 '정량서류'·'회사자료' 폴더) 특허 건수는 경로에 '특허'가 든 파일만
    assert len(v.patents) == 3 and v.patent_src == "파일" and "files/기타폴더/무관.pdf" in v.files
    assert "patent" in AUTO_KINDS
    crit = [c for c in read_criteria([_score_doc(tmp_path)]) if c.kind == "patent"]
    got = score(crit, v, dt.date(2026, 11, 3))[0]
    assert got.score == 2.0 and "특허증 파일 수" in got.basis  # '2건 이상' 2점
    a = analyze([_score_doc(tmp_path)], v, dt.date(2026, 11, 3), tmp_path / "w")
    assert [p.path for p in a.picks if "특허" in p.section] == [f"files/특허증/(가상)특허{i}.pdf" for i in range(3)]


def test_bundle_includes_history_and_all_base_docs(tmp_path: Path):
    """11/05 사용자 요청: 통합본.pdf에 공고 관련 자격증·연혁·기타 회사 서류 모두 — 제출서류 목록에 없어도 기본 서류는 넣고,
    연혁 PDF가 없으면 연혁 표 한 장을 만들어 넣음. 공고 자격에 없는 직접생산 증명서는 안 넣음."""
    from pypdf import PdfReader

    from quantdocs.bundle import HISTORY, merge, pick

    files = {f"files/{n}": _blank_pdf() for n in ("사업자등록증.pdf", "법인등기부등본.pdf", "신용평가등급확인서.pdf", "책상(직접생산).pdf")}
    picks, _ = pick(list(files), ["사업자등록증 사본 1부"], [], with_history=True)
    got = [(p.section, p.path) for p in picks]
    assert got[0] == ("사업자등록증", "files/사업자등록증.pdf") and ("회사 연혁", HISTORY) in got
    assert ("법인등기부등본", "files/법인등기부등본.pdf") in got and ("신용평가등급확인서", "files/신용평가등급확인서.pdf") in got
    assert not any("책상" in p for _, p in got)
    v = vault.Vault(files, info={"회사명": "(가상)회사"}, history=[{"연월일": "2009.09", "내용": "(가상) 법인 설립"}])
    out, skipped = merge(picks, v, tmp_path / "b.pdf")
    if not any("글꼴" in s for s in skipped):  # 한글 글꼴이 있는 곳(서버 PC)에서만 연혁 표가 들어감
        assert "(가상) 법인 설립" in "".join(pg.extract_text() or "" for pg in PdfReader(out).pages)
    # 연혁 PDF가 있으면 표 대신 그 파일
    files["files/회사연혁.pdf"] = _blank_pdf()
    picks, _ = pick(list(files), [], [], with_history=True)
    assert ("회사 연혁", "files/회사연혁.pdf") in [(p.section, p.path) for p in picks]


def test_credit_rating_pdf_feeds_score_and_bundle(tmp_path: Path, monkeypatch):
    """11/05 사용자: 기업신용평가확인서 PDF를 폴더('정량서류' 등 하위 폴더)에 둠 — 등급·종류·평가일을 읽어 자기평점 경영상태에 쓰고, 통합본에도."""
    from quantdocs import importer
    from quantdocs.bundle import pick
    from quantdocs.importer import read_credit

    text = "기업신용평가등급 확인서\n업체명 (가상)회사\n신용등급 : BB+\n평가일자 : 2026. 06. 15\n유효기간 : 2026.06.15 ~ 2027.06.30"
    assert read_credit(text) == {"신용평가등급": "BB+", "신용평가 종류": "기업신용평가등급", "신용평가 평가일": "2026-06-15",
                                 "신용평가 유효기간": "2027-06-30"}
    assert read_credit("기업어음 신용평가\n평가등급\nA3+") ["신용평가 종류"] == "기업어음"
    assert read_credit("신용평가 안내문") == {}
    kcb = "신용평가등급확인서\n● 기업명 (가상)회사 기업신용평가등급\nBB+\n● 등급평가일 2026년 06월 16일\n● 유효기간 2027년 06월 15일"  # KCB 확인서 모양
    assert read_credit(kcb) == {"신용평가등급": "BB+", "신용평가 종류": "기업신용평가등급", "신용평가 평가일": "2026-06-16",
                                "신용평가 유효기간": "2027-06-15"}
    # 스캔본 OCR 글 — 한글 글자마다 띄움, BB+를 88+로 읽음(11/16 KCB 확인서)
    ocr = ("* 기 업 명 Aa 기 업 신 용 평 가 등 급\n* 등 급 평 가 일 2025 년 06 월 17 일\n* 유 효 기 간 2026 년 06 월 16 일\n"
           "* 제 출 처 및 용 도 공 공 기 관 제 출 용 회 사 채 등 급 88+")
    got = read_credit(ocr)
    assert (got["신용평가등급"], got["신용평가 평가일"], got["신용평가 유효기간"]) == ("BB+", "2025-06-17", "2026-06-16")
    (tmp_path / "정량서류").mkdir()
    (tmp_path / "정량서류" / "기업신용평가확인서.pdf").write_bytes(_blank_pdf())
    v = vault.Vault({}, info={"신용평가등급": "B0"})
    vault.add_loose(v, tmp_path)
    assert "files/정량서류/기업신용평가확인서.pdf" in v.files
    monkeypatch.setattr(vault, "ENV_FILE", tmp_path / "none.env")
    monkeypatch.setattr(importer, "_cached_text", lambda path, data: text if "신용" in path else "")
    notes = importer.enrich_vault(v)
    assert v.info["신용평가등급"] == "BB+" and any("BB+" in n for n in notes)  # 확인서 값이 시트보다 먼저
    picks, _ = pick(list(v.files), [], [])
    assert [p.path for p in picks] == ["files/정량서류/기업신용평가확인서.pdf"]


def test_loose_folders_skip_duplicate_contents(tmp_path: Path):
    """11/05: '정량서류'·'회사자료' 폴더에 같은 서류가 겹침 — 내용이 같으면 이름이 달라도 한 번만(통합본에 두 번 안 들어가게)."""
    pdf = _blank_pdf()
    for d, n in (("정량서류", "사업자등록증.pdf"), ("회사자료/files", "사업자등록증 사본.pdf"), ("회사자료/files", "법인등기부등본.pdf")):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
        (tmp_path / d / n).write_bytes(pdf if "사업자" in n else _blank_pdf(2))
    v = vault.Vault({})
    vault.add_loose(v, tmp_path)
    assert sorted(v.files) == ["files/정량서류/사업자등록증.pdf", "files/회사자료/files/법인등기부등본.pdf"]


@needs_sample
def test_forms_found_in_other_attachment_when_rfp_has_none(tmp_path: Path, monkeypatch):
    """11/05 제보: '공고 자료에서 서식 목록을 찾지 못했습니다' — 공고문·제안요청서만 읽게 한 뒤 서식이 다른 첨부에 있는 공고.
    공고문·제안요청서에서 서식을 못 찾으면 나머지 첨부까지 읽어 찾음."""
    import shutil

    from quantdocs import web
    from quantdocs.g2b import NoticeFiles

    d = tmp_path / "n"
    d.mkdir()
    notice = _mini_hwpx(d / "공고문.hwpx", '<hp:p><hp:run charPrIDRef="0"><hp:t>(가상) 공고문 — 서식 없음</hp:t></hp:run></hp:p>')
    other = d / "과업지시서.hwpx"
    shutil.copyfile(FIXTURES / "jeongseon_culture_center_rfp.hwpx", other)
    monkeypatch.setattr(web, "_offline", lambda no, out: None)
    monkeypatch.setattr(web, "fetch_notice", lambda no, out: NoticeFiles(no, "000", "(가상) 공고", "가상", "용역", "협상에 의한 계약",
                                                                       "", "2026-08-20 10:00", [], [notice, other]))
    monkeypatch.setattr(web, "_git_pull", lambda: "")
    monkeypatch.setattr(web.vault_mod, "load", lambda: vault.Vault({}))
    monkeypatch.setattr(web, "JOBS", tmp_path / "jobs")
    job = {"id": "t1", "no": "R26BK0", "state": "running"}
    web._run_analyze(job)
    assert job["state"] == "ready", job.get("error")
    assert len(job["summary"]["forms"]) >= 20 and any("나머지 첨부에서 서식" in n for n in job["summary"]["notes"])
    assert "과업지시서.hwpx" in job["notice"]["files"]


def test_folders_by_kind_and_example_folder_skipped(tmp_path: Path):
    """11/05 사용자가 서류를 종류별 폴더로 나눔 — 파일 이름에 종류가 없어도 폴더 이름으로 통합본 규칙·연혁을 고르고, '예시_…' 폴더는 안 읽음."""
    from quantdocs.bundle import pick

    for d, n, pages in (("기업신용평가확인", "(27.6.15).pdf", 1), ("연혁", "회사소개.pdf", 2), ("경쟁입찰참가등록증", "스캔0001.pdf", 3),
                        ("예시_사업수행능력평가서", "남의평가서.pdf", 4)):
        (tmp_path / d).mkdir()
        (tmp_path / d / n).write_bytes(_blank_pdf(pages))
    v = vault.Vault({})
    vault.add_loose(v, tmp_path)
    assert not any("예시" in k for k in v.files)
    got = [(p.section, p.path) for p in pick(list(v.files), [], [], with_history=True)[0]]
    assert ("회사 연혁", "files/연혁/회사소개.pdf") in got
    assert ("신용평가등급확인서", "files/기업신용평가확인/(27.6.15).pdf") in got
    assert ("경쟁입찰참가자격등록증", "files/경쟁입찰참가등록증/스캔0001.pdf") in got


def test_orders_excel_in_folder_becomes_tracks(tmp_path: Path, monkeypatch):
    """11/05 사용자 요청: 공사수주현황 엑셀도 폴더에서 바로 실적목록으로 — 묶음 실적에 적어 둔 발주기관·지분율 등은 사업명으로 살림."""
    from openpyxl import Workbook

    from quantdocs import notice

    monkeypatch.setattr(notice, "track_field", lambda n: "전시·체험")
    (tmp_path / "공사수주현황").mkdir()
    wb = Workbook()
    ws = wb.active
    ws.append(["공사 수주 현황"])
    ws.append(["No.", "사업명", "계약종류", "사업기간", "계약금"])
    ws.append([1, "(가상) 전시관 조성", "용역", "2024.01.02~2024.06.30", 300_000_000])
    ws.append([2, "(가상) 새 체험관", "공사", "2025.03.01~2025.09.30", 120_000_000])
    ws.append(["", "합계", "", "", 420_000_000])
    wb.save(tmp_path / "공사수주현황" / "공사수주현황.xlsx")
    v = vault.Vault({}, tracks=[{"사업명": "(가상) 전시관  조성", "발주기관": "(가상)시", "지분율(%)": 60, "계약금액(원)": 1},
                                {"사업명": "(가상) 직접 더한 실적", "준공일": dt.date(2023, 1, 1)}])
    vault.add_loose(v, tmp_path)
    assert v.tracks_src == "공사수주현황/공사수주현황.xlsx"
    got = {t["사업명"]: t for t in v.tracks}
    assert got["(가상) 전시관 조성"]["발주기관"] == "(가상)시" and got["(가상) 전시관 조성"]["지분율(%)"] == 60
    assert got["(가상) 전시관 조성"]["계약금액(원)"] == 300_000_000 and got["(가상) 전시관 조성"]["준공일"] == dt.date(2024, 6, 30)
    assert "(가상) 새 체험관" in got and "(가상) 직접 더한 실적" in got and len(v.tracks) == 3


def test_pdf_form_table_grid_with_merged_cells():
    """11/05 사용자 결정 (다): PDF 서식 쪽 그림에서 표 칸 찾기 — 가로·세로 선으로 격자, 선이 없는 곳은 합친 칸, 회색 바탕 칸."""
    import numpy as np

    from quantdocs.pdfforms import find_tables

    g = np.full((900, 1200), 255, dtype=np.uint8)
    xs, ys = [100, 400, 700, 1000], [100, 200, 300, 600]
    for y in ys:
        g[y - 1:y + 2, 100:1001] = 0
    for x in xs:
        for r in range(3):
            if x == 400 and r == 2:  # 마지막 줄은 400 선이 없음 → 첫 두 칸 합침
                continue
            g[ys[r]:ys[r + 1] + 1, x - 1:x + 2] = 0
    g[110:190, 110:390] = 220  # 회색 이름표 칸
    tables, mask = find_tables(g)
    assert len(tables) == 1
    t = tables[0]
    assert len(t.xs) == 4 and len(t.ys) == 4
    assert (2, 0, 1, 2) in t.cells and (0, 0, 1, 1) in t.cells and len(t.cells) == 8
    assert (0, 0) in t.shade and (0, 1) not in t.shade and mask[ys[0], 500]


def test_pdf_form_rebuild_writes_cuttable_hwpx(tmp_path: Path, monkeypatch):
    """다시 만든 한글 서식은 '[서식 N] 제목' 머리 문단마다 잘리고(forms_cut.cut), 표 칸 글은 회사 정보 채우기가 그대로 씀."""
    import numpy as np
    from reportlab.pdfgen import canvas

    from quantdocs import pdfforms
    from quantdocs.fill import fill_hwpx
    from quantdocs.forms_cut import cut

    p = tmp_path / "rfp.pdf"
    c = canvas.Canvas(str(p))
    c.drawString(50, 800, "서식 2 일반현황")
    c.showPage()
    c.save()

    def fake_page(img, st, width, pb, uid, drop_head=False):  # 그림·OCR 대신 표 하나(회사명 | 빈칸)
        t = pdfforms.Table([100, 300, 600], [100, 200], [(0, 0, 1, 1), (0, 1, 1, 1)])
        t.words[(0, 0)] = [pdfforms.Word("회사명", 120, 130, 200, 160)]
        return pdfforms._table_xml(st, t, 1.0, uid), ["[서식 2] 일반현황"]
    monkeypatch.setattr(pdfforms, "page_xml", fake_page)
    monkeypatch.setattr(pdfforms, "form_pages", lambda data, texts: [0])  # 시험 PDF엔 한글 글꼴이 없어 '서식' 글자가 안 읽힘
    monkeypatch.setattr("quantdocs.importer._ocr_setup", lambda: object())
    out, notes, titles = pdfforms.rebuild(p, tmp_path / "f.hwpx", names={"2": "일반현황"})
    assert out and titles == {"2": "일반현황"} and "다시 만듦" in notes[-1]
    parts = cut(out, tmp_path / "cut", {"2": "일반현황"})
    assert [(x.no, x.title) for x in parts] == [("2", "일반현황")]
    fill_hwpx(tmp_path / "cut" / parts[0].file, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(가상)회사"}))
    assert "(가상)회사" in zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()


def test_hidden_form_head_read_from_page_top(monkeypatch):
    """'[서식 7]' 머리가 PDF 글 정보에 없는 쪽 — 쪽 위만 OCR해 머리 줄을 붙임(11/05 창업진흥원 입찰보증금지급각서, OCR을 켰을 때)."""
    from quantdocs import importer, notice
    monkeypatch.setattr(notice, "NOTICE_OCR", True)

    pages = ["- 34 -\n서식 서식 [ 1]  제안서 표지제안서 표지\n제 안 서", "- 45 -\n제 14 조 운영위원회", "- 46 -\n입 찰 보 증 금 지 급 각 서\n1. 입찰건명 :"]
    seen = []

    def fake(data, idx, frac=0.15, dpi=300):
        seen.extend(idx)
        return {1: "한다.\n", 2: "[서직 7]\n\n입찰보증금지급각서\n"}
    monkeypatch.setattr(importer, "ocr_page_tops", fake)
    text = notice._add_hidden_heads(b"", pages, "\n".join(pages), "r.pdf")
    assert seen == [1, 2]
    assert "[서식 7] 입찰보증금지급각서\n- 46 -" in text
    assert "[서식 1]" not in text.split("- 45 -")[1]
    names = [f.no for f in notice.read_forms(text, "r.pdf", notice.load_catalog())]
    assert 7 in names or "7" in names


def test_hidden_form_head_guessed_without_ocr(monkeypatch):
    """OCR이 없어도 쪽 첫 줄이 '…각서' 제목이면 앞 서식 다음 번호로(11/05 — 서버 PC에서 서식 7이 여전히 안 보임)."""
    from quantdocs import importer, notice

    pages = ["- 28 -\n목차 서식 서식 [ 1]", "- 42 -\n서식 공동수급표준협정서서식 공동수급표준협정서[ 6] ( )\nㆍ",
             "- 43 -\nㆍ ㆍ", "- 46 -\n                 입 찰 보 증 금 지 급 각 서입 찰 보 증 금 지 급 각 서  \n  입찰건명 입찰건명 1. :"]
    monkeypatch.setattr(importer, "ocr_page_tops", lambda *a, **k: None)
    text = notice._add_hidden_heads(b"", pages, "\n".join(pages), "r.pdf")
    assert "[서식 7] 입찰보증금지급각서\n- 46 -" in text
    assert text.count("[서식 7]") == 1
    assert notice.guess_form_title("- 43 -\nㆍ ㆍ") is None


def test_bond_amount_filled_without_won_brackets(tmp_path):
    """'입찰금액 :      원 * 부가세 포함'·'입찰보증금액 :      원'·'입찰건명 :' — 금액 칸만 빈 모양도(11/05 창업진흥원 서식 7)."""
    from quantdocs import fill

    rep = fill.FillReport("x")
    xml = ("<hp:p><hp:run><hp:t>입찰보증금지급각서</hp:t></hp:run></hp:p>"
           "<hp:p><hp:run><hp:t>1. 입 찰 건명</hp:t></hp:run></hp:p>"
           "<hp:p><hp:run><hp:t>2. 입찰금액 :          원 * 부가세 포함</hp:t></hp:run></hp:p>"
           "<hp:p><hp:run><hp:t>3. 입찰보증금율 : 5%</hp:t></hp:run></hp:p>"
           "<hp:p><hp:run><hp:t>4. 입 찰 보 증 금 액 원</hp:t></hp:run></hp:p>")
    out = fill._fill_bond(xml, 90_000_000, rep, "스타트업 타운 설계 용역")
    plain = out.replace(fill._VS, "").replace(fill._VE, "")
    assert "입찰금액 : 90,000,000 원 * 부가세 포함" in plain
    assert f"입 찰 보 증 금 액 {int(90_000_000 * fill.BOND_RATE):,} 원" in plain
    assert "입 찰 건명 : 스타트업 타운 설계 용역" in plain
    assert "5%" in plain


def test_bid_name_label_cell_not_filled_twice():
    """11/06 필암서원 서식 5: '입 찰 건 명 :'만 든 표 칸엔 공고 이름을 끼워 넣지 않음 — 오른쪽 값 칸에 따로 들어가 두 번 보였음.
    표 밖 문단·여러 줄 칸의 '입찰건명 :'은 그대로 채움."""
    from quantdocs import fill

    title = "필암서원 집성관 디지털 콘텐츠 보강 기획 및 제작설치"
    head = "<hp:p><hp:run><hp:t>입찰보증금 지급 확약서</hp:t></hp:run></hp:p>"
    cell = lambda t: f"<hp:tc><hp:subList><hp:p><hp:run><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList></hp:tc>"
    table = f"<hp:tbl><hp:tr>{cell('입 찰 건 명 :')}{cell(' ')}</hp:tr></hp:tbl>"
    out = fill._fill_bond(head + table, 400_000_000, fill.FillReport("x"), title)
    assert title not in out.replace(fill._VS, "").replace(fill._VE, "")
    # 표 밖 문단은 그대로 채움(창업진흥원 서식 7 모양)
    para = "<hp:p><hp:run><hp:t>1. 입찰건명 :</hp:t></hp:run></hp:p>"
    out = fill._fill_bond(head + para, 400_000_000, fill.FillReport("x"), title)
    assert f"입찰건명 : {title}" in out.replace(fill._VS, "").replace(fill._VE, "")


def test_ocr_sign_lines_restored_for_fill():
    """OCR이 쌍점을 빠뜨린 서명 줄 '대표자 (인)'·'주 소'·'Al ok 업체명'을 한글 서식 모양으로(11/05 — 한글 서식에서 채우는 값은 OCR 서식에서도)."""
    from quantdocs.pdfforms import _sign_line

    assert _sign_line("대표자 (인)").startswith("대표자 :") and _sign_line("대표자 (인)").endswith("(인)")
    assert _sign_line("주 소") == "주 소 : "
    assert _sign_line("Al ok 업체명") == "업체명 : "
    assert _sign_line("1. 입 찰 건명") == "1. 입 찰 건명 : "
    for keep in ("2026 년 월 일", "작성자 (연락처 휴대폰, e-mail)", "2. 제안서 내용 구성", "창업진흥원장 귀하"):
        assert _sign_line(keep) == keep


def test_institution_name_line_in_pledge_is_bidder(tmp_path):
    """각서 끝 '기관명 : / 대표자 : (인)' = 입찰자 회사(11/05 창업진흥원 서식 7)."""
    from quantdocs import fill, vault

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    rep = fill.FillReport("x")
    xml = ("<hp:p><hp:run><hp:t>입찰보증금지급각서</hp:t></hp:run></hp:p>"
           "<hp:p><hp:run><hp:t>기관명 : </hp:t></hp:run></hp:p>"
           "<hp:p><hp:run><hp:t>대표자 :                (인)</hp:t></hp:run></hp:p>")
    out = fill._fill_label_paragraphs(xml, v, rep).replace(fill._VS, "").replace(fill._VE, "")
    assert "기관명 : (주)가상" in out and "홍길동" in out


def test_hidden_form_head_title_when_ocr_spaces_letters(monkeypatch):
    """서버 OCR이 '[서식 7]' 뒤 제목을 '입 찰 보 증 …'처럼 띄어 읽거나 못 읽어도 목록에 이름이 들어감(11/05 서버 화면)."""
    from quantdocs import importer, notice
    monkeypatch.setattr(notice, "NOTICE_OCR", True)

    pages = ["- 28 -\n목차 서식 서식 [ 1]", "- 42 -\n서식 공동수급표준협정서서식 공동수급표준협정서[ 6] ( )\nㆍ",
             "- 46 -\n                 입 찰 보 증 금 지 급 각 서입 찰 보 증 금 지 급 각 서  \n  입찰건명 입찰건명 1. :"]
    for top in ("[서식 7]\n\n입 찰 보 증 금 지 급 각 서\n", "[서식 7]\n\nxr =\n"):
        monkeypatch.setattr(importer, "ocr_page_tops", lambda *a, top=top, **k: {2: top})
        text = notice._add_hidden_heads(b"", pages, "\n".join(pages), "r.pdf")
        assert "[서식 7] 입찰보증금지급각서\n" in text
        forms = {str(f.no): f.name for f in notice.read_forms(text, "r.pdf", notice.load_catalog())}
        assert "입찰보증금" in forms.get("7", "")


def test_license_groups_from_g2b_override_misread_attachment(tmp_path):
    """나라장터 면허제한 '[건축사사무소(4817)] 업종 또는 [실내건축공사업(4990)] 업종'(그룹 둘) — 첨부 글(OCR)에서 '또는'을 못 읽어
    둘 다 '필수'로 나와도 웹앱 수집처럼 그룹 구조로 '이 중 하나'(11/05 창업진흥원 제보)."""
    from quantdocs import g2b

    raw = [{"bidNtceNo": "R26BK0", "bidNtceOrd": "000", "lmtGrpNo": "1", "lmtSno": "1", "lcnsLmtNm": "건축사사무소/4817"},
           {"bidNtceNo": "R26BK0", "bidNtceOrd": "000", "lmtGrpNo": "2", "lmtSno": "1", "lcnsLmtNm": "실내건축공사업/4990"}]
    groups = g2b.license_groups(raw, "R26BK0")
    assert groups == [[["건축사사무소(4817)"]], [["실내건축공사업(4990)"]]]
    doc = tmp_path / "제안요청서.hwpx"
    import zipfile
    sec = ('<hs:sec xmlns:hs="s" xmlns:hp="p"><hp:p><hp:run><hp:t>2. 입찰참가자격</hp:t></hp:run></hp:p>'
           '<hp:p><hp:run><hp:t>가. 「국가를 당사자로 하는 계약에 관한 법률 시행령」 제12조에 따른 자격을 갖춘 자</hp:t></hp:run></hp:p>'
           '<hp:p><hp:run><hp:t>나. 건축사사무소(업종코드 4817)를 등록한 자</hp:t></hp:run></hp:p>'
           '<hp:p><hp:run><hp:t>다. 실내건축공사업(업종코드 4990)을 등록한 자</hp:t></hp:run></hp:p>'
           '<hp:p><hp:run><hp:t>3. 입찰 방법</hp:t></hp:run></hp:p></hs:sec>')
    with zipfile.ZipFile(doc, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/section0.xml", sec)
    plain = g2b.qualification_rows([doc], {"4990"}, None, ["건축사사무소", "실내건축공사업"])
    assert [r["kind"] for r in plain if r["items"][0]["code"]] == ["필수", "필수"]  # 글만 보면 둘 다 필수(문서가 그렇게 적음)
    rows = g2b.qualification_rows([doc], {"4990"}, None, ["건축사사무소", "실내건축공사업"], groups)
    lic = [r for r in rows if any(i["code"] for i in r["items"])]
    assert len(lic) == 1 and lic[0]["kind"] == "이 중 하나"
    assert {i["code"] for i in lic[0]["items"]} == {"4817", "4990"}


def test_pdf_form_table_cells_cover_grid_once():
    """칸들이 격자를 빈틈·겹침 없이 덮어야 한글이 열림 — 'ㄱ'자 합친 칸은 한 칸씩, 칸이 시작하지 않는 줄은 합침(11/05 서식 7 오류)."""
    import numpy as np
    from quantdocs import pdfforms

    img = np.full((400, 600), 255, dtype=np.uint8)
    for y in (20, 120, 220, 320):
        img[y - 1:y + 2, 20:580] = 0
    for x in (20, 200, 400, 580):
        img[20:320, x - 1:x + 2] = 0
    img[121:219, 199:202] = 255  # 가운데 세로선 일부를 지워 (1,0)-(1,1) 합침
    img[219:222, 21:199] = 255  # (1,0)-(2,0) 합침 → (1,0),(1,1),(2,0) 'ㄱ'자
    tables, _ = pdfforms.find_tables(img)
    t = tables[0]
    R, C = len(t.ys) - 1, len(t.xs) - 1
    grid = [[0] * C for _ in range(R)]
    for r, c, rs, cs in t.cells:
        for rr in range(r, r + rs):
            for cc in range(c, c + cs):
                grid[rr][cc] += 1
    assert all(v == 1 for row in grid for v in row)
    assert {r for r, _, _, _ in t.cells} == set(range(R))
    assert pdfforms._compact([0, 10, 20], [0, 5, 10, 15], [(0, 0, 3, 1), (0, 1, 1, 1), (1, 1, 2, 1)]) == \
        ([0, 10, 20], [0, 5, 15], [(0, 0, 2, 1), (0, 1, 1, 1), (1, 1, 1, 1)])


def test_pdf_only_forms_need_hangul_file(tmp_path):
    """서식이 PDF에만 있는 공고는 '한글 파일 필요'만 표시 — OCR로 한글 서식을 다시 만들지 않음(11/05 사용자 결정)."""
    from types import SimpleNamespace
    from quantdocs import build

    f = lambda src: SimpleNamespace(source=src)
    assert build._hwp_needed([f("제안요청서.pdf")], [Path("공고문.pdf"), Path("제안요청서.pdf")]) is True
    assert build._hwp_needed([f("제안요청서.hwp")], [Path("제안요청서.hwp")]) is False  # 한글 파일은 있음(변환 실패는 따로 알림)
    assert build._hwp_needed([f("공고문.pdf"), f("서식.hwpx")], [Path("공고문.pdf"), Path("서식.hwpx")]) is False
    assert build._hwp_needed([], [Path("공고문.pdf")]) is False
    # 11/06 필암서원: 서식 목록은 나라장터 공고문 변환본 PDF에서 읽혔지만 제안요청서는 한글 — '한글 파일 필요' 아님
    assert build._hwp_needed([f("공고문.pdf")] * 3, [Path("공고문.hwpx"), Path("공고문.pdf"), Path("제안요청서.hwpx")]) is False
    assert "from .pdfforms import" not in open(build.__file__, encoding="utf-8").read()



def test_pagefit_only_fixes_forms_wasting_a_page():
    """11/06 사용자 요청: 서식마다 새 쪽은 그대로, 1~2줄·제목만 남아 쪽 하나가 낭비될 때만 손봄 — 빈 줄 하나로 → 표 줄 여유 줄이기 → 빈 줄 빼기
    → (제목만) 표 나누기. 종이 기준 그림 서식은 그림 아래 첫 내용 뒤의 빈 줄만."""
    from types import SimpleNamespace as L

    from quantdocs import pagefit as pf
    from quantdocs.fill import _Chars

    chars = _Chars('<hh:head><hh:charPr id="0" height="1000"></hh:charPr><hh:paraPr id="0"><hh:align horizontal="CENTER"/></hh:paraPr></hh:head>')
    body = round(257 * pf.MM)

    def p(t="", inner=""):
        run = f'<hp:run charPrIDRef="0"><hp:t>{t}</hp:t>{inner}</hp:run>' if t or inner else '<hp:run charPrIDRef="0"/>'
        return f'<hp:p paraPrIDRef="0" pageBreak="0">{run}</hp:p>'

    def tbl(rows):  # rows: 칸 높이(mm) — 글은 짧아 여유가 큼
        trs = "".join(f'<hp:tr><hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>칸</hp:t></hp:run></hp:p></hp:subList>'
                      f'<hp:cellSz width="10000" height="{round(h * pf.MM)}"/></hp:tc></hp:tr>' for h in rows)
        return (f'<hp:tbl rowCnt="{len(rows)}" colCnt="2" textWrap="TOP_AND_BOTTOM" pageBreak="CELL"><hp:sz width="40000" height="{round(sum(rows) * pf.MM)}"/>'
                f'<hp:pos treatAsChar="1" affectLSpacing="0" vertRelTo="PARA" horzRelTo="PARA" horzAlign="LEFT" horzOffset="0"/>{trs}</hp:tbl>')

    mm = lambda x: round(x * pf.MM)
    # 넘침: 끝 한 줄만 다음 쪽
    f = pf._Form([p("〈서식 1〉"), p(), p(), p(), p("본문"), p("귀하")], False)
    lines = [[L(page=0, vertpos=0)], [L(page=0, vertpos=mm(10))], [L(page=0, vertpos=mm(20))], [L(page=0, vertpos=mm(30))],
             [L(page=0, vertpos=mm(40))], [L(page=1, vertpos=0)]]
    prob = pf._problem(f, lines, chars, body)
    assert prob[0] == "넘침"
    assert pf._step(f, prob, lines, chars, "", body) and len(f.paras) == 4  # 잇단 빈 줄 → 하나
    assert pf._step(f, prob, lines, chars, "", body) and len(f.paras) == 3  # 표가 없어 줄이기는 건너뜀
    assert not pf._step(f, prob, lines, chars, "", body)  # 넘침엔 표 나누기 없음
    # 두 쪽이 다 차 있으면 손대지 않음
    full = [[L(page=0, vertpos=0)], [L(page=0, vertpos=mm(200))], [L(page=1, vertpos=mm(100))]]
    assert pf._problem(pf._Form([p("a"), p("b"), p("c")], False), full, chars, body) is None
    # 제목만: 표는 그대로 두고 쪽에서 나뉘게(제목 아래에서 시작, 넘치는 부분만 다음 쪽 — 11/06 사용자 결정), 가운데 문단이면 가운데
    g = pf._Form([p("〈서식 16〉"), p("", tbl([60, 60, 60, 70]))], False)
    gl = [[L(page=0, vertpos=0)], [L(page=1, vertpos=0)]]
    prob = pf._problem(g, gl, chars, body)
    assert prob[0] == "제목만"
    center = '<hh:paraPr id="0"><hh:align horizontal="CENTER"/></hh:paraPr>'
    assert pf._step(g, prob, gl, chars, center, body) and "나뉘게" in g.done[-1]
    assert 'pageBreak="TABLE"' in g.paras[1] and 'treatAsChar="0"' in g.paras[1] and 'horzAlign="CENTER"' in g.paras[1]
    assert 'height="' + str(mm(60)) + '"' in g.paras[1]  # 칸 높이는 그대로
    # 나눌 수 없는 표(표지 — 열 하나)는 칸 여유를 줄여 첫 쪽에 들어가게
    c = pf._Form([p("〈서식 11〉"), p("", tbl([60, 60, 60, 70]).replace('colCnt="2"', 'colCnt="1"'))], False)
    assert pf._step(c, ("제목만", mm(6), 1), gl, chars, center, body) and "표 칸 여유" in c.done[-1]
    assert 'pageBreak="TABLE"' not in c.paras[1]
    # 종이 기준 그림 서식: 그림 문단 다음 첫 내용 뒤의 빈 줄만
    fig = '<hp:line><hp:pos treatAsChar="0" vertRelTo="PAPER"/></hp:line>'
    k = pf._Form([p("〈서식 13〉"), p(), p(), p("", fig), p(), p("조직표"), p(), p(), p("주) 3.")], True)
    kl = [[L(page=0, vertpos=mm(i * 20))] for i in range(8)] + [[L(page=1, vertpos=0)]]
    assert pf._step(k, pf._problem(k, kl, chars, body), kl, chars, "", body)
    assert [pf._text(x) for x in k.paras] == ["〈서식 13〉", "", "", "", "", "조직표", "", "주) 3."]


def test_patents_only_in_scope_count_and_go_in_bundle():
    """11/06 사용자 요청: 보유기술 배점이 '※ 영상 제작 및 실감 콘텐츠 관련 보유 특허'만 세는데 보유 특허를 전부 셌음(필암 8건 → 2점).
    공고 인정 분야와 이름이 맞는 특허만 처음 체크·점수·통합본, 화면에서 고르면 그 특허만, 분야 문장이 없으면 전부."""
    from types import SimpleNamespace as NS

    from quantdocs.selfscore import Band, Criterion, _patent, patent_status

    c = Criterion("보유 전문기술 현황", 2.0, "patent")
    c.note = "※ 영상 제작 및 실감 콘텐츠 관련 보유 특허\n"
    c.bands = [Band(4, None, 2.0, "4건 이상"), Band(3, 4, 1.5, "3건 이상 ~ 4건 미만"), Band(2, 3, 1.0, "2건 이상 ~ 3건 미만"),
               Band(1, 2, 0.5, "1건 이상 ~ 2건 미만"), Band(0, 1, 0.0, "0건")]
    names = ["물의순환과정작동모형", "쇼케이스조명장", "정폭도형 체험기구", "치매환자의 기억", "실감형 VR 영상 체험장치"]
    v = NS(patents=[{"명칭": n, "등록번호": n, "파일": f"files/특허증/{n}.pdf"} for n in names], patent_src="파일")
    st = patent_status(c, v)
    assert [s["counted"] for s in st] == [False, False, False, False, True]
    v.patent_pick = {s["key"] for s in st if s["counted"]}
    assert _patent(c, v).score == 0.5
    v.patent_pick = set()  # 화면에서 모두 해제 → 0건
    assert _patent(c, v).score == 0.0
    v.patent_pick = None  # 고르기 없음(예전 동작) → 전부
    assert _patent(c, v).score == 2.0
    c2 = Criterion("보유기술", 2.0, "patent")  # 분야 문장이 없으면 모두 인정
    assert all(s["counted"] for s in patent_status(c2, v))


def test_build_survives_hwpx_that_is_not_zip(tmp_path: Path):
    """11/06 제보: 만들기 'File is not a zip file' — 이름만 .hwpx이고 속은 옛 한글(OLE)인 첨부를 그대로 자르다 멈춤.
    변환기가 없으면 알림만 남기고 나머지 첨부로 만들기는 끝까지."""
    from quantdocs.build import build

    v = vault.load(PW, vault.seal_folder(_company(tmp_path), PW, tmp_path / "c.enc"))
    fake = tmp_path / "붙임_서식.hwpx"
    fake.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600)  # OLE(옛 한글) 머리
    out = build([FIXTURES / "jeongseon_culture_center_rfp.hwpx", fake], v, tmp_path / "o.zip", "정선", dt.date(2026, 8, 20), extras=True)
    z = zipfile.ZipFile(out)
    assert "통합서식.hwpx" in z.namelist()
    assert "붙임_서식.hwpx" in z.read("읽어보기.txt").decode()


def test_guide_text_cell_gets_company_in_black(tmp_path: Path):
    """11/06 제보(입찰참가신청서): '상호 또는 법인명' 값 칸에 회색 안내 '공동도급참여시 대표사'가 있어 (주)지일을 안 넣었음 —
    안내 글뿐인 칸은 빈 칸으로 보고 회사명을 검은 글씨로."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties itemCnt="2"><hh:charPr id="0" height="1000" textColor="#000000"></hh:charPr>'
              '<hh:charPr id="7" height="1200" textColor="#808080"><hh:italic/></hh:charPr></hh:charProperties></hh:head>')
    guide = ('<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="7"><hp:t>공동도급참여시 대표사</hp:t></hp:run></hp:p></hp:subList>'
             '<hp:cellAddr colAddr="1" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    src = _mini_hwpx(tmp_path / "g.hwpx", _tbl([[_c(0, 0, "상호 또는 법인명칭"), guide]]))
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "go.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    zo = zipfile.ZipFile(tmp_path / "go.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    cid = re.search(r'<hp:run charPrIDRef="(\d+)"><hp:t>\(주\)가상', out).group(1)
    assert "공동도급참여시" not in out and cid != "7"
    block = re.search(rf'<hh:charPr id="{cid}".*?</hh:charPr>', head, re.S).group(0)
    assert 'textColor="#000000"' in block and "italic" not in block  # 이름표 칸(기본) 글자 모양으로 — 기울임·회색 안 물려받음


def test_proxy_groups_bond_won_sign_and_notice_no_paragraph(tmp_path: Path):
    """11/06 제보(청주 공항사거리 서식): ① 위임장 '대 표 자'(세로 묶음) 아래 '성 명'·'연 락 처'가 빔 — 대표자 묶음이면 대표자·전화,
    대리인 묶음은 업체명만 ② 각서 '○ 입찰보증금 : 금      원 (￦      )'(이름표가 앞 run에 따로)가 빔 ③ '○ 공 고 번 호 :' 빔
    ④ '○ 입 찰 건 명 : '(뒤 run에 이름이 이미 있음)에 이름이 한 번 더 들어감."""
    from quantdocs.fill import fill_hwpx

    def c(col, row, text, rs=1):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="{rs}"/></hp:tc>')
    proxy = ("<hp:p><hp:run><hp:tbl>"
             f"<hp:tr>{c(0, 0, '대 표 자', 2)}{c(1, 0, '성  명')}{c(2, 0, '')}</hp:tr>"
             f"<hp:tr>{c(1, 1, '연  락  처')}{c(2, 1, '')}</hp:tr>"
             f"<hp:tr>{c(0, 2, '대 리 인', 2)}{c(1, 2, '성  명')}{c(2, 2, '')}</hp:tr>"
             f"<hp:tr>{c(1, 3, '연  락  처')}{c(2, 3, '')}</hp:tr></hp:tbl></hp:run></hp:p>")
    pledge = ('<hp:p><hp:run charPrIDRef="0"><hp:t>입찰보증금 지급각서</hp:t></hp:run></hp:p>'
              '<hp:p><hp:run charPrIDRef="0"><hp:t>○ 공 고 번 호 :   </hp:t></hp:run></hp:p>'
              '<hp:p><hp:run charPrIDRef="0"><hp:t>○ 입 찰 건 명 : </hp:t></hp:run><hp:run charPrIDRef="1"><hp:t>가상 전시관 조성</hp:t></hp:run></hp:p>'
              '<hp:p><hp:run charPrIDRef="0"><hp:t>○ </hp:t></hp:run><hp:run charPrIDRef="1"><hp:t>입찰보증금</hp:t></hp:run>'
              '<hp:run charPrIDRef="0"><hp:t> : 금            원 (￦            )   </hp:t></hp:run></hp:p>')
    src = _mini_hwpx(tmp_path / "p.hwpx", proxy + pledge)
    fill_hwpx(src, tmp_path / "po.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "전화번호": "033-111-2222"}),
              title="가상 전시관 조성", g2b_no="R26BK00000001-000", basis=400000000)
    out = zipfile.ZipFile(tmp_path / "po.hwpx").read("Contents/section0.xml").decode().replace("", "").replace("", "")
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", out))
    assert "성 명 홍길동 연 락 처 033-111-2222 대 리 인 성 명 연 락 처" in text
    assert "공 고 번 호 : R26BK00000001-000" in text
    assert text.count("가상 전시관 조성") == 1
    assert "금 이천만 원 (￦ 20,000,000 )" in text


def test_plain_font_title_and_seal_glyph_signature(tmp_path: Path):
    """11/06 사용자 요청(청주 서식): 새로 기입하는 글은 늘 기본 글꼴 모양 — 서식에 굵게 적힌 입찰건명도 굵게 빼고,
    표 칸 안 '신청인 업체명' / '대표자      ㉿ (법인인감)'(도장 글자, 쌍점 없음) 서명 묶음에 회사명·대표자."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties itemCnt="2"><hh:charPr id="0" height="1300" textColor="#000000"></hh:charPr>'
              '<hh:charPr id="9" height="1300" textColor="#000000"><hh:bold/></hh:charPr></hh:charProperties></hh:head>')
    body = ('<hp:p><hp:run charPrIDRef="0"><hp:t>입찰보증금 지급각서</hp:t></hp:run></hp:p>'
            '<hp:p><hp:run charPrIDRef="0"><hp:t>○ 입 찰 건 명 : </hp:t></hp:run><hp:run charPrIDRef="9"><hp:t>가상 전시관 조성</hp:t></hp:run></hp:p>'
            '<hp:p><hp:run><hp:tbl><hp:tr><hp:tc><hp:subList>'
            '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>위와 같이 신청합니다.</hp:t></hp:run></hp:p>'
            '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>          신청인 업체명</hp:t></hp:run></hp:p>'
            '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>             대표자                  \U000F0099 (법인인감)</hp:t></hp:run></hp:p>'
            '</hp:subList><hp:cellAddr colAddr="0" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc></hp:tr></hp:tbl></hp:run></hp:p>')
    src = _mini_hwpx(tmp_path / "t.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "to.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}), title="가상 전시관 조성")
    zo = zipfile.ZipFile(tmp_path / "to.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    cid = re.search(r'<hp:run charPrIDRef="(\d+)"><hp:t>가상 전시관 조성</hp:t>', out).group(1)
    assert cid != "9" and "bold" not in re.search(rf'<hh:charPr id="{cid}".*?</hh:charPr>', head, re.S).group(0)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", out))
    assert "신청인 업체명 (주)가상" in text and "대표자 홍길동" in text


def test_lead_and_joint_member_blocks(tmp_path: Path):
    """11/06 제보(청주 서식): '○ 대 표 사      업 체 명 :'(묶음 머리가 앞에 붙은 줄) 업체명이 빔, '○ 공동참여자' 묶음엔 지일 주소·대표자가
    들어감 — 머리는 떼고 이름표로 채우고, 공동참여자 묶음은 비움."""
    from quantdocs.fill import fill_hwpx

    def p(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = (p("2026년    월    일") + p("○ 대  표  사                       업 체 명 :") + p("                                    주    소 : ")
            + p("                                    대 표 자 :                      (인)") + p("")
            + p("○ 공동참여자                       업 체 명 :") + p("                                    주    소 : ")
            + p("                                    대 표 자 :                      (인)") + p("") + p("청주시장  귀하")
            + p("업 체 명 :") + p("대 표 자 :          (인)"))
    src = _mini_hwpx(tmp_path / "j.hwpx", body)
    fill_hwpx(src, tmp_path / "jo.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선"}))
    out = zipfile.ZipFile(tmp_path / "jo.hwpx").read("Contents/section0.xml").decode().replace("", "").replace("", "")
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", out))
    lead, rest = text.split("○ 공동참여자")
    joint, tail = rest.split("청주시장")
    assert "업 체 명 : (주)가상" in lead and "주 소 : 강원 정선" in lead and "대 표 자 : 홍길동" in lead
    assert "(주)가상" not in joint and "홍길동" not in joint and "강원" not in joint
    assert "업 체 명 : (주)가상" in tail and "홍길동" in tail  # 묶음이 끝난 뒤 서명 줄은 그대로 채움


def test_joint_proposer_blocks_left_blank(tmp_path: Path):
    """11/20 제보(식약처 청렴계약 이행서약서 둘째 쪽): '○ 공동제안 대표자' 아래만 지일, '○ 공동제안자' 세 묶음은 다른 회사 칸이라 비움."""
    from quantdocs.fill import fill_hwpx

    def p(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    block = p("   업 체 명:") + p("   소 재 지:") + p("   대 표 자:           (인)") + p("")
    body = p("2026년    월    일") + p("○ 공동제안 대표자") + block + (p("○ 공동제안자") + block) * 3 + p("식품의약품안전처장 귀하")
    src = _mini_hwpx(tmp_path / "jp.hwpx", body)
    fill_hwpx(src, tmp_path / "jpo.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선"}))
    out = zipfile.ZipFile(tmp_path / "jpo.hwpx").read("Contents/section0.xml").decode()
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", out))
    lead, rest = text.split("○ 공동제안자", 1)
    assert "(주)가상" in lead and "홍길동" in lead and "강원 정선" in lead
    assert "(주)가상" not in rest and "홍길동" not in rest and "강원" not in rest


def test_unfilled_slots_finds_blank_company_labels():
    """11/06 사용자 결정: 채운 뒤에도 회사 정보 이름표가 빈 자리를 찾아 '확인 필요' 알림·검사 묶음에 씀 —
    다른 쪽이 적는 칸(대리인 묶음·공동참여자 묶음·발행자 줄)은 세지 않음."""
    from quantdocs.fill import unfilled_slots

    def c(col, row, text, rs=1):
        return (f'<hp:tc><hp:subList><hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="{rs}"/></hp:tc>')

    def p(t):
        return f"<hp:p><hp:run><hp:t>{t}</hp:t></hp:run></hp:p>"
    xml = ("<hs:sec><hp:p><hp:run><hp:tbl>"
           f"<hp:tr>{c(0, 0, '상호 또는 법인명칭')}{c(1, 0, '')}</hp:tr>"
           f"<hp:tr>{c(0, 1, '대 리 인', 2)}{c(1, 1, '성 명')}{c(2, 1, '')}</hp:tr>"
           f"<hp:tr>{c(1, 2, '연 락 처')}{c(2, 2, '')}</hp:tr>"
           f"<hp:tr>{c(0, 3, '주 소')}{c(1, 3, '강원 정선')}</hp:tr></hp:tbl></hp:run></hp:p>"
           + p("○ 공 고 번 호 :   ") + p("○ 공동참여자          업 체 명 :") + p("      대 표 자 :        (인)") + p("청주시장 귀하")
           + p("대 표 자 :          (인)") + "</hs:sec>")
    got = unfilled_slots(xml)
    assert got == ["표: 상호또는법인명칭", "문단: 공고번호", "문단: 대표자"]
    assert unfilled_slots(xml, sign_only=True) == ["문단: 공고번호", "문단: 대표자"]


def test_signature_shapes_from_past_rfps(tmp_path: Path):
    """11/06 과거 제안요청서 검사에서 나온 빈칸 모양: ① '업체명 :      대표자 :      (인)' 한 줄 두 이름표 ② '서 약 자   업 체 명 :'·
    '제출자  상 호 :'(역할 이름이 앞에 붙은 줄) ③ '공동수급체 대표  상 호 :'는 채우고 '공동수급체 구성원  상 호 :' 아래는 비움
    ④ 직접 기입 서식(재직증명서)도 표 칸 안 회사 서명 묶음은 채움."""
    from quantdocs.fill import fill_hwpx

    def p(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = (p("2026년  월  일") + p("업체명 :            대표자 :            (인)") + p("") + p("귀하")
            + p("서 약 자        업   체   명 :") + p("                 대  표  자 :          (인)") + p("") + p("귀하")
            + p("공동수급체 대  표   상  호 :") + p("대표자:          (서명 또는 인)")
            + p("공동수급체 구성원   상  호 :") + p("대표자:          (서명 또는 인)"))
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선"})
    fill_hwpx(src, tmp_path / "so.hwpx", v)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", zipfile.ZipFile(tmp_path / "so.hwpx").read("Contents/section0.xml").decode()
                                     .replace("", "").replace("", "")))
    assert "업체명 : (주)가상 대표자 : 홍길동" in text
    assert "서 약 자 업 체 명 : (주)가상" in text
    lead, member = text.split("공동수급체 구성원")
    assert "상 호 : (주)가상" in lead and "홍길동" in lead.split("공동수급체 대 표")[1]
    assert "(주)가상" not in member and "홍길동" not in member
    # ④ 재직증명서: 사람 칸(표)은 그대로, 같은 표 안 회사 서명 묶음 칸은 채움
    cert = ("<hp:p><hp:run><hp:tbl><hp:tr>" + _c(0, 0, "성 명") + _c(1, 0, "") + "</hp:tr><hp:tr>"
            '<hp:tc><hp:subList>' + p("위와 같이 재직 중임을 증명합니다.") + p("업 체 명 :") + p("주    소 :") + p("대 표 자 :            (인)")
            + '</hp:subList><hp:cellAddr colAddr="0" rowAddr="1"/><hp:cellSpan colSpan="2" rowSpan="1"/></hp:tc></hp:tr></hp:tbl></hp:run></hp:p>')
    src2 = _mini_hwpx(tmp_path / "c.hwpx", cert)
    fill_hwpx(src2, tmp_path / "co.hwpx", v, sign_only=True)
    t2 = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", zipfile.ZipFile(tmp_path / "co.hwpx").read("Contents/section0.xml").decode()
                                   .replace("", "").replace("", "")))
    assert "업 체 명 : (주)가상" in t2 and "주 소 : 강원 정선" in t2 and "대 표 자 : 홍길동" in t2
    assert t2.startswith(" 성 명 위와") or "성 명 위와" in t2  # 사람 칸은 비운 채


def test_fill_face_unified_and_big_label_size(tmp_path: Path):
    """11/10 사용자 요청(필암 5쪽): ① 채운 글 글꼴을 통합서식 첫 서식의 채운 글 글꼴로 통일(face) ② 이름표가 11pt보다 크면
    값도 이름표 크기('나'안 — 굵게는 뺌), 11pt보다 작으면 11pt."""
    from quantdocs.fill import fill_hwpx

    fonts = ('<hh:fontfaces><hh:fontface lang="HANGUL" fontCnt="2"><hh:font id="0" face="휴먼명조" type="TTF"/>'
             '<hh:font id="1" face="HY견명조" type="TTF"/></hh:fontface>'
             '<hh:fontface lang="LATIN" fontCnt="2"><hh:font id="0" face="휴먼명조" type="TTF"/><hh:font id="1" face="HY견명조" type="TTF"/>'
             '</hh:fontface></hh:fontfaces>')
    header = ('<hh:head>' + fonts + '<hh:charProperties itemCnt="2">'
              '<hh:charPr id="0" height="1000" textColor="#000000"><hh:fontRef hangul="0" latin="0"/></hh:charPr>'
              '<hh:charPr id="5" height="1500" textColor="#000000"><hh:fontRef hangul="1" latin="1"/><hh:bold/></hh:charPr>'
              '</hh:charProperties></hh:head>')
    body = ('<hp:p><hp:run charPrIDRef="0"><hp:t>보안서약서</hp:t></hp:run></hp:p>'
            '<hp:p><hp:run charPrIDRef="0"><hp:t>업 체 명 :</hp:t></hp:run></hp:p>'
            '<hp:p><hp:run charPrIDRef="5"><hp:t>서 약 자 :              </hp:t></hp:run></hp:p>')
    src = _mini_hwpx(tmp_path / "t.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})

    def char_of(path, value):
        zo = zipfile.ZipFile(path)
        out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
        cid = re.search(rf'<hp:run charPrIDRef="(\d+)"><hp:t>{re.escape(value)}</hp:t>', out).group(1)
        return re.search(rf'<hh:charPr id="{cid}".*?</hh:charPr>', head, re.S).group(0)

    rep = fill_hwpx(src, tmp_path / "a.hwpx", v)               # 글꼴을 정하지 않으면 그 줄 글꼴 그대로
    big = char_of(tmp_path / "a.hwpx", "홍길동")
    assert 'height="1500"' in big and "bold" not in big and 'hangul="0"' in big   # 이름표 15pt → 값 15pt, 굵게 뺌, 글꼴은 늘 휴먼명조(11/11)
    assert 'height="1100"' in char_of(tmp_path / "a.hwpx", "(주)가상")          # 10pt 이름표 → 11pt
    assert rep.face == "휴먼명조"                                                  # 첫 값의 글꼴
    fill_hwpx(src, tmp_path / "b.hwpx", v, face="휴먼명조")    # 통합서식 첫 서식 글꼴로
    big = char_of(tmp_path / "b.hwpx", "홍길동")
    assert 'hangul="0"' in big and 'latin="0"' in big and 'height="1500"' in big


def test_multi_label_lines_and_sign_only_company(tmp_path: Path):
    """11/10 과거 제안요청서 검사 남은 3건: ① 한 줄 여러 이름표 '주    소 :      전화번호 :'(첫 묶음만 — 아래 같은 줄은 구성원 칸)
    ② '대표업체명:      대표자:      (인)' ③ 직접 기입 서식(재직증명서) 서명 묶음의 '회사명 :'."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = (p("청 렴 서 약 서") + p("   회 사 명 :") + p("   주    소 :                                  전화번호 :")
            + p("   대 표 자 :               (인)") + p("   주    소 :                                  전화번호 :")
            + p("대표업체명:                 대표자:              (인)"))
    src = _mini_hwpx(tmp_path / "t.hwpx", body)
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "정선군 가상로 1", "전화번호": "033-000-0000"})
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    text = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    lines = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", m)).strip() for m in re.findall(r"<hp:p\b.*?</hp:p>", text, re.S)]
    assert lines[2] == "주 소 : 정선군 가상로 1 전화번호 : 033-000-0000"
    assert lines[4] == "주 소 : 전화번호 :"                         # 같은 줄이 또 나오면(아래 묶음) 비움
    assert lines[5] == "대표업체명: (주)가상 대표자: 홍길동 (인)"

    body2 = (p("재 직 증 명 서") + '<hp:p><hp:run><hp:tbl><hp:tr><hp:tc><hp:subList>'
             + p("위 사실을 증명합니다.") + p("     회사명 :") + p("     주  소 :") + p("     대표자 :          (인)")
             + '</hp:subList><hp:cellAddr colAddr="0" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc></hp:tr></hp:tbl></hp:run></hp:p>')
    src2 = _mini_hwpx(tmp_path / "t2.hwpx", body2)
    fill_hwpx(src2, tmp_path / "o2.hwpx", v, sign_only=True)
    text2 = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", zipfile.ZipFile(tmp_path / "o2.hwpx").read("Contents/section0.xml").decode()))
    assert "회사명 : (주)가상" in text2 and "대표자 : 홍길동" in text2


def test_birth_and_proposal_notice_label():
    """11/10 경남교육청 입찰참가신청서: '입찰(제안)공고번호' 칸, 대표자 줄 '생년월일' 칸(대표자 주민번호 앞 6자리)."""
    from quantdocs.fill import _birth, _label_key
    assert _label_key("입찰(제안)공고번호") == "_notice_no" and _label_key("입찰공고번호") == "_notice_no"
    assert _birth("800101-1******") == "1980. 01. 01." and _birth("050302-3******") == "2005. 03. 02."
    assert _birth("") == "" and _birth("801301-1******") == ""


def test_applicant_signature_line(tmp_path: Path):
    """11/10 경남교육청 입찰참가신청서 끝 '신 청 인 :          (인)' — 대표자 이름. (인) 없는 '신청인 :'은 그대로."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "t.hwpx", p("입찰참가신청서") + p("2026 .   .   .") + p("   신 청 인 :                      (인)") + p("   신청인 :"))
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    text = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    lines = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", m)).strip() for m in re.findall(r"<hp:p\b.*?</hp:p>", text, re.S)]
    assert lines[2] == "신 청 인 : 홍길동 (인)" and lines[3] == "신청인 :"


def test_applicant_signature_line_keeps_width(tmp_path: Path):
    """11/11 '신 청 인 : 이윤봉' 뒤 (인)이 다음 줄로 — 이름을 넣어도 줄 너비(빈칸 단위)가 원래보다 늘지 않게.
    (11/16 사용자 지적: 기본 서식의 ':' 위치는 절대 옮기지 말 것) 빈칸이 모자라면 앞 들여쓰기 대신 '(인)' 뒤 줄 끝 빈칸만 줄임 —
    줄 끝 빈칸도 없으면 줄이 조금 길어져도 ':' 자리는 그대로."""
    from html import unescape

    from quantdocs.fill import _span, fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    roomy = "        신 청 인 :              (인)"
    tight = "                    신 청 인 :     (인)        "
    bare = "                    신 청 인 :     (인)"
    src = _mini_hwpx(tmp_path / "t.hwpx", p("입찰참가신청서") + p(roomy) + p(tight) + p(bare))
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "이윤봉"}))
    text = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    lines = [unescape(re.sub(r"<[^>]+>", "", m)) for m in re.findall(r"<hp:p\b.*?</hp:p>", text, re.S)]
    for before, after in ((roomy, lines[1]), (tight, lines[2]), (bare, lines[3])):
        assert re.sub(r"\s+", " ", after).strip() == "신 청 인 : 이윤봉 (인)"
        assert after.index(":") == before.index(":"), (before, after)  # ':' 자리 그대로
        if before is not bare:
            assert _span(after) <= _span(before), (before, after)


def test_pledge_line_with_preset_ceo_word(tmp_path: Path):
    """11/11 '서 약 자 : 업체 대표          (인)' — 대표 성명이 비었음. '업체 대표' 뒤에 이름, 줄 너비는 그대로."""
    from html import unescape

    from quantdocs.fill import _span, fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    line = "     서 약 자 : 업체 대표                    (인)"
    src = _mini_hwpx(tmp_path / "t.hwpx", p("청렴계약 이행서약서") + p("2026년      월      일") + p(line))
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "이윤봉"}))
    text = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    lines = [unescape(re.sub(r"<[^>]+>", "", m)) for m in re.findall(r"<hp:p\b.*?</hp:p>", text, re.S)]
    assert re.sub(r"\s+", " ", lines[2]).strip() == "서 약 자 : 업체 대표 이윤봉 (인)"
    assert _span(lines[2]) <= _span(line)


def test_slash_signature_and_bid_rep_group():
    """11/10 경남교육청: 서약서 '업체명      / 대표자 :      (인)', 위임장 묶음 머리 '입찰 대표자', 'E-Mail' 이름표."""
    from quantdocs.fill import _label_key, _row_group, Cell
    assert _label_key("E-Mail") == "이메일"
    head = Cell(start=0, end=0, row=0, col=0, colspan=1, text="입찰 대표자", rowspan=3)
    name = Cell(start=0, end=0, row=1, col=1, colspan=1, text="성  명")
    assert _row_group([head, name], name) == "대표자"


def test_credit_labels_and_applicant_group():
    """11/10 경남교육청: 신용평가등급 확인서 칸 이름표, 실적증명서 '신청인' 묶음(직접 기입 서식이어도 채움)."""
    from quantdocs.fill import _label_key, _row_group, _value, Cell
    assert _label_key("등급평가일") == "신용평가 평가일" and _label_key("등급 유효기간") == "신용평가 유효기간"
    assert _label_key("기업신용 평가등급") == "신용평가등급"
    v = vault.Vault({}, info={"신용평가 평가일": "2026-06-16"})
    assert _value("신용평가 평가일", v) == "2026. 06. 16."
    head = Cell(start=0, end=0, row=0, col=0, colspan=1, text="신 청 인", rowspan=4)
    lab = Cell(start=0, end=0, row=1, col=1, colspan=1, text="대 표 자")
    assert _row_group([head, lab], lab) == "신청인"


def test_table_value_follows_label_font(tmp_path: Path):
    """11/10 사용자 요청: 표 칸 값은 옆 이름표 칸과 같은 글꼴·크기(이름표가 11pt보다 크면 그 크기) — 빈 칸의 기본 글꼴(굴림)을 따르지 않음."""
    from quantdocs.fill import fill_hwpx

    fonts = ('<hh:fontfaces><hh:fontface lang="HANGUL" fontCnt="2"><hh:font id="0" face="굴림" type="TTF"/><hh:font id="1" face="휴먼명조" type="TTF"/></hh:fontface>'
             '<hh:fontface lang="LATIN" fontCnt="2"><hh:font id="0" face="굴림" type="TTF"/><hh:font id="1" face="휴먼명조" type="TTF"/></hh:fontface></hh:fontfaces>')
    header = ('<hh:head>' + fonts + '<hh:charProperties itemCnt="2">'
              '<hh:charPr id="0" height="1000" textColor="#000000"><hh:fontRef hangul="0" latin="0"/></hh:charPr>'
              '<hh:charPr id="3" height="1200" textColor="#000000"><hh:fontRef hangul="1" latin="1"/></hh:charPr></hh:charProperties></hh:head>')
    cell = lambda c, t, cid: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="{cid}"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                              f'<hp:cellAddr colAddr="{c}" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    body = '<hp:p><hp:run><hp:tbl><hp:tr>' + cell(0, "상호", "3") + cell(1, "", "0") + '</hp:tr></hp:tbl></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "t.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}))
    zo = zipfile.ZipFile(tmp_path / "o.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    cid = re.search(r'<hp:run charPrIDRef="(\d+)"><hp:t>\(주\)가상</hp:t>', out).group(1)
    block = re.search(rf'<hh:charPr id="{cid}".*?</hh:charPr>', head, re.S).group(0)
    assert 'hangul="1"' in block and 'height="1200"' in block


def test_track_rows_share_header_font(tmp_path: Path):
    """11/11 사용자 제보: 실적 표 사업명 글꼴이 줄마다 다름 — 연번 '1'이 미리 적힌 줄은 연번 칸 글꼴, 빈 줄은 다른 글꼴.
    모든 줄이 열 머리('사업명') 글꼴을 따라야 함."""
    from quantdocs.fill import fill_hwpx

    fonts = ('<hh:fontfaces><hh:fontface lang="HANGUL" fontCnt="3"><hh:font id="0" face="굴림" type="TTF"/><hh:font id="1" face="휴먼명조" type="TTF"/>'
             '<hh:font id="2" face="돋움" type="TTF"/></hh:fontface>'
             '<hh:fontface lang="LATIN" fontCnt="3"><hh:font id="0" face="굴림" type="TTF"/><hh:font id="1" face="휴먼명조" type="TTF"/>'
             '<hh:font id="2" face="돋움" type="TTF"/></hh:fontface></hh:fontfaces>')
    header = ('<hh:head>' + fonts + '<hh:charProperties itemCnt="3">'
              '<hh:charPr id="0" height="1000" textColor="#000000"><hh:fontRef hangul="0" latin="0"/></hh:charPr>'
              '<hh:charPr id="3" height="1000" textColor="#000000"><hh:fontRef hangul="1" latin="1"/></hh:charPr>'
              '<hh:charPr id="4" height="1000" textColor="#000000"><hh:fontRef hangul="2" latin="2"/></hh:charPr></hh:charProperties></hh:head>')
    cell = lambda c, r, t, cid: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="{cid}"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                 f'<hp:cellAddr colAddr="{c}" rowAddr="{r}"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    rows = [[cell(0, 0, "연번", "3"), cell(1, 0, "1. 사업명", "3"), cell(2, 0, "계약금액", "3")]]
    for r in range(1, 4):
        rows.append([cell(0, r, "1" if r == 1 else "", "4"), cell(1, r, "", "0"), cell(2, r, "", "0")])
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(x) + "</hp:tr>" for x in rows) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "t.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    import datetime as _dt
    tracks = [{"사업명": f"가상 전시관 {i}", "준공일": _dt.date(2025, 1, i), "계약금액(원)": 100_000_000} for i in range(1, 4)]
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), tracks=tracks)
    zo = zipfile.ZipFile(tmp_path / "o.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    faces = set()
    for i in range(1, 4):
        cid = re.search(rf'<hp:run charPrIDRef="(\d+)"><hp:t>가상 전시관 {i}</hp:t>', out).group(1)
        block = re.search(rf'<hh:charPr id="{cid}".*?</hh:charPr>', head, re.S).group(0)
        faces.add(re.search(r'hangul="(\d+)"', block).group(1))
    assert faces == {"1"}, faces


def test_filled_value_always_plain_humanmyeongjo(tmp_path: Path):
    """11/11 사용자 결정: 값을 기입할 때는 일반 명조체(휴먼명조, 보통 굵기)로 고정 — 이름표가 굵은 굴림이어도.
    문서 글꼴 목록에 휴먼명조가 없으면 언어마다 끝 번호로 더함(두 번 더하지 않음)."""
    from quantdocs.fill import ensure_font, fill_hwpx

    fonts = ('<hh:fontfaces><hh:fontface lang="HANGUL" fontCnt="1"><hh:font id="0" face="굴림" type="TTF"/></hh:fontface>'
             '<hh:fontface lang="LATIN" fontCnt="1"><hh:font id="0" face="굴림" type="TTF"/></hh:fontface></hh:fontfaces>')
    header = ('<hh:head>' + fonts + '<hh:charProperties itemCnt="2">'
              '<hh:charPr id="0" height="1000" textColor="#000000"><hh:fontRef hangul="0" latin="0"/></hh:charPr>'
              '<hh:charPr id="3" height="1000" textColor="#000000"><hh:fontRef hangul="0" latin="0"/><hh:bold/></hh:charPr></hh:charProperties></hh:head>')
    assert ensure_font(ensure_font(header)) == ensure_font(header) and ensure_font(header).count('face="휴먼명조"') == 2
    cell = lambda c, t, cid: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="{cid}"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                              f'<hp:cellAddr colAddr="{c}" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    body = '<hp:p><hp:run><hp:tbl><hp:tr>' + cell(0, "상호", "3") + cell(1, "", "3") + '</hp:tr></hp:tbl></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "t.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}))
    zo = zipfile.ZipFile(tmp_path / "o.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    assert '<hh:font id="1" face="휴먼명조"' in head and 'fontCnt="2"' in head
    cid = re.search(r'<hp:run charPrIDRef="(\d+)"><hp:t>\(주\)가상</hp:t>', out).group(1)
    block = re.search(rf'<hh:charPr id="{cid}".*?</hh:charPr>', head, re.S).group(0)
    assert 'hangul="1"' in block and 'latin="1"' in block and "bold" not in block


def test_history_cell_left_aligned_with_hanging_indent(tmp_path: Path):
    """11/11 사용자 요청: 연혁 칸이 양식 문단(가운데 정렬)을 따라 날짜가 들쭉날쭉 — 왼쪽 정렬, 둘째 줄은 날짜 뒤 내용 시작에 맞춰 내어쓰기.
    이름표 문단('2. 주요 연혁')의 모양은 그대로."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:fontfaces><hh:fontface lang="HANGUL" fontCnt="1"><hh:font id="0" face="휴먼명조" type="TTF"/></hh:fontface></hh:fontfaces>'
              '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1100" textColor="#000000"><hh:fontRef hangul="0"/></hh:charPr></hh:charProperties>'
              '<hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="CENTER" vertical="BASELINE"/>'
              '<hh:margin><hh:intent value="0" unit="HWPUNIT"/><hh:left value="0" unit="HWPUNIT"/><hh:right value="0" unit="HWPUNIT"/>'
              '<hh:prev value="0" unit="HWPUNIT"/><hh:next value="0" unit="HWPUNIT"/></hh:margin></hh:paraPr></hh:paraProperties></hh:head>')
    cell = lambda c, r, t: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                            f'<hp:cellAddr colAddr="{c}" rowAddr="{r}"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    body = "<hp:p><hp:run><hp:tbl><hp:tr>" + cell(0, 0, "2. 주요 연혁(요약)") + "</hp:tr><hp:tr>" + cell(0, 1, "") + "</hp:tr></hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "t.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"회사명": "(주)가상"}, history=[{"연월일": "2009.09", "내용": "(주)가상 법인설립"},
                                                            {"연월일": "2020.06", "내용": "아주 긴 정부 과제 선정"}])
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    zo = zipfile.ZipFile(tmp_path / "o.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    pid = re.search(r'<hp:p paraPrIDRef="(\d+)"><hp:run charPrIDRef="\d+"><hp:t>2009\.09  ', out).group(1)
    assert re.search(r'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>2\. 주요 연혁', out)  # 이름표 문단은 그대로
    block = re.search(rf'<hh:paraPr id="{pid}".*?</hh:paraPr>', head, re.S).group(0)
    assert pid != "0" and 'horizontal="LEFT"' in block
    intent = int(re.search(r'<hh:intent value="(-?\d+)"', block).group(1))
    left = int(re.search(r'<hh:left value="(-?\d+)"', block).group(1))
    assert intent < 0 and left == 0  # 한글 내어쓰기(음수 intent) — 첫 줄은 그대로, 둘째 줄부터 날짜 너비만큼 들어감(11/05 '주 소 :'와 같은 방식)


def test_staff_each_points_layouts(tmp_path: Path):
    """11/11 사용자 제보: '특급기술자 | 각 0.5점'(칸 아래), 서식 '특급기술자 | 각0.5점 … 상한 점수 | 3점'을 못 읽어 기술인력 칸이 안 보였음.
    ① 본문 요약표 안 기준 ② '가. 사업수행능력 평가' 다음 같은 차례 '나. 기술능력 평가' ③ 자기평가표 서식 줄."""
    from quantdocs.fill import _cells
    from quantdocs.selfscore import read_criteria, read_form

    def c(col, row, t, cs=1, rs=1):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{cs}" rowSpan="{rs}"/></hp:tc>')

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    staff = _tbl([[c(0, 0, "항목평가"), c(1, 0, "배점"), c(2, 0, "평가방법", 4)],
                  [c(0, 1, "전문인력", 1, 3), c(1, 1, "3.0", 1, 3), c(2, 1, "특급기술자"), c(3, 1, "고급기술자"), c(4, 1, "중급기술자"), c(5, 1, "초급기술자")],
                  [c(2, 2, "각 0.5점"), c(3, 2, "각 0.4점"), c(4, 2, "각 0.3점"), c(5, 2, "각 0.2점")],
                  [c(2, 3, "* 평점 = 인원×기술자별 점수 * 최고 배점 3점을 초과할 수 없음", 4)]])
    want = {"특급": 0.5, "고급": 0.4, "중급": 0.3, "초급": 0.2}
    for i, lead in enumerate((para("1. 정량적 평가 : 20점") + para("나. 기술능력 평가"),
                              para("가. 사업수행능력 평가") + para("나. 기술능력 평가"))):
        doc = _mini_hwpx(tmp_path / f"r{i}.hwpx", lead + staff)
        crit = [x for x in read_criteria([doc]) if x.kind == "staff"]
        assert crit and crit[0].per_grade == want and crit[0].points == 3.0, (i, crit)
    form = _tbl([[c(0, 0, "평가항목"), c(1, 0, "평가요소"), c(2, 0, "배점"), c(3, 0, "자기평점"), c(4, 0, "비고")],
                 [c(0, 1, "기술능력", 1, 5), c(1, 1, "특급기술자"), c(2, 1, "각0.5점"), c(3, 1, ""), c(4, 1, "")],
                 [c(1, 2, "고급기술자"), c(2, 2, "각0.4점"), c(3, 2, ""), c(4, 2, "")],
                 [c(1, 3, "중급기술자"), c(2, 3, "각0.3점"), c(3, 3, ""), c(4, 3, "")],
                 [c(1, 4, "초급기술자"), c(2, 4, "각0.2점"), c(3, 4, ""), c(4, 4, "")],
                 [c(1, 5, "상 한 점 수"), c(2, 5, "3점"), c(3, 5, ""), c(4, 5, "")]])
    xml = f"<hs:sec>{form}</hs:sec>"
    rows = read_form(_cells(xml, (0, len(xml))))
    row = next(r for r in rows if r.label == "기술능력")
    assert row.points == 3.0 and row.crit is not None and row.crit.kind == "staff" and row.crit.per_grade == want


def test_selfscore_nopoints_layout_pieces():
    """11/10 경남교육청 자체평가표: '3건 ~ 2건' 구간, '배점(점)' 머리."""
    from quantdocs.selfscore import parse_range
    assert parse_range("3건 ~ 2건") == (2.0, 4.0, "건") and parse_range("0건") == (0.0, 1.0, "건")


def test_spaced_rep_label_not_party_head(tmp_path: Path):
    """11/11 사용인감계 '대    표    자 :' — 글자를 띄운 '대 표'를 묶음 머리로 떼어 '자 :'만 남아 비었음(표 칸 안·표 밖 서명 줄 둘 다)."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    cell = ('<hp:tc><hp:subList>' + p("주          소 :") + p("상호또는법인명 :") + p("대    표    자 :")
            + '</hp:subList><hp:cellAddr colAddr="1" rowAddr="1"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    tbl = "<hp:p><hp:run><hp:tbl><hp:tr>" + _c(0, 0, "사 용 인 감") + cell + "</hp:tr></hp:tbl></hp:run></hp:p>"
    body = (p("사 용 인 감 계") + tbl + p("2026년      월      일") + p("            주          소 : ")
            + p("            상호또는법인명 : ") + p("            대    표    자 :                     (인)"))
    fill_hwpx(_mini_hwpx(tmp_path / "t.hwpx", body), tmp_path / "o.hwpx",
              vault.Vault({}, info={"회사명": "(주)가상", "대표자": "이윤봉", "주소": "강원 정선"}))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert text.count("이윤봉") == 2 and re.search(r"이윤봉 +\(인\)", text)


def test_seal_on_next_line_stays(tmp_path: Path):
    """청렴계약 이행서약서 — '서  약  자 :' 아래 문단이 '(인)'뿐(원본 서식). 이름은 서약자 줄에, '(인)'은 원래 아래 줄 그대로
    (11/27 사용자 '원래 자리로' — 11/11 '이름 줄로 올림'을 대체)."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = p("청렴계약 이행서약서") + p("2026.    .    .") + p("                서  약  자 : ") + p(" " * 54 + "(인)") + p("본문 끝")
    fill_hwpx(_mini_hwpx(tmp_path / "t.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "이윤봉"}))
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    paras = [re.sub(r"<[^>]+>", "", m) for m in re.findall(r"<hp:p\b[^>]*>(.*?)</hp:p>", xml, re.S)]
    i = next(k for k, t in enumerate(paras) if "서  약  자" in t)
    assert "이윤봉" in paras[i] and "(인)" not in paras[i], paras
    assert paras[i + 1] == " " * 54 + "(인)" and paras[i + 2] == "본문 끝", paras


def test_office_address_with_paren_label(tmp_path: Path):
    """11/11 필암 서식 17 실적증명서 — 두 줄 이름표 '영 업 소 재 지 / ( 주    소 )' 옆 칸이 비었음(괄호까지 붙여 9자라 이름표로 못 봄)."""
    from quantdocs.fill import _cells, _spans, fill_hwpx

    two = ('<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>영 업 소 재 지</hp:t></hp:run></hp:p>'
           '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>(  주          소  )</hp:t></hp:run></hp:p></hp:subList>'
           '<hp:cellAddr colAddr="0" rowAddr="1"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    body = _tbl([[_c(0, 0, "업 체 명 ( 상 호 )"), _c(1, 0, "")], [two, _c(1, 1, "")]])
    fill_hwpx(_mini_hwpx(tmp_path / "t.hwpx", body), tmp_path / "o.hwpx",
              vault.Vault({}, info={"회사명": "(주)가상", "주소": "가상시 가상로 1"}))
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {(c.row, c.col): c.text for c in _cells(xml, _spans(xml, "tbl")[0])}
    assert got[(0, 1)] == "(주)가상" and got[(1, 1)] == "가상시 가상로 1"


def test_tel_with_email_label(tmp_path: Path):
    """11/11 '접수자전화(전자우편)' 칸에 전화만 들어갔음 — 전화 + (이메일), 이메일이 없으면 전화만."""
    from quantdocs.fill import _cells, _spans, _label_key, fill_hwpx

    assert _label_key("접수자전화(전자우편)") == "_tel_mail" and _label_key("전화(E-mail)") == "_tel_mail"
    assert _label_key("전자우편") == "이메일" and _label_key("전화번호") == "전화번호"
    body = _tbl([[_c(0, 0, "접수자전화"), _c(1, 0, "")], [_c(0, 1, "(전자우편)"), _c(1, 1, "")],
                 [_c(0, 2, "접수자전화(전자우편)"), _c(1, 2, "")]])
    for info, want in (({"전화번호": "033-111-2222", "이메일": "a@b.kr"}, "033-111-2222 (a@b.kr)"),
                       ({"전화번호": "033-111-2222"}, "033-111-2222")):
        fill_hwpx(_mini_hwpx(tmp_path / "t.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info=info))
        xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        got = {(c.row, c.col): c.text for c in _cells(xml, _spans(xml, "tbl")[0])}
        assert got[(2, 1)] == want


def test_spaced_phone_label_beside_fax_outside_table():
    """11/12 필암 서약서 끝 '전    화:            (팩스: 031-… )' — 글자를 띄운 '전    화'를 몰라 팩스만 채우고 전화가 비었음."""
    from quantdocs import fill as fill_mod
    from quantdocs.fill import _fill_inline

    vals = {"전화번호": "033-000-0000", "팩스번호": "033-000-0001"}
    orig = fill_mod._value
    fill_mod._value = lambda key, vault: vals.get(key, "")
    try:
        seg = "<hp:p><hp:run><hp:t>          전    화:            (팩스:            )</hp:t></hp:run></hp:p>"
        new, done = _fill_inline(seg, None, loose=True)
    finally:
        fill_mod._value = orig
    text = re.sub(r"<[^>]+>|[\ue000-\uf8ff]", "", new)
    assert "전    화: 033-000-0000" in re.sub(r"[^\S ]", "", text) and "033-000-0001" in text and len(done) == 2


def test_spaced_labels_in_table_cells_no_double(tmp_path: Path):
    """11/12 사용자 요청 '요청서 낱말은 띄어쓰기 빼고 읽기' — 칸 안 '전 화 :      팩 스 :' 빈자리도 채움.
    '전 화 :' 이름표 칸 옆 값 칸이 있는 표는 값 칸에만(이름표 칸에 한 번 더 넣지 않음)."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표전화": "033-111-2222", "FAX": "033-111-3333"})
    body = _tbl([[_c(0, 0, "연 락 처"), _c(1, 0, "전 화 :         팩 스 :         ")],
                 [_c(0, 1, "전    화 :"), _c(1, 1, "")]])
    fill_hwpx(_mini_hwpx(tmp_path / "t.hwpx", body), tmp_path / "to.hwpx", v)
    xml = zipfile.ZipFile(tmp_path / "to.hwpx").read("Contents/section0.xml").decode()
    assert xml.count("033-111-2222") == 2 and xml.count("033-111-3333") == 1


def test_staff_composition_label_is_total_employees(tmp_path: Path):
    """11/12 필암 일반현황 '인력구성현황 | 총 명' = 회사 전체 직원 수(사용자 확인). '참여인력현황'은 사업 투입 인력이라 비움."""
    from quantdocs.fill import _label_key, fill_hwpx

    assert _label_key("인 력 구 성 현 황") == "종업원 수" and _label_key("인력현황") == "종업원 수"
    assert _label_key("참여인력현황") != "종업원 수" and _label_key("투입인력현황") != "종업원 수"
    v = vault.Vault({}, info={"회사명": "(주)가상", "종업원 수": "18"})
    body = _tbl([[_c(0, 0, "인 력 구 성 현 황"), _c(1, 0, "총    명")], [_c(0, 1, "참여인력현황"), _c(1, 1, "")]])
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "so.hwpx", v)
    xml = zipfile.ZipFile(tmp_path / "so.hwpx").read("Contents/section0.xml").decode()
    assert xml.count("18명") == 1


def test_track_period_and_amount_columns_widen(tmp_path: Path):
    """11/12 필암 실적 표 — 사업기간 '2023.06.' / '23~'처럼 좁은 칸에서 잘림 → 기간·금액 열을 넓히고 가장 넓은 열(사업명)을 좁힘.
    표 전체 너비는 그대로, 두 열을 다 덮는 머리 칸은 그대로."""
    from quantdocs.fill import _cells, _spans, _widen_track_cols

    def cell(col, row, text, w, span=1):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="1"/>'
                f'<hp:cellSz width="{w}" height="1500"/><hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    widths = [2000, 20000, 4000, 4500]
    rows = [[cell(0, 0, "실적 현황", sum(widths), 4)],
            [cell(i, 1, h, widths[i]) for i, h in enumerate(["연번", "사업명", "사업기간", "계약금액(천원)"])]]
    rows += [[cell(i, r, "", widths[i]) for i in range(4)] for r in (2, 3)]
    xml = "<hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    tracks = [{"사업명": "가상 사업", "계약일": dt.date(2023, 6, 23), "준공일": dt.date(2024, 2, 8), "계약금액(원)": 1_210_000_000}]
    out = _widen_track_cols(xml, _spans(xml, "tbl")[0], tracks)
    got = {}
    for c in _cells(out, _spans(out, "tbl")[0]):
        got.setdefault((c.row, c.col), int(re.findall(r'width="(\d+)"', out[c.start:c.end])[-1]))
    assert got[(1, 2)] > 4000 and got[(1, 3)] > 4500 and got[(1, 1)] < 20000  # 기간·금액 넓어지고 사업명 좁아짐
    assert sum(got[(1, k)] for k in range(4)) == sum(widths) and got[(0, 0)] == sum(widths)  # 표 너비·합친 머리 칸 그대로
    assert got[(2, 2)] == got[(1, 2)] and got[(3, 3)] == got[(1, 3)]  # 같은 열은 줄마다 같은 너비
def test_credit_grade_beside_merged_kind_cell_and_penalty_only_item(tmp_path: Path):
    """11/12 당진 서식 4호 — ① '경영상태 | 기업신용평가등급(세로 합친 칸) | BBB0 이상 등급 | 5.0점' 모양 배점표를 못 읽어 평점이 비었음
    ② '사회적 책임 및 성실성'(임금체불 -2점 …, 감점만 있는 항목)을 신인도로 못 알아봐 비었음 → 감점 사유 없음 = 0점."""
    import datetime as _dt
    from quantdocs import selfscore
    from quantdocs.fill import _cells, _spans

    def cell(col, row, text, cs=1, rs=1):
        return (f'<hp:tc><hp:subList><hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{cs}" rowSpan="{rs}"/></hp:tc>')
    rows = [[cell(0, 0, "항 목"), cell(1, 0, "세 부 항 목", 2), cell(3, 0, "배 점"), cell(4, 0, "평 점"), cell(5, 0, "비  고")],
            [cell(0, 1, "경영상태", rs=5), cell(1, 1, "기업신용평가등급", rs=5), cell(2, 1, "BBB0 이상 등급"), cell(3, 1, "5.0점"),
             cell(4, 1, "", rs=5), cell(5, 1, "최저점 3.5점", rs=5)],
            [cell(2, 2, "BBB-, BB+, BB0, BB-"), cell(3, 2, "4.75점")], [cell(2, 3, "B+, B0, B-"), cell(3, 3, "4.5점")],
            [cell(2, 4, "CCC+ 이하"), cell(3, 4, "3.5점")], [cell(2, 5, "상한 점수"), cell(3, 5, "5.0점")],
            [cell(0, 6, "사회적 책임 및 성실성", rs=3), cell(1, 6, "사회적책임", rs=2), cell(2, 6, "임금체불"), cell(3, 6, "-2점"),
             cell(4, 6, "", rs=3), cell(5, 6, "감점이 배점한도(5점)를 초과하지 못함", rs=3)],
            [cell(2, 7, "고용개선조치 미이행"), cell(3, 7, "-2점")],
            [cell(1, 8, "부정당업자제재"), cell(2, 8, "제재기간 2년이상"), cell(3, 8, "-2점")]]
    xml = "<hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    form = selfscore.read_form(_cells(xml, _spans(xml, "tbl")[0]))
    v = vault.Vault({}, info={"신용평가등급": "BB+", "신용평가 종류": "기업신용평가등급"})
    got = {r.label.split()[0]: it.score for r, it in selfscore.score_form(form, [], v, _dt.date(2026, 11, 1))}
    assert got == {"경영상태": 4.75, "사회적": 0.0}


def test_filled_value_drops_tight_letter_spacing():
    """11/12 당진 실적 표 첫 줄 '단독'이 원래 칸 글자 모양의 자간 -34%를 물려받아 글자가 겹쳐 보임(다른 줄은 자간 0이라 정상)
    → 채운 값의 글자 모양은 자간이 -10%보다 좁으면 0으로. 조금 좁힌 자간(-5%)은 그대로."""
    from quantdocs.fill import _Chars

    def shape(i, sp):
        return (f'<hh:charPr id="{i}" height="1000" textColor="#000000"><hh:fontRef hangul="0" latin="0"/>'
                f'<hh:spacing hangul="{sp}" latin="{sp}" hanja="{sp}"/></hh:charPr>')
    header = ('<hh:head><hh:fontfaces><hh:fontface lang="HANGUL"><hh:font id="0" face="휴먼명조"/></hh:fontface>'
              '<hh:fontface lang="LATIN"><hh:font id="0" face="휴먼명조"/></hh:fontface></hh:fontfaces>'
              f'<hh:charProperties itemCnt="2">{shape(0, -34)}{shape(1, -5)}</hh:charProperties></hh:head>')
    chars = _Chars(header)
    tight, mild = chars.variant("0", 1100), chars.variant("1", 1100)
    out = chars.finish()
    block = lambda cid: re.search(rf'<hh:charPr id="{cid}".*?</hh:charPr>', out, re.S).group(0)
    assert 'hangul="0" latin="0" hanja="0"/>' in block(tight).split("<hh:spacing")[1]
    assert 'hangul="-5"' in block(mild)
    assert 'hangul="-34"' in block("0")  # 원래 모양(서식 글자)은 그대로


def test_track_text_columns_widen_for_readability():
    """11/12 당진 실적 표 — '실내건축·인테리어'가 좁은 칸에서 세 줄로 잘림 → 글은 두 줄 안에, '단독' 같은 짧은 낱말은 한 줄에 들어가게
    열을 넓히고 가장 넓은 열(사업명)을 좁힘. 표 전체 너비는 그대로."""
    from quantdocs.fill import FILL_HEIGHT, _cells, _spans, _text_width, _widen_track_cols

    def cell(col, row, text, w):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                f'<hp:cellSz width="{w}" height="1500"/><hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    heads = ["연번", "사업명", "계약금액(원)", "내용", "비고(단독/공동)"]
    widths = [2000, 24000, 9000, 3000, 1500]
    rows = [[cell(i, 0, h, widths[i]) for i, h in enumerate(heads)]] + [[cell(i, r, "", widths[i]) for i in range(5)] for r in (1, 2)]
    xml = "<hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    tracks = [{"사업명": "가상 사업", "분야": "실내건축·인테리어", "계약금액(원)": 100_000_000}]
    out = _widen_track_cols(xml, _spans(xml, "tbl")[0], tracks)
    got = {c.col: int(re.findall(r'width="(\d+)"', out[c.start:c.end])[-1]) for c in _cells(out, _spans(out, "tbl")[0]) if c.row == 0}
    assert got[3] - 282 >= _text_width("실내건축·인테리어", FILL_HEIGHT, 1.0) / 2  # 두 줄 안
    assert got[4] - 282 >= _text_width("단독", FILL_HEIGHT, 1.0)  # 한 줄
    assert got[1] < 24000 and sum(got.values()) == sum(widths)
def test_none_rule_fills_each_labeled_row(tmp_path: Path):
    """11/12 당진 서식 10호 행정처분 확인서 — 표 아래 '※ 해당사항이 없으면 “해당 없음” 표기', 표는 줄 이름표(사회적책임/임금체불·
    고용개선조치 미이행, 입찰참가자격제한/제재처분) 뒤 값 칸이 빈 모양 → 줄마다 첫 빈 칸(처분 사유)에 '해당 없음'."""
    from quantdocs.fill import fill_hwpx

    def c(col, row, text, rs=1, cs=1):
        return (f'<hp:tc><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{cs}" rowSpan="{rs}"/>'
                f'<hp:cellSz width="5000" height="2000"/></hp:tc>')
    rows = [[c(0, 0, "구 분", cs=2), c(2, 0, "처분 사유(관련법령)"), c(3, 0, "처분일시"), c(4, 0, "처분기간"), c(5, 0, "비 고")],
            [c(0, 1, "사회적책임", rs=2), c(1, 1, "임금체불")] + [c(i, 1, "") for i in range(2, 6)],
            [c(1, 2, "고용개선조치 미이행")] + [c(i, 2, "") for i in range(2, 6)],
            [c(0, 3, "입찰참가자격제한"), c(1, 3, "제재처분")] + [c(i, 3, "") for i in range(2, 6)]]
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    body += '<hp:p><hp:run charPrIDRef="0"><hp:t>※ 해당사항이 없으면 “해당 없음” 표기</hp:t></hp:run></hp:p>'
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", body), tmp_path / "ao.hwpx", v)
    xml = zipfile.ZipFile(tmp_path / "ao.hwpx").read("Contents/section0.xml").decode()
    from quantdocs.fill import _cells, _spans
    got = {(x.row, x.col) for x in _cells(xml, _spans(xml, "tbl")[0]) if "해당 없음" in x.text}
    assert got == {(1, 2), (2, 2), (3, 2)}
def test_label_with_paren_slot_line(tmp_path: Path):
    """11/12 당진 서식 — 표 밖 '업 체 명:          (전화번호)'(두 run으로 나뉨)가 비었음 → 쌍점 뒤 회사명, 괄호 안 전화번호.
    괄호 안이 회사 정보 이름표가 아니면('(인)' 등) 이 규칙은 안 씀."""
    from quantdocs.fill import fill_hwpx

    body = ('<hp:p><hp:run charPrIDRef="0"><hp:t>            업 체 명:                  </hp:t></hp:run>'
            '<hp:run charPrIDRef="0"><hp:t> (전화번호)</hp:t></hp:run></hp:p>'
            '<hp:p><hp:run charPrIDRef="0"><hp:t>대 표 자:          (인)</hp:t></hp:run></hp:p>')
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "대표전화": "033-111-2222"})
    rep = fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", body), tmp_path / "ao.hwpx", v)
    xml = zipfile.ZipFile(tmp_path / "ao.hwpx").read("Contents/section0.xml").decode()
    text = re.sub(r"<[^>]+>", "", xml)
    assert re.search(r"업 체 명: \(주\)가상\s+\(033-111-2222\)", text), text
    assert "홍길동" in text and "(인)" in text
    assert any("괄호 자리" in f for f in rep.filled)


def test_long_track_table_splits_across_pages(tmp_path: Path):
    """11/12 사용자 제보: 실적 표가 쪽 끝에서 잘림 — 원본이 '글자처럼 취급' + 나누지 않음(NONE)이라 한 쪽을 넘는 부분이 안 보임.
    실적을 넣은 표가 한 쪽보다 길면 쪽에서 나뉘게, 한 쪽 안에 들면 그대로."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head xmlns:hh="h"><hh:refList><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"><hh:ratio hangul="100"/>'
              '</hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="LEFT"/>'
              '<hh:lineSpacing type="PERCENT" value="160"/></hh:paraPr></hh:paraProperties></hh:refList></hh:head>')
    page = ('<hp:p><hp:run><hp:secPr><hp:pagePr width="59528" height="84188"><hp:margin header="2834" footer="2834" left="5669" '
            'right="5669" top="5669" bottom="5669"/></hp:pagePr></hp:secPr></hp:run></hp:p>')
    cell = lambda c, r, t, w: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                               f'<hp:cellAddr colAddr="{c}" rowAddr="{r}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                               f'<hp:cellSz width="{w}" height="3000"/></hp:tc>')

    def run(n, page_break="NONE"):
        widths = [3000, 6000, 8000]
        rows = [[cell(i, 0, h, widths[i]) for i, h in enumerate(["연번", "사업명", "계약금액"])]]
        rows += [[cell(i, r, "", widths[i]) for i in range(3)] for r in range(1, n + 1)]
        body = page + (f'<hp:p><hp:run><hp:tbl pageBreak="{page_break}" repeatHeader="1"><hp:sz width="17000" height="9000"/>'
                       '<hp:pos treatAsChar="1" affectLSpacing="0"/>'
                       + "".join("<hp:tr>" + "".join(x) + "</hp:tr>" for x in rows)
                       + '</hp:tbl></hp:run><hp:linesegarray><hp:lineseg/></hp:linesegarray></hp:p>')
        src = _mini_hwpx(tmp_path / f"t{n}.hwpx", body)
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Contents/header.xml", header)
        tracks = [{"사업명": f"가상 전시관 전시물 제작 설치 사업 {i}", "준공일": _dt.date(2025, 1, i), "계약금액(원)": 100_000_000}
                  for i in range(1, n + 1)]
        rep = fill_hwpx(src, tmp_path / f"o{n}.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), tracks=tracks)
        return zipfile.ZipFile(tmp_path / f"o{n}.hwpx").read("Contents/section0.xml").decode(), rep

    sec, rep = run(12)
    assert 'pageBreak="TABLE"' in sec and 'treatAsChar="0"' in sec, sec[:400]
    assert any("실적 표가 한 쪽보다 길어" in x for x in rep.filled)
    sec, rep = run(2)
    assert 'pageBreak="NONE"' in sec and 'treatAsChar="1"' in sec
    assert not any("실적 표가 한 쪽보다 길어" in x for x in rep.filled)
    # 12/30: 원본이 '나눔'인데 '글자처럼 취급'이면 안 나뉘어 쪽 아래로 삐져나옴 — 글자처럼 취급을 풂
    for value in ("TABLE", "CELL"):
        sec, rep = run(12, value)
        assert f'pageBreak="{value}"' in sec and 'treatAsChar="0"' in sec, sec[:400]
    sec, rep = run(2, "TABLE")
    assert 'treatAsChar="1"' in sec


def test_track_amount_widens_first_period_shrinks(tmp_path: Path):
    """11/12 사용자 요청: 칸이 모자라 글자를 줄일 거면 사업기간(연도)을 줄이고 금액은 크게 — 넓힐 몫을 금액 열에 먼저,
    사업기간은 줄마다 한 줄에 들어가게 글자를 줄임."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head xmlns:hh="h"><hh:refList><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"><hh:ratio hangul="100"/>'
              '</hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="LEFT"/>'
              '<hh:lineSpacing type="PERCENT" value="160"/></hh:paraPr></hh:paraProperties></hh:refList></hh:head>')

    def cell(col, row, text, w):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                f'<hp:cellSz width="{w}" height="2000"/><hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    widths = [2000, 16000, 3000, 3000]  # 사업명 열 40%(6,400)로는 두 열 다 넓힐 수 없음
    rows = [[cell(i, 0, h, widths[i]) for i, h in enumerate(["연번", "사업명", "사업기간", "계약금액(원)"])]]
    rows += [[cell(i, 1, "", widths[i]) for i in range(4)]]
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    tracks = [{"사업명": "가상 사업", "계약일": dt.date(2023, 11, 23), "준공일": dt.date(2026, 5, 30), "계약금액(원)": 3_610_090_000}]
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), tracks=tracks)
    zo = zipfile.ZipFile(tmp_path / "o.hwpx")
    sec, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    size = lambda text: int(re.search(rf'<hh:charPr id="{re.search(rf"charPrIDRef=\"(\d+)\"><hp:t>{text}", sec).group(1)}" height="(\d+)"',
                                      head).group(1))
    assert size("3,610,090,000") == 1100  # 금액은 11pt 그대로
    assert size("2023.11.23~") < 1100  # 사업기간을 줄여 한 줄에


def test_birth_line_under_rep_signature(tmp_path: Path):
    """11/12 당진 서식: 표 밖 서명 묶음 '대 표 자:  (인)' 아래 '생 년 월 일:'이 비었음(띄어쓰기 문제 아님 — 표 밖 줄엔 생년월일 규칙이 없었음)
    → 대표자 주민등록번호 앞 6자리로 생년월일. 대표자 줄과 떨어진 혼자 있는 '생년월일 :'은 그대로."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = (p("업      체      명:") + p("대      표      자:                        (인)") + p("생   년   월   일:")
            + p("본문 한 줄") + p("본문 둘") + p("본문 셋") + p("본문 넷") + p("생년월일 :"))
    src = _mini_hwpx(tmp_path / "b.hwpx", body)
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "대표자 주민등록번호": "650312-1******"})
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    assert "1965. 03. 12." in out and out.count("1965. 03. 12.") == 1


def test_staff_grade_row_under_merged_item_cells(tmp_path: Path):
    """11/12 당진 제안요청서 '나) 기술인력(배점 5점)' — 세로로 합친 '기술인력보유 | 인원수 | 5.0' 칸이 첫 줄(특급)에만 걸려
    특급 줄이 '기술인력보유 | 인원수 | 5.0 | 특급기술자 | 1.0점/인'이라 특급만 못 읽음 → 화면 '등급 없음'."""
    from quantdocs.selfscore import read_criteria

    def c(col, row, t, cs=1, rs=1):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{cs}" rowSpan="{rs}"/></hp:tc>')

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    tbl = _tbl([[c(0, 0, "심 사 항 목"), c(1, 0, "평가요소"), c(2, 0, "배점한도"), c(3, 0, "등급별 보유기술자 평가방법", 2)],
                [c(0, 1, "기술인력보유", 1, 4), c(1, 1, "인원수", 1, 4), c(2, 1, "5.0", 1, 4), c(3, 1, "특급기술자"), c(4, 1, "1.0점/인")],
                [c(3, 2, "고급기술자"), c(4, 2, "0.8점/인")], [c(3, 3, "중급기술자"), c(4, 3, "0.6점/인")],
                [c(3, 4, "초급기술자"), c(4, 4, "0.4점/인")]])
    doc = _mini_hwpx(tmp_path / "d.hwpx", para("1. 정량적 평가 : 20점") + para("나) 기술인력(배점 5점)") + tbl)
    crit = [x for x in read_criteria([doc]) if x.kind == "staff"]
    assert crit and crit[0].per_grade == {"특급": 1.0, "고급": 0.8, "중급": 0.6, "초급": 0.4}, crit


def test_form_staff_grades_dangjin_layout(tmp_path: Path):
    """11/12 사용자: '서식에서는 잘 나뉘어져 있잖아' — 서식 4호 자기평가표 '기술인력 | 인력 보유현황 | 특급기술자 | 1.0점/인 | 평점 | 비고'
    에서 등급별 점수를 읽어 화면 기술인력 목록이 먼저 씀."""
    from quantdocs.selfscore import form_staff_grades

    def c(col, row, t, cs=1, rs=1):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{cs}" rowSpan="{rs}"/></hp:tc>')
    form = _tbl([[c(0, 0, "항 목"), c(1, 0, "세 부 항 목", 2), c(3, 0, "배 점"), c(4, 0, "평 점"), c(5, 0, "비  고")],
                 [c(0, 1, "기술인력", 1, 5), c(1, 1, "인력 보유현황", 1, 5), c(2, 1, "특급기술자"), c(3, 1, "1.0점/인"),
                  c(4, 1, "", 1, 5), c(5, 1, "최저점 3.5점", 1, 5)],
                 [c(2, 2, "고급기술자"), c(3, 2, "0.8점/인")], [c(2, 3, "중급기술자"), c(3, 3, "0.6점/인")],
                 [c(2, 4, "초급기술자"), c(3, 4, "0.4점/인")], [c(2, 5, "상한 점수"), c(3, 5, "5.0점")]])
    grades, points = form_staff_grades([_mini_hwpx(tmp_path / "f.hwpx", form)])
    assert grades == {"특급": 1.0, "고급": 0.8, "중급": 0.6, "초급": 0.4} and points == 5.0
def test_track_cols_empty_columns_donate(tmp_path: Path):
    """11/12 당진 실적 표 — 사업명이 4~5글자씩 줄바꿈, 금액은 7pt, 분야 '전시·체'/'험'. 비는 발주처(기관명·주소·전화번호) 칸이 너비를 내주고
    금액 → 짧은 낱말 → 사업명 순으로 받음, 사업기간은 9pt까지 줄여 내줌, 분야는 '·' 뒤에서 줄바꿈."""
    import datetime as _dt
    from quantdocs.fill import FILL_HEIGHT, _cells, _fill_tracks, _spans, _text_width, _widen_track_cols, FillReport

    def cell(col, row, text, w, cs=1):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{cs}" rowSpan="1"/>'
                f'<hp:cellSz width="{w}" height="1500"/><hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    w = [2780, 5974, 6811, 4874, 4768, 5622, 3064, 5336, 6745]
    heads = ["연번", "① 사업명", "사업기간", "②계약금액", "기관명", "주 소", "전화번호", "분야", "비 고(단독/공동)"]
    rows = [[cell(i, 0, h, w[i]) for i, h in enumerate(heads)]] + [[cell(i, r, "", w[i]) for i in range(9)] for r in (1, 2)]
    xml = "<hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    tracks = [{"사업명": "진동폐터널 관광상품 개발사업 전시분야 제작설치", "계약일": _dt.date(2023, 11, 23), "준공일": _dt.date(2026, 5, 30),
               "계약금액(원)": 3_610_090_000, "분야": "전시·체험"}]
    out = _widen_track_cols(xml, _spans(xml, "tbl")[0], tracks)
    got = {c.col: int(re.findall(r'width="(\d+)"', out[c.start:c.end])[-1]) for c in _cells(out, _spans(out, "tbl")[0]) if c.row == 0}
    assert sum(got.values()) == sum(w)  # 표 너비 그대로
    assert got[3] - 282 >= _text_width("3,610,090,000", FILL_HEIGHT, 1.0)  # 금액은 11pt 한 줄
    assert got[1] - 282 >= _text_width(tracks[0]["사업명"], FILL_HEIGHT, 1.0) / 2 * 0.9  # 사업명 두 줄 남짓(분야 '전시·'도 한 줄에 들어갈 만큼 먼저 받음)
    assert got[4] < w[4] and got[5] < w[5]  # 비는 칸이 내줌
    assert got[2] < w[2]  # 사업기간도 내줌(글자를 줄여 한 줄에)
    edits = _fill_tracks(xml, _cells(xml, _spans(xml, "tbl")[0]), tracks, FillReport("x"))
    assert ["전시·", "체험"] in [lines for _c, lines, _k in edits]


def test_track_text_wraps_by_word():
    """11/12 사용자: 실적 표 사업명이 '공간디자' / '인 및'처럼 낱말 가운데서 줄이 바뀜, 업무수행 '실내건' / '축·' —
    칸 너비에 들어가는 만큼 낱말 단위로 줄을 나눔, 낱말 하나가 칸보다 넓으면 그 칸 글자를 줄여 한 줄에(one_line)."""
    from quantdocs.fill import FillReport, _cells, _spans, _wrap_track_cell

    def tbl(w):
        return ('<hp:tbl><hp:tr><hp:tc><hp:subList><hp:p><hp:run><hp:t></hp:t></hp:run></hp:p></hp:subList>'
                '<hp:cellAddr colAddr="0" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                f'<hp:cellSz width="{w}" height="1500"/><hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc></hp:tr></hp:tbl>')
    xml = tbl(9000)
    c = _cells(xml, _spans(xml, "tbl")[0])[0]
    rep = FillReport("x")
    _c, lines, _k = _wrap_track_cell(xml, c, ["정선인재발전소 공간디자인 및 시설가구 제작설치"], False, rep)
    assert lines == ["정선인재발전소", "공간디자인 및", "시설가구", "제작설치"], lines
    assert c.start not in rep.one_line
    xml = tbl(5300)
    c = _cells(xml, _spans(xml, "tbl")[0])[0]
    _c, lines, _k = _wrap_track_cell(xml, c, ["실내건축·", "인테리어"], False, rep)
    assert lines == ["실내건축·", "인테리어"] and c.start in rep.one_line  # '실내건축·'가 칸보다 조금 넓어 글자를 줄임
    rep2 = FillReport("x")
    _c, lines, _k = _wrap_track_cell(xml, c, ["관광상품개발사업전시분야제작설치"], False, rep2)
    assert c.start not in rep2.one_line  # 9pt로도 안 들어가는 긴 낱말은 줄이지 않음(칸 끝에서 넘어감)
    _c, lines, _k = _wrap_track_cell(xml, c, ["3,610,090,000"], False, FillReport("x"))
    assert lines == ["3,610,090,000"]  # 숫자 칸은 그대로


def test_bid_applicant_and_contractor_no_labels(tmp_path: Path):
    """11/13 사용자 확인: 입찰참가신청서 끝 '입찰참가 신청자: / 주소: / 계약상대자등록번호: / 대표자: (인)' 표 —
    신청자 = 회사(상호), 계약상대자등록번호 = 사업자등록번호(둘 다 비었음). 대표자는 아래 줄에 따로."""
    from quantdocs.fill import _label_key, fill_hwpx

    assert _label_key("입찰참가 신청자:") == "회사명" and _label_key("계약상대자등록번호:") == "사업자등록번호"
    rows = [("입찰참가 신청자:", 0), ("주소:", 1), ("계약상대자등록번호:", 2), ("대표자:", 3)]
    body = _tbl([[_c(0, r, t), _c(1, r, "")] for t, r in rows])
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    v = vault.Vault({}, info={"회사명": "(주)가상", "주소": "가상시 가상로 1", "사업자등록번호": "123-45-67890", "대표자": "홍길동"})
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    for want in ("(주)가상", "123-45-67890", "가상시 가상로 1", "홍길동"):
        assert want in sec, want


def test_repeated_party_tables_fill_first_only(tmp_path: Path):
    """11/13 사용자 요청: 정보 비공개 동의서 — 공동수급 구성원마다 쓰라고 같은 '상호(법인명) / 주소 / 대표자 (인) / 계약상대자등록번호' 표가
    4번 있는데 모두 지일 정보가 들어감 → 첫 표에만, 나머지는 빈칸 그대로. 모양이 다른 표(위임장 대리인 등)는 따로 채움."""
    from quantdocs.fill import fill_hwpx

    def party():
        rows = [("상호(법인명)", ""), ("주 소", ""), ("대 표 자", "(인)"), ("계약상대자등록번호", "")]
        return _tbl([[_c(0, r, t), _c(1, r, ":" if r == 3 else ""), _c(2, r, s)] for r, (t, s) in enumerate(rows)])

    src = _mini_hwpx(tmp_path / "a.hwpx", party() * 4)
    v = vault.Vault({}, info={"회사명": "(주)가상", "주소": "가상시 가상로 1", "사업자등록번호": "123-45-67890", "대표자": "홍길동"})
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    for want in ("(주)가상", "가상시 가상로 1", "홍길동", "123-45-67890"):
        assert sec.count(want) == 1, (want, sec.count(want))
    tables = sec.split("<hp:tbl")[1:]
    assert "(주)가상" in tables[0] and not any("(주)가상" in t for t in tables[1:])
    # 일부러 비운 사본 표는 '채우지 못한 칸' 경고에 안 나옴(11/16 사용자 제보)
    from quantdocs.fill import unfilled_slots
    assert unfilled_slots(sec) == [], unfilled_slots(sec)


def test_corp_register_birth_label_is_corp_no(tmp_path: Path):
    """11/13 사용자 제보: 국립아시아문화전당 서식 13호 신용평가 등급 확인서 '법인등기부등본(생년월일) | __'이 비었음 — 법인은 생년월일 = 법인등록번호."""
    from quantdocs.fill import fill_hwpx

    body = _tbl([[_c(0, 0, "업  체  명"), _c(1, 0, "")], [_c(0, 1, "법인등기부등본(생년월일)"), _c(1, 1, "")]])
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "법인등록번호": "110111-1234567"}))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    assert "110111-1234567" in sec and "(주)가상" in sec


def test_bizno_with_rrn_paren_label(tmp_path: Path):
    """11/18 사용자 제보: 봉평 신청인 '사업자 등록번호 (주민등록번호) | __'이 빔 — '주민'이 든 이름표를 개인 칸 비움 규칙이 걸렀음."""
    from quantdocs.fill import fill_hwpx

    body = _tbl([[_c(0, 0, "성명(상호)"), _c(1, 0, "")], [_c(0, 1, "사업자 등록번호\n(주민등록번호)"), _c(1, 1, "")]])
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "사업자등록번호": "123-45-67890"}))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    assert "123-45-67890" in sec


def test_rrn_corp_paren_bizno_label(tmp_path: Path):
    """11/23 사용자 제보: 봉평 서식 21 보안서약서 '주민(법인)등록번호 (사업자등록번호) | __'이 빔 — '주민'이 든 이름표를 개인 칸 비움 규칙이 걸렀음.
    회사 칸이라 '법인등록번호 (사업자등록번호)', 같은 표 대표자 줄 '주민등록번호'는 예전대로 대표자 번호(앞 6자리)."""
    from quantdocs.fill import fill_hwpx

    body = _tbl([[_c(0, 0, "성명(상호)"), _c(1, 0, ""), _c(2, 0, "주민(법인)등록번호\n(사업자등록번호)"), _c(3, 0, "")],
                 [_c(0, 1, "대 표 자"), _c(1, 1, ""), _c(2, 1, "주민등록번호"), _c(3, 1, "")]])
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    info = {"회사명": "(주)가상", "대표자": "홍길동", "법인등록번호": "110111-1234567",
            "사업자등록번호": "123-45-67890", "대표자 주민등록번호": "650312-1******"}
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info=info))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    assert "110111-1234567" in sec and "123-45-67890" in sec
    assert "650312-1******" in sec


def test_none_rule_ignores_total_row(tmp_path: Path):
    """11/18 사용자 제보: 행정처분 내용 표 '업 체 명 | 용 역 명 | … / __ / 계 | __' — 값 없는 '계' 줄 때문에 빈 표로 안 봐
    '해당사항이 없을 경우에는 “해당없음”을 기재'인데 '해당 없음'이 빠짐."""
    from quantdocs.fill import fill_hwpx

    heads = ["업 체 명", "용 역 명", "지정기관", "지정일자", "제한기간(개월수)", "처분 사유(관련법령)", "비고"]
    rows = [[_c(i, 0, h) for i, h in enumerate(heads)], [_c(i, 1, "") for i in range(7)],
            [_c(0, 2, "계")] + [_c(i, 2, "") for i in range(1, 7)]]
    body = _tbl(rows) + '<hp:p><hp:run><hp:t>※ 해당사항이 없을 경우에는 “해당없음”을 기재</hp:t></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    assert sec.count("해당 없음") == 1 and "(주)가상" not in sec
    # 11/18 사용자 요청: '해당 없음'은 '용 역 명' 칸에(업체명 칸 아님)
    cell = re.search(r'<hp:tc>(?:(?!</hp:tc>).)*해당 없음(?:(?!</hp:tc>).)*</hp:tc>', sec, re.S).group(0)
    assert 'colAddr="1" rowAddr="1"' in cell, cell


def test_none_rule_sinindo_form_skips_first_column(tmp_path: Path):
    """11/20 사용자 요청: 신인도 서식 '2. 기술자격정지 및 업무정지기간' 표 '참여분야 | 성 명 | 처분기관 | … / __ / 계'에서
    '해당 없음'이 첫 열(참여분야)에 들어갔음 → 신인도 서식에 한해 첫 열은 건너뛰고 성명 칸에. 다른 서식은 그대로 첫 칸."""
    from quantdocs.fill import fill_hwpx

    heads = ["참여분야", "성 명", "처분기관", "처분일자", "기술자격 및 업무정지기간(개월수)", "기술자격 및 업무정지사유(관계 법령)", "비 고"]
    rows = [[_c(i, 0, h) for i, h in enumerate(heads)], [_c(i, 1, "") for i in range(7)],
            [_c(0, 2, "계")] + [_c(i, 2, "") for i in range(1, 7)]]
    note = '<hp:p><hp:run><hp:t>※ 해당사항이 없을 경우에는 “해당 없음”을 기재</hp:t></hp:run></hp:p>'
    cell = lambda sec: re.search(r'<hp:tc>(?:(?!</hp:tc>).)*해당 없음(?:(?!</hp:tc>).)*</hp:tc>', sec, re.S).group(0)
    title = '<hp:p><hp:run><hp:t>신인도 평가 확인서</hp:t></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "a.hwpx", title + _tbl(rows) + note)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    assert sec.count("해당 없음") == 2 and 'colAddr="1" rowAddr="1"' in cell(sec)  # 안내 글 + 칸 하나
    # 신인도 서식이 아니면 예전처럼 첫 칸
    src2 = _mini_hwpx(tmp_path / "b.hwpx", _tbl(rows) + note)
    fill_hwpx(src2, tmp_path / "p.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}))
    sec = zipfile.ZipFile(tmp_path / "p.hwpx").read("Contents/section0.xml").decode()
    assert 'colAddr="0" rowAddr="1"' in cell(sec)


def test_agency_ref_no_appended_keeps_form_text(tmp_path: Path):
    """11/18 사용자: '입찰(지명)공고 | 평창군 공고 제2026-' — 서식 글은 고치지 말고, 나라장터 참조번호
    '평창군 공고 제2026-1703호'의 번호만 '-' 뒤에(#472처럼 칸을 나라장터 번호로 바꾸지 않음)."""
    from quantdocs.fill import fill_hwpx

    body = _tbl([[_c(0, 0, "입찰(지명)공고"), _c(1, 0, "평창군 공고 제2026-")], [_c(0, 1, "업 체 명"), _c(1, 1, "")]])
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), notice_no=("2026", "1703"),
              g2b_no="R26BK00000001-000")
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    text = re.sub(r"<[^>]+>", "", sec)
    assert "평창군 공고 제2026-1703호" in text and "R26BK00000001" not in text
    # 번호를 모르면 원본 글 그대로
    fill_hwpx(src, tmp_path / "p.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), g2b_no="R26BK00000001-000")
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "p.hwpx").read("Contents/section0.xml").decode())
    assert "평창군 공고 제2026-" in text and "R26BK00000001" not in text
    # '공고번호 | 평창군 공고 제2026-      호'(같은 공고 다른 서식) — '호'는 그대로, 번호만 그 앞에
    body2 = _tbl([[_c(0, 0, "공고번호"), _c(1, 0, "평창군 공고 제2026-      호")]])
    src2 = _mini_hwpx(tmp_path / "b.hwpx", body2)
    fill_hwpx(src2, tmp_path / "q.hwpx", vault.Vault({}, info={}), notice_no=("2026", "1703"), g2b_no="R26BK00000001-000")
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "q.hwpx").read("Contents/section0.xml").decode())
    assert "평창군 공고 제2026-1703 호" in text and "R26BK00000001" not in text, text


def test_signature_table_inside_frame_table(tmp_path: Path):
    """11/13 사용자 제보: 안전관리 서약서 — 쪽 테두리 표 칸 안에 '서약자 | 상 호 : | __ / | 주 소 : | __ / | 대 표 자 : | (인)' 표가 들어 있어
    (표 안 표) 서명이 모두 비었음. 안쪽 표도 채움, 바깥 칸의 글은 그대로."""
    from quantdocs.fill import fill_hwpx

    inner = _tbl([[_c(0, 0, "서약자"), _c(1, 0, "상    호 :"), _c(2, 0, "")],
                  [_c(0, 1, ""), _c(1, 1, "주    소 :"), _c(2, 1, "")],
                  [_c(0, 2, ""), _c(1, 2, "대 표 자 :"), _c(2, 2, "(인)")]])
    outer = ('<hp:p><hp:run><hp:tbl><hp:tr><hp:tc><hp:subList>'
             '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>안전관리 서약서 — 작업 기간 중 안전사고 예방에 최선을 다하며 다음과 같이 서약한다.</hp:t></hp:run></hp:p>'
             + inner + '</hp:subList><hp:cellAddr colAddr="0" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc></hp:tr></hp:tbl></hp:run></hp:p>')
    src = _mini_hwpx(tmp_path / "a.hwpx", outer)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "주소": "가상시 가상로 1", "대표자": "홍길동"}))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    for want in ("(주)가상", "가상시 가상로 1", "홍길동", "(인)", "다음과 같이 서약한다"):
        assert want in sec, want
    assert sec.count("<hp:tbl>") == 2


def test_self_score_horizontal_credit_grades(tmp_path: Path):
    """11/13 사용자 제보: 국립아시아문화전당 서식 14호 사업수행능력 자기평가표 — '구분 | 총배점(상한점수) | 점수 | 기업 신용 평가 등급' 아래
    가로로 'BBB0이상 | BB- ~ BBB- | B+ ~ B- | CCC+ 이하', 재무상태 줄 '15 | (점수) | 15 | 14.25 | 13.5 | 10.5' — 점수 칸이 비었음.
    머리 '점수'·'총배점', 가로 등급 열, 등급 범위('BB- ~ BBB-')를 읽음 → BB+ = 14.25."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                           f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "구      분", 1, 2), c(1, 0, "총 배 점(상한점수)", 1, 2), c(2, 0, "점수", 1, 2), c(3, 0, "기업 신용 평가 등급", 4)],
            [c(3, 1, "BBB0이상"), c(4, 1, "BB- ~ BBB-"), c(5, 1, "B+ ~ B-"), c(6, 1, "CCC+ 이하")],
            [c(0, 2, "재무상태"), c(1, 2, "15"), c(2, 2, ""), c(3, 2, "15"), c(4, 2, "14.25"), c(5, 2, "13.5"), c(6, 2, "10.5")]]
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+", "신용평가 종류": "기업신용평가등급"})
    rep = fill_hwpx(src, tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 13)))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {tuple(map(int, re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', m).groups())): re.sub(r"<[^>]+>", "", m)
           for m in re.findall(r"<hp:tc>.*?</hp:tc>", sec, re.S)}
    assert got[(2, 2)] == "14.25", (got, rep.filled)


def test_blank_inquiry_form_fills_appendix_after_it(tmp_path: Path):
    """11/13 사용자 제보: 국립아시아문화전당 서식 16호 서면 질의서 뒤에 【별표 3】 안전관리 서약서가 붙어 한 조각으로 잘림 —
    질의서는 공란 규칙(11/05)이라 서약서 서명까지 비었음. 질의서 부분은 원본 그대로, 【별표】부터 채움."""
    from quantdocs.build import _fill_appendix

    inquiry = '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>서 면 질 의 서</hp:t></hp:run></hp:p>' + _tbl(
        [[_c(0, 0, "업 체 명"), _c(1, 0, "")], [_c(0, 1, "대표자:"), _c(1, 1, "(인)")]])
    pledge = ('<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>【별표 3】</hp:t></hp:run></hp:p>'
              '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>안전관리 서약서</hp:t></hp:run></hp:p>'
              + _tbl([[_c(0, 0, "서약자"), _c(1, 0, "상    호 :"), _c(2, 0, "")],
                      [_c(0, 1, ""), _c(1, 1, "대 표 자 :"), _c(2, 1, "(인)")]]))
    src = _mini_hwpx(tmp_path / "q.hwpx", inquiry + pledge)
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    assert _fill_appendix(src, tmp_path / "o.hwpx", v, "가상 공고") is not None
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    head, tail = sec.split("【별표 3】")
    assert "(주)가상" not in head and "홍길동" not in head  # 질의서는 공란
    assert tail.count("(주)가상") == 1 and tail.count("홍길동") == 1  # 서약서 서명은 한 번씩
    plain = _mini_hwpx(tmp_path / "p.hwpx", inquiry)
    assert _fill_appendix(plain, tmp_path / "o2.hwpx", v, "") is None  # 별표가 없으면 예전처럼 통째로 공란


def test_colon_label_value_next_to_colon(tmp_path: Path):
    """11/13 사용자 요청: '값은 늘 : 옆에, 길면 첫 줄 시작 위치에 맞춰 줄바꿈' — 테두리 없는 '입찰참가 신청자: | 값' 표.
    주소가 길면 낱말 사이에서 나눠(글자 가운데 '무 / 릉2로'로 잘리지 않게) 줄마다 문단, 두 칸 모두 위 정렬(값 첫 줄이 ':' 옆).
    이름표가 두 줄('계약상대자등록번 / 호:')이고 값이 한 줄이면 값 칸을 아래 정렬(':' 줄 옆)."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1300" useFontSpace="0"><hh:ratio hangul="100"/>'
              '<hh:spacing hangul="0"/></hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0">'
              '<hh:align horizontal="LEFT"/><hh:margin><hc:intent value="0"/><hc:left value="0"/></hh:margin></hh:paraPr></hh:paraProperties></hh:head>')
    cell = lambda col, row, t, w: (f'<hp:tc><hp:subList vertAlign="CENTER"><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
                                   f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                                   f'<hp:cellSz width="{w}" height="2997"/><hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    labels = ["입찰참가 신청자:", "주소:", "계약상대자등록번호:", "대표자:"]
    body = "<hp:p><hp:run><hp:tbl>" + "".join(f"<hp:tr>{cell(0, r, t, 11810)}{cell(1, r, '', 20300)}</hp:tr>" for r, t in enumerate(labels)) \
        + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "c.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"회사명": "(주)가상", "주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)", "대표자": "홍길동",
                              "사업자등록번호": "123-45-67890"})
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {}
    for m in re.findall(r"<hp:tc>.*?</hp:tc>", sec, re.S):
        pos = tuple(map(int, re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', m).groups()))
        got[pos] = (re.search(r'vertAlign="(\w+)"', m).group(1), [re.sub(r"<[^>]+>", "", p) for p in re.findall(r"<hp:p\b.*?</hp:p>", m, re.S)])
    assert got[(1, 1)] == ("TOP", ["강원특별자치도 정선군 남면", "무릉2로 64(공장1층)"]) and got[(0, 1)][0] == "TOP", got
    assert got[(1, 2)] == ("BOTTOM", ["123-45-67890"]) and got[(0, 2)][0] == "CENTER"
    assert got[(1, 0)] == ("CENTER", ["(주)가상"]) and got[(1, 3)] == ("CENTER", ["홍길동"])


def test_colon_label_centered_values_all_left(tmp_path: Path):
    """11/23 사용자 지적: 서명 표 '소 속(업 체 명) : | 값 / … / 주 소 : | 값' — 값 칸이 원본부터 가운데 정렬이라 줄마다 시작 위치가 다르고
    세 줄로 나눈 주소도 줄마다 가운데('(인)' 줄만 왼쪽). ':' 이름표 옆 값 칸은 모두 왼쪽 정렬(주소 세 줄의 첫머리가 같음)."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1300" useFontSpace="0"><hh:ratio hangul="100"/>'
              '<hh:spacing hangul="0"/></hh:charPr></hh:charProperties><hh:paraProperties itemCnt="2">'
              '<hh:paraPr id="0"><hh:align horizontal="JUSTIFY"/><hh:margin><hc:intent value="0"/><hc:left value="0"/></hh:margin></hh:paraPr>'
              '<hh:paraPr id="1"><hh:align horizontal="CENTER"/><hh:margin><hc:intent value="0"/><hc:left value="0"/></hh:margin></hh:paraPr>'
              '</hh:paraProperties></hh:head>')
    cell = lambda col, row, t, w, pid: (f'<hp:tc><hp:subList vertAlign="CENTER"><hp:p paraPrIDRef="{pid}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
                                        f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                                        f'<hp:cellSz width="{w}" height="2757"/><hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    rows = [("소       속(업   체   명) :", ""), ("주민등록번호(법인등록번호) :", ""), ("성  명(업체인 경우 대표자) :", "(인)"),
            ("주                    소 :", ""), ("연   락   처(전화 및 Fax) :", "")]
    body = "<hp:p><hp:run><hp:tbl>" + "".join(f"<hp:tr>{cell(0, r, a, 16018, 0)}{cell(1, r, b, 14886, 1)}</hp:tr>"
                                              for r, (a, b) in enumerate(rows)) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "c.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"회사명": "(주)가상", "주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)", "대표자": "홍길동",
                              "법인등록번호": "110111-1234567", "전화번호": "033-111-2222", "팩스번호": "033-111-3333"})
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "o.hwpx")
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", out.read("Contents/section0.xml").decode()))  # 칸이 좁아 '전화 / 팩스'가 두 줄이어도
    # 같은 표 두 칸(11/23 같은 제보): '주민등록번호(법인등록번호)' = 법인등록번호, '연락처(전화 및 Fax)' = 전화 / 팩스
    assert "110111-1234567" in text and "033-111-2222 / 033-111-3333" in text
    sec, head = out.read("Contents/section0.xml").decode(), out.read("Contents/header.xml").decode()
    align = lambda pid: re.search(rf'<hh:paraPr id="{pid}">.*?<hh:align horizontal="(\w+)"', head, re.S).group(1)
    for m in re.findall(r"<hp:tc>.*?</hp:tc>", sec, re.S):
        if 'colAddr="1"' not in m:
            continue
        paras = re.findall(r'<hp:p\b[^>]*paraPrIDRef="(\d+)"[^>]*>(.*?)</hp:p>', m, re.S)
        assert all(align(pid) == "LEFT" for pid, _ in paras), [(align(p), re.sub(r"<[^>]+>", "", t)) for p, t in paras]
        if 'rowAddr="3"' in m:
            assert len(paras) >= 2  # 주소가 여러 줄로 나뉜 칸도 줄마다 왼쪽


def test_colon_in_value_cell_is_kept(tmp_path: Path):
    """11/13 사용자 지적: 정보 비공개 동의서 '상호(법인명) | : | / 주소 | : | / 대표자 | : | (인) / 계약상대자등록번호 | : |' — 값 칸에
    미리 적힌 ':'를 지우고 값을 넣었음. ':'는 두고 ': 값', 길면 다음 줄은 값 첫 글자 위치에서(빈칸)."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1300" useFontSpace="0"><hh:ratio hangul="100"/>'
              '<hh:spacing hangul="0"/></hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0">'
              '<hh:align horizontal="LEFT"/><hh:margin><hc:intent value="0"/><hc:left value="0"/></hh:margin></hh:paraPr></hh:paraProperties></hh:head>')
    cell = lambda col, row, t, w: (f'<hp:tc><hp:subList vertAlign="CENTER"><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
                                   f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                                   f'<hp:cellSz width="{w}" height="2997"/><hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    rows = [("상호(법인명)", ""), ("주소", ""), ("대표자", "(인)"), ("계약상대자등록번호", "")]
    body = "<hp:p><hp:run><hp:tbl>" + "".join(f"<hp:tr>{cell(0, r, t, 10000)}{cell(1, r, ':', 18000)}{cell(2, r, s, 6000)}</hp:tr>"
                                              for r, (t, s) in enumerate(rows)) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "c.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"회사명": "(주)가상", "주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)", "대표자": "홍길동",
                              "사업자등록번호": "123-45-67890"})
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {}
    for m in re.findall(r"<hp:tc>.*?</hp:tc>", sec, re.S):
        pos = tuple(map(int, re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', m).groups()))
        got[pos] = [re.sub(r"<[^>]+>", "", p) for p in re.findall(r"<hp:p\b.*?</hp:p>", m, re.S)]
    assert got[(1, 0)] == [": (주)가상"] and got[(1, 2)] == [": 홍길동"] and got[(1, 3)] == [": 123-45-67890"], got
    addr = got[(1, 1)]
    assert addr[0].startswith(": 강원특별자치도") and len(addr) == 2 and addr[1].startswith("  ") and not addr[1].startswith("   ")
    assert got[(2, 2)] == ["(인)"]


def test_narrow_colon_cell_value_goes_right(tmp_path: Path):
    """11/27 사용자 '이거 왜 이래': '업 체 명 | : | (넓은 빈 칸)'처럼 ':'만 든 칸이 0.3cm로 좁으면 값을 그 칸에 넣어 한 글자씩 세로로 쌓였음
    — ':'는 그 칸에 두고 값은 오른쪽 넓은 빈 칸에. 대표자 줄 '(인)' 칸은 그대로."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1100" useFontSpace="0"><hh:ratio hangul="100"/>'
              '<hh:spacing hangul="0"/></hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0">'
              '<hh:align horizontal="LEFT"/><hh:margin><hc:intent value="0"/><hc:left value="0"/></hh:margin></hh:paraPr></hh:paraProperties></hh:head>')
    cell = lambda col, row, t, w, cs=1: (f'<hp:tc><hp:subList vertAlign="CENTER"><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
                                         f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{cs}" rowSpan="1"/>'
                                         f'<hp:cellSz width="{w}" height="2249"/><hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    trs = [cell(0, 0, "업체명", 10811) + cell(1, 0, ":", 849) + cell(2, 0, "", 28357, 2),
           cell(0, 1, "주소", 10811) + cell(1, 1, ":", 849) + cell(2, 1, "", 28357, 2),
           cell(0, 2, "대표자", 10811) + cell(1, 2, ":", 849) + cell(2, 2, "", 20631) + cell(3, 2, "(인)", 7726)]
    body = "<hp:p><hp:run><hp:tbl>" + "".join(f"<hp:tr>{t}</hp:tr>" for t in trs) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "n.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"회사명": "(주)가상", "주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)", "대표자": "홍길동"})
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {}
    for m in re.findall(r"<hp:tc>.*?</hp:tc>", sec, re.S):
        pos = tuple(map(int, re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', m).groups()))
        got[pos] = [re.sub(r"<[^>]+>", "", p) for p in re.findall(r"<hp:p\b.*?</hp:p>", m, re.S)]
    assert got[(1, 0)] == [":"] and got[(1, 1)] == [":"] and got[(1, 2)] == [":"], got
    assert got[(2, 0)] == ["(주)가상"] and got[(2, 2)] == ["홍길동"], got
    assert "".join(got[(2, 1)]).replace(" ", "") == "강원특별자치도정선군남면무릉2로64(공장1층)", got
    assert got[(3, 2)] == ["(인)"]


@pytest.mark.parametrize("label,size", [("업체명(대표자)", 1100), ("업체명 / 대표자", 1100), ("업체명(대표자)", 1300)])
def test_company_and_rep_seal_cell_two_lines_not_shrunk(tmp_path: Path, label: str, size: int):
    """12/29 사용자 '각 값이 꼭 한 줄에 기입되지 않아도 돼': 좁은 '(인)' 칸에 회사명 + 대표자를 7pt로 줄여 넣었음 → 두 줄, 11pt, '(인)'은 이름 옆."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="SIZE" useFontSpace="0"><hh:ratio hangul="100"/>'
              '<hh:spacing hangul="0"/></hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0">'
              '<hh:align horizontal="CENTER"/><hh:margin><hc:intent value="0"/><hc:left value="0"/></hh:margin></hh:paraPr></hh:paraProperties></hh:head>').replace("SIZE", str(size))
    cell = lambda col, t, w: (f'<hp:tc><hp:subList vertAlign="CENTER"><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
                              f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                              f'<hp:cellSz width="{w}" height="5144"/><hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    body = "<hp:p><hp:run><hp:tbl><hp:tr>" + cell(0, label, 7000) + cell(1, "(인)", 7636) + "</hp:tr></hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "c.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    rep = fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상산업", "대표자": "홍길동"}))
    assert rep.seal_wrapped == [] and rep.seal_moved == [], (rep.seal_wrapped, rep.seal_moved)
    out = zipfile.ZipFile(tmp_path / "o.hwpx")
    last = re.findall(r"<hp:tc>.*?</hp:tc>", out.read("Contents/section0.xml").decode(), re.S)[1]
    lines = [re.sub(r"<[^>]+>", "", p).split() for p in re.findall(r"<hp:p\b.*?</hp:p>", last, re.S)]
    assert lines == [["(주)가상산업"], ["홍길동", "(인)"]], lines
    heads = out.read("Contents/header.xml").decode()
    for cid in re.findall(r'charPrIDRef="(\d+)"', last):
        assert f'id="{cid}" height="{size}"' in heads, cid


def test_narrow_colon_cell_beside_seal_cell(tmp_path: Path):
    """12/29 사용자: '대표자 | : | (인)' — ':' 옆이 빈 칸 없이 바로 '(인)' 칸이면 이름이 ':' 칸에 세로로 쌓였음 → 이름은 '(인)' 앞에."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1100" useFontSpace="0"><hh:ratio hangul="100"/>'
              '<hh:spacing hangul="0"/></hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0">'
              '<hh:align horizontal="LEFT"/><hh:margin><hc:intent value="0"/><hc:left value="0"/></hh:margin></hh:paraPr></hh:paraProperties></hh:head>')
    cell = lambda col, row, t, w: (f'<hp:tc><hp:subList vertAlign="CENTER"><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
                                   f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                                   f'<hp:cellSz width="{w}" height="2249"/><hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    trs = [cell(0, 0, "업체명", 11532) + cell(1, 0, ":", 1344) + cell(2, 0, "", 16343),
           cell(0, 1, "대표자", 11532) + cell(1, 1, ":", 1344) + cell(2, 1, "               (인)", 16343)]
    body = "<hp:p><hp:run><hp:tbl>" + "".join(f"<hp:tr>{t}</hp:tr>" for t in trs) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    rep = fill_hwpx(src, tmp_path / "o.hwpx", v)
    assert rep.seal_moved == [], rep.seal_moved
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {}
    for m in re.findall(r"<hp:tc>.*?</hp:tc>", sec, re.S):
        pos = tuple(map(int, re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', m).groups()))
        got[pos] = "".join(re.sub(r"<[^>]+>", "", p) for p in re.findall(r"<hp:p\b.*?</hp:p>", m, re.S))
    assert got[(1, 1)] == ":", got
    assert got[(2, 1)].split() == ["홍길동", "(인)"], got


def test_credit_financial_base_date(tmp_path: Path):
    """11/13 사용자 제보: 서식 13호 신용평가 등급 확인서 '재무결산기준' 칸이 빔 — 확인서 PDF의 '재무기준일 2025년 12월 31일'을 읽어
    '2025. 12. 31.'로(등급평가일·유효기간과 같은 모양)."""
    from quantdocs.fill import fill_hwpx
    from quantdocs.importer import read_credit

    text = "기업신용평가 확인서\n신용등급 BB+\n• 재무기준일 2025년 12월 31일\n• 등급평가일 2026년 06월 16일\n• 유효기간 2027년 06월 15일"
    got = read_credit(text)
    assert got["신용평가 재무기준일"] == "2025-12-31" and got["신용평가 평가일"] == "2026-06-16"
    body = _tbl([[_c(0, 0, "재무결산기준"), _c(1, 0, "")], [_c(0, 1, "등급 평가일"), _c(1, 1, "")]])
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", **got}))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    assert "2025. 12. 31." in sec and "2026. 06. 16." in sec


def test_deduction_cells_always_zero(tmp_path: Path):
    """11/13 사용자 결정: 사업수행능력 자기평가표 감점 표('구분 | 총배점(상한점수) | 감점 | 등급' — 임금체불·고용개선조치 미이행 −2.0)
    — 지일은 감점 사유가 없으니 다른 공고 서식에서도 감점 칸은 늘 0."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                   f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "구      분"), c(1, 0, "총배점(상한점수)"), c(2, 0, "감점"), c(3, 0, "등급")],
            [c(0, 1, "임금체불"), c(1, 1, "5.0", 2), c(2, 1, ""), c(3, 1, "공고일 기준, 체불사업주로 명단이 공개중인 자(-2.0)")],
            [c(0, 2, "고용개선조치 미이행"), c(2, 2, ""), c(3, 2, "최근 2년 이내 고용개선조치 미이행 사업주로 명단이 공표된 자(-2.0)")]]
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "d.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {tuple(map(int, re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', m).groups())): re.sub(r"<[^>]+>", "", m)
           for m in re.findall(r"<hp:tc>.*?</hp:tc>", sec, re.S)}
    assert got[(2, 1)] == "0" and got[(2, 2)] == "0", got
    assert got[(1, 1)] == "5.0" and got[(2, 0)] == "감점"


def test_self_score_total_table_below(tmp_path: Path):
    """11/13 사용자 요청: 서식 14호 맨 아래 따로 놓인 '합 계 | 20 점 | __' 표에 합계 점수 — 재무상태 14.25 + 감점 없는 항목 배점 5.0 = '19.25 점'.
    자동 채점이 비운 줄이 있으면(담당자 직접 채점) 합계도 비움."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                           f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    tbl = lambda rows: "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    credit = tbl([[c(0, 0, "구      분", 1, 2), c(1, 0, "총 배 점(상한점수)", 1, 2), c(2, 0, "점수", 1, 2), c(3, 0, "기업 신용 평가 등급", 4)],
                  [c(3, 1, "BBB0이상"), c(4, 1, "BB- ~ BBB-"), c(5, 1, "B+ ~ B-"), c(6, 1, "CCC+ 이하")],
                  [c(0, 2, "재무상태"), c(1, 2, "15"), c(2, 2, ""), c(3, 2, "15"), c(4, 2, "14.25"), c(5, 2, "13.5"), c(6, 2, "10.5")]])
    minus = tbl([[c(0, 0, "구      분"), c(1, 0, "총배점(상한점수)"), c(2, 0, "감점"), c(3, 0, "등급")],
                 [c(0, 1, "임금체불"), c(1, 1, "5.0", 1, 2), c(2, 1, ""), c(3, 1, "체불사업주(-2.0)")],
                 [c(0, 2, "고용개선조치 미이행"), c(2, 2, ""), c(3, 2, "미이행 사업주(-2.0)")]])
    total = tbl([[c(0, 0, "합      계"), c(1, 0, "20 점"), c(2, 0, "")]])
    src = _mini_hwpx(tmp_path / "s.hwpx", credit + minus + total)
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+", "신용평가 종류": "기업신용평가등급"})
    fill_hwpx(src, tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 13)))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    last = sec.rsplit("<hp:tbl>", 1)[1]
    # 감점이 없으면 감점 항목은 배점(5.0) 만점 → 14.25 + 5.0 = 19.25(11/13 사용자 지적)
    assert re.sub(r"<[^>]+>", "", last).endswith("20 점19.25 점"), re.sub(r"<[^>]+>", "", last)
    # 신용등급을 모르면 재무상태는 비우고, 합계는 넣은 점수만 더함(11/16 사용자 요청: 합산 점수는 늘 기입)
    v2 = vault.Vault({}, info={"회사명": "(주)가상"})
    fill_hwpx(src, tmp_path / "o2.hwpx", v2, self_scores=SelfScore([], v2, _dt.date(2026, 11, 13)))
    sec2 = zipfile.ZipFile(tmp_path / "o2.hwpx").read("Contents/section0.xml").decode()
    assert re.sub(r"<[^>]+>", "", sec2.rsplit("<hp:tbl>", 1)[1]).endswith("20 점5 점")


def test_sanction_none_rows_and_total(tmp_path: Path):
    """11/16 사용자 지적: 신인도(책임성·성실성) 표 '없음' 줄 자기평점이 비고 '상한 점수' 줄에만 4 — '없음' 줄마다 그 배점(2.0),
    맨 아래 '합 계' 줄에도 합산 점수(비운 줄 — 담당자 직접 채점 실적 — 은 빼고 더함)."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                           f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "구 분", 4), c(4, 0, "배점"), c(5, 0, "자기평점"), c(6, 0, "비고")],
            [c(0, 1, "사업수행실적", 4), c(4, 1, "10"), c(5, 1, "")],
            [c(0, 2, "책임성 성실성 (4점)", 1, 10), c(1, 2, "책임성 (상한 2점)", 1, 4), c(2, 2, "없음", 2), c(4, 2, "2.0"), c(5, 2, "")]]
    rows += [[c(2, r, t, 2), c(4, r, "-2.0"), c(5, r, "")] for r, t in ((3, "최저임금 위반"), (4, "임금체불"), (5, "고용개선조치 미이행"))]
    rows += [[c(1, 6, "성실성 (상한 2점)", 1, 5), c(2, 6, "부정당 업자 제재 (총 제재 기간)", 1, 5), c(3, 6, "없음"), c(4, 6, "2.0"), c(5, 6, "")]]
    rows += [[c(3, r, t), c(4, r, p), c(5, r, "")] for r, t, p in ((7, "24개월 이상", "-2.0"), (8, "24개월 미만 ~ 12개월 이상", "-1.5"),
                                                                   (9, "12개월 미만 ~ 6개월 이상", "-1.0"), (10, "6개월 미만", "-0.5"))]
    rows += [[c(1, 11, "상 한 점 수", 3), c(4, 11, "4점"), c(5, 11, "")], [c(0, 12, "합 계", 4), c(4, 12, "20점"), c(5, 12, "")]]
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    v = vault.Vault({}, info={"회사명": "(주)가상"})
    fill_hwpx(src, tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 16)))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    score = {}
    for tc in re.findall(r"<hp:tc>.*?</hp:tc>", sec, re.S):
        col, row = re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', tc).groups()
        if col == "5":
            score[int(row)] = re.sub(r"<[^>]+>", "", tc).strip()
    assert score[1] == ""  # 실적 = 담당자 직접 채점
    assert score[2] == "2.0" and score[6] == "2.0", score  # '없음' 줄마다 그 배점
    assert all(score[r] == "" for r in (3, 4, 5, 7, 8, 9, 10))
    assert score[11] == "4" and score[12] == "4"  # 상한 점수 줄 그대로 + 합계(실적 빼고)


def test_long_label_matched_by_keyword_not_length():
    """11/13 한국산업단지공단 양식5: '회사채(또는 기업어음)에 대한 신용평가등급 또는 기업신용평가등급'이 16자를 넘어 이름표로 안 봤음 —
    글자 수로 거르지 않고 낱말로(여럿이면 끝 낱말). 안내 문장('※ …', '…기재')은 그대로 이름표 아님."""
    from quantdocs.fill import _label_key
    assert _label_key("회사채(또는 기업어음)에 대한 신용평가등급 또는 기업신용평가등급") == "신용평가등급"
    assert _label_key("1. 회   사   명") == "회사명" and _label_key("6. 회 사 설 립    년       도") == "설립일"
    assert _label_key("※ 주소는 본사 소재지를 기재") is None and _label_key("주소를 정확히 작성함") is None


def test_gyeryang_credit_criteria_percent_of_points(tmp_path: Path):
    """11/13 한국산업단지공단: '4. 계량평가 항목 평가 기준' / '□ 경영상태 : 신용평가등급에 의한 평가(5점)' + 표
    '회사채 | 기업어음 | 기업신용 평가등급 | 평점' — 평점이 '배점의 95%', 등급이 줄바꿈으로 'AA- A+'(쉼표 없음). 예전엔 기준을 못 읽어 자가점검표가 빔."""
    import datetime as _dt
    from quantdocs.selfscore import read_criteria, score

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = (p("4. 계량평가 항목 평가 기준") + p("□ 경영상태 : 신용평가등급에 의한 평가(5점)") + _tbl([
        [_c(0, 0, "신용평가등급", 3), _c(3, 0, "평점")],
        [_c(0, 1, "회사채"), _c(1, 1, "기업어음"), _c(2, 1, "기업신용 평가등급")],
        [_c(0, 2, "AAA, AA- A+, BBB0"), _c(1, 2, "A1, A30"), _c(2, 2, "AAA, AA-, A+, A0, BBB+, BBB0"), _c(3, 2, "배점의 100%")],
        [_c(0, 3, "BBB-, BB+"), _c(1, 3, "A3-, B+"), _c(2, 3, "BBB-, BB+, BB0, BB-"), _c(3, 3, "배점의 95%")],
        [_c(0, 4, "CCC+ 이하"), _c(1, 4, "C 이하"), _c(2, 4, "CCC+ 이하"), _c(3, 4, "배점의 70%")]]) + p("[별표]"))
    crit = read_criteria([_mini_hwpx(tmp_path / "r.hwpx", body)])
    assert [(c.name, c.points, c.kind) for c in crit] == [("경영상태", 5.0, "credit")]
    for grade, want in [("BBB0", 5.0), ("BB+", 4.75), ("CCC", 3.5)]:
        v = vault.Vault({}, info={"신용평가등급": grade, "신용평가 종류": "기업신용평가등급"})
        assert score(crit, v, _dt.date(2026, 11, 13))[0].score == want, grade


def test_security_pledge_signer_fields(tmp_path: Path):
    """11/13 사용자 요청: 한국산업단지공단 별첨 보안 서류 — ① '서 약 자 (업체 대표) | 소 속 : / 직 위 : / 성 명 :'
    ② 서명 줄 '서약자  소속 …  직급/직위 …  성 명 … (인)' → 회사명·대표이사·대표자. '(참여인력용)' 서약서와 '확인자' 줄은 비움."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    cell = lambda col, ts: (f'<hp:tc><hp:subList>{"".join(p(t) for t in ts)}</hp:subList>'
                            f'<hp:cellAddr colAddr="{col}" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    body = ("<hp:p><hp:run><hp:tbl><hp:tr>" + cell(0, ["서  약  자", "(업체 대표)"]) + cell(1, ["소  속 :", "직  위 :", "성  명 :"])
            + "</hp:tr></hp:tbl></hp:run></hp:p>"
            + p("[양식2] 보안서약서(업체대표용)") + p("      서약자      소속 ") + p("                  직급/직위           성 명                (인)")
            + p("[양식3] 보안서약서(참여인력용)") + p("      서약자      소속                    직급/직위           성 명                (인)")
            + p("[양식12] 보안확약서(업체대표용)")
            + p("      서약자      소속                           직급/직위     대표이사        성 명           인")
            + p("      확인자      소속                           직급/직위                     성 명           인"))
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    lines = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", m)).strip() for m in re.findall(r"<hp:p\b[^>]*>(?:(?!<hp:p\b).)*?</hp:p>", sec, re.S)]
    assert lines[2:5] == ["소 속 : (주)가상", "직 위 : 대표이사", "성 명 : 홍길동"]
    assert lines[6] == "서약자 소속 (주)가상" and lines[7] == "직급/직위 대표이사 성 명 홍길동 (인)"
    assert lines[9] == "서약자 소속 직급/직위 성 명 (인)"  # 참여인력용 — 비움
    assert lines[11] == "서약자 소속 (주)가상 직급/직위 대표이사 성 명 홍길동 인"
    assert lines[12] == "확인자 소속 직급/직위 성 명 인"


def test_pledge_table_business_name_is_notice_title(tmp_path: Path):
    """11/13 사용자 요청: 보안특약 서약서 '사 업 명 | __ / 서 약 자 (업체 대표) | …' — 사업명 = 공고명. 서약 표가 아닌 '사업명'(실적 이름)은 그대로 비움."""
    from quantdocs.fill import fill_hwpx

    pledge = _tbl([[_c(0, 0, "사  업  명"), _c(1, 0, "")], [_c(0, 1, "서  약  자 (업체 대표)"), _c(1, 1, "")]])
    track = _tbl([[_c(0, 0, "사업명"), _c(1, 0, "")], [_c(0, 1, "발주기관"), _c(1, 1, "")]])
    src = _mini_hwpx(tmp_path / "s.hwpx", pledge + track)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), title="가상 전시관 조성 사업")
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    tbls = re.findall(r"<hp:tbl>.*?</hp:tbl>", sec, re.S)
    assert "가상 전시관 조성 사업" in re.sub(r"<[^>]+>", "", tbls[0])
    assert "가상 전시관 조성 사업" not in re.sub(r"<[^>]+>", "", tbls[1])


def test_case_name_cell_and_line_is_notice_title(tmp_path: Path):
    """12/23 사용자: '건 명' 칸·줄에도 공고명. 실적증명서·실적표의 '건명'은 과거 사업 이름이라 비움. 글이 나뉘어도 같음."""
    from quantdocs.fill import fill_hwpx

    title = "가상 전시관 조성 용역"

    def p(*parts):
        return '<hp:p paraPrIDRef="0">' + "".join(f'<hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run>' for t in parts) + "</hp:p>"

    def filled(body):
        fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), title=title)
        sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        return re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", sec))

    want = re.sub(r"\s+", "", title)
    offer = lambda value: _tbl([[_c(0, 0, "건       명"), _c(1, 0, value)], [_c(0, 1, "금       액"), _c(1, 1, "")]])
    assert filled(offer("")).count(want) == 1
    worded = filled(offer("          용역"))
    assert worded.count(want) == 1 and "용역용역" not in worded
    for line in (("건 명 :",), ("○ 건", "    명 : "), ("2. 공 고 건 명 :",)):
        assert filled(p(*line)).count(want) == 1, line
    head = p("사업(용역) 실적증명서")
    assert want not in filled(head + offer(""))
    assert want not in filled(head + p("건 명 :"))
    assert want not in filled(_tbl([[_c(0, 0, "건명"), _c(1, 0, "")], [_c(0, 1, "발주처"), _c(1, 1, "")]]))
    assert want not in filled(_tbl([[_c(0, 0, "건명"), _c(1, 0, "금액")], [_c(0, 1, ""), _c(1, 1, "")]]))
    assert want not in filled(p("1. 계약건명:"))


def test_bond_won_jeong_and_service_fee_basis(tmp_path: Path):
    """11/13 사용자 제보(운리단길 골목상권 입찰참가신청서): '용 역 비 : 금 62,700,000원'을 기초금액으로 못 읽었고,
    '보증금 : 금      원정(￦      )'(원정)은 보증금 칸 모양에 없어 비었음 — 보증금 = 기초금액 × 0.05."""
    from quantdocs.fill import basis_amount, fill_hwpx

    assert basis_amount({"과업지시서.hwpx": "3. 용 역 비 : 금 62,700,000원 (부가가치세 포함)"})[0] == 62_700_000
    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "s.hwpx", p("입 찰 보 증 금 납부") + p("ㆍ보증금률 : 5%") + p("ㆍ보증금 : 금            원정(￦            )")
                     + p("ㆍ보증금 납부방법 : 지급 확약"))
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={}), basis=62_700_000)
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert "보증금 : 금 삼백십삼만오천 원정 (￦ 3,135,000 )" in text


def test_inline_lowercase_fax_label(tmp_path: Path):
    """11/13 사용자 제보(별지서식 9-1 제안업체 일반현황): '연 락 처 | 전화 :      fax :' — 소문자 'fax'를 이름표로 몰라 전화·팩스 둘 다 빔."""
    from quantdocs.fill import fill_hwpx

    src = _mini_hwpx(tmp_path / "s.hwpx", _tbl([[_c(0, 0, "연 락 처"), _c(1, 0, " 전화 :                        fax :          ")]]))
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "전화번호": "033-000-0000", "팩스번호": "033-000-0001"}))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert "033-000-0000" in text and "033-000-0001" in text, text


def test_count_column_not_filled_with_label_keyword(tmp_path: Path):
    """11/13 사용자 지적(수행경험(실적) 표 '구분 | 건수 | 총 계약금액 | 비고'): 구분 칸 '최근 3년간 홈페이지(SW·HW) 유지관리 … 실적'의
    '홈페이지' 낱말만 보고 '건수' 칸에 누리집 주소를 넣음 — 머리글이 건수·금액이면 그런 값은 안 넣음. 일반 표 '홈페이지 | __'는 그대로."""
    from quantdocs.fill import fill_hwpx

    body = _tbl([[_c(0, 0, "구분"), _c(1, 0, "건수"), _c(2, 0, "총 계약금액"), _c(3, 0, "비고")],
                 [_c(0, 1, "최근 3년간 홈페이지(SW·HW) 유지관리 또는 개발(개편) 실적"), _c(1, 1, ""), _c(2, 1, ""), _c(3, 1, "")]]) \
        + _tbl([[_c(0, 0, "홈페이지"), _c(1, 0, "")]])
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "홈페이지": "https://ga.example"}))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert text.count("https://ga.example") == 1, text

def test_inline_fax_number_label(tmp_path: Path):
    """11/13 사용자 제보(별지 제1호 일반 현황 및 연혁): '연 락 처 | 전화번호:        팩스번호:' — 칸 안 이름표가 '팩스'만 있고
    '팩스번호'가 없어 전화만 들어가고 팩스는 빔."""
    from quantdocs.fill import fill_hwpx

    src = _mini_hwpx(tmp_path / "s.hwpx", _tbl([[_c(0, 0, "연 락 처"), _c(1, 0, "전화번호:                    팩스번호:          ")]]))
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "전화번호": "033-000-0000", "팩스번호": "033-000-0001"}))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert re.search(r"전화번호: 033-000-0000\s+팩스번호: 033-000-0001", text), text


def test_trustor_trustee_signature_fills_trustee_only(tmp_path: Path):
    """11/13 사용자 제보: 서명란 두 칸 '위탁자 / 주 소 : / 기관(회사)명 : / 대표자 성명 : (인)' · '수탁자 / …'에 같은 지일 주소가 들어가고
    기관명·대표자는 빔 — 위탁자(발주기관)는 비우고 수탁자(지일)만 주소·회사명·대표자."""
    from quantdocs.fill import fill_hwpx

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'

    def box(col, who):
        lines = [who, "주  소 : ", "기관(회사)명 : ", "대표자 성명 :                    (인)"]
        return (f'<hp:tc><hp:subList>{"".join(para(x) for x in lines)}</hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    src = _mini_hwpx(tmp_path / "s.hwpx", "<hp:p><hp:run><hp:tbl><hp:tr>" + box(0, "위탁자") + box(1, "수탁자") + "</hp:tr></hp:tbl></hp:run></hp:p>")
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선"}))
    out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    left, right = [re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<hp:tc>.*?</hp:tc>", out, re.S)]
    assert "강원 정선" not in left and "(주)가상" not in left and "홍길동" not in left, left
    assert "강원 정선" in right and "(주)가상" in right and re.search(r"대표자 성명 : 홍길동\s+\(인\)", right), right


def test_signer_name_rep_paren_label(tmp_path: Path):
    """11/16 사용자 지적: 서명 묶음 '주 소 : / 업 체 명 : / 성명(대표) :   (인) / 전화번호 :'에서 성명(대표)만 빔 —
    '성명$' 개인 칸 비움 규칙에 걸렸음. 괄호 안이 '대표'면 대표자 이름."""
    from quantdocs.fill import fill_hwpx

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = (para("주       소 :          ") + para("업  체  명 :          ")
            + para("성명(대표) :                    (인)") + para("전화번호 :          "))
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선"}))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert re.search(r"성명\(대표\) : 홍길동\s+\(인\)", text), text


def test_signer_line_company_and_rep_without_colon(tmp_path: Path):
    """11/16 사용자 지적: 쌍점 없는 서명 줄 '서 약 자 상 호          대표자          (인)'에서 상호·대표자가 빔."""
    from quantdocs.fill import fill_hwpx

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    for i, body in enumerate([para("서 약 자 상 호                    대표자                    (인)"),
                              '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>서 약 자 상 호</hp:t><hp:tab width="8000"/>'
                              '<hp:t>대표자</hp:t><hp:tab width="8000"/><hp:t>(인)</hp:t></hp:run></hp:p>']):
        fill_hwpx(_mini_hwpx(tmp_path / f"s{i}.hwpx", body), tmp_path / f"o{i}.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
        text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / f"o{i}.hwpx").read("Contents/section0.xml").decode())
        assert re.search(r"상 호  \(주\)가상\s*대표자  홍길동\s*\(인\)", text), (i, text)


def test_company_label_gieopmyeong(tmp_path: Path):
    """12/29 사용자 제보: '기 업 명:' 서명 묶음과 '서 약 자   기업명 … 대표자 … (인)' 줄이 빔 — '기업명'도 업체명과 같은 이름표."""
    from quantdocs.fill import fill_hwpx

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    info = {"회사명": "(주)가상", "대표자": "홍길동"}
    for i, (body, want) in enumerate([
            (para("                           기 업 명: ") + para("                           대 표 자:         (인)"), r"기 업 명: \(주\)가상"),
            (para("기업명:"), r"기업명: ?\(주\)가상"),
            (para("서 약 자   기업명              대표자          (인)"), r"기업명  \(주\)가상\s*대표자  홍길동\s*\(인\)")]):
        fill_hwpx(_mini_hwpx(tmp_path / f"s{i}.hwpx", body), tmp_path / f"o{i}.hwpx", vault.Vault({}, info=info))
        text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / f"o{i}.hwpx").read("Contents/section0.xml").decode())
        assert re.search(want, text), (i, text)


def test_pledge_signer_value_after_colon(tmp_path: Path):
    """11/13 사용자 지적: 보안 서약서 서약자 '직 위 :' / '성 명 : (인)'이 한 문단(줄바꿈)이면 '직 위 대표이사 :'처럼 ':' 앞에 들어가고
    성명은 비었음 — ':'가 있으면 값은 늘 ':' 오른쪽."""
    from quantdocs.fill import fill_hwpx

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = (para("서 약 자") + para("업   체   명 :          ")
            + '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>직          위   :          </hp:t><hp:lineBreak/>'
              '<hp:t>성          명   :                    (인)</hp:t></hp:run></hp:p>')
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert re.search(r"직\s+위\s+: 대표이사", text) and re.search(r"성\s+명\s+: 홍길동\s+\(인\)", text), text


def test_busan_upcycle_signer_lines_strike_and_corp_register(tmp_path: Path):
    """11/13 사용자 지적(부산 업사이클센터 R26BK01809556): ① '회사명 / 대표자 :   (인)'에 회사명만 ② '업 체 명 :  (대표사)'가 빔
    ③ 일반현황 '주소' 빈 칸 글자 모양의 취소선이 값에 그대로 ④ 신용평가 등급확인서 '법인등기부등본 (주민등록번호)'가 빔('주민' 칸 비움 규칙에 걸림)."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="LEFT"/></hh:paraPr></hh:paraProperties>'
              '<hh:charProperties itemCnt="2"><hh:charPr id="0" height="1000"></hh:charPr>'
              '<hh:charPr id="9" height="1000"><hh:strikeout shape="SOLID" color="#000000"/></hh:charPr></hh:charProperties></hh:head>')

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'

    def cell(col, row, inner):
        return (f'<hp:tc><hp:subList>{inner}</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/>'
                '<hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    tbl = ('<hp:p><hp:run><hp:tbl><hp:tr>' + cell(0, 0, para("주    소"))
           + cell(1, 0, '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="9"/></hp:p>') + '</hp:tr><hp:tr>'
           + cell(0, 1, para("법인등기부등본") + para("(주민등록번호)")) + cell(1, 1, para("")) + '</hp:tr></hp:tbl></hp:run></hp:p>')
    body = para("회사명 / 대표자 :          (인)") + para("          업 체 명 :  (대표사)                  ") + para("          대 표 자 : ") + tbl
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선",
                                                              "법인등록번호": "110111-1234567"}))
    zo = zipfile.ZipFile(tmp_path / "o.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    text = re.sub(r"<[^>]+>", "", out)
    assert "회사명 / 대표자 : (주)가상 / 홍길동" in text
    assert "          업 체 명 : (주)가상 (대표사)" in text  # 들여쓰기 그대로, (대표사) 앞에
    assert "110111-1234567" in text
    cid = re.search(r'charPrIDRef="(\d+)"><hp:t>강원 정선', out).group(1)
    assert 'shape="SOLID"' not in re.search(rf'<hh:charPr id="{cid}".*?</hh:charPr>', head, re.S).group(0)


def test_form_staff_rows_plain_points_per_grade(tmp_path: Path):
    """11/13 사용자 지적(부산 업사이클센터 자기평가표): '기술능력(6점) | 상한점수 6점 / 기술인력보유현황 | 특급기술자 | 1.0점 …'(비고 '명 × 점 = 점')
    — '/인'·'각' 없이 점수만이라 1인당 점수로 못 읽어 화면 기술인력 칸이 안 나왔음."""
    from quantdocs.fill import Cell
    from quantdocs.selfscore import read_form

    def c(row, col, text, rowspan=1, colspan=1):
        return Cell(0, 0, row, col, colspan, text, rowspan)
    cells = [c(0, 0, "항 목"), c(0, 1, "세 부 항 목", colspan=4), c(0, 5, "배 점"), c(0, 6, "평 점"), c(0, 7, "비 고"),
             c(1, 0, "기술능력(6점)", rowspan=5), c(1, 1, "상한점수", colspan=4), c(1, 5, "6점"), c(1, 6, ""), c(1, 7, "")]
    for i, (g, p) in enumerate((("특급기술자", "1.0점"), ("고급기술자", "0.8점"), ("중급기술자", "0.6점"), ("초급기술자", "0.4점"))):
        r = 2 + i
        if i == 0:
            cells.append(c(r, 1, "기술인력보유현황", rowspan=4))
        cells += [c(r, 2, g, colspan=3), c(r, 5, p), c(r, 6, ""), c(r, 7, "  명 × 점 =  점")]
    row = next(r for r in read_form(cells) if r.crit is not None and r.crit.kind == "staff")
    assert row.crit.per_grade == {"특급": 1.0, "고급": 0.8, "중급": 0.6, "초급": 0.4} and row.points == 6.0

def test_center_aligned_sign_block_keeps_label_positions(tmp_path: Path):
    """11/13 사용자 지적: 가운데 정렬 서명 묶음('업 체 명 : / 주    소 : / 대 표 자 :  (인)' — 원본은 줄마다 빈칸까지 같은 길이라 이름표가
    같은 자리)에 값을 넣자 줄 길이가 달라져 줄마다 다르게 밀림. (11/16 사용자 지적: 그래도 '주 소:' 줄만 ':'가 어긋남 — 값 너비 어림 탓)
    → 묶음 줄 모두 같은 왼쪽 정렬 사본(왼쪽 여백 = 원래 줄 시작 자리)으로: 이름표·':'·값 시작이 줄마다 같은 자리, 긴 값 둘째 줄도 같은 모양."""
    from quantdocs.fill import _cjk_width, fill_hwpx

    header = ('<hh:head><hh:paraProperties itemCnt="1"><hh:paraPr id="57"><hh:align horizontal="CENTER"/>'
              '<hh:margin><hc:intent value="0"/><hc:left value="1000"/><hc:right value="500"/></hh:margin></hh:paraPr></hh:paraProperties>'
              '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1200"></hh:charPr></hh:charProperties></hh:head>')
    sec = '<hp:secPr><hp:pagePr width="59528" height="84188"><hp:margin left="8504" right="8504" top="5668" bottom="4252"/></hp:pagePr></hp:secPr>'

    def para(t):
        return f'<hp:p paraPrIDRef="57"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    orig = ["        업 체 명 :                    ", "        주    소 :                    ", "        대 표 자 :              (인)"]
    body = f'<hp:p paraPrIDRef="57"><hp:run charPrIDRef="0">{sec}<hp:t>20  년    월    일</hp:t></hp:run></hp:p>' + "".join(para(x) for x in orig)
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동",
                                                              "주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)"}))
    zo = zipfile.ZipFile(tmp_path / "o.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    paras = re.findall(r'<hp:p paraPrIDRef="(\d+)">(.*?)</hp:p>', out, re.S)
    assert paras[0][0] == "57"  # 날짜 줄 그대로
    ids = {pid for pid, _x in paras[1:]}
    assert len(ids) == 1 and "57" not in ids  # 묶음 줄 모두 같은 새 문단 모양
    new = re.search(rf'<hh:paraPr id="{ids.pop()}".*?</hh:paraPr>', head, re.S).group(0)
    assert 'horizontal="LEFT"' in new and '<hc:intent value="0"/>' in new
    left = int(re.search(r'<hc:left value="(\d+)"', new).group(1))
    area = 59528 - 8504 * 2 - 1500
    want = 1000 + (area - _cjk_width(orig[0], 1200)) / 2  # 원래 가운데 정렬에서 줄이 시작하던 자리
    assert abs(left - want) < 700
    lines = ["".join(re.findall(r"<hp:t>(.*?)</hp:t>", x, re.S)) for _p, x in paras[1:]]
    assert len(lines) == 4 and "강원특별자치도" in lines[1] and "64(공장1층)" in lines[2]
    colon = [_cjk_width(ln[:ln.index(":")], 1200) for ln in (lines[0], lines[1], lines[3])]
    assert max(colon) - min(colon) < 100  # 원본처럼 이름표 앞부분 너비가 같아 ':' 자리가 같음
    # 둘째 줄 앞은 같은 너비 빈칸 — 한글 자리는 빈칸 둘(11/23, 예전 전각 빈칸은 한글에서 좁게 찍혔음)
    assert "\u3000" not in lines[2] and re.match(r" {6,}무릉2로", lines[2])


def test_center_sign_block_colons_stay_in_one_column(tmp_path: Path):
    """11/16 사용자 지적: '기본 서식의 ':' 위치를 절대 옮기지 마' — 가운데 정렬 서명 묶음에서 '대 표 자:  (인)' 줄만 ':'가 왼쪽으로 1.5글자 밀림
    (빈칸·'(인)' 너비 어림이 줄마다 달라 묶음에서 떨어져 나감). 같은 묶음 줄은 ':' 자리가 하나로 — 이름표 길이·값 길이와 상관없이."""
    from quantdocs.fill import _cjk_width, _prefix_width, fill_hwpx

    header = ('<hh:head><hh:paraProperties itemCnt="1"><hh:paraPr id="57"><hh:align horizontal="CENTER"/>'
              '<hh:margin><hc:intent value="0"/><hc:left value="0"/><hc:right value="0"/></hh:margin></hh:paraPr></hh:paraProperties>'
              '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1200"></hh:charPr></hh:charProperties></hh:head>')
    sec = '<hp:secPr><hp:pagePr width="59528" height="84188"><hp:margin left="8504" right="8504" top="5668" bottom="4252"/></hp:pagePr></hp:secPr>'
    para = lambda t: f'<hp:p paraPrIDRef="57"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    orig = ["주      소:                    ", "업 체 명:                    ", "대 표 자:                     (인)   "]
    body = f'<hp:p paraPrIDRef="57"><hp:run charPrIDRef="0">{sec}<hp:t>20  년    월    일</hp:t></hp:run></hp:p>' + "".join(para(x) for x in orig)
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동",
                                                              "주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)"}))
    zo = zipfile.ZipFile(tmp_path / "o.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    xs = []
    for pid, inner in re.findall(r'<hp:p paraPrIDRef="(\d+)">(.*?)</hp:p>', out, re.S)[1:]:
        text = "".join(re.findall(r"<hp:t>(.*?)</hp:t>", inner, re.S))
        if ":" not in text:
            continue
        left = int(re.search(r'<hc:left value="(\d+)"', re.search(rf'<hh:paraPr id="{pid}".*?</hh:paraPr>', head, re.S).group(0)).group(1))
        xs.append(left + _cjk_width(text[:text.index(":") + 1].replace("\u3000", "가"), 1200))
    assert len(xs) == 3 and max(xs) - min(xs) < 300, xs  # ':' 세 줄이 한 자리(어림 차이 빈칸 반 칸 안)



def test_center_sign_block_colons_mixed_paragraph_shapes(tmp_path: Path):
    """11/16 사용자 지적(두 번째): 고친 뒤에도 '대 표 자:' 줄만 ':'가 어긋남 — 그 줄만 문단 모양(왼쪽 여백)이 다르면 묶음에서 빠졌음.
    문단 모양이 달라도 잇달아 놓인 가운데 정렬 줄은 ':'가 한 자리."""
    from quantdocs.fill import _cjk_width, _prefix_width, fill_hwpx

    header = ('<hh:head><hh:paraProperties itemCnt="2"><hh:paraPr id="57"><hh:align horizontal="CENTER"/>'
              '<hh:margin><hc:intent value="0"/><hc:left value="0"/><hc:right value="0"/></hh:margin></hh:paraPr>'
              '<hh:paraPr id="58"><hh:align horizontal="CENTER"/>'
              '<hh:margin><hc:intent value="0"/><hc:left value="1200"/><hc:right value="0"/></hh:margin></hh:paraPr></hh:paraProperties>'
              '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1200"></hh:charPr></hh:charProperties></hh:head>')
    sec = '<hp:secPr><hp:pagePr width="59528" height="84188"><hp:margin left="8504" right="8504" top="5668" bottom="4252"/></hp:pagePr></hp:secPr>'
    para = lambda t: f'<hp:p paraPrIDRef="57"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    orig = ["주      소:                    ", "업 체 명:                    ", "대 표 자:                     (인)   "]
    body = f'<hp:p paraPrIDRef="57"><hp:run charPrIDRef="0">{sec}<hp:t>20  년    월    일</hp:t></hp:run></hp:p>' + para(orig[0]) + para(orig[1]) + para(orig[2]).replace('paraPrIDRef="57"', 'paraPrIDRef="58"')
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동",
                                                              "주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)"}))
    zo = zipfile.ZipFile(tmp_path / "o.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    xs = []
    for pid, inner in re.findall(r'<hp:p paraPrIDRef="(\d+)">(.*?)</hp:p>', out, re.S)[1:]:
        text = "".join(re.findall(r"<hp:t>(.*?)</hp:t>", inner, re.S))
        if ":" not in text:
            continue
        left = int(re.search(r'<hc:left value="(\d+)"', re.search(rf'<hh:paraPr id="{pid}".*?</hh:paraPr>', head, re.S).group(0)).group(1))
        xs.append(left + _cjk_width(text[:text.index(":") + 1].replace("\u3000", "가"), 1200))
    assert len(xs) == 3 and max(xs) - min(xs) < 300, xs  # ':' 세 줄이 한 자리(어림 차이 빈칸 반 칸 안)


def test_space_width_follows_char_ratio():
    """11/16 사용자 파일(제천 서명 묶음 '주 소: / 업 체 명: / 대 표 자: (인)'): 글자 장평 90%인데 빈칸은 100%로 셈 —
    앞 빈칸이 27개인 '대 표 자:' 줄만 한글에서 ':'가 약 1,500(1글자) 왼쪽. 빈칸 너비에도 장평을 곱함."""
    from quantdocs.fill import _Chars
    head = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="570" height="1500" useFontSpace="0">'
            '<hh:ratio hangul="90" latin="90"/><hh:spacing hangul="0" latin="0"/></hh:charPr></hh:charProperties></hh:head>')
    ch = _Chars(head)
    assert abs(ch.char_width("570", " ") - 1500 * 0.5 * 0.9) < 1


def test_applicant_seal_line_and_right_aligned_outlier(tmp_path: Path):
    """11/13 사용자 제보(운리단길): ① 입찰참가신청서 표 밖 '신청인(대표사)          (인)'에 대표자 이름이 빠짐(쌍점 없는 서명 줄 규칙에 신청인이 없었음)
    ② 위임장 '소 속 (업체명)' 칸만 원본 문단이 오른쪽 정렬이라 '(주)지일'이 오른쪽으로 치우침 — 같은 표 다른 값 칸이 가운데면 가운데로."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:paraProperties itemCnt="2"><hh:paraPr id="0"><hh:align horizontal="CENTER"/></hh:paraPr>'
              '<hh:paraPr id="5"><hh:align horizontal="RIGHT"/></hh:paraPr></hh:paraProperties>'
              '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
    right = ('<hp:tc><hp:subList><hp:p paraPrIDRef="5"><hp:run charPrIDRef="0"><hp:t></hp:t></hp:run></hp:p></hp:subList>'
             '<hp:cellAddr colAddr="1" rowAddr="2"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    body = _tbl([[_c(0, 0, "대 표 자"), _c(1, 0, "")], [_c(0, 1, "주 소"), _c(1, 1, "")], [_c(0, 2, "소 속 (업체명)"), right]]) \
        + '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>            신청인(대표사)                (인)</hp:t></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선"}))
    zo = zipfile.ZipFile(tmp_path / "o.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    text = re.sub(r"<[^>]+>", "", out).replace("", "").replace("", "")
    assert re.search(r"신청인\(대표사\)\s+홍길동\s+\(인\)", text)
    pid = re.search(r'paraPrIDRef="(\d+)"(?:(?!paraPrIDRef).)*?\(주\)가상', out, re.S).group(1)
    assert 'horizontal="CENTER"' in re.search(rf'<hh:paraPr id="{pid}".*?</hh:paraPr>', head, re.S).group(0)


def test_track_table_contract_name_head():
    """11/13 사용자 제보: 별지서식 3 유사사업실적 표 머리가 '①계약명'이라 실적 표로 못 알아봐 통째로 빔 →
    계약명 = 사업명, ③수행내용 = 분야, ④타사와 공동 프로젝트 수행여부 = '단독'(사용자 결정), ⑤증빙 번호(쪽 번호)·비고는 비움."""
    from quantdocs.fill import FillReport, _cells, _fill_tracks, _spans

    heads = ["연번", "①계약명", "사 업 기 간", "② 계약금액 (단위:천원)", "발주처", "③수행내용(간략)",
             "④타사와 공동 프로젝트 수행여부", "⑤ 증빙 번호", "비고"]
    rows = [[_sz_cell(i, 0, h, 2000, 1500) for i, h in enumerate(heads)],
            [_sz_cell(i, 1, "", 2000, 1500) for i in range(len(heads))]]
    xml = '<hp:tbl rowCnt="2" colCnt="9">' + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    tracks = [{"사업명": "가상 전시관 조성", "계약금액(원)": 300_000_000, "발주기관": "가상시", "분야": "전시·체험",
               "증빙 파일 이름": "가상.pdf"}]
    rep = FillReport("x")
    vals = {c.col: l for c, l, _ in _fill_tracks(xml, _cells(xml, _spans(xml, "tbl")[0]), tracks, rep)}
    assert rep.rows == 1
    assert vals[1] == ["가상 전시관 조성"] and vals[4] == ["가상시"] and vals[5] == ["전시·", "체험"] and vals[6] == ["단독"]
    assert 7 not in vals and 8 not in vals  # 증빙 번호·비고는 담당자가


def test_checklist_table_headers_block_company_values(tmp_path: Path):
    """11/13 사용자 요청: 보안 점검표 '항목 | 적용 | 부분적용 | 미적용 | 해당없음'의 '- 인터넷 전화 보안' 줄 '적용' 칸에 지일 전화번호가 들어감 —
    낱말('전화')만 보지 말고 표 머리글을 먼저 봄: 점검 머리글 아래 열과 목록 줄 항목('- …')엔 회사 정보를 안 넣음. 보통 표는 그대로."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "전화번호": "099-111-2222"})
    body = (_tbl([[_c(0, 0, "항    목"), _c(1, 0, "적용"), _c(2, 0, "해당없음")],
                  [_c(0, 1, " - 인터넷 전화 보안"), _c(1, 1, ""), _c(2, 1, "")],
                  [_c(0, 2, "전화"), _c(1, 2, ""), _c(2, 2, "")]])
            + _tbl([[_c(0, 0, "상호"), _c(1, 0, "")], [_c(0, 1, "전화"), _c(1, 1, "")]]))
    fill_hwpx(_mini_hwpx(tmp_path / "k.hwpx", body), tmp_path / "ko.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "ko.hwpx").read("Contents/section0.xml").decode()
    assert out.count("099-111-2222") == 1 and "(주)가상" in out  # 보통 표의 전화 칸에만

def test_subcontract_self_check_fills_contractor_side_only(tmp_path: Path):
    """11/13 사용자 결정(2번): 하도급계약의 적정성 판단 자기평가표 — 지일 = 수급인이라 왼쪽(사업명 = 공고명, 수급인 = 회사명 + 전화)만,
    하수급인(하도급 받는 다른 회사) 쪽 '(전화) :'·사업명은 비움(예전엔 하수급인 전화 칸에 지일 번호가 들어감)."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "전화번호": "033-111-2222"})
    body = _tbl([[_c(0, 0, " 수급인 관련 사항", 3), _c(3, 0, " 하수급인 관련 사항", 3)],
                 [_c(0, 1, "사 업 명"), _c(1, 1, "", 2), _c(3, 1, "하 도 급 사 업 명"), _c(5, 1, "")],
                 [_c(0, 2, "수 급 인"), _c(1, 2, " (전화)", 2), _c(3, 2, "하수급인"), _c(5, 2, " (전화) :")]])
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "so.hwpx", v, title="가상 전시관 조성")
    out = zipfile.ZipFile(tmp_path / "so.hwpx").read("Contents/section0.xml").decode()
    text = re.sub(r"<[^>]+>", "|", out).replace("", "").replace("", "")
    assert "가상 전시관 조성" in text and re.search(r"\(주\)가상\s+\(전화\) 033-111-2222", text), text
    assert text.count("033-111-2222") == 1 and "(전화) :|" in text  # 하수급인 전화 칸은 그대로 빔


def test_subcontract_application_party_rows(tmp_path: Path):
    """11/13 사용자 제보: 하도급 계약 승인신청서 '하도급 거래 계약 당사자' — 수급인 '상호' 칸(이름표·값 한 칸, 오른쪽은 '대표자 :' 칸)은
    이름표 뒤에, '사업자등록번호'는 아래 빈 줄에(사용자 요청), 세로로 묶은 '하수급인'·'재하수급인' 줄은 비움, '신청인 | (서명 또는 인)' = 회사명 + 대표자."""
    from quantdocs.fill import fill_hwpx

    def c2(col, row, text, cs=1, rs=1):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{cs}" rowSpan="{rs}"/></hp:tc>')
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "사업자등록번호": "123-45-67890", "주소": "가상시 가상로 1"})
    rows = []
    for i, who in enumerate(("수급인 (공동수급체 구성원)", "하수급인", "재하수급인")):
        r = 2 * i
        rows.append([c2(0, r, who, 1, 2), c2(1, r, "상호"), c2(2, r, "대표자 :      ")])
        rows.append([c2(1, r + 1, "사업자등록번호"), c2(2, r + 1, "소재지 :      ")])
    rows.append([c2(0, 6, "신청인       "), c2(1, 6, " (서명 또는 인)", 2)])
    fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", _tbl(rows)), tmp_path / "ao.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "ao.hwpx").read("Contents/section0.xml").decode()
    text = re.sub(r"<[^>]+>", "|", out).replace("", "").replace("", "")
    assert "상호   (주)가상" in text and re.search(r"사업자등록번호\|+123-45-67890", text), text
    assert text.count("홍길동") == 2 and text.count("가상시 가상로 1") == 1  # 수급인 대표자 + 신청인, 하수급인 줄은 비움
    assert re.search(r"\(주\)가상 대표자 홍길동\s+\(서명 또는 인\)", text)

def test_placeholder_signer_line_without_colon(tmp_path: Path):
    """11/13 사용자 요청: 예시 답('○○○회사 대표 ○○○')이 미리 적힌 서명 줄 '서 약 자 : ○○○회사    대표 ○○○ (서명 또는 날인)'도
    회사명·대표자로 바꿈(대표 뒤 쌍점 없음). 회사 자리표시가 없는 봉투 예시 '대표이사 ○○○ (인)'은 그대로."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    body = ('<hp:p><hp:run charPrIDRef="0"><hp:t>서 약 자 : ○○○회사     대표 ○○○ (서명 또는 날인)</hp:t></hp:run></hp:p>'
            '<hp:p><hp:run charPrIDRef="0"><hp:t>대표이사 ○○○     (인)</hp:t></hp:run></hp:p>')
    fill_hwpx(_mini_hwpx(tmp_path / "o.hwpx", body), tmp_path / "oo.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "oo.hwpx").read("Contents/section0.xml").decode()
    text = re.sub(r"<[^>]+>", "", out).replace("", "").replace("", "")
    assert re.search(r"서 약 자 : \(주\)가상\s+대표 홍길동 \(서명 또는 날인\)", text), text
    assert "○○○회사" not in text and "대표이사 ○○○     (인)" in text


def test_placeholder_signer_ascii_o_and_title_blank(tmp_path: Path):
    """11/13 사용자 요청: 별지서식 24 근로자 권리보호 이행 서약서 — 서명 줄 자리표시가 영문 'o o o'(띄어 씀)인 것도 회사명·대표자로,
    본문 '당사는 서울특별시에서 시행하는            계약업체로서'의 빈칸 = 공고명."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    body = ('<hp:p><hp:run charPrIDRef="0"><hp:t>당사는 서울특별시에서 시행하는            </hp:t></hp:run>'
            '<hp:run charPrIDRef="0"><hp:t> 계약업체로서 근로자의 권리보호를 위해</hp:t></hp:run></hp:p>'
            '<hp:p><hp:run charPrIDRef="0"><hp:t>서약자 : o o o 회사 대표 o o o (서명 또는 날인)</hp:t></hp:run></hp:p>')
    fill_hwpx(_mini_hwpx(tmp_path / "w.hwpx", body), tmp_path / "wo.hwpx", v, title="가상 사업")
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "wo.hwpx").read("Contents/section0.xml").decode())
    text = text.replace("", "").replace("", "")
    assert "시행하는 가상 사업" in text and "계약업체로서" in text, text
    assert re.search(r"서약자 : \(주\)가상\s+대표 홍길동 \(서명 또는 날인\)", text), text


def test_placeholder_signer_digit_zero(tmp_path: Path):
    """11/13 사용자 지적: '서약자 : 00회사 대표 000(인)' — 자리표시가 숫자 0이라 그대로 남음. 0도 자리표시 글자, '(인)'이 붙어 있으면 이름 뒤 한 칸."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    body = '<hp:p><hp:run charPrIDRef="0"><hp:t>서약자 : 00회사  대표 000(인)</hp:t></hp:run></hp:p>'
    fill_hwpx(_mini_hwpx(tmp_path / "z.hwpx", body), tmp_path / "zo.hwpx", v)
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "zo.hwpx").read("Contents/section0.xml").decode())
    assert re.search(r"서약자 : \(주\)가상\s+대표 홍길동 \(인\)", text), text

def test_staff_grade_rows_and_note_filled(tmp_path: Path):
    """11/13 사용자 요청(부산 업사이클센터 자기평가표): 상한점수 줄의 합계(2.6)만 들어가고 등급 줄 평점 칸·비고 '명 × 점 = 점'은 빔 —
    등급별 사람 수대로 '1.0' · '1명 × 1.0점 = 1.0점', 없는 등급은 0명."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                           f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "항 목"), c(1, 0, "세 부 항 목", 4), c(5, 0, "배 점"), c(6, 0, "평 점"), c(7, 0, "비 고")],
            [c(0, 1, "기술능력(6점)", 1, 5), c(1, 1, "상한점수", 4), c(5, 1, "6점"), c(6, 1, ""), c(7, 1, "")]]
    for i, (g, p) in enumerate((("특급기술자", "1.0점"), ("고급기술자", "0.8점"), ("중급기술자", "0.6점"), ("초급기술자", "0.4점"))):
        r = 2 + i
        rows.append(([c(1, r, "기술인력보유현황", 1, 4)] if i == 0 else []) + [c(2, r, g, 3), c(5, r, p), c(6, r, ""), c(7, r, "  명 × 점 =  점")])
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    v = vault.Vault({}, info={"회사명": "(주)가상"})
    v.staff = [{"이름": "가", "입사일": "2010-01-01", "등급": "특급"}, {"이름": "나", "입사일": "2010-01-01", "등급": "중급"},
               {"이름": "다", "입사일": "2010-01-01", "등급": "중급"}, {"이름": "라", "입사일": "2010-01-01", "등급": "초급"}]
    fill_hwpx(src, tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 13)))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", sec))
    assert "6점|2.6|" in text  # 상한점수 줄 합계 그대로
    for line in ("1.0점|1.0|1명 × 1.0점 = 1.0점", "0.8점|0.0|0명 × 0.8점 = 0.0점",
                 "0.6점|1.2|2명 × 0.6점 = 1.2점", "0.4점|0.4|1명 × 0.4점 = 0.4점"):
        assert line in text, (line, text)


def test_multi_grade_row_and_cap_with_floor(tmp_path: Path):
    """11/16 사용자 제보(국립청주박물관 디지털문화관 자기평가표): '기술사 또는 특급기술자 | 0.5점/인' 줄을 첫 등급(기술사)으로만 읽어
    특급 직원이 '등급 없음'으로 빠졌음 — 한 줄의 등급 모두 같은 점수. 상한 줄 배점 칸 '3점 (최저 2.1점)'도 못 읽어 배점이 비었음."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore, read_form, staff_status, _cells, _spans

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList>' + "".join(f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{x}</hp:t></hp:run></hp:p>' for x in t.split("\n"))
                                           + f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "항 목"), c(1, 0, "세 부 항 목", 4), c(5, 0, "배 점"), c(6, 0, "평 점"), c(7, 0, "비 고")]]
    for i, (g, p) in enumerate((("기술사 또는 특급기술자", "0.5점/인"), ("박사학위자 또는 고급기술자", "0.4점/인"),
                                ("중급기술자", "0.3점/인"), ("석사학위자 또는 초급기술자", "0.2점/인"), ("상 한 점 수", "3점\n(최저 2.1점)"))):
        r = 1 + i
        rows.append(([c(0, r, "기술\n능력", 1, 5)] if i == 0 else []) + [c(1, r, g, 4), c(5, r, p), c(6, r, ""), c(7, r, "")])
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    xml = zipfile.ZipFile(src).read("Contents/section0.xml").decode()
    row = next(r for t in _spans(xml, "tbl") for r in read_form(_cells(xml, t)) if r.crit is not None)
    assert row.points == 3.0
    assert row.crit.per_grade == {"기술사": 0.5, "특급": 0.5, "고급": 0.4, "중급": 0.3, "초급": 0.2}
    v = vault.Vault({}, info={"회사명": "(주)가상"})
    v.staff = [{"이름": "가", "입사일": "2010-01-01", "등급": "특급"}, {"이름": "나", "입사일": "2010-01-01", "등급": "고급"}]
    assert all(p["counted"] for p in staff_status(row.crit, v, _dt.date(2026, 11, 16)))
    fill_hwpx(src, tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 16)))
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "0.5점/인|0.5|" in text and "0.4점/인|0.4|" in text, text  # 특급 1명 × 0.5, 고급 1명 × 0.4
    assert "(최저 2.1점)|2.1|" in text, text  # 0.9점 → 최저 2.1점


def test_staff_headcount_times_coefficient_points(tmp_path: Path):
    """12/31 사용자 제보(서울갤러리 키즈라운지): 배점 '1 (인원*계수)', 등급 '10년 이상 또는 기술사 또는 특급기술자' —
    1인당 점수로 못 읽어 화면 기술인력 고르기 칸이 안 떴음."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore, form_staff_grades

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList>' + "".join(f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{x}</hp:t></hp:run></hp:p>' for x in t.split("\n"))
                                           + f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    grades = ("10년 이상\n또는\n기술사 또는 특급기술자", "5년 이상 ~ 10년 미만\n또는\n고급기술자",
              "3년 이상 -5년 미만\n또는\n중급기술자", "3년 미만\n또는\n초급기술자")
    want = {"기술사": 1.0, "특급": 1.0, "고급": 0.75, "중급": 0.5, "초급": 0.25}
    v = vault.Vault({}, info={"회사명": "(주)가상"})
    v.staff = [{"이름": n, "입사일": "2010-01-01", "등급": g} for n, g in (("가", "특급"), ("나", "고급"), ("다", "초급"))]
    cases = (("배 점", "평 점", True), ("배 점", "평 점", False), ("가", "나", False))  # 마지막 = 머리를 못 알아보는 표
    for n, (h1, h2, cap_inside) in enumerate(cases):
        rows = [[c(0, 0, "평가항목"), c(1, 0, "세부항목"), c(2, 0, "평가기준"), c(3, 0, h1), c(4, 0, h2), c(5, 0, "비 고")]]
        for i, (g, p) in enumerate(zip(grades, ("1", "0.75", "0.5", "0.25"))):
            head = [c(0, 1, "보유인력\n규모 및\n전문성", 1, 5 if cap_inside else 4), c(1, 1, "경력 또는 자격", 1, 4)] if i == 0 else []
            rows.append(head + [c(2, 1 + i, g), c(3, 1 + i, p + "\n(인원*계수)"), c(4, 1 + i, ""), c(5, 1 + i, "")])
        rows.append([c(1 if cap_inside else 0, 5, "상 한 점 수", 2 if cap_inside else 3), c(3, 5, "3"), c(4, 5, ""), c(5, 5, "")])
        src = _mini_hwpx(tmp_path / f"s{n}.hwpx", _tbl(rows))
        assert form_staff_grades([src])[0] == want, cases[n]
        if h1 != "배 점":
            continue
        fill_hwpx(src, tmp_path / f"o{n}.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 12, 31)))
        xml = zipfile.ZipFile(tmp_path / f"o{n}.hwpx").read("Contents/section0.xml").decode()
        text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", xml))
        for part in ("1|(인원*계수)|1.0|", "0.75|(인원*계수)|0.75|", "0.5|(인원*계수)|0.0|", "0.25|(인원*계수)|0.25|"):
            assert part in text, (cases[n], part, text)
        if cap_inside:  # 화면 모양 — 왼쪽 합친 칸이 상한 줄까지 덮음
            assert "상 한 점 수|3|2|" in text, text


def test_staff_merged_score_cell_not_overwritten_by_grade(tmp_path: Path):
    """11/16 사용자 제보(서식 6 사업수행능력 자기 평가표): 기술인력 평점 칸이 기술사~초급·상한 줄을 세로로 합친 칸 하나인데
    등급 줄 칸으로도 잡혀 항목 점수(5.4)를 '기술사 0명 = 0.0'으로 덮어썼음 — 등급 줄 칸은 그 줄 하나만 차지하는 칸만."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList>' + "".join(f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{x}</hp:t></hp:run></hp:p>' for x in t.split("\n"))
                                           + f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "항 목"), c(1, 0, "세 부 항 목", 3), c(4, 0, "배 점"), c(5, 0, "평 점"), c(6, 0, "비 고")]]
    for i, (g, p) in enumerate((("기술사", "1.0/인"), ("특급기술자", "0.8/인"), ("고급기술자", "0.6/인"),
                                ("중급기술자", "0.4/인"), ("초급기술자", "0.2/인"), ("상한 점수", "6.0"))):
        head = [c(0, 1, "기술인력", 1, 6), c(1, 1, "전시분야\n전문인력", 1, 6)] if i == 0 else []
        tail = [c(5, 1, "", 1, 6), c(6, 1, "※ 평점 = 기술자수 × 해당 배점\n- 최고 6점\n- 미보유 시 4.2점", 1, 6)] if i == 0 else []
        rows.append(head + [c(2, 1 + i, g, 2), c(4, 1 + i, p)] + tail)
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    v = vault.Vault({}, info={"회사명": "(주)가상"})
    v.staff = [{"이름": n, "입사일": "2010-01-01", "등급": g} for n, g in
               (("가", "특급"), ("나", "특급"), ("다", "특급"), ("라", "고급"), ("마", "고급"), ("바", "고급"), ("사", "고급"),
                ("아", "초급"), ("자", "초급"), ("차", "초급"))]
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 16)))
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "1.0/인|5.4|" in text, text  # 특급 3×0.8 + 고급 4×0.6 + 초급 3×0.2 = 5.4
    assert "|0.0|" not in text, text


def test_credit_score_also_in_cap_row(tmp_path: Path):
    """11/16 사용자 지적(국립청주박물관 자기평가표): 경영상태 '2.85점' 줄엔 2.85가 들어가는데 '상 한 점 수 | 3점 (최저 2.1점)' 평점 칸은 빔 —
    상한점수 줄 평점 칸에도 항목 점수, 합계는 한 번만 셈."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList>' + "".join(f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{x}</hp:t></hp:run></hp:p>' for x in t.split("\n"))
                                           + f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "항 목"), c(1, 0, "세 부 항 목", 3), c(4, 0, "배 점"), c(5, 0, "평 점")],
            [c(0, 1, "경영\n상태", 1, 4), c(1, 1, "회사채"), c(2, 1, "기업어음"), c(3, 1, "기업신용평가등급"), c(4, 1, ""), c(5, 1, "")]]
    for i, (a, b, p) in enumerate((("A+, A0, A-, BBB+, BBB0", "A2+, A20", "3.0점"), ("BBB-, BB+, BB0, BB-", "A3-, B+, B0", "2.85점"))):
        rows.append([c(1, 2 + i, a), c(2, 2 + i, b), c(3, 2 + i, a), c(4, 2 + i, p), c(5, 2 + i, "")])
    rows.append([c(1, 4, "상 한 점 수", 3), c(4, 4, "3점\n(최저 2.1점)"), c(5, 4, "")])
    rows.append([c(0, 5, "합 계", 4), c(5, 5, "")])
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 16)))
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "2.85점|2.85|" in text and "(최저 2.1점)|2.85|" in text, text
    assert "합 계|2.85|" in text, text  # 상한 칸 점수를 합계에 또 더하지 않음


def test_certificate_issuer_rows_left_blank(tmp_path: Path):
    """11/13 사용자 지적: 실적증명서 '증 명 서 발급기관'(세로로 합친 머리 칸) 줄의 '전화번호 :'에 지일 전화가 들어감 —
    증명서는 발주처가 적는 칸. 머리 칸이 덮는 줄은 모두 비움, 위 신청인 줄은 그대로 채움."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList>' + "".join(f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{x}</hp:t></hp:run></hp:p>' for x in t.split("\n"))
                                           + f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "신청인"), c(1, 0, "전화번호 :    "), c(2, 0, "상 호 :    ")],
            [c(0, 1, "증 명 서\n발급기관", 1, 3), c(1, 1, "위 사실을 증명함\n기 관 명 :            (인)", 2)],
            [c(1, 2, "발급부서 :", 2)],
            [c(1, 3, "전화번호 : "), c(2, 3, "담 당 자 :            (인)")]]
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "전화번호": "033-000-0000"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    first, rest = sec.split("증 명 서", 1)
    assert "(주)가상" in first and "033-000-0000" not in rest and "(주)가상" not in rest and "홍길동" not in rest, re.sub(r"<[^>]+>", "|", sec)


def test_no_forms_made_warns_why(tmp_path: Path):
    """11/13 사용자 요청(옛길박물관 R26BK01810510): 서식이 PDF 제안요청서에만 있고 다른 한글 첨부가 있으면 '한글 파일 필요'가 안 떠
    통합서식이 경고 없이 빠졌음 — 서식 머리가 든 한글 파일이 없으면 '한글 파일 필요', 서식을 하나도 못 만들면 늘 ⚠ 이유."""
    from types import SimpleNamespace
    from quantdocs import build

    p = lambda t: f'<hp:p><hp:run><hp:t>{t}</hp:t></hp:run></hp:p>'
    plain = _mini_hwpx(tmp_path / "과업내용서.hwpx", p("1. 과업 범위") + p("전시 설계 및 제작 설치"))
    forms = _mini_hwpx(tmp_path / "서식.hwpx", p("[서식 1]") + p("입찰참가신청서") + p("[서식 2]") + p("위임장"))
    f = lambda src: SimpleNamespace(source=src)
    rfp = tmp_path / "제안요청서.pdf"
    assert build._hwp_needed([f(rfp.name)], [rfp, plain], {}) is True        # 한글 첨부는 있어도 서식 머리가 없음
    assert build._hwp_needed([f(rfp.name)], [rfp, plain, forms], {}) is False
    assert build._hwp_needed([f(rfp.name)], [rfp, Path("옛한글.hwp")], {}) is False  # 변환 실패는 따로 알림
    assert build._hwp_needed([f(rfp.name)], [rfp, plain]) is False          # 잘라 볼 정보가 없으면 예전대로
    # 서식을 하나도 못 만들면 화면 경고·읽어보기 맨 위에 이유, 없는 파일 설명은 안 붙임
    warn: list[str] = []
    out = build.build([plain], vault.Vault({}, info={"회사명": "(주)가상"}), tmp_path / "o.zip", "가상", dt.date(2026, 11, 13), warnings=warn)
    assert any(w.startswith("⚠ 통합서식을 만들지 못함") for w in warn), warn
    # 12/01 사용자 요청: 준비표·읽어보기는 기본으로 안 만듦
    assert not {"공고별_준비표.xlsx", "읽어보기.txt"} & set(zipfile.ZipFile(out).namelist())
    out = build.build([plain], vault.Vault({}, info={"회사명": "(주)가상"}), tmp_path / "o2.zip", "가상", dt.date(2026, 11, 13), extras=True)
    readme = zipfile.ZipFile(out).read("읽어보기.txt").decode()
    assert readme.splitlines()[2].startswith("⚠ 통합서식을 만들지 못함") and "· 통합서식.hwpx" not in readme and "· 서식/" not in readme


def test_jecheon_notice_bond_rate_contact_company_and_bare_seal(tmp_path: Path):
    """11/13 사용자 지적(제천 어린이 과학체험공간 제안요청서): ① '입찰공고 | 제2026- 호' 빔 ② '○ 보증금율 :' 빔(서식에 '100분의 5', 사업예산 명시)
    ③ '연 락 처 | 회 사 / 휴대폰'의 회사 줄에 전화 ④ '회사명: | 대표자: (인)'에서 회사명이 대표자 칸에 들어감 ⑤ '서 약 자      인'(괄호 없는 인)에 이름 빠짐."""
    from quantdocs.fill import _text, fill_hwpx

    para = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'

    def cell(col, row, *paras):
        return (f'<hp:tc><hp:subList>{"".join(para(p) for p in paras)}</hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')

    tbl = lambda rows: '<hp:p><hp:run><hp:tbl>' + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + '</hp:tbl></hp:run></hp:p>'
    body = (tbl([[cell(0, 0, "입찰공고"), cell(1, 0, " 제2026-     호")],
                 [cell(0, 1, "납    부"), cell(1, 1, "○ 보증금율 :", "○ 보증금 납부방법 : ")],
                 [cell(0, 2, "납부면제 및 지급 확약"), cell(1, 2, "○ 본인은 낙찰금액의 100분의 5에 해당하는 입찰보증금을 현금으로 납부할 것을 확약합니다.")]])
            + tbl([[cell(0, 0, "대표자명"), cell(1, 0, "")], [cell(0, 1, "연 락 처"), cell(1, 1, "회  사", "휴대폰")]])
            + tbl([[cell(0, 0, "회사명:"), cell(1, 0, "대표자:             (인)")]])
            + para("서 약 자              인"))
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "전화번호": "033-111-2222"})
    fill_hwpx(_mini_hwpx(tmp_path / "j.hwpx", body), tmp_path / "jo.hwpx", v, title="가상 사업",
              g2b_no="R26BK00000001-000", basis=2_000_000_000)
    t = re.sub(r"\s+", " ", _text(zipfile.ZipFile(tmp_path / "jo.hwpx").read("Contents/section0.xml").decode()))
    assert "R26BK00000001-000" in t
    assert "보증금율 : 5%" in t and "보증금율 : 5% (" not in t
    assert re.search(r"회 사 033-111-2222 ?휴대폰", t)
    assert re.search(r"회사명: \(주\)가상 ?대표자: 홍길동", t)
    assert re.search(r"서 약 자 홍길동 +인", t)

def test_inline_paragraph_drops_tabs_pushed_by_values(tmp_path: Path):
    """11/13 사용자 지적: 입찰참가등록서류 표 밖 '전화번호 :  [탭 4개](이메일 :   )'에 값을 넣으면서 탭을 그대로 둬
    줄이 필요 이상 벌어져 이메일이 다음 줄로 넘어감 → 값으로 늘어난 너비만큼 탭을 뺌(원래 줄 길이 유지)."""
    from quantdocs.fill import fill_hwpx

    tab = lambda w: f'<hp:tab width="{w}" leader="0" type="1"/>'
    body = ('<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>      전화번호 :   '
            + tab(1496) + tab(4000) * 3 + '(이메일 :   )</hp:t></hp:run></hp:p>')
    v = vault.Vault({}, info={"회사명": "(주)가상", "전화번호": "031-566-7720", "이메일": "tongilil@naver.com"})
    fill_hwpx(_mini_hwpx(tmp_path / "t.hwpx", body), tmp_path / "to.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "to.hwpx").read("Contents/section0.xml").decode()
    assert "031-566-7720" in out and "tongilil@naver.com" in out
    assert out.count("<hp:tab ") < 4  # 값으로 늘어난 만큼 탭을 뺌
    assert re.search(r"031-566-7720 +\(이메일 : ", out)


def test_security_memo_signed_by_representative(tmp_path: Path):
    """11/16 사용자 결정: 보안각서 끝 '주 소 : / 생 년 월 일 : / 기 술 분 야 : / 성 명 : (인)'은 대표자가 서명 —
    성명 = 대표자, 생년월일 = 대표자 생년월일, 기술분야는 비움(예전엔 주소만 들어감). 참여인력용 각서는 그대로 비움."""
    from quantdocs.fill import _text, fill_hwpx

    para = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    lines = ["주          소 : ", "생 년 월 일 : ", "기 술 분 야 : ", "성          명 :                    (인)"]
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선", "대표자 주민등록번호": "650312-*******"})
    for name, head in (("m", "보 안 각 서"), ("s", "보 안 각 서 (참여인력용)")):
        fill_hwpx(_mini_hwpx(tmp_path / f"{name}.hwpx", "".join(para(t) for t in [head, *lines])), tmp_path / f"{name}o.hwpx", v)
    t = re.sub(r"\s+", " ", _text(zipfile.ZipFile(tmp_path / "mo.hwpx").read("Contents/section0.xml").decode()))
    assert "생 년 월 일 : 1965. 03. 12." in t and re.search(r"성 명 : 홍길동 +\(인\)", t)
    assert re.search(r"기 술 분 야 : ?성", t)  # 기술분야는 비움
    staff = _text(zipfile.ZipFile(tmp_path / "so.hwpx").read("Contents/section0.xml").decode())
    assert "홍길동" not in staff and "1965" not in staff
def test_repeated_company_rep_rows_fill_first_only(tmp_path: Path):
    """11/16 사용자 요청(제천 서약서): '회사명: | 대표자: (인)' 줄이 똑같이 3번(공동수급 구성원용) — 3줄 모두 지일 정보가 들어감 →
    표 줄이든 표 밖 줄이든 같은 모양이 또 나오면 첫 줄에만. 모양이 다른 줄(주소 등)은 그대로."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선"})
    row = lambda r: [_c(0, r, "회사명:"), _c(1, r, "대표자:             (인)")]
    para = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    for name, body in (("t", _tbl([row(0), row(1), row(2), [_c(0, 3, "주    소"), _c(1, 3, "")]])),
                       ("p", "".join(para("회사명:                    대표자:            (인)") for _ in range(3)))):
        fill_hwpx(_mini_hwpx(tmp_path / f"{name}.hwpx", body), tmp_path / f"{name}o.hwpx", v)
        out = zipfile.ZipFile(tmp_path / f"{name}o.hwpx").read("Contents/section0.xml").decode()
        assert out.count("(주)가상") == 1 and out.count("홍길동") == 1, name
        assert out.count("회사명:") == 3  # 나머지 줄 이름표는 그대로
    assert "강원 정선" in zipfile.ZipFile(tmp_path / "to.hwpx").read("Contents/section0.xml").decode()
def test_name_never_right_aligned_and_phone_right_after_company_label(tmp_path: Path):
    """11/16 사용자 지적(제천 대표자 선임계): ① '대표자명 | 이운봉'이 원본 칸 정렬대로 오른쪽에 붙음 — 성명·상호는 오른쪽 정렬로 두지 않음
    ② '연 락 처 | 회  사 / 휴대폰'에서 번호가 '회 사' 다음 줄로 밀리고 '회 … 사'가 칸 끝까지 벌어짐 — 번호는 '회  사' 바로 오른쪽."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:paraProperties itemCnt="3"><hh:paraPr id="0"><hh:align horizontal="LEFT"/></hh:paraPr>'
              '<hh:paraPr id="5"><hh:align horizontal="RIGHT"/></hh:paraPr>'
              '<hh:paraPr id="6"><hh:align horizontal="JUSTIFY"/></hh:paraPr></hh:paraProperties>'
              '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')

    def cell(col, row, pid, *texts):
        paras = "".join(f'<hp:p paraPrIDRef="{pid}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>' for t in texts)
        return (f'<hp:tc><hp:subList>{paras}</hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')

    body = ('<hp:p><hp:run><hp:tbl><hp:tr>' + cell(0, 0, 0, "대표자명") + cell(1, 0, 5, "") + cell(2, 0, 0, "연 락 처")
            + cell(3, 0, 6, "회      사                    ", "휴대폰") + '</hp:tr></hp:tbl></hp:run></hp:p>')
    src = _mini_hwpx(tmp_path / "n.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "전화번호": "033-111-2222"})
    fill_hwpx(src, tmp_path / "no.hwpx", v)
    zo = zipfile.ZipFile(tmp_path / "no.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    align = lambda pid: re.search(rf'<hh:paraPr id="{pid}".*?horizontal="(\w+)"', head, re.S).group(1)
    name_pid = re.search(r'paraPrIDRef="(\d+)"(?:(?!paraPrIDRef).)*?홍길동', out, re.S).group(1)
    assert align(name_pid) == "LEFT"
    tel = re.search(r'paraPrIDRef="(\d+)"(?:(?!paraPrIDRef).)*?033-111-2222', out, re.S)
    assert align(tel.group(1)) == "LEFT"
    text = re.sub(r"<[^>]+>", "", out)
    assert re.search(r"회      사  033-111-2222", text)  # 끝 빈칸은 지우고 '회  사' 바로 오른쪽, 원래 '회 사' 간격은 그대로


def test_credit_grade_centered_in_cell(tmp_path: Path):
    """11/16 사용자 요청: '기업 신용 등급' 머리 아래 세로로 긴 칸의 'BB+'가 왼쪽에 붙음 — 신용평가등급은 칸 정중앙(가로 가운데 + 세로 가운데)."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="JUSTIFY"/></hh:paraPr></hh:paraProperties>'
              '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
    cell = lambda col, row, t, rs=1: (f'<hp:tc><hp:subList vertAlign="TOP"><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
                                      f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="{rs}"/></hp:tc>')
    body = '<hp:p><hp:run><hp:tbl><hp:tr>' + cell(0, 0, "기업 신용 등급") + '</hp:tr><hp:tr>' + cell(0, 1, "", 7) + '</hp:tr></hp:tbl></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "c.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "co.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+"}))
    zo = zipfile.ZipFile(tmp_path / "co.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    m = re.search(r'<hp:subList vertAlign="(\w+)"><hp:p paraPrIDRef="(\d+)">(?:(?!</hp:tc>).)*BB\+', out, re.S)
    assert m and m.group(1) == "CENTER"
    assert 'horizontal="CENTER"' in re.search(rf'<hh:paraPr id="{m.group(2)}".*?</hh:paraPr>', head, re.S).group(0)


def test_phone_right_after_company_label_before_line_break(tmp_path: Path):
    """11/16 사용자 지적(두 번째): '연 락 처 | 회  사 / 휴대폰'에서 번호가 여전히 다음 줄로 — '회  사' 문단 끝에 줄바꿈·탭이 있으면
    문단 끝에 붙인 번호가 그 뒤로 감. 번호는 '회  사' 글자 바로 오른쪽(같은 줄), 뒤 줄바꿈·'휴대폰' 줄은 그대로. 한 문단 안 줄바꿈 모양도."""
    from quantdocs.fill import fill_hwpx

    def cell(col, row, *paras):
        return (f'<hp:tc><hp:subList>{"".join(paras)}</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/>'
                f'<hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    P = lambda inner: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{inner}</hp:t></hp:run></hp:p>'
    v = vault.Vault({}, info={"회사명": "(주)가상", "전화번호": "033-111-2222"})
    shapes = {"a": [P("회  사<hp:tab width=\"3000\" leader=\"0\" type=\"1\"/><hp:lineBreak/>"), P("휴대폰")],
              "b": [P("회   사<hp:lineBreak/>휴대폰")]}
    for name, paras in shapes.items():
        body = '<hp:p><hp:run><hp:tbl><hp:tr>' + cell(0, 0, P("연 락 처")) + cell(1, 0, *paras) + '</hp:tr></hp:tbl></hp:run></hp:p>'
        fill_hwpx(_mini_hwpx(tmp_path / f"{name}.hwpx", body), tmp_path / f"{name}o.hwpx", v)
        out = zipfile.ZipFile(tmp_path / f"{name}o.hwpx").read("Contents/section0.xml").decode()
        assert re.search(r"회 +사  (?:<[^>]+>)*033-111-2222(?:<[^>]+>)*<hp:lineBreak/>", out), (name, out)
        assert "<hp:tab" not in out.split("033-111-2222")[0].split("사")[-1]


def test_rep_mobile_only_in_representative_rows(tmp_path: Path):
    """11/20 사용자 요청(위임장 대표자 연락처에 대표님 휴대폰이 들어감): 대표님 개인 번호는 어느 서식에도 넣지 않음 —
    예전에 대표자 휴대폰을 넣던 칸(선임계 '회 사 / 휴대폰'의 휴대폰 옆, 위임장 대표자 줄 '휴대폰', '응모 대표자' 연락처)엔 모두 회사 전화.
    대리인 줄 따로 놓인 '휴대폰' 칸은 예전처럼 비움(11/16·11/18 'QUANT_REP_MOBILE = 대표자 휴대폰'을 대체)."""
    from quantdocs.fill import fill_hwpx

    P = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'

    def cell(col, row, *paras, rs=1):
        return (f'<hp:tc><hp:subList>{"".join(P(x) for x in paras)}</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/>'
                f'<hp:cellSpan colSpan="1" rowSpan="{rs}"/></hp:tc>')
    tbl = lambda rows: '<hp:p><hp:run><hp:tbl>' + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + '</hp:tbl></hp:run></hp:p>'
    info = {"회사명": "(주)가상", "대표자": "홍길동", "전화번호": "033-111-2222", "대표자 휴대폰": "010-0000-1111"}
    run = lambda name, body: (fill_hwpx(_mini_hwpx(tmp_path / f"{name}.hwpx", body), tmp_path / f"{name}o.hwpx", vault.Vault({}, info=info)),
                              zipfile.ZipFile(tmp_path / f"{name}o.hwpx").read("Contents/section0.xml").decode())[1]
    body = (tbl([[cell(0, 0, "대표자명"), cell(1, 0, ""), cell(2, 0, "연 락 처"), cell(3, 0, "회  사", "휴대폰")]])
            + tbl([[cell(0, 0, "대 표 자", rs=2), cell(1, 0, "성 명"), cell(2, 0, "")], [cell(1, 1, "휴대폰"), cell(2, 1, "")],
                   [cell(0, 2, "대 리 인", rs=2), cell(1, 2, "성 명"), cell(2, 2, "")], [cell(1, 3, "휴대폰"), cell(2, 3, "")]]))
    out = run("m", body)
    assert "010-" not in out, out
    assert re.search(r"휴대폰  (?:<[^>]+>)*033-111-2222", out)  # 선임계 휴대폰 글자 옆도 회사 전화
    assert out.count("033-111-2222") == 3  # 선임계 회사·휴대폰 + 위임장 대표자 줄, 대리인 줄은 비움
    agent = tbl([[cell(0, 0, "대리인", rs=2), cell(1, 0, "성 명"), cell(2, 0, ""), cell(3, 0, "주민등록번호"), cell(4, 0, "")],
                 [cell(1, 1, "업체명"), cell(2, 1, ""), cell(3, 1, "연락처"), cell(4, 1, "회  사", "휴대폰")]])
    out = run("a", agent)
    # (11/24 사용자 지적 — 해남 위임장) 대리인 줄 연락처는 비움: 회사 대표 전화도 대표자 휴대폰도 안 넣음
    assert "010-" not in out and "033-111-2222" not in out, out
    # 위임장 '응모 대표자 | 성 명 … / 업체명 | __ | 연 락 처 | __' — 대표자 묶음의 연락처도 회사 전화
    deleg = tbl([[cell(0, 0, "응모 대표자", rs=2), cell(1, 0, "성 명"), cell(2, 0, ""), cell(3, 0, "생년월일"), cell(4, 0, "")],
                 [cell(1, 1, "업체명"), cell(2, 1, ""), cell(3, 1, "연 락 처"), cell(4, 1, "")]])
    out = run("d", deleg)
    assert "010-" not in out and "033-111-2222" in out, out
    # 12/03 사용자 제보(진주 서식 5 대표자 선임계): '응모자(대표자)' 묶음 아래 '연 락 처 | 회  사 / 휴대폰' — 묶음 규칙이 먼저 키를 정해
    # 칸이 통째로 비었음. 값 칸에 '회 사 / 휴대폰'이 적혀 있으면 두 줄 옆에 회사 전화
    jinju = tbl([[cell(0, 0, "응모자", "(대표자)", rs=2), cell(1, 0, "업체명"), cell(2, 0, "")],
                 [cell(1, 1, "연 락 처"), cell(2, 1, "회  사", "휴대폰")]])
    out = run("j", jinju)
    assert out.count("033-111-2222") == 2 and "010-" not in out, out


def test_bond_amount_label_and_form_rate(tmp_path: Path):
    """11/18 사용자 제보(봉평 공공형 어린이실내놀이터 입찰참가 신청서): 제안요청서에 '마. 총사업비 : 금806,162,000원'이 있는데
    '❍ 보증금액 : 금   원정(￦   )'이 빔 — 이름표 '보증금액'(액 붙음)을 몰랐음. 보증금율은 서식에 적힌 '2.5%이상'을 씀(× 0.025)."""
    from quantdocs.fill import basis_amount, fill_hwpx

    assert basis_amount({"제안요청서.hwpx": "마. 총사업비 : 금806,162,000원(금팔억육백일십육만이천원)"})[0] == 806_162_000
    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "s.hwpx", p("입 찰 보 증 금 납 부") + p("❍ 보증금율 : 2.5%이상") + p("❍ 보증금액 : 금                원정(￦                )")
                     + p("❍ 보증금 납부방법 : 납부면제 및 지 급 확 약"))
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={}), basis=806_162_000)
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert "보증금액 : 금 이천십오만사천오십 원정 (￦ 20,154,050 )" in text, text


def test_sign_table_org_name_and_rep(tmp_path: Path):
    """11/18 사용자 제보(봉평 입찰참가 신청서 끝 서명 표): '제 출 일 | 2026년 월 일 / 기 관 명 | __ / 대    표 | (인)'에서
    기관명·대표가 빔 — '기관명'·'대표'(자 없이)를 이름표로 몰랐음. '대표 | (인)' 줄이 있는 작은 서명 표에서만 기관명 = 회사명, 대표 = 대표자."""
    from quantdocs.fill import fill_hwpx

    body = _tbl([[_c(0, 0, "제 출 일"), _c(1, 0, "2026년    월    일")],
                 [_c(0, 1, "기 관 명"), _c(1, 1, "")],
                 [_c(0, 2, "대    표"), _c(1, 2, "(인)")]]) + _tbl([[_c(0, 0, "기 관 명"), _c(1, 0, "")]])
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert text.count("(주)가상") == 1 and "홍길동" in text, text


def test_receipt_table_name_is_rep(tmp_path: Path):
    """11/18 사용자 요청(접수증 '접수번호 | 2026 - | 업체명 | (주)… | 확인필 / 주 소 | … | 전화번호 | … / 성 명 | __ | 제 출 자 | __'):
    '성 명' 칸 = 대표자(접수번호 칸이 있는 표만 — 다른 서식의 '성명'은 개인 칸이라 그대로 비움), 제출자는 비움."""
    from quantdocs.fill import fill_hwpx

    body = _tbl([[_c(0, 0, "접수번호"), _c(1, 0, "2026 -"), _c(2, 0, "업 체 명"), _c(3, 0, ""), _c(4, 0, "확인필")],
                 [_c(0, 1, "주    소"), _c(1, 1, ""), _c(2, 1, "전화번호"), _c(3, 1, ""), _c(4, 1, "")],
                 [_c(0, 2, "성    명"), _c(1, 2, ""), _c(2, 2, "제 출 자"), _c(3, 2, ""), _c(4, 2, "")]]) \
        + _tbl([[_c(0, 0, "성    명"), _c(1, 0, "")]])
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert text.count("홍길동") == 1 and "(주)가상" in text, text


def test_contact_marks_capital_sales_and_history_in_parens(tmp_path: Path):
    """11/18 사용자 제보(봉평 서식 8·12): ① 연락처 칸 '(회사)☎' / '(H. P)☎'가 빔 — 회사 = 회사 전화, H.P = 대표자 휴대폰
    ② 한 칸 '  자본금                매출액'(쌍점 없음)이 빔 ③ '주요 이력(연혁)' 칸에 연혁이 빔 — 괄호를 떼면 '연혁'이 사라져 연혁 칸으로 못 봤고,
    이름표가 칸의 둘째 문단(첫 문단은 빈 줄)이라 이름표도 지워질 뻔함."""
    from quantdocs.fill import fill_hwpx

    def multi(col, row, paras, colspan=1):
        ps = "".join(f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>' if t else
                     '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"/></hp:p>' for t in paras)
        return (f'<hp:tc><hp:subList>{ps}</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/>'
                f'<hp:cellSpan colSpan="{colspan}" rowSpan="1"/><hp:cellSz width="9000" height="1000"/></hp:tc>')
    body = _tbl([[_c(0, 0, "연 락 처"), multi(1, 0, ["(회사)☎", "(H.<hp:fwSpace/>P)☎"])]]) \
        + _tbl([[_c(0, 0, "기타"), _c(1, 0, "  자본금                       매출액")],
                [multi(0, 1, ["", "  주요 이력(연혁)", "", ""], colspan=2)]])
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    v = vault.Vault({}, info={"회사명": "(주)가상", "전화번호": "033-000-0000", "대표자 휴대폰": "010-0000-0000", "자본금": "1,000,000,000",
                              "매출액": "5,000,000,000"})
    v.history = [{"연월일": "2009-09-01", "내용": "법인 설립"}]
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert "(회사)☎ 033-000-0000" in text and "(H.P)☎ 033-000-0000" in text and "010-" not in text, text
    assert "자본금 1,000,000,000원" in text and "매출액" in text and "5,000" not in text, text
    assert "주요 이력(연혁)" in text and "법인 설립" in text, text


def test_bizno_corp_paren_label(tmp_path: Path):
    """11/18 사용자 결정: 서명 묶음 '사업자등록(법인)번호 :'(괄호가 이름 중간)가 빔 — 괄호 앞 '사업자등록'·괄호 안 '법인' 둘 다 모르는 이름이었음.
    = '법인등록번호 (사업자등록번호)'(생년월일(사업자등록번호) 칸과 같은 모양)."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "s.hwpx", p("업 체 명 : ") + p("사업자등록(법인)번호 : ") + p("대표자 성명 :          (인)"))
    info = {"회사명": "(주)가상", "사업자등록번호": "123-45-67890", "법인등록번호": "110111-1234567", "대표자": "홍길동"}
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info=info))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert "사업자등록(법인)번호 : 110111-1234567 (123-45-67890)" in text, text


def test_horizontal_eval_table_rows_labelled_points_score(tmp_path: Path):
    """11/18 사용자 제보: 평가표 '평가항목 | 배점 | 평가요소 | 평가기준 | 점수(합계)' — 항목마다 '등급 | 특급… / 배점 | 각1.0 … / 점수 | __ …'처럼
    '배점'·'점수'가 줄 이름이고 등급이 가로로 놓인 모양이라 점수를 하나도 못 읽고 합계만 0. 전문인력 = 등급별 인원 × 점수,
    경영상태 = 맞는 등급 열 아래 점수 칸 + 항목 칸, 계약이행 성실도 = 감점 칸 0 + 항목 5(감점 방식 — 사용자 결정), 실적은 담당자 직접."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    c = lambda col, row, t="", span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                              f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    tb = lambda rows: "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    four = lambda r, vals: [c(4 + i, r, v) for i, v in enumerate(vals)]
    rule = ["AAA, AA+, A+, BBB+, BBB°", "BBB-, BB+, BB°, BB-", "B+, B°, B-", "CCC+이하"]
    rows = [
        [c(0, 0, "평가항목"), c(1, 0, "배점"), c(2, 0, "평가요소", 2), c(4, 0, "평가기준", 4), c(8, 0, "점수(합계)")],
        [c(0, 1, "사업수행실적", rs=3), c(1, 1, "5", rs=3), c(2, 1, "실적액", 2)] + four(1, ["100% 이상", "70% 이상~100% 미만", "40% 이상~70% 미만", "40% 미만"]) + [c(8, 1, rs=3)],
        [c(2, 2, "배점", 2)] + four(2, ["5.0", "4.5", "4.0", "3.5"]),
        [c(2, 3, "점수", 2)] + four(3, [""] * 4),
        [c(0, 4, "전문인력", rs=3), c(1, 4, "5", rs=3), c(2, 4, "등급", 2)] + four(4, ["특급기술자", "고급기술자", "중급기술자", "초급기술자이하"]) + [c(8, 4, rs=3)],
        [c(2, 5, "배점", 2)] + four(5, ["각1.0", "각0.8", "각0.6", "각0.4"]),
        [c(2, 6, "점수", 2)] + four(6, [""] * 4),
        [c(0, 7, "경영상태", rs=5), c(1, 7, "5", rs=5), c(2, 7, "신용평가등급", rs=3), c(3, 7, "회사채")] + four(7, rule) + [c(8, 7, rs=5)],
        [c(3, 8, "기업어음")] + four(8, ["A1, A2+", "A3-, B+, B°", "B-", "C이하"]),
        [c(3, 9, "기업")] + four(9, rule),
        [c(2, 10, "배점", 2)] + four(10, ["5.0", "4.5", "4.0", "3.5"]),
        [c(2, 11, "점수", 2)] + four(11, [""] * 4),
        [c(0, 12, "계약이행 성실도", rs=6), c(1, 12, "5", rs=6), c(2, 12, "납품지체일 수", 2)] + four(12, ["60일 이상", "45일 이상", "30일 이상", "30일 미만"]) + [c(8, 12, rs=6)],
        [c(2, 13, "배점", 2)] + four(13, ["-2.0", "-1.5", "-1.0", "-0.5"]),
        [c(2, 14, "점수", 2)] + four(14, [""] * 4),
        [c(2, 15, "제재처분", 2), c(4, 15, "-2.0", 4)],
        [c(2, 16, "배점", 2), c(4, 16, "", 4)],
        [c(2, 17, "점수", 2), c(4, 17, "", 4)],
        [c(0, 18, "합 계", 8), c(8, 18, "0")],  # 원본 서식부터 합계 칸에 '0'(11/18 사용자 제보)
    ]
    src = _mini_hwpx(tmp_path / "s.hwpx", tb(rows))
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+", "신용평가 종류": "기업신용평가등급"},
                    staff=[{"이름": "가상1", "등급": "특급", "입사일": "2015-01-01"}, {"이름": "가상2", "등급": "고급", "입사일": "2015-01-01"},
                           {"이름": "가상3", "등급": "고급", "입사일": "2015-01-01"}])
    fill_hwpx(src, tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 18)))
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {}
    for tc in re.findall(r"<hp:tc>.*?</hp:tc>", xml, re.S):
        col, row = re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', tc).groups()
        got[(int(row), int(col))] = re.sub(r"<[^>]+>", "", tc).strip()
    assert [got[(6, k)] for k in range(4, 8)] == ["1.0", "1.6", "0.0", "0.0"], got  # 특급 1 × 1.0, 고급 2 × 0.8
    assert got[(4, 8)] == "2.6"
    assert [got[(11, k)] for k in range(4, 8)] == ["", "4.5", "", ""] and got[(7, 8)] == "4.5"  # BB+ → 4.5 열
    assert [got[(14, k)] for k in range(4, 8)] == ["0"] * 4 and got[(17, 4)] == "0" and got[(12, 8)] == "5"
    assert got[(1, 8)] == "" and [got[(3, k)] for k in range(4, 8)] == [""] * 4  # 실적은 담당자 직접
    assert got[(18, 8)] == "12.1"  # 2.6 + 4.5 + 5


def test_bid_proposal_notice_slot_gets_ref_no(tmp_path: Path):
    """11/18 사용자 요청: '입찰(제안) 공고 | 제2026-      호'(기관 이름 없이 연도만 적힌 칸)에도 나라장터 참조번호의 번호 —
    서식 글은 그대로, '-' 뒤 빈칸에 번호만('제2026-1703 호'). 예전엔 이름표를 몰라 빈 채로 남았음."""
    from quantdocs.fill import fill_hwpx

    body = _tbl([[_c(0, 0, "입찰(제안) 공고"), _c(1, 0, "제2026-      호")]])
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={}), notice_no=("2026", "1703"), g2b_no="R26BK00000001-000")
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert "제2026-1703 호" in text and "R26BK00000001" not in text, text
    # 참조번호 연도가 서식과 다르면 원본 글 그대로
    fill_hwpx(src, tmp_path / "p.hwpx", vault.Vault({}, info={}), notice_no=("2025", "99"), g2b_no="R26BK00000001-000")
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "p.hwpx").read("Contents/section0.xml").decode())
    assert "1703" not in text and "-99" not in text, text


def test_self_eval_group_head_score_column_and_total(tmp_path: Path):
    """11/18 사용자 지적(모란민속5일장 서식 20 사업수행능력 자기평가표): 머리 '자체평가'(두 칸 묶음) 아래 '배점 | 비고' —
    점수 칸 머리를 몰라 평가표로 못 알아봐 신인도 만점·합계가 비었고, 경영상태 줄 '배점' 칸엔 옆 기준표 글을 이름표로 읽어 'BB+'가 들어감.
    본문 '3) 경영상태(5점)'(괄호 점수 머리)·'신용평가등급(회사채)' 머리·'비고' 열이 더 있는 표도 읽음."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore, read_criteria

    c = lambda col, row, t="", span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                              f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    tb = lambda rows: "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = tb([[c(0, 0, "평가요소", rs=2), c(1, 0, "신용평가등급", 3), c(4, 0, "배점", rs=2), c(5, 0, "비고", rs=2)],
               [c(1, 1, "신용평가등급(회사채)"), c(2, 1, "신용평가등급(기업어음)"), c(3, 1, "기업신용평가등급")],
               [c(0, 2, "경영상태", rs=3), c(1, 2, "A-이상"), c(2, 2, "A2-이상"), c(3, 2, "A-이상"), c(4, 2, "5.0"), c(5, 2, "", rs=3)],
               [c(1, 3, "BBB+, BBB0, BBB-"), c(2, 3, "A3+, A30, A3-"), c(3, 3, "BBB+, BBB0, BBB-"), c(4, 3, "4.5")],
               [c(1, 4, "BB+, BB0, BB-"), c(2, 4, "B+, B0"), c(3, 4, "BB+, BB0, BB-"), c(4, 4, "4.0")]])
    rfp = _mini_hwpx(tmp_path / "rfp.hwpx", p("가. 정량적평가(20점) : 객관적 지표에 의한 평가") + p("3) 경영상태(5점)") + body
                     + p("4) 신인도(3점) : 행정처분내용") + p("나. 정성적평가 (70점) : 평가위원의 주관적 평가"))
    crit = read_criteria([rfp])
    credit = next(x for x in crit if x.kind == "credit")
    assert credit.points == 5 and ({"회사채": "A-이상", "기업어음": "A2-이상", "기업신용평가등급": "A-이상"}, 5.0) in credit.credit_rows
    form = tb([[c(0, 0, "평가항목", rs=2), c(1, 0, "평가요소", rs=2), c(2, 0, "배점", rs=2), c(3, 0, "점수계산방법", rs=2), c(4, 0, "자체평가", 2)],
               [c(4, 1, "배점"), c(5, 1, "비고")],
               [c(0, 2, "회사경영상태(4점)"), c(1, 2, "신용평가등급"), c(2, 2, "5"),
                c(3, 2, "신용평가등급(회사채)신용평가등급(기업어음)기업신용평가등급배점A-이상A2-이상A-이상5BB+, BB0, BB-4.0"), c(4, 2), c(5, 2)],
               [c(0, 3, "신인도(2점)"), c(1, 3, "최근 3년 내 부정당업자 제재를 받은 사실"), c(2, 3, "3"), c(3, 3, "해당시 미해당시 0 3"), c(4, 3), c(5, 3)],
               [c(0, 4, "합 계(20점)", 4), c(4, 4), c(5, 4)]])
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+", "신용평가 종류": "기업신용평가등급"})
    fill_hwpx(_mini_hwpx(tmp_path / "f.hwpx", form), tmp_path / "o.hwpx", v, self_scores=SelfScore(crit, v, _dt.date(2026, 11, 18)))
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {}
    for tc in re.findall(r"<hp:tc>.*?</hp:tc>", xml, re.S):
        col, row = re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', tc).groups()
        got[(int(row), int(col))] = re.sub(r"<[^>]+>", "", tc).strip()
    assert got[(2, 4)] == "4" and got[(3, 4)] == "3" and got[(4, 4)] == "7", got  # 경영상태 BB+ → 4, 신인도 만점 3, 합계 7
    assert "BB+" not in got[(2, 4)] and got[(2, 5)] == "BB+"  # 점수 칸엔 등급 글자 없음, 비고 칸 = 해당 등급(11/25 사용자 요청)


def test_merge_sec_pr_paragraph_drops_stale_lineseg(tmp_path: Path):
    """11/20 제보(장성 월남 참전 기념탑 R26BK01839485): 통합서식이 한글에서 '문서가 손상되었거나 변조되었을 가능성' — 첫 서식이
    구역 첫 문단에서 시작하지 않아 쪽 설정 문단만 남겼는데, 원래 글 기준 줄 배치(lineseg textpos=24)가 그대로 남아 글보다 뒤를 가리켰음."""
    from quantdocs import forms_cut

    para = lambda t, brk="0": f'<hp:p paraPrIDRef="0" pageBreak="{brk}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    first = ('<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:secPr/><hp:t>표지 글 — 제안요청서 첫 쪽</hp:t></hp:run>'
             '<hp:run charPrIDRef="0"><hp:t>더 많은 글</hp:t></hp:run>'
             '<hp:linesegarray><hp:lineseg textpos="0"/><hp:lineseg textpos="24"/></hp:linesegarray></hp:p>')
    src = tmp_path / "rfp.hwpx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/header.xml", '<hh:head xmlns:hh="h" secCnt="1"><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
        z.writestr("Contents/section0.xml", f'<hs:sec>{first}{para("목차")}{para("〈서식 1〉 참가신청서", "1")}{para("내용")}</hs:sec>')
    forms = forms_cut.cut(src, tmp_path / "cut")
    out = forms_cut.merge(src, [(f, tmp_path / "cut" / f.file) for f in forms], tmp_path / "merged.hwpx", fit_pages=False)
    xml = zipfile.ZipFile(out).read("Contents/section0.xml").decode()
    head = xml[:xml.index("</hp:p>")]
    assert "<hp:secPr/>" in head and "표지 글" not in head
    assert "lineseg" not in head  # 남은 글(없음)보다 뒤를 가리키는 줄 배치가 없어야 함
    assert "서식 1" in xml
    for f in forms:  # 잘라 낸 서식 파일 맨 앞 쪽 설정 문단도 같음
        part = zipfile.ZipFile(tmp_path / "cut" / f.file).read("Contents/section0.xml").decode()
        assert "lineseg" not in part[:part.index("</hp:p>")]


def test_rep_line_with_seal_and_extra_paren(tmp_path: Path):
    """11/20 사용자 제보: '대 표 자 :          (인)(사용인감)'에 대표자 이름이 빠짐 — (인) 뒤 '(사용인감)' 괄호 때문에 서명 줄로 못 알아봄."""
    from quantdocs.fill import fill_hwpx, _text

    para = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선"})
    for line in ("대 표 자 :                    (인)(사용인감)", "대 표 자 :                    (인) (사용인감)"):
        body = para("업 체 명 :           ") + para(line) + para("주       소 :           ")
        fill_hwpx(_mini_hwpx(tmp_path / "p.hwpx", body), tmp_path / "o.hwpx", v)
        t = re.sub(r"\s+", " ", _text(zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
        assert re.search(r"대 표 자 : 홍길동 \(인\) ?\(사용인감\)", t), t


def test_seal_line_trims_right_spaces_keeps_colon(tmp_path: Path):
    """11/20 사용자 결정: '대 표 자 : 이운봉' 뒤 (인)이 다음 줄로 넘어감 — ':' 자리는 지킨 채 값 뒤 오른쪽 빈칸을 줄임
    (이름과 (인) 사이는 한 칸까지, 모자라면 (인) 뒤 줄 끝 빈칸 — 뒤 글 조각에 있어도)."""
    from quantdocs.fill import fill_hwpx, _span

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    for orig, tail in (("   대 표 자 :   (인)      ", ""), ("   대 표 자 :   (인)", "        ")):
        body = f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{orig}</hp:t></hp:run>'
        body += (f'<hp:run charPrIDRef="0"><hp:t>{tail}</hp:t></hp:run>' if tail else "") + "</hp:p>"
        fill_hwpx(_mini_hwpx(tmp_path / "p.hwpx", body), tmp_path / "o.hwpx", v)
        x = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        got = re.sub(r"<[^>]+>", "", "".join(re.findall(r"<hp:t\b[^>]*>(.*?)</hp:t>", x, re.S)))
        assert "홍길동 (인)" in got, got
        assert got.index(":") == orig.index(":")  # ':' 자리 그대로(앞 들여쓰기 안 줄임)
        assert _span(got) <= _span(orig + tail)   # 줄이 원래보다 길어지지 않음


def test_center_sign_block_seal_line_drops_padding(tmp_path: Path):
    """11/20 사용자 지적(두 번째): 가운데 정렬 서명 묶음 '대 표 자 : 이운봉' 뒤 (인)이 여전히 다음 줄로 — 이 묶음은 왼쪽 정렬로 바꾸는
    경로(`_center_keep`)라 앞의 고침을 안 거쳤음. 왼쪽 정렬로 바꾼 줄은 가운데 정렬 길이를 맞추던 빈칸이 필요 없으니 이름과 (인) 사이 한 칸,
    (인) 뒤 빈칸 없음 — ':' 자리는 그대로."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:paraProperties itemCnt="1"><hh:paraPr id="57"><hh:align horizontal="CENTER"/>'
              '<hh:margin><hc:intent value="0"/><hc:left value="0"/><hc:right value="0"/></hh:margin></hh:paraPr></hh:paraProperties>'
              '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1200"></hh:charPr></hh:charProperties></hh:head>')
    sec = '<hp:secPr><hp:pagePr width="59528" height="84188"><hp:margin left="8504" right="8504" top="5668" bottom="4252"/></hp:pagePr></hp:secPr>'
    para = lambda t: f'<hp:p paraPrIDRef="57"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    orig = ["업 체 명:" + " " * 12, "대 표 자:" + " " * 20 + "(인)" + " " * 10]
    body = f'<hp:p paraPrIDRef="57"><hp:run charPrIDRef="0">{sec}<hp:t>20  년    월    일</hp:t></hp:run></hp:p>' + "".join(para(x) for x in orig)
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    texts = [re.sub(r"<[^>]+>", "", "".join(re.findall(r"<hp:t\b[^>]*>(.*?)</hp:t>", p, re.S)))
             for p in re.findall(r"<hp:p\b[^>]*>(.*?)</hp:p>", out, re.S)]
    rep = next(t for t in texts if "대 표 자" in t)
    # (11/27 사용자 지적: 서식은 건들지 않음) (인)은 원래 자리 — 이름 너비(한글 2칸씩 + 여유)만큼만 빈칸을 빼고, (인) 뒤 빈칸은 지움
    # 빈칸 20 − (앞 한 칸 + 이름 너비 — 홍길동 11pt = 빈칸 6칸쯤, 글자 모양 너비로 셈 — 11/27) = 13
    assert rep == "대 표 자: 홍길동" + " " * 13 + "(인)", repr(rep)


def test_general_status_unit_slots_paren_phone_fax_number_and_bare_rep(tmp_path: Path):
    """11/20 사용자 제보 4가지: ① 서명 묶음 '대    표 :      (인)'('자' 없이) 대표자 이름 빔 ② 표 밖 '전화번호 :   (FAX번호 :   )' 둘 다 빔
    ③ 일반현황 소재지 칸 '(전화 :   )'만 빔(FAX는 들어감) ④ '직 원 수 |   명 (상근직 만 해당)'·'자 본 금 | 백만원' — 단위가 미리 적힌 칸이 빔.
    작성자 칸은 개인 칸이라 그대로 비움."""
    from quantdocs.fill import _text, fill_hwpx

    P = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    multi = lambda col, row, ts: (f'<hp:tc><hp:subList>{"".join(P(t) for t in ts)}</hp:subList>'
                                  f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선", "전화번호": "031-000-1111",
                              "팩스번호": "031-000-2222", "종업원 수": "18", "자본금": "500,000,000"})
    body = (P("업체명 : ") + P("대    표 :              (인)")
            + P("전화번호 :                 (FAX번호 :                 )") + P("작 성 자 :               (연락처: 휴대폰, 이메일 기재)")
            + _tbl([[_c(0, 0, "소 재 지"), multi(1, 0, ["주소 : ", "(전화 :            )", "(FAX :            )"])],
                    [_c(0, 1, "직 원 수"), _c(1, 1, "   명 (상근직 만 해당)       *용역인력보유현황 :     명")],
                    [_c(0, 2, "자 본 금(납입)"), _c(1, 2, "백만원")]]))
    fill_hwpx(_mini_hwpx(tmp_path / "g.hwpx", body), tmp_path / "go.hwpx", v)
    t = re.sub(r"\s+", " ", _text(zipfile.ZipFile(tmp_path / "go.hwpx").read("Contents/section0.xml").decode()))
    assert re.search(r"대 표 : 홍길동 +\(인\)", t), t
    assert re.search(r"전화번호 : 031-000-1111 +\(FAX번호 : 031-000-2222", t), t
    assert "(전화 : 031-000-1111" in t and "(FAX : 031-000-2222" in t
    assert "18명 (상근직 만 해당)" in t and "용역인력보유현황 : 명" in t
    assert "500 백만원" in t
    assert re.search(r"작 성 자 : \(연락처", t)  # 작성자는 비움


def test_none_rule_bare_quoted_instruction(tmp_path: Path):
    """11/20 사용자 요청: 안내 문구에 '“해당 없음”을 기재'만 있어도(앞에 '없을 경우' 없이) 위 빈 표에 '해당 없음'."""
    from quantdocs.fill import fill_hwpx

    body = (_tbl([[_c(i, 0, h) for i, h in enumerate(["참여분야", "성 명", "처분기관"])], [_c(i, 1, "") for i in range(3)],
                  [_c(0, 2, "계")] + [_c(i, 2, "") for i in (1, 2)]])
            + '<hp:p><hp:run charPrIDRef="0"><hp:t>※ 처분 사실은 “해당 없음”으로 기재</hp:t></hp:run></hp:p>')
    fill_hwpx(_mini_hwpx(tmp_path / "n.hwpx", body), tmp_path / "no.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}))
    assert zipfile.ZipFile(tmp_path / "no.hwpx").read("Contents/section0.xml").decode().count("해당 없음") == 2  # 안내 글 + 표 칸


def test_credit_grade_not_in_points_column(tmp_path: Path):
    """11/20 사용자 지적: 자기평가표 '경영상태 | 기업신용평가등급 | __(배점) | __(평점)' — 배점 칸에 'BB+'가 들어감.
    배점 칸은 비우고, 평점 칸에 등급에 맞는 점수(BB+ → 'BB+ ~ BB-' 5.4)."""
    import datetime as _dt

    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    def c(col, row, t, rs=1):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "평가항목"), c(1, 0, "평가기준"), c(2, 0, "배점"), c(3, 0, "평점")],
            [c(0, 1, "경영상태", 4), c(1, 1, "기업신용평가등급"), c(2, 1, ""), c(3, 1, "", 4)],
            [c(1, 2, "BBB- 이상"), c(2, 2, "6.0")], [c(1, 3, "BB+ ~ BB-"), c(2, 3, "5.4")], [c(1, 4, "B+ 이하"), c(2, 4, "4.8")]]
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+"})
    fill_hwpx(_mini_hwpx(tmp_path / "c.hwpx", _tbl(rows)), tmp_path / "co.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 20)))
    out = zipfile.ZipFile(tmp_path / "co.hwpx").read("Contents/section0.xml").decode()
    cell = lambda col, row: re.sub(r"<[^>]+>", "", re.search(
        rf'<hp:tc>((?:(?!</hp:tc>).)*colAddr="{col}" rowAddr="{row}"(?:(?!</hp:tc>).)*)</hp:tc>', out, re.S).group(1))
    assert "BB+" not in out.replace("BB+ ~ BB-", "")
    assert cell(2, 1) == "" and cell(3, 1) == "5.4"


def test_credit_grade_below_ranges_and_staff_zero_placeholder(tmp_path: Path):
    """11/20 사용자 제보: 자기평가표 '경영상태 | 회사채 · 기업어음 · 기업신용평가등급 / A- 이상 6.0 / A-미만 BBB-이상 5.0 / BBB-미만 B-이상 4.0 …' —
    '미만'을 몰라 BB+가 어느 줄에도 안 맞아 평점이 빔. '기술능력(6점) | 기술사 1.0 … 초급 0.2 | 0' — 평점 칸에 원본부터 '0'이 있어 건너뛰고,
    상한 줄이 없어 상한을 0점으로 읽음(10명 골라도 0점)."""
    import datetime as _dt

    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    def c(col, row, t, rs=1, cs=1):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{cs}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "평가항목"), c(1, 0, "평가요소"), c(2, 0, "평가기준", cs=3), c(5, 0, "배점"), c(6, 0, "평점")],
            [c(0, 1, "경영상태평 가(6점)", rs=6), c(1, 1, "신용상태평가", rs=6), c(2, 1, "회사채"), c(3, 1, "기업어음"),
             c(4, 1, "기업신용평가등급"), c(5, 1, ""), c(6, 1, "", rs=6)],
            [c(2, 2, "A- 이상"), c(3, 2, "A2- 이상"), c(4, 2, "A- 이상"), c(5, 2, "6.0")],
            [c(2, 3, "A-미만 BBB-이상"), c(3, 3, "A2-미만 A3-이상"), c(4, 3, "A-미만 BBB-이상"), c(5, 3, "5.0")],
            [c(2, 4, "BBB-미만 B-이상"), c(3, 4, "A3-미만 B-이상"), c(4, 4, "BBB-미만 B-이상"), c(5, 4, "4.0")],
            [c(2, 5, "CCC+ 이하"), c(3, 5, "C 이하"), c(4, 5, "CCC+ 이하"), c(5, 5, "3.0")],
            [c(2, 6, "미제출"), c(3, 6, "미제출"), c(4, 6, "미제출"), c(5, 6, "2.0")],
            [c(0, 7, "기술능력(6점)", rs=5), c(1, 7, "전문인력", rs=5), c(2, 7, "기술사", cs=3), c(5, 7, "1.0"), c(6, 7, "0", rs=5)],
            [c(2, 8, "특급기술자", cs=3), c(5, 8, "0.8")], [c(2, 9, "고급기술자", cs=3), c(5, 9, "0.6")],
            [c(2, 10, "중급기술자", cs=3), c(5, 10, "0.4")], [c(2, 11, "초급기술자", cs=3), c(5, 11, "0.2")]]
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+"})
    v.staff = [{"이름": f"가{i}", "입사일": "2015-01-01", "등급": g} for i, g in enumerate(["특급"] * 4 + ["고급"] * 3 + ["중급"] * 3)]
    fill_hwpx(_mini_hwpx(tmp_path / "e.hwpx", _tbl(rows)), tmp_path / "eo.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 20)))
    out = zipfile.ZipFile(tmp_path / "eo.hwpx").read("Contents/section0.xml").decode()
    cell = lambda col, row: re.sub(r"<[^>]+>", "", re.search(
        rf'<hp:tc>((?:(?!</hp:tc>).)*colAddr="{col}" rowAddr="{row}"(?:(?!</hp:tc>).)*)</hp:tc>', out, re.S).group(1))
    assert cell(6, 1) == "4"  # BB+ → 'BBB-미만 B-이상' 4.0
    assert cell(6, 7) == "6"  # 6.2점 → 상한 6점
    assert cell(5, 1) == ""   # 배점 칸은 비움


def test_merge_moves_sec_pr_into_first_form_paragraph(tmp_path: Path):
    """11/20 사용자 '1페이지 여백이 너무 많아'(장성 서식 1): 쪽 설정만 담은 빈 문단이 원본 앞 글의 문단 모양(20pt·줄 간격 290%)을 가져
    첫 쪽 위에 2cm 빈 줄이 생기고 본 표가 다음 쪽으로 밀렸음 → 쪽 설정을 서식 첫 문단 안으로 옮기고 빈 문단은 뺌(글자 모양은 그 문단 첫 run 것)."""
    from quantdocs import forms_cut

    para = lambda t, brk="0", ch="0": f'<hp:p paraPrIDRef="0" pageBreak="{brk}"><hp:run charPrIDRef="{ch}"><hp:t>{t}</hp:t></hp:run></hp:p>'
    first = ('<hp:p paraPrIDRef="9"><hp:run charPrIDRef="7"><hp:secPr/><hp:ctrl><hp:colPr/></hp:ctrl><hp:t>표지 글</hp:t></hp:run>'
             '<hp:linesegarray><hp:lineseg textpos="0"/></hp:linesegarray></hp:p>')
    src = tmp_path / "rfp.hwpx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/header.xml", '<hh:head xmlns:hh="h" secCnt="1"><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
        z.writestr("Contents/section0.xml", f'<hs:sec>{first}{para("목차")}{para("〈서식 1〉 참가신청서", "1", "3")}{para("내용")}</hs:sec>')
    forms = forms_cut.cut(src, tmp_path / "cut")
    out = forms_cut.merge(src, [(f, tmp_path / "cut" / f.file) for f in forms], tmp_path / "merged.hwpx", fit_pages=False)
    for xml in [zipfile.ZipFile(out).read("Contents/section0.xml").decode()] + [
            zipfile.ZipFile(tmp_path / "cut" / f.file).read("Contents/section0.xml").decode() for f in forms]:
        head = xml[:xml.index("</hp:p>")]
        assert "<hp:secPr/>" in head and "서식 1" in head and "표지 글" not in head  # 빈 쪽 설정 문단이 따로 없음
        assert 'charPrIDRef="7"' not in head and 'paraPrIDRef="9"' not in xml  # 앞 글의 글자·문단 모양은 안 따라옴
        assert "lineseg" not in head


def test_merge_keeps_one_sec_pr_per_section(tmp_path: Path):
    """11/20 사용자 제보 '이 상태에서 문서 열람이 멈췄어'(장성 통합서식): 잘라 낸 서식마다 첫 문단에 쪽 설정(secPr)을 품어
    그대로 이으면 구역 하나에 쪽 설정이 서식 수만큼(첫 문단엔 2개) 들어가 한글이 둘째 서식 뒤에서 멈췄음 → 통합서식은 구역마다 하나."""
    from quantdocs import forms_cut

    para = lambda t, brk="0": f'<hp:p paraPrIDRef="0" pageBreak="{brk}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    first = '<hp:p paraPrIDRef="9"><hp:run charPrIDRef="7"><hp:secPr/><hp:ctrl><hp:colPr/></hp:ctrl><hp:t>표지</hp:t></hp:run></hp:p>'
    src = tmp_path / "rfp.hwpx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/header.xml", '<hh:head xmlns:hh="h" secCnt="1"><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
        z.writestr("Contents/section0.xml", f'<hs:sec>{first}{para("목차")}{para("〈서식 1〉 참가신청서", "1")}{para("내용 1")}'
                                            f'{para("〈서식 2〉 위임장", "1")}{para("내용 2")}{para("〈서식 3〉 서약서", "1")}{para("내용 3")}</hs:sec>')
    forms = forms_cut.cut(src, tmp_path / "cut")
    assert len(forms) == 3
    out = forms_cut.merge(src, [(f, tmp_path / "cut" / f.file) for f in forms], tmp_path / "merged.hwpx", fit_pages=False)
    xml = zipfile.ZipFile(out).read("Contents/section0.xml").decode()
    assert xml.count("<hp:secPr/>") == 1 and xml.count("<hp:colPr/>") == 1
    assert xml.index("<hp:secPr/>") < xml.index("</hp:p>")  # 첫 문단에
    for t in ("내용 1", "내용 2", "내용 3"):
        assert t in xml


def test_merge_sec_pr_run_with_page_header(tmp_path: Path):
    """11/27 사용자 제보(태백 LED전광판 R26BK01860338 '만들기 · list index out of range'): 쪽 설정 run 안에 로고 머리말(그 안에 문단·run)이 있어
    처음 나오는 '</run>'(머리말 안)을 run 끝으로 보고 반만 옮겨, 잘라 낸 서식마다 문단 하나가 안 닫혔고 통합서식 잇기가 멈췄음."""
    from quantdocs import forms_cut

    para = lambda t, brk="0": f'<hp:p paraPrIDRef="0" pageBreak="{brk}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    header = '<hp:ctrl><hp:header><hp:subList><hp:p paraPrIDRef="3"><hp:run charPrIDRef="6"><hp:pic/></hp:run></hp:p></hp:subList></hp:header></hp:ctrl>'
    first = f'<hp:p paraPrIDRef="9"><hp:run charPrIDRef="7"><hp:secPr/>{header}</hp:run><hp:run charPrIDRef="7"><hp:t>표지</hp:t></hp:run></hp:p>'
    src = tmp_path / "rfp.hwpx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/header.xml", '<hh:head xmlns:hh="h" secCnt="1"><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
        z.writestr("Contents/section0.xml", f'<hs:sec>{first}{para("목차")}{para("〈서식 1〉 참가신청서", "1")}{para("내용 1")}'
                                            f'{para("〈서식 2〉 위임장", "1")}{para("내용 2")}</hs:sec>')
    forms = forms_cut.cut(src, tmp_path / "cut")
    for f in forms:
        x = zipfile.ZipFile(tmp_path / "cut" / f.file).read("Contents/section0.xml").decode()
        assert x.count("<hp:p ") == x.count("</hp:p>")
    out = forms_cut.merge(src, [(f, tmp_path / "cut" / f.file) for f in forms], tmp_path / "merged.hwpx", fit_pages=False)
    xml = zipfile.ZipFile(out).read("Contents/section0.xml").decode()
    assert xml.count("<hp:p ") == xml.count("</hp:p>") and xml.count("<hp:secPr/>") == 1 and xml.count("<hp:header>") == 1
    assert "내용 1" in xml and "내용 2" in xml

def test_form_head_after_line_break_in_previous_paragraph(tmp_path: Path):
    """11/27 사용자 지적(운리단길 R26BK01852049 — 그리다 화면 서식 4 서약서에 지일 정보): 머리 '【별지서식 4】'가 앞 서식 끝 문단
    '… 귀하⏎【별지서식 4】' 안에 줄바꿈으로 붙어 서식 4가 서식 3(사용인감계) 파일에 같이 잘렸음 → 그 줄바꿈에서 문단을 나눠 따로 자름."""
    from quantdocs import forms_cut

    para = lambda t, brk="0": f'<hp:p paraPrIDRef="0" pageBreak="{brk}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    joined = ('<hp:p paraPrIDRef="1" pageBreak="0"><hp:run charPrIDRef="2"><hp:t> 가상기관 </hp:t></hp:run><hp:run charPrIDRef="3"><hp:t>귀하</hp:t></hp:run>'
              '<hp:run charPrIDRef="4"><hp:t><hp:lineBreak/></hp:t></hp:run><hp:run charPrIDRef="5"><hp:t>【별지서식  4】</hp:t></hp:run>'
              '<hp:linesegarray><hp:lineseg textpos="0"/></hp:linesegarray></hp:p>')
    src = tmp_path / "rfp.hwpx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/header.xml", '<hh:head xmlns:hh="h" secCnt="1"><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
        z.writestr("Contents/section0.xml", f'<hs:sec>{para("【별지서식 3】", "1")}{para("사 용 인 감 계")}{joined}'
                                            f'{para("서 약 서")}{para("1. 당사는")}{para("【별지서식 5】", "1")}{para("청렴")}</hs:sec>')
    forms = forms_cut.cut(src, tmp_path / "cut")
    assert [f.no for f in forms] == ["3", "4", "5"]
    texts = {f.no: forms_cut._text(zipfile.ZipFile(tmp_path / "cut" / f.file).read("Contents/section0.xml").decode()) for f in forms}
    assert "귀하" in texts["3"] and "서 약 서" not in texts["3"] and "별지서식  4" not in texts["3"]
    assert "별지서식  4" in texts["4"] and "서 약 서" in texts["4"] and "귀하" not in texts["4"]
    for f in forms:
        x = zipfile.ZipFile(tmp_path / "cut" / f.file).read("Contents/section0.xml").decode()
        assert x.count("<hp:p ") == x.count("</hp:p>")


def test_credit_grade_blocks_with_merged_score_cells():
    """11/27 사용자 지적(운리단길 서식 9-6 정량적 평가 자체 평가표): 경영상태 점수·배점 칸이 등급마다 '회사채·기업어음·기업신용' 세 줄을
    세로로 합친 칸이라 등급마다 따로 떨어진 작은 항목으로 읽혀(11/18 규칙) 이름 없는 줄이 되고, 기업신용 줄 등급도 못 읽어 하나도 못 채웠음."""
    from datetime import date
    from quantdocs import selfscore
    from quantdocs.fill import Cell

    cells, add = [], lambda r, c, t, rs=1, cs=1: cells.append(Cell(0, 0, r, c, cs, t, rs))
    for c, t in enumerate(["항목", "", "세부 항목", "배점", "평점"]):
        if t or c == 0:
            add(0, c, t, cs=2 if c == 0 else 1)
    add(1, 0, "경영상태(신용평가등급)", rs=9)
    for k, (grade, pts) in enumerate([("AAA, AA+, BBB+, BBB°", "6점"), ("BBB-, BB+, BB°, BB-", "4점"), ("B+, B°, B-", "2점")]):
        r = 1 + k * 3
        for i, kind in enumerate(["회사채", "기업어음", "기업신용"]):
            add(r + i, 1, kind)
            add(r + i, 2, "A3-" if kind == "기업어음" else grade)
        add(r, 3, pts, rs=3)
        add(r, 4, "", rs=3)
    rows = [r for r in selfscore.read_form(cells) if not r.total]
    assert len(rows) == 1 and rows[0].crit.kind == "credit"
    v = vault.Vault({}, info={"신용평가등급": "BB+", "신용평가 종류": "기업신용평가등급"})
    (row, item), = selfscore.score_form(rows, [], v, date(2026, 11, 27))
    assert item.score == 4.0 and row.by_points[4.0].row == 4


def test_joint_supply_form_recognized_by_body(tmp_path: Path):
    """11/20 사용자 '공동수급 관련 문서는 기입 대상이 아니야': 이름엔 '공동수급'이 없는 '대표자 선임계'
    ('…참여업체의 대표자를 … 선임하고 모든 권한을 공동수급체 대표자에게 위임합니다. ※ 단독 참가시는 필요 없음.')도 공란 서식."""
    from quantdocs.build import _joint_body

    para = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    joint = _mini_hwpx(tmp_path / "j.hwpx", para("대표자 선임계") + para("「가상 사업」 참여업체의 대표자를 아래와 같이 선임하고 모든 권한을 공동수급체 대표자에게 위임합니다.")
                       + para("※ 단독 참가시는 필요 없음."))
    assert _joint_body(joint)
    single = _mini_hwpx(tmp_path / "s.hwpx", para("입찰참가 신청서") + para("※ 공동수급의 경우 대표사가 제출"))
    assert not _joint_body(single)
    # (11/26 사용자 '공동수급 관련 서식은 무조건 공란') '□ 참여회사 명단 | 공동수급체 | 업체명 …' 표가 있는 대표자 선임계
    roster = _mini_hwpx(tmp_path / "r.hwpx", para("제안 응모에 관한 대표자로 선임합니다.") + para("□ 참여회사 명단")
                        + _tbl([[_c(0, 0, "공동 수급체"), _c(1, 0, "업체명"), _c(2, 0, "")]]))
    assert not _joint_body(roster)  # (11/26 사용자 '대표자 정보는 왜 빠졌어') 서식은 채우고 명단 표만 비움 — test_rep_section_filled_roster_blank


def test_signer_label_then_placeholder_two_lines(tmp_path: Path):
    """11/20 사용자 지적(군산 청렴계약 이행서약서): '서 약 자:  회사명   ○ ○ ○' / '대  표   ○ ○ ○   (인)' — 이름표 뒤에 자리표시가 오고
    두 줄로 나뉜 모양이라 비었음. 회사 줄 = 회사명, 바로 다음 대표 줄 = 대표자. 서약자 이름표 없는 '대표이사 ○○○ (인)'(봉투 예시)은 그대로."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = p("                       서 약 자:  회사명   ○ ○ ○     ") + p("                                        대  표   ○ ○ ○   (인)") \
        + p("본문") * 5 + p("대표이사 ○○○ (인)")
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v)
    text = re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert re.search(r"회사명\s+\(주\)가상", text) and re.search(r"대  표\s+홍길동\s+\(인\)", text), text
    assert "대표이사 ○○○ (인)" in text
def test_capital_label_cell_keeps_value_in_next_cell(tmp_path: Path):
    """11/20 사용자 지적(제안업체 일반현황 및 연혁): '자 본 금 | __' — 값 칸 말고 이름표 칸에도 '375,000,000원'이 들어감.
    이름표 칸은 그대로, 값은 오른쪽 칸에만. ('자본금   매출액'이 한 칸에 같이 있는 모양은 예전처럼 그 칸 안에.)"""
    from quantdocs.fill import fill_hwpx

    body = _tbl([[_c(0, 0, "설 립 일"), _c(1, 0, ""), _c(2, 0, "자 본 금"), _c(3, 0, "")]])
    v = vault.Vault({}, info={"회사명": "(주)가상", "자본금": "1,000,000,000"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    cells = [re.sub(r"<[^>]+>", "", t) for t in re.findall(r"<hp:tc>.*?</hp:tc>", sec, re.S)]
    assert re.sub(r"\s", "", cells[2]) == "자본금", cells
    assert "1,000,000,000" in cells[3], cells


def test_subtotal_row_score_also_in_item_score_cell(tmp_path: Path):
    """11/20 사용자 지적: 자기평가표 '경영상태 소계 | 5 | 4.5' 줄엔 점수가 들어가는데 그 아래 등급 줄들을 세로로 합친 평점 칸('회사채에 대한
    신용평가 등급 | BBB0 이상 5.0 …')과 신인도 '입찰참가제한, 영업정지기간 평가 | 최고 4점 최저 2점' 평점 칸은 빔 — 소계 칸에만 넣지 말고 그 칸에도."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList>' + "".join(f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{x}</hp:t></hp:run></hp:p>' for x in t.split("\n"))
                                           + f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "항 목"), c(1, 0, "세 부 항 목", 2), c(3, 0, "배 점"), c(4, 0, "평 점")],
            [c(0, 1, "경영상태\n(5점)", 1, 5), c(1, 1, "경영상태 소계", 2), c(3, 1, "5"), c(4, 1, "")],
            [c(1, 2, "회사채에 대한\n신용평가 등급", 1, 4), c(2, 2, "BBB0 이상"), c(3, 2, "5.0"), c(4, 2, "", 1, 4)],
            [c(2, 3, "BBB-, BB+, BB-"), c(3, 3, "4.5")], [c(2, 4, "B+, B0, B-"), c(3, 4, "4.0")], [c(2, 5, "CCC+ 이하"), c(3, 5, "3.5")],
            [c(0, 6, "신인도\n(4점)", 1, 2), c(1, 6, "신인도 소계", 2), c(3, 6, "4"), c(4, 6, "")],
            [c(1, 7, "입찰참가제한,\n영업정지기간\n평가"), c(2, 7, "최저임금 위반, 임금체불\n고용개선 조치 미이행,\n부정당업자 제재"), c(3, 7, "최고\n4점\n최저\n2점"), c(4, 7, "")]]
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 20)))
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "경영상태 소계|5|4.5|" in text and "BBB0 이상|5.0|4.5|" in text, text
    assert "신인도 소계|4|4|" in text and "2점|4|" in text, text


def test_history_grid_rows_and_grow(tmp_path: Path):
    """11/23 사용자 요청: 일반현황 '주요연혁' 칸 아래 '년 월 일 | 내 용 | 비 고' 표 + 빈 줄 — 연혁을 '주요연혁' 칸에 통째로 넣지 말고
    줄마다 날짜·내용 칸에. 연혁이 빈 줄보다 많으면 같은 모양의 줄을 늘려 모두 넣음(원래 넣던 연혁을 빼지 않음), 늘린 표는 쪽에서 나뉘게."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t, span=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                     f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="1"/>'
                                     f'<hp:cellSz width="9000" height="1500"/></hp:tc>')
    rows = [[c(0, 0, "주요연혁", 3)], [c(0, 1, "년 월 일"), c(1, 1, "내 용"), c(2, 1, "비 고")]]
    rows += [[c(0, r, ""), c(1, r, ""), c(2, r, "")] for r in (2, 3)]
    rows += [[c(0, 4, "※ 최근 순으로", 3)]]
    body = ('<hp:p><hp:run><hp:tbl rowCnt="5" colCnt="3" pageBreak="NONE"><hp:sz width="27000" height="7500"/>'
            + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>")
    v = vault.Vault({}, info={"회사명": "(주)가상"})
    v.history = [{"연월일": "2009.09", "내용": "법인 설립"}, {"연월일": "2012.08", "내용": "사업자 등록"}, {"연월일": "2015.03", "내용": "공장 등록"}]
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", sec))
    assert "|주요연혁|년 월 일|내 용|비 고|2009.09|법인 설립|2012.08|사업자 등록|2015.03|공장 등록|※ 최근 순으로|" in text, text
    assert 'rowCnt="6"' in sec and 'pageBreak="TABLE"' in sec and 'height="9000"' in sec
    assert re.search(r'rowAddr="5"/>.*?최근 순으로|최근 순으로.*?rowAddr="5"', sec, re.S)  # 아래 줄 번호도 밀림
def test_history_grid_dotted_head(tmp_path: Path):
    """11/27 사용자 지적(태백 LED전광판 서식 8): '2. 업체 연혁' 아래 '연.월.일 | 내 용 | 비 고' 표가 빔 — 날짜 머리 칸을
    붙여 쓴 '연월일'로만 찾아 점 찍은 머리를 연혁 표로 못 봤음."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                             f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                             f'<hp:cellSz width="9000" height="1500"/></hp:tc>')
    for head in ("연.월.일", "년·월·일", "(연월일)"):
        rows = [[c(0, 0, head), c(1, 0, "내 용"), c(2, 0, "비 고")]] + [[c(0, r, ""), c(1, r, ""), c(2, r, "")] for r in (1, 2)]
        body = ('<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>2. 업체 연혁</hp:t></hp:run></hp:p>'
                '<hp:p><hp:run><hp:tbl rowCnt="3" colCnt="3" pageBreak="NONE"><hp:sz width="27000" height="4500"/>'
                + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>")
        v = vault.Vault({}, info={"회사명": "(주)가상"})
        v.history = [{"연월일": "2009.09", "내용": "법인 설립"}, {"연월일": "2012.08", "내용": "사업자 등록"}]
        fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v)
        sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", sec))
        assert f"|{head}|내 용|비 고|2009.09|법인 설립|2012.08|사업자 등록|" in text, (head, text)


def test_none_rule_only_on_table_with_instruction(tmp_path: Path):
    """11/27 사용자 지적(태백 서식 13 '경영상태 및 행정처분 내용'): 행정처분 표 아래 '해당사항이 없으면 “해당 없음” 표기' 때문에
    위 경영상태 표에도 '해당 없음'이 들어감 — 안내가 붙은 표에만. 같은 표 '제안업체의 유동비율 :'에 회사명이 붙던 것도('…의 유동비율'은 회사 칸 아님)."""
    from quantdocs.fill import _label_key, fill_hwpx

    c = lambda col, row, t: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                             f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                             f'<hp:cellSz width="9000" height="1500"/></hp:tc>')
    tbl = lambda heads: ('<hp:p><hp:run><hp:tbl rowCnt="2" colCnt="2"><hp:sz width="18000" height="3000"/><hp:tr>'
                         + "".join(c(i, 0, h) for i, h in enumerate(heads)) + "</hp:tr><hp:tr>"
                         + "".join(c(i, 1, "") for i in range(len(heads))) + "</hp:tr></hp:tbl></hp:run></hp:p>")
    para = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = (tbl(["금 액", "비 율"]) + para("주) 1. 결산서 첨부") + para("행정처분 내용") + tbl(["처분 사유", "처분 일시"])
            + para("주) 2. 해당사항이 없으면 “해당 없음” 표기"))
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", sec))
    assert "|금 액|비 율|주) 1." in text and "|처분 사유|처분 일시|해당 없음|" in text, text
    assert _label_key("제안업체의 유동비율 :") is None and _label_key("제안업체명") == "회사명"


def test_wrapped_value_prefix_two_spaces_per_hangul(tmp_path: Path):
    """11/23 사용자 지적: 서약서 서명 묶음 '주    소 : 강원특별자치도 / 정선군 남면 …' — 넘어간 줄이 '강'보다 반 글자쯤 왼쪽.
    앞부분의 한글 자리를 전각 빈칸(U+3000)으로 채웠는데 한글에서 한글 한 글자보다 좁게 찍힘. '글꼴에 어울리는 빈칸'이 꺼진 글자 모양은
    빈칸 = 글자 크기 절반이라 한글 한 글자 = 빈칸 둘(정확히 같은 너비)."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1400" useFontSpace="0"><hh:ratio hangul="100"/>'
              '<hh:spacing hangul="0"/></hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0">'
              '<hh:align horizontal="JUSTIFY"/><hh:margin><hc:intent value="0"/><hc:left value="0"/></hh:margin></hh:paraPr></hh:paraProperties></hh:head>')
    lead = " " * 4
    para = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    cell = (f'<hp:tc><hp:subList>{para(lead + "업 체 명 : ")}{para(lead + "주    소 : ")}{para(lead + "대 표 자 :            (인)")}</hp:subList>'
            '<hp:cellAddr colAddr="0" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="30000" height="9000"/>'
            '<hp:cellMargin left="510" right="510" top="141" bottom="141"/></hp:tc>')
    src = _mini_hwpx(tmp_path / "c.hwpx", f"<hp:p><hp:run><hp:tbl><hp:tr>{cell}</hp:tr></hp:tbl></hp:run></hp:p>")
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)"})
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    lines = [re.sub(r"<[^>]+>", "", x) for x in re.findall(r"<hp:p\b.*?</hp:p>", sec, re.S)]
    i = next(k for k, t in enumerate(lines) if "주    소 :" in t)
    assert "강원특별자치도" in lines[i] and len(lines) > i + 1 and lines[i + 1].strip() and "대 표 자" not in lines[i + 1], lines
    pre = len(lines[i + 1]) - len(lines[i + 1].lstrip(" "))
    assert "\u3000" not in lines[i + 1]
    # 앞 빈칸 4 + 주(빈칸 2) + 빈칸 4 + 소(빈칸 2) + ' : '(빈칸 1 + 쌍점 어림 1 + 빈칸 1)
    assert pre == 4 + 2 + 4 + 2 + 3, (pre, lines[i + 1])
def test_rep_group_with_paren_contact(tmp_path: Path):
    """11/23 사용자 지적: 위임장 '대표자 (법인)' 세로 묶음 아래 '업체명 | (주)지일 | 연락처 | __' — 연락처가 빔
    (묶음 칸 이름에 '(법인)'이 붙어 대표자 묶음으로 못 알아봄). 대표자 연락처 = 회사 전화, 대리인 묶음 연락처는 그대로 비움."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
                                           f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "대표자 (법인)", 1, 2), c(1, 0, "성 명 (법인명)"), c(2, 0, ""), c(3, 0, "업체명"), c(4, 0, "")],
            [c(1, 1, "업체명"), c(2, 1, ""), c(3, 1, "연락처"), c(4, 1, "")],
            [c(0, 2, "대리인", 1, 1), c(1, 2, "업체명"), c(2, 2, ""), c(3, 2, "연락처"), c(4, 2, "")]]
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "전화번호": "033-111-2222"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v)
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "|연락처|033-111-2222|" in text and text.count("033-111-2222") == 1, text


def test_staff_count_table_total_column(tmp_path: Path):
    """11/23 사용자 요청: 자기평가표가 없어도 '기술자 보유현황 (단위 : 명)' 표(구 분 | 계 | 전문분야(정보통신·소프트웨어·○○) | 기타분야 /
    계 · 특급기술자 · 고급 · 중급 · 초급)가 있으면 화면 기술인력 고르기 칸을 띄우고, 고른 인원으로 '계' 열(등급별)과 '계' 줄 합을 채움."""
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import has_staff_count_table

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
                                           f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "구 분", 1, 2), c(1, 0, "계", 1, 2), c(2, 0, "전문분야", 3), c(5, 0, "기타분야", 1, 2)],
            [c(2, 1, "정보통신분야"), c(3, 1, "소프트웨어분야"), c(4, 1, "○○분야")]]
    for r, g in enumerate(["계", "특급기술자", "고급기술자", "중급기술자", "초급기술자"], 2):
        rows.append([c(0, r, g)] + [c(k, r, "") for k in range(1, 6)])
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    assert has_staff_count_table([src])
    v = vault.Vault({}, info={"회사명": "(주)가상"})
    v.staff = [{"이름": n, "입사일": "2010-01-01", "등급": g} for n, g in
               [("가", "기술사"), ("나", "특급"), ("다", "고급"), ("라", "고급"), ("마", "초급")]] + [{"이름": "바", "등급": "중급", "재직": "퇴사"}]
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    # 기술사는 특급에, 퇴사자는 빼고 — 계 5, 특급 2, 고급 2, 중급 0, 초급 1. 분야별 칸은 비움
    assert "|○○분야|계|5|특급기술자|2|고급기술자|2|중급기술자|0|초급기술자|1|" in text, text
    # 화면: 배점 기준이 없는 공고도 이 표가 있으면 기술인력 고르기 칸
    from quantdocs.build import analyze, summary
    sm = summary(analyze([src], v, dt.date(2026, 11, 23), tmp_path / "w"))
    assert sm["staff_on"] and len(sm["staff"]) == 6 and "기술자 보유현황" in sm["staff_rule"], sm["staff_rule"]


def test_headcount_by_grade_table(tmp_path: Path):
    """12/30 사용자 제보: '구분 | 평가배점×인원 | 총합(전체인원)' 표(특급기술자 | 각 0.5점 | __)가 통째로 빔 — 인원수를 넣음."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
                                           f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "참여인력 전문성", 1, 5), c(1, 0, "등급 및 인원", 1, 5), c(2, 0, "구분"), c(3, 0, "평가배점×인원", 2), c(5, 0, "총합(전체인원)")]]
    for r, (g, pts) in enumerate([("특급", "0.5"), ("고급", "0.4"), ("중급", "0.3"), ("초급", "0.2")], 1):
        rows.append([c(2, r, g + "기술자"), c(3, r, f"각 {pts}점"), c(4, r, "")] + ([c(5, 1, "", 1, 4)] if r == 1 else []))
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    v = vault.Vault({}, info={"회사명": "(주)가상"})
    v.staff = [{"이름": f"직원{i}", "입사일": "2010-01-01", "등급": g} for i, g in enumerate(["특급"] * 3 + ["고급"] * 4 + ["초급"] * 3)]
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "|특급기술자|각 0.5점|3명|10명|고급기술자|각 0.4점|4명|중급기술자|각 0.3점|0명|초급기술자|각 0.2점|3명|" in text, text


def test_history_rows_without_header_and_license_label(tmp_path: Path):
    """11/23 사용자 지적: 일반현황 '주요연혁 | (연월) | (내용) | (비고)' 줄 + 같은 모양 빈 줄(머리 줄 없음) — 연혁 21줄을 이름표 옆 좁은 칸 하나에 몰아넣었음.
    줄마다 연월·내용 칸에, 모자라면 줄을 늘림. 같은 표 '면허/허가/등록 중 보유현황'('증'이 아니라 '중')도 보유 면허·등록증 목록."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t, span=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                     f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="1"/>'
                                     f'<hp:cellSz width="9000" height="1500"/></hp:tc>')
    rows = [[c(0, 0, "면허/허가/등록 중 보유현황", 2), c(2, 0, "", 7)],
            [c(0, 1, "주  요  연  혁", 2), c(2, 1, "", 2), c(4, 1, "", 4), c(8, 1, "")]]
    rows += [[c(0, r, "", 2), c(2, r, "", 2), c(4, r, "", 4), c(8, r, "")] for r in (2,)]
    rows += [[c(0, 3, "참여기술자 보유현황", 2), c(2, 3, "(단위 : 명)", 7)]]
    body = ('<hp:p><hp:run><hp:tbl rowCnt="4" colCnt="9" pageBreak="NONE"><hp:sz width="40000" height="6000"/>'
            + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>")
    v = vault.Vault({}, info={"회사명": "(주)가상"})
    v.history = [{"연월일": "2009.09", "내용": "법인 설립"}, {"연월일": "2012.08", "내용": "사업자 등록"}, {"연월일": "2015.03", "내용": "공장 등록"}]
    v.docs = [{"서류 이름": "실내건축공사업 등록증", "서류 종류": "면허"}]
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", sec))
    assert "|면허/허가/등록 중 보유현황|실내건축공사업 등록증|" in text, text
    assert "|주  요  연  혁|2009.09|법인 설립|2012.08|사업자 등록|2015.03|공장 등록|참여기술자 보유현황|" in text, text
    # (11/23 사용자) 연혁은 이름표 아래 줄부터 — 연월 = 이름표 열(0), 내용 = 그 오른쪽 칸(2), 이름표 줄 오른쪽은 비움
    assert 'rowCnt="6"' in sec
    assert re.search(r'<hp:t>2009\.09</hp:t>(?:(?!</hp:tc>).)*colAddr="0" rowAddr="2"', sec, re.S)
    assert re.search(r'<hp:t>법인 설립</hp:t>(?:(?!</hp:tc>).)*colAddr="2" rowAddr="2"', sec, re.S)


def test_track_total_count_and_amount_one_cell(tmp_path: Path):
    """11/23 사용자 지적: 유사용역 실적표 끝 '계 | 건 / 천 원'(한 칸에 건수·금액 자리표시)이 비었음 → 'N건 / 합계'(금액은 다른 줄처럼 원 단위 숫자)."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t, span=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                     f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="1"/></hp:tc>')
    heads = ["연번", "용 역 명", "용역기간(완료구분)", "계약금액(천원)", "발주처"]
    rows = [[c(i, 0, h) for i, h in enumerate(heads)]]
    rows += [[c(0, r, str(r))] + [c(i, r, "") for i in range(1, 5)] for r in (1, 2)]
    rows.append([c(0, 3, "계"), c(1, 3, "건  /     천 원", 4)])
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    tracks = [{"사업명": "가 사업", "계약금액(원)": 1000000000, "준공일": "2025-01-01"},
              {"사업명": "나 사업", "계약금액(원)": 250000000, "준공일": "2025-06-01"}]
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), tracks=tracks)
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "|계|2건 / 1,250,000,000|" in text, text
def test_track_table_paren_head_top_row_and_subtotals(tmp_path: Path):
    """12/22 국립경주박물관 서식 5호: '①사업(공사)명' 머리를 못 알아봐 표가 통째로 빔. '최대실적' 줄엔 가장 큰 실적, 소계는 그것을 뺀 합."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t, span=1, rows=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                             f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rows}"/></hp:tc>')
    rows = [[c(0, 0, "연번"), c(1, 0, "①사업(공사)명"), c(2, 0, "②계약금액(단위: 백만원)", 2), c(4, 0, "비 고")]]
    rows.append([c(0, 1, "1"), c(1, 1, ""), c(2, 1, ""), c(3, 1, ""), c(4, 1, "최대실적")])
    rows += [[c(0, r, "")] + [c(i, r, "") for i in range(1, 5)] for r in (2, 3)]
    rows.append([c(0, 4, "계", 2, 2), c(2, 4, "소계"), c(3, 4, ""), c(4, 4, "")])
    rows.append([c(2, 5, "누계"), c(3, 5, ""), c(4, 5, "")])
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    tracks = [{"사업명": "가 사업", "계약금액(원)": 100000000, "준공일": "2024-01-01"},
              {"사업명": "나 사업", "계약금액(원)": 500000000, "준공일": "2024-06-01"},
              {"사업명": "다 사업", "계약금액(원)": 30000000, "준공일": "2025-01-01"}]
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), tracks=tracks)
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "|1|나 사업|500,000,000|최대실적|2|가 사업|100,000,000|3|다 사업|30,000,000|" in text, text
    assert "|소계|130,000,000|누계|630,000,000|" in text, text


def test_track_table_numbered_group_subtotals(tmp_path: Path):
    """12/29 사용자 '소계 기입 오류': '①소계 | 원' · '②소계 | 원' = 그 묶음에 넣은 실적의 합."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t, span=1, rows=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                             f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rows}"/></hp:tc>')
    rows = [[c(0, 0, "구분"), c(1, 0, "사업명"), c(2, 0, "계약금액(단위 : 백만원)")],
            [c(0, 1, "최대실적(1건)", 1, 2), c(1, 1, ""), c(2, 1, "")], [c(1, 2, "①소계"), c(2, 2, "원")],
            [c(0, 3, "기타실적", 1, 3), c(1, 3, ""), c(2, 3, "")], [c(1, 4, ""), c(2, 4, "")], [c(1, 5, "②소계"), c(2, 5, "원")],
            [c(0, 6, "합계 ①+②(누계실적)", 2), c(2, 6, "")]]
    tracks = [{"사업명": "가 사업", "계약금액(원)": 500000000, "준공일": "2024-01-01"},
              {"사업명": "나 사업", "계약금액(원)": 200000000, "준공일": "2024-06-01"},
              {"사업명": "다 사업", "계약금액(원)": 30000000, "준공일": "2025-01-01"}]
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", _tbl(rows)), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), tracks=tracks)
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "|①소계|500,000,000|" in text and "|②소계|230,000,000|" in text and "|730,000,000|" in text, text


def test_track_table_plain_subtotals_and_top_label(tmp_path: Path):
    """12/31 사용자 '소계 또 누락': 번호 없는 '소 계'도 금액 열에 묶음 합(옆의 공사 기간 칸 아님),
    '구분' 칸의 '①최대실적 (1건)' 줄엔 가장 큰 실적."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t, span=1, rows=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                             f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rows}"/></hp:tc>')
    for label in ("소     계", "①소계"):
        rows = [[c(0, 0, "구 분"), c(1, 0, "공  사  명", 2), c(3, 0, "공사 기간"), c(4, 0, "준공금액"), c(5, 0, "비 고")],
                [c(0, 1, "①최대실적 (1건)", 1, 2), c(1, 1, "", 2), c(3, 1, ""), c(4, 1, ""), c(5, 1, "")],
                [c(1, 2, label, 2), c(3, 2, ""), c(4, 2, ""), c(5, 2, "")],
                [c(0, 3, "②기타실적", 1, 2), c(1, 3, "", 2), c(3, 3, ""), c(4, 3, ""), c(5, 3, "")],
                [c(1, 4, label, 2), c(3, 4, ""), c(4, 4, ""), c(5, 4, "")],
                [c(0, 5, "합  계 (①+②)", 2), c(2, 5, ""), c(3, 5, ""), c(4, 5, ""), c(5, 5, "")]]
        tracks = [{"사업명": "가 사업", "계약금액(원)": 200000000, "준공일": "2024-01-01"},
                  {"사업명": "나 사업", "계약금액(원)": 500000000, "준공일": "2025-06-01"}]
        fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", _tbl(rows)), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), tracks=tracks)
        xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        got = {}
        for tc in re.findall(r"<hp:tc\b.*?</hp:tc>", xml, re.S):
            at = re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', tc)
            got[int(at[2]), int(at[1])] = "".join(re.findall(r"<hp:t>([^<]*)</hp:t>", tc))
        assert got[1, 1] == "나 사업" and got[3, 1] == "가 사업", got
        assert got[2, 4] == "500,000,000" and got[4, 4] == "200,000,000" and got[5, 4] == "700,000,000", got
        assert not got[2, 3] and not got[4, 3], got


def test_tall_row_beside_merged_label_is_split(tmp_path: Path):
    """12/31: '②기타실적'이 세로로 합친 칸이면 큰 빈 줄을 안 나눠 1건만 들어갔음 — 나누고 합친 칸은 더 걸치게."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t, h, span=1, rows=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rows}"/>'
                                                f'<hp:cellSz width="8000" height="{h}"/></hp:tc>')
    line = lambda r, h, name=1: [c(name, r, "", h, 2), c(3, r, "", h), c(4, r, "", h)]
    rows = [[c(0, 0, "구 분", 5000), c(1, 0, "공  사  명", 5000, 2), c(3, 0, "공사 기간", 5000), c(4, 0, "준공금액", 5000)],
            [c(0, 1, "①최대실적 (1건)", 9500, 1, 2), *line(1, 6500)],
            [c(1, 2, "소     계", 3000, 2), c(3, 2, "", 3000), c(4, 2, "", 3000)],
            [c(0, 3, "②기타실적", 32000, 1, 2), *line(3, 29000)],
            [c(1, 4, "소     계", 3000, 2), c(3, 4, "", 3000), c(4, 4, "", 3000)],
            [c(0, 5, "합  계 (①+②)", 3600, 2), c(2, 5, "", 3600), c(3, 5, "", 3600), c(4, 5, "", 3600)]]
    table = "<hp:p><hp:run><hp:tbl rowCnt=\"6\" colCnt=\"5\">" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    tracks = [{"사업명": f"사업{i}", "계약금액(원)": i * 100000000, "준공일": f"202{i}-01-01"} for i in range(1, 6)]
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", table), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), tracks=tracks)
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {}
    for tc in re.findall(r"<hp:tc\b.*?</hp:tc>", xml, re.S):
        col, row = map(int, re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', tc).groups())
        got[row, col] = ("".join(re.findall(r"<hp:t>([^<]*)</hp:t>", tc)), int(re.search(r'rowSpan="(\d+)"', tc)[1]))
    assert 'rowCnt="9"' in xml and got[3, 0] == ("②기타실적", 5), got
    assert [got[r, 1][0] for r in (1, 3, 4, 5, 6)] == ["사업5", "사업1", "사업2", "사업3", "사업4"], got
    assert got[2, 4][0] == "500,000,000" and got[7, 4][0] == "1,000,000,000" and got[8, 4][0] == "1,500,000,000", got


def test_bare_byeolji_box_heads(tmp_path: Path):
    """12/31 영남이공대학교: '별지 1 | 제목' 한 줄 상자 머리(괄호·제·호·서식 없음)를 몰라 '서식을 찾지 못함'."""
    from quantdocs import forms_cut, notice

    text = "  ○ 작성서식 : 별지 10\n별지 1\n 현장설명참가신청서\n본문\n별지 19\n LED디스플레이의 규격 및 성능\n"
    assert [(f.no, f.name) for f in notice.read_forms(notice.byeolji_text(text), "x", [])] == [
        (1, "현장설명참가신청서"), (19, "LED디스플레이의 규격 및 성능")]
    assert notice.byeolji_text("별지 1\n 사용인감계\n") == "별지 1\n 사용인감계\n"  # 하나뿐이면 그대로
    wrapped = "별지 1 및 별지 2에 따라 제출한다\n별지 3에 의한 서류를 낸다\n"  # 줄바꿈으로 줄 앞에 온 문장은 그대로
    assert notice.byeolji_text(wrapped) == wrapped

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    box = lambda t: (f'<hp:p paraPrIDRef="0"><hp:run><hp:tbl rowCnt="1" colCnt="1"><hp:tr><hp:tc><hp:subList>{p(t)}</hp:subList>'
                     '<hp:cellAddr colAddr="0" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc></hp:tr></hp:tbl></hp:run></hp:p>')
    xml = ("<hs:sec>" + p("  ○ 작성서식 : 별지 10") + box("별지 1  현장설명 참가신청서") + p("본문")
           + box("별지 19  LED디스플레이의 규격") + p("본문") + "</hs:sec>")
    got = forms_cut.find_forms({"Contents/section0.xml": xml})
    assert [(f.no, f.title) for f in got] == [("1", "현장설명 참가신청서"), ("19", "LED디스플레이의 규격")]


def test_track_widen_keeps_top_note_column():
    """'최대실적'이 미리 적힌 비고 열은 값을 안 넣어도 좁히지 않음."""
    from quantdocs.fill import _widen_track_cols

    c = lambda col, row, t, w: (f'<hp:tc><hp:subList><hp:p><hp:run><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/>'
                                f'<hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="{w}" height="2000"/></hp:tc>')
    widths = [2800, 4000, 3900, 3900]
    rows = [[c(i, 0, h, widths[i]) for i, h in enumerate(["연번", "사업명", "계약금액", "비 고"])],
            [c(i, 1, v, widths[i]) for i, v in enumerate(["1", "", "", "최대실적"])]]
    xml = "<hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    out = _widen_track_cols(xml, (0, len(xml)), [{"사업명": "가짜 사업", "계약금액(원)": 12000000000}])
    assert re.findall(r'width="(\d+)"', out)[3::4] == ["3900", "3900"], out


def test_history_blank_area_keeps_cells(tmp_path: Path):
    """11/23 사용자: '칸 자체를 없애면 안 되지' — 선 없는 빈 여백 연혁 영역도 칸은 그대로 두고 줄마다 연월 칸·내용 칸에(①).
    칸을 합치면(rowSpan·한 줄로 줄이기) 한글에서 표가 깨졌음. 줄이 모자라면 가운데 줄을 복사 — 아래 테두리가 있는 마지막 줄은 끝에 그대로."""
    from quantdocs.fill import fill_hwpx

    def bf(i, top, bottom):
        return (f'<hh:borderFill id="{i}"><hh:leftBorder type="NONE" width="0.1 mm"/><hh:rightBorder type="NONE" width="0.1 mm"/>'
                f'<hh:topBorder type="{top}" width="0.1 mm"/><hh:bottomBorder type="{bottom}" width="0.1 mm"/></hh:borderFill>')
    header = ('<hh:head><hh:borderFills itemCnt="3">' + bf(1, "SOLID", "NONE") + bf(2, "NONE", "NONE") + bf(3, "NONE", "SOLID")
              + '</hh:borderFills><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"/></hh:charProperties>'
              '<hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="CENTER"/></hh:paraPr></hh:paraProperties></hh:head>')
    c = lambda col, row, t, span, b: (f'<hp:tc hasMargin="0" borderFillIDRef="{b}"><hp:subList vertAlign="CENTER"><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                      f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="1"/><hp:cellSz width="9000" height="1500"/>'
                                      '<hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    rows = [[c(0, 0, "주  요  연  혁", 2, 1), c(2, 0, "", 2, 1), c(4, 0, "", 4, 1)]]
    rows += [[c(0, r, "", 2, b), c(2, r, "", 2, b), c(4, r, "", 4, b)] for r, b in ((1, 2), (2, 3))]
    body = ('<hp:p><hp:run><hp:tbl rowCnt="3" colCnt="8"><hp:sz width="27000" height="4500"/>'
            + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>")
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"회사명": "(주)가상"})
    v.history = [{"연월일": f"20{10 + i}.0{i + 1}", "내용": f"연혁 {i + 1}"} for i in range(5)]
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    assert 'rowCnt="6"' in sec and sec.count("<hp:tr>") == 6 and "rowSpan=\"1\"" in sec and 'colSpan="6"' not in sec
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", sec))
    assert "|주  요  연  혁|2010.01|연혁 1|2011.02|연혁 2|" in text and "|2014.05|연혁 5|" in text, text
    # 아래 테두리(3)는 마지막 줄에만, 늘린 줄은 가운데 줄 모양(2)
    last_row = re.findall(r'<hp:tc hasMargin="\d" borderFillIDRef="(\d+)">(?:(?!</hp:tc>).)*rowAddr="(\d+)"', sec, re.S)
    assert {b for b, r in last_row if r == "5"} == {"3"} and {b for b, r in last_row if r in ("1", "2", "3", "4")} == {"2"}, last_row
    # 연혁 칸: 위 정렬 + 칸 위·아래 여백(연혁마다 간격, 11/23 사용자 '가독성 좋게'), 이름표 줄 칸은 그대로
    tc = re.search(r'<hp:tc hasMargin="1"[^>]*>(?:(?!</hp:tc>).)*?<hp:t>연혁 1</hp:t>(?:(?!</hp:tc>).)*</hp:tc>', sec, re.S)
    assert tc and 'vertAlign="TOP"' in tc.group(0) and 'top="567"' in tc.group(0), sec
    # 11/23 사용자 '왼쪽 정렬만 하면 완벽': 원본이 가운데 정렬이어도 연월·내용 칸은 왼쪽 정렬 사본
    hdr = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/header.xml").decode()
    left = re.search(r'<hh:paraPr id="(\d+)"(?:(?!</hh:paraPr>).)*horizontal="LEFT"', hdr, re.S)
    assert left and left.group(1) != "0", hdr
    for val in ("2010.01", "연혁 1", "2014.05", "연혁 5"):
        assert re.search(rf'paraPrIDRef="{left.group(1)}"><hp:run[^>]*><hp:t>{val}<', sec), val
    assert re.search(r'paraPrIDRef="0"><hp:run[^>]*><hp:t>주  요  연  혁<', sec)


def test_column_head_row_values_go_below(tmp_path: Path):
    """11/23 사용자 지적: 사업설명회 참가 신청서 '대표자 | 성 명 | 생년월일 | 전화번호(회사) : / __ | __ | __' — 값 줄은 비고
    '전화번호(회사) :' 이름표 칸에 번호가 붙음. 이름표 줄이면 값은 바로 아래 칸에, 이름표 칸엔 안 넣음.
    머리 묶음 칸 없이 머리 줄 아래 빈 줄만 있는 목록 표(하도급 업체 등)는 그대로 비움."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
                                           f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "업체명"), c(1, 0, "", 3)],
            [c(0, 1, "대표자", 1, 2), c(1, 1, "성 명"), c(2, 1, "생년월일"), c(3, 1, "전화번호(회사) :")],
            [c(1, 2, ""), c(2, 2, ""), c(3, 2, "")],
            [c(0, 3, "연락처", 1, 2), c(1, 3, "전화번호(휴대폰)"), c(2, 3, "전자메일"), c(3, 3, "")],
            [c(1, 4, ""), c(2, 4, ""), c(3, 4, "")]]
    other = [[c(0, 0, "업체명"), c(1, 0, "대표자"), c(2, 0, "주 소")], [c(0, 1, ""), c(1, 1, ""), c(2, 1, "")]]
    tbl = lambda rs: "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rs) + "</hp:tbl></hp:run></hp:p>"
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 어딘가 1", "전화번호": "033-111-2222",
                              "이메일": "a@b.c", "대표자 주민등록번호": "650312-1******"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", tbl(rows) + tbl(other)), tmp_path / "o.hwpx", v)
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "|전화번호(회사) :|홍길동|1965. 03. 12.|033-111-2222|" in text, text
    # 연락처 줄(11/23 사용자 결정): 휴대폰 = 회사 전화, 전자메일 = 회사 이메일
    assert "|전화번호(휴대폰)|전자메일|033-111-2222|a@b.c|" in text, text
    assert "|업체명|대표자|주 소|" in text and text.count("홍길동") == 1 and "강원 어딘가 1" not in text, text


def test_foot_score_row_gets_item_score(tmp_path: Path):
    """11/23 사용자 지적: 항목마다 맨 아래 칠해진 '점 수 | 6.0점 | __' 소계 칸 — 신인도만 들어가고 기술인력·경영상태는 빔
    (그 줄을 배점 줄로 읽었음. 신인도는 배점 2.0이 점수와 같아 우연히 들어감). 소계 칸 = 항목 점수, 등급 줄 칸은 그대로."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList>' + "".join(f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{x}</hp:t></hp:run></hp:p>' for x in t.split("\n"))
                                           + f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    grades = [("기 술 사", "각 1.0점"), ("특급기술자", "각 0.8점"), ("고급기술자", "각 0.6점"), ("중급기술자", "각 0.4점"), ("초급기술자", "각 0.2점")]
    rows = [[c(0, 0, "항목"), c(1, 0, "세부항목", 4), c(5, 0, "배점"), c(6, 0, "평점"), c(7, 0, "비 고")]]
    rows.append([c(0, 1, "참여인력 전문성", 1, 6), c(1, 1, "전문 인력", 1, 5), c(2, 1, grades[0][0], 3), c(5, 1, grades[0][1]), c(6, 1, ""), c(7, 1, "명 × 점 = 점")])
    rows += [[c(2, r, g, 3), c(5, r, p), c(6, r, ""), c(7, r, "명 × 점 = 점")] for r, (g, p) in enumerate(grades[1:], 2)]
    rows.append([c(1, 6, "점 수", 4), c(5, 6, "6.0점"), c(6, 6, ""), c(7, 6, "")])
    credit = [("AAA AA+ A+ BBB+ BBB0", "4.0"), ("BBB- BB+, BB0 BB-", "3.8"), ("B+, B0, B-", "3.6"), ("CCC+ 이하", "2.8")]
    rows.append([c(0, 7, "경영상태", 1, 6), c(1, 7, "신용 평가 등급", 1, 5), c(2, 7, "회사채에 대한 신용평가등급"), c(3, 7, "기업어음에 대한 신용평가등급"),
                 c(4, 7, "기업신용평가 등급"), c(5, 7, "평점(점)"), c(6, 7, ""), c(7, 7, "")])
    rows += [[c(2, r, g), c(3, r, "-"), c(4, r, g), c(5, r, p), c(6, r, ""), c(7, r, "")] for r, (g, p) in enumerate(credit, 8)]
    rows.append([c(1, 12, "점 수", 4), c(5, 12, "4.0점"), c(6, 12, ""), c(7, 12, "")])
    rows.append([c(0, 13, "신인도", 1, 3), c(1, 13, "행정처분"), c(2, 13, "입찰참가제한 및 영업정지 등", 3), c(5, 13, "각 0.2점 감점"), c(6, 13, ""), c(7, 13, "월 × 0.2 =")])
    rows.append([c(1, 14, "계약이행의 성실도"), c(2, 14, "납품지연 및 불공정하도급거래", 3), c(5, 14, "지정점수 감점"), c(6, 14, ""), c(7, 14, "")])
    rows.append([c(1, 15, "점 수", 4), c(5, 15, "2.0점"), c(6, 15, ""), c(7, 15, "")])
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+"})
    v.staff = [{"이름": n, "입사일": "2010-01-01", "등급": g} for n, g in
               [("가", "특급"), ("나", "특급"), ("다", "특급"), ("라", "고급"), ("마", "고급"), ("바", "고급"), ("사", "고급"), ("아", "초급"), ("자", "초급"), ("차", "초급")]]
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 23)))
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    # 기술인력: 특급 3 × 0.8 + 고급 4 × 0.6 + 초급 3 × 0.2 = 5.4 → 소계 칸, 등급 줄 칸·비고는 그대로
    assert "특급기술자|각 0.8점|2.4|3명 × 0.8점 = 2.4점|" in text, text
    assert "점 수|6.0점|5.4|" in text, text
    # 경영상태 BB+ → 3.8: 등급 줄과 소계 칸 둘 다
    assert "BBB- BB+, BB0 BB-|3.8|3.8|" in text and "점 수|4.0점|3.8|" in text, text
    # 신인도 = 만점 2 → 소계 칸(감점 줄 칸엔 안 넣음)
    assert "점 수|2.0점|2|" in text and "입찰참가제한 및 영업정지 등|각 0.2점 감점|2|" not in text, text


def test_staff_total_placeholder_and_history_bullet(tmp_path: Path):
    """11/20 사용자 요청·지적(제안업체 일반현황 및 연혁): '인력 구성현황 | 총 ○○명 / ※ 보유인력 내역서 별도첨부' → '총 18명',
    '□ 주요연혁 <간략기재> / ○ / □ 회사소개 / ○' 칸에 연혁이 빠짐 → 연혁 아래 '○' 자리에 한 줄씩, 회사소개는 그대로."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    multi = lambda col, row, ts, span=1: (f'<hp:tc><hp:subList>{"".join(p(t) for t in ts)}</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/>'
                                          f'<hp:cellSpan colSpan="{span}" rowSpan="1"/><hp:cellSz width="9000" height="1000"/></hp:tc>')
    body = _tbl([[_c(0, 0, "인력 구성현황"), multi(1, 0, ["총 ○○명", " ※ 보유인력 내역서 별도첨부"])],
                 [multi(0, 1, ["□ 주요연혁 &lt;간략기재&gt;", " ○", "", "□ 회사소개", " ○ "], 2)]])
    v = vault.Vault({}, info={"회사명": "(주)가상", "종업원 수": "18"})
    v.history = [{"연월일": "2009-09-01", "내용": "법인 설립"}, {"연월일": "2015-03-01", "내용": "공장 등록"}]
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v)
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "총 18명" in text and "○○" not in text, text
    assert re.search(r"주요연혁 &lt;간략기재&gt;\| ○ 2009\D+09\S*\s+법인 설립\| ○ 2015\D+03\S*\s+공장 등록\|□ 회사소개\| ○ \|", text), text


def test_agency_notice_no_and_fill_ask_title(tmp_path: Path):
    """11/23 사용자: 한가람 재개관전 입찰참가신청서 '입찰개요 | 기 관 공 고 번 호 | - / 입 찰 건 명 | 공고명을 기입하세요'(빨간 안내 글)가 그대로 남음.
    기관공고번호 = 기관 공고번호 '제2026-N호'(나라장터 번호 아님), '…을 기입하세요' 안내만 있는 칸 = 빈 칸 → 공고명."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, row, t: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                             f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    rows = [[c(0, 0, "기 관 공 고 번 호"), c(1, 0, "-")], [c(0, 1, "입   찰   건   명"), c(1, 1, "공고명을 기입하세요")]]
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}),
              title="가상 전시연출 용역", notice_no=("2026", "321"), g2b_no="R26BK01800000-000")
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "|기 관 공 고 번 호|제2026-321호|입   찰   건   명|가상 전시연출 용역|" in text, text
    assert "기입하세요" not in text and "R26BK" not in text
    # 나라장터 참조번호가 '제Y-N호' 모양이 아니어도 그대로(11/23 사용자 — 참조번호 '전시사업부-1363'인데 '-'로 남았음)
    fill_hwpx(_mini_hwpx(tmp_path / "s2.hwpx", body), tmp_path / "o2.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}),
              title="가상 전시연출 용역", ref_no="전시사업부-1363", g2b_no="R26BK01800000-000")
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o2.hwpx").read("Contents/section0.xml").decode()))
    assert "|기 관 공 고 번 호|전시사업부-1363|" in text, text


def test_click_here_guides_replaced_and_delegator_seal(tmp_path: Path):
    """11/23 사용자: 한가람 보안서약서 값 칸의 붉은 누름틀 안내 글('회사명'·'대표자')·서명 줄 '서약자 [서약자성명] 인(사용인감)'·
    위임장 본문 '“ [공고명을 기입하세요] ”'이 남고 값이 옆에 붙음 → 안내 누름틀은 지우고 값으로. 위임장 끝 '위 임 자 | (인)' = 대표자."""
    from quantdocs.fill import fill_hwpx

    def field(i, guide):
        return (f'<hp:run charPrIDRef="0"><hp:ctrl><hp:fieldBegin id="{i}" type="CLICK_HERE" name="" editable="1"><hp:parameters cnt="2" name="">'
                f'<hp:stringParam name="Command" xml:space="preserve">Clickhere:set:47:Direction:wstring:{len(guide)}:{guide} HelpState:wstring:0:  </hp:stringParam>'
                f'</hp:parameters></hp:fieldBegin></hp:ctrl></hp:run><hp:run charPrIDRef="1"><hp:t>{guide}</hp:t></hp:run>'
                f'<hp:run charPrIDRef="0"><hp:ctrl><hp:fieldEnd beginIDRef="{i}" fieldid="1"/></hp:ctrl><hp:t/></hp:run>')
    c = lambda col, row, inner: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0">{inner}</hp:p></hp:subList>'
                                 f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    t = lambda x: f'<hp:run charPrIDRef="0"><hp:t>{x}</hp:t></hp:run>'
    rows = [[c(0, 0, t("회사명")), c(1, 0, field(1, "회사명"))], [c(0, 1, t("대표자")), c(1, 1, field(2, "대표자"))],
            [c(0, 2, t("위 임 자")), c(1, 2, t("(인)"))]]
    body = ('<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:tbl>' + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows)
            + '</hp:tbl></hp:run></hp:p><hp:p paraPrIDRef="0">' + t("본인은 시행하는 “") + field(3, "공고명을 기입하세요") + t("”의 입찰") + "</hp:p>")
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v, title="가상 전시연출 용역")
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", sec))
    assert "CLICK_HERE" not in sec and "fieldEnd" not in sec and "기입하세요" not in text, text
    assert "|회사명|(주)가상|대표자|홍길동|위 임 자|홍길동" in text and "“|가상 전시연출 용역|”의 입찰" in text, text


def test_hanging_indent_value_wraps_and_rep_name_line(tmp_path: Path):
    """11/23 사용자: 확약서 서명 묶음 '                            주  소 : 강원특별자치도 … 64(공장1' / '층)' — 문단이 내어쓰기(−4535)라
    첫 줄을 그만큼 넓게 셈해 끊지 않았음 → 내어쓰기는 첫 줄 너비에 안 더함, '강' 시작 위치에 맞춰 다음 문단으로.
    같은 서식 '대표자  성명                (인)'(쌍점 없음) = 대표자 이름."""
    from quantdocs.fill import fill_hwpx

    margin = lambda f: (f'<hh:margin><hc:intent value="{-4535 * f}" unit="HWPUNIT"/><hc:left value="0" unit="HWPUNIT"/>'
                        f'<hc:right value="0" unit="HWPUNIT"/></hh:margin>')
    header = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1200" useFontSpace="0"><hh:ratio hangul="100"/>'
              '<hh:spacing hangul="0"/></hh:charPr></hh:charProperties>'
              '<hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="JUSTIFY"/><hp:switch><hp:case>'
              f'{margin(1)}</hp:case><hp:default>{margin(2)}</hp:default></hp:switch></hh:paraPr></hh:paraProperties></hh:head>')
    page = ('<hp:p><hp:run><hp:secPr><hp:pagePr width="59528" height="84188"><hp:margin header="2834" footer="2834" left="5669" '
            'right="5669" top="5669" bottom="5669"/></hp:pagePr></hp:secPr></hp:run></hp:p>')
    sp = " " * 28
    body = page + (f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{sp}주  소 : </hp:t></hp:run></hp:p>'
                   f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{sp}업체명 : </hp:t></hp:run></hp:p>'
                   '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>대표자  성명                (인)</hp:t></hp:run></hp:p>')
    src = _mini_hwpx(tmp_path / "h.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "ho.hwpx", vault.Vault({}, info={"주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)",
                                                               "회사명": "(주)가상", "대표자": "홍길동"}))
    out = zipfile.ZipFile(tmp_path / "ho.hwpx").read("Contents/section0.xml").decode()
    got = [re.sub(r"<[^>]+>", "", x) for x in re.findall(r'<hp:p paraPrIDRef="\d+">((?:(?!</hp:p>).)*)</hp:p>', out, re.S)]
    i = next(k for k, t in enumerate(got) if "강원특별자치도" in t)
    assert "64(공장1층)" not in got[i] and got[i + 1].strip().endswith("64(공장1층)"), got
    # 다음 줄은 '강' 자리에서 시작 — 앞 빈칸 28 + '주'(빈칸 둘) + 빈칸 둘 + '소'(둘) + ' : '(셋) = 37
    assert got[i + 1] == " " * 37 + "64(공장1층)", got
    assert any(re.fullmatch(r"대표자  성명\s+홍길동\s+\(인\)", t) for t in got), got


def test_value_size_from_inner_table_label(tmp_path: Path):
    """11/23 사용자: 한가람 확약서 '회 사 명 | (주)지일'만 글자가 21pt — 서명 표가 쪽 테두리 표 안의 표인데 이름표를 바깥 표에서 찾아
    바깥 표 제목 칸('확 약 서' 21pt)을 이름표로 읽었음. 값 크기는 안쪽 표의 이름표(10pt) 기준 → 11pt."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:fontfaces><hh:fontface lang="HANGUL" fontCnt="1"><hh:font id="0" face="휴먼명조" type="TTF"/></hh:fontface>'
              '<hh:fontface lang="LATIN" fontCnt="1"><hh:font id="0" face="휴먼명조" type="TTF"/></hh:fontface></hh:fontfaces>'
              '<hh:charProperties itemCnt="2"><hh:charPr id="0" height="1000" textColor="#000000"><hh:fontRef hangul="0" latin="0"/></hh:charPr>'
              '<hh:charPr id="1" height="2100" textColor="#000000"><hh:fontRef hangul="0" latin="0"/></hh:charPr></hh:charProperties></hh:head>')
    c = lambda col, row, inner, cid="0": (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="{cid}">{inner}</hp:run></hp:p></hp:subList>'
                                          f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                                          f'<hp:cellSz width="20000" height="2000"/></hp:tc>')
    inner = "<hp:tbl><hp:tr>" + c(0, 0, "<hp:t>회 사 명</hp:t>") + c(1, 0, "<hp:t/>") + "</hp:tr></hp:tbl>"
    outer = "<hp:tbl><hp:tr>" + c(0, 0, "<hp:t>확 약 서</hp:t>", "1") + "</hp:tr><hp:tr>" + c(0, 1, inner) + "</hp:tr></hp:tbl>"
    src = _mini_hwpx(tmp_path / "s.hwpx", f"<hp:p><hp:run>{outer}</hp:run></hp:p>")
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}))
    z = zipfile.ZipFile(tmp_path / "o.hwpx")
    sec, hdr = z.read("Contents/section0.xml").decode(), z.read("Contents/header.xml").decode()
    cid = re.search(r'charPrIDRef="(\d+)"><hp:t>\(주\)가상<', sec).group(1)
    assert re.search(rf'<hh:charPr id="{cid}" height="1100"', hdr), (cid, sec, hdr)


def test_joint_participant_rows_left_blank(tmp_path: Path):
    """11/23 사용자: 안성시 키즈헬스케어센터 [서식 제11호] 제안 참가 신청서 '대표사 / 공동 참여자 / 공동 참여자'(세로 묶음)에
    공동 참여자 칸까지 지일 정보가 들어감 — 공동참여자 = 공동수급 대상, 대표업체 줄에만 값."""
    from quantdocs.fill import fill_hwpx, unfilled_slots

    c = lambda col, row, t, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                   f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="{rs}"/></hp:tc>')
    rows = []
    for k, head in enumerate(("대표사", "공동\n참여자", "공동\n참여자")):
        r = k * 2
        rows.append([c(0, r, head.replace("\n", " "), 2), c(1, r, "업체명"), c(2, r, ""), c(3, r, "대 표 자"), c(4, r, "(인)")])
        rows.append([c(1, r + 1, "주  소"), c(2, r + 1, ""), c(3, r + 1, "전화번호"), c(4, r + 1, "")])
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(x) + "</hp:tr>" for x in rows) + "</hp:tbl></hp:run></hp:p>"
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 어딘가 1", "전화번호": "033-111-2222"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", sec))
    assert text.count("(주)가상") == 1 and text.count("강원 어딘가 1") == 1 and text.count("033-111-2222") == 1, text
    assert unfilled_slots(sec) == [], unfilled_slots(sec)


def test_signer_and_bare_rep_line(tmp_path: Path):
    """11/23 사용자: '서약자:   ○○○   대 표 :        (서명 또는 날인)' — '대 표 :'(자 없이)를 몰라 대표 자리가 비고 서약자 칸에 대표자 이름이 들어감.
    띄어쓰기 무시하고 서명란에 '대표'가 있으면 대표자 성함, 같은 줄 서약자 자리는 회사명(표 칸·한 줄 문단 둘 다)."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, t: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                        f'<hp:cellAddr colAddr="{col}" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    tbl = "<hp:p><hp:run><hp:tbl><hp:tr>" + c(0, "서약자:") + c(1, "") + c(2, "대    표 :") + c(3, "(서명 또는 날인)") + "</hp:tr></hp:tbl></hp:run></hp:p>"
    para = '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>서약자:                    대    표 :              (서명 또는 날인)</hp:t></hp:run></hp:p>'
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", tbl + para), tmp_path / "o.hwpx", v)
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "|서약자:|(주)가상|대    표 :|홍길동" in text and "(서명 또는 날인)" in text, text
    assert re.search(r"서약자: \(주\)가상\s+대    표 : 홍길동\s+\(서명 또는 날인\)", text), text


def test_ansung_signer_receipt_credit_sanction_history(tmp_path: Path):
    """11/23 사용자 지적(안성시 키즈헬스케어센터): ① '서 약 자      인(사용인감)' — '인' 뒤 괄호 덧붙임이 있어 서명 줄로 못 봄
    ② '접 수 번 호 | 안성시 2026-' — 참조번호 '안성시 공고 제2026-3071호'의 번호를 '-' 뒤에
    ③ 경영상태 '신용상태평가 | AAA~BBB0 | 4.0점 …'(종류 칸 없이 등급 범위만) — 등급은 썼는데 점수 칸이 빔
    ④ '신인도(6점) … 신뢰도(기술보유)' — '기술보유' 낱말로 특허 항목이 돼 만점이 안 들어감(신인도는 늘 만점), '총계' 줄도 합계
    ⑤ '2. 회사연혁' 문단 아래 '연월일 | 내 용 | 비 고' 표 — 제목이 표 밖이라 연혁 표로 못 봄."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    c = lambda col, row, t, cs=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                         f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{cs}" rowSpan="{rs}"/></hp:tc>')
    tbl = lambda rows: "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    para = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    receipt = tbl([[c(0, 0, "접 수 번 호"), c(1, 0, " 안성시 2026-")], [c(0, 1, "업체명"), c(1, 1, "")]])
    ev = [[c(0, 0, "항목"), c(1, 0, "세부항목", 2), c(3, 0, "배점"), c(4, 0, "점수"), c(5, 0, "비 고")],
          [c(0, 1, "총계", 3), c(3, 1, "10.0점"), c(4, 1, ""), c(5, 1, "")],
          [c(0, 2, "경영상태평가(4점)", 1, 4), c(1, 2, "신용상태평가", 1, 4), c(2, 2, "AAA~BBB0"), c(3, 2, "4.0점"), c(4, 2, "", 1, 4), c(5, 2, "", 1, 4)],
          [c(2, 3, "BBB-~BB-"), c(3, 3, "3.8점")], [c(2, 4, "B+~B-"), c(3, 4, "3.6점")], [c(2, 5, "배 점"), c(3, 5, "총 4.0점")],
          [c(0, 6, "신인도(6점)", 1, 3), c(1, 6, "품질관리 등 신뢰도(기술보유)", 1, 3), c(2, 6, "해당 0점"), c(3, 6, ""), c(4, 6, "", 1, 3), c(5, 6, "", 1, 3)],
          [c(2, 7, "해당없음 2점"), c(3, 7, "")], [c(2, 8, "배 점"), c(3, 8, "총 6.0점")]]
    hist = tbl([[c(0, 0, "연월일"), c(1, 0, "내 용"), c(2, 0, "비 고")]] + [[c(0, r, ""), c(1, r, ""), c(2, r, "")] for r in (1, 2, 3)])
    body = receipt + tbl(ev) + para("2. 회사연혁") + hist + para("                서 약 자                 인(사용인감)")
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "신용평가등급": "BB+"})
    v.history = [{"연월일": "2009.09", "내용": "법인 설립"}, {"연월일": "2012.08", "내용": "사업자 등록"}]
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v, notice_no=("2026", "3071"),
              self_scores=SelfScore([], v, _dt.date(2026, 11, 23)))
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "| 안성시 2026-3071|" in text, text                                    # ②
    assert "|총계|10.0점|9.8|" in text and "|AAA~BBB0|4.0점|3.8|" in text, text    # ③ ④ 총계
    assert "|신인도(6점)|품질관리 등 신뢰도(기술보유)|해당 0점|6|" in text, text    # ④ 신인도 만점
    assert "|연월일|내 용|비 고|2009.09|법인 설립|2012.08|사업자 등록|" in text, text  # ⑤
    assert re.search(r"서 약 자\s+홍길동\s+인\(사용인감\)", text), text              # ①


def test_wide_spacing_value_never_left_of_colon(tmp_path: Path):
    """11/23 사용자: '○ 주     소 : 강 원 특 별 자 치 도 … 무 릉 2 로' / '64(공장1층)'이 ':'보다 왼쪽(줄 맨 앞)에서 시작 — 자간이 넓은 글자 모양인데
    너비를 자간 없이 셈해 한 줄에 든다고 봤음. **무조건 규칙**: 값은 ':' 오른쪽 시작 자리에서만 이어짐 — 너비에 장평·자간을 넣어 미리 끊고,
    문단 모양을 '왼쪽 정렬 + 내어쓰기 = 앞부분 너비' 사본으로(한글이 줄을 넘겨도 그 자리)."""
    from quantdocs.fill import fill_hwpx

    margin = lambda f: (f'<hh:margin><hc:intent value="0" unit="HWPUNIT"/><hc:left value="0" unit="HWPUNIT"/>'
                        f'<hc:right value="0" unit="HWPUNIT"/></hh:margin>')
    header = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1100" useFontSpace="0"><hh:ratio hangul="100"/>'
              '<hh:spacing hangul="50"/></hh:charPr></hh:charProperties>'
              '<hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="JUSTIFY"/><hp:switch><hp:case>'
              f'{margin(1)}</hp:case><hp:default>{margin(2)}</hp:default></hp:switch></hh:paraPr></hh:paraProperties></hh:head>')
    page = ('<hp:p><hp:run><hp:secPr><hp:pagePr width="59528" height="84188"><hp:margin header="2834" footer="2834" left="5669" '
            'right="5669" top="5669" bottom="5669"/></hp:pagePr></hp:secPr></hp:run></hp:p>')
    body = page + '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>    ○ 주     소 : </hp:t></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "h.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "ho.hwpx", vault.Vault({}, info={"주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)"}))
    zo = zipfile.ZipFile(tmp_path / "ho.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    paras = re.findall(r'<hp:p paraPrIDRef="(\d+)">((?:(?!</hp:p>).)*)</hp:p>', out, re.S)
    got = [(pid, re.sub(r"<[^>]+>", "", x)) for pid, x in paras]
    i = next(k for k, (_p, t) in enumerate(got) if "강원특별자치도" in t)
    assert "64(공장1층)" not in got[i][1] and got[i + 1][1].strip().endswith("64(공장1층)"), got   # 미리 끊음
    assert got[i + 1][1].startswith(" " * 14), got                                                 # 다음 줄은 ':' 오른쪽 자리
    pid = got[i][0]
    assert pid == got[i + 1][0] != "0" and re.search(rf'<hh:paraPr id="{pid}".*?horizontal="LEFT".*?intent value="-\d+"', head, re.S), head


def test_seal_cell_stays_one_line(tmp_path: Path):
    """11/23 사용자: '대 표 : | 이름 (서명 또는 날인)' 칸이 '이름 (서명 또는 날' / '인)' 두 줄로 나뉨 — 서명란(도장 글이 같이 있는 칸)은 줄바꿈 없이 글자를 줄여 한 줄에."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:fontfaces><hh:fontface lang="HANGUL" fontCnt="1"><hh:font id="0" face="휴먼명조" type="TTF"/></hh:fontface>'
              '<hh:fontface lang="LATIN" fontCnt="1"><hh:font id="0" face="휴먼명조" type="TTF"/></hh:fontface></hh:fontfaces>'
              '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000" textColor="#000000"><hh:fontRef hangul="0" latin="0"/></hh:charPr></hh:charProperties>'
              '<hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="LEFT"/><hh:lineSpacing type="PERCENT" value="160"/></hh:paraPr></hh:paraProperties></hh:head>')
    c = lambda col, t, w: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                           f'<hp:cellAddr colAddr="{col}" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="{w}" height="1500"/>'
                           '<hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    body = "<hp:p><hp:run><hp:tbl><hp:tr>" + c(0, "대    표 :", 6000) + c(1, "(서명 또는 날인)", 12000) + "</hp:tr></hp:tbl></hp:run></hp:p>"
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    z = zipfile.ZipFile(tmp_path / "o.hwpx")
    sec, hdr = z.read("Contents/section0.xml").decode(), z.read("Contents/header.xml").decode()
    m = re.search(r'charPrIDRef="(\d+)"><hp:t>(홍길동\s+\(서명 또는 날인\))</hp:t>', sec)
    assert m, sec
    h = int(re.search(rf'<hh:charPr id="{m.group(1)}" height="(\d+)"', hdr).group(1))
    assert h < 1100, h  # 11pt면 칸(약 4.1cm)에 안 들어감 — 줄여서 한 줄


def test_receipt_rep_before_submitter_label(tmp_path: Path):
    """11/24 사용자 요청(해남 공룡박물관 접수증 '대 표 자 | (빈칸) 제출자 : / 접 수 자 | 해남군 공룡박물관 성 명 : (인)'):
    대표자 이름은 칸 앞 빈칸 자리에, '제출자 :'는 서식 글 그대로 두고 비움, 접수자 줄은 공란."""
    from quantdocs.fill import fill_hwpx

    pad = " " * 26
    body = _tbl([[_c(0, 0, "접수번호"), _c(1, 0, " 2026-2467")],
                 [_c(0, 1, "회 사 명"), _c(1, 1, "")],
                 [_c(0, 2, "대 표 자"), _c(1, 2, pad + "제출자 :")],
                 [_c(0, 3, "접 수 자"), _c(1, 3, " 해남군 공룡박물관      성  명 :           (인)  ")]])
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert re.search(r"홍길동 +제출자 :접", text) and text.count("홍길동") == 1, text  # 제출자는 비움(11/25)
    assert "성  명 :           (인)" in text, text  # 접수자 줄은 공란


def test_receipt_submitter_row_filled(tmp_path: Path):
    """(11/25 사용자 — 누가 제출하는지 모름) '제 출 자 | 소속: 직위: 성명 : (인)'·접수자 줄 모두 공란, 회사명은 채움."""
    from quantdocs.fill import fill_hwpx

    body = _tbl([[_c(0, 0, "접수번호"), _c(1, 0, " - ")],
                 [_c(0, 1, "회 사 명"), _c(1, 1, "")],
                 [_c(0, 2, "제 출 자"), _c(1, 2, "소속:          직위:          성명 :            (인)")],
                 [_c(0, 3, "접 수 자"), _c(1, 3, "소속: 가족행복과  직위:     성명 :          (인)")]])
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert "소속:          직위:          성명 :            (인)" in text and "홍길동" not in text, text
    assert "소속: 가족행복과  직위:     성명 :          (인)" in text, text


def test_grida_delegation_agent_rows_from_env(tmp_path: Path):
    """(11/25 사용자 결정 — 그리다 위임장 샘플) 대표자 칸 = 등기상 대표, 대리인 칸 = .env 지정 임원(성명·주민번호·주소·'회사명 / 직위'·
    '☎ 회사 전화 / H.P: 휴대폰'), 끝 '○ 대 리 인 : (인)'도 지정 임원. vault.agent가 없는 지일은 대리인 줄 업체명만(예전 그대로)."""
    from quantdocs.fill import _cells, _spans, fill_hwpx

    def head(col, row, text, rows):
        return _c(col, row, text).replace('rowSpan="1"', f'rowSpan="{rows}"')

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    rows = []
    for top, who in ((0, "대 표 자"), (3, "대 리 인")):
        rows += [[head(0, top, who, 3), _c(1, top, "성 명"), _c(2, top, ""), _c(3, top, "주민등록번호"), _c(4, top, "")],
                 [_c(1, top + 1, "주 소"), _c(2, top + 1, "", 3)],
                 [_c(1, top + 2, "업체명(직 위)" if top else "업체명"), _c(2, top + 2, ""), _c(3, top + 2, "연 락 처"), _c(4, top + 2, "")]]
    body = para("위 임 장") + _tbl(rows) + para("○ 대 표 자 :          (인)") + para("○ 대 리 인 :          (인)")
    src = _mini_hwpx(tmp_path / "w.hwpx", body)
    info = {"회사명": "(주)가상", "대표자": "등기대표", "주소": "가상시 가상로 1", "전화번호": "000-000-0000",
            "대표자 주민등록번호": "900101-2******"}

    v = vault.Vault({}, info=dict(info))
    v.agent = {"성명": "지정임원", "주민등록번호": "700101-2******", "직위": "이사", "휴대폰": "010-0000-0000", "주소": "가상시 집로 2"}
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {(c.row, c.col): c.text for c in _cells(xml, _spans(xml, "tbl")[0])}
    assert got[(0, 2)] == "등기대표" and got[(0, 4)] == "900101-2******" and got[(1, 2)] == "가상시 가상로 1"
    assert got[(3, 2)] == "지정임원" and got[(3, 4)] == "700101-2******" and got[(4, 2)] == "가상시 집로 2"
    assert got[(5, 2)] == "(주)가상이사" and "☎ 000-000-0000" in got[(5, 4)] and "H.P: 010-0000-0000" in got[(5, 4)]
    flat = re.sub(r"<[^>]+>", "", xml)
    assert "대 표 자 : 등기대표" in flat and "대 리 인 : 지정임원" in flat

    v2 = vault.Vault({}, info=dict(info))  # 지일 — 지정 임원 없음
    fill_hwpx(src, tmp_path / "o2.hwpx", v2)
    xml2 = zipfile.ZipFile(tmp_path / "o2.hwpx").read("Contents/section0.xml").decode()
    got2 = {(c.row, c.col): c.text for c in _cells(xml2, _spans(xml2, "tbl")[0])}
    assert got2[(3, 2)] == "" and got2[(3, 4)] == "" and got2[(4, 2)] == "" and got2[(5, 4)] == ""
    assert "지정임원" not in xml2


def test_grida_agent_contact_prefilled_labels(tmp_path: Path):
    """(11/25 해남 그리다 위임장) '대리인 | 성 명 | __ | 생년월일 | __ / 주 소 / 업체명 | __ | 연락처 | 사무실 : / 휴대폰 :' —
    연락처 칸에 이름표가 미리 적혀 있어도 사무실 = 회사 전화, 휴대폰 = 지정 임원."""
    from quantdocs.fill import _cells, _spans, fill_hwpx

    head = _c(0, 0, "대리인").replace('rowSpan="1"', 'rowSpan="3"')
    rows = [[head, _c(1, 0, "성 명"), _c(2, 0, ""), _c(3, 0, "생년월일"), _c(4, 0, "")],
            [_c(1, 1, "주 소"), _c(2, 1, "", 3)],
            [_c(1, 2, "업체명"), _c(2, 2, ""), _c(3, 2, "연락처"), _c(4, 2, "사무실 :<hp:lineBreak/>휴대폰 :")]]
    src = _mini_hwpx(tmp_path / "w.hwpx", _tbl(rows))
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "등기대표", "주소": "가상시", "전화번호": "000-000-0000"})
    v.agent = {"성명": "지정임원", "주민등록번호": "700101-2******", "휴대폰": "010-0000-0000", "주소": "가상시 집로 2"}
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {(c.row, c.col): c.text for c in _cells(xml, _spans(xml, "tbl")[0])}
    assert got[(0, 2)] == "지정임원" and got[(1, 2)] == "가상시 집로 2"
    assert "사무실 : 000-000-0000" in got[(2, 4)] and "휴대폰 : 010-0000-0000" in got[(2, 4)]


def test_bid_application_agent_name_and_group_name_label(tmp_path: Path):
    """(11/25 사용자 — 해남 그리다) 입찰참가신청서 '대리인 | 본 입찰에 관한 일체의 권한을 다음의 자에게 위임합니다. / - 성 명 :' = 지정 임원,
    서약서 '단체(또는 법인) 명 :' = 회사명. vault.agent가 없으면(지일) 대리인 성명은 그대로 비움."""
    from quantdocs.fill import fill_hwpx

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    cell = (f'<hp:tc><hp:subList>{para("본 입찰에 관한 일체의 권한을 다음의 자에게 위임합니다.")}{para("- 성       명 : ")}</hp:subList>'
            '<hp:cellAddr colAddr="1" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    body = _tbl([[_c(0, 0, "대리인 사용인감"), cell]]) + para("단체(또는 법인) 명 : ") + para("대 표 자 :           (인)")
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    for agent, want in (({"성명": "김대리"}, True), ({}, False)):
        v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
        v.agent = agent
        fill_hwpx(src, tmp_path / "o.hwpx", v)
        text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
        assert ("김대리" in text) == want, text
        assert re.search(r"단체\(또는 법인\) 명 : ?\(주\)가상", text), text
    # 줄 끝에 '(서명)'이 미리 적힌 대리인 성명 줄(11/26 사용자 제보)
    cell2 = cell.replace("- 성       명 : ", "성     명 :          (서명)")
    src2 = _mini_hwpx(tmp_path / "s2.hwpx", _tbl([[_c(0, 0, "대리인 사용인감"), cell2]]))
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    v.agent = {"성명": "김대리"}
    fill_hwpx(src2, tmp_path / "o2.hwpx", v)
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o2.hwpx").read("Contents/section0.xml").decode())
    assert re.search(r"명 : 김대리\s+\(서명\)", text), text


def test_credit_grade_in_note_column(tmp_path: Path):
    """11/25 사용자 요청: 경영상태 '… | 4.5점 | 4.5 | 비고' — 점수를 넣은 줄의 비고 칸에 해당 등급, 상한 줄 비고('최저점 3.5점')는 그대로."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    c = lambda col, row, t, span=1, rs=1: (f'<hp:tc><hp:subList>' + "".join(f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{x}</hp:t></hp:run></hp:p>' for x in t.split("\n"))
                                           + f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "항 목"), c(1, 0, "세 부 항 목", 3), c(4, 0, "배 점"), c(5, 0, "평 점"), c(6, 0, "비 고")],
            [c(0, 1, "경영상태", 1, 4), c(1, 1, "회사채"), c(2, 1, "기업어음"), c(3, 1, "기업신용"), c(4, 1, ""), c(5, 1, ""), c(6, 1, "")]]
    for i, (a, b, p) in enumerate((("AAA, AA+, A0, BBB+, BBB0", "A1, A20, A30", "5.0점"), ("BBB-, BB+, BB0, BB-", "A3-, B+, B0", "4.5점"))):
        rows.append([c(1, 2 + i, a), c(2, 2 + i, b), c(3, 2 + i, a), c(4, 2 + i, p), c(5, 2 + i, ""), c(6, 2 + i, "")])
    rows.append([c(1, 4, "상 한 점 수", 3), c(4, 4, "5점"), c(5, 4, ""), c(6, 4, "최저점 3.5점")])
    body = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 25)))
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "4.5점|4.5|BB+|" in text, text
    assert "최저점 3.5점" in text and text.count("BB+|") == 1, text


def test_grida_employment_cert_and_split_agent_head(tmp_path: Path):
    """(11/25 사용자 — 해남 그리다 위임장·재직증명서) ① '대리인' 머리가 합친 칸이 아니라 가운데 줄에만 글(위·아래 빈 칸)이어도 대리인 줄
    ② 재직증명서 표 = 지정 임원(성명·생년월일·소속·직위·주소·재직기간). vault.agent가 없으면(지일) 재직증명서는 그대로."""
    from quantdocs.fill import _cells, _spans, fill_hwpx

    rows = [[_c(0, 0, ""), _c(1, 0, "성 명"), _c(2, 0, ""), _c(3, 0, "생년월일"), _c(4, 0, "")],
            [_c(0, 1, "대리인"), _c(1, 1, "주 소"), _c(2, 1, "", 3)],
            [_c(0, 2, ""), _c(1, 2, "업체명"), _c(2, 2, ""), _c(3, 2, "연락처"), _c(4, 2, "")]]
    emp = [[_c(0, 0, "성 명"), _c(1, 0, ""), _c(2, 0, "생년월일"), _c(3, 0, "")],
           [_c(0, 1, "소 속"), _c(1, 1, ""), _c(2, 1, "직 위"), _c(3, 1, "")],
           [_c(0, 2, "주 소"), _c(1, 2, "", 3)],
           [_c(0, 3, "재직기간"), _c(1, 3, "", 3)]]
    src = _mini_hwpx(tmp_path / "s.hwpx", _tbl(rows) + _tbl(emp))
    for agent in ({"성명": "김대리", "주민등록번호": "700101-2******", "직위": "이사", "주소": "가상시 집로 2", "입사일": "2023.07.01."}, {}):
        v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍대표", "주소": "회사시 본점로 1", "전화번호": "000-000-0000"})
        v.agent = agent
        fill_hwpx(src, tmp_path / "o.hwpx", v)
        xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        t1, t2 = (_cells(xml, t) for t in _spans(xml, "tbl"))
        g1 = {(c.row, c.col): c.text.strip() for c in t1}
        g2 = {(c.row, c.col): c.text.strip() for c in t2}
        if agent:
            assert g1[(0, 2)] == "김대리" and g1[(1, 2)] == "가상시 집로 2", g1
            assert g2[(0, 1)] == "김대리" and g2[(0, 3)] == "1970. 01. 01." and g2[(1, 1)] == "(주)가상" and g2[(1, 3)] == "이사", g2
            assert g2[(2, 1)] == "가상시 집로 2" and g2[(3, 1)] == "2023.07.01.~", g2
        else:
            assert g1[(0, 2)] == "" and g1[(1, 2)] == "", g1  # 지일 — 대리인 줄은 업체명만
            assert g2[(0, 1)] == "" and g2[(3, 1)] == "", g2


def test_grida_delegation_filled_even_as_manual_form(tmp_path: Path):
    """(11/25 사용자 — 해남 '위임장 및 재직증명서' 한 서식) 제목의 '재직' 때문에 직접 기입 서식(sign_only)이 되어 대리인·대표자 칸이 모두 비었음
    → 그리다(vault.agent)면 대리인 표는 채움. 재직기간 칸에 날짜 자리표시('  .  .  ~ 현재')가 있어도 채움. 지일은 예전대로 비움."""
    from quantdocs.fill import _cells, _spans, fill_hwpx

    def _rs(col, row, text):  # 두 줄을 세로로 합친 머리 칸
        return _c(col, row, text).replace('rowSpan="1"', 'rowSpan="2"')

    rows = [[_rs(0, 0, "대표자"), _c(1, 0, "성 명"), _c(2, 0, "")],
            [_c(1, 1, "업체명"), _c(2, 1, "")],
            [_rs(0, 2, "대리인"), _c(1, 2, "성 명"), _c(2, 2, "")],
            [_c(1, 3, "주 소"), _c(2, 3, "")]]
    emp = [[_c(0, 0, "성 명"), _c(1, 0, "")],
           [_c(0, 1, "재 직 기 간"), _c(1, 1, "    .   .   ~ 현재")]]
    src = _mini_hwpx(tmp_path / "s.hwpx", _tbl(rows) + _tbl(emp))
    for agent in ({"성명": "김대리", "주소": "가상시 집로 2", "입사일": "2023.07.01."}, {}):
        v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍대표", "주소": "회사시 본점로 1", "전화번호": "000-000-0000"})
        v.agent = agent
        fill_hwpx(src, tmp_path / "o.hwpx", v, title="가상 공고", sign_only=True)  # 실제 만들기처럼 공고 이름을 넘김(11/25 원인)
        xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        t1, t2 = (_cells(xml, t) for t in _spans(xml, "tbl"))
        g1 = {(c.row, c.col): c.text.strip() for c in t1}
        g2 = {(c.row, c.col): c.text.strip() for c in t2}
        if agent:
            assert g1[(0, 2)] == "홍대표" and g1[(1, 2)] == "(주)가상", g1
            assert g1[(2, 2)] == "김대리" and g1[(3, 2)] == "가상시 집로 2", g1
            assert g2[(0, 1)] == "김대리" and g2[(1, 1)] == "2023.07.01.~", g2
        else:
            assert g1[(0, 2)] == "" and g1[(2, 2)] == "", g1


def test_seal_never_pushed_to_next_line(tmp_path: Path):
    """(11/25 사용자 고정 규칙 — 지일·그리다 모두) 서명 줄 '신청인          (인)'에 대표자 이름을 넣어도 '(인)'이 다음 줄로 넘어가지 않게
    줄 너비(한글 2칸)를 늘리지 않음 — 빈칸이 모자라면 (인) 뒤·줄 앞 빈칸을 줄임. 예전엔 글자 수로만 빼 한글 이름만큼 줄이 길어졌음."""
    from quantdocs.fill import fill_hwpx

    def width(t):
        return sum(2 if "가" <= ch <= "힣" else 1 for ch in t)

    for line in ("                                   신청인          (인)", "신청인      (인)          "):
        src = _mini_hwpx(tmp_path / "s.hwpx", f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{line}</hp:t></hp:run></hp:p>')
        fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "이가은"}), title="가상 공고")
        text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
        assert re.search(r"신청인 +이가은 +\(인\)", text), text
        assert width(text) <= width(line), (width(text), width(line), text)


def test_applicant_rep_group_rrn(tmp_path: Path):
    """(11/25 사용자 — 해남 [서식 제4호] 제안응모 대표자 선임계) '응모자(대표자)' 세로 묶음 아래
    '업체명(대표자) | … | 주민등록번호 | __' — 주민등록번호가 빔(묶음 이름을 '응모자'로만 봤음)."""
    from quantdocs.fill import _cells, _spans, fill_hwpx

    head = _c(0, 0, "응모자(대표자)").replace('rowSpan="1"', 'rowSpan="2"')
    rows = [[head, _c(1, 0, "업체명(대표자)"), _c(2, 0, ""), _c(3, 0, "주민 등록번호"), _c(4, 0, "")],
            [_c(1, 1, "소재지"), _c(2, 1, "", 3)]]
    src = _mini_hwpx(tmp_path / "s.hwpx", _tbl(rows))
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍대표", "주소": "가상시 1", "대표자 주민등록번호": "000101-3******"})
    fill_hwpx(src, tmp_path / "o.hwpx", v, title="가상 공고")
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    g = {(c.row, c.col): c.text.strip() for c in _cells(xml, _spans(xml, "tbl")[0])}
    assert g[(0, 4)] == "000101-3******", g


def test_rep_rrn_label_name_seal_then_rrn_line(tmp_path: Path):
    """(11/27 사용자 — 태백 LED전광판 서식 5 제안서 접수증) '대 표 자 (주민등록번호) | (인)'이 통째로 비었음('주민' 비움 규칙) —
    첫 줄 '대표자 이름 … (인)', 다음 줄 '(주민등록번호)'."""
    from quantdocs.fill import _cells, _spans, fill_hwpx

    rows = [[_c(0, 0, "업 체 명"), _c(1, 0, ""), _c(2, 0, "대 표 자 (주민등록번호)"), _c(3, 0, "(인)")]]
    src = _mini_hwpx(tmp_path / "s.hwpx", _tbl(rows))
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍대표", "대표자 주민등록번호": "000101-3******"})
    fill_hwpx(src, tmp_path / "o.hwpx", v, title="가상 공고")
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    cell = next(c for c in _cells(xml, _spans(xml, "tbl")[0]) if (c.row, c.col) == (0, 3))
    paras = [p for p in (re.sub(r"<[^>]+>", "", m) for m in re.findall(r"<hp:p\b.*?</hp:p>", xml[cell.start:cell.end], re.S)) if p.strip()]
    assert paras[0].startswith("홍대표") and paras[0].rstrip().endswith("(인)"), paras
    assert paras[1].strip() == "(000101-3******)", paras

def test_grida_track_table_leaves_orderer_blank():
    """(11/25 사용자) 그리다 실적 표는 사업명·사업기간·계약금액·업무수행내용·공동수행 여부만 — 발주처 칸은 비움(지일은 예전대로)."""
    from quantdocs import company
    from quantdocs.fill import FillReport, _cells, _fill_tracks, _spans

    heads = ["연번", "사업명", "사업 기간", "계약금액(단위:백만원)", "발주처", "구체적 업무수행 내용", "타사와 공동프로젝트 수행여부", "비고"]
    rows = [[_sz_cell(i, 0, h, 2000, 1500) for i, h in enumerate(heads)],
            [_sz_cell(i, 1, "", 2000, 1500) for i in range(len(heads))]]
    xml = '<hp:tbl rowCnt="2" colCnt="8">' + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    tracks = [{"사업명": "가상 놀이터", "계약금액(원)": 48_200_000, "발주기관": "의 사정에 따라", "분야": "기타"}]
    for co, has_org in (("grida", False), ("jiil", True)):
        company.use(co)
        try:
            vals = {c.col: l for c, l, _ in _fill_tracks(xml, _cells(xml, _spans(xml, "tbl")[0]), tracks, FillReport("x"))}
        finally:
            company.use("jiil")
        assert vals[1] == ["가상 놀이터"] and vals[6] == ["단독"], vals
        assert (4 in vals) is has_org, vals


def test_guide_text_in_value_cell_replaced(tmp_path: Path):
    """(11/25 사용자) 값 칸에 미리 적힌 작성 안내('뒷자리 첫째자리까지 기재')는 예시 — 지우고 회사 정보."""
    from quantdocs.fill import _cells, _spans, fill_hwpx

    rows = [[_c(0, 0, "대표자"), _c(1, 0, ""), _c(2, 0, "주민등록번호"), _c(3, 0, "뒷자리 첫째자리까지 기재")]]
    src = _mini_hwpx(tmp_path / "s.hwpx", _tbl(rows))
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍대표", "대표자 주민등록번호": "000101-3******"})
    fill_hwpx(src, tmp_path / "o.hwpx", v, title="가상 공고")
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    g = {(c.row, c.col): c.text.strip() for c in _cells(xml, _spans(xml, "tbl")[0])}
    assert g[(0, 3)] == "000101-3******" and "첫째자리" not in xml, g


def test_bond_il_geum_won_jeong_and_spaced_budget(tmp_path: Path):
    """(11/25 사용자 제보 — 무안 입찰보증금 지급각서) '○ 입찰 보증금 : 일금          원정(입찰금액의 5%)'이 빔 — '일금' 모양을 몰랐음.
    사업예산은 제안요청서 '사업예산 / 금 60,000,000원'에서 읽음."""
    from quantdocs.fill import basis_amount, fill_hwpx

    assert basis_amount({"제안요청서.hwp": " 사 업 예 산\n금 60,000,000원(금육천만원, 부가가치세 포함)"})[0] == 60_000_000
    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "s.hwpx", p("입찰보증금 지급각서") + p("○ 입찰 보증금 : 일금          원정(입찰금액의 5%)"))
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={}), basis=60_000_000)
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert "보증금 : 일금 삼백만 원정 (￦ 3,000,000 )(입찰금액의 5%)" in text, text


def test_pledge_signer_birth_line(tmp_path: Path):
    """(11/26 사용자 제보) 서약자 서명 묶음 '업체명 : / 직 위 : / 성 명 : (서명) / 생 년 월 일 :' — 생년월일이 빔
    → 대표자 주민등록번호 앞 6자리('1967. 02. 22.'), 중간에 '년 월 일' 줄이 끼어도."""
    from quantdocs.fill import fill_hwpx

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = "".join(para(t) for t in ("서   약   자", "년     월     일", "업    체    명 : ", "직          위 : ",
                                       "성          명 :                    (서명)", "생 년 월 일 : "))
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "대표자 주민등록번호": "670222-2******"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v)
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert re.search(r"명 : 홍길동", text) and re.search(r"생 년 월 일 : 1967\. 02\. 22\.", text), text


def test_self_eval_two_points_columns_and_staff_count(tmp_path: Path):
    """(11/26 사용자 제보) '평가항목 | 배점 | 평가요소 | 평가기준 | 배점 | 자체평가' — 배점 머리가 둘(왼쪽 = 항목 배점, 오른쪽 = 줄 배점)이라
    경영상태·기술능력 기준을 못 읽어 빔, 화면 기술인력 칸도 안 나옴, 성실성 만점·합계 누락. 기술능력 등급표 '등급 | 배점 | 인원'의 인원 칸 = 사람 수."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore, form_staff_grades

    c = lambda col, row, t="", span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                              f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    tb = lambda rows: "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    rows = [
        [c(0, 0, "평가항목"), c(1, 0, "배점"), c(2, 0, "평가요소"), c(3, 0, "평가기준"), c(4, 0, "배점", 2), c(6, 0, "자체평가")],
        [c(0, 1, "경영상태", rs=4), c(1, 1, "5", rs=4), c(2, 1, "기업 신용평가 등급", rs=4), c(3, 1, "AAA, AA+, AA0, AA- A+, A0, A-, BBB+, BBB0"), c(4, 1, "5점", 2), c(6, 1, "", rs=4)],
        [c(3, 2, "BBB-, BB+, BB0, BB-"), c(4, 2, "4.75점", 2)],
        [c(3, 3, "B+, B0, B-"), c(4, 3, "4.5점", 2)],
        [c(3, 4, "CCC+ 이하"), c(4, 4, "3.5점", 2)],
        [c(0, 5, "기술능력", rs=5), c(1, 5, "5", rs=5), c(2, 5, "기술 인력 보유 정도", rs=5), c(3, 5, "등급"), c(4, 5, "배점"), c(5, 5, "인원"), c(6, 5, "", rs=5)],
        [c(3, 6, "기술사/특급기술자"), c(4, 6, "각 1.0점"), c(5, 6, "")],
        [c(3, 7, "고급기술자"), c(4, 7, "각0.8점"), c(5, 7, "")],
        [c(3, 8, "중급기술자"), c(4, 8, "각0.6점"), c(5, 8, "")],
        [c(3, 9, "초급기술자"), c(4, 9, "각0.4점"), c(5, 9, "")],
        [c(0, 10, "성실성", rs=2), c(1, 10, "4", rs=2), c(2, 10, "부정당업자 종 제재기간", rs=2), c(3, 10, "2년 이상"), c(4, 10, "△2.0", 2), c(6, 10, "", rs=2)],
        [c(3, 11, "3월 미만"), c(4, 11, "△0.3", 2)],
        [c(0, 12, "합계"), c(1, 12, "20"), c(2, 12, "", 4), c(6, 12, "")],
    ]
    src = _mini_hwpx(tmp_path / "s.hwpx", tb(rows))
    assert form_staff_grades([src])[0].get("특급") == 1.0
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+", "신용평가 종류": "기업신용평가등급"},
                    staff=[{"이름": "가1", "등급": "특급", "입사일": "2015-01-01"}, {"이름": "가2", "등급": "고급", "입사일": "2015-01-01"}])
    fill_hwpx(src, tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 26)))
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {}
    for tc in re.findall(r"<hp:tc>.*?</hp:tc>", xml, re.S):
        col, row = re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', tc).groups()
        got[(int(row), int(col))] = re.sub(r"<[^>]+>", "", tc).strip()
    assert got[(1, 6)] == "4.75" and got[(5, 6)] == "1.8" and got[(10, 6)] == "4", got
    assert [got[(r, 5)] for r in range(6, 10)] == ["1", "1", "0", "0"], got
    assert got[(12, 6)] == "10.55", got


def test_self_eval_score_head_right_of_points_head(tmp_path: Path):
    """(11/26 사용자 '왜 하나도 기입되지 않은 거야') 실제 머리 '항목 | 배점 | 세부 항목 | 평점 | 자기평가 점수' — 왼쪽부터 처음 맞는
    '평점'을 평점 칸으로 봐서(이미 '5점' 등이 적힌 줄 배점 칸) 아무것도 안 채웠음. '자기평가 점수'가 평점 칸, '평점'은 줄 배점."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore, form_staff_grades

    c = lambda col, row, t="", span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                              f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    tb = lambda rows: "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    rows = [
        [c(0, 0, "항 목"), c(1, 0, "배점"), c(2, 0, "세 부 항 목", 2), c(4, 0, "평점", 2), c(6, 0, "자기평가 점수")],
        [c(0, 1, "경영상태", rs=4), c(1, 1, "5", rs=4), c(2, 1, "기업 신용평가 등급", rs=4), c(3, 1, "AAA, AA+, AA0, AA- A+, A0, A-, BBB+, BBB0"), c(4, 1, "5점", 2), c(6, 1, "", rs=4)],
        [c(3, 2, "BBB-, BB+, BB0, BB-"), c(4, 2, "4.75점", 2)],
        [c(3, 3, "B+, B0, B-"), c(4, 3, "4.5점", 2)],
        [c(3, 4, "CCC+ 이하"), c(4, 4, "3.5점", 2)],
        [c(0, 5, "기술능력", rs=5), c(1, 5, "5", rs=5), c(2, 5, "기술 인력 보유 정도", rs=5), c(3, 5, "등급"), c(4, 5, "배점"), c(5, 5, "인원"), c(6, 5, "", rs=5)],
        [c(3, 6, "기술사/특급기술자"), c(4, 6, "각 1.0점"), c(5, 6, "")],
        [c(3, 7, "고급기술자"), c(4, 7, "각0.8점"), c(5, 7, "")],
        [c(3, 8, "중급기술자"), c(4, 8, "각0.6점"), c(5, 8, "")],
        [c(3, 9, "초급기술자"), c(4, 9, "각0.4점"), c(5, 9, "")],
        [c(0, 10, "성실성", rs=2), c(1, 10, "4", rs=2), c(2, 10, "부정당업자 종 제재기간", rs=2), c(3, 10, "2년 이상"), c(4, 10, "△2.0", 2), c(6, 10, "", rs=2)],
        [c(3, 11, "3월 미만"), c(4, 11, "△0.3", 2)],
        [c(0, 12, "합계"), c(1, 12, "20"), c(2, 12, "", 4), c(6, 12, "")],
    ]
    src = _mini_hwpx(tmp_path / "s.hwpx", tb(rows))
    assert form_staff_grades([src])[0].get("특급") == 1.0
    v = vault.Vault({}, info={"회사명": "(주)가상", "신용평가등급": "BB+", "신용평가 종류": "기업신용평가등급"},
                    staff=[{"이름": "가1", "등급": "특급", "입사일": "2015-01-01"}, {"이름": "가2", "등급": "고급", "입사일": "2015-01-01"}])
    fill_hwpx(src, tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 11, 26)))
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = {}
    for tc in re.findall(r"<hp:tc>.*?</hp:tc>", xml, re.S):
        col, row = re.search(r'colAddr="(\d+)" rowAddr="(\d+)"', tc).groups()
        got[(int(row), int(col))] = re.sub(r"<[^>]+>", "", tc).strip()
    assert got[(1, 6)] == "4.75" and got[(5, 6)] == "1.8" and got[(10, 6)] == "4", got
    assert [got[(r, 5)] for r in range(6, 10)] == ["1", "1", "0", "0"], got
    assert got[(12, 6)] == "10.55", got


def test_score_column_found_by_empty_cells(tmp_path: Path):
    """(11/26 사용자 '원인 제대로 파악해서 재발하지 않도록') 평점 칸은 머리 이름이 아니라 아래가 빈 열로 확인 —
    '평점 | 평가점수'에서 '평점' 열 아래가 이미 '5점'으로 차 있으면 '평가점수'가 평점 칸. 다 채운 뒤에도 비어 있으면 ⚠."""
    from quantdocs.fill import _cells, _spans
    from quantdocs.selfscore import read_form, score_column_empty

    c = lambda col, row, t="", span=1, rs=1: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                              f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="{rs}"/></hp:tc>')
    rows = [[c(0, 0, "항목"), c(1, 0, "배점"), c(2, 0, "세부 항목"), c(3, 0, "평점"), c(4, 0, "평가점수")],
            [c(0, 1, "경영상태", rs=2), c(1, 1, "5", rs=2), c(2, 1, "BBB0 이상"), c(3, 1, "5점"), c(4, 1, "", rs=2)],
            [c(2, 2, "BB+ 이하"), c(3, 2, "4.5점")]]
    xml = "<hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl>"
    cells = _cells(xml, _spans(xml, "tbl")[0])
    got = read_form(cells)
    assert got and got[0].cell.col == 4, got
    assert score_column_empty(cells)


def test_form_staff_grades_without_score_head(tmp_path: Path):
    """(11/26 사용자 '왜 기술인원 칸이 없어') 평점 칸 머리를 못 알아본 표라도 '기술사/특급기술자 | 각 1.0점 · 고급기술자 | 각0.8점'
    등급표가 있으면 화면 기술인력 고르기 칸용 등급별 점수를 읽음."""
    from quantdocs.selfscore import form_staff_grades

    c = lambda col, row, t="": (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    rows = [[c(0, 0, "구분"), c(1, 0, "등급"), c(2, 0, "배점")], [c(1, 1, "기술사/특급기술자"), c(2, 1, "각 1.0점")], [c(1, 2, "고급기술자"), c(2, 2, "각0.8점")]]
    tb = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    grades, _ = form_staff_grades([_mini_hwpx(tmp_path / "s.hwpx", tb)])
    assert grades == {"기술사": 1.0, "특급": 1.0, "고급": 0.8}


def test_rep_section_filled_roster_blank(tmp_path: Path):
    """(11/26 사용자 '대표자 정보는 왜 갑자기 빠진 거야') '□ 대 표 자 | 응모자(대표자)' 표 + '□ 참여회사 명단 | 공동 수급체' 표가 한 서식 —
    대표자 표는 채우고 공동수급체 줄만 비움(예전엔 서식 전체를 공란)."""
    from quantdocs.fill import _cells, _spans, fill_hwpx

    para = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    head = _c(0, 0, "응모자(대표자)").replace('rowSpan="1"', 'rowSpan="2"')
    rep = [[head, _c(1, 0, "업체명"), _c(2, 0, ""), _c(3, 0, "대표자"), _c(4, 0, "")],
           [_c(1, 1, "주 소"), _c(2, 1, "", 3)]]
    jhead = _c(0, 0, "공동 수급체").replace('rowSpan="1"', 'rowSpan="2"')
    roster = [[jhead, _c(1, 0, "업체명"), _c(2, 0, ""), _c(3, 0, "대표자"), _c(4, 0, "")],
              [_c(1, 1, "주 소"), _c(2, 1, "", 3)]]
    body = para("□ 대 표 자") + _tbl(rep) + para("□ 참여회사 명단") + _tbl(roster)
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    from quantdocs.build import _joint_body
    assert not _joint_body(src)
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍대표", "주소": "가상시 1"})
    fill_hwpx(src, tmp_path / "o.hwpx", v, title="가상 공고")
    xml = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    t = _spans(xml, "tbl")
    a = {(c.row, c.col): c.text.strip() for c in _cells(xml, t[0])}
    b = {(c.row, c.col): c.text.strip() for c in _cells(xml, t[1])}
    assert a[(0, 2)] == "(주)가상" and a[(0, 4)] == "홍대표" and a[(1, 2)] == "가상시 1", a
    assert b[(0, 2)] == "" and b[(0, 4)] == "" and b[(1, 2)] == "", b

def test_placeholder_company_cell_alone(tmp_path: Path):
    """11/27 사용자 지적(부산 창의융합교육원 청렴계약 이행서약서): 서명 표 '서약자 : OOO회사 | 대 표 : | (서명 또는 날인)' —
    대표가 다른 칸이라 회사 자리표시만 남음. 서약자 등 이름표 뒤 '○○○회사'·'OOO업체'만 있는 칸/줄도 회사명."""
    from quantdocs.fill import fill_hwpx

    c = lambda col, t: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                        f'<hp:cellAddr colAddr="{col}" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    body = ("<hp:p><hp:run><hp:tbl><hp:tr>" + c(0, "   서약자 : OOO회사 ") + c(1, "대   표 :") + c(2, "") + c(3, "(서명 또는 날인)")
            + "</hp:tr></hp:tbl></hp:run></hp:p>"
            + '<hp:p><hp:run charPrIDRef="0"><hp:t>신청인 : ○○○업체</hp:t></hp:run></hp:p>'
            + '<hp:p><hp:run charPrIDRef="0"><hp:t>1. ○○○회사(공동수급체대표자)：○○은행</hp:t></hp:run></hp:p>')
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v)
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert re.search(r"서약자 : \(주\)가상", text), text
    assert "OOO회사" not in text
    assert re.search(r"신청인 : \(주\)가상", text), text
    assert "○○○회사(공동수급체대표자)" in text  # 이름표 없는 협정서 문장은 그대로


_SEAL_HEADER = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties>'
                '<hh:paraProperties itemCnt="2">'
                + "".join(f'<hh:paraPr id="{i}"><hh:align horizontal="{a}"/><hh:margin><hc:intent value="0" unit="HWPUNIT"/>'
                          '<hc:left value="0" unit="HWPUNIT"/><hc:right value="0" unit="HWPUNIT"/></hh:margin></hh:paraPr>'
                          for i, a in (("0", "LEFT"), ("7", "CENTER")))
                + '</hh:paraProperties></hh:head>')
_SEAL_PAGE = ('<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:secPr><hp:pagePr width="59528" height="84188"><hp:margin header="2834" '
              'footer="2834" left="5669" right="5669" top="5669" bottom="5669"/></hp:pagePr></hp:secPr></hp:run></hp:p>')


def test_seal_positions_kept_on_every_signature_shape(tmp_path: Path):
    """(11/27 사용자 '서식은 건들지 않는다') 서명 줄 모양마다 이름을 넣어도 '(인)'은 원래 자리 — 서명 줄을 채우는 길이 여럿이라
    모양별로 한 묶음 시험. 서명 규칙을 고칠 때마다 이 시험이 모두 통과해야 함. 공통 검사(rep.seal_moved)가 비어 있어야 함."""
    from quantdocs.fill import _Chars, _seal_spots, fill_hwpx

    p = lambda t, pid="0": f'<hp:p paraPrIDRef="{pid}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    sp = " " * 20
    EXACT = ("쌍점 서명 줄", "대표(자 없이)", "위임장 대표자·대리인")  # 가운데 정렬 묶음은 줄끼리 ":"를 맞추느라(11/16) 이 시험 모양에선 옮겨 감
    shapes = {
        "쌍점 서명 줄": p(f"대 표 자 :{sp}(인)"),
        "쌍점 없는 서약자": p(f"서 약 자{sp}(인)"),
        "서약자 상호 대표자": p(f"서 약 자 상 호{sp}대표자{sp}(인)"),
        "신청인 (주) 성명": p(f"신청인 : 대표자 (주){sp}대표자 성명 :{sp}(인)"),
        "업체 대표 미리 적힘": p(f"서 약 자 : 업체 대표{sp}(인)"),
        "신청인 대표": p(f"신청인 대표{sp}(인)"),
        "자리표시 서명 줄": p("   ○○○업체 대표자 :      ○○○ (인)"),
        "대표(자 없이)": p(f"업 체 명 :{sp}") + p(f"대    표 :{sp}(인)"),
        "상호 아래 성명": p(f"상   호 :{sp}") + p(f"성   명 :{sp}(인)"),
        "가운데 정렬 묶음": p(f"업 체 명 :{sp}", "7") + p(f"주    소 :{sp}", "7") + p(f"대 표 자 :{sp}(인)", "7"),
        # 그리다 위임장(11/27 사용자 지적 — 운리단길): 가운데 정렬, 대리인 줄은 문단 안 줄바꿈 뒤
        "위임장 대표자·대리인": p(f"대표자(대표사) :{sp}(인)", "7")
        + f'<hp:p paraPrIDRef="7"><hp:run charPrIDRef="0"><hp:t>{" " * 10}<hp:lineBreak/>{" " * 12}대리인 :{sp}(인)</hp:t></hp:run></hp:p>',
    }
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선"})
    v.agent = {"성명": "김대리", "주민등록번호": "800101-1******", "주소": "경기 파주", "직위": "이사"}
    for i, (shape, body) in enumerate(shapes.items()):
        src = _mini_hwpx(tmp_path / f"s{i}.hwpx", _SEAL_PAGE + body)
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Contents/header.xml", _SEAL_HEADER)
        rep = fill_hwpx(src, tmp_path / f"o{i}.hwpx", v)
        text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / f"o{i}.hwpx").read("Contents/section0.xml").decode())
        assert re.search(r"홍길동 +\(인\)", text), (shape, text)
        assert rep.seal_moved == [], (shape, rep.seal_moved)
        if shape in EXACT:
            # (11/27 사용자 '미묘하지만 여전히 차이') 쌍점 서명 줄은 빈칸을 값 너비만큼만 빼므로 (인)이 빈칸 한 칸 안쪽 그대로
            sec = lambda f: f"<hs:sec>{zipfile.ZipFile(f).read('Contents/section0.xml').decode()}</hs:sec>"
            before = [x for x, _l, _h in _seal_spots(sec(src), _Chars(_SEAL_HEADER))]
            after = [x for x, _l, _h in _seal_spots(sec(tmp_path / f"o{i}.hwpx"),
                                                    _Chars(zipfile.ZipFile(tmp_path / f"o{i}.hwpx").read("Contents/header.xml").decode()))]
            assert len(before) == len(after) and all(b is not None and a is not None and abs(a - b) < 500
                                                     for a, b in zip(after, before)), (shape, before, after)


def test_grida_delegation_seals_exact_at_14pt(tmp_path: Path):
    """(11/27 사용자 '미묘하지만 여전히 차이') 그리다 위임장 — 14pt 서명 줄 '대표자(대표사) :      (인)' / '⏎ 대리인 :      (인)'.
    예전엔 이름 너비(한글 2칸 + 10% 여유)보다 빈칸을 한 칸 더 빼서 두 줄 (인)이 반 글자쯤 어긋났음 → 글자 모양 너비로 정확히."""
    from quantdocs.fill import _Chars, _seal_spots, fill_hwpx

    header = _SEAL_HEADER.replace('height="1000"', 'height="1400"')
    sp = " " * 19
    body = (f'<hp:p paraPrIDRef="7"><hp:run charPrIDRef="0"><hp:t>{" " * 10}대표자(대표사) :{sp}(인)</hp:t></hp:run></hp:p>'
            f'<hp:p paraPrIDRef="7"><hp:run charPrIDRef="0"><hp:t>{" " * 10}<hp:lineBreak/>{" " * 16}대리인 :{sp}(인)</hp:t></hp:run></hp:p>')
    src = _mini_hwpx(tmp_path / "s.hwpx", _SEAL_PAGE + body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    v.agent = {"성명": "김대리"}
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    sec = lambda f: f"<hs:sec>{zipfile.ZipFile(f).read('Contents/section0.xml').decode()}</hs:sec>"
    before = [x for x, _l, _h in _seal_spots(sec(src), _Chars(header))]
    out = zipfile.ZipFile(tmp_path / "o.hwpx")
    text = re.sub(r"<[^>]+>", "", out.read("Contents/section0.xml").decode())
    assert "홍길동" in text and "김대리" in text, text
    after = [x for x, _l, _h in _seal_spots(sec(tmp_path / "o.hwpx"), _Chars(out.read("Contents/header.xml").decode()))]
    assert len(after) == 2 and all(abs(a - b) <= 350 for a, b in zip(after, before)), (before, after)


def test_company_and_rep_line_seal_restored(tmp_path: Path):
    """(11/27 사용자 '서식과 다르면 같게 하면 되잖아') '업체명:    대표자:    (인)' 한 줄 — 회사명·이름 너비가 원래 빈칸과 달라 '(인)'이 옮겨 가면
    (인) 앞 빈칸으로 원래 자리에, 빈칸이 모자라면 그 줄 채운 값 글자를 줄여서. 알림 없이 (인)은 빈칸 반 칸 안쪽."""
    from quantdocs.fill import _Chars, _seal_spots, fill_hwpx

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    v = vault.Vault({}, info={"회사명": "(주)가상회사", "대표자": "홍길동"})
    for i, body in enumerate([p("업체명:" + " " * 12 + "대표자:" + " " * 12 + "(인)"),
                              p("        업체명 :" + " " * 7 + "      대표자 :" + " " * 7 + "(인)")]):
        src = _mini_hwpx(tmp_path / f"s{i}.hwpx", _SEAL_PAGE + body)
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Contents/header.xml", _SEAL_HEADER)
        rep = fill_hwpx(src, tmp_path / f"o{i}.hwpx", v)
        out = zipfile.ZipFile(tmp_path / f"o{i}.hwpx")
        sec = out.read("Contents/section0.xml").decode()
        assert "(주)가상회사" in sec and "홍길동" in sec, sec
        x0 = _seal_spots(f"<hs:sec>{_SEAL_PAGE}{body}</hs:sec>", _Chars(_SEAL_HEADER))[0][0]
        x1 = _seal_spots(f"<hs:sec>{sec}</hs:sec>", _Chars(out.read("Contents/header.xml").decode()))[0][0]
        assert abs(x1 - x0) < 600 and rep.seal_moved == [], (i, x0, x1, rep.seal_moved)


def test_seal_move_check_catches_pulled_seal():
    """공통 검사는 '(인)'이 이름 옆으로 당겨진 줄을 찾아냄 — 11/20 가운데 정렬 묶음에서 실제로 난 일."""
    from quantdocs.fill import _Chars, seal_moves

    chars = _Chars(_SEAL_HEADER)
    para = lambda t: f'<hs:sec>{_SEAL_PAGE}<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hs:sec>'
    before = para("대 표 자 :" + " " * 20 + "(인)")
    assert seal_moves(before, para("대 표 자 : 홍길동" + " " * 13 + "(인)"), chars) == []
    assert seal_moves(before, para("대 표 자 : 홍길동 (인)"), chars) == ["대 표 자 : 홍길동"]


def test_pledge_officer_rows_blank_and_tab_seal_name_size(tmp_path: Path):
    """(11/30 사용자 제보 — 보안 서약서) '서약 집행자 (담당 공무원)' 소속 칸에 회사명이 들어가던 것 → 비움,
    서약자 '성 명 : [탭…](서명)' 줄의 이름이 탭 폭 어림 때문에 7pt로 줄던 것 → 다른 값과 같은 크기."""
    from quantdocs.fill import fill_hwpx

    tab = '<hp:tab width="4000" leader="0" type="1"/>'

    def para(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = "".join(para(t) for t in (
        "년       월     일",
        f"서   약   자{tab}{tab}{tab}업   체   명 : ",
        f"(용역업체 대표자){tab}직        위 : ",
        f"{tab}{tab}{tab}{tab}성        명 : {tab}{tab}{tab}(서명)",
        f"{tab}{tab}{tab}{tab}생 년  월 일 : ",
        f"서약  집행자{tab}{tab}{tab}소        속 : ",
        f"(담당 공무원){tab}{tab}{tab}직        위 :",
        f"{tab}{tab}{tab}{tab}성        명 : {tab}{tab}{tab}(서명)",
        f"{tab}{tab}{tab}{tab}생 년  월 일 :"))
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "대표자 주민등록번호": "670222-2******"})
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", '<hh:head><hh:charProperties><hh:charPr id="0" height="1200"></hh:charPr></hh:charProperties>'
                                          '<hh:paraPr id="0"><hh:align horizontal="LEFT"/></hh:paraPr></hh:head>')
    fill_hwpx(src, tmp_path / "o.hwpx", v)
    z = zipfile.ZipFile(tmp_path / "o.hwpx")
    xml = z.read("Contents/section0.xml").decode()
    text = re.sub(r"<[^>]+>", "", xml)
    assert "명 : 홍길동" in text, text
    assert text.count("(주)가상") == 1, text  # 서약자 업체명만, 집행자 소속은 비움
    head = z.read("Contents/header.xml").decode()
    used = set(re.findall(r'charPrIDRef="(\d+)"', xml))
    heights = {re.search(rf'<hh:charPr id="{i}"[^>]*height="(\d+)"', head).group(1) for i in used}
    assert heights == {"1200"}, heights  # 값이 7pt로 줄지 않음


def test_merge_keeps_head_when_fill_adds_paragraphs(tmp_path: Path):
    """12/03 사용자 제보(충북수학체험센터 '왜 통합서식에 서식 4·5·13이 없어'): 채우면서 긴 주소를 다음 문단으로 넘기면
    문단이 늘어나는데, 잇기가 뒤에서 원래 문단 수만큼만 가져와 맨 앞 '[서식 N]' 줄이 빠졌음."""
    from quantdocs import forms_cut

    para = lambda t, brk="0": f'<hp:p paraPrIDRef="0" pageBreak="{brk}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    first = '<hp:p paraPrIDRef="9"><hp:run charPrIDRef="7"><hp:secPr/><hp:ctrl><hp:colPr/></hp:ctrl><hp:t>표지</hp:t></hp:run></hp:p>'
    src = tmp_path / "rfp.hwpx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/header.xml", '<hh:head xmlns:hh="h" secCnt="1"><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
        z.writestr("Contents/section0.xml", f'<hs:sec>{first}{para("목차")}{para("[서식 1] 보안서약서", "1")}{para("주 소 :")}'
                                            f'{para("[서식 2] 서약서", "1")}{para("내용 2")}</hs:sec>')
    forms = forms_cut.cut(src, tmp_path / "cut")
    f1 = tmp_path / "cut" / forms[0].file
    with zipfile.ZipFile(f1) as z:  # 채운 것처럼 — 주소가 넘쳐 다음 문단이 하나 늘어남
        items = {n: z.read(n) for n in z.namelist()}
    x = items["Contents/section0.xml"].decode()
    x = x.replace("주 소 :</hp:t></hp:run></hp:p>", "주 소 : 경기도 파주시</hp:t></hp:run></hp:p>" + para("솔바위골길 75"))
    items["Contents/section0.xml"] = x.encode()
    with zipfile.ZipFile(f1, "w") as z:
        for n, b in items.items():
            z.writestr(n, b)
    out = forms_cut.merge(src, [(f, tmp_path / "cut" / f.file) for f in forms], tmp_path / "merged.hwpx", fit_pages=False)
    xml = zipfile.ZipFile(out).read("Contents/section0.xml").decode()
    for t in ("[서식 1] 보안서약서", "솔바위골길 75", "[서식 2] 서약서", "내용 2"):
        assert t in xml
    assert xml.count("<hp:secPr/>") == 1


def test_signer_company_placeholders_and_pledge_blanks(tmp_path: Path):
    """12/03 사용자 지적(충북수학체험센터): 청렴서약서 '서 약 자 : ○○○사 대표 ○○○'·자체평가표 '서 약 자 : 제안업체명 대표 ○○○'의 회사 자리,
    안전보건관리 준수 서약서 '대표자 :          인'(쌍점 + 괄호 없는 '인')·'(        )는 본 용역을 수행함에 있어'가 비었음."""
    from quantdocs.fill import fill_hwpx

    para = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = (para("서 약 자 : ○○○사   대표 ○○○ (서명 또는 날인)") + para("서 약 자 : 제안업체명  대표 ○○○ (서명 또는 날인)")
            + para("(         )는 본 용역을 수행함에 있어 위에 언급한 내용대로 계약을 성실히 이행할 것을 확약합니다.")
            + para("                         대표자 :                인"))
    for company, josa in (("(주)그리다", "는"), ("(주)지일", "은")):
        v = vault.Vault({}, info={"회사명": company, "대표자": "홍길동"})
        fill_hwpx(_mini_hwpx(tmp_path / "p.hwpx", body), tmp_path / "po.hwpx", v)
        text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "po.hwpx").read("Contents/section0.xml").decode())
        assert text.count(f"서 약 자 : {company}") == 2 and text.count("대표 홍길동") == 2, text
        assert f"{company}{josa} 본 용역을" in text, text
        assert re.search(r"대표자 : 홍길동\s+인", text), text


def test_signer_table_name_seal_is_rep(tmp_path: Path):
    """12/03 사용자 제보(진주 서식 6 서약서): 끝 서명 표 '주사무소 소재지 | : … / 상 호 | : (주)… / 성 명 | : | (인) / 생년월일(법인등록번호) | : …'에서
    성명이 빔 — '성명'은 개인 칸 비움 규칙에 걸림. 같은 줄에 도장 칸, 같은 표에 상호가 있으면 성명 = 대표자. 도장 칸 없는 '성명'은 그대로 비움."""
    from quantdocs.fill import fill_hwpx

    P = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    cell = lambda col, row, t: (f'<hp:tc><hp:subList>{P(t)}</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/>'
                                f'<hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    tbl = lambda rows: '<hp:p><hp:run><hp:tbl>' + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + '</hp:tbl></hp:run></hp:p>'
    info = {"회사명": "(주)가상", "대표자": "홍길동"}
    body = tbl([[cell(0, 0, "상 호"), cell(1, 0, ":"), cell(2, 0, "")],
                [cell(0, 1, "성 명"), cell(1, 1, ":"), cell(2, 1, "(인)")]])
    body += tbl([[cell(0, 0, "상 호"), cell(1, 0, "")], [cell(0, 1, "성 명"), cell(1, 1, "")]])
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info=info))
    text = re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert text.count("홍길동") == 1 and re.search(r"성 명\|+: ?홍길동\|+\(인\)", text), text


def test_signer_line_label_word_placeholder(tmp_path: Path):
    """12/03 사용자 제보(진주 서약서): '서약자 : 업체명         대표자  ○○○  인' — 회사 자리엔 낱말 '업체명'만, 대표자 자리엔 ○○○.
    기입란에 적힌 서식 글은 지우고 회사명·대표자를 넣음('인' 자리는 그대로)."""
    from quantdocs.fill import fill_hwpx

    P = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "s.hwpx", P("서약자 : 업체명         대표자  ○○○  인"))
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert re.search(r"서약자 : \(주\)가상 {2,}대표자  홍길동 +인", text) and "업체명" not in text and "○" not in text, text


def test_placeholder_signer_lines_bare_seal(tmp_path: Path):
    """12/03 원인 정리: 자리표시 서명 줄 규칙들이 '(인)'만 받아 괄호 없는 '인'으로 끝나는 줄은 통째로 안 걸렸음."""
    from quantdocs.fill import fill_hwpx

    P = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "s.hwpx", P("서 약 자 : 회사명 ○○○") + P("대  표  ○○○  인") + P("○○○회사 대표 ○○○ 인"))
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert "○" not in text and text.count("홍길동") == 2 and text.count("(주)가상") == 2, text


def test_signature_slots_any_shape(tmp_path: Path):
    """12/03 사용자 '어떤 서식이든': 서명 줄 자리표시 칸은 모양에 상관없이 회사명·대표자로."""
    from quantdocs.fill import fill_hwpx

    P = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    lines = [
        "확약자 : [회사명]      대표이사 [성명]   (인)",
        "신청인 : 상호명        대표자 : ○○○   (서명 또는 날인)",
        "위임자 : 법인명        대표 ○ ○ ○ 인",
        "서약자 : ○○○   (인)",
        "서약자: ○○○(업체명) 대표  ○○○ (인)",
    ]
    for i, line in enumerate(lines):
        src = _mini_hwpx(tmp_path / f"s{i}.hwpx", P(line))
        fill_hwpx(src, tmp_path / f"o{i}.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
        text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / f"o{i}.hwpx").read("Contents/section0.xml").decode())
        assert "홍길동" in text and "○" not in text and "[" not in text, (line, text)
        if i != 3:
            assert "(주)가상" in text and not re.search(r"회사명|상호명|법인명|업체명", text), (line, text)
    # 서약 문장 첫머리 '○○○(업체명)은' — 조사는 회사명 받침에 맞춤
    for k, (co, josa) in enumerate([("(주)지일", "은"), ("(주)그리다", "는")]):
        src = _mini_hwpx(tmp_path / f"b{k}.hwpx", P(" ○○○(업체명)은 본 사업을 수행함에 있어 성실히 이행할 것을 확약합니다."))
        fill_hwpx(src, tmp_path / f"c{k}.hwpx", vault.Vault({}, info={"회사명": co, "대표자": "홍길동"}))
        text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / f"c{k}.hwpx").read("Contents/section0.xml").decode())
        assert f"{co}{josa} 본 사업" in text and "○" not in text, text


def test_receipt_number_from_ref_no_without_gonggo(tmp_path: Path):
    """12/04 사용자 제보(화성 우리꽃식물원) — 참조번호 '화성시 공원녹지사업소 2026-214호'('공고 제' 없음)라 접수번호 '제2026-   호'가 비었음."""
    from quantdocs.fill import agency_notice_no, fill_hwpx

    c = lambda col, row, t: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                             f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    body = ("<hp:p><hp:run><hp:tbl><hp:tr>" + c(0, 0, "접   수   번   호") + c(1, 0, " 제2026-          호") + "</hp:tr><hp:tr>"
            + c(0, 1, "업  체  명") + c(1, 1, "") + "</hp:tr></hp:tbl></hp:run></hp:p>")
    no = agency_notice_no({"참조번호": "화성시 공원녹지사업소 2026-214호"})
    assert no == ("2026", "214")
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", v, notice_no=no)
    text = re.sub(r"\|+", "|", re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    assert "제2026-214" in text and "호" in text, text


def test_bare_byeolji_form_heads(tmp_path: Path):
    """12/04 사용자 제보(국립김해박물관 세계유산 특별전 제안요청서): 서식 머리가 괄호 없이 '별지 제1호 서식  사업수행능력평가서 표지'라
    하나도 못 찾아 한글 첨부가 있는데도 '서식이 PDF에만 있음' → 줄 맨 앞 '별지 제N호 서식 + 제목'도 머리. 본문 '(서식13호)에 작성'은 아님."""
    from quantdocs import build, forms_cut

    para = lambda t, brk="0": f'<hp:p paraPrIDRef="0" pageBreak="{brk}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    src = tmp_path / "rfp.hwpx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/header.xml", '<hh:head xmlns:hh="h" secCnt="1"><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
        z.writestr("Contents/section0.xml", f'<hs:sec>{para("- 모든 질의는 서면질의서(서식13호)에 작성하여 제출")}'
                                            f'{para("별지 제1호 서식  사업수행능력평가서 표지", "1")}{para("업체명")}'
                                            f'{para("별지 제2호 서식  제안사의 일반현황", "1")}{para("대표자")}</hs:sec>')
    forms = forms_cut.cut(src, tmp_path / "cut")
    assert [f.no for f in forms] == ["1", "2"]
    assert build._form_heads(src) == 2
    assert not build._hwp_needed(["1", "2"], [src], {})


def test_suwon_bond_notice_slot_and_joint_member_block(tmp_path: Path):
    """12/07 제보(수원 입찰보증금 지급각서): '❍ 공 고 번 호 :  입찰공고 제2026-     호'가 빔 — 쌍점 뒤가 빈 줄만 채웠음.
    기관 공고번호가 있으면 서식 글 그대로 '-' 뒤 번호, 없으면 나라장터 번호. '공동참여회사' 묶음(머리 앞 기호 없음)은 다른 회사 칸이라 비움."""
    from quantdocs.fill import fill_hwpx

    def p(t):
        return f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'

    def block(head):
        return (p(f"{head}   업 체 명 :") + p("             주    소 :") + p("             대 표 자 :              (인)")
                + p("             전화번호 :"))
    body = p("❍ 공 고 번 호 :  입찰공고 제2026-     호 ") + p("2026.    .    .") + block("대 표 회 사") + p("") + block("공동참여회사") + p("수원시장  귀하")
    src = _mini_hwpx(tmp_path / "bond.hwpx", body)
    info = {"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선", "전화번호": "033-000-0000"}
    for nn, want in ((("2026", "3051"), "입찰공고 제2026-3051 호"), (None, "R26BK01870000-000")):
        fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info=dict(info)), g2b_no="R26BK01870000-000", notice_no=nn)
        out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode().replace("", "")
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", out))
        assert want in text, text[:200]
        lead, rest = text.split("공동참여회사", 1)
        assert "(주)가상" in lead and "033-000-0000" in lead
        assert "(주)가상" not in rest and "홍길동" not in rest and "강원" not in rest and "033" not in rest


def test_blank_receipt_no_gets_agency_no(tmp_path: Path):
    """12/07 사용자 결정(수원 접수증): 빈 '접수번호' 칸 = 기관 공고번호 '제2026-3051호'(11/25 '비움'을 대체). 기관 번호를 모르면 비움."""
    from quantdocs.fill import fill_hwpx

    def c(col, row, text):
        return (f'<hp:tc><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    body = ('<hp:p><hp:run><hp:tbl>'
            f'<hp:tr>{c(0, 0, "접수번호")}{c(1, 0, "")}{c(2, 0, "접수일자")}{c(3, 0, "2026.  .  .")}</hp:tr>'
            f'<hp:tr>{c(0, 1, "업 체 명")}{c(1, 1, "")}{c(2, 1, "대 표 자")}{c(3, 1, "")}</hp:tr></hp:tbl></hp:run></hp:p>')
    src = _mini_hwpx(tmp_path / "r.hwpx", body)
    for nn, want in ((("2026", "3051"), True), (None, False)):
        fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}),
                  g2b_no="R26BK01870000-000", notice_no=nn)
        out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode().replace("", "")
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", out))
        assert ("제2026-3051호" in text) is want and "R26BK" not in text and "(주)가상" in text


def test_merge_keeps_sec_pr_when_form_starts_section(tmp_path: Path):
    """12/21 전남도청 조형물 통합서식('문서가 손상되었거나 변조되었을 가능성'): 구역 둘째·셋째가 서식 머리 문단부터 시작하면
    본문에서 쪽 설정을 빼고(`_drop_sec_pr`) 다시 안 넣어 그 구역에 쪽 설정이 없었음 → 구역마다 쪽 설정 하나."""
    from quantdocs import forms_cut

    para = lambda t, brk="0": f'<hp:p paraPrIDRef="0" pageBreak="{brk}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    sec1 = '<hp:p paraPrIDRef="9"><hp:run charPrIDRef="7"><hp:secPr/><hp:ctrl><hp:colPr/></hp:ctrl><hp:t>〈서식 1〉 참가신청서</hp:t></hp:run></hp:p>'
    sec2 = '<hp:p paraPrIDRef="9"><hp:run charPrIDRef="7"><hp:secPr/><hp:ctrl><hp:colPr/></hp:ctrl><hp:t>〈서식 2〉 위임장</hp:t></hp:run></hp:p>'
    src = tmp_path / "rfp.hwpx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/header.xml", '<hh:head xmlns:hh="h" secCnt="2"><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
        z.writestr("Contents/section0.xml", f'<hs:sec>{sec1}{para("내용 1")}</hs:sec>')
        z.writestr("Contents/section1.xml", f'<hs:sec>{sec2}{para("내용 2")}</hs:sec>')
    forms = forms_cut.cut(src, tmp_path / "cut")
    assert len(forms) == 2
    out = forms_cut.merge(src, [(f, tmp_path / "cut" / f.file) for f in forms], tmp_path / "merged.hwpx", fit_pages=False)
    z = zipfile.ZipFile(out)
    for name in ("Contents/section0.xml", "Contents/section1.xml"):
        xml = z.read(name).decode()
        assert xml.count("<hp:secPr/>") == 1, name


def test_seal_tail_corporate_seal_label(tmp_path: Path):
    """12/21 전남도청 조형물 사용인감계: '대 표 자 :        (법인인감)' 줄에 대표자 이름이 빠졌음 — 도장 글을 '(인)'·'(서명…)'만 알아봤음."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    body = ('<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>상    호 : </hp:t></hp:run></hp:p>'
            '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>대 표 자 :' + " " * 40 + '(법인인감)</hp:t></hp:run></hp:p>')
    fill_hwpx(_mini_hwpx(tmp_path / "p.hwpx", body), tmp_path / "o.hwpx", v)
    x = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = re.sub(r"<[^>]+>", "", "".join(re.findall(r"<hp:t\b[^>]*>(.*?)</hp:t>", x, re.S)))
    assert "홍길동" in got and got.rstrip().endswith("(법인인감)"), got


def test_label_line_with_any_short_paren_tail_filled(tmp_path: Path):
    """12/21 사용자 '(법인인감)이 없다 하더라도 앞에 대표자 :가 있잖아' — 쌍점 뒤에 짧은 괄호 덧붙임만 있어도 이름표 줄."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    body = '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>대 표 자 :' + " " * 30 + '(확인용)</hp:t></hp:run></hp:p>'
    fill_hwpx(_mini_hwpx(tmp_path / "p.hwpx", body), tmp_path / "o.hwpx", v)
    x = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = re.sub(r"<[^>]+>", "", "".join(re.findall(r"<hp:t\b[^>]*>(.*?)</hp:t>", x, re.S)))
    assert "홍길동" in got and got.rstrip().endswith("(확인용)"), got


def test_bare_rep_name_line_with_tab_inside_label(tmp_path: Path):
    """12/21 전남도청 조형물 '대 표 자 <탭>성 명      (서명 또는 인)' — 이름표 '대표자 성명' 사이에 탭이 끼어 대표자 이름이 빠졌음."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    inner = '<hp:tab width="4000" leader="0" type="1"/>  대 표 자 <hp:tab width="300" leader="0" type="1"/>성 명' + " " * 15 + "(서명 또는 인)"
    body = f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{inner}</hp:t></hp:run></hp:p>'
    fill_hwpx(_mini_hwpx(tmp_path / "p.hwpx", body), tmp_path / "o.hwpx", v)
    x = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = re.sub(r"<[^>]+>", "", "".join(re.findall(r"<hp:t\b[^>]*>(.*?)</hp:t>", x, re.S)))
    assert "홍길동" in got and got.rstrip().endswith("(서명 또는 인)"), got


def test_placeholder_rep_line_with_two_seal_marks(tmp_path: Path):
    """12/21 '서 약 자 : ○○○회사 / 대 표 : ○ ○ ○ (인) (서명 또는 날인)' — 도장 표시가 둘 이어져 자리표시 규칙이 안 걸렸음."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = p("서 약 자 : ○○○회사") + p("대   표 : ○ ○ ○ (인) (서명 또는 날인)")
    fill_hwpx(_mini_hwpx(tmp_path / "p.hwpx", body), tmp_path / "o.hwpx", v)
    x = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    ts = [re.sub(r"<[^>]+>", "", t) for t in re.findall(r"<hp:t\b[^>]*>(.*?)</hp:t>", x, re.S)]
    assert "(주)가상" in ts[0] and "홍길동" in ts[1] and "○" not in ts[1] and ts[1].rstrip().endswith("(인) (서명 또는 날인)"), ts


def test_one_line_signer_affiliation_rank_name(tmp_path: Path):
    """12/21 '소속:    직위:    성명(대표자)    (인)' 한 줄 서명 — 소속 = 회사명, 직위 = 대표이사, 성명 = 대표자."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    body = ('<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>            소속:          직위:            성명(대표자)    </hp:t></hp:run>'
            '<hp:run charPrIDRef="0"><hp:t>    </hp:t></hp:run><hp:run charPrIDRef="0"><hp:t>(인)</hp:t></hp:run></hp:p>')
    fill_hwpx(_mini_hwpx(tmp_path / "p.hwpx", body), tmp_path / "o.hwpx", v)
    x = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = re.sub(r"<[^>]+>", "", "".join(re.findall(r"<hp:t\b[^>]*>(.*?)</hp:t>", x, re.S)))
    assert re.search(r"소속:\s*\(주\)가상\s+직위:\s*대표이사\s+성명\(대표자\)\s*홍길동\s+\(인\)", got), got


def test_track_table_totals_split_and_merged_label_first_row(tmp_path: Path):
    """12/21 전남도청 조형물 서식 10 — ① '누계금액'/'누계건수' 줄에 같은 값이 둘 다 들어감 ② 세로로 합친 '수행실적' 칸의 첫 줄이 비어 있음
    ③ 표가 한 쪽을 넘으면 합친 칸이 줄을 통째로 밀어 표가 세 쪽으로 나뉨 → 합친 칸을 줄마다 칸으로 나눔."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head xmlns:hh="h"><hh:refList><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"><hh:ratio hangul="100"/>'
              '</hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="LEFT"/>'
              '<hh:lineSpacing type="PERCENT" value="160"/></hh:paraPr></hh:paraProperties></hh:refList></hh:head>')
    page = ('<hp:p><hp:run><hp:secPr><hp:pagePr width="59528" height="84188"><hp:margin header="2834" footer="2834" left="5669" '
            'right="5669" top="5669" bottom="5669"/></hp:pagePr></hp:secPr></hp:run></hp:p>')

    def cell(c, r, t, w, h=3000, rs=1):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{c}" rowAddr="{r}"/><hp:cellSpan colSpan="1" rowSpan="{rs}"/>'
                f'<hp:cellSz width="{w}" height="{h}"/></hp:tc>')

    n_rows, W = 14, [3000, 6000, 4000, 5000]
    rows = [[cell(i, 0, h, W[i]) for i, h in enumerate(["연번", "사업명", "사업기간", "계약금액(천원)"])],
            [cell(0, 1, "누계금액", W[0])] + [cell(i, 1, "", W[i]) for i in range(1, 4)],
            [cell(0, 2, "누계건수", W[0])] + [cell(i, 2, "", W[i]) for i in range(1, 4)],
            [cell(0, 3, "수행실적", W[0], 3000 * n_rows, n_rows)] + [cell(i, 3, "", W[i]) for i in range(1, 4)]]
    rows += [[cell(i, r, "", W[i]) for i in range(1, 4)] for r in range(4, 3 + n_rows)]
    body = page + ('<hp:p><hp:run><hp:tbl pageBreak="NONE" repeatHeader="1"><hp:sz width="18000" height="60000"/>'
                   '<hp:pos treatAsChar="1" affectLSpacing="0"/>'
                   + "".join("<hp:tr>" + "".join(x) + "</hp:tr>" for x in rows)
                   + '</hp:tbl></hp:run><hp:linesegarray><hp:lineseg/></hp:linesegarray></hp:p>')
    src = _mini_hwpx(tmp_path / "t.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    tracks = [{"사업명": f"가상 전시관 전시물 제작 설치 사업 {i}", "준공일": _dt.date(2025, 1, i), "계약금액(원)": 100_000_000} for i in range(1, n_rows + 1)]
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), tracks=tracks)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    trs = re.findall(r"<hp:tr>.*?</hp:tr>", sec, re.S)
    txt = lambda tr: [re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<hp:tc>.*?</hp:tc>", tr, re.S)]
    amount_row, count_row = txt(trs[1]), txt(trs[2])
    assert "14건" not in "".join(amount_row) and "1,400,000" in "".join(amount_row), amount_row
    assert "14건" in "".join(count_row) and "1,400,000" not in "".join(count_row), count_row
    assert "사업 1" in "".join(txt(trs[3])) and "사업 14" in "".join(txt(trs[16])), [txt(t)[1:2] for t in trs[3:5]]  # 합친 칸의 첫 줄도 실적
    assert 'rowSpan="14"' not in sec  # 줄마다 나눔
    assert all(len(re.findall(r"<hp:tc>", t)) == 4 for t in trs[3:]), [len(re.findall(r"<hp:tc>", t)) for t in trs]


def test_bare_signer_with_rep_paren_label(tmp_path: Path):
    """12/21 '서 약 자(대표자)          (인)' — 이름표 뒤 '(대표자)' 괄호 때문에 쌍점 없는 서명 줄 규칙이 안 걸렸음."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    body = '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>서 약 자(대표자)' + " " * 30 + "(인)</hp:t></hp:run></hp:p>"
    fill_hwpx(_mini_hwpx(tmp_path / "p.hwpx", body), tmp_path / "o.hwpx", v)
    x = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    got = re.sub(r"<[^>]+>", "", "".join(re.findall(r"<hp:t\b[^>]*>(.*?)</hp:t>", x, re.S)))
    assert "서 약 자(대표자)" in got and "홍길동" in got and got.rstrip().endswith("(인)"), got


def test_colon_value_that_overflows_label_cell_goes_right(tmp_path: Path):
    """12/22 사용자 규칙(고려대 세종 서식 12): ':' 뒤 값은 ': ' 바로 옆 — 좁은 이름표 칸에 안 들어가 다음 줄로 밀릴 값은 오른쪽 빈 칸에.
    한 줄에 들어가는 칸은 그 칸 ': ' 뒤 그대로."""
    from quantdocs.fill import fill_hwpx

    header = ('<hh:head><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1300" useFontSpace="0"><hh:ratio hangul="100"/>'
              '<hh:spacing hangul="0"/></hh:charPr></hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0">'
              '<hh:align horizontal="JUSTIFY"/><hh:margin><hc:intent value="0"/><hc:left value="0"/></hh:margin></hh:paraPr></hh:paraProperties></hh:head>')
    cell = lambda col, row, t, w: (f'<hp:tc><hp:subList vertAlign="CENTER"><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
                                   f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                                   f'<hp:cellSz width="{w}" height="2414"/><hp:cellMargin left="510" right="510" top="141" bottom="141"/></hp:tc>')
    for width, moved, size in ((8650, True, 1300), (20000, False, 1300), (7400, True, 900)):  # 작은 이름표 + 11pt 값
        trs = [cell(0, 0, "서   약   자", 14876) + cell(1, 0, "직     위 :", width) + cell(2, 0, "", 16008)]
        body = "<hp:p><hp:run><hp:tbl>" + "".join(f"<hp:tr>{t}</hp:tr>" for t in trs) + "</hp:tbl></hp:run></hp:p>"
        src = _mini_hwpx(tmp_path / f"w{width}-{size}.hwpx", body)
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Contents/header.xml", header.replace('height="1300"', f'height="{size}"'))
        fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}), sign_only=True)
        sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        got = [re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<hp:tc>.*?</hp:tc>", sec, re.S)]
        assert got[1:] == (["직     위 :", "대표이사"] if moved else ["직     위 : 대표이사", ""]), got


def test_participant_pledge_table_filled(tmp_path: Path):
    """12/22 사용자(고려대 세종 서식 12 보안서약서(참여자)): 서명 표 '(업체참여자)'의 업체명·직위·성명·생년월일을 채움.
    빈 칸·'(서명)' 칸이 사이에 있어도 생년월일까지, '(참여인력용)' 서약서는 그대로 비움."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    table = (p("서   약   자") + p("업 체 명 :") + p("") + p("") + p("(업체참여자)") + p("직     위 :") + p("") + p("") + p("")
             + p("성     명 :") + p("") + p("(서명)") + p("") + p("생년월일 :"))
    body = (p("【서식 12】보안서약서 (참여자)") + table + p("보안서약서(참여인력용)") + p("서   약   자") + p("직     위 :"))
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    info = {"회사명": "(주)가상", "대표자": "홍길동", "대표자 주민등록번호": "700101-1******"}
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info=info), sign_only=True)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    lines = [re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", m)) for m in re.findall(r"<hp:p\b[^>]*>(?:(?!<hp:p\b).)*?</hp:p>", sec, re.S)]
    got = [x for x in lines if x.startswith(("업체명", "직위", "성명", "생년월일"))]
    assert got == ["업체명:(주)가상", "직위:대표이사", "성명:홍길동", "생년월일:1970.01.01.", "직위:"], got
    other = (p("청렴서약서") + p("서   약   자") + p("업 체 명 :") + p("대 표 자 :      (인)")
             + p("○ 공동제안자") + p("업 체 명 :") + p("대 표 자 :      (인)"))
    fill_hwpx(_mini_hwpx(tmp_path / "j.hwpx", other), tmp_path / "jo.hwpx", vault.Vault({}, info=info), sign_only=True)
    sec = zipfile.ZipFile(tmp_path / "jo.hwpx").read("Contents/section0.xml").decode()
    assert sec.count("(주)가상") <= 1, re.sub(r"<[^>]+>", " ", sec)


def test_unfilled_check_sees_value_beside_label_in_framed_table():
    """12/22 사용자 제보(고려대 세종 서식 12): 바깥 테두리 표 안 서명 표의 '업 체 명 : | 값'은 '채우지 못한 칸'이 아님, 옆 칸이 비면 알림."""
    from quantdocs.fill import unfilled_slots

    def tc(col, inner):
        return (f'<hp:tc><hp:subList>{inner}</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="0"/>'
                '<hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="1000" height="100"/></hp:tc>')
    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    tbl = lambda cells: f'<hp:tbl rowCnt="1" colCnt="3"><hp:tr>{cells}</hp:tr></hp:tbl>'

    def page(value, last):
        inner = tbl(tc(0, p("업 체 명 :")) + tc(1, p(value)) + tc(2, p(last)))
        outer = tbl(tc(0, p("보안서약서") + f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0">{inner}</hp:run></hp:p>' + p("귀하")))
        return f'<hs:sec><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0">{outer}</hp:run></hp:p></hs:sec>'

    assert unfilled_slots(page("(주)가상", ""), True) == []
    assert set(unfilled_slots(page("", ""), True)) == {"문단: 업체명"}
    assert set(unfilled_slots(page("(서명)", ""), True)) == {"문단: 업체명"}


def test_every_bidder_pledge_filled_once(tmp_path: Path):
    """12/22 사용자(국립경주박물관): 단독 참가자도 내는 '합의각서'는 채움, 똑같은 서명 묶음이 두 번이면 첫 묶음에만. 공동수급체 합의각서는 공란."""
    from quantdocs.build import _blank_form
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    block = p("주     소:") + p("업  체  명:") + p("성명(대표):                 (인)") + p("전화번호:")
    body = (p("합 의 각 서") + p("상기 입찰에 공모함에 있어 규정을 준수하며, 공동수급체를 결성할 경우에는 합의한 금액으로 제안")
            + p("2026.   .   .") + p("") + block + p("") + block + p("") + p("국립경주박물관장 귀하"))
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    assert not _blank_form("합의각서", src)
    assert _blank_form("공동수급체 합의각서", src) and _blank_form("공동수급표준협정서", src)
    only = _mini_hwpx(tmp_path / "j.hwpx", p("공동수급체 구성원은 다음과 같이 합의한다") + block)
    assert _blank_form("합의각서", only)

    info = {"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원특별자치도 정선군", "전화번호": "033-000-0000"}
    for i, sign_only in enumerate((True, False)):
        out = tmp_path / f"o{i}.hwpx"
        fill_hwpx(src, out, vault.Vault({}, info=info), sign_only=sign_only)
        sec = zipfile.ZipFile(out).read("Contents/section0.xml").decode()
        for value in ("(주)가상", "홍길동", "정선군", "033-000-0000"):
            want = 0 if sign_only and value.startswith("033") else 1  # 직접 기입 서식은 서명 줄만(전화번호 안 넣음)
            assert sec.count(value) == want, (value, sign_only, re.sub(r"<[^>]+>", " ", sec))

    from quantdocs.fill import unfilled_slots

    long = dict(info, 주소="강원특별자치도 정선군 남면 무릉2로 64(공장1층) 길고 긴 주소 덧붙임 두 번째 줄로 넘어가는 주소")
    for vals, expect in ((long, False), ({}, True)):
        out = tmp_path / "u.hwpx"
        fill_hwpx(src, out, vault.Vault({}, info=vals))
        got = unfilled_slots(zipfile.ZipFile(out).read("Contents/section0.xml").decode())
        assert bool(got) == expect, got


def test_toc_rows_with_page_numbers_are_not_forms():
    """12/22 사용자(국립경주박물관): 목차 줄 '[서식 17호] 질의서    45'는 서식이 아님 — 본문이 통합서식에 붙지 않음. 앞 서식은 목차 줄에서 끝."""
    from quantdocs.forms_cut import find_forms

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    toc = p("    [서식 17호] 질의서    45") + p('[서식 18호] 동의서<hp:tab width="100"/>46') + p("[서식 19호] 확인서 ········ 47")
    body = p("Ⅰ. 제안공모 개요") + p("사업명")
    real = p("[서식 16호] ") + p("개인정보 동의서") + p("국립경주박물관장 귀하")
    for xml in (real + toc + body, toc + body + real):
        forms = find_forms({"Contents/section0.xml": f"<hs:sec>{xml}</hs:sec>"})
        assert [f.no for f in forms] == ["16"] and len(forms[0].paras) == 3, [(f.no, [x.text for x in f.paras]) for f in forms]


def test_bond_underscore_blanks_and_bid_price(tmp_path: Path):
    """12/22 사용자 제보(고려대 세종 입찰보증금 지급 확약서): '(용역예산) 금50,000,000원'을 기초금액으로 읽고 '입찰가격 : ______원'·'입찰보증금액 : ______원'을 채움.
    다음 줄이 보증금이 아닌 '입찰가격'(가격제안서)은 비움."""
    from quantdocs.fill import basis_amount, fill_hwpx

    assert basis_amount({"제안요청서": "라. (용역예산) 금50,000,000원(금오천만원), VAT 포함"})[0] == 50_000_000
    run = lambda t: f'<hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run>'
    p = lambda *t: f'<hp:p paraPrIDRef="0">{"".join(run(x) for x in t)}</hp:p>'
    body = (p("□ ", "입찰가격 :", " _____________원 (부가가치세 포함)") + p("금 액")
            + p("입찰보증금 지급 확약서") + p("□ ", "입찰가격 :", " ______________원") + p("")
            + p("□ ", "입찰보증금액 :", " _________________원", "(입찰가격의 5%)"))
    src = _mini_hwpx(tmp_path / "b.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), basis=50_000_000)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    lines = [re.sub(r"<[^>]+>", "", m) for m in re.findall(r"<hp:p\b.*?</hp:p>", sec, re.S)]
    assert lines[0] == "□ 입찰가격 : _____________원 (부가가치세 포함)", lines
    assert lines[3] == "□ 입찰가격 : 50,000,000원" and lines[5] == "□ 입찰보증금액 : 2,500,000원(입찰가격의 5%)", lines


def test_bond_short_amount_label(tmp_path: Path):
    """12/22 사용자 제보(고려대 세종 입찰참가 신청서): '• 보    증    액:        원' = 입찰보증금. 다른 보증('하자 보증액')은 비움."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = p("입찰보증금 지급 확약") + p(" • 보 증 율: 입찰가격의 5%") + p(" • 보    증    액:        원") + p(" • 하자 보증액:        원")
    src = _mini_hwpx(tmp_path / "b.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), basis=50_000_000)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    lines = [re.sub(r"<[^>]+>", "", m) for m in re.findall(r"<hp:p\b.*?</hp:p>", sec, re.S)]
    assert lines[2] == " • 보    증    액: 2,500,000 원", lines
    assert lines[3] == " • 하자 보증액:        원", lines


def test_applicant_org_name(tmp_path: Path):
    """12/22 사용자 요청(고려대 세종 서식 8 가격제안 산출내역): '□ 신청기관명 :        (인)' = 회사명."""
    from quantdocs.fill import fill_hwpx

    body = '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>□ 신청기관명 :                    (인)</hp:t></hp:run></hp:p>'
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    rep = fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    assert "(주)가상" in re.sub(r"<[^>]+>", "", sec), sec
    assert sec.count("<hp:p ") == 1 and not rep.seal_moved, (sec, rep.seal_moved)  # 문단은 안 늘고 '(인)'은 원래 자리


def test_center_sign_block_aligned_ignoring_trailing_spaces(tmp_path: Path):
    """12/22 사용자 제보(고려대 세종 서식 10 서약서): 원본은 '회 사 명 / 주 소 / 대 표 자'가 나란함(한글은 줄 끝 빈칸을 빼고 가운데를 잡음)
    — 채운 뒤에도 세 줄 ':'가 한 자리(긴 주소의 줄바꿈은 허용)."""
    from quantdocs.fill import _cjk_width, fill_hwpx

    header = ('<hh:head><hh:paraProperties itemCnt="1"><hh:paraPr id="39"><hh:align horizontal="CENTER"/>'
              '<hh:margin><hc:intent value="0"/><hc:left value="0"/><hc:right value="0"/></hh:margin></hh:paraPr></hh:paraProperties>'
              '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1300"></hh:charPr></hh:charProperties></hh:head>')
    sec = '<hp:secPr><hp:pagePr width="59528" height="84188"><hp:margin left="5669" right="5669" top="4252" bottom="4252"/></hp:pagePr></hp:secPr>'
    para = lambda t: f'<hp:p paraPrIDRef="39"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    orig = [" " * 18 + "회 사 명 :" + " " * 21, " " * 18 + "주    소 :" + " " * 17, " " * 38 + "대 표 자 :" + " " * 17 + "(인)"]
    body = f'<hp:p paraPrIDRef="39"><hp:run charPrIDRef="0">{sec}<hp:t>2026년    월    일</hp:t></hp:run></hp:p>' + "".join(map(para, orig))
    src = _mini_hwpx(tmp_path / "s.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동",
                                                              "주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)"}))
    zo = zipfile.ZipFile(tmp_path / "o.hwpx")
    out, head = zo.read("Contents/section0.xml").decode(), zo.read("Contents/header.xml").decode()
    paras = re.findall(r'<hp:p paraPrIDRef="(\d+)">(.*?)</hp:p>', out, re.S)[1:]
    xs = []
    for pid, inner in paras:
        text = "".join(re.findall(r"<hp:t>(.*?)</hp:t>", inner, re.S))
        if ":" not in text:  # 넘어간 주소 줄
            continue
        left = int(re.search(r'<hc:left value="(\d+)"', re.search(rf'<hh:paraPr id="{pid}".*?</hh:paraPr>', head, re.S).group(0)).group(1))
        xs.append(left + _cjk_width(text[:text.index(":") + 1], 1300))
    assert len(xs) == 3 and max(xs) - min(xs) < 700, xs


def test_pagefit_drops_blank_line_in_tall_cover_like_table(tmp_path, monkeypatch):
    """12/22 당인리 입찰보증금 납부확약서 — 큰 칸 하나짜리 표(나눌 수도 줄일 수도 없음)가 주소 한 줄만큼 길어져 '[서식3]'만 남음 →
    표 칸 안 잇단 빈 줄을 맞을 때까지 하나씩, 끝까지 안 맞으면 원래대로."""
    import zipfile
    from types import SimpleNamespace as L

    from quantdocs import pagefit as pf

    def p(t="", inner="", brk="0"):
        return f'<hp:p paraPrIDRef="0" pageBreak="{brk}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t>{inner}</hp:run></hp:p>'

    cell = "".join(p(t) for t in ["날짜", "", "", "업 체 명 :", "", "대 표 자 :"])
    tbl = ('<hp:tbl rowCnt="1" colCnt="1" textWrap="TOP_AND_BOTTOM" pageBreak="NONE"><hp:sz width="40000" height="1000"/>'
           f'<hp:pos treatAsChar="1"/><hp:tr><hp:tc><hp:subList>{cell}</hp:subList><hp:cellSz width="40000" height="1000"/></hp:tc></hp:tr></hp:tbl>')
    section = "<hs:sec>" + p("[서식3]", brk="1") + p("", tbl) + "</hs:sec>"
    path = tmp_path / "a.hwpx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Contents/header.xml", '<hh:head><hh:charPr id="0" height="1000"></hh:charPr></hh:head>')
        z.writestr("Contents/section0.xml", section)

    def estimate(fits):
        def fake(files, secs):
            paras = [x for s in secs for f in s.forms for x in f.paras]
            ok = fits and paras[1].count("<hp:t></hp:t>") < section.count("<hp:t></hp:t>")  # 빈 줄 하나를 빼면 들어감
            return [[L(page=0, vertpos=0)], [L(page=0 if ok else 1, vertpos=2000 if ok else 0)]]
        return fake

    read = lambda: zipfile.ZipFile(path).read("Contents/section0.xml").decode()
    monkeypatch.setattr(pf, "_estimate", estimate(False))
    assert pf.fit(path) == [] and read() == section  # 끝까지 안 맞으면 그대로
    calls = iter([estimate(False), lambda files, secs: None])  # 빼고 난 뒤 가늠을 못 하면 되돌림
    monkeypatch.setattr(pf, "_estimate", lambda files, secs: next(calls)(files, secs))
    assert pf.fit(path) == [] and read() == section
    monkeypatch.setattr(pf, "_estimate", estimate(True))
    assert pf.fit(path) == ["쪽 맞춤 — [서식3]: 표 안 빈 줄 1개 뺌"]
    assert read().count("<hp:t></hp:t>") == section.count("<hp:t></hp:t>") - 1


def test_pagefit_takes_only_as_many_blank_lines_as_overflow(tmp_path, monkeypatch):
    """12/23 사용자 제보(남원 서식 3): 한 줄 넘쳤는데 쪽 맞춤이 빈 줄을 다 빼 '남원시장 귀하'가 위로 올라옴 → 넘친 만큼만."""
    from types import SimpleNamespace as L

    from quantdocs import pagefit as pf

    pytest.importorskip("hwpx")
    p = lambda t="": f'<hp:p paraPrIDRef="0" pageBreak="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    texts = ["[서식 3]", "본문", "", "", "", "2026.  .  .", "", "업체명", "", "", "", "남원시장 귀하"]
    section = "<hs:sec>" + "".join(p(t) for t in texts) + "</hs:sec>"
    path = tmp_path / "a.hwpx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Contents/header.xml", '<hh:head><hh:charPr id="0" height="1000"></hh:charPr></hh:head>')
        z.writestr("Contents/section0.xml", section)

    def estimate(room):  # 한 쪽에 room 문단, 넘치면 다음 쪽
        def fake(files, secs):
            paras = [x for s in secs for f in s.forms for x in f.paras]
            return [[L(page=k // room, vertpos=(k % room) * 1600)] for k in range(len(paras))]
        return fake

    def after(room):
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("Contents/header.xml", '<hh:head><hh:charPr id="0" height="1000"></hh:charPr></hh:head>')
            z.writestr("Contents/section0.xml", section)
        monkeypatch.setattr(pf, "_estimate", estimate(room))
        pf.fit(path)
        xml = zipfile.ZipFile(path).read("Contents/section0.xml").decode()
        return re.findall(r"<hp:t>(.*?)</hp:t>", xml)

    got = after(11)  # 한 문단 넘침 — 빈 줄 하나만
    assert got[-1] == "남원시장 귀하" and got.count("") == texts.count("") - 1, got
    got = after(8)  # 더 많이 넘치면 더 빼되 들어갈 만큼만
    assert len(got) <= 8 and got.count("") >= 2, got
    assert after(3) == texts  # 빈 줄을 다 빼도 안 들어가면 그대로


def test_split_run_signer_and_phone_email_line(tmp_path: Path):
    """12/22 사용자 제보(당인리 청렴계약 이행서약서): '대표자' + 밑줄 '      (서명)'처럼 글자 조각이 나뉜 서명 줄,
    '연락처(일반전화) : … 법인 E-mail :' 줄(글 안에 <hp:fwSpace/>)."""
    from quantdocs.fill import fill_hwpx

    r = lambda t: f'<hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run>'
    p = lambda *t: f'<hp:p paraPrIDRef="0">{"".join(r(x) for x in t)}</hp:p>'
    body = (p("대표자", "                      (서명)")
            + p("           <hp:fwSpace/>연락처", "(일반전화)", " :            <hp:fwSpace/>      법인 E-mail : "))
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    info = {"회사명": "(주)가상", "대표자": "홍길동", "이메일": "a@b.co", "전화번호": "033-000-0000"}
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info=info))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    lines = [re.sub(r"<[^>]+>", "", m) for m in re.findall(r"<hp:p\b.*?</hp:p>", sec, re.S)]
    assert re.fullmatch(r"대표자  홍길동 +\(서명\)", lines[0]), lines
    assert re.fullmatch(r" +연락처\(일반전화\) : 033-000-0000 +법인 E-mail : a@b\.co *", lines[1]), lines
    # 값이 빈칸보다 넓어도 다음 이름표 자리는 그대로
    before = re.sub(r"<[^>]+>", "", re.findall(r"<hp:p\b.*?</hp:p>", body, re.S)[1])
    assert lines[1].index("법인") == before.index("법인"), (lines[1], before)


def test_filling_same_however_text_is_split(tmp_path: Path):
    """12/22 근본 원인: 밑줄·글꼴이 바뀌는 곳마다 글 조각이 나뉘어도 채운 결과가 같아야 함 — 서명·연락처 줄 모양을 모든 글자 경계에서 둘로 나눠 확인.
    **서명·이름표 규칙을 고치거나 더할 때 그 줄 모양을 여기에 넣을 것.**"""
    from quantdocs.fill import fill_hwpx

    info = {"회사명": "(주)가상", "대표자": "홍길동", "이메일": "a@b.co", "전화번호": "033-000-0000", "팩스번호": "033-000-0001",
            "주소": "강원특별자치도 정선군"}
    lines = ["업 체 명 :", "대 표 자 :            (인)", "주    소 :           전화번호 :", "서 약 자            (인)",
             "대표자                      (서명)", "서약자 :          대    표 :          (서명 또는 날인)", "업체명 :          대표자 :          (인)",
             "서 약 자 상 호          대표자          (인)", "전화번호 :          (FAX :          )", "연락처(일반전화) :            법인 E-mail : ",
             "○○○업체 대표자 :      ○○○ (인)",
             "작성자            업체명 :               대표자 :               (인)", "서약자: ○○○(업체명) 대표  ○○○ (인)",
             " ○○○(업체명)은 본 사업 내용을 이행할 것을 확약합니다.", "신청인 대표            (인)", "서 약 자  대 표 자            (인)"]
    # 앞줄이 있어야 채워지는 줄(12/31 상호 아래 성명, 대표자용 서약서)
    after = [(["상   호 :"], "성   명 :                       (인)"), (["보안서약서(대표자용)"], "생   년   월  일 :                       "),
             (["보안서약서(대표자용)"], "성            명 :                       (서명)")]

    info["대표자 주민등록번호"] = "650312-*******"
    para = lambda parts: '<hp:p paraPrIDRef="0">' + "".join(f'<hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run>' for t in parts) + "</hp:p>"

    def filled(parts, before=()):
        body = "".join(para([t]) for t in before) + para(parts)
        fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info=info))
        sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        return re.sub("[\ue000-\uf8ff\\s]", "", re.sub(r"<[^>]+>", "", re.findall(r"<hp:p\b.*?</hp:p>", sec, re.S)[-1]))

    for before, line in [([], t) for t in lines] + after:
        whole = filled([line], before)
        assert whole != re.sub(r"\s+", "", line), line  # 채워지는 줄이어야 비교가 뜻이 있음
        for i in range(1, len(line)):
            if line[i] != line[i - 1]:
                assert filled([line[:i], line[i:]], before) == whole, (line[:i], line[i:])


@pytest.mark.parametrize("colon", [" :", " ："])
def test_company_memo_table_rank_and_name(tmp_path: Path, colon: str):
    """12/23 사용자(보안각서): '업 체 명 : | / 직 위 : | / 성 명 : | (인)' 표의 직위·성명이 비었음. 이름표 글은 둘로 나뉘어도 같음.
    대리인 표·'(참여인력용)' 서식은 그대로 비움."""
    from quantdocs.fill import fill_hwpx

    def c(row, col, *parts):
        runs = "".join(f'<hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run>' for t in parts)
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0">{runs}</hp:p></hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/>'
                '<hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="12000" height="2000"/></hp:tc>')

    def filled(head, extra=""):
        rows = [[c(0, 0, "업 체", " 명" + colon), c(0, 1, "")], [c(1, 0, "직    ", "위" + colon), c(1, 1, "")],
                [c(2, 0, "성    ", "명" + colon), c(2, 1, "(인)")]]
        if extra:
            rows.append([c(3, 0, extra), c(3, 1, "")])
        body = (f'<hp:p><hp:run charPrIDRef="0"><hp:t>{head}</hp:t></hp:run></hp:p>' + _tbl(rows)
                + '<hp:p><hp:run charPrIDRef="0"><hp:t>※ 총괄책임자 및 실무담당자 등 참여인력 1인당 1부씩 작성</hp:t></hp:run></hp:p>')
        src = _mini_hwpx(tmp_path / "a.hwpx", body)
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Contents/header.xml", '<hh:head><hh:charPr id="0" height="1100"></hh:charPr></hh:head>')
        fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
        out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        return re.sub("[\ue000-\uf8ff\\s]", "", re.sub(r"<[^>]+>", "", out))

    done = filled("보 안 각 서")
    assert "(주)가상" in done and "대표이사" in done and "홍길동(인)" in done, done
    for out in (filled("보 안 각 서 (참여인력용)"), filled("보 안 각 서", "대 리 인")):
        assert "대표이사" not in out and "홍길동" not in out, out


@pytest.mark.parametrize("spaces,tabs", [(13, True), (19, True), (26, True), (40, False)])
def test_address_wraps_before_contact_column(tmp_path: Path, spaces: int, tabs: bool):
    """12/23 사용자(서약서): '주 소: (빈칸·탭) 연 락 처:'에 긴 주소를 넣으면 '연 락 처'가 다음 줄로 밀렸음 — '연 락 처'는 원래 자리,
    주소는 그 앞까지 넣고 나머지는 값 시작 자리의 다음 문단. 연락처는 비움."""
    from quantdocs.fill import _Chars, _prefix_width, fill_hwpx

    address = "강원특별자치도 정선군 남면 무릉2로 64(공장1층)"
    gap = " " * spaces + ('<hp:tab width="724" leader="0" type="1"/><hp:tab width="4000" leader="0" type="1"/>' if tabs else "")
    body = ('<hs:pagePr width="59528" height="84188"><hs:margin left="5670" right="5670"/></hs:pagePr>'
            f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>  주    소:{gap} 연    락    처: </hp:t></hp:run></hp:p>')
    header = '<hh:head><hh:charPr id="0" height="1300"></hh:charPr></hh:head>'
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", header)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"주소": address}))
    out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    paras = [re.sub("[\ue000-\uf8ff]", "", p) for p in re.findall(r"<hp:p\b.*?</hp:p>", out, re.S)]
    text = [re.sub(r"<[^>]+>", "", p) for p in paras]
    assert "연    락    처:" in text[0] and "<hp:tab" not in paras[0], text
    joined = re.sub(r"\s", "", "".join(text)).replace("연락처:", "")  # 주소 글자는 빠짐없이
    assert joined == re.sub(r"\s", "", f"주소:{address}"), text
    chars = _Chars(header)
    column = lambda p: _prefix_width(p[p.index(">") + 1:p.index("연    락")], chars)[0]
    assert abs(column(paras[0]) - column(body[body.index("<hp:p "):])) <= 1300, text
    for line in text[1:]:  # 넘어간 줄은 값 시작 자리(':' 오른쪽)
        assert len(line) - len(line.lstrip(" ")) >= 10, text


def test_address_contact_line_same_however_split(tmp_path: Path):
    """12/23: '주 소: … 연 락 처:' 줄은 글 조각이 어디서 나뉘어도 같은 결과."""
    from quantdocs.fill import fill_hwpx

    line = "  주    소:" + " " * 19 + "연    락    처: "

    def filled(parts):
        runs = "".join(f'<hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run>' for t in parts)
        src = _mini_hwpx(tmp_path / "s.hwpx", '<hs:pagePr width="59528" height="84188"><hs:margin left="5670" right="5670"/></hs:pagePr>'
                         f'<hp:p paraPrIDRef="0">{runs}</hp:p>')
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Contents/header.xml", '<hh:head><hh:charPr id="0" height="1300"></hh:charPr></hh:head>')
        fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"주소": "강원특별자치도 정선군 남면 무릉2로 64(공장1층)"}))
        sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        return [re.sub("<[^>]+>|[\ue000-\uf8ff]", "", p) for p in re.findall(r"<hp:p\b.*?</hp:p>", sec, re.S)]

    whole = filled([line])
    assert len(whole) == 2, whole
    for i in range(1, len(line)):
        if line[i] != line[i - 1]:
            assert filled([line[:i], line[i:]]) == whole, (line[:i], line[i:])


def test_project_name_blanks_in_quotes_and_oath_table(tmp_path: Path):
    """12/23 사용자(영산포 서약서·이행각서·보안각서·동의서): '『   용역』'·'｢   ｣ 용역' 빈칸과 '입찰건명 | ___ 용역'·'입찰공고번호 | 2026- 호'.
    실적증명서의 그 자리는 과거 실적 이름이라 비움. 글 조각이 나뉘어도 같음."""
    from quantdocs.fill import fill_hwpx

    para = lambda *parts: '<hp:p paraPrIDRef="0">' + "".join(f'<hp:run charPrIDRef="0"><hp:t>{x}</hp:t></hp:run>' for x in parts) + "</hp:p>"
    gap = " " * 12
    body = (para("추진하는 『" + gap, "용역", "』 입찰") + para("조합의 ｢" + gap + "｣ 용역 제안")
            + _tbl([[_c(0, 0, "입찰공고번호"), _c(1, 0, "   2026- 호")], [_c(0, 1, "입 찰 건 명"), _c(1, 1, gap + "용역")]])
            + para("『" + gap + "사업자』 안내") + para("【서식 제9호】") + para("용역 실적증명서") + para("위 「" + gap + "용역」"))
    fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}),
              title="가상 조성 용역 ", g2b_no="R26BK00000000-000")
    out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    text = [re.sub("<[^>]+>|[\ue000-\uf8ff]", "", p) for p in re.findall(r"<hp:p\b.*?</hp:p>", out, re.S)]
    assert "추진하는 『가상 조성 용역』 입찰" in text and "조합의 ｢가상 조성｣ 용역 제안" in text, text
    assert "R26BK00000000-000" in text and "가상 조성 용역" in text, text
    assert "『" + gap + "사업자』 안내" in text and "위 「" + gap + "용역」" in text, text


def test_blank_lines_absorb_growth_from_values(tmp_path: Path):
    """12/23 사용자 고정 규칙: 값을 넣어 줄이 늘면 그 서식의 빈 줄을 그만큼 뺌 — 표지 용역명이 두 줄이 되어 아래가 다음 쪽으로 넘어갔음.
    줄이 안 늘면 그대로, 다음 서식의 빈 줄은 안 건드림, 잇단 빈 줄마다 하나는 남김."""
    from quantdocs.fill import fill_hwpx

    para = lambda t, pb="0": f'<hp:p paraPrIDRef="0" pageBreak="{pb}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    blank = '<hp:p paraPrIDRef="0" pageBreak="0"><hp:run charPrIDRef="0"/></hp:p>'
    gap = " " * 12
    cover = ('<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:tbl rowCnt="1" colCnt="1"><hp:tr><hp:tc><hp:subList>'
             f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>『{gap}용역』</hp:t></hp:run></hp:p></hp:subList>'
             '<hp:cellAddr colAddr="0" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="20000" height="2000"/>'
             "</hp:tc></hp:tr></hp:tbl></hp:run></hp:p>")
    body = ('<hs:pagePr width="59528" height="84188"><hs:margin left="5670" right="5670"/></hs:pagePr>'
            + para("표지") + cover + blank * 8 + para("제안업체명") + para("다음 서식", "1") + blank * 4 + para("끝"))

    def run(title):
        src = _mini_hwpx(tmp_path / "a.hwpx", body)
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Contents/header.xml", '<hh:head><hh:charPr id="0" height="2400"></hh:charPr></hh:head>')
        rep = fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), title=title)
        out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        first, second = out.split("다음 서식")
        return first.count('<hp:run charPrIDRef="0"/>'), second.count('<hp:run charPrIDRef="0"/>'), rep.filled

    assert run("")[:2] == (8, 4)
    assert run("짧음 용역")[:2] == (8, 4)  # 줄이 안 늘면 그대로
    first, second, notes = run("아주 긴 이름의 가상 로컬관광거점공간 조성 및 운영 지원 용역")
    assert 1 <= first < 8 and second == 4, (first, second, notes)
    assert any("빈 줄" in n for n in notes), notes


def test_edit_t_keeps_pieces_and_tabs():
    """글 조각 고치기: 바뀐 글자만 제 조각에, 탭 너머 조각은 잇지 않음."""
    from quantdocs.fill import _edit_t, _sub_t

    seg = '<hp:p><hp:run charPrIDRef="0"><hp:t>대표자</hp:t></hp:run><hp:run charPrIDRef="1"><hp:t>      (서명)</hp:t></hp:run></hp:p>'
    out = _sub_t(seg, r"(대표자)( {3,})", lambda m: m.group(1) + "  홍길동   ")
    assert "<hp:t>대표자</hp:t>" in out and "<hp:t>  홍길동   (서명)</hp:t>" in out
    tab = '<hp:p><hp:run><hp:t>상호</hp:t><hp:tab/><hp:t>대표자</hp:t></hp:run></hp:p>'
    seen = []
    assert _edit_t(tab, lambda m: seen.append(m.group(2)) or m.group(2)) == tab and seen == ["상호", "대표자"]


def test_unfilled_check_reports_blanks_rules_missed():
    """12/22 근본 원인: 채우기 규칙이 몰라 빈 줄도 알려야 함 — 채우기와 따로 보는 검사. 채운 줄·개인(작성자 성명) 줄은 알리지 않음."""
    from quantdocs.fill import unfilled_slots

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    blank = {"대표자                      (서명)": ["대표자"], "서 약 자            (인)": ["서약자"],
             "연락처(일반전화) :                  법인 E-mail : ": ["연락처", "E-mail"], "주    소 :           전화번호 :": ["주소", "전화번호"],
             "작성자            업체명 :               대표자 :               (인)": ["업체명", "대표자"]}
    for line, names in blank.items():
        assert unfilled_slots(p(line)) == [f"문단: {n}" for n in names], (line, unfilled_slots(p(line)))
    for line in ["대표자  홍길동             (서명)", "연락처(일반전화) : 033-000-0000     법인 E-mail : a@b.co", "주  소 : 강원도 정선군      (서명)",
                 "대 표 자 : 홍길동  (인)", "청주시장 귀하", "   - 작성자 성명:            연락처:                 E-mail: a@b.co"]:
        assert unfilled_slots(p(line)) == [], (line, unfilled_slots(p(line)))


def test_underline_kept_only_on_split_signature_blank():
    """12/22: 밑줄 빈칸('대표자' + '      (서명)')에 넣은 이름만 밑줄 유지 — 같은 글자 모양을 쓰는 다른 값(이름표 없는 칸)은 밑줄 없이."""
    from quantdocs.fill import _Chars, _apply_marks, _mark

    head = ('<hh:head><hh:fontfaces><hh:fontface lang="HANGUL"><hh:font id="0" face="휴먼명조"/></hh:fontface></hh:fontfaces><hh:charProperties itemCnt="2">'
            + "".join(f'<hh:charPr id="{i}" height="1200" textColor="#000000"><hh:fontRef hangul="0"/><hh:underline type="{u}"/></hh:charPr>'
                      for i, u in ((0, "NONE"), (1, "BOTTOM"))) + "</hh:charProperties></hh:head>")
    chars = _Chars(head)
    run = lambda c, t: f'<hp:run charPrIDRef="{c}"><hp:t>{t}</hp:t></hp:run>'
    sign = f'<hp:p paraPrIDRef="0">{run(0, "대표자")}{run(1, "  " + _mark("홍길동") + "   (서명)")}</hp:p>'
    cell = f'<hp:p paraPrIDRef="0">{run(1, _mark("(주)가상"))}</hp:p>'
    out = _apply_marks(sign + cell, chars)
    done = chars.finish()
    ids = dict((t, c) for c, t in re.findall(r'<hp:run charPrIDRef="(\d+)"><hp:t>(홍길동|\(주\)가상)</hp:t>', out))
    under = lambda c: re.search(rf'<hh:charPr id="{c}".*?<hh:underline type="(\w+)"', done, re.S).group(1)
    assert under(ids["홍길동"]) == "BOTTOM" and under(ids["(주)가상"]) == "NONE", (ids, done)


def test_unfilled_check_skips_personnel_pledge():
    """'(참여인력용)' 서약서의 서명 줄은 일부러 비움 — 알리지 않음. 다음 서식부터는 다시 알림."""
    from quantdocs.fill import unfilled_slots

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    xml = p("보안서약서(참여인력용)") + p("서 약 자            (인)") + p("대표자 :        (인)") + p("[서식 3]") + p("서 약 자            (인)")
    assert unfilled_slots(xml) == ["문단: 서약자"], unfilled_slots(xml)


def test_vault_info_shows_source_folder(tmp_path: Path, monkeypatch):
    """12/22 사용자: 지일 화면도 그리다처럼 근거 폴더를 표시."""
    from quantdocs import web

    sealed = tmp_path / "company.enc"
    sealed.write_bytes(b"x")
    (tmp_path / "jiil-quant-docs").mkdir()
    monkeypatch.setattr(vault, "sealed_path", lambda: sealed)
    monkeypatch.setattr(vault, "read_passphrase", lambda: "pw")
    monkeypatch.setattr(vault, "loose_dir", lambda: tmp_path / "jiil-quant-docs")
    assert web._vault_info()["msg"] == "지일 자료 폴더: jiil-quant-docs"
    monkeypatch.setattr(vault, "loose_dir", lambda: None)
    assert web._vault_info()["msg"] == ""


def test_writer_head_signer_line(tmp_path: Path):
    """12/22 당인리 서식 15: '작성자   업체명 : … 대표자 : (인)'은 회사명·대표자, '작성자 성명: 연락처:' 개인 줄의 성명·연락처는 비움."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = p("작성자            업체명 :               대표자 :               (인)") + p("   - 작성자 성명:            연락처:            ")
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "전화번호": "033-000-0000"}))
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    lines = [re.sub(r"<[^>]+>", "", m) for m in re.findall(r"<hp:p\b.*?</hp:p>", sec, re.S)]
    assert re.fullmatch(r"작성자 +업체명 : \(주\)가상 +대표자 : 홍길동 +\(인\)", lines[0]), lines
    assert lines[1] == "   - 작성자 성명:            연락처:            ", lines


def test_placeholder_signer_wide_spaced_circles(tmp_path: Path):
    """12/22 임실 청렴계약이행서약서: '서약자 : ○  ○  ○ 회사' / '대  표 : ○  ○  ○ (서명 또는 날인)'(빈칸 2개)이 남음 — 빈칸 수와 상관없이 채움.
    동그라미 하나(글머리표)와 봉투 예시 '대표이사 ○○○ (인)'은 그대로."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    for gap in (" ", "  ", "    ", "\u3000 "):
        ph = gap.join("○○○")
        body = p(f"  서약자 : {ph} 회사") + p(f"  대  표 : {ph} (서명 또는 날인)") + p("○ 대표업체") + p("본문") * 5 + p("대표이사 ○  ○  ○ (인)")
        fill_hwpx(_mini_hwpx(tmp_path / "w.hwpx", body), tmp_path / "o.hwpx", v)
        text = re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
        text = re.sub("[\ue000-\uf8ff]", "", text)
        assert "서약자 : (주)가상|" in text and re.search(r"대  표 : 홍길동\s+\(서명 또는 날인\)", text), (gap, text)
        assert "○ 대표업체" in text and "대표이사 ○  ○  ○ (인)" in text, (gap, text)


def test_seal_cell_never_wraps_with_tight_letter_spacing(tmp_path: Path):
    """12/22 성명 칸: 원본 '(인)' 글자 자간 -11~-12로 자리를 재고 채운 글은 자간 0이라 '이운봉  (인)'의 (인)이 다음 줄로 —
    좁은 자간 사본은 자간 0으로 재고, 원래 자리에 두면 칸을 넘을 땐 왼쪽으로 당김."""
    from quantdocs import fill

    header = ('<hh:head><hh:fontface lang="HANGUL"><hh:font id="0" face="휴먼명조"/></hh:fontface><hh:charProperties itemCnt="3">'
              + "".join(f'<hh:charPr id="{i}" height="1200"><hh:fontRef hangul="0"/><hh:ratio hangul="100"/><hh:spacing hangul="{v}"/></hh:charPr>'
                        for i, v in ((0, -11), (1, -12), (2, -5)))
              + '</hh:charProperties><hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="LEFT"/>'
              '<hh:margin><hc:intent value="0"/><hc:left value="0"/><hc:right value="0"/></hh:margin></hh:paraPr></hh:paraProperties></hh:head>')
    def cell(cid, text):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="{cid}"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
                '<hp:cellSz width="14886" height="2000"/><hp:cellMargin left="141" right="141"/></hp:tc>')
    for cid, seal in (("0", "(인)"), ("1", "(인)"), ("2", "(인)"), ("0", "(서명 또는 날인)")):
        for n, label_h in ((8, 0), (20, 0), (22, 0), (23, 0), (22, 1300)):  # 이름표가 13pt면 값도 13pt
            chars = fill._Chars(header)
            original = cell(cid, " " * n + seal)
            if fill._seal_spots(original, chars)[0][0] is None:
                continue  # 원본부터 한 줄에 안 드는 모양
            keep = fill._seal_keep(original, "이운봉", chars, label_h)
            chars.cur_height = label_h
            filled = fill._fill_variant(chars, cid)
            out = cell(filled, "이운봉" + " " * keep[1] + seal).replace('paraPrIDRef="0"', f'paraPrIDRef="{keep[0]}"')
            saved = fill._Chars(chars.finish())  # 저장된 글자·문단 모양으로 다시 잼
            end = saved.geom(keep[0])[1] + sum(saved.char_width(filled, c) for c in "이운봉" + " " * keep[1] + seal)
            assert end <= 14886 - 282, (cid, seal, n, end)
            assert not fill.seal_wraps(original, out, chars), (cid, seal, n)


def test_seal_wrap_is_reported():
    """'(인)'이 다음 줄로 넘어가면 알림(자리 비교는 넘친 줄을 건너뛰어 못 잡았음)."""
    from quantdocs import fill
    from quantdocs.build import _note_seal

    chars = fill._Chars('<hh:head><hh:charPr id="0" height="1100"></hh:charPr></hh:head>')
    cell = lambda t: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                      '<hp:cellSz width="5000" height="2000"/></hp:tc>')
    wrapped = fill.seal_wraps(cell("   (인)"), cell("가나다라  (인)"), chars)
    assert wrapped, wrapped
    a = type("A", (), {"notes": []})()
    _note_seal(a, type("F", (), {"no": 3, "title": "서약서"})(), type("R", (), {"seal_wrapped": wrapped})())
    assert "다음 줄로 넘어감" in a.notes[0]


def test_company_before_rep_label_uses_leading_spaces(tmp_path: Path):
    """12/22 정선 '회사명 | 대표자 :      (인)' 값 칸: 회사명을 앞에 더하면서 앞 빈칸을 안 줄여 '(인)'이 다음 줄로 —
    회사명만큼 앞 빈칸을 뺌. 도장 글 뒤 빈칸만 넘치는 줄은 알리지 않음."""
    from quantdocs.fill import _Chars, fill_hwpx, seal_wraps

    lead = 35
    body = _tbl([[_c(0, 0, "회사명"), _c(1, 0, " " * lead + "대표자 :           (인)")]])
    rep = fill_hwpx(_mini_hwpx(tmp_path / "r.hwpx", body), tmp_path / "o.hwpx",
                    vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    out = re.sub("[\ue000-\uf8ff]", "", re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()))
    m = re.search(r"\(주\)가상( +)대표자 : 홍길동", out)
    assert m and len(m.group(1)) <= lead - 7, out
    chars = _Chars('<hh:head><hh:charPr id="0" height="1100"></hh:charPr></hh:head>')
    cell = lambda t: (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                      '<hp:cellSz width="5600" height="2000"/></hp:tc>')
    assert not seal_wraps(cell("(인)"), cell("가나  (인)" + " " * 6), chars)  # 끝 빈칸만 넘침
    assert seal_wraps(cell("(인)"), cell("가나다  (인)"), chars)


def test_corp_and_bizno_label_any_order(tmp_path: Path):
    """12/22 입찰 참가신청서 '법인(사업자)등록번호'가 빔 — 낱말 순서·괄호·가운뎃점과 상관없이 두 번호 모두. 한쪽만 묻는 이름표와 주민번호 칸은 그대로."""
    from quantdocs.fill import _label_key, fill_hwpx

    for t in ("법인(사업자)등록번호", "법인(사업자)등록 번호", "사업자(법인)등록번호", "사업자등록(법인)번호", "법인(사업자)번호", "사업자(법인)번호",
              "법인·사업자등록번호", "법인/사업자등록번호", "법인 또는 사업자등록번호", "법인번호(사업자번호)", "사업자등록번호(법인등록번호)"):
        assert _label_key(t) == "_corp_biz", t
    assert _label_key("법인등록번호") == "법인등록번호" and _label_key("사업자등록번호") == "사업자등록번호"
    assert _label_key("주민(법인)등록번호") is None and _label_key("법인명(사업자)") != "_corp_biz"
    fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", _tbl([[_c(0, 0, "법인(사업자)등록번호"), _c(1, 0, "")]])), tmp_path / "o.hwpx",
              vault.Vault({}, info={"법인등록번호": "000000-0000000", "사업자등록번호": "000-00-00000"}))
    out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    assert "000000-0000000" in out and "000-00-00000" in out, out


def test_last_form_ends_before_rfp_body_returns(tmp_path: Path):
    """12/22: 마지막 서식이 구역 끝까지라 '귀하' 뒤 제안서 평가표·'제Ⅵ장 …' 원문이 통합서식에 들어감. 원문 표시가 없으면 '귀하' 뒤도 그대로."""
    from quantdocs.forms_cut import find_forms

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    forms = p("(서식 1)") + p("신청서") + p("○○교육청 귀하") + p("(서식 2)") + p("서약서") + p("○○재무관 귀 하")
    for tail in (p("○○ 사업 제안서 평가표") + p("2. 평가배점 및 기준"), p("제Ⅵ장. 제안서 작성 및 제출 안내"), p("제6장 기타")):
        got = find_forms({"s": "<hs:sec>" + forms + p("") + tail + "</hs:sec>"})
        assert [len(f.paras) for f in got] == [3, 3], (tail, [len(f.paras) for f in got])
    got = find_forms({"s": "<hs:sec>" + forms + p("붙임 서류 목록") + p("1. 사업자등록증") + "</hs:sec>"})
    assert len(got[-1].paras) == 5


def test_company_goes_to_content_cell_with_tel_slot(tmp_path: Path):
    """12/22 사후관리 표 '업 체 명 |                (전화번호 :      )': 오른쪽을 이름표 칸으로 착각해 회사명이 '업 체 명' 칸에 들어가고
    전화번호는 빔 — 회사명은 내역 칸 괄호 앞, 번호는 괄호 안. '상호 | 대표자 :' 모양은 예전대로 이름표 칸에."""
    from quantdocs.fill import fill_hwpx

    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "전화": "033-000-0000"})
    body = _tbl([[_c(0, 0, "업 체 명"), _c(1, 0, "                    (전화번호 :              )")],
                 [_c(0, 1, "상 호"), _c(1, 1, "대표자 : ")]])
    notes = _tbl([[_c(0, 0, "업 체 명"), _c(1, 0, "                    (전화번호 :              )"), _c(2, 0, "")]])
    fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", body), tmp_path / "o.hwpx", v)
    out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    cells = [re.sub("[\ue000-\uf8ff]", "", "".join(re.findall(r"<hp:t>(.*?)</hp:t>", c))) for c in re.findall(r"<hp:tc>.*?</hp:tc>", out, re.S)]
    assert cells[0] == "업 체 명", cells
    assert re.fullmatch(r"\(주\)가상 +\(전화번호 : 033-000-0000 +\)", cells[1]), cells
    assert cells[2] == "상 호   (주)가상", cells
    from quantdocs.fill import unfilled_slots

    fill_hwpx(_mini_hwpx(tmp_path / "b.hwpx", notes), tmp_path / "bo.hwpx", v)
    filled = zipfile.ZipFile(tmp_path / "bo.hwpx").read("Contents/section0.xml").decode()
    assert unfilled_slots(filled) == [], unfilled_slots(filled)  # '채우지 못한 칸 (전화번호:)' 알림도 없어야 함(비고 칸이 빈 표)


@pytest.mark.parametrize("head", ["2. ", "2) ", "(2) ", "② ", "나. "])
def test_numbered_business_name_next_to_notice_no(tmp_path: Path, head: str):
    """12/23 사용자 제보(접수증): '2. 사 업 명 :'처럼 번호 머리가 붙으면 공고명이 비었음. 공고번호 줄과 떨어진 줄은 그대로 비움."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = (p("1. 입찰공고번호 : R26BK00000000-000") + p(f"{head}사   업   명 : ") + p("3. 제   출   자 : ")
            + p("본문") * 3 + p("실적증명서") + p(f"{head}사 업 명 : "))
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", '<hh:head><hh:charPr id="0" height="1100"></hh:charPr></hh:head>')
    fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상"}), title="가상 사업")
    out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    ts = [re.sub("[\ue000-\uf8ff]", "", x) for x in re.findall(r"<hp:t>(.*?)</hp:t>", out)]
    assert f"{head}사   업   명 : 가상 사업" in ts, ts
    assert f"{head}사 업 명 : " in ts and "3. 제   출   자 : " in ts, ts


def test_receipt_company_rep_slot_notice_guide_and_business_name(tmp_path: Path):
    """12/22 입찰참가 신청 접수증: ① '회 사 명 | : | (대표자  )' — 회사명이 좁은 ':' 칸에 세로로 쌓임 ② '입찰공고번호 : (… 기입)'
    ③ 그 옆 '사업명 :'. 공고번호 줄과 떨어진 '사업명 :'(실적증명서)은 그대로 비움."""
    from quantdocs.fill import fill_hwpx

    def c(col, t, w):
        return (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="{w}" height="2000"/></hp:tc>')
    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    body = (p("○ 입찰공고번호 : (나라장터(G2B) 입찰공고번호 기입)") + p("○ 사    업    명 : ")
            + _tbl([[c(0, "회  사  명", 6000), c(1, ":", 1000), c(2, "                    (대표자                )", 32000)]])
            + p("본문") * 3 + p("실적증명서") + p("○ 사 업 명 : ") + p("○ 발 주 처 : "))
    src = _mini_hwpx(tmp_path / "a.hwpx", body)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Contents/header.xml", '<hh:head><hh:charPr id="0" height="1100"></hh:charPr></hh:head>')
    fill_hwpx(src, tmp_path / "o.hwpx",
              vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}), title="가상 사업", g2b_no="R26BK00000000-000")
    out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    ts = [re.sub("[\ue000-\uf8ff]", "", x) for x in re.findall(r"<hp:t>(.*?)</hp:t>", out)]
    assert "○ 입찰공고번호 : R26BK00000000-000" in ts, ts
    assert any(re.fullmatch(r"○ 사    업    명 : 가상 사업\s*", x) for x in ts), ts
    assert ":" in ts and any(re.fullmatch(r"\(주\)가상 +\(대표자 홍길동 +\)", x) for x in ts), ts
    assert "○ 사 업 명 : " in ts, ts
    from quantdocs.fill import unfilled_slots

    assert not [x for x in unfilled_slots(out) if "회사명" in x], unfilled_slots(out)  # ':' 칸 다음에 값이 있으면 알리지 않음
    empty = _tbl([[_c(0, 0, "회  사  명"), _c(1, 0, ":"), _c(2, 0, "")]])
    assert unfilled_slots("<hs:sec>" + empty + "</hs:sec>") == ["표: 회사명"]  # 정말 비면 알림


def test_address_filled_even_when_line_has_contact(tmp_path: Path):
    """12/22 서약서 '주    소:        연    락    처:' — '연락처' 때문에 줄 전체를 건너뛰어 주소도 빔. 주소는 채우고 연락처는 그대로.
    '성 명 : … 주 소 :'처럼 개인 줄은 예전대로 비움."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    v = vault.Vault({}, info={"회사명": "(주)가상", "주소": "가상시 가상로 1", "전화": "033-000-0000"})
    for line, want in (("  주      소:                      연      락      처:", True), ("  연락처 :                      주 소 :                ", True),
                       ("  성 명 :                      주 소 :                ", False)):
        fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", p(line)), tmp_path / "o.hwpx", v)
        out = re.sub("[\ue000-\uf8ff]", "", "".join(re.findall(r"<hp:t>(.*?)</hp:t>", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())))
        assert ("가상시 가상로 1" in out) == want and "033-000-0000" not in out, (line, out)


def test_company_sign_block_without_signer_head(tmp_path: Path):
    """12/22 '업 체 명 : / 직    위 : / 성    명 : (인)' — '서약자' 머리가 없어 직위·성명이 빔. 각서는 당사자(회사 대표)가 씀 →
    대표이사·대표자. 참여인력용·대리인 묶음과 각서가 아닌 서식은 그대로."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    block = p("  업 체 명 :") + p("  직      위 :") + p("  성      명 :                              (인)")
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    for head, want in (("각 서", True), ("보안서약서", True), ("보안서약서(참여인력용)", False), ("각서" + "</hp:t></hp:run></hp:p>" + "<hp:p><hp:run><hp:t>대 리 인", False),
                       ("재직증명 신청", False)):
        fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", p(head) + block), tmp_path / "o.hwpx", v)
        out = re.sub("[\ue000-\uf8ff]", "", "|".join(re.findall(r"<hp:t>(.*?)</hp:t>", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())))
        assert bool(re.search(r"직      위 : 대표이사", out)) == want and ("홍길동" in out) == want, (head, out)
        if want:
            assert re.search(r"성      명 : 홍길동 +\(인\)", out), out


def test_seal_cell_name_next_to_colon_label(tmp_path: Path):
    """12/22 '대 표 자 : | (인)' — '(인)' 앞에 붙인 이름만 뒤로 밀려 보임. ':' 이름표 옆 칸은 이름이 칸 왼쪽 끝, '(인)'은 원래 자리.
    ':' 없는 이름표 칸은 예전대로 '(인)' 바로 앞."""
    from quantdocs.fill import _Chars, _seal_spots, fill_hwpx

    header = ('<hh:head><hh:paraProperties itemCnt="1"><hh:paraPr id="0"><hh:align horizontal="CENTER"/>'
              '<hh:margin><hc:intent value="0"/><hc:left value="0"/><hc:right value="0"/></hh:margin></hh:paraPr></hh:paraProperties>'
              '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1100"></hh:charPr></hh:charProperties></hh:head>')
    seal = ('<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>          (인)</hp:t></hp:run></hp:p></hp:subList>'
            '<hp:cellAddr colAddr="1" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="20000" height="2000"/>'
            '<hp:cellMargin left="141" right="141" top="141" bottom="141"/></hp:tc>')
    for label, colon in (("대  표  자 :", True), ("대표자", False)):
        body = _tbl([[_c(0, 0, label), seal]])
        src = _mini_hwpx(tmp_path / "a.hwpx", body)
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Contents/header.xml", header)
        fill_hwpx(src, tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
        zo = zipfile.ZipFile(tmp_path / "o.hwpx")
        out, chars = zo.read("Contents/section0.xml").decode(), _Chars(zo.read("Contents/header.xml").decode())
        pid = re.findall(r'paraPrIDRef="(\d+)"', out)[-1]
        assert re.search(r"홍길동 +\(인\)", re.sub(r"<[^>]+>|[\ue000-\uf8ff]", "", out)), out
        assert (chars.geom(pid)[1] == 0) == colon, (label, chars.geom(pid))
        (x0, _l, _h), = [s for s in _seal_spots("<hs:sec>" + body + "</hs:sec>", _Chars(header)) if s[0] is not None]
        (x1, _l, _h), = [s for s in _seal_spots(out, chars) if s[0] is not None]
        assert abs(x1 - x0) < 600, (label, x0, x1)


def test_eval_page_sign_line_paren_slots_and_empty_total(tmp_path: Path):
    """12/22 자체평가표 쪽: '회사명:    대표이사    (인)'(대표이사 뒤 ':'이 없어 줄 전체를 건너뜀) · '( )등급'·'( )명' · 점수를 하나도
    못 넣었는데 합계 '0'. '( )건'은 비움."""
    import datetime as _dt
    from quantdocs.fill import fill_hwpx
    from quantdocs.selfscore import SelfScore

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    rows = [["평가항목", "내용", "배점(20점)", "자체평가점수"], ["기업 신용평가 등급", "(     ) 등급", "3", ""],
            ["사업 운영 인력 수", "(     ) 명", "7", ""], ["최근 5년간 사업수행 실적", "(     ) 건", "10", ""]]
    total = [["합 계", "20점", ""]]
    body = (_tbl([[_c(c, r, t) for c, t in enumerate(row)] for r, row in enumerate(rows)])
            + _tbl([[_c(c, 0, t) for c, t in enumerate(total[0])]])
            + p("회사명:                              대표이사                        (인)"))
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "신용평가등급": "BB+"}, staff=[{"이름": "가"}, {"이름": "나"}])
    v.staff_pick_from_screen = True
    fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", body), tmp_path / "o.hwpx", v, self_scores=SelfScore([], v, _dt.date(2026, 12, 22)))
    out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    ts = [re.sub("[\ue000-\uf8ff]", "", x) for x in re.findall(r"<hp:t>(.*?)</hp:t>", out)]
    assert "( BB+ ) 등급" in ts and "( 2 ) 명" in ts and "(     ) 건" in ts and "0" not in ts and "0 점" not in ts, ts
    assert re.fullmatch(r"회사명: \(주\)가상 +대표이사  홍길동 +\(인\)", ts[-1]), ts[-1]


def test_history_table_with_note_row_first(tmp_path: Path):
    """12/22 '연월일 | 내 용 | 비 고' 첫 줄에 '※ 작성 시 업체 식별정보 표기 금지 유의' — 빈 줄이 아니라며 연혁 표로 못 봄. 안내는 두고 다음 줄부터."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    rows = [["연월일", "내          용", "비  고"], ["", "※ 작성 시 업체 식별정보 표기 금지 유의", ""]] + [["", "", ""]] * 4
    body = p("2. 회사 연혁") + _tbl([[_c(c, r, t) for c, t in enumerate(row)] for r, row in enumerate(rows)])
    v = vault.Vault({}, info={"회사명": "(주)가상"})
    v.history = [{"연월일": "2009.09", "내용": "법인 설립"}, {"연월일": "2012.08", "내용": "공장 등록"}]
    fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", body), tmp_path / "o.hwpx", v)
    text = re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    text = re.sub(r"\|+", "|", re.sub("[\ue000-\uf8ff]", "", text))
    assert "※ 작성 시 업체 식별정보 표기 금지 유의|2009.09|법인 설립|2012.08|공장 등록|" in text, text


def test_trailing_rep_label_filled_beside_unknown_item(tmp_path: Path):
    """12/22 '작성자 : …      대표자:     (인)' — '작성자'를 몰라 줄 전체를 건너뜀. 끝의 '대표자 :' 칸은 채우고 확인자·대리인 줄은 그대로."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    for line, want in (("작성자 :                        대표자:                    (인)", True), ("작성자 : (주)가상          대표자:          (인)", True),
                       ("확인자 : 담당부서              대표자:                    (인)", False), ("대리인 : 소속                  대표자:                    (인)", False)):
        fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", p(line)), tmp_path / "o.hwpx", v)
        out = re.sub("[\ue000-\uf8ff]", "", "".join(re.findall(r"<hp:t>(.*?)</hp:t>", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())))
        assert bool(re.search(r"대표자: 홍길동 +\(인\)", out)) == want, (line, out)


@pytest.mark.parametrize("head", ["", "업체명 :", "업체명", "회사명 :", "상호", "입찰자 :", "입찰자", "신청인 :", "제안자", "서약자 :", "확약자",
                                  "각서인 :", "작성자 :", "응모자", "참가자 :", "제출자", "계약상대자 :", "아무개 :"])
def test_every_rep_signature_line_shape(tmp_path: Path, head):
    """12/22 '입찰자 : (주)…    대표이사    (인)' 누락 — 앞말·'대표/대표자/대표이사'·':' 유무·(인)/(서명)과 상관없이 대표자 이름."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    lines = [f"{head} {co}                    {lab}{colon}                    {seal}"
             for co in ("(주)가상", "") for lab in ("대표", "대표자", "대표이사", "대 표 이 사") for colon in ("", " :")
             for seal in ("(인)", "(서명)", "(서명 또는 날인)")]
    missed = []
    for line in lines:
        fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", p(line)), tmp_path / "o.hwpx", v)
        out = re.sub("[\\ue000-\\uf8ff]", "", "".join(re.findall(r"<hp:t>(.*?)</hp:t>", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())))
        # 이름은 한 번, '대표' 뒤·도장 글 앞. 도장 글은 남고, 업체명·회사명·상호 자리가 비었으면 회사명도
        if not re.search("[:：]", line):  # ':'가 없는 줄은 새 규칙이 안 넣음(예전 규칙이 넣던 줄만) — 겹쳐 넣지만 않으면 됨
            ok = out.count("홍길동") <= 1
        else:
            ok = out.count("홍길동") == 1 and re.search(r"대\s*표[^()]*홍길동\s*\((?:인|서명)", out)
            if head.replace(" :", "") in ("업체명", "회사명", "상호"):
                ok = ok and "(주)가상" in out
        if not ok:
            missed.append((line, out))
    assert not missed, (len(missed), missed[:5])


def test_other_persons_rep_line_stays_blank(tmp_path: Path):
    """확인자·발급기관·대리인·담당자·공동수급 줄, 봉투 예시, '주민대표'는 대표 (인) 줄이어도 그대로."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    for line in ("확인자 : ○○협회      대표자            (인)", "발급기관              대표이사            (인)", "대리인                대표            (인)",
                 "공동수급체 구성원      대표자            (인)", "대표이사 ○○○     (인)", "주민대표            (인)", "발주처 :            대표자            (인)",
                 "증명기관 :          대표            (인)", "기관명 :            대표자            (인)", "아무개 (주)가상      대표이사            (인) 끝"):
        fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", p(line)), tmp_path / "o.hwpx", v)
        out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        assert "홍길동" not in out, (line, out)


def test_rep_sign_line_with_tabs_cell_and_issuer(tmp_path: Path):
    """12/22 서명 줄 규칙 — 탭으로 나뉜 '대표이사<탭>(인)', 테두리 표 칸 안 여러 문단(header 있음), '위 사실을 증명함' 아래는 비움."""
    from quantdocs.fill import _Chars, _seal_spots, fill_hwpx, seal_wraps

    p = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    plain = lambda x: re.sub("[\ue000-\uf8ff]", "", re.sub(r"<[^>]+>", "", x))
    tab = '<hp:tab width="4000" leader="0" type="1"/>'
    cell = ('<hp:p><hp:run><hp:tbl><hp:tr><hp:tc><hp:subList>' + p("붙임 : 산출내역서 1부") + p("      입찰자 : (주)가상                    대표이사                    (인)")
            + p("조합 이사장 귀하") + '</hp:subList><hp:cellSz width="48000" height="9000"/></hp:tc></hp:tr></hp:tbl></hp:run></hp:p>')
    header = '<hh:head><hh:charPr id="0" height="1100"></hh:charPr><hh:paraPr id="0"><hh:align horizontal="LEFT"/></hh:paraPr></hh:head>'
    for body, want in ((p(f"입찰자 : (주)가상{tab}대표이사{tab}(인)"), True), (cell, True),
                       (p("위 사실을 증명함") + p("기 관 명 :            대표            (인)"), False),
                       (p("입찰자 (주)가상                    대표이사                    (인) 귀하"), False)):
        src = _mini_hwpx(tmp_path / "a.hwpx", body)
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Contents/header.xml", header)
        fill_hwpx(src, tmp_path / "o.hwpx", v)
        out = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
        assert ("홍길동" in plain(out)) == want, plain(out)
        if body == cell:
            chars = _Chars(header)
            before = "<hs:sec>" + cell + "</hs:sec>"
            assert not seal_wraps(before, out, chars)
            (x0, _l, _h), = _seal_spots(before, chars)
            (x1, _l, _h), = _seal_spots(out, chars)
            assert abs(x1 - x0) < 600, (x0, x1)


def test_memo_on_seal_does_not_block_signer_name(tmp_path: Path):
    """12/28 사용자: '신청인(대표자) :      (인)'의 '(인)'에 메모('법인인감 날인')가 달려 있어 대표자명이 안 들어갔음 —
    메모 글은 판단에서 빼고, 메모 자체는 그대로 둠."""
    from quantdocs.fill import fill_hwpx

    memo = ('<hp:ctrl><hp:fieldBegin id="7" type="MEMO" name=""><hp:parameters cnt="0" name=""/><hp:subList>'
            '<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>법인인감 날인</hp:t></hp:run></hp:p></hp:subList></hp:fieldBegin></hp:ctrl>')
    end = '<hp:ctrl><hp:fieldEnd beginIDRef="7" fieldid="7"/></hp:ctrl>'
    line = (f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>신청인(대표자) :                 </hp:t>{memo}'
            f'<hp:t> (인) </hp:t>{end}<hp:t/></hp:run></hp:p>')
    cell = (f'<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0">{memo}<hp:t>(인)</hp:t>{end}</hp:run></hp:p></hp:subList>'
            '<hp:cellAddr colAddr="1" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    label = ('<hp:tc><hp:subList><hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>대 표 자</hp:t></hp:run></hp:p></hp:subList>'
             '<hp:cellAddr colAddr="0" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>')
    table = f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:tbl><hp:tr>{label}{cell}</hp:tr></hp:tbl></hp:run></hp:p>'
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", line + table), tmp_path / "o.hwpx", v)
    sec = zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode()
    paras = re.sub(r"<hp:subList><hp:p paraPrIDRef=\"0\"><hp:run charPrIDRef=\"0\"><hp:t>법인인감 날인.*?</hp:subList>", "", sec, flags=re.S)
    assert "memoStash" not in sec and sec.count("홍길동") == 2, sec
    assert "홍길동" in paras.split("<hp:tbl>")[0], sec
    assert sec.count(memo) == 2 and sec.count(end) == 2, sec  # 줄·칸의 메모 둘 다 그대로


def test_seal_line_spaced_with_tabs_drops_tabs_not_wrapping(tmp_path: Path):
    """(12/29 사용자 — 위임장 '대표자  : [탭 3개](인)') 이름을 넣자 (인)이 다음 줄로 넘어감 — 빈칸만 줄이고 탭은 그대로였음.
    값 뒤 탭을 (인) 쪽부터 필요한 만큼만 빼고, 줄 앞 들여쓰기 탭은 그대로."""
    from quantdocs.fill import fill_hwpx

    tab = '<hp:tab width="4000" leader="0" type="1"/>'
    line = f'{tab * 7}대표자  : {tab * 3}(인)'
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"})
    run = lambda t: f'<hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run>'
    # 한 조각, '대표자' 뒤에서 나뉜 조각, (인) 앞에서 나뉜 조각 모두 같은 결과여야 함(12/22 규칙)
    for i, parts in enumerate(([line], [f'{tab * 7}대표자', f'  : {tab * 3}(인)'], [f'{tab * 7}대표자  : {tab * 3}', '(인)'])):
        src = _mini_hwpx(tmp_path / f"t{i}.hwpx", _SEAL_PAGE + '<hp:p paraPrIDRef="0">' + "".join(map(run, parts)) + "</hp:p>")
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Contents/header.xml", _SEAL_HEADER.replace('height="1000"', 'height="1200"'))
        rep = fill_hwpx(src, tmp_path / f"o{i}.hwpx", v)
        x = zipfile.ZipFile(tmp_path / f"o{i}.hwpx").read("Contents/section0.xml").decode()
        before, after = x.split("대표자", 1)
        assert "홍길동" in after and before.count("<hp:tab") == 7, x
        assert after.count("<hp:tab") < 3, x
        assert rep.seal_wrapped == [], rep.seal_wrapped


@pytest.mark.parametrize("label", ["신청인 대표", "신 청 인  대 표", "신청인 대표자", "서약자 대표"])
def test_signer_rep_without_colon(tmp_path: Path, label: str):
    """12/30 국립공주대 통합서식: 쌍점·괄호 없는 '신청인 대표        (인)' 줄의 대표자 이름이 빔. 서명자 없는 '대표'·대리인·봉투 예시는 그대로."""
    from quantdocs.fill import fill_hwpx

    def filled(line):
        body = f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{line}</hp:t></hp:run></hp:p>'
        rep = fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
        assert rep.seal_moved == [], rep.seal_moved
        return re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())

    sp = " " * 12
    got = filled(f"{label}{sp}(인)")
    assert re.search(rf"{label}  홍길동 +\(인\)", got) and got.count("홍길동") == 1, got
    for other in (f"대표{sp}(인)", f"대 리 인{sp}(인)", "대표이사 ○○○ (인)"):
        assert filled(other) == other


def test_byeolcheom_form_heads_cut_after_byeolji(tmp_path: Path):
    """12/30 사용자 제보(논산시 도로대장 전산화): '【별첨 제N호 서식】' 머리를 몰라 별첨 서식 전부가 앞 '별지' 서식에 붙어
    공동수급협정서·합의각서에까지 회사 정보가 채워짐. 별지와 번호가 겹치지 않게 별지 뒤로 이어 매김."""
    from quantdocs import build, forms_cut

    para = lambda t, brk="0": f'<hp:p paraPrIDRef="0" pageBreak="{brk}"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    src = tmp_path / "rfp.hwpx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/header.xml", '<hh:head xmlns:hh="h" secCnt="1"><hh:charProperties itemCnt="1"><hh:charPr id="0" height="1000"></hh:charPr></hh:charProperties></hh:head>')
        body = "".join(para(head, "1") + para(title) for head, title in (
            ("【별지 제1호 서식】", "일반현황"), ("【별지 제2호 서식】", "자기평가표"),
            ("【별첨 제1호 서식】", "청렴계약 이행서약서"), ("【별첨 제2호 서식】", "공동수급표준협정서(공동이행방식)"),
            ("【별첨 제3호 서식】", "합 의 각 서"), ("【별첨 제4호 서식】", "서  면  질  의  서")))
        z.writestr("Contents/section0.xml", f"<hs:sec>{body}</hs:sec>")
    forms = forms_cut.cut(src, tmp_path / "cut")
    assert [f.no for f in forms] == ["1", "2", "3", "4", "5", "6"]
    assert build._form_heads(src) == 6
    blank = [f.no for f in forms if build._blank_form(f.title, tmp_path / "cut" / f.file)]
    assert blank == ["4", "5", "6"], [f.title for f in forms]
    # 만든 통합서식: 여섯 서식이 차례로 이어지고 청렴서약서에만 회사 정보
    sign = para("상   호 :") + para("대 표 자 :                 (인)")
    xml = zipfile.ZipFile(src).read("Contents/section0.xml").decode()
    for title in ("청렴계약 이행서약서", "공동수급표준협정서(공동이행방식)", "합 의 각 서", "서  면  질  의  서"):
        xml = xml.replace(para(title), para(title) + sign)
    full = tmp_path / "full.hwpx"
    with zipfile.ZipFile(src) as z, zipfile.ZipFile(full, "w") as out:
        for n in z.namelist():
            out.writestr(n, xml if n == "Contents/section0.xml" else z.read(n))
    made = build.build([full], vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}), tmp_path / "o.zip", "가상", dt.date(2026, 12, 30))
    with zipfile.ZipFile(made) as z:
        name = next(n for n in z.namelist() if n.endswith("통합서식.hwpx"))
        (tmp_path / "merged.hwpx").write_bytes(z.read(name))
    sec = zipfile.ZipFile(tmp_path / "merged.hwpx").read("Contents/section0.xml").decode()
    at = [sec.index(f"제{n}호 서식】") for n in (1, 2)]
    at += [sec.index(f"【별첨 제{n}호 서식】") for n in (1, 2, 3, 4)]
    assert at == sorted(at)
    parts = [sec[a:b] for a, b in zip(at, at[1:] + [len(sec)])]
    assert "(주)가상" in parts[2] and "홍길동" in parts[2], parts[2]
    for blank_part in parts[3:]:
        assert "(주)가상" not in blank_part and "홍길동" not in blank_part, blank_part


@pytest.mark.parametrize("line,want", [
    ("     제안사 : 회사명 기입  ", r"     제안사 : \(주\)가상 *$"),
    ("     제안사 : ", r"     제안사 : +\(주\)가상"),
    ("     대표자 : 법인대표자명 기입      (인)      ", r"     대표자 : 홍길동 +\(인\)      $"),
])
def test_proposer_line_and_fill_in_guide(tmp_path: Path, line: str, want: str):
    """12/30 대전 통합서식: '제안사 :' 줄과 '회사명 기입'·'법인대표자명 기입' 안내가 남은 서명 줄이 빔."""
    from quantdocs.fill import fill_hwpx

    body = f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{line}</hp:t></hp:run></hp:p>'
    rep = fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    got = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert re.search(want, got) and "기입" not in got and rep.seal_moved == [], got


@pytest.mark.parametrize("label", ["서약자      회사 대표", "서 약 자   업체 대표"])
def test_signer_company_rep_without_colon(tmp_path: Path, label: str):
    """12/30 통합서식: 쌍점 없는 '서약자      회사 대표          (인)'의 대표자 이름이 빔."""
    from quantdocs.fill import fill_hwpx

    body = f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{label}            (인)</hp:t></hp:run></hp:p>'
    rep = fill_hwpx(_mini_hwpx(tmp_path / "s.hwpx", body), tmp_path / "o.hwpx", vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동"}))
    got = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert re.search(rf"{label} 홍길동 +\(인\)$", got) and rep.seal_moved == [], got


def test_box_title_form_split_from_byeolji_block():
    """12/30 사용자 제보: '별지 제4호' 뒤에 '서식 26 | 확약서'·'서식 27 | 합의각서' 상자로 이어진 것이 한 묶음이 되어 통째로 공란."""
    from quantdocs.forms_cut import find_forms

    p = lambda t, pb=0: f'<hp:p pageBreak="{pb}"><hp:run><hp:t>{t}</hp:t></hp:run></hp:p>'
    box = lambda t, pb=0: (f'<hp:p pageBreak="{pb}"><hp:run><hp:tbl rowCnt="1" colCnt="1"><hp:tr><hp:tc><hp:subList>'
                           f'<hp:p><hp:run><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList></hp:tc></hp:tr></hp:tbl></hp:run></hp:p>')
    xml = "<hs:sec>" + "".join([
        box("서식 3 장 구분"), p("[별지 제4호 서식]"), p("입찰참가신청서"), box("서식 26  확약서"), p("확 약 서 본문"),
        box("서식 27  공동수급합의각서", 1), p("합의각서 본문"), box("서식 28 장 구분"), p("[별지 제5호 서식]"), box("서식 23 이름"), p("내용")]) + "</hs:sec>"
    got = [(f.no, "".join(x.text for x in f.paras)) for f in find_forms({"s": xml})]
    assert [no for no, _ in got] == ["4", "4-1", "4-2", "5"], got
    assert "확 약 서 본문" in got[1][1] and "27" not in got[1][1]
    assert got[2][1].startswith("서식 27") and "서식 28" in got[2][1]


def test_retiree_pledge_and_confirmation_lines(tmp_path: Path):
    """12/30 사용자 제보: '퇴직자 재직여부 확인서'(계약명·소속)와 확약서(연락처·'(인) * 안내' 줄), 연도 없는 '제 - 호' 칸."""
    from quantdocs.build import _MANUAL_FORM
    from quantdocs.fill import fill_hwpx

    assert not _MANUAL_FORM.search("퇴직자 재직여부 확인서") and _MANUAL_FORM.search("재직증명서")
    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    c = lambda col, row, t: (f'<hp:tc><hp:subList>{p(t)}</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/>'
                             f'<hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="9000" height="2000"/></hp:tc>')
    rows = [[c(0, 0, "소    속 :"), c(1, 0, "")], [c(0, 1, "주    소 :"), c(1, 1, "")], [c(0, 2, "대 표 자 :"), c(1, 2, "        (서명 또는 인)")]]
    table = "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    number = "<hp:p><hp:run><hp:tbl><hp:tr>" + c(0, 0, "입 찰 공 고") + c(1, 0, " 제  -  호") + "</hp:tr></hp:tbl></hp:run></hp:p>"
    body = (p("○ 계 약 명 :        ") + table + number + p("기 관 명 :") + p("주    소 :") + p("연 락 처 :")
            + p("대 표 자 :             (인)  * 반드시 법인인감 날인"))
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선군", "대표전화": "033-111-2222"})
    fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", body), tmp_path / "o.hwpx", v, title="가상 사업", g2b_no="R26BK01234567-000")
    text = re.sub(r"<[^>]+>", "", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    assert re.search(r"계 약 명 : 가상 사업", text), text
    assert re.search(r"소    속 :\(주\)가상", text), text
    assert "R26BK01234567-000" in text and "033-111-2222" in text
    assert re.search(r"홍길동\s+\(인\)  \* 반드시", text), text


def test_client_block_title_and_bond_short_label(tmp_path: Path):
    """12/30 상자 서식을 나누며 새로 채우게 된 서식: 제목 칸은 그대로, '(발주자)' 묶음은 비움, 서약자 표의 '기 관 명', '보 증 액'."""
    from quantdocs.fill import fill_hwpx

    p = lambda t: f'<hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    c = lambda col, row, t: (f'<hp:tc><hp:subList>{p(t)}</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/>'
                             f'<hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="9000" height="2000"/></hp:tc>')
    tbl = lambda rows: "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"
    body = (tbl([[c(0, 0, "서식 8"), c(1, 0, " 대표자 보안 서약서")]])
            + tbl([[c(0, 0, "서약자"), c(1, 0, "기 관 명 :"), c(2, 0, "")], [c(0, 1, ""), c(1, 1, "대 표 자 :"), c(2, 1, "   (서명 또는 인)")]])
            + p("원장 (발주자) ") + p("주소:") + p("성명:                    (인)")
            + p("(업체명) 대표 (계약자) ") + p("주소:")
            + p("∙보증금율 :  %") + p("∙보 증 액 :  금                 원정(￦              )") + p("입찰보증금 지급 확약"))
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선군"})
    fill_hwpx(_mini_hwpx(tmp_path / "a.hwpx", body), tmp_path / "o.hwpx", v, basis=100_000_000)
    text = re.sub(r"<[^>]+>", "|", zipfile.ZipFile(tmp_path / "o.hwpx").read("Contents/section0.xml").decode())
    text = re.sub(r"\|+", "|", text)
    assert "| 대표자 보안 서약서|" in text, text
    assert "기 관 명 :|(주)가상" in text, text
    assert text.count("강원 정선군") == 1 and text.index("강원 정선군") > text.index("(계약자)"), text
    assert "5%" in text and "￦ 5,000,000" in text, text


def test_bidder_name_line_and_rep_pledge(tmp_path: Path):
    """12/31 사용자(한국관광공사): '주 소 : / 상 호 : / 성 명 : (인)' 응찰자 묶음과 '보안서약서(대표자용)'의 성명·생년월일·사업명은 대표자 값.
    참여인력용 서약서와 대리인 묶음은 그대로 비움."""
    from quantdocs.fill import _text, fill_hwpx

    para = lambda t: f'<hp:p paraPrIDRef="0"><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p>'
    v = vault.Vault({}, info={"회사명": "(주)가상", "대표자": "홍길동", "주소": "강원 정선", "대표자 주민등록번호": "650312-*******"})

    def fill(name: str, lines: list[str]) -> str:
        src = _mini_hwpx(tmp_path / f"{name}.hwpx", "".join(para(t) for t in lines))
        fill_hwpx(src, tmp_path / f"{name}o.hwpx", v, title="가상 체험관 운영")
        sec = zipfile.ZipFile(tmp_path / f"{name}o.hwpx").read("Contents/section0.xml").decode()
        return re.sub(r"\s+", " ", _text(sec))

    bidder = ["        ( 응찰자 )  주   소 : ", "                    상   호 : ", "                    성   명 :                       (인)"]
    assert re.search(r"성 명 : 홍길동 +\(인\)", fill("b", bidder))
    assert fill("d", ["각 서", "업 체 명 : ", "성      명 :                  (인)"]).count("홍길동") == 1  # 두 번 넣지 않음
    assert "홍길동" not in fill("a", ["대  리  인", "상   호 : ", "성   명 :                       (인)"])
    pledge = ["사업명(프로젝트명) : ", "소  속  회 사 명 : ", "생   년   월  일 :                       ",
              "성            명 :                       (서명)"]
    t = fill("r", ["【서식 9호】", "보안서약서(대표자용)", *pledge])
    assert "사업명(프로젝트명) : 가상 체험관 운영" in t and "1965. 03. 12." in t and re.search(r"성 명 : 홍길동 +\(서명\)", t)
    t = fill("s", ["[첨부2] 보안서약서(참여인력용)", *pledge])
    assert "홍길동" not in t and "1965" not in t and "가상 체험관" not in t
