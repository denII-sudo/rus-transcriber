import unittest

import grouping


class MatchScoresTests(unittest.TestCase):
    def test_threshold_margin_unknown_and_repeated_person(self):
        scores = {
            "first": {"A": 0.8, "B": 0.6},
            "second": {"A": 0.9, "B": 0.6},
            "low": {"A": 0.49},
            "close": {"A": 0.8, "B": 0.75},
            "empty": {},
        }
        self.assertEqual(grouping.match_scores(scores, 0.5, 0.08),
                         {"first": ("A", 0.8), "second": ("A", 0.9)})

    def test_tie_break_and_single_candidate(self):
        self.assertEqual(grouping.match_scores({"tie": {"A": 0.8, "B": 0.8},
                                                "one": {"A": 0.5}}, 0.5, 0),
                         {"tie": ("B", 0.8), "one": ("A", 0.5)})


if __name__ == "__main__":
    unittest.main()
