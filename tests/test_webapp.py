"""사내 웹앱(webapp/) 테스트 — 수집은 픽스처로 대신하고, API·상태 저장·직렬화를 확인한다.

jiil-past-contracts(비공개)가 옆에 없으면 싱크로율 실계산 테스트만 건너뛴다.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nego import qualify  # noqa: E402
from nego.config import load_config  # noqa: E402
from nego.models import notice_from_raw  # noqa: E402
from nego.pipeline import RunStats, build_candidates  # noqa: E402
from tests import fixtures  # noqa: E402
from webapp.collect import Collector, serialize  # noqa: E402
from webapp.server import App, make_handler  # noqa: E402
from webapp.store import Store  # noqa: E402
from webapp.sync import PastIndex, default_jiil_repo, level  # noqa: E402

NOW = datetime(2026, 9, 14, 9, 0)


class FakePast:
    """과거 실적 없이도 돌도록 점수를 고정으로 돌려주는 대역."""

    error = None
    projects = [{"year": 2025, "title": "○○과학관 전시", "overview": "전시물 제작", "exhibition": "", "tags": {}}]

    def score(self, title, text="", top=5):
        return {"score": 0.7, "level": level(0.7), "basis": "과업 원문" if text else "공고명만",
                "tags": {}, "top": [{"index": 0, "year": 2025, "title": "○○과학관 전시", "score": 0.7, "shared": []}]}

    def public_list(self):
        return self.projects


RUN_PERIODS = []


def fixture_run(config, days, attachments, cats, prespec=False, period=None):
    RUN_PERIODS.append(period)
    config.screen.keywords = ["전시관", "박물관", "과학관", "체험관", "전시디자인", "전시물"]
    stats = RunStats()
    notices = [notice_from_raw(raw, "용역") for raw in fixtures.service_notices()]
    groups = qualify.group_license_rows(fixtures.license_rows())
    return build_candidates(notices, config, groups, {}, NOW, stats, cats), stats


def config_with_key():
    config = load_config()
    config.api.service_key = "TESTKEY-0123456789"
    return config


class TestFormatInSync(unittest.TestCase):
    def test_page_warns_on_old_result_format(self):
        """화면(팀원 화면 이식본)이 서버가 알려 주는 RESULT_FORMAT과 결과의 format을 비교해 "다시 불러오기"를 띄운다."""
        html = (Path(__file__).resolve().parent.parent / "webapp" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("data.format !== data.resultFormat", html)
        self.assertIn("checkPageVersion(data.static_version)", html)


class TestJointEmptyParenScreen(unittest.TestCase):
    def test_old_results_show_no_info(self):
        """11/23: 고치기 전에 저장된 수집 결과의 '()공동수급불허'도 화면이 '정보 없음'으로(실제 공고 탭 칩·자격 배지, 새 화면 /v2/)."""
        root = Path(__file__).resolve().parent.parent / "webapp" / "static"
        html = (root / "index.html").read_text(encoding="utf-8")
        self.assertIn("function jointLabel(n)", html)
        self.assertIn(r"/^\(\s*\)/.test(label)", html)
        self.assertIn("label: jointLabel(n)", html)
        self.assertIn("/불허/.test(jointLabel(n))", html)
        v2 = (root / "v2" / "index.html").read_text(encoding="utf-8")
        self.assertIn(r'jl === "정보 없음" || /^\(\s*\)/.test(jl)', v2)


class TestProductViewCatTabs(unittest.TestCase):
    def test_product_view_keeps_category_tab(self):
        """11/23 사용자 요청: '따로 보기 · 세부품명으로만 걸린 공고'에서도 협상·입찰·수의계약·사전규격 탭이 걸리게 — 보기 켬/끔(prodView)은 탭 값과 따로."""
        html = (Path(__file__).resolve().parent.parent / "webapp" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("let prodView = false;", html)
        self.assertIn("const shown = (prodView ? productIn : items).filter((n) => listFilterPass(n) && catPass(n));", html)
        self.assertIn("outsideShown().filter((n) => listFilterPass(n) && catPass(n))", html)
        self.assertNotIn('filters.cat === "product"', html)


class TestLogDecidedOnly(unittest.TestCase):
    def test_log_tab_lists_decided_only(self):
        """11/23 사용자 요청: 판단 기록 탭엔 담당자가 판단한 공고(참가·보류·불참)만 — 미판단·놓침·사전규격(참고)이 날마다 쌓였음."""
        html = (Path(__file__).resolve().parent.parent / "webapp" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn(".filter((e) => DECISIONS.includes(e.st))", html)
        sel = html[html.index('<select id="logStatus"'):html.index("</select>", html.index('<select id="logStatus"'))]
        self.assertNotIn("미판단", sel)
        self.assertNotIn("놓침", sel)


class TestSyncLevel(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(level(None), "판정 불가")
        self.assertEqual(level(0.8), "높음")
        self.assertEqual(level(0.6), "경계선")
        self.assertEqual(level(0.5), "낮음")  # 2026-10-27 경계선 0.45 → 0.55
        self.assertEqual(level(0.1), "낮음")

    def test_missing_repo_degrades(self):
        past = PastIndex.load(Path(tempfile.mkdtemp()))
        self.assertFalse(past.available)
        self.assertIn("JIIL_REPO", past.error)
        self.assertEqual(past.score("박물관 전시")["level"], "판정 불가")

    @unittest.skipUnless((default_jiil_repo() / "docs/summaries/past_task_profiles.json").exists(), "jiil 레포 없음")
    def test_real_profiles_rank_similar_project(self):
        past = PastIndex.load()
        museum = past.score("어린이박물관 전시 설계 및 제작설치", "어린이박물관 체험 전시물\n어린이박물관 모형 제작\n전시 그래픽")
        lighting = past.score("공원 야간경관 조명 설치", "경관조명 기구 설치\n연출제어시스템")
        self.assertGreater(museum["score"], 0)
        self.assertTrue(museum["top"])
        self.assertEqual(museum["basis"], "과업 원문")
        self.assertNotEqual(museum["top"][0]["title"], lighting["top"][0]["title"])


class TestSerialize(unittest.TestCase):
    def test_candidate_card_has_qualification_and_sync(self):
        candidates, stats = fixture_run(load_config(), 7, False, {"협상"})
        cards = {c["notice_no"]: c for c in (serialize(x, FakePast()) for x in candidates)}
        flagged = cards["R26TEST00009"]
        self.assertTrue(flagged["qualification"]["checked"])
        self.assertFalse(flagged["qualification"]["passes"])
        self.assertTrue(flagged["qualification"]["missing"])
        q = flagged["qualification"]
        self.assertEqual([p["key"] for p in q["parts"]], ["industry", "product"])
        self.assertEqual(q["parts"][0]["status"], "미달")
        self.assertEqual(len(q["parts"][0]["missing"]), 2)
        # 기계설비공사업 행은 전기공사업을 대신 인정 — 허용업종도 함께 보여준다(2026-10-14)
        self.assertIn("기계설비공사업(0009) 또는 전기공사업(0007)", q["missing"])
        self.assertIn("g2b.go.kr", flagged["detail_url"])
        self.assertEqual(flagged["category"], "협상")
        self.assertEqual(flagged["key"], "R26TEST00009-000")
        self.assertEqual(flagged["sync"]["basis"], "공고명만")
        self.assertEqual((flagged["sync"]["docs_from"], flagged["sync"]["docs"]), (None, []))
        json.dumps(flagged, ensure_ascii=False)  # 화면으로 보낼 수 있어야 한다
        rejected = [serialize(x, FakePast()) for x in stats.rejected]
        self.assertTrue(all(r["excluded_reason"] for r in rejected))


class TestSyncDocs(unittest.TestCase):
    """2026-10-19 — 싱크로율 팝업 "근거 문서": 과업 문서면 그 파일명(연결 사전규격 첨부 포함), 없으면 공고문만."""

    def test_task_docs_and_fallback(self):
        from webapp.collect import sync_docs

        task = "\n\n=== 연결 사전규격(R26BD00000001) 첨부 1 ===\n제안요청서 본문"
        att = "\n\n=== 입찰공고서.pdf ===\n공고 본문" + task
        self.assertEqual(sync_docs(task, att), {"docs_from": "과업 문서", "docs": ["연결 사전규격(R26BD00000001) 첨부 1"]})
        self.assertEqual(sync_docs("", "\n\n=== 입찰공고서.pdf ===\n공고 본문"),
                         {"docs_from": "첨부 전체", "docs": ["입찰공고서.pdf"]})


class TestQualificationView(unittest.TestCase):
    """2026-09-29 사용자 지적 3건을 그대로 재현한다."""

    def test_attachment_or_inside_api_requirement_is_shown_once(self):
        """2026-10-13 제보 R26BK01755562: API "1478 또는 4119 또는 4125"(1478은 4119·4125·국유림영림단도 대신 인정)와
        첨부 "1478 또는 4119 또는 4125"가 따로 나와 "자격요건 2건"으로 보였다 — 같은 요건이라 한 번만."""
        from nego import qualify
        from webapp import qualview
        rows = [
            {"bidNtceNo": "F", "lmtGrpNo": "1", "lmtSno": "1", "lcnsLmtNm": "산림사업법인(자연휴양림등 조성)/1478",
             "permsnIndstrytyList": "[산림조합(지역조합)/4119][산림조합중앙회/4125][국유림영림단]"},
            {"bidNtceNo": "F", "lmtGrpNo": "2", "lmtSno": "1", "lcnsLmtNm": "산림조합(지역조합)/4119"},
            {"bidNtceNo": "F", "lmtGrpNo": "3", "lmtSno": "1", "lcnsLmtNm": "산림조합중앙회/4125"},
        ]
        api = qualify.evaluate(qualify.group_license_rows(rows)["F"], [], {"4990"})
        text = ("가. 산림사업법인(자연휴양림등 조성)[업종코드:1478] 또는 산림조합(지역조합)[업종코드:4119] "
                "또는 산림조합중앙회[업종코드:4125]를 등록한 업체")
        att = qualify.evaluate_attachment_text([text], held_codes={"4990"})
        self.assertEqual(len(att.missing_groups), 1)
        parts = qualview.build(qualify.merge_results(api, att), ({"4990"}, set()), {"industry": True})
        self.assertEqual(len(parts[0]["missing"]), 1, qualview.flat_missing(parts))
        self.assertEqual(len(parts[0]["missing"][0]["items"]), 4, "API 쪽(국유림영림단 포함)을 남긴다")

        # 첨부 요건에 API에 없는 코드가 있으면 다른 요건이라 그대로 둔다
        other = qualify.evaluate_attachment_text(["가. 산림사업법인[업종코드:1478] 또는 실내건축공사업[업종코드:0006]"],
                                                 held_codes=set())
        parts = qualview.build(qualify.merge_results(api, other), (set(), set()), {"industry": True})
        self.assertEqual(len(parts[0]["missing"]), 2)

    def test_api_combos_with_attachment_products(self):
        """2026-10-14 제보: 같은 요건이 나라장터 조합과 첨부 "또는"·"보유 확인"으로 여러 번 나왔고 첨부 세부품명이 묻혔다."""
        from nego import qualify
        from webapp import qualview
        def row(g, s, n, a=""):
            return {"bidNtceNo": "L", "lmtGrpNo": g, "lmtSno": s, "lcnsLmtNm": n, "permsnIndstrytyList": a}
        rows = [row("1", "1", "산업디자인전문회사(멀티미디어디자인분야)/4443"),
                row("1", "2", "비디오물제작업/3244", "[음반·음악영상물제작업/3243]"),
                row("1", "3", "소프트웨어사업자(디지털콘텐츠개발서비스사업)/1469"), row("1", "4", "정보통신공사업/0036"),
                row("2", "1", "산업디자인전문회사(종합디자인분야)/4444"), row("2", "2", "음반·음악영상물제작업/3243"),
                row("2", "3", "소프트웨어사업자(디지털콘텐츠개발서비스사업)/1469"), row("2", "4", "정보통신공사업/0036")]
        held = {"4443", "4444", "3243", "3244", "1469", "0036", "3911160501", "4511161601"}
        api = qualify.evaluate(qualify.group_license_rows(rows)["L"], [], held)
        items = ["1) 나라장터에 세부품명번호 10자리(4511161601 비디오프로젝터, 3911160501 LED경관조명기구, 3912110702 조명용제어장치) "
                 "제조 또는 공급으로 입찰참가 등록한 업체",
                 "2) 직접생산확인증명서[3911160501, LED경관조명기구], [3912110702, 조명용제어장치]를 소지한 업체",
                 "3) 산업디자인전문회사[(멀티미디어디자인 분야(업종코드 4443)]] 또는 산업디자인전문회사[(종합디자인분야(업종코드 4444)]]로 신고를 필한 업체",
                 "4) 소프트웨어사업자(디지털콘텐츠개발서비스사업)[업종코드 1469] 등록업체",
                 "5) 비디오물 제작업(업종코드 3244) 또는 음반·음악영상물 제작업(업종코드 3243) 등록업체",
                 "6) 정보통신공사업(업종코드 0036)으로 입찰 참가 자격을 등록한 자"]
        att = qualify.evaluate_attachment_text(items, held)
        industry, product = qualview.build(qualify.merge_results(api, att), (held, set()), {"industry": True, "product": True})
        # 나라장터 조합(4443+3244/3243 · 4444+3243)과 필수 1469·0036 — 첨부의 같은 요건("4443 또는 4444" 등)은 중복이라 안 보임
        combos = [r for r in industry["satisfied"] if r.get("combos")]
        self.assertEqual(len(combos), 1)
        self.assertEqual([[row["label"] for row in c["rows"]] for c in combos[0]["combos"]],
                         [["산업디자인전문회사(멀티미디어디자인분야)(4443)", "비디오물제작업(3244) 또는 음반·음악영상물제작업(3243)"],
                          ["산업디자인전문회사(종합디자인분야)(4444)", "음반·음악영상물제작업(3243)"]])
        self.assertEqual(sorted(r["items"][0]["code"] for r in industry["satisfied"] if not r.get("combos")), ["0036", "1469"])
        # 첨부에만 있는 세부품명(직접생산·등록 품목)은 세부품명번호 부문에
        self.assertEqual(product["status"], "미달")
        self.assertEqual([[i["code"] for i in r["items"]] for r in product["missing"]], [["3912110702"]])

    def test_group_absorbed_by_common_license_still_shows_both_combos(self):
        """2026-10-14 제보: "[1253과 6728] 업종 또는 [1253] 업종" — 팝업엔 1253만 나왔다(제외 사유엔 둘 다). 원문 조합 그대로."""
        from nego import qualify
        from webapp import qualview
        rows = [{"bidNtceNo": "W", "lmtGrpNo": "1", "lmtSno": "1", "lcnsLmtNm": "건설폐기물중간처리업/1253"},
                {"bidNtceNo": "W", "lmtGrpNo": "1", "lmtSno": "2", "lcnsLmtNm": "건설폐기물수집·운반업/6728"},
                {"bidNtceNo": "W", "lmtGrpNo": "2", "lmtSno": "1", "lcnsLmtNm": "건설폐기물중간처리업/1253"}]
        groups = qualify.group_license_rows(rows)["W"]
        part = qualview.build(qualify.evaluate(groups, [], set()), (set(), set()), {"industry": True})[0]
        combos = part["missing"][0]["combos"]
        self.assertEqual([[r["label"] for r in c["rows"]] for c in combos],
                         [["건설폐기물중간처리업(1253)", "건설폐기물수집·운반업(6728)"], ["건설폐기물중간처리업(1253)"]])
        self.assertTrue(qualify.evaluate(groups, [], {"1253"}).passes and not qualify.evaluate(groups, [], {"1253"}).missing_groups)

    def test_need_counts_minimum_licenses_to_acquire(self):
        """'최소 N개 부족' — 반드시 1 + 택1 1 = 2, 조합 요건은 가장 덜 모자란 조합의 미보유 수."""
        from nego import qualify
        from webapp import qualview
        waste = [{"bidNtceNo": "W", "lmtGrpNo": str(g), "lmtSno": str(n), "lcnsLmtNm": name}
                 for g, pair in enumerate([("A/1227", "B/6786"), ("A/1227", "C/1143")], 1) for n, name in enumerate(pair, 1)]
        q = qualify.evaluate(qualify.group_license_rows(waste)["W"], [])
        self.assertEqual(qualview.build(q, (set(), set()), {"industry": True})[0]["need"], 2)
        combo = [{"bidNtceNo": "C", "lmtGrpNo": str(g), "lmtSno": str(n), "lcnsLmtNm": name}
                 for g, pair in enumerate([("A/0001", "B/0002"), ("C/0003", "D/0004")], 1) for n, name in enumerate(pair, 1)]
        q = qualify.evaluate(qualify.group_license_rows(combo)["C"], [], {"0003"})
        self.assertEqual(qualview.build(q, ({"0003"}, set()), {"industry": True})[0]["need"], 1, "C 보유 → D 하나만 더")

    def test_substitute_shown_with_or_without_notice_text(self):
        """허용업종은 공고문(첨부)을 읽었는지와 관계없이 늘 보여준다(2026-10-14 — 공고마다 보였다 안 보였다 했음)."""
        from nego import qualify
        from webapp import qualview
        rows = [
            {"bidNtceNo": "N", "lmtGrpNo": "1", "lmtSno": "1", "lcnsLmtNm": "토목공사업/0001",
             "permsnIndstrytyList": "[토목공사업/0001][토목건축공사업/0003]"},
            {"bidNtceNo": "N", "lmtGrpNo": "2", "lmtSno": "1", "lcnsLmtNm": "상·하수도설비공사업/4996"},
            {"bidNtceNo": "N", "lmtGrpNo": "2", "lmtSno": "2", "lcnsLmtNm": "지반조성·포장공사업/4989"},
        ]
        q = qualify.evaluate(qualify.group_license_rows(rows)["N"], [])
        combo = qualview.build(q, (set(), set()), {"industry": True})[0]["missing"][0]["combos"]
        self.assertEqual(combo[0]["rows"][0]["label"], "토목공사업(0001) 또는 토목건축공사업(0003)")
        waste = [{"bidNtceNo": "W", "lmtGrpNo": "1", "lmtSno": "1", "lcnsLmtNm": "폐기물수집·운반업/1227",
                  "permsnIndstrytyList": "[폐기물수집·운반업/1227][폐기물종합처분업]"}]
        q = qualify.evaluate(qualify.group_license_rows(waste)["W"], [])
        req = qualview.build(q, (set(), set()), {"industry": True})[0]["missing"][0]
        self.assertTrue(req["any_of"])
        self.assertEqual([i["label"] for i in req["items"]], ["폐기물수집·운반업(1227)", "폐기물종합처분업"])

    def test_substitute_chain_of_or_all_shown(self):
        """"A[4440] 또는 B[4442] 또는 C[4443] 또는 D[4444]" — 사슬로 이어진 대체 업종 모두 표시 (국립울진해양과학관)."""
        from nego import qualify
        from webapp import qualview
        rows = [{"bidNtceNo": "U", "lmtGrpNo": "1", "lmtSno": "1", "lcnsLmtNm": "산업디자인전문회사(시각디자인분야)/4440",
                 "permsnIndstrytyList": "[산업디자인전문회사(시각디자인분야)/4440][산업디자인전문회사(환경디자인분야)/4442]"
                                        "[산업디자인전문회사(멀티미디어디자인분야)/4443][산업디자인전문회사(종합디자인분야)/4444]"}]
        held_raw = {"heldIndustries": [
            {"code": "4440", "name": "산업디자인전문회사(시각디자인분야)"},
            {"code": "4442", "name": "산업디자인전문회사(환경디자인분야)"},
            {"code": "4444", "name": "산업디자인전문회사(종합디자인분야)"},
        ]}
        q = qualify.evaluate(qualify.group_license_rows(rows)["U"], qualify.load_held_names(held_raw),
                             qualify.load_held_codes(held_raw))
        part = qualview.build(q, qualview.held_lookup(held_raw), {"industry": True})[0]
        req = part["satisfied"][0]
        self.assertTrue(req["any_of"])
        self.assertEqual(len(req["items"]), 4, [i["label"] for i in req["items"]])
        self.assertEqual([i["held"] for i in req["items"]], [True, True, False, True])

    def test_different_fields_of_same_license_are_not_merged(self):
        """"산업디자인전문회사(시각디자인분야)"와 "(환경디자인분야)"는 다른 업종 — 괄호 앞 이름이 같다고 합치면 안 된다."""
        from nego import qualify
        from webapp import qualview
        rows = [
            {"bidNtceNo": "D", "lmtGrpNo": "1", "lmtSno": "1", "lcnsLmtNm": "산업디자인전문회사(환경디자인분야)/4442"},
            {"bidNtceNo": "D", "lmtGrpNo": "2", "lmtSno": "1", "lcnsLmtNm": "산업디자인전문회사(종합디자인분야)/4444"},
        ]
        q = qualify.evaluate(qualify.group_license_rows(rows)["D"], [])
        req = qualview.build(q, (set(), set()), {"industry": True})[0]["missing"][0]
        self.assertEqual([i["label"] for i in req["items"]],
                         ["산업디자인전문회사(환경디자인분야)(4442)", "산업디자인전문회사(종합디자인분야)(4444)"])

    def test_substitute_license_always_shown(self):
        """허용업종(대신 인정)은 늘 "N개 중 1개 이상"으로 함께 보여준다(2026-10-14 — 첨부를 읽었는지에 따라 공고마다 달랐음)."""
        from nego import qualify
        from webapp import qualview
        rows = [
            {"bidNtceNo": "B", "lmtGrpNo": "1", "lmtSno": "1", "lcnsLmtNm": "건축공사업/0002",
             "permsnIndstrytyList": "[건축공사업/0002][토목건축공사업]"},
        ]
        groups = qualify.group_license_rows(rows)["B"]
        held = (set(), {"토목건축공사업"})
        ok = qualify.evaluate(groups, ["토목건축공사업"])
        self.assertEqual(ok.missing_count, 0)
        part = qualview.build(ok, held, {"industry": True, "product": False})[0]
        self.assertEqual(part["held"], ["토목건축공사업"])
        miss = qualify.evaluate(groups, [])
        part = qualview.build(miss, (set(), set()), {"industry": True, "product": False})[0]
        self.assertEqual([[i["label"] for i in r["items"]] for r in part["missing"]], [["건축공사업(0002)", "토목건축공사업"]])
        self.assertTrue(part["missing"][0]["any_of"])

    def test_attachment_duplicate_of_api_license_shown_once(self):
        """2026-10-01 고이분교: 공고문 "건축공사업(또는 토목·건축공사업)을 등록한 자"를 첨부 판정이 또 잡아
        건축공사업이 두 번 나왔고, 가운뎃점 때문에 토목건축공사업이 안 보였다."""
        from nego import qualify
        from webapp import qualview
        rows = [{"bidNtceNo": "B", "lmtGrpNo": "1", "lmtSno": "1", "lcnsLmtNm": "건축공사업/0002",
                 "permsnIndstrytyList": "[토목건축공사업/0003]"}]
        api = qualify.evaluate(qualify.group_license_rows(rows)["B"], [])
        items = ["가. 종합건설업종 중 건축공사업(또는 토목·건축공사업)을 등록한 자",
                 "사. 적격심사 평가대상 업종 및 평가비율\n종합 건축공사업 680,362,000 100%"]
        att = qualify.evaluate_attachment_text(items, set(), {}, {"0002": "건축공사업", "0003": "토목건축공사업"})
        self.assertTrue(att.checked)
        merged = qualify.merge_results(api, att)
        part = qualview.build(merged, (set(), set()), {"industry": True})[0]
        self.assertEqual([[i["label"] for i in r["items"]] for r in part["missing"]],
                         [["건축공사업(0002)", "토목건축공사업(0003)"]])
        # API가 허용업종을 안 줘도 건축공사업은 한 번만
        rows[0]["permsnIndstrytyList"] = ""
        api = qualify.evaluate(qualify.group_license_rows(rows)["B"], [])
        part = qualview.build(qualify.merge_results(api, att), (set(), set()), {"industry": True})[0]
        self.assertEqual([[i["label"] for i in r["items"]] for r in part["missing"]], [["건축공사업(0002)"]])

    HELD = ({"1469", "4440", "4442", "4444", "4990", "6010989901"}, set())

    def _q(self, missing=(), satisfied=()):
        from nego.qualify import LicenseGroup, QualificationResult

        mk = lambda names: [LicenseGroup(str(i), list(n)) for i, n in enumerate(names)]
        m, sat = mk(missing), mk(satisfied)
        return QualificationResult(total_groups=len(m) + len(sat), missing_groups=m, passes=not m, checked=True,
                                   satisfied_groups=sat)

    def test_same_held_qualification_listed_once(self):
        from webapp import qualview

        sw = "소프트웨어사업자(디지털콘텐츠개발서비스사업)(1469)"
        q = self._q(satisfied=[[sw, "산업디자인전문회사(환경디자인분야)(4442)"],
                               [sw, "산업디자인전문회사(종합디자인분야)(4444)"]])
        ind = qualview.build(q, self.HELD, {"industry": True, "product": True})[0]
        self.assertEqual(ind["status"], "충족")
        self.assertEqual(ind["held"].count(sw), 1, "1469가 두 요건을 채워도 한 번만")

    def test_mixed_any_of_requirement_goes_to_industry(self):
        from webapp import qualview

        q = self._q(satisfied=[["실물모형및전시물(6010989901)", "실내건축공사업(4990)",
                                "소프트웨어사업자(디지털콘텐츠개발서비스사업)(1469)", "산업디자인전문회사(시각디자인분야)(4440)"]])
        ind, prod = qualview.build(q, self.HELD, {"industry": True, "product": True})
        # 사용자 지적(2026-09-29 울산박물관): 10자리 품목이 자격요건 칩에 뜨고 세부품명번호는 "제한 없음"이던 문제
        self.assertEqual(ind["status"], "충족")
        self.assertEqual(len(ind["held"]), 3)
        self.assertEqual(prod["status"], "충족")
        self.assertEqual(prod["held"], ["실물모형및전시물(6010989901)"])

    def test_both_chips_always_present(self):
        from webapp import qualview

        q = self._q(missing=[["조명용제어장치(3912110702)"]])
        ind, prod = qualview.build(q, self.HELD, {"industry": True, "product": True})
        self.assertEqual((ind["status"], prod["status"]), ("제한 없음", "미달"))
        self.assertEqual(len(prod["missing"]), 1)
        ind, prod = qualview.build(self._q(), self.HELD, {"industry": False, "product": False})
        self.assertEqual((ind["status"], prod["status"]), ("미확인", "미확인"))

    def test_missing_counts_requirements_and_marks_held(self):
        from webapp import qualview

        q = self._q(missing=[["토목공사업(0001)", "토목건축공사업"], ["상·하수도설비공사업(4996)", "지반조성·포장공사업(4989)"]])
        ind = qualview.build(q, self.HELD, {"industry": True, "product": False})[0]
        self.assertEqual((ind["status"], len(ind["missing"])), ("미달", 2))
        self.assertTrue(all(r["any_of"] for r in ind["missing"]))
        self.assertFalse(any(i["held"] for r in ind["missing"] for i in r["items"]))

    def test_same_code_with_different_labels_counted_once(self):
        # 2026-09-30 제보: "G2B분류번호 교육훈련장비(6010999901)"와 "육훈련장비(6010999901)"가 미보유 2건으로
        from webapp import qualview

        q = self._q(missing=[["G2B분류번호 교육훈련장비(6010999901)"], ["육훈련장비(6010999901)"]])
        prod = qualview.build(q, self.HELD, {"industry": True, "product": True})[1]
        self.assertEqual(len(prod["missing"]), 1)
        self.assertEqual(prod["missing"][0]["items"][0]["label"], "교육훈련장비(6010999901)")


class _Url(unittest.TestCase):
    def test_detail_url_fallback(self):
        from nego.models import prespec_from_raw
        from webapp.collect import _g2b_url

        n = notice_from_raw(fixtures.notice("R26BK01745222", bidNtceDtlUrl=""), "공사")
        self.assertEqual(_g2b_url(n), "https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo=R26BK01745222&bidPbancOrd=000")
        self.assertIsNone(_g2b_url(prespec_from_raw({"bfSpecRgstNo": "R26BD1"}, "물품")))


class TestTaskExcerptLine(unittest.TestCase):
    """과업 유사 팝업 "겹친 과업" 발췌는 과업 설명 줄만(2026-10-13 요청 — 자격 결격 조항이 '금융·경제' 과업으로 보였음)."""

    def test_condition_lines_are_not_tasks(self):
        from webapp.sync import _is_task_line
        for line in [
            "· 입찰등록일 현재 재단 규정 및 국가를 당사자로 하는 계약에 관한 법률상 하자가 있거나 금융기관의 신용유의정보보유자"
            "(연체거래자, 법정관리업체, 국세 및 지방세 체납기업)으로 규제되지 아니한 기관",
            "가. 위치 : 울주군 상북면 명촌길천로 341, 꿈자람놀이터(구 길천초등학교)",
            "▪ 표지 : 백색 아트지(200g/㎡) [서식 제4호]",
            "① 제안서의 평가를 위하여 심사위원은 계약담당자, 해당분야 전문기관․단체 임직원 및 전문가․대학교수 등으로 한다.",
            "도시교통과",
        ]:
            self.assertFalse(_is_task_line(line), line)
        for line in [
            "- 체험 전시물 설계 및 제작·설치 (모형, 소품, 교구 구매 포함)",
            "① 상징조형물 각 1식",
            "4) VR, AR 등 인터랙티브 미디어를 활용한 다양한 실감기술 적용",
            "라. 경관조명",
        ]:
            self.assertTrue(_is_task_line(line), line)


class TestStore(unittest.TestCase):
    def setUp(self):
        self.store = Store(Path(tempfile.mkdtemp()) / "t.sqlite3")

    def test_state_and_comments(self):
        self.store.set_state("A-000", by="김", status="검토중")
        self.store.set_state("A-000", by="이", assignee="이")
        st = self.store.states()["A-000"]
        self.assertEqual((st["status"], st["assignee"], st["updated_by"]), ("검토중", "이", "이"))
        self.store.set_state("A-000", by="이", clear_assignee=True)
        self.assertIsNone(self.store.states()["A-000"]["assignee"])
        self.assertEqual(self.store.states()["A-000"]["updated_by"], "이", "참가여부가 남아 있으면 기록 유지")
        self.store.set_state("A-000", by="이", clear_status=True)
        st = self.store.states()["A-000"]
        self.assertEqual((st["updated_by"], st["updated_at"]), (None, None), "다 비우면 누가·언제도 지움")
        with self.assertRaises(ValueError):
            self.store.set_state("A-000", by="김", status="아무거나")
        self.store.add_comment("A-000", "김", "공동수급 가능?")
        self.assertEqual(self.store.comment_counts(), {"A-000": 1})

    def test_promote_rejected_notice(self):
        """제외된 공고를 실제 공고로 올림(2026-10-13) — 누가·언제 남고, 참가여부를 바꿔도 유지, 올림 취소 가능."""
        self.store.set_state("R-000", by="김", promote=True)
        st = self.store.states()["R-000"]
        self.assertEqual(st["promoted_by"], "김")
        self.assertTrue(st["promoted_at"])
        self.store.set_state("R-000", by="이", status="참가")
        self.assertEqual(self.store.states()["R-000"]["promoted_by"], "김", "참가여부를 바꿔도 올림은 그대로")
        self.store.set_state("R-000", by="이", promote=False)
        self.assertIsNone(self.store.states()["R-000"]["promoted_by"])
        self.assertEqual(self.store.states()["R-000"]["status"], "참가")

    def test_decisions_with_reasons(self):
        """참가·보류·불참 판단은 사유와 공고 정보를 함께 쌓는다(2026-10-13) — 공고마다 마지막 판단, 해제하면 빠짐."""
        snap = {"title": "○○체험관 운영 용역", "matched_keywords": ["체험관"], "budget": 3e8, "ignored": "x"}
        with self.assertRaises(ValueError):
            self.store.add_decision("A-000", "김", "불참", [], "", snap)  # 사유 없이 저장 안 됨
        self.store.add_decision("A-000", "김", "불참", ["운영·유지보수 위주", "없는 사유"], "", snap)
        self.store.add_decision("B-000", "이", "참가", [], "주력 분야라 참가", {"title": "△△과학관 전시물 제작"})
        latest = {d["key"]: d for d in self.store.decisions()}
        self.assertEqual(latest["A-000"]["reasons"], ["운영·유지보수 위주"], "정해진 칩만 남긴다")
        self.assertEqual(latest["A-000"]["snapshot"]["matched_keywords"], ["체험관"])
        self.assertNotIn("ignored", latest["A-000"]["snapshot"])
        self.store.add_decision("A-000", "김", None, [], "", snap)  # 해제
        self.assertEqual([d["key"] for d in self.store.decisions()], ["B-000"])
        self.assertEqual(len(self.store.decisions(latest_only=False)), 3, "바꾼 이력은 다 남는다")

    def test_decisions_csv(self):
        from webapp.server import decisions_csv
        self.store.add_decision("A-000", "김", "불참", ["금액 적음"], "메모, 쉼표", {"title": "공고 A", "matched_keywords": ["박물관"]})
        text = decisions_csv(self.store.decisions(latest_only=False))
        self.assertIn("판단일시,판단자,참가여부,사유,메모", text.splitlines()[0])
        self.assertIn('김,불참,금액 적음,"메모, 쉼표"', text)

    def test_old_db_file_gets_promote_columns(self):
        """서버 PC의 예전 DB 파일(올림 칸 없음)도 그대로 열리고 칸이 더해진다."""
        import sqlite3
        path = Path(tempfile.mkdtemp()) / "old.sqlite3"
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE notice_state (key TEXT PRIMARY KEY, status TEXT, assignee TEXT, updated_by TEXT, updated_at TEXT)")
        db.execute("INSERT INTO notice_state VALUES ('A-000', '참가', NULL, '김', '2026-10-01T09:00:00')")
        db.commit()
        db.close()
        store = Store(path)
        self.assertEqual(store.states()["A-000"]["status"], "참가")
        store.set_state("A-000", by="김", promote=True)
        self.assertEqual(store.states()["A-000"]["promoted_by"], "김")


class TestServer(unittest.TestCase):
    def setUp(self):
        store = Store(Path(tempfile.mkdtemp()) / "t.sqlite3")
        past = FakePast()
        self.collector = Collector(store, past, runner=fixture_run, config_loader=config_with_key)
        self.app = app = App(store, past, self.collector, token="secret-token")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def call(self, path, body=None, token="secret-token"):
        req = urllib.request.Request(self.base + path, headers={"X-App-Token": token})
        if body is not None:
            req.data = json.dumps(body).encode()
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())

    def test_static_version_sent_for_stale_page_check(self):
        """열린 페이지가 예전 화면 코드인지 알 수 있게 meta·results에 같은 화면 지문을 보낸다."""
        meta = self.call("/api/meta")[1]
        res = self.call("/api/results")[1]
        self.assertTrue(meta["static_version"])
        self.assertEqual(meta["static_version"], res["static_version"])

    def test_ping_boot_for_auto_reload(self):
        """서버를 다시 켜면 열린 화면이 저절로 새로고침(12/04) — /api/ping의 boot 값이 켤 때마다 바뀜."""
        boot = self.call("/api/ping")[1]["boot"]
        self.assertTrue(boot and boot.endswith(self.call("/api/meta")[1]["static_version"]))
        self.assertEqual(self.call("/api/ping", token="wrong")[0], 401)

    def test_help_request_logged_with_who(self):
        """도우미(11/27): 바라는 점·질문 기록에 적은 사람·회사. 개발 담당 이름은 화면에 안 보냄."""
        self.assertNotIn("help_devs", self.call("/api/meta")[1])  # 개발 담당 이름은 화면에 안 보냄(11/27)
        self.assertEqual(self.call("/api/help-question", {"q": "필터를 크게 해 주세요", "result": "요청", "tab": "live", "who": "홍길동", "co": "grida"})[0], 200)
        rows = json.loads((self.app.store.path.parent / "help_questions.json").read_text(encoding="utf-8"))
        self.assertEqual((rows[-1]["result"], rows[-1]["who"], rows[-1]["co"]), ("요청", "홍길동", "grida"))
        # 개발자 탭 '분석하기'(11/27) — 수집 결과가 없으면 미리 보기는 빈 값, 투찰 방향은 늘 한 줄 이상
        status, res = self.call("/api/dev/analysis", {"changes": [{"remove_keyword": ["통신"]}, {}]})
        self.assertEqual(status, 200)
        self.assertEqual(len(res["previews"]), 2)
        self.assertTrue(res["bid"] and "keywords" in res["config"])
        # 제안 숨기기·적용 요청(11/27) — 요청은 도우미 요청 기록에도 남음
        self.assertEqual(self.call("/api/dev/proposal", {"id": "kw:remove:통신", "action": "dismiss", "n": 12})[1]["proposals"]["kw:remove:통신"]["status"], "dismissed")
        self.assertEqual(self.call("/api/dev/proposal", {"id": "bid:offset", "action": "request", "text": "기준 사정률 −0.1%p", "who": "홍길동"})[1]["proposals"]["bid:offset"]["status"], "requested")
        self.assertEqual(self.call("/api/help-questions")[1]["items"][-1]["q"], "[적용 요청] 기준 사정률 −0.1%p")
        self.assertIn("kw:remove:통신", self.call("/api/dev/analysis", {"changes": []})[1]["proposals"])
        self.assertNotIn("kw:remove:통신", self.call("/api/dev/proposal", {"id": "kw:remove:통신", "action": "undo"})[1]["proposals"])
        # 개발자 탭이 읽는 기록(11/27) — 토큰 없으면 막힘
        self.assertIn("필터를 크게 해 주세요", [r["q"] for r in self.call("/api/help-questions")[1]["items"]])
        self.assertEqual(self.call("/api/help-questions", token="wrong")[0], 401)

    def test_bidlog_routes(self):
        """투찰 계산기 '투찰내역'(2026-11-06): 기록·목록·고치기·지우기, 토큰 없으면 막힘."""
        self.assertEqual(self.call("/api/bidlog")[1]["entries"], [])
        status, data = self.call("/api/bidlog", {"noticeNo": "R26BK01810177", "title": "태백", "bid": 174582000})
        self.assertEqual(status, 200)
        entry_id = data["entry"]["id"]
        self.assertEqual(len(self.call("/api/bidlog")[1]["entries"]), 1)
        self.assertEqual(self.call("/api/bidlog/update", {"id": entry_id, "bid": "174,600,000"})[1]["entries"][0]["bid"], 174600000)
        self.assertEqual(self.call("/api/bidlog", {"noticeNo": "", "bid": 1})[0], 400)
        self.assertEqual(self.call("/api/bidlog", token="wrong")[0], 401)
        self.assertEqual(self.call("/api/bidlog/delete", {"id": entry_id})[1]["entries"], [])

    def test_postaward_status_and_file(self):
        """낙찰 후 서류 '서류 현황'(11/11): 단계별 파일 목록, 파일 내려받기, 폴더 밖 경로는 막힘."""
        import urllib.parse

        pa = self.app.postaward
        pa.add("R26BK00000009-000", "가 공사", "공사")
        folder = pa.make_folder("R26BK00000009-000", Path(tempfile.mkdtemp()))
        (folder / "공고문서" / "공고문.hwp").write_bytes(b"HWP")
        status = self.call("/api/postaward/status?key=R26BK00000009-000")[1]
        self.assertEqual(status["attach"], ["공고문.hwp"])
        self.assertIn("3_준공", [s["dir"] for s in status["stages"]])
        req = urllib.request.Request(self.base + "/api/postaward/file?key=R26BK00000009-000&path=" + urllib.parse.quote("공고문서/공고문.hwp"),
                                     headers={"X-App-Token": "secret-token"})
        with urllib.request.urlopen(req) as res:
            self.assertEqual(res.read(), b"HWP")
            self.assertIn("attachment", res.headers["Content-Disposition"])
        self.assertEqual(self.call("/api/postaward/file?key=R26BK00000009-000&path=../../x")[0], 404)
        self.assertEqual(self.call("/api/postaward/status?key=R26BK00000009-000", token="wrong")[0], 401)

    def test_help_photo_goes_to_nas_and_alerts(self):
        """도우미 사진·기록(11/30): 서버 PC는 NAS 한 곳에(NAS가 꺼지면 이 PC에), alert면 개발자 방 알림, 개발자 탭은 둘을 합쳐 봄."""
        import base64
        from unittest import mock

        png = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 20).decode()
        nas_store = Store(Path(tempfile.mkdtemp()) / "n.sqlite3")
        nas = App(nas_store, FakePast(), Collector(nas_store, FakePast(), runner=fixture_run, config_loader=config_with_key), token="nas-token")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(nas))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        local = App(Store(Path(tempfile.mkdtemp()) / "l.sqlite3"), FakePast(), self.collector, token="secret-token")
        local.team_remote = (f"http://127.0.0.1:{httpd.server_address[1]}", "nas-token")
        self.httpd.RequestHandlerClass = make_handler(local)
        with mock.patch("webapp.helplog.alert") as sent:
            status, _ = self.call("/api/help-question", {"q": "폴더가 안 생겨요", "img": png, "tab": "award", "who": "김", "alert": True})
            self.assertEqual(status, 200)
            self.assertEqual(sent.call_count, 1)  # NAS가 알림
        self.assertEqual([r["q"] for r in nas.help_questions()], ["폴더가 안 생겨요"])
        self.assertEqual(local.help_questions(), [])
        name = nas.help_questions()[0]["img"]
        with urllib.request.urlopen(urllib.request.Request(self.base + "/api/help-image?f=" + name, headers={"X-App-Token": "secret-token"})) as res:
            self.assertEqual((res.status, res.headers["Content-Type"]), (200, "image/png"))  # 서버 PC가 NAS 사진을 보여 줌
        self.assertEqual(self.call("/api/help-question", {"q": "x", "img": "data:image/gif;base64,R0lG"})[0], 400)  # 그림이 아니면 막음
        self.assertEqual(self.call("/api/help-image?f=../help_questions.json")[0], 404)
        local.team_remote = ("http://127.0.0.1:9", "x")  # NAS 꺼짐 — 글은 이 PC에 남기고, 개발자 탭엔 'NAS 못 읽음'
        self.assertEqual(self.call("/api/help-question", {"q": "또 안 돼요", "tab": "award"})[0], 200)
        status, got = self.call("/api/help-questions")
        self.assertEqual(([r["q"] for r in got["items"]], got.get("nasFail")), (["또 안 돼요"], True))

    def test_participation_goes_to_nas(self):
        """서버 PC(team_remote 있음)의 판단 기록 읽기·쓰기는 NAS 한 곳으로(2026-11-09) — 이 PC엔 안 쌓인다."""
        nas_store = Store(Path(tempfile.mkdtemp()) / "n.sqlite3")
        nas = App(nas_store, FakePast(), Collector(nas_store, FakePast(), runner=fixture_run, config_loader=config_with_key),
                  token="nas-token")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(nas))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        local = App(Store(Path(tempfile.mkdtemp()) / "l.sqlite3"), FakePast(), self.collector, token="secret-token")
        local.team_remote = (f"http://127.0.0.1:{httpd.server_address[1]}", "nas-token")
        self.httpd.RequestHandlerClass = make_handler(local)
        status, data = self.call("/api/participation", {"noticeNo": "R26BK01000001", "status": "참가", "by": "김",
                                                         "title": "체험관"})
        self.assertEqual(status, 200, data)
        self.assertIn("R26BK01000001", nas.team.participation)
        self.assertNotIn("R26BK01000001", local.team.participation)
        self.assertIn("R26BK01000001", self.call("/api/participation")[1]["participation"])
        local.team_remote = ("http://127.0.0.1:9", "x")  # NAS 꺼짐
        self.assertEqual(self.call("/api/participation")[0], 502)

    def test_postaward_remove_stays_removed(self):
        """목록에서 뺀 공고는 투찰 기록이 있어도 다시 올라오지 않고(2026-11-25), 번호를 직접 넣으면 폴더 기록 그대로 되살아난다."""
        from webapp.postaward import PostAward

        class Log:
            def entries(self):
                return [{"noticeNo": "R26BK00000009", "noticeOrd": "000", "title": "전시관", "workType": "물품"}]
        pa = PostAward(Path(tempfile.mkdtemp()), Log(), "2068636338")
        self.assertEqual(pa.sync_bidlog(), 1)
        pa.make_folder("R26BK00000009-000", Path(tempfile.mkdtemp()))
        pa.remove("R26BK00000009-000")
        self.assertEqual((pa.sync_bidlog(), pa._read()["R26BK00000009-000"]["hidden"]), (0, True))
        pa._opened = pa._bids = lambda: {}
        self.assertEqual(pa.items(), [])
        pa.add("R26BK00000009-000")
        self.assertTrue(pa.items()[0]["folder"])

    def test_postaward_goes_to_nas(self):
        """서버 PC의 낙찰 후 서류 목록·파일도 NAS 한 곳으로(2026-11-25) — 이 PC엔 안 쌓이고, 파일은 받은 그대로."""
        nas_store = Store(Path(tempfile.mkdtemp()) / "n.sqlite3")
        nas = App(nas_store, FakePast(), Collector(nas_store, FakePast(), runner=fixture_run, config_loader=config_with_key),
                  token="nas-token")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(nas))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        local = App(Store(Path(tempfile.mkdtemp()) / "l.sqlite3"), FakePast(), self.collector, token="secret-token")
        local.team_remote = (f"http://127.0.0.1:{httpd.server_address[1]}", "nas-token")
        self.httpd.RequestHandlerClass = make_handler(local)
        status, data = self.call("/api/postaward", {"no": "R26BK00000009-000", "title": "전시관", "work": "물품"})
        self.assertEqual(status, 200, data)
        self.assertEqual([v["no"] for v in nas.postaward.items()], ["R26BK00000009"])
        self.assertEqual(local.postaward.items(), [])
        self.assertEqual(len(self.call("/api/postaward")[1]["items"]), 1)
        folder = nas.postaward.make_folder("R26BK00000009-000", Path(tempfile.mkdtemp()))
        (folder / "공고문서" / "공고문.hwp").write_bytes(b"HWP")
        req = urllib.request.Request(self.base + "/api/postaward/file?key=R26BK00000009-000&path="
                                     + urllib.parse.quote("공고문서/공고문.hwp"), headers={"X-App-Token": "secret-token"})
        with urllib.request.urlopen(req) as res:
            self.assertEqual(res.read(), b"HWP")
            self.assertIn("attachment", res.headers["Content-Disposition"])
        self.assertEqual(self.call("/api/postaward", token="wrong")[0], 401)
        local.team_remote = ("http://127.0.0.1:9", "x")  # NAS 꺼짐
        self.assertEqual(self.call("/api/postaward")[0], 502)

    def test_token_required_for_api_not_for_page(self):
        self.assertEqual(self.call("/api/meta", token="wrong")[0], 401)
        with urllib.request.urlopen(self.base + "/") as res:
            self.assertIn("나라장터 공고 수집", res.read().decode())
        self.assertEqual(self.call("/../server.py")[0], 404)

    def test_v2_preview_page(self):
        """새 화면 시험판(2026-11-16): /v2·/v2/는 시험판 화면, 기존 화면(/)은 그대로, ?t=로 들어와도 토큰 쿠키."""
        for path in ("/v2", "/v2/"):
            with urllib.request.urlopen(self.base + path) as res:
                self.assertIn("새 화면 시험판", res.read().decode())
        with urllib.request.urlopen(self.base + "/") as res:
            self.assertIn("<title>나라장터", res.read().decode())
        with urllib.request.urlopen(f"{self.base}/v2/?t={self.app.token}") as res:
            self.assertIn("app_token=", res.headers.get("Set-Cookie") or "")
        # 11/27: '?t=토큰?dev=1'처럼 ?를 두 번 써도 토큰으로 알아봄(개발자 모드를 켜려다 화면이 안 열리던 것)
        with urllib.request.urlopen(f"{self.base}/?t={self.app.token}?dev=1") as res:
            self.assertIn("app_token=", res.headers.get("Set-Cookie") or "")
        with urllib.request.urlopen(f"{self.base}/api/meta?t={self.app.token}?dev=1") as res:
            self.assertEqual(res.status, 200)

    def test_quant_tab_routes(self):
        """정량평가서 탭(11/03 합침): /quant/ 화면은 토큰 없이, /api/quant/…는 이 웹앱 토큰으로 quantdocs를 부름."""
        with urllib.request.urlopen(self.base + "/quant/") as res:
            self.assertIn("정량평가서", res.read().decode())
        with urllib.request.urlopen(self.base + "/") as res:
            self.assertIn('data-tab="quant"', res.read().decode())
        self.assertEqual(self.call("/api/quant/meta", token="wrong")[0], 401)
        status, meta = self.call("/api/quant/meta")
        self.assertEqual(status, 200)
        self.assertIn("vault", meta)
        self.assertEqual(self.call("/api/quant/analyze", {"no": "잘못된 번호!"})[0], 400)
        self.assertEqual(self.call("/api/quant/job/nojob")[0], 404)

    def test_collect_then_state_and_comments(self):
        status, _ = self.call("/api/collect", {"days": 7, "attachments": False, "categories": ["협상"]})
        self.assertEqual(status, 202)
        for _ in range(100):
            job = self.call("/api/job")[1]
            if not job["running"]:
                break
            time.sleep(0.05)
        self.assertIsNone(job["error"])
        run = self.call("/api/results")[1]["run"]
        keys = [c["key"] for c in run["candidates"]]
        self.assertIn("R26TEST00009-000", keys)
        self.assertTrue(run["rejected"])

        self.assertEqual(self.call("/api/state", {"key": keys[0], "status": "참가"})[0], 400, "이름 없이 거부")
        status, body = self.call("/api/state", {"key": keys[0], "status": "참가", "take": True, "name": "김지일"})
        self.assertEqual((status, body["state"]["status"], body["state"]["assignee"]), (200, "참가", "김지일"))
        _, body = self.call("/api/comments", {"key": keys[0], "name": "김지일", "body": "검토 부탁"})
        self.assertEqual(body["comments"][0]["body"], "검토 부탁")
        res = self.call("/api/results")[1]
        self.assertEqual(res["comment_counts"][keys[0]], 1)
        self.assertEqual(res["states"][keys[0]]["status"], "참가")

    def test_custom_period(self):
        """직접 지정 구간: 시작일 00:00 ~ 종료일 23:59(오늘이면 지금까지). 잘못된 구간은 400."""
        from datetime import date, timedelta as td
        from webapp.collect import custom_period

        now = datetime(2026, 10, 1, 14, 30)
        self.assertEqual(custom_period("2026-09-01", "2026-09-30", now),
                         (datetime(2026, 9, 1), datetime(2026, 9, 30, 23, 59)))
        self.assertEqual(custom_period("2026-09-25", "2026-10-01", now)[1], now)
        for bad in (("2026-09-30", "2026-09-01"), ("2026-06-01", "2026-09-30"), ("2026/09/01", "2026-09-30")):
            with self.assertRaises(ValueError):
                custom_period(*bad, now)
        self.assertEqual(self.call("/api/collect", {"begin": "2026-09-30", "end": "2026-09-01"})[0], 400)

        begin = (date.today() - td(days=10)).isoformat()
        end = (date.today() - td(days=3)).isoformat()
        RUN_PERIODS.clear()
        status, job = self.call("/api/collect", {"begin": begin, "end": end, "attachments": False})
        self.assertEqual((status, job["params"]["begin"], job["params"]["end"], job["params"]["days"]), (202, begin, end, None))
        for _ in range(100):
            job = self.call("/api/job")[1]
            if not job["running"]:
                break
            time.sleep(0.05)
        self.assertIsNone(job["error"])
        self.assertEqual([(p[0].date().isoformat(), p[1].date().isoformat()) for p in RUN_PERIODS], [(begin, end)])

    def test_job_progress_finishes_at_100(self):
        """화면 진행 표시용 progress — 끝나면 100%·완료."""
        job = self._collect_and_wait({"days": 7, "attachments": False})
        self.assertEqual(job["progress"], {"pct": 100, "stage": "완료"})

    def _collect_and_wait(self, body):
        status, job = self.call("/api/collect", body)
        self.assertEqual(status, 202)
        for _ in range(100):
            job = self.call("/api/job")[1]
            if not job["running"]:
                break
            time.sleep(0.05)
        self.assertIsNone(job["error"])
        return job

    def test_viewer_keeps_own_run(self):
        """내가 불러온 결과(?run=번호)는 다른 팀원이 나중에 불러오기를 해도 그대로 받을 수 있다. 지워진 번호면 최신."""
        mine = self._collect_and_wait({"days": 7, "attachments": False})
        other = self._collect_and_wait({"days": 1, "attachments": False})
        self.assertNotEqual(mine["run_id"], other["run_id"])
        self.assertEqual(self.call("/api/results")[1]["run"]["id"], other["run_id"], "번호 없으면 최신")
        res = self.call(f"/api/results?run={mine['run_id']}")[1]
        self.assertEqual((res["run"]["id"], res["run"]["params"]["days"], res["missing"]), (mine["run_id"], 7, False))
        gone = self.call("/api/results?run=999999")[1]
        self.assertEqual((gone["run"]["id"], gone["missing"]), (other["run_id"], True))
        # 1분마다 하는 새로 조회 — 들고 있는 결과(have)와 같으면 본문을 안 보내고, 다르면 보낸다
        same = self.call(f"/api/results?run={mine['run_id']}&have={mine['run_id']}")[1]
        self.assertEqual((same["run"], same.get("same")), (None, True))
        self.assertIn("states", same)
        latest = self.call(f"/api/results?have={other['run_id']}")[1]
        self.assertEqual((latest["run"], latest.get("same")), (None, True))
        changed = self.call(f"/api/results?have={mine['run_id']}")[1]
        self.assertEqual((changed["run"]["id"], changed.get("same")), (other["run_id"], None), "최신이 바뀌었으면 본문")
        gone2 = self.call("/api/results?run=999999&have=999999")[1]
        self.assertEqual((gone2["run"]["id"], gone2["missing"]), (other["run_id"], True))

    def test_old_runs_are_pruned(self):
        from webapp.store import Store

        with tempfile.TemporaryDirectory() as d:
            st = Store(Path(d) / "s.sqlite3")
            st.KEEP_RUNS = 3
            ids = [st.save_run("2026-10-01T10:00:00", {"days": 1}, {"candidates": [], "rejected": [], "stats": {}})
                   for _ in range(5)]
            self.assertIsNone(st.run(ids[1]))
            self.assertEqual([st.run(i)["id"] for i in ids[-3:]], ids[-3:])

    def test_bad_period_and_missing_key(self):
        self.assertEqual(self.call("/api/collect", {"days": 5})[0], 400)
        self.collector._config_loader = load_config  # 서비스키 없는 설정
        import os
        saved = os.environ.pop("NARA_SERVICE_KEY", None)
        try:
            self.call("/api/collect", {"days": 1, "attachments": False})
            for _ in range(100):
                job = self.call("/api/job")[1]
                if not job["running"]:
                    break
                time.sleep(0.05)
            self.assertIn("NARA_SERVICE_KEY", job["error"])
        finally:
            if saved is not None:
                os.environ["NARA_SERVICE_KEY"] = saved


if __name__ == "__main__":
    unittest.main()


class TestJobProgress(unittest.TestCase):
    """서버 기록(nego.pipeline 조회 기록)으로 진행률을 올리고, 뒤로 가지 않으며, 끝나기 전엔 99%를 넘지 않는다."""

    def test_log_messages_drive_progress(self):
        import logging

        from webapp.collect import Job, _JobLogHandler

        job = Job(running=True, params={"prespec": True})
        handler = _JobLogHandler(job)

        def emit(msg):
            handler.emit(logging.LogRecord("nego.pipeline", logging.INFO, __file__, 1, msg, None, None))

        emit("조회 기간: 202610200000 ~ 202610272359")
        self.assertEqual((job.pct, job.stage), (2, "나라장터에서 공고 목록 받는 중"))
        for label in ("본공고/용역", "본공고/물품", "본공고/공사"):
            emit(f"{label} 조회 완료: 10건")
        self.assertEqual(job.pct, 16)  # 6부문 중 3개
        emit("사전규격/용역 조회 실패 — 사전규격은 건너뛰고 본공고만 진행합니다: x")
        emit("사전규격/물품 조회 완료: 1건")
        emit("사전규격/공사 조회 완료: 1건")
        self.assertEqual(job.pct, 30)
        emit("Ignoring wrong pointing object 462 65536 (offset 0)")  # 라이브러리 경고는 진행률에 영향 없음
        self.assertEqual(job.pct, 30)
        emit("면허제한정보: 공고 5건분 수신")
        emit("참가가능지역: 공고 5건분 수신")
        self.assertEqual((job.pct, job.stage), (40, "참가 자격·지역 확인 중"))
        job.set_progress(10, "되돌림")
        self.assertEqual(job.pct, 40)
        job.set_progress(150, "x")
        self.assertEqual(job.pct, 99)
        self.assertEqual(job.snapshot()["progress"], {"pct": 99, "stage": "x"})

    def test_without_prespec_three_parts(self):
        import logging

        from webapp.collect import Job, _JobLogHandler

        job = Job(running=True, params={"prespec": False})
        handler = _JobLogHandler(job)
        for label in ("본공고/용역", "본공고/물품", "본공고/공사"):
            handler.emit(logging.LogRecord("x", logging.INFO, __file__, 1, f"{label} 조회 완료: 1건", None, None))
        self.assertEqual(job.pct, 30)
