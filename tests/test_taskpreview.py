"""과업 성격 미리 보기 (2026-12-04 사용자 요청 — 지일 핵심 과업이 적은 용역·물품 공고가 몇 건인가)."""
import csv
import json
import tempfile
import unittest
from pathlib import Path

from webapp import taskpreview as T
from webapp.store import Store


def _c(no, title, work, tags=None, basis="과업 원문", **kw):
    return {"notice_no": no, "notice_ord": "000", "title": title, "kind": "본공고", "work_type": work,
            "is_candidate": True, "budget": 100000000,
            "sync": {"score": 0.5, "basis": basis, "tags": tags or {}}, **kw}


JIIL = {"과업유형": ["설계", "제작·설치"], "분야": ["조명"], "일정·절차": ["보고회"], "콘텐츠·매체": ["그래픽·패널", "영상 콘텐츠"]}
OTHER = {"과업유형": ["구매·납품"], "일정·절차": ["보고회"], "설비·장비": ["컴퓨터·서버"]}


class TaskPreviewTest(unittest.TestCase):
    def payload(self):
        return {"candidates": [
            _c("R1", "과학관 전시물 제작 설치", "용역", JIIL),
            _c("R2", "레이더 유지보수 용역", "용역", OTHER),
            _c("R3", "통신 신축공사", "공사", OTHER),
            _c("R4", "조형물 제작", "물품", basis="공고명만"),
            _c("R5", "책상 구매", "물품", {}),
        ]}

    def test_judge(self):
        rows = {r[3]: r for r in T.rows_of(self.payload(), 3, {"R2": {"status": "불참", "tags": ["과업 성격 다름"]}})}
        self.assertEqual(rows["R1"][0], "그대로")
        self.assertEqual(rows["R1"][1], 5)
        self.assertEqual(rows["R2"][:3], ["과업 다름 의심", 1, "보고회"])
        self.assertEqual(rows["R2"][11], "불참 (과업 성격 다름)")
        self.assertNotIn("R3", rows)  # 공사는 판단 안 함 — 목록에도 안 씀
        self.assertEqual(rows["R4"][0], "판단 안 함(첨부 없음·못 읽음)")
        self.assertEqual(rows["R5"][0], "판단 안 함(과업 태그 없음)")

    def test_main_writes_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            Store(d / "web.sqlite3").save_run("2026-12-04T09:00:00", {"days": 7}, self.payload())
            (d / "participation.json").write_text(json.dumps({}), encoding="utf-8")
            self.assertEqual(T.main(["--db", str(d / "web.sqlite3"), "--out", str(d / "out")]), 0)
            path = next((d / "out").glob("과업미리보기_*.csv"))
            got = list(csv.reader(path.open(encoding="utf-8-sig")))
            self.assertEqual(got[1], T.HEAD)
            self.assertEqual(got[2][0], "과업 다름 의심")


class MviewTaskSuspectTest(unittest.TestCase):
    def test_item_flags_only_low_core_service_or_goods(self):
        from webapp import mview
        payload = TaskPreviewTest().payload()
        got = {c["notice_no"]: mview._task_suspect(c) for c in payload["candidates"]}
        self.assertEqual(got, {"R1": None, "R2": {"found": ["보고회"]}, "R3": None, "R4": None, "R5": None})
        row = mview.notices({"id": 1, "params": {"days": 7}, **payload}, {}, {})["items"]
        self.assertEqual({r["noticeNo"]: r["taskSuspect"] for r in row}["R2"], {"found": ["보고회"]})


if __name__ == "__main__":
    unittest.main()
