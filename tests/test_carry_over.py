"""지난 수집 결과의 공고를 마감 전까지 이어 붙이기 (2026-11-30 사용자 결정)."""
import unittest
from datetime import datetime

from webapp.collect import RESULT_FORMAT, carry_over, carry_over_runs


def card(no, deadline=None, reg=None):
    deadlines = [["자격등록 마감", reg]] if reg else []
    return {"notice_no": no, "key": f"{no}-000", "deadline": deadline, "deadlines": deadlines}


NOW = datetime(2026, 11, 30, 10, 0)


class CarryOverTest(unittest.TestCase):
    def prev(self, *cards, fmt=RESULT_FORMAT):
        return {"format": fmt, "candidates": list(cards)}

    def test_keeps_open_registration_not_seen_again(self):
        old = card("R1", deadline="2026-12-01T18:00:00", reg="2026-12-01T18:00:00")
        self.assertEqual(carry_over(self.prev(old), [], {"R9"}, NOW), [old])

    def test_registration_passed_dropped(self):
        old = card("R1", deadline="2026-11-29T18:00:00", reg="2026-11-29T18:00:00")
        self.assertEqual(carry_over(self.prev(old), [], set(), NOW), [])

    def test_card_deadline_is_the_cutoff(self):
        old = card("R1", deadline="2026-11-29T18:00:00", reg="2026-12-02T18:00:00")
        self.assertEqual(carry_over(self.prev(old), [], set(), NOW), [])

    def test_seen_or_already_present_or_no_deadline_skipped(self):
        prev = self.prev(card("R1", "2026-12-05T18:00:00"), card("R2", "2026-12-05T18:00:00"), card("R3"))
        self.assertEqual(carry_over(prev, [card("R2")], {"R1"}, NOW), [])

    def test_old_format_not_carried(self):
        prev = self.prev(card("R1", "2026-12-05T18:00:00"), fmt=RESULT_FORMAT - 1)
        self.assertEqual(carry_over(prev, [], set(), NOW), [])

    def test_runs_lookback_finds_notice_missing_from_latest(self):
        old = card("R1", "2026-12-05T18:00:00")
        runs = [self.prev(card("R2", "2026-12-05T18:00:00")), self.prev(old, card("R2", "2026-12-05T18:00:00"))]
        got = carry_over_runs(runs, [], set(), NOW)
        self.assertEqual(sorted(c["notice_no"] for c in got), ["R1", "R2"])


if __name__ == "__main__":
    unittest.main()
