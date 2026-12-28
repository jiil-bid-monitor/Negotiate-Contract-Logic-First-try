"""건축공사·건축설계 낙찰(개찰 1순위) 건의 발주처 목록 — 공공 가구 배치 컨설팅 영업용(2026-12-16, 전무님 요청).

나라장터 개찰결과 목록(공사·용역)과 입찰공고 목록을 기간으로 받아(7일씩 — 조회기간 한도) 공고번호로 맞춘 뒤,
직원이 근무하는 시설(도서관·행정복지센터·보건소·복지관·문화시설 …)의 신축·증축·리모델링 건만 남긴다.
지역 = 충청권부터 위쪽(서울·인천·경기·강원·충북·충남·대전·세종), 남양주 다산 인근을 맨 위로.

    py scripts/building_award_leads.py      # 2026-01-01 ~ 오늘 → \\jiilserver\009 가구배치컨설팅\01_낙찰리스트\건축_발주처_목록_날짜.xlsx

공고서는 같은 폴더 02_공고서원문\에 받고, 그 안의 '설계서 열람·공사 문의' 부서를 발주 부서 칸에 넣는다.
받은 목록은 이 PC output/가구컨설팅/cache/에 7일 단위로 남겨 다시 돌리면 그 기간은 안 부른다(오늘이 든 기간만 다시 받음) —
새 낙찰 건을 더할 때도 같은 명령. 결과 파일은 회사 영업 자료 — 저장소에 올리지 않음.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_bid_results import QUOTA_CODE, service_key  # noqa: E402
from find_bid_targets import windows  # noqa: E402

from nego import fields as F  # noqa: E402
from nego.http_client import ApiConfig, ApiError, ApiResultError, DataGoKrClient  # noqa: E402

WORKS = {"공사": "건축공사", "용역": "건축설계"}

# 건물 용도 — 위에서부터 처음 맞는 것
USES = [
    ("도서관", ["도서관"]),
    ("행정복지센터·청사", ["행정복지센터", "주민센터", "읍사무소", "면사무소", "동사무소", "청사", "민원"]),
    ("보건소", ["보건소", "보건지소", "보건진료소", "치매안심", "정신건강", "건강생활지원"]),
    ("복지시설", ["복지관", "복지센터", "가족센터", "노인", "경로", "장애인", "돌봄", "아동", "청소년", "어린이집", "육아", "상담"]),
    ("문화·체육", ["문화", "예술", "공연", "체육", "수영장", "생활SOC", "커뮤니티", "주민복합", "평생학습"]),
    ("전시", ["박물관", "미술관", "기념관", "전시관", "체험관", "과학관", "홍보관"]),
    ("치안·소방", ["경찰", "지구대", "파출소", "소방서", "안전센터", "119"]),
    ("학교·교육", ["학교", "교사동", "유치원", "교육", "연수원", "기숙사", "생활관"]),
    ("업무시설", ["센터", "회관", "사옥", "본관", "별관", "관리동", "사무소", "일자리", "창업"]),
]
BUILD = ["신축", "증축", "개축", "재건축", "건립", "리모델링", "이전", "조성", "대수선", "확장", "건축공사"]
# 건물 본공사가 아닌 것(분리발주 공종·부대공사·토목·조사 용역 등)
EXCLUDE = ["전기", "통신", "소방", "기계설비", "설비공사", "조경", "토목", "철거", "해체", "석면", "방수", "도장", "지붕",
           "외벽", "냉난방", "승강기", "엘리베이터", "태양광", "감리", "건설사업관리", "측량", "지반", "안전진단",
           "안전점검", "정밀점검", "내진", "구조검토", "구조안전", "관급", "폐기물", "하수", "정수", "처리장", "자원회수",
           "자원순환", "물류", "주차", "화장실", "창고", "축사", "저수지", "배수", "도로", "교량", "하천", "보수공사",
           "보수보강", "공동주택", "행복주택", "임대주택", "아파트", "타당성", "기본계획", "용역관리", "구매", "임차",
           # 직원이 근무하지 않는 곳(12/16 공고서 확인 — 정원 조성·유리온실이 섞여 들어옴). '광장'·'공원'만은 동 이름(광장동)에 걸려 조성 꼴로만
           "정원", "공원조성", "근린공원", "체육공원", "어린이공원", "도시공원", "광장조성", "숲길", "휴양림", "산책로", "둘레길",
           "놀이터", "캠핑", "야영", "온실", "경관", "조형물", "전망대", "데크", "운동장", "파크골프", "테니스", "야구장",
           "축구장", "게이트볼", "묘지", "봉안", "경로당", "마을회관", "문화거리", "특화거리", "통학로", "트렌치"]
NEAR = ["남양주", "구리", "하남", "의정부", "양주", "포천", "가평", "양평", "경기도광주", "광주시", "동두천", "연천"]
SIDO = {"서울", "인천", "경기", "강원", "충청북도", "충북", "충청남도", "충남", "대전", "세종"}
NEAR_SGG = {w for w in NEAR if not w.startswith("경기도") and w != "광주시"} | {"광주"}  # 시·군 칸 이름으로
_PREFIX = re.compile(r"^(?:국립|재단법인|사단법인|경기도|강원특별자치도|강원도|충청북도|충청남도|서울특별시|인천광역시|대전광역시|세종특별자치시)+")
REGIONS = [  # (지역, 알아볼 글자) — 기관 이름에 시·도가 없을 때를 위해 시·군 이름도
    ("서울", ["서울"]),
    ("인천", ["인천"]),
    ("경기", ["경기", "수원", "성남", "고양", "용인", "부천", "안산", "안양", "남양주", "화성", "평택", "의정부", "시흥",
             "파주", "김포", "광명", "군포", "하남", "오산", "이천", "안성", "의왕", "양주", "구리", "포천", "여주",
             "동두천", "과천", "가평", "양평", "연천"]),
    ("강원", ["강원", "춘천", "원주", "강릉", "동해", "태백", "속초", "삼척", "홍천", "횡성", "영월", "평창", "정선",
             "철원", "화천", "양구", "인제", "양양"]),
    ("충북", ["충청북도", "충북", "청주", "충주", "제천", "보은", "옥천", "영동", "증평", "진천", "괴산", "음성", "단양"]),
    ("충남", ["충청남도", "충남", "천안", "공주", "보령", "아산", "서산", "논산", "계룡", "당진", "금산", "부여",
             "서천", "청양", "홍성", "예산", "태안"]),
    ("대전", ["대전"]),
    ("세종", ["세종"]),
]
OTHER_SIDO = ["부산", "대구", "광주광역시", "울산", "전라", "전북", "전남", "경상", "경북", "경남", "제주"]

KEEP_OPEN = ["bidNtceNo", "bidNtceOrd", "bidNtceNm", "opengDt", "prtcptCnum", "opengCorpInfo", "progrsDivCdNm",
             "ntceInsttNm", "dminsttNm"]
KEEP_NOTICE = ["bidNtceNo", "bidNtceOrd", "bidNtceNm", "ntceInsttNm", "dminsttNm", "ntceInsttOfclNm",
               "ntceInsttOfclTelNo", "ntceInsttOfclEmailAdrs", "cnstrtsiteRgnNm", "mainCnsttyNm", "presmptPrce",
               "bdgtAmt", "bidNtceDtlUrl", "stdNtceDocUrl", "refNo", "bidNtceDt"] + [f"ntceSpecFileNm{i}" for i in range(1, 11)] \
    + [f"ntceSpecDocUrl{i}" for i in range(1, 11)]


def sq(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


SCHOOL = ["학교", "교사동", "유치원", "교육청", "교육지원청"]


def use_of(title: str, inst: str = "") -> str | None:
    """건물 용도. 학교·교육청 건은 제목에 '체육실' 같은 낱말이 있어도 학교로(12/16 — 급식실·체육실 공사가 문화·체육에 섞임)."""
    t = sq(title)
    if any(w in t + sq(inst) for w in SCHOOL):
        return "학교·교육"
    return next((name for name, words in USES if any(w in t for w in words)), None)


def is_building(title: str, work: str) -> bool:
    """직원이 근무하는 시설의 신축·증축·리모델링 본공사(공사) 또는 그 설계(용역)."""
    t = sq(title)
    if not use_of(t) or not any(w in t for w in BUILD) or any(w in t for w in EXCLUDE):
        return False
    return work == "공사" or "설계" in t


def region_of(*texts: str) -> tuple[str | None, bool]:
    """(지역, 다산 인근인지). 공사현장 지역을 먼저 넘길 것 — 앞 글에서 시·도를 찾으면 그것으로 정함."""
    # 시·도 이름은 글 속 어디든, 시·군 이름은 낱말 앞머리로만(앞의 '경기도'·'국립' 등은 떼고) — 붙여 쓴 글 속 글자를
    # 잡지 않게('청주시흥덕구'의 '시흥', '바이오산업'의 '오산', '연수원'의 '수원', '청개구리'의 '구리', 12/16)
    texts = [t for t in texts if t and "조달청" not in t]  # 조달청 지방청 이름은 공사 지역이 아님
    toks = lambda t: {x for tok in re.findall(r"[가-힣]+", t) for x in (tok, _PREFIX.sub("", tok))}
    has = lambda t, ws: any((w in sq(t)) if w in SIDO else any(x.startswith(w) for x in toks(t)) for w in ws)
    every = " ".join(texts).replace("광주광역시", "")
    for t in texts:
        hit = next((name for name, ws in REGIONS if has(t, ws)), None)
        if hit == "경기" and "광주광역시" in sq(t):
            hit = None
        if hit:
            return hit, hit == "경기" and has(every, NEAR)
        if any(w in sq(t) for w in OTHER_SIDO):
            return "그 밖", False
    return None, False


def fetch_windows(client, base_url, op, begin: date, end: date, work: str, kind: str, cache: Path, keep: list[str],
                  log) -> tuple[list[dict], bool]:
    """7일씩 받아 건물 건만 남긴다. 다 지난 기간은 cache에 남겨 다음엔 안 부름. (행, 하루 한도에 걸렸나)."""
    out: list[dict] = []
    today = date.today()
    for a, b in windows(begin, end, 7):
        path = cache / f"{kind}_{work}_{a[:8]}_{b[:8]}.json"
        if path.exists():
            out += json.loads(path.read_text(encoding="utf-8"))
            continue
        try:
            rows = client.fetch_all_pages(base_url, op, {"inqryDiv": "1", "inqryBgnDt": a, "inqryEndDt": b},
                                          f"{kind} {work} {a[:8]}")
        except ApiResultError as err:
            if err.result_code == QUOTA_CODE:
                return out, True
            log(f"  {kind} {work} {a[:8]}~{b[:8]} 실패: {str(err)[:200]}")
            continue
        except ApiError as err:
            log(f"  {kind} {work} {a[:8]}~{b[:8]} 실패: {str(err)[:200]}")
            continue
        picked = [{k: r.get(k, "") for k in keep} for r in rows if is_building(r.get("bidNtceNm", ""), work)]
        if datetime.strptime(b[:8], "%Y%m%d").date() < today:
            path.write_text(json.dumps(picked, ensure_ascii=False), encoding="utf-8")
        log(f"  {kind} {work} {a[:8]}~{b[:8]}: {len(rows)}건 중 건물 {len(picked)}건")
        out += picked
    return out, False


def latest(rows: list[dict]) -> dict[str, dict]:
    """공고번호마다 마지막 차수."""
    out: dict[str, dict] = {}
    for r in rows:
        no = r["bidNtceNo"]
        if no not in out or out[no].get("bidNtceOrd", "") <= r.get("bidNtceOrd", ""):
            out[no] = r
    return out


def notice_doc(n: dict) -> tuple[str, str]:
    """공고서 파일(이름, 주소) — 이름에 '공고'가 든 한글·PDF 먼저, 없으면 표준공고문."""
    files = [(n.get(f"ntceSpecFileNm{i}", ""), n.get(f"ntceSpecDocUrl{i}", "")) for i in range(1, 11)]
    files = [(nm, url) for nm, url in files if nm and url]
    for nm, url in files:
        if "공고" in nm and nm.lower().endswith((".hwp", ".hwpx", ".pdf")):
            return nm, url
    return ("표준공고문", n["stdNtceDocUrl"]) if n.get("stdNtceDocUrl") else ("", "")


# 공고서의 사업 부서 줄 — '설계서는 ○○군 건축디자인과(☎…)에서 열람', '공사 및 설계에 관한 사항은 문화예술과 국가유산팀(☎330-2044)'
_DEPT_LINE = re.compile(r"설계|과업|공사\s*(?:및|에\s*관한|관련)|사업\s*(?:담당|부서|관련)|현장\s*설명|열람")
_DEPT_TOK = re.compile(r"(?<![가-힣\d])\d{0,3}[가-힣]{2,20}\d?(?:과|실|팀|사업소|담당관)(?=[^가-힣]|에서|$)")  # 낱말 중간에서 안 자름, '100세행복과'·'시설2팀'(12/16)
_DEPT_BAD = ("회계", "재정", "계약", "감사", "조달", "콜센터", "경리", "재무", "구매", "기술지원과",
             "결과", "효과", "초과", "경과", "사실", "부실", "화장실", "위임장",  # 통과·부과는 교통과·○○부과 부서를 막아 뺌
             "공고문", "입찰", "위원", "회의실", "강의실")
_DEPT_SKIP = re.compile(r"부패|비리|이의|신고|콜센터|하도급|안전보건|조직도|건설일자리|혁신방안")  # 서울시 공고마다 든 본청 문의 줄
# 부서 이름 앞 같은 마디에 '계약·입찰에 관한 사항'이 있으면 계약 담당('공고 및 계약에 관한 사항은 총무과로, 과업내용은 시설팀')
_CONTRACT_CTX = re.compile(r"(?:계약|입찰|낙찰|집행)\s*(?:에\s*관(?:한|해|하여)|관련|사항|담당|체결|및\s*계약)")  # \'입찰에 관해서는 행정지원과\'(12/16)
_PHONE = re.compile(r"(?:0\d{1,2}[-)\s.]{1,2})?\d{3,4}-\d{4}")
# 부서 이름 바로 뒤 — 조사 '과'(입찰과 관련·다음과 같이·설계도면과 내역서)와 가름
_DEPT_AFTER = re.compile(r"\s*(?:\(|（|☎|☏|전화|TEL|tel|에서|에\s|,|·|$|\d|(?:주무관|담당자?|팀장|과장|계장)|[가-힣]{2,4}\s*(?:\(\s*)?(?:☎|☏|전화|\d))")  # 사람 이름 뒤 전화(\'시설팀 홍길동(☎\')


def _bad(tok: str) -> bool:
    return any(b in tok.replace("환경과", "") for b in _DEPT_BAD)  # '청소년보호환경과'의 '경과'(12/16)


def find_dept(text: str) -> tuple[str, str]:
    """공고서 글 → ('건축디자인과 (☎ 043-539-0000)', 근거 문장). 설계·열람·문의가 함께 든 줄을 먼저, 계약·회계 부서는 뺌."""
    best, best_score, evidence = "", 0, ""
    for line in text.splitlines():
        if not _DEPT_LINE.search(line) or _DEPT_SKIP.search(line):
            continue
        score = 2 if "설계" in line and re.search(r"열람|관한|문의|사항", line) else 1
        if score <= best_score:
            continue
        for m in _DEPT_TOK.finditer(line):
            if _bad(m.group()):
                continue
            pre = re.split(r"[,，;)]|으?로\s", line[max(0, m.start() - 40):m.start()])[-1]
            if _CONTRACT_CTX.search(pre) and not re.search(r"설계|과업|공사(?!입찰)|열람", pre):
                continue
            name, end = m.group(), m.end()
            nxt = _DEPT_TOK.match(line, end + 1) if line[end:end + 1] == " " else None  # '문화예술과 국가유산팀'
            if nxt and not _bad(nxt.group()):
                name, end = f"{name} {nxt.group()}", nxt.end()
            if not _DEPT_AFTER.match(line, end):
                continue
            seg = line[end:end + 40]
            other = _DEPT_TOK.search(seg)  # 다음 부서(회계과 등)의 전화를 가져오지 않게 거기서 끊음
            phone = _PHONE.search(seg[:other.start()] if other else seg)
            best, best_score = name + (f" (☎ {phone.group()})" if phone else ""), score
            evidence = re.sub(r"\s+", " ", line[max(0, m.start() - 50):end + 40]).strip()
            break
    if best and "☎" not in best:  # '총무과 담당자 연락 후 열람' 줄엔 전화가 없음 — 같은 부서 이름 바로 뒤 전화를 글 전체에서
        tel = dept_phone(best, text)
        best += f" (☎ {tel})" if tel else ""
    return best, evidence


def dept_phone(name: str, text: str) -> str:
    """글 전체에서 부서 이름 바로 뒤(사람 이름·직함은 건너뜀)의 전화 — '건설과 홍길동 (☎ 031-887-3212)'."""
    who = r"(?:\s*(?![가-힣]*(?:과|팀|실|소)(?![가-힣]))[가-힣]{2,4}(?:\s*(?:주무관|주무|팀장|과장|계장|담당자?))?)?"
    spaced = r"\s*".join(re.escape(c) for c in name if not c.isspace())  # 원문 글자 띄움 '전 시 과'
    m = re.search(spaced + who + r"[\s(（)）☎☏:전화]{0,10}(" + _PHONE.pattern + ")", text)
    return m.group(1) if m else ""


_MASKED = re.compile(r"\*")
AREA = {"서울": "02", "인천": "032", "경기": "031", "경기 · 다산 인근": "031", "강원": "033", "충남": "041", "대전": "042",
        "충북": "043", "세종": "044"}


def tidy_tel(tel: str, area: str = "") -> str:
    """전화 표기 맞춤 — '063)633-8606' → 063-633-8606, 지역번호 없는 '611-2432' → 042-611-2432(같은 줄 번호의 지역번호),
    '02–500' 긴 줄표, 자릿수가 모자란 값('02590')은 빈 값."""
    t = re.sub(r"[–—]", "-", (tel or "").strip())
    t = re.sub(r"^\(?(0\d{1,2})\)\s*(?=\d)", r"\1-", t)
    t = re.sub(r"^(0\d{1,2})\*(\d{3,4})\*(\d{4})$", r"\1-\2-\3", t)  # 괴산군 공고서 '043*830*3557' (가린 번호 '***'는 그대로)
    if "*" in t:
        return t
    if area and re.fullmatch(r"\d{3,4}-\d{4}", t):
        return f"{area}-{t}"
    if area and re.fullmatch(r"\d{7,8}", t):
        return f"{area}-{t[:-4]}-{t[-4:]}"
    return t if len(re.sub(r"\D", "", t)) >= 7 else ""


# 공고서의 사업 장소 줄 — '대지위치 : 경기도 안양시 …'·'용역현장 : 경기도 김포시'·'대상 : 수린빌딩(인천시 서구 …)'.
# 발주기관 '주소'·참가자격 '소재지가 …인 업체' 줄은 공사 장소가 아니라 안 봄. 그냥 '위치'는 ':'가 붙을 때만('위치나 구축 규모는'은 아님)
_SITE = re.compile(r"(?:대지\s*위치|(?:사업|건립|공사|과업|설치)\s*위\s*치|사업\s*(?:장소|대상지|현장)|(?:용역|공사)\s*(?:현장|장소)|현장\s*위치|용역\s*대상(?:\s*\(장소\))?|대상지\s*위치|공간적\s*범위)"
                   r"\s*[:：|]?\s*([^\n]{4,60})|(?<![가-힣])(?:위\s*치|대\s*상)\s*[:：|]\s*([^\n]{4,60})"
                   r"|(?<![가-힣])위\s*치\s+((?:서울|인천|경기|강원|충청|충북|충남|대전|세종)[^\n]{4,60})")  # '위치 충청북도 충주시 …'(':' 없음)
_site_text = lambda m: next(g for g in m.groups() if g)


def fix_regions(rows: list[dict], cache: Path) -> int:
    """지역을 못 정한 줄(설계 용역은 나라장터에 현장 칸이 없음, 12/23) — 공고서의 사업 장소 줄로, 없으면 cache/region_fix.json
    (공고서에 주소가 없어 사람이 확인한 값 {공고번호: [지역, 근거]}). 지역 밖이면 목록에서 뺌. 뺀 줄 수."""
    path = cache / "region_fix.json"
    fix = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    keep, dropped = [], 0
    for r in rows:
        if r["순위"] == 9:
            no = r["공고번호"].split("-")[0]
            text = "".join(p.read_text(encoding="utf-8", errors="replace") for p in sorted((cache / "text").glob(f"{no}*.txt")))
            hit = next(((reg, near, re.sub(r"\s+", " ", m.group(0)).strip()) for m in _SITE.finditer(text)
                        for reg, near in [region_of(_site_text(m))] if reg), None)
            if hit is None and no in fix:
                hit = (fix[no][0], False, fix[no][1])
            if hit:
                reg, near, why = hit
                if reg == "그 밖":
                    dropped += 1
                    continue
                set_region(r, reg, near)
                r["비고"] = "; ".join(x for x in [r["비고"], f"지역: {why[:60]}"] if x)
        keep.append(r)
    rows[:] = keep
    return dropped


def set_region(r: dict, reg: str, near: bool) -> None:
    r["순위"] = 0 if near else 1 if reg in ("서울", "인천", "경기") else 2 if reg == "강원" else 3
    r["지역"] = "경기 · 다산 인근" if near else reg


def fix_places(rows: list[dict], cache: Path) -> int:
    """공사 장소가 나라장터·공고서에 없어 시·군을 못 읽던 줄(12/23 사용자) — cache/place_fix.json {공고번호: [주소, 근거]}
    (사람이 기관 누리집 '오시는 길' 등 공식 자료로 찾은 주소)를 공사현장 칸에 넣고, 발주기관 기준 지역과 다르면 지역도 고침
    (서울시교육청의 대천임해교육원 → 충남 등). 지역 밖이면 목록에서 뺌. 뺀 줄 수."""
    path = cache / "place_fix.json"
    fix = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    keep, dropped = [], 0
    for r in rows:
        got = fix.get(r["공고번호"].split("-")[0])
        if got:
            r["공사현장"] = got[0]
            reg, near = region_of(got[0].split("(")[0])  # 괄호 설명('서울대학교 시흥캠퍼스 안')의 시·도 이름은 안 봄
            if reg == "그 밖":
                dropped += 1
                continue
            if reg:
                set_region(r, reg, near)
        keep.append(r)
    rows[:] = keep
    return dropped


# 시·군·구 이름(12/23 사용자 '경기 - 의정부처럼 세분화') — 경기·강원·충청은 REGIONS 글자에서, 특별·광역시는 구 이름(인천은 2026 개편 구 포함)
SIGUNGU = {
    "서울": "종로 중구 용산 성동 광진 동대문 중랑 성북 강북 도봉 노원 은평 서대문 마포 양천 강서 구로 금천 영등포 동작 관악 서초 강남 송파 강동".split(),
    "인천": "중구 동구 미추홀 연수 남동 부평 계양 서구 강화 옹진 검단 서해 영종 제물포".split(),
    "대전": "동구 중구 서구 유성 대덕".split(),
    **{reg: [w for w in ws if w not in SIDO and w not in ("충청북도", "충청남도")] + {"경기": ["광주"], "강원": ["고성"]}.get(reg, [])
       for reg, ws in REGIONS if reg in ("경기", "강원", "충북", "충남")},
}


def sigungu_of(r: dict, cache: Path) -> str:
    """줄의 시·군·구 — 공사현장 → 지역 근거 → 공고서 사업 장소 줄(그 줄의 시·도가 이 줄 지역과 같을 때만) → 발주기관 → 공고기관 → 공사명.
    교육지원청('강동송파') 같은 묶음 기관 이름보다 공사 장소가 먼저. 못 찾으면 빈 값(세종은 늘 빈 값)."""
    sido = "경기" if r["지역"].startswith("경기") else r["지역"]
    if sido == "세종":
        return "세종"  # 아래 시·군이 없는 시
    names = sorted(SIGUNGU.get(sido, []), key=len, reverse=True)
    if not names:
        return ""
    no = r["공고번호"].split("-")[0]
    text = "".join(p.read_text(encoding="utf-8", errors="replace") for p in sorted((cache / "text").glob(f"{no}*.txt")))
    site = [t for m in _SITE.finditer(text) for t in [_site_text(m)] if region_of(t)[0] in (sido, None)]  # 다른 시·도 줄은 안 씀
    note = re.search(r"지역: (.*)", r.get("비고", ""))
    srcs = [r.get("공사현장", ""), note[1] if note else "", *site, r.get("발주기관(수요기관)", ""), r.get("공고기관", ""), r["공사·용역명"]]
    for t in srcs:
        toks = [x for tok in re.findall(r"[가-힣]+", t or "") for x in (tok, _PREFIX.sub("", tok))]
        hit = next((n for tok in toks for n in names if tok.startswith(n)), None)
        if hit:
            gu = hit if sido not in ("서울", "인천", "대전") or hit.endswith("구") else hit + ("군" if hit in ("강화", "옹진") else "구")
            return incheon_gu(gu, srcs) if sido == "인천" else gu
    return ""


# 인천 2026-07-01 개편 — 옛 서구·중구·동구는 같은 글들(공사현장·공고서 사업 장소·공사명 …)의 동 이름으로 새 구(12/28 사용자)
INCHEON_2026 = {
    "서구": {"검단구": "검단 불로 대곡 마전 당하 원당 오류 왕길 아라 금곡", "서해구": "청라 가정 석남 신현 원창 가좌 연희 검암 경서 시천 공촌 심곡 루원"},
    "중구": {"영종구": "영종 운서 운남 운북 중산 을왕 무의 용유 하늘", "제물포구": "신포 신흥 도원 율목 연안 북성 송월 인현 답동 선화 송학 선린 월미 동인천 개항 중앙동"},
    "동구": {"제물포구": ""},
}


def incheon_gu(old: str, texts: list[str]) -> str:
    """옛 구 이름이면 동 이름으로 새 구, 동 이름을 못 찾으면 옛 이름 그대로(동구는 늘 제물포구)."""
    table = INCHEON_2026.get(old)
    if not table:
        return old
    for tok in (tok for t in texts for tok in re.findall(r"[가-힣]+", t or "")):
        for gu, words in table.items():
            if any(tok.startswith(w) for w in words.split()):
                return gu
    return next(iter(table)) if len(table) == 1 else old


def fill_phones(rows: list[dict], cache: Path) -> None:
    """전화가 빈 줄을 공고서로 메움(12/16 사용자 — 부서 전화가 없고 계약 담당 전화가 ***면 연락을 못 함).
    ① 부서 이름만 있으면 그 이름 바로 뒤 번호 ② 계약 담당 전화가 가려졌거나 비면 공고서의 계약·입찰 문의 번호
    ③ 그래도 없으면 공고서의 기관 전화 → 기관 대표번호(cache/phone_fix.json, 공식 누리집) → 이메일 안내.
    표기를 맞추고 공고서 원문의 번호 오타(phone_fix.json, 근거와 함께)를 바로잡음."""
    path = cache / "phone_fix.json"
    fixes = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    # 공고서에 번호가 없는 부서 — 기관 공식 누리집에서 찾아 원문 대조한 번호 {"기관|부서": {phone, url, kind, quote}} (12/23 사용자)
    web = cache / "dept_phone_web.json"
    webtel = json.loads(web.read_text(encoding="utf-8")) if web.exists() else {}
    for r in rows:
        text = "".join(p.read_text(encoding="utf-8", errors="replace") for p in sorted((cache / "text").glob(f"{r['공고번호']}*.txt")))
        note = [r["비고"]] if r.get("비고") else []
        dept = r.get("발주 부서", "")
        if text and r.get("부서 출처") and "☎" not in dept:
            tel = dept_phone(dept, text)
            if tel:
                dept = f"{dept} (☎ {tel})"
        m = re.fullmatch(r"(.*?)\s*\(☎\s*(.+)\)", dept)
        dtel = m[2].strip() if m and "☎" not in m[1] + m[2] else ""
        codes = [c for t in (dtel, r.get("연락처", "")) for c in re.findall(r"^\(?(0(?:2|[3-6]\d))\)?[-)\s]", t.strip())]
        area = codes[0] if codes else AREA.get(r["지역"], "")
        if dtel:
            dept = f"{m[1]} (☎ {tidy_tel(dtel, area)})"
        r["연락처"] = tidy_tel(r.get("연락처", ""), area)
        if text and (not r["연락처"] or _MASKED.search(r["연락처"])):
            for line in text.splitlines():
                p = _PHONE.search(line)
                if p and re.search(r"계약|입찰", line) and not re.search(r"조달청|콜센터|1588|건축사|신고|부패|비리|감사", line):
                    r["연락처"] = tidy_tel(p.group(), area)
                    note.append("계약 담당 전화는 공고서에서(나라장터엔 비었거나 가려짐)")
                    break
        for wrong, (right, why) in fixes.get("fix", {}).get(r["공고번호"], {}).items():
            if wrong in dept or wrong in r["연락처"]:
                dept, r["연락처"] = dept.replace(wrong, right), r["연락처"].replace(wrong, right)
                note.append(why)
        w = webtel.get(f"{r['발주기관(수요기관)']}|{dept}") if "☎" not in dept else None
        if w:
            dept = f"{dept} (☎ {tidy_tel(w['phone'], area)})"  # 출처는 cache에만(12/23 사용자 '출처는 빼줘')
        r["발주 부서"] = dept
        if not ("☎" in dept or (r["연락처"] and not _MASKED.search(r["연락처"]))):
            got = ""
            for line in text.splitlines():  # 계약 문구가 없는 줄의 기관 전화('○ 전 화 : 063)633-8606(산업기반팀)')
                p = _PHONE.search(line)
                if p and not re.search(r"조달청|콜센터|1588|건축사|신고|부패|비리|감사|팩스|FAX|fax", line[:p.start()]):
                    got = f"공고서의 기관 전화: {tidy_tel(p.group(), area)}"
                    break
            agency = fixes.get("agency", {}).get(r["발주기관(수요기관)"])
            got = got or (f"공고에 전화 없음, {agency[1]}: {agency[0]}" if agency else "")
            note.append(got or "공고에 전화 없음: 기관 대표번호로 문의")
            if r.get("이메일"):
                note.append(f"담당 이메일 {r['이메일']}")
        r["비고"] = "; ".join(note)


def _digits(phone: str) -> list[str]:
    return re.findall(r"\d+", phone or "")


def verify_dept(r: dict) -> str:
    """역추적 대조 — 부서 전화 국번 = 계약 담당 전화 국번, 또는 근거 문장에 발주기관 이름. 둘 다 아니면 '의심'."""
    dept, ev = r["발주 부서"], r.get("부서 근거", "")
    if not dept:
        return ""
    mine, agency = _digits(dept.partition("☎")[2]), _digits(r.get("연락처", ""))
    if len(mine) >= 2 and len(agency) >= 3 and mine[-2] == agency[-2] and (len(mine) < 3 or mine[0] == agency[0]):
        return "전화"
    names = {w for k in ("발주기관(수요기관)", "공고기관") for w in r.get(k, "").split() if len(w) >= 2}
    if any(w in ev for w in names):
        return "기관"
    return "의심"


def fill_depts(rows: list[dict], cache: Path, workers: int = 4) -> None:
    """공고서를 받아 '발주 부서'·'부서 근거' 칸을 채운다. 원본은 이 PC cache/docs, 뽑은 글은 cache/text — 다시 돌리면 안 받고 안 읽음."""
    import requests
    from concurrent.futures import ThreadPoolExecutor

    from nego.attachments import _extract_raw, _sniff_ext, download_bytes  # 공개 공고서의 부서 전화번호가 필요해 가리기 전 글을 씀

    docs, texts = cache / "docs", cache / "text"
    docs.mkdir(parents=True, exist_ok=True)
    texts.mkdir(parents=True, exist_ok=True)

    def one(r: dict) -> tuple[Path | None, str]:
        name = r["공고서 파일"]
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        txt = texts / f"{r['공고번호']}.txt"
        try:
            saved = next(docs.glob(r["공고번호"] + ".*"), None)
            if not saved:
                data = download_bytes(requests, r["공고서 받기"], timeout=60)
                saved = docs / f"{r['공고번호']}.{ext or _sniff_ext(data) or 'bin'}"
                saved.write_bytes(data)
            if not txt.exists():
                txt.write_text(_extract_raw(saved.read_bytes(), saved.suffix[1:], 0), encoding="utf-8", errors="replace")
            return saved, txt.read_text(encoding="utf-8")
        except Exception:  # 못 받은·못 읽은 공고서는 비워 두고 다음에 다시
            return None, ""

    todo = [r for r in rows if r["공고서 받기"]]
    print(f"공고서에서 발주 부서 찾기: {len(todo)}건")
    with ThreadPoolExecutor(workers) as pool:
        for i, (r, (saved, text)) in enumerate(zip(todo, pool.map(one, todo)), 1):
            r["_file"] = saved
            r["발주 부서"], r["부서 근거"] = find_dept(text)
            if i % 100 == 0:
                print(f"  {i}/{len(todo)}")


def ref_dept(ref: str) -> str:
    """공고 문서번호(참조번호) 안의 부서 — '도서관과-7030' → 도서관과. 회계과 같은 계약 부서면 빈 값."""
    for m in _DEPT_TOK.finditer(ref or ""):
        if not _bad(m.group()):
            return m.group()
    return ""


def resolve_depts(rows: list[dict], cache: Path) -> None:
    """발주 부서를 하나로 정함(12/16 사용자 — 빈칸·엉뚱한 값 없이). 순서:
    ① 원문 대조 결과(cache/dept_checked.json — 사람이 원문을 읽고 글자 그대로 대조를 통과한 값)
    ② 자동 추출 + 전화 국번이 기관과 같음 ③ 공고 문서번호의 부서 ④ 없음 + 이유."""
    path = cache / "dept_checked.json"
    checked: dict[str, dict] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    web = cache / "dept_web.json"  # 공고서가 없는 공고 — 나라장터 담당 번호를 기관 직원 안내에서 찾은 사업 부서(12/23 사용자), 출처 주소는 이 파일에만
    if web.exists():
        checked.update(json.loads(web.read_text(encoding="utf-8")))
    texts = cache / "text"
    for r in rows:
        no, c = r["공고번호"], checked.get(r["공고번호"])
        st = c["status"] if c else ""
        tel = f" (☎ {c['phone']})" if c and c.get("phone") else ""
        if st == "확인":
            r["발주 부서"], r["부서 근거"], r["부서 출처"] = c["dept"] + tel, c["quote"], "공고서 원문"
            continue
        if st == "누리집":
            r["발주 부서"], r["부서 근거"], r["부서 출처"] = c["dept"] + tel, c["quote"], "기관 누리집"
            continue
        if st in ("담당자만", "기관직접", "모호"):
            show = {"담당자만": "부서 표기 없음(담당자만)" + tel, "기관직접": "기관 자체 연락처" + tel}.get(st) or c["dept"] or "후보 여럿"
            r["발주 부서"], r["부서 근거"], r["부서 출처"] = show, c["quote"], "공고서 원문"
            continue
        if st == "문서번호":
            r["발주 부서"], r["부서 근거"], r["부서 출처"] = c["dept"], f"공고 문서번호: {r['_ref'].strip()}", "공고 문서번호"
            continue
        if not c and r.get("발주 부서") and verify_dept(r) == "전화":
            r["부서 출처"] = "공고서 원문"
            continue
        ref = ref_dept(r.get("_ref", ""))
        if ref:
            r["발주 부서"], r["부서 근거"], r["부서 출처"] = ref, f"공고 문서번호: {r['_ref'].strip()}", "공고 문서번호"
            continue
        has_doc = any(f.stat().st_size > 0 for f in texts.glob(f"{no}*.txt"))
        if st == "계약부서만":
            show, why = "없음 · 계약 부서만 적힘", c["quote"]
        elif c and c.get("why"):
            show, why = "없음", c["why"]
        elif not has_doc:
            show, why = "없음", "공고서 첨부 없음(나라장터 첨부 0건)"
        elif c:
            show, why = "없음", "공고서·첨부에 사업 부서 표기 없음(원문 확인함)"
        else:
            show, why = "확인 필요", "자동으로 못 정함, 공고서로 확인"
        r["발주 부서"], r["부서 근거"], r["부서 출처"] = show, why, ""


REGION_DIR = {"경기 · 다산 인근": "1_다산인근", "서울": "2_서울", "인천": "3_인천", "경기": "4_경기", "강원": "5_강원",
              "충북": "6_충북", "충남": "7_충남", "대전": "8_대전", "세종": "9_세종"}


def place_docs(rows: list[dict], folder: Path) -> None:
    """받은 공고서를 공유 폴더에 지역별 폴더 · '개찰일_공사명_공고번호' 이름으로 복사해 둠(12/16 사용자 — 이름이 제각각이라)."""
    import shutil

    keep: set[Path] = set()
    for r in rows:
        src = r.get("_file")
        if not src:
            continue
        title = re.sub(r'[\\/:*?"<>|\s]+', " ", r["공사·용역명"]).strip()[:60]
        dest = folder / REGION_DIR.get(r["지역"], "0_지역확인") / f"{r['개찰일']}_{title}_{r['공고번호']}{src.suffix}"
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        r["공고서"] = str(dest)
        keep.add(dest)
    if rows and not keep:  # 공고서를 안 받은 실행(--no-dept)이면 지우지 않음
        return
    for f in list(folder.rglob("*")) if folder.exists() else []:  # 이 프로그램이 만든 폴더 — 지역·이름이 바뀐 예전 사본
        if f.is_file() and f not in keep:
            f.unlink()


def won(value) -> int | None:
    try:
        return int(float(str(value).replace(",", "")))
    except (TypeError, ValueError):
        return None


def build_rows(opened: dict[str, dict], notices: dict[str, dict], work: str) -> tuple[list[dict], dict]:
    rows, skipped = [], {"유찰·1순위 없음": 0, "주공종이 건축 아님": 0, "지역 밖": 0}
    for no, o in opened.items():
        if not is_building(o["bidNtceNm"], work):  # 받아 둔 cache는 예전 규칙으로 거른 것일 수 있음
            continue
        if o.get("progrsDivCdNm") != "개찰완료" or not o.get("opengCorpInfo"):
            skipped["유찰·1순위 없음"] += 1
            continue
        n = notices.get(no, {})
        main = n.get("mainCnsttyNm", "")
        if work == "공사" and main and "건축" not in main:
            skipped["주공종이 건축 아님"] += 1
            continue
        region, near = region_of(n.get("cnstrtsiteRgnNm", ""), o.get("dminsttNm", ""), o.get("ntceInsttNm", ""),
                                 o["bidNtceNm"])  # 설계 용역은 현장 칸이 없어 제목 지명까지
        if region == "그 밖":
            skipped["지역 밖"] += 1
            continue
        corp = o["opengCorpInfo"].split("^")
        doc_name, doc_url = notice_doc(n)
        procure = "조달청" in o.get("ntceInsttNm", "")
        rows.append({
            "순위": 0 if near else 1 if region in ("서울", "인천", "경기") else 2 if region == "강원" else 3 if region else 9,
            "지역": ("경기 · 다산 인근" if near else region) or "확인 필요",
            "개찰일": o.get("opengDt", "")[:10],
            "건물 용도": use_of(o["bidNtceNm"], o.get("dminsttNm", "")) or "",
            "공사·용역명": o["bidNtceNm"].strip(),
            "발주기관(수요기관)": o.get("dminsttNm", ""),
            "공고기관": o.get("ntceInsttNm", ""),
            "공사현장": n.get("cnstrtsiteRgnNm", ""),
            "담당자": n.get("ntceInsttOfclNm", ""),
            "연락처": n.get("ntceInsttOfclTelNo", ""),
            "이메일": n.get("ntceInsttOfclEmailAdrs", ""),
            "1순위 업체": corp[0],
            "1순위 금액(원)": won(corp[3]) if len(corp) > 3 else None,
            "참가 수": won(o.get("prtcptCnum")),
            "추정가격(원)": won(n.get("presmptPrce")),
            "공고번호": f"{no}-{o.get('bidNtceOrd', '')}",
            "공고 보기": n.get("bidNtceDtlUrl") or f"https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo={no}&bidPbancOrd={o.get('bidNtceOrd') or '000'}",
            "공고서 파일": doc_name,
            "공고서 받기": doc_url,
            "공고서": doc_url,  # 받아 정리하면 공유 폴더 파일로 바뀜
            "발주 부서": "",
            "부서 근거": "",
            "부서 출처": "",
            "_ref": n.get("refNo", ""),
            "연락 결과": "",
            "비고": "; ".join(x for x in [
                "공고 정보 못 찾음: 담당자 비어 있음" if not n else "",
                "조달청 대행: 담당자는 조달청, 발주 부서는 공고서에서" if procure else "",
            ] if x),
        })
    seen: dict[tuple, dict] = {}  # 재공고로 같은 건물이 다른 공고번호로 또 나오면 나중 것 하나만
    for r in sorted(rows, key=lambda r: r["개찰일"]):
        seen[(sq(r["공사·용역명"]), r["발주기관(수요기관)"])] = r
    skipped["재공고 겹침"] = len(rows) - len(seen)
    rows = list(seen.values())
    rows.sort(key=lambda r: (r["순위"], r["지역"], r["개찰일"]))
    return rows, skipped


# 엑셀 칸 (제목, 줄 안 이름, 너비, 모양) — 앞은 전화 영업에 쓰는 칸, 뒤 '참고' 칸은 접어 둠(맨 위 + 를 누르면 보임)
COLUMNS = [
    ("지역", "지역", 13, ""), ("시·군", "시·군", 9, ""), ("건물 용도", "건물 용도", 11, ""), ("공사·용역명", "공사·용역명", 44, "wrap"),
    ("발주기관", "발주기관(수요기관)", 20, "wrap"), ("발주 부서", "_부서", 20, "wrap"), ("부서 전화", "_부서 전화", 14, ""),
    ("계약 담당자", "담당자", 10, ""), ("계약 담당 전화", "연락처", 14, ""), ("추정가격(원)", "추정가격(원)", 14, "money"),
    ("개찰일", "개찰일", 11, ""), ("1순위 업체", "1순위 업체", 18, "wrap"), ("공고 보기", "공고 보기", 9, "link"),
    ("공고서", "공고서", 9, "link"), ("연락 결과", "연락 결과", 24, "wrap"), ("참고 사항", "비고", 26, "wrap"),
]
MORE = [  # 참고 칸
    ("부서 근거(공고서 문장)", "부서 근거", 50, "wrap"), ("부서 출처", "부서 출처", 12, ""), ("담당 이메일", "이메일", 24, ""),
    ("1순위 금액(원)", "1순위 금액(원)", 14, "money"), ("참가 업체 수", "참가 수", 9, ""), ("공사현장", "공사현장", 16, ""),
    ("공고기관", "공고기관", 20, "wrap"), ("공고번호", "공고번호", 18, ""),
]


def split_tel(dept: str) -> tuple[str, str]:
    """'건축디자인과 (☎ 043-539-0000)' → ('건축디자인과', '043-539-0000'). 끝에 전화가 없으면 그대로."""
    m = re.fullmatch(r"(.*?)\s*\(☎\s*(.+)\)", dept or "")
    if not m or "☎" in m[1] + m[2]:  # '후보: A(☎…) / B(☎…)'는 그대로
        return dept or "", ""
    return m[1], re.sub(r"^\(?(0\d{1,2})\)\s*", r"\1-", m[2].strip())  # '(02)860-2585'·'042)585-2778' → 02-860-2585


WEB_KEYS = ["지역", "시·군", "건물 용도", "공사·용역명", "발주기관", "발주 부서", "부서 전화", "계약 담당자", "계약 담당 전화",
            "추정가격(원)", "개찰일", "1순위 업체", "참고 사항", "공고번호"]


def write_web(xlsx: Path, dest: Path, period: str = "") -> int:
    """웹앱 '건축 발주처' 탭용 사본(12/23) — 엑셀 시트 줄을 그대로 옮김(공고서 파일 경로·부서 근거는 뺌). 옮긴 줄 수."""
    from openpyxl import load_workbook
    wb = load_workbook(xlsx, read_only=True)
    rows = []
    for ws in wb.worksheets[1:]:  # 첫 시트는 읽어보기
        it = ws.iter_rows(values_only=True)
        head = next(it, ())
        rows += [{"구분": ws.title, **{k: v for k, v in zip(head, r) if k in WEB_KEYS and v not in (None, "")}} for r in it]
    wb.close()
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps({"made": xlsx.name, "period": period, "rows": rows}, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(dest)  # 웹앱이 반쯤 쓴 파일을 읽지 않게
    return len(rows)


def read_notes(folder: Path) -> list[tuple[str, tuple, str]]:
    """가장 최근 목록 엑셀에서 '연락 결과'(영업팀이 적는 칸, 12/28)가 적힌 줄 — (공고번호, (공사명, 발주기관), 글)."""
    from openpyxl import load_workbook
    files = sorted(folder.glob("건축_발주처_목록_*.xlsx"), key=lambda f: f.stat().st_mtime)  # '_2' 이름이 섞여도 마지막에 쓴 것
    if not files:
        return []
    wb = load_workbook(files[-1], read_only=True)
    notes = []
    for ws in wb.worksheets[1:]:
        it = ws.iter_rows(values_only=True)
        head = list(next(it, ()))
        if not {"연락 결과", "공고번호", "공사·용역명", "발주기관"} <= set(head):
            continue
        for r in it:
            d = dict(zip(head, r))
            if d["연락 결과"] not in (None, ""):
                notes.append((d["공고번호"], (sq(str(d["공사·용역명"] or "")), d["발주기관"]), d["연락 결과"]))
    wb.close()
    return notes


def carry_notes(sheets: dict[str, list[dict]], notes: list[tuple[str, tuple, str]]) -> list[str]:
    """예전 '연락 결과'를 새 줄에 옮김 — 공고번호로, 재공고로 번호가 바뀌었으면 공사명·발주기관으로. 못 옮긴 공고번호."""
    rows = [r for rs in sheets.values() for r in rs]
    by_no = {r["공고번호"]: r for r in rows}
    by_key = {(sq(r["공사·용역명"]), r["발주기관(수요기관)"]): r for r in rows}
    left = []
    for no, key, text in notes:
        r = by_no.get(no) or by_key.get(key)
        if r is None:
            left.append(no)
        else:
            r["연락 결과"] = text
    return left


def no_tel_reason(r: dict, dept: str) -> str:
    """부서 전화가 없는 줄의 사유 — 빈칸 대신 짧은 말(12/23 사용자)."""
    if dept.startswith(("후보", "사업부서")):
        return "후보 여럿(부서 칸에 번호)" if "☎" in dept else "후보 여럿"
    if dept.startswith("없음"):
        return "공고서 없음" if "첨부 0건" in r.get("부서 근거", "") else "사업 부서 없음"
    return "공고서에 번호 없음"


def write_xlsx(path: Path, sheets: dict[str, list[dict]], note: list[tuple[str, str]]) -> Path:
    """엑셀을 씀. 같은 이름 파일이 열려 있어 못 쓰면 '_2' ~ '_9'를 붙인 이름으로(12/28). 실제로 쓴 경로."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE  # 공고서 글에 섞인 제어 문자

    face = "맑은 고딕"
    line = Side(style="thin", color="D0D5D2")
    box = Border(left=line, right=line, top=line, bottom=line)
    wb = Workbook()
    ws = wb.active
    ws.title = "읽어보기"
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 18, 110
    for i, (label, text) in enumerate(note, 1):
        ws.append([label, text])
        a, b = ws.cell(i, 1), ws.cell(i, 2)
        a.font = Font(name=face, size=14 if i == 1 else 10, bold=True, color="1D6B4F" if i == 1 else "333333")
        b.font = Font(name=face, size=10)
        a.alignment = Alignment(vertical="top")
        b.alignment = Alignment(vertical="top", wrap_text=True)
    ws.page_setup.orientation, ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = "landscape", 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    cols = COLUMNS + MORE
    head_fill, more_fill = PatternFill("solid", fgColor="1D6B4F"), PatternFill("solid", fgColor="8A958F")
    near_fill = PatternFill("solid", fgColor="D3ECDB")
    body, grey = Font(name=face, size=10), Font(name=face, size=10, color="8A8A8A")
    link = Font(name=face, size=10, color="0563C1", underline="single")
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        ws.sheet_properties.tabColor = "8A958F" if "(학교)" in title or "지역확인" in title else "1D6B4F"
        ws.append([c[0] for c in cols])
        for i, c in enumerate(ws[1]):
            c.font = Font(name=face, size=10, bold=True, color="FFFFFF")
            c.fill = head_fill if i < len(COLUMNS) else more_fill
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            c.border = box
        ws.row_dimensions[1].height = 30
        for r in rows:
            dept, tel = split_tel(r.get("발주 부서", ""))
            r = {**r, "_부서": dept, "_부서 전화": tel or no_tel_reason(r, dept)}
            ws.append([ILLEGAL_CHARACTERS_RE.sub(" ", v) if isinstance(v, str) else v for v in (r.get(c[1]) for c in cols)])
            row = ws.max_row
            for (_, key, _, kind), cell in zip(cols, ws[row]):
                cell.font, cell.border = body, box
                cell.alignment = Alignment(vertical="center", wrap_text=kind == "wrap")
                if kind == "money":
                    cell.number_format = "#,##0"
                elif kind == "link" and cell.value:
                    cell.hyperlink, cell.value, cell.font = cell.value, "열기", link
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                elif (key == "_부서" and str(cell.value).startswith(("없음", "부서 표기 없음", "기관 자체"))) or \
                        (key == "_부서 전화" and cell.value and not str(cell.value)[0].isdigit()):  # 번호 대신 사유
                    cell.font = grey
                if r["순위"] == 0:
                    cell.fill = near_fill
        for i, (_, _, width, _) in enumerate(cols, 1):
            ws.column_dimensions[get_column_letter(i)].width = width
        ws.column_dimensions.group(get_column_letter(len(COLUMNS) + 1), get_column_letter(len(cols)), hidden=True)
        ws.freeze_panes = "D2"
        ws.auto_filter.ref = ws.dimensions
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.print_title_rows = "1:1"
    for name in [path.name] + [f"{path.stem}_{i}{path.suffix}" for i in range(2, 10)]:
        try:
            wb.save(path.with_name(name))
            return path.with_name(name)
        except PermissionError:  # 영업팀이 엑셀로 열어 둠
            print(f"  {name} 이 열려 있어 다른 이름으로 저장")
    raise PermissionError(f"{path.name}과 _2 ~ _9 이름이 모두 열려 있어 저장하지 못함")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="건축공사·건축설계 낙찰 건 발주처 목록(가구 배치 컨설팅 영업용)")
    parser.add_argument("--from", dest="begin", default="2026-01-01", help="개찰 시작일 YYYY-MM-DD(기본 2026-01-01)")
    parser.add_argument("--to", dest="end", default="", help="개찰 끝일(기본 오늘)")
    parser.add_argument("--notice-days", type=int, default=75, help="공고는 개찰 시작일보다 이만큼 앞부터 받음(기본 75일)")
    parser.add_argument("--dir", default=str(ROOT / "output" / "가구컨설팅"), help="결과 폴더")
    parser.add_argument("--works", default="공사,용역", help="공사·용역 중 받을 것(쉼표로) — 나눠 동시에 받을 때")
    parser.add_argument("--no-dept", action="store_true", help="공고서를 받아 발주 부서를 찾는 단계 건너뜀")
    parser.add_argument("--share", default=r"\\jiilserver\009 가구배치컨설팅",
                        help="목록(01_낙찰리스트)·공고서(02_공고서원문)를 둘 폴더 — 할 일 페이지의 공유 폴더 구조. 빈 값이면 --dir에")
    parser.add_argument("--web", default=r"\\jiilserver\jiil-webapp\Negotiate-Contract-Logic-First-try\data\building_leads.json",
                        help="웹앱 '건축 발주처' 탭이 읽는 사본(NAS 웹앱 data 폴더). 빈 값이면 안 씀")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    key = service_key()
    if not key:
        print("나라장터 인증키가 없습니다. NARA_SERVICE_KEY 환경변수나 레포 루트 .env를 확인하세요.", file=sys.stderr)
        return 1
    begin = datetime.strptime(args.begin, "%Y-%m-%d").date()
    end = datetime.strptime(args.end, "%Y-%m-%d").date() if args.end else date.today()
    out_dir = Path(args.dir)
    cache = out_dir / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    share = Path(args.share) if args.share else out_dir
    client = DataGoKrClient(ApiConfig(service_key=key, timeout_sec=60.0, max_retries=3))
    client.config.num_of_rows = 999
    scsbid = os.environ.get("SCSBID_BASE_URL", "").strip() or F.SCSBID_BASE_URL

    sheets, note, stopped = {}, [], False
    for work, sheet in WORKS.items():
        if work not in args.works:
            continue
        print(f"[{sheet}] 개찰결과 {begin} ~ {end}")
        opened, stop1 = fetch_windows(client, scsbid, F.SCSBID_OPERATIONS[f"개찰결과/{work}"], begin, end, work, "개찰",
                                      cache, KEEP_OPEN, print)
        print(f"[{sheet}] 입찰공고 {begin - timedelta(days=args.notice_days)} ~ {end}")
        notices, stop2 = fetch_windows(client, F.BID_NOTICE_BASE_URL, F.BID_NOTICE_OPERATIONS[work],
                                       begin - timedelta(days=args.notice_days), end, work, "공고", cache,
                                       KEEP_NOTICE, print)
        stopped |= stop1 or stop2
        rows, skipped = build_rows(latest(opened), latest(notices), work)
        if not args.no_dept:
            fill_depts(rows, cache)
            resolve_depts(rows, cache)
            fill_phones(rows, cache)
        skipped["지역 밖"] += fix_regions(rows, cache) + fix_places(rows, cache)
        for r in rows:
            r["시·군"] = sigungu_of(r, cache)
            if r["지역"] == "경기" and r["시·군"] in NEAR_SGG:  # 기관 이름으론 몰랐는데 공고서 장소가 다산 인근(용문고 → 양평 등)
                r["지역"], r["순위"] = "경기 · 다산 인근", 0
        rows.sort(key=lambda r: (r["순위"], r["지역"], r["개찰일"]))  # 지역이 바뀐 줄을 제자리로
        school = [r for r in rows if r["건물 용도"] == "학교·교육" and r["순위"] < 9]
        unknown = [r for r in rows if r["순위"] == 9]
        sheets[sheet] = [r for r in rows if r not in school and r not in unknown]
        sheets[f"{sheet}(학교)"] = school
        if unknown:
            sheets[f"{sheet}_지역확인"] = unknown
        for name in (sheet, f"{sheet}(학교)", f"{sheet}_지역확인"):  # 학교·지역확인 공고서도 정리해 둠
            place_docs(sheets.get(name, []), share / "02_공고서원문" / name)
        note.append((f"{sheet} 건수", f"{len(sheets[sheet])}건 · 학교 {len(school)}건 · 지역 확인 필요 {len(unknown)}건 · 뺀 것: "
                     + ", ".join(f"{k} {v}건" for k, v in skipped.items())))
        print(*note[-1])

    (share / "01_낙찰리스트").mkdir(parents=True, exist_ok=True)
    out = share / "01_낙찰리스트" / f"건축_발주처_목록_{date.today():%Y%m%d}.xlsx"
    notes = read_notes(share / "01_낙찰리스트")  # 같은 날 다시 만들어도 덮어쓰기 전에 읽음
    left = carry_notes(sheets, notes)
    if notes:
        print(f"연락 결과 {len(notes) - len(left)}줄 옮김" + (f" · 새 목록에 없는 공고 {len(left)}줄: {', '.join(left)}" if left else ""))
    note = [("건축 발주처 목록", f"관공서 건축공사·건축설계 낙찰 건 · 가구 배치 컨설팅 전화 영업용 · 개찰 {begin} ~ {end} · 만든 날 {date.today()}"),
            ("보는 순서", "① 건축공사 시트 → ② 초록 줄(다산 인근)부터 → ③ 발주 부서·부서 전화로 연락 → ④ '연락 결과' 칸에 기록"),
            ("지역", "서울·인천·경기·강원·충북·충남·대전·세종. 다산 인근(남양주·구리·하남·의정부·양주·포천·가평·양평·광주·동두천·연천)은 초록 줄, 맨 위."),
            ("건물", "도서관·행정복지센터·보건소·복지관·문화·체육·전시·치안·업무시설의 신축·증축·개축·건립·리모델링·이전. 학교·교육청은 (학교) 시트."),
            ("뺀 것", "전기·통신·소방·설비·조경 분리발주, 토목, 철거, 감리, 경로당·마을회관, 유찰, 같은 건물 재공고(최신 1건만)."),
            ("줄 순서", "지역(다산 인근 → 서울·인천·경기 → 강원 → 충청) → 개찰일(오래된 것 먼저: 공사가 더 진행된 곳)."),
            ("발주 부서", "공고서에 적힌 사업 부서(설계서 열람·공사 문의 부서). 공고서 원문과 글자 그대로 대조함. 없으면 공고 문서번호의 부서."),
            ("발주 부서 표시", "'부서 표기 없음(담당자만)' = 사람 이름·전화만 적힘 · '기관 자체 연락처' = 학교·시설 대표번호만 · "
                             "'후보: A / B' = 사업 부서가 둘 적힘 · '없음' = 공고서에 사업 부서가 없음(이유는 참고 칸 '부서 근거')."),
            ("계약 담당자", "공고에 적힌 계약 담당(회계과 등). 조달청 대행 건은 조달청 직원."),
            ("1순위 업체", "개찰 1순위 업체. 적격심사 뒤 최종 낙찰자와 다를 수 있음."),
            ("참고 칸", "맨 위 오른쪽 [+]를 누르면 부서 근거(공고서 문장)·부서 출처·이메일·1순위 금액·참가 업체 수·공고번호가 보임."),
            ("", "")] + note
    if stopped:
        note.append(("주의", "나라장터 하루 호출 한도에 걸려 일부 기간을 못 받았습니다. 내일 같은 명령을 다시 실행하세요."))
    out = write_xlsx(out, sheets, note)
    print(f"\n→ {out}")
    if args.web:
        print(f"→ 웹앱 사본 {write_web(out, Path(args.web), f'{begin} ~ {end}')}줄: {args.web}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
