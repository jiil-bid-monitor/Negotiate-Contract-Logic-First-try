import unittest

from webapp.postaward import selfcheck


class PostAwardTest(unittest.TestCase):
    def test_selfcheck(self):
        selfcheck()

    def test_share_sync_selfcheck(self):
        """NAS ↔ 사내 공유 맞추기 — 적격심사 단계부터 '입찰'로, 탈락하면 '입찰/_탈락'(그리다는 '[진행중]…/_탈락') — 11/30."""
        from webapp.awardsync import selfcheck as sync_check
        sync_check()

    def test_project_path_from_qualification_stage(self):
        """'경로 복사' 주소: 적격심사 단계부터 사업 폴더, 그리다는 그리다 서버 폴더(예전엔 지일 '입찰'을 가리켰음)."""
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock

        from webapp.postaward import project_path

        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"POSTAWARD_PROJECT_ROOT": r"\\srv\002 진행프로젝트",
                                                                              "POSTAWARD_GRIDA_PROJECT_ROOT": str(Path(d) / "없는 곳")}):
            f = Path(d) / "R1_A"
            f.mkdir()
            self.assertEqual(project_path({}, f), "")  # 서류를 아직 안 만든 폴더
            (f / "0_적격심사").mkdir()
            self.assertEqual(project_path({}, f), r"\\srv\002 진행프로젝트\입찰\R1_A")
            g = project_path({}, f, "그리다")
            self.assertTrue(g.endswith("_공사진행_그리다\\R1_A") and "[진행중]_" in g and "입찰" not in g, g)

    def test_reissue_docs_found_and_sheet_added(self):
        """공고문이 새로 발급할 서류를 요구하면 보유본 날짜와 함께 찾고, 엑셀에 '⚠새로발급' 탭(11/19)."""
        import json
        import tempfile
        from pathlib import Path

        from openpyxl import Workbook, load_workbook

        from webapp.postaward import REISSUE_SHEET, add_reissue_sheet, reissue_needed

        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "_목록.json").write_text(json.dumps([{"종류": "국세 납세증명서", "발급일": "2022-09-23"}], ensure_ascii=False), encoding="utf-8")
            rows = reissue_needed(["제출서류: 국세 납세 증명서 1부, 법인 등기사항전부증명서 1부"], d)
            self.assertEqual(rows, [("국세 납세증명서", "2022-09-23"), ("법인등기사항전부증명서", "보유본 없음")])
            self.assertEqual(reissue_needed(["사업자등록증 사본"], d), [])
            both = [k for k, _ in reissue_needed(["국세 및 지방세 완납증명서, 4대보험 가입자명부"], d)]
            self.assertEqual(both, ["국세 납세증명서", "지방세 납세증명서", "4대보험 가입증명"])
            g = d / "그리다"  # 그리다 서류 이름은 '(그리다) …'·덧붙임 있음(11/26)
            g.mkdir()
            (g / "_목록.json").write_text(json.dumps([{"종류": "(그리다) 국세 납세증명서", "발급일": "2025-12-11"},
                                                    {"종류": "(그리다) 4대보험 가입증명(고용·산재)", "발급일": "2025-11-03"}], ensure_ascii=False), encoding="utf-8")
            self.assertEqual(reissue_needed(["국세 완납증명서, 4대보험 가입자명부"], g),
                             [("국세 납세증명서", "2025-12-11"), ("4대보험 가입증명", "2025-11-03")])
            wb = Workbook(); wb.active.title = "기본사항"; wb.create_sheet("공문"); wb.save(d / "t.xlsx")
            add_reissue_sheet(d / "t.xlsx", rows)
            add_reissue_sheet(d / "t.xlsx", rows)  # 두 번 넣어도 탭 하나
            names = load_workbook(d / "t.xlsx").sheetnames
            self.assertEqual(names, ["기본사항", REISSUE_SHEET, "공문"])

    def test_start_role_label_formula(self):
        """착수 틀 v1.5 인력 이름표가 수식이면 업무 칸대로 조직도 이름을 보여 줌(11/19)."""
        import tempfile
        from pathlib import Path

        from openpyxl import Workbook

        from webapp.postaward import sheet_todo

        for work, want in (("물품", "3 · 디자인·설계"), ("용역", "3 · 기획")):
            wb = Workbook(); ws = wb.active; ws.title = "기본사항"
            ws["B4"] = work
            ws.cell(26, 1).value = '=IF($B$4="물품","3 · 디자인·설계","3 · 기획")'
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "t.xlsx"; wb.save(p)
                todo, _ = sheet_todo(p, gong=False)
            self.assertTrue(any(t.startswith(want + ":") for t in todo), todo)


if __name__ == "__main__":
    unittest.main()
