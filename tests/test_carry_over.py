"""지난 수집 결과의 공고를 마감 전까지 이어 붙이기 (2026-11-30 사용자 결정)."""
import unittest
from datetime import datetime

from webapp.collect import RESULT_FORMAT, carry_over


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

    def test_closed_prespec_kept_three_weeks_after_posting(self):  # 2026-12-11 사용자
        recent = {**card("P1", "2026-11-25T18:00:00"), "kind": "사전규격", "posted_at": "2026-11-12 10:00:00"}
        old = {**card("P2", "2026-11-12T18:00:00"), "kind": "사전규격", "posted_at": "2026-11-08 10:00:00"}
        bid = {**card("R1", "2026-11-25T18:00:00"), "kind": "본공고", "posted_at": "2026-11-20 10:00:00"}
        self.assertEqual(carry_over(self.prev(recent, old, bid), [], set(), NOW), [recent])

    def test_old_format_not_carried(self):
        prev = self.prev(card("R1", "2026-12-05T18:00:00"), fmt=RESULT_FORMAT - 1)
        self.assertEqual(carry_over(prev, [], set(), NOW), [])


if __name__ == "__main__":
    unittest.main()
