"""수집 조건 영향 미리 보기 (2026-11-16 사용자 요청 — 판단 기록으로 조건을 조금씩 보정하기 전에 확인)."""
import json
import tempfile
import unittest
from pathlib import Path

from nego.screen import ScreenConfig
from webapp import rulepreview as R
from webapp.store import Store


def _row(no, title, cand, reason=None, **kw):
    return {"notice_no": no, "notice_ord": "000", "title": title, "kind": "본공고", "work_type": "용역",
            "is_candidate": cand, "excluded_reason": reason, "budget": 100000000, **kw}


class RulePreviewTest(unittest.TestCase):
    cfg = ScreenConfig(keywords=["박물관", "통신"], exclude_keywords=["운영"], hard_exclude_keywords=["특별전"], review_conflicts=True)

    def payload(self):
        return {"candidates": [
            _row("R1", "박물관 희귀자료 영인 해제", True),
            _row("R2", "박물관 전시물 제작", True),
            _row("R3", "선거 통신장비 배부 및 회수", True),
            _row("R4", "금속창호 낙석방지책 정비공사", True, license_match=["금속창호·지붕건축물조립공사업(4991)"]),
        ], "rejected": [
            _row("R5", "체험관 운영 용역", False, "제외키워드 (운영)"),
            _row("R6", "도로 포장 공사", False, "보유면허없음 (요구 면허 토목공사업 — 지일 보유 없음, 공동수급 불가)"),
            _row("R7", "체험관 조성 사업", False, "미매칭 (키워드·품명코드 모두 불일치)", only_keyword_miss=True),
        ]}

    def test_exclude_keyword_shows_dropped_notices_with_judgment(self):
        change = R.Change(add_exclude=["영인", "배부"])
        rows = R.report(R.compare(self.payload(), self.cfg, R.apply_change(self.cfg, change)),
                        {"R3": {"status": "불참", "tags": ["분야 다름"]}})
        got = {r[1]: (r[0], r[8], r[9]) for r in rows}
        # '영인' 공고는 관심 키워드(박물관)도 있어 웹앱에선 '검토 필요'로, '배부' 공고도 관심 키워드(통신)가 있어 검토 필요
        self.assertEqual(got["R1"][0], "구역 바뀜")
        self.assertEqual(got["R3"], ("구역 바뀜", "검토 필요", "불참 (분야 다름)"))
        self.assertNotIn("R2", got)
        self.assertNotIn("R4", got)

    def test_hard_exclude_drops_even_license_route(self):
        rows = R.report(R.compare(self.payload(), self.cfg, R.apply_change(self.cfg, R.Change(add_hard=["정비", "영인"]))), {})
        got = {r[1]: r for r in rows}
        self.assertEqual(got["R4"][0], "새로 빠짐")
        self.assertEqual(got["R1"][0], "새로 빠짐")

    def test_new_keyword_brings_in_only_screen_stage_rejects(self):
        rows = R.report(R.compare(self.payload(), self.cfg, R.apply_change(self.cfg, R.Change(add_keyword=["체험관", "포장"], remove_exclude=["운영"]))), {})
        got = {r[1]: r for r in rows}
        self.assertEqual((got["R7"][0], got["R7"][10]), ("새로 들어옴", ""))  # 면허·지역·마감도 통과했던 공고
        self.assertEqual(got["R5"][0], "새로 들어옴")
        self.assertIn("다시 확인", got["R5"][10])
        self.assertNotIn("R6", got)  # 면허 단계로 빠진 공고는 키워드를 바꿔도 그대로

    def test_work_type_rules_drop_non_construction(self):
        """11/23: '통신'은 공사만(--keyword-work 통신=공사), 보유 면허 경로는 공사만(--license-work 공사)."""
        pay = self.payload()
        pay["candidates"].append(_row("R8", "속초 체육센터 건립공사(통신)", True, work_type="공사"))
        pay["candidates"].append(_row("R9", "낙석방지책 설치공사", True, work_type="공사", license_match=["금속창호·지붕건축물조립공사업(4991)"]))
        change = R.Change(keyword_work=["통신=공사"], license_work=["공사"])
        rows = R.report(R.compare(pay, self.cfg, R.apply_change(self.cfg, change)), {})
        got = {r[1]: (r[0], r[8]) for r in rows}
        self.assertEqual(got["R3"][0], "새로 빠짐")  # 용역의 '통신'만 — 빠짐
        self.assertEqual(got["R4"], ("새로 빠짐", "빠짐 — 보유 면허 경로 업무 한정(용역)"))  # 용역 공고는 면허만으로 안 받음
        self.assertNotIn("R8", got)  # 공사의 '통신'은 그대로
        self.assertNotIn("R9", got)  # 공사 공고는 보유 면허로 그대로
        self.assertNotIn("R2", got)
        # 예외 낱말(전시·미디어 등)이 공고명에 있으면 용역도 보유 면허로 남음(11/23 — 미디어파사드·전시연출 용역)
        pay["candidates"].append(_row("R10", "옛 전남도청 미디어파사드 제작 및 설치", True, license_match=["정보통신공사업(0036)"]))
        rows = R.report(R.compare(pay, self.cfg, R.apply_change(self.cfg, R.Change(license_work=["공사"], license_keep=["미디어", "전시"]))), {})
        got = {r[1] for r in rows}
        self.assertIn("R4", got)
        self.assertNotIn("R10", got)

    def test_cli_writes_csv(self):
        d = Path(tempfile.mkdtemp())
        store = Store(d / "web.sqlite3")
        store.save_run("2026-11-16T09:00:00", {"days": 7}, self.payload())
        (d / "participation.json").write_text(json.dumps({"R1": {"status": "불참", "tags": []}}), encoding="utf-8")
        code = R.main(["--add-hard", "영인", "--db", str(d / "web.sqlite3"), "--out", str(d / "out")])
        self.assertEqual(code, 0)
        csv_file = next((d / "out").glob("규칙미리보기_*.csv"))
        text = csv_file.read_text(encoding="utf-8-sig")
        self.assertIn("무조건 제외 추가 영인", text)
        self.assertIn("R1,박물관 희귀자료 영인 해제", text)
        self.assertIn("불참", text)

    def test_dev_analysis_preview_and_bid_direction(self):
        """개발자 탭 '분석하기'(11/27): 화면이 고른 변경마다 최근 수집 결과에서 빠지는 공고, 투찰 방향은 성적표와 같은 판단."""
        from webapp.devanalysis import analyze
        d = Path(tempfile.mkdtemp())
        store = Store(d / "web.sqlite3")
        store.save_run("2026-11-16T09:00:00", {"days": 7}, self.payload())
        res = analyze(store, None, [], [{"add_hard": ["영인"]}, {"nothing": ["x"]}, "잘못된 값", {"add_hard": "영인"}],
                      run=store.latest_run())
        self.assertIn("R1", res["previews"][0]["drop"])
        self.assertEqual(res["previews"][1:], [None, None, None])   # 이상한 변경은 건너뜀(서버가 끊기지 않게)
        self.assertEqual(res["bid"], ["아직 개찰된 투찰이 없어 판단할 수 없음"])
        self.assertEqual((res["bidStats"]["n"], res["bidStats"]["rateDiff"]), (0, None))   # '숫자 뜻'은 이 숫자를 그대로 씀(12/01)
        from webapp.bidnightly import direction_stats
        done = [{"result": {"status": "완료", "own": {"rank": 3}, "gapToWinner": 1_000_000, "rateDiff": 0.4}},
                {"result": {"status": "완료", "own": {"rank": None}, "rateDiff": -0.2}}]
        self.assertEqual({k: direction_stats(done)[k] for k in ("n", "pass", "under", "dear", "gap")},
                         {"n": 2, "pass": 1, "under": 1, "dear": 1, "gap": 1_000_000})

    def test_rate_offset_holdout(self):
        """기준 사정률 폭(11/27): 실제 1위보다 살짝 비싸게 낸 개찰이 이어지면, 앞 절반으로 고른 '낮추는' 폭이 뒤 절반에서도 1순위를 늘림."""
        from webapp.devanalysis import rate_offsets
        entries, lists = [], {}
        for i in range(32):
            eid = f"e{i}"
            basis, rate, lower = 100_000_000, 100.0, 90.0
            mine = basis * rate / 100 * lower / 100   # Δ=0일 때 내 금액
            entries.append({"id": eid, "basis": basis, "rate": rate, "lowerRate": lower, "openingAt": f"2026-10-{i % 28 + 1:02d}",
                            "result": {"status": "완료", "plannedPrice": basis * 0.995, "aValue": 0, "own": None}})
            lists[eid] = [{"rank": 1, "amount": mine - 30_000, "remark": ""}, {"rank": 2, "amount": mine + 500_000, "remark": ""}]
        out = rate_offsets(entries, lists.get)
        self.assertEqual(out["n"], 32)
        self.assertLess(out["best"], 0)                 # 낮추는 쪽
        self.assertTrue(out["holdout"]["better"] and out["ok"])
        self.assertEqual(out["grid"][10]["d"], 0.0)
        self.assertEqual(rate_offsets(entries[:4], lists.get)["ok"], False)   # 업체 목록 있는 개찰이 적으면 제안 안 함
        # 뒤 절반(최근)은 1위가 한참 싸서 낮춰도 못 이김 — 앞 절반에서만 맞는 폭은 제안 안 함
        late = {e["id"]: [{"rank": 1, "amount": 90_000_000 - 5_000_000, "remark": ""}] for e in entries
                if e["openingAt"] >= "2026-10-13"}   # 날짜순 뒤 16건
        out = rate_offsets(entries, lambda i: late.get(i) or lists[i])
        self.assertFalse(out["holdout"]["better"] or out["ok"])
        # 같은 공고를 두 번 기록했으면 한 번만 셈
        dup = [{**e, "noticeNo": "R26BK01810177", "noticeOrd": "000", "recordedAt": f"2026-10-0{k}"} for k, e in enumerate(entries[:2])]
        self.assertEqual(rate_offsets(dup, lists.get)["n"], 1)
        # 순공사원가로 무효된 업체가 있는 공고 — 그 선 아래 금액은 1순위가 아니라 무효
        net = [{"rank": None, "amount": 90_100_000, "remark": "순공사원가 98%미만"}, {"rank": 1, "amount": 90_200_000, "remark": ""}]
        g = rate_offsets(entries[:1], lambda i: net)["grid"][10]
        self.assertEqual((g["wins"], g["pass"]), (0, 0))

    def test_rate_offset_split_by_scale(self):
        """규모별(11/30): 업체 목록이 100곳 미만인 개찰은 소규모, 이상은 대규모로 따로 셈."""
        from webapp.devanalysis import rate_offsets
        entries, lists = [], {}
        for i in range(6):
            eid = f"s{i}"
            mine = 100_000_000 * 90 / 100
            entries.append({"id": eid, "basis": 100_000_000, "rate": 100.0, "lowerRate": 90.0, "openingAt": f"2026-11-{i + 1:02d}",
                            "result": {"status": "완료", "plannedPrice": 99_500_000, "aValue": 0, "own": None}})
            many = 3 if i < 4 else 150
            lists[eid] = [{"rank": 1, "amount": mine - 30_000, "remark": ""}] + [{"rank": k + 2, "amount": mine + 500_000 + k, "remark": ""} for k in range(many)]
        out = rate_offsets(entries, lists.get)
        self.assertEqual((out["n"], out["small"]["n"], out["large"]["n"]), (6, 4, 2))
        self.assertFalse(out["small"]["ok"])   # 30건 전엔 제안 안 함
        self.assertEqual(out["small"]["grid"][10]["d"], 0.0)


if __name__ == "__main__":
    unittest.main()
