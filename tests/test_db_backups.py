import unittest
from datetime import date, datetime, timezone

import db_backups


class RotationTests(unittest.TestCase):
    def test_nine_copies_reference_sequence(self):
        steps = list(range(1, 10))
        cursor = 0
        removed = []
        for number in range(10, 20):
            steps.append(number)
            candidate, cursor, question = db_backups.rotation_candidate(steps, cursor)
            removed.append((candidate, question))
            steps.remove(candidate)
        self.assertEqual(removed, [(2, False), (4, False), (6, False), (8, False),
                                   (10, False), (12, False), (13, True), (14, True),
                                   (15, True), (16, True)])
        self.assertEqual(steps, [1, 3, 5, 7, 9, 11, 17, 18, 19])

    def test_oldest_and_three_latest_are_never_selected(self):
        for limit in range(4, 11):
            steps, cursor = list(range(1, limit + 1)), 0
            for number in range(limit + 1, limit * 7):
                steps.append(number)
                candidate, cursor, _ = db_backups.rotation_candidate(steps, cursor)
                self.assertNotIn(candidate, steps[:1] + steps[-3:])
                steps.remove(candidate)
            self.assertEqual(len(steps), limit)

    def test_verified_anchor_is_not_removed(self):
        candidate, _, _ = db_backups.rotation_candidate([1, 2, 3, 4, 5], verified=[2])
        self.assertIsNone(candidate)

    def test_bad_sequence_rejected(self):
        for steps in ([1, 1, 2], [2, 1], [1, True]):
            with self.assertRaises(ValueError):
                db_backups.rotation_candidate(steps)
        with self.assertRaises(ValueError):
            db_backups.rotation_candidate([1, 2, 3, 4], verified=[9])


class WorkdayTests(unittest.TestCase):
    def test_requires_timezone(self):
        with self.assertRaises(ValueError):
            db_backups.workday(datetime(2026, 11, 29, 4))

    def test_midday_and_offset_are_local(self):
        moment = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
        local = moment.astimezone()
        expected = (local.replace(tzinfo=None) - db_backups.timedelta(hours=4)).date()
        self.assertEqual(db_backups.workday(moment), expected)

    def test_four_am_boundary(self):
        before = datetime(2026, 11, 29, 3, 59, 59).astimezone()
        after = datetime(2026, 11, 29, 4, 0, 0).astimezone()
        self.assertEqual(db_backups.workday(before), date(2026, 11, 28))
        self.assertEqual(db_backups.workday(after), date(2026, 11, 29))


if __name__ == "__main__":
    unittest.main()
