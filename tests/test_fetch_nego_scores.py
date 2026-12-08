"""협상·전시·10억 이상 공고 평가점수 모으기(`scripts/fetch_nego_scores.py`) — 가짜 클라이언트로 확인한다."""

from __future__ import annotations

import csv
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_nego_scores as fn  # noqa: E402

NOTICES = {
    "A": {"bidNtceNo": "A", "bidNtceOrd": "000", "bidNtceNm": "자작나무숲 목재문화체험장 전시연출 및 제작 설치",
          "sucsfbidMthdNm": "협상에의한계약", "asignBdgtAmt": "1200000000", "dminsttNm": "인제군"},
    "B": {"bidNtceNo": "B", "bidNtceOrd": "000", "bidNtceNm": "○○관 전시물 제작", "sucsfbidMthdNm": "적격심사",
          "asignBdgtAmt": "1500000000"},
    "C": {"bidNtceNo": "C", "bidNtceOrd": "000", "bidNtceNm": "○○박물관 상설전시 개편", "sucsfbidMthdNm": "협상에의한계약",
          "presmptPrce": "800000000"},
}
BIDDERS = [
    {"bidNtceNo": "A", "bidNtceOrd": "000", "opengRank": "1", "prcbdrBizno": "1", "prcbdrNm": "가업체", "bidprcAmt": "900000000",
     "bidprcrt": "75", "tchnEvlScr": "60.1", "prceEvlScr": "17.7", "totEvlScr": "77.8", "rmrk": ""},
    {"bidNtceNo": "A", "bidNtceOrd": "000", "opengRank": "3", "prcbdrBizno": "2", "prcbdrNm": "주식회사 지일", "bidprcAmt": "880000000",
     "bidprcrt": "73", "rmrk": "기술평가점수 54.2 입찰가격점수 18.1818 종합평점 72.3818"},
]


class FakeClient:
    def __init__(self):
        self.config = mock.Mock()

    def fetch_all_pages(self, url, op, params, label=""):
        if op in fn.LIST_OPS.values():
            return [{"bidNtceNo": n, "bidNtceOrd": "000", "bidNtceNm": NOTICES[n]["bidNtceNm"], "opengDt": "2025-05-01 11:00"}
                    for n in NOTICES] + [{"bidNtceNo": "Z", "bidNtceNm": "청사 청소 용역"}] if op == fn.LIST_OPS["용역"] else []
        if op in fn.F.BID_NOTICE_OPERATIONS.values():
            row = NOTICES.get(params["bidNtceNo"])
            return [row] if row and op == fn.F.BID_NOTICE_OPERATIONS["용역"] else []
        if op == fn.F.OPENING_BIDDERS_OPERATION:
            return [b for b in BIDDERS if b["bidNtceNo"] == params["bidNtceNo"]]
        return []


class ScoresTest(unittest.TestCase):
    def test_score_from_fields_and_remark(self):
        self.assertEqual(fn.scores_of(BIDDERS[0]), {"tech": 60.1, "price": 17.7, "total": 77.8})
        self.assertEqual(fn.scores_of(BIDDERS[1]), {"tech": 54.2, "price": 18.1818, "total": 72.3818})

    def test_collect_only_negotiation_exhibit_over_1b(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(fn, "service_key", return_value="k"), \
                mock.patch.object(fn, "DataGoKrClient", return_value=FakeClient()), redirect_stdout(io.StringIO()):
            out = Path(tmp) / "nego_scores.jsonl"
            args = ["--from", "2025-05-01", "--to", "2025-05-02", "--sleep", "0", "--out", str(out)]
            self.assertEqual(fn.main(args), 0)
            recs = {json.loads(line)["no"]: json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()}
            self.assertEqual(set(recs), {"A", "B", "C"})
            self.assertEqual(recs["B"]["skip"], "협상 아님")
            self.assertEqual(recs["C"]["skip"], "10억 미만·금액 모름")
            with (Path(tmp) / "협상평가점수.csv").open(encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r["업체명"] for r in rows], ["가업체", "주식회사 지일"])
            self.assertEqual(rows[1]["기술평가점수"], "54.2")
            self.assertEqual(fn.main(args), 0)  # 다시 실행 — 이미 받은 공고는 건너뜀
            self.assertEqual(len(out.read_text(encoding="utf-8").splitlines()), 3)


if __name__ == "__main__":
    unittest.main()
