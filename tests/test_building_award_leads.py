import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from building_award_leads import dept_phone, find_dept, is_building, ref_dept, region_of, split_tel, tidy_tel, fix_regions, fix_places, write_web, sigungu_of, no_tel_reason, resolve_depts, write_xlsx, read_notes, carry_notes  # noqa: E402


def test_building_filter():
    assert is_building("다산동 행정복지센터 신축공사", "공사")
    assert is_building("○○도서관 건립 설계용역", "용역")
    assert not is_building("○○센터 신축 전기공사", "공사")
    assert not is_building("○○도서관 건립 건설사업관리용역", "용역")
    assert not is_building("노들섬 하늘예술정원 조성공사", "공사")
    assert not is_building("홍천농고 유리온실 개축공사", "공사")
    assert is_building("광장동 주민센터 리모델링 공사", "공사")


def test_region():
    assert region_of("경기도", "구리시", "") == ("경기", True)
    assert region_of("", "조달청 서울지방조달청", "") == (None, False)
    assert region_of("", "광주광역시 북구", "") == ("그 밖", False)
    assert region_of("", "강원특별자치도 원주시", "조달청 강원지방조달청") == ("강원", False)


def test_find_dept():
    text = "\n".join([
        "나. 전자입찰 … 조달청 전자조달 콜센터(1588-0800)에 문의하여 주시기 바랍니다.",
        "마. 공사 및 설계내역열람 사항은 평창군 문화예술과 국가유산팀(☎330-2044), 입찰에 관한 사항은 회계과 계약팀(☎330-2281)으로 문의",
    ])
    assert find_dept(text)[0] == "문화예술과 국가유산팀 (☎ 330-2044)"
    text = "\n".join([
        "- 공고・집행 및 계약체결: 강원특별자치도홍천교육지원청 행정과 재정팀 홍길동(☎033-430-1171)",
        "- 설계서 열람: 강원특별자치도홍천교육지원청 행정과 시설팀 홍길동(☎033-430-1180)",
    ])
    assert find_dept(text)[0] == "행정과 시설팀 (☎ 033-430-1180)"
    assert find_dept("자. 이의사항이 있는 경우 진천군청 회계과, 기획감사실로")[0] == ""
    # 조사 '과'는 부서가 아님 — 뒤에 전화·괄호·'에서'가 오는 이름만
    assert find_dept("설계도면과 물량내역서는 진천군 건축디자인과에서 열람할 수 있습니다")[0] == "건축디자인과"
    assert find_dept("가. 설계서 열람은 다음과 같이 합니다")[0] == ""
    assert find_dept("설계서 열람 시 재직증명서, 위임장과 도장(서명으로 대체 가능)을 지참")[0] == ""
    assert find_dept("아. 본 공사에 관한 자세한 사항은 우리군 건설교통과 소규모사업팀(☎043-830-3557, 홍길동)으로")[0] \
        == "건설교통과 소규모사업팀 (☎ 043-830-3557)"


def test_find_dept_skips_contract_clause():
    line = "14.1. 공고 및 계약에 관한 사항은 총무과(☎ 041-962-1250)로 과업내용 등은 시설팀(☎ 041-962-1290)으로 문의"
    assert find_dept(line)[0] == "시설팀 (☎ 041-962-1290)"
    line = "나. 설계서 문의는 입찰공고일로부터 입찰마감일까지 산림재난대응팀(☎031-858-0694)에서 가능합니다."
    assert find_dept(line)[0] == "산림재난대응팀 (☎ 031-858-0694)"
    line = "○ 기타 자세한 사항은 입찰에 관해서는 수원시 영통구 행정지원과(☎ 031-5191-8514), 공사(설계내역 등)에 관하여는 수원시 장애인복지과(031-5191-2207)로 문의"
    assert find_dept(line)[0] == "장애인복지과 (☎ 031-5191-2207)"


def test_find_dept_digits_and_phone_elsewhere():
    line = "타. 기타 입찰 및 계약관련 자세한 사항은 우리 시 회계과(☏ 041-746-5494)로,  설계내역 및 사업 관련 사항은 100세행복과(☏ 041-746-5335 담당자 : 홍길동)로 문의"
    assert find_dept(line)[0] == "100세행복과 (☎ 041-746-5335)"
    line = "1) 설계공모지침 및 과업내용: 강릉교육지원청 시설과 시설1팀 주무관 홍길동(033-640-3342)"
    assert find_dept(line)[0] == "시설과 시설1팀 (☎ 033-640-3342)"
    text = "○ 설계서 열람은 평창군산림조합 총무과 담당자 연락 후 예약하여 열람\n○ 공사에 관한 사항 : 평창군산림조합 총무과    (☎033-333-4122)"
    assert find_dept(text)[0] == "총무과 (☎ 033-333-4122)"


def test_ref_dept():
    assert ref_dept("도서관과-7030") == "도서관과"
    assert ref_dept("청년아동과 ") == "청년아동과"
    assert ref_dept("성평등가족부 청소년보호환경과") == "청소년보호환경과"  # '경과'로 걸러지지 않게
    assert ref_dept("회계과-5089") == ""  # 계약 부서는 사업 부서가 아님
    assert ref_dept("가평군 공고 제2026-794호") == ""


def test_split_tel():
    assert split_tel("건축디자인과 (☎ 043-539-0000)") == ("건축디자인과", "043-539-0000")
    assert split_tel("부서 표기 없음(담당자만) (☎ 033-375-6367)") == ("부서 표기 없음(담당자만)", "033-375-6367")
    assert split_tel("후보: A(☎ 1) / B") == ("후보: A(☎ 1) / B", "")
    assert split_tel("없음") == ("없음", "")
    assert split_tel("문화관광과 (☎ (02)860-2585)") == ("문화관광과", "02-860-2585")
    assert split_tel("사무실 (☎ 042)585-2778)") == ("사무실", "042-585-2778")
    assert split_tel("후보: A(☎ 1) / B(☎ 2)") == ("후보: A(☎ 1) / B(☎ 2)", "")


def test_dept_phone():
    text = "○ 수요기관과 관련된 현장설명 장소 - 경기도 여주시 건설과 홍길동 (☎ 031-887-3212) 이 입찰에"
    assert dept_phone("건설과", text) == "031-887-3212"
    assert dept_phone("건설과", "건설과 회계과 (☎ 031-887-0000)") == ""  # 다음 부서 번호는 안 가져옴
    assert dept_phone("고용관리과", "고용관리과 홍길동(☎031-259-0232)로 문의") == "031-259-0232"
    assert dept_phone("전시과", "홍길동 서울시립과학관전 시 과( ) 02-970-4531 hum") == "02-970-4531"


def test_tidy_tel():
    assert tidy_tel("063)633-8606") == "063-633-8606"
    assert tidy_tel("611-2432", "042") == "042-611-2432"
    assert tidy_tel("37800723", "02") == "02-3780-0723"
    assert tidy_tel("02–500-1257") == "02-500-1257"
    assert tidy_tel("02590", "02") == ""  # 자릿수가 모자란 값
    assert tidy_tel("***********") == "***********"
    assert tidy_tel("043*830*3557") == "043-830-3557"


def test_region_whole_words():
    assert region_of("충청북도 청주시 흥덕구", "청주성신학교")[0] == "충북"  # '청주시흥덕구' 속 '시흥' 아님
    assert region_of("", "재단법인 남원시바이오산업연구원")[0] is None  # '바이오산업' 속 '오산' 아님
    assert region_of("경기도 남양주시 다산동") == ("경기", True)
    assert region_of("", "국가보훈부 국립대전현충원")[0] == "대전"
    assert region_of("", "재단법인부산테크노파크")[0] == "그 밖"
    assert region_of("경기도", "경기도남양주교육청 심석초등학교") == ("경기", True)
    assert region_of("경기도 수원시", "창룡도서관 청개구리 연못 조성공사") == ("경기", False)  # '청개구리'의 '구리' 아님
    assert region_of("", "산림조합중앙회임업인종합연수원")[0] is None  # '연수원'의 '수원' 아님


def test_write_web(tmp_path):
    import json
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.title = "읽어보기"
    ws = wb.create_sheet("건축설계")
    ws.append(["지역", "공사·용역명", "공고서", "부서 근거(공고서 문장)", "공고번호"])
    ws.append(["서울", "○○도서관 설계", "열기", "긴 문장", "R26BK00000001-000"])
    wb.save(tmp_path / "a.xlsx")
    assert write_web(tmp_path / "a.xlsx", tmp_path / "w.json") == 1
    rows = json.loads((tmp_path / "w.json").read_text(encoding="utf-8"))["rows"]
    assert rows == [{"구분": "건축설계", "지역": "서울", "공사·용역명": "○○도서관 설계", "공고번호": "R26BK00000001-000"}]


def test_fix_regions(tmp_path):
    import json
    (tmp_path / "text").mkdir()
    (tmp_path / "text" / "A1.txt").write_text("주 소 : 대전광역시 서구 청사로 189\n대지위치 : 경기도 안양시 만안구 안양동 400-31", encoding="utf-8")
    (tmp_path / "text" / "A2.txt").write_text("소재지가 서울특별시인 업체\n 위 치 : 전라남도 진도군 임회면", encoding="utf-8")
    (tmp_path / "region_fix.json").write_text(json.dumps({"A3": ["서울", "박물관(서울 종로)"]}, ensure_ascii=False), encoding="utf-8")
    rows = [{"순위": 9, "지역": "확인 필요", "공고번호": f"A{i}-000", "비고": ""} for i in (1, 2, 3, 4)]
    assert fix_regions(rows, tmp_path) == 1  # A2(진도)는 지역 밖이라 뺌, '주소'·'소재지가' 줄은 안 봄
    assert [(r["공고번호"], r["지역"], r["순위"]) for r in rows] == [("A1-000", "경기", 1), ("A3-000", "서울", 1), ("A4-000", "확인 필요", 9)]
    assert "안양시" in rows[0]["비고"]


def test_fix_places(tmp_path):
    import json
    (tmp_path / "place_fix.json").write_text(json.dumps({"C1": ["충청남도 보령시 신흑동", "공고서 대지위치"], "C2": ["경기도 양주시 백석읍", "기관 누리집"],
                                                         "C3": ["전라남도 진도군", "x"],
                                                         "C4": ["경기도 시흥시 배곧동 (서울대학교 시흥캠퍼스 안)", "x"]}, ensure_ascii=False), encoding="utf-8")
    rows = [{"순위": 1, "지역": "서울", "공고번호": f"C{i}-000", "공사현장": ""} for i in (1, 2, 3, 4)]
    assert fix_places(rows, tmp_path) == 1  # C3는 지역 밖
    assert [(r["지역"], r["순위"], r["공사현장"][:7]) for r in rows] == [("충남", 3, "충청남도 보령"), ("경기 · 다산 인근", 0, "경기도 양주시"), ("경기", 1, "경기도 시흥시")]
    assert sigungu_of({**rows[0], "발주기관(수요기관)": "서울특별시교육청", "공고기관": "", "공사·용역명": "대천임해교육원", "비고": ""}, tmp_path) == "보령"


def test_resolve_depts_web(tmp_path):
    import json
    (tmp_path / "text").mkdir()
    (tmp_path / "dept_web.json").write_text(json.dumps({"D1-000": {"status": "누리집", "dept": "아동보육과", "phone": "031-123-4567",
                                                                   "quote": "아동보육과 보육시설팀 031-123-4567"}}, ensure_ascii=False), encoding="utf-8")
    rows = [{"공고번호": f"D{i}-000", "발주 부서": "", "_ref": ""} for i in (1, 2)]
    resolve_depts(rows, tmp_path)
    assert [(r["발주 부서"], r["부서 출처"]) for r in rows] == [("아동보육과 (☎ 031-123-4567)", "기관 누리집"), ("없음", "")]
    assert no_tel_reason(rows[1], rows[1]["발주 부서"]) == "공고서 없음"


def test_sigungu_of(tmp_path):
    (tmp_path / "text").mkdir()
    (tmp_path / "text" / "B2.txt").write_text("주 소 : 서울특별시 서초구 반포대로 217\n1.2. 공사현장 : 서울 중구 청계천로 86", encoding="utf-8")
    row = lambda no, region, site="", inst="": {"지역": region, "공고번호": f"{no}-000", "공사현장": site, "발주기관(수요기관)": inst,
                                               "공고기관": "", "공사·용역명": "청사 리모델링", "비고": ""}
    assert sigungu_of(row("B1", "서울", "서울특별시 성북구", "서울특별시교육청 서울특별시강동송파교육지원청"), tmp_path) == "성북구"
    assert sigungu_of(row("B2", "서울", "서울특별시", "경찰청"), tmp_path) == "중구"  # 조달청 '주소' 줄(서초)은 안 봄
    assert sigungu_of(row("B3", "경기 · 다산 인근", "", "경기도의정부교육청 녹양초등학교"), tmp_path) == "의정부"
    assert sigungu_of(row("B4", "인천", "", "인천광역시 검단구"), tmp_path) == "검단구"
    assert sigungu_of(row("B5", "세종", "세종특별자치시"), tmp_path) == "세종"
    # 인천 2026 개편 — 옛 구 + 동 이름 → 새 구, 동 이름이 없으면 옛 이름(12/28)
    assert sigungu_of(row("B6", "인천", "인천광역시 서구 원당동 123"), tmp_path) == "검단구"
    assert sigungu_of(row("B7", "인천", "인천광역시 서구 청라동 12"), tmp_path) == "서해구"
    assert sigungu_of(row("B8", "인천", "인천광역시 중구 운서동 1"), tmp_path) == "영종구"
    assert sigungu_of(row("B9", "인천", "인천광역시 동구 송림동"), tmp_path) == "제물포구"
    assert sigungu_of(row("C1", "인천", "", "인천광역시 서구"), tmp_path) == "서구"


def test_no_tel_reason():
    assert no_tel_reason({"부서 근거": "공고서 첨부 없음(나라장터 첨부 0건)"}, "없음") == "공고서 없음"
    assert no_tel_reason({}, "없음 · 계약 부서만 적힘") == "사업 부서 없음"
    assert no_tel_reason({}, "후보: A과(☎ 02-1) / B과") == "후보 여럿(부서 칸에 번호)"
    assert no_tel_reason({}, "청년아동과") == "공고서에 번호 없음"


def test_region_maps_cover_tab_regions():
    """'건축 발주처' 탭 지역 칩마다 설명 상자 지도가 있는지(12/28) — 지역 이름을 바꾸면 지도가 조용히 빠지지 않게."""
    static = Path(__file__).resolve().parent.parent / "webapp" / "static"
    regions = json.loads(re.search(r"const LEAD_REGIONS = (\[.*?\]);", (static / "index.html").read_text(encoding="utf-8")).group(1))
    maps = json.loads((static / "lead_maps.json").read_text(encoding="utf-8"))["regions"]
    assert set(regions) - {"확인 필요"} == set(maps)


def test_contact_notes_carried_over(tmp_path):
    base = {"공사·용역명": "○○ 도서관 증축공사", "발주기관(수요기관)": "○○시", "순위": 1, "발주 부서": "", "공고번호": "R26BK00000001-000"}
    other = {**base, "공사·용역명": "△△ 복지관 신축", "공고번호": "R26BK00000002-000"}
    write_xlsx(tmp_path / "건축_발주처_목록_20261216.xlsx", {"건축공사": [{**base, "연락 결과": "예전 판"}]}, [("a", "b")])
    write_xlsx(tmp_path / "건축_발주처_목록_20261228.xlsx", {"건축공사": [{**base, "연락 결과": "12/29 통화, 1월 재연락"}, other]},
               [("a", "b")])
    notes = read_notes(tmp_path)  # 가장 최근 판만
    assert [n[2] for n in notes] == ["12/29 통화, 1월 재연락"]
    new = {"건축공사": [{**base, "공고번호": "R26BK00000009-000", "연락 결과": ""}, {**other, "연락 결과": ""}]}
    assert carry_notes(new, notes) == []  # 재공고로 번호가 바뀌어도 공사명·기관으로
    assert [r["연락 결과"] for r in new["건축공사"]] == ["12/29 통화, 1월 재연락", ""]
    assert carry_notes({"건축공사": []}, notes) == ["R26BK00000001-000"]
    assert read_notes(tmp_path / "없음") == []


def test_locked_excel_saved_under_other_name(tmp_path, monkeypatch):
    from openpyxl.workbook.workbook import Workbook
    real = Workbook.save
    def save(self, filename):
        if Path(filename).name == "건축_발주처_목록_20261228.xlsx":  # 엑셀로 열어 둔 파일
            raise PermissionError(filename)
        return real(self, filename)
    monkeypatch.setattr(Workbook, "save", save)
    rows = {"건축공사": [{"공사·용역명": "○○ 도서관", "발주기관(수요기관)": "○○시", "순위": 1, "발주 부서": "",
                       "공고번호": "R26BK00000001-000", "연락 결과": "메모"}]}
    out = write_xlsx(tmp_path / "건축_발주처_목록_20261228.xlsx", rows, [("a", "b")])
    assert out.name == "건축_발주처_목록_20261228_2.xlsx" and out.exists()
    assert [n[2] for n in read_notes(tmp_path)] == ["메모"]
