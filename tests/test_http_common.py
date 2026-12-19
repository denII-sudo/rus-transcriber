"""Общие HTTP-помощники страниц: предел словаря токенов (аудит 18.12.2026, A-6/A-8)."""
import unittest

import http_common


class RememberToken(unittest.TestCase):
    def test_size_does_not_grow_past_the_limit(self):
        tokens = {}
        for i in range(10):
            http_common.remember_token(tokens, f"t{i}", {"expires": 100}, 4, now=0)
        self.assertEqual(len(tokens), 4)
        self.assertEqual(list(tokens), ["t6", "t7", "t8", "t9"], "вытесняются самые старые")

    def test_expired_are_removed_when_a_new_one_is_issued(self):
        tokens = {"old": {"expires": 5}, "gone": {"expires": 9}}
        http_common.remember_token(tokens, "new", {"expires": 50}, 10, now=10)
        self.assertEqual(list(tokens), ["new"])

    def test_active_token_is_not_dropped_before_its_term(self):
        tokens = {}
        http_common.remember_token(tokens, "keep", {"expires": 100}, 10, now=0)
        for i in range(8):
            http_common.remember_token(tokens, f"t{i}", {"expires": 100}, 10, now=1)
        self.assertIn("keep", tokens, "пока предел не достигнут, срок не истёк")
        self.assertEqual(list(tokens)[0], "keep")

    def test_expiry_boundary_is_kept_until_strictly_past(self):
        tokens = {"edge": {"expires": 10}}
        http_common.remember_token(tokens, "new", {"expires": 50}, 10, now=10)
        self.assertIn("edge", tokens, "в момент срока токен ещё действует")


if __name__ == "__main__":
    unittest.main()
