"""Рубрикатор ночных наборов (tests/suite_split.json): полнота и строгость деления.

Средовой набор («среда/установщик») задаётся только явным списком модулей и префиксов; любой другой модуль,
в том числе новый, идёт в функциональный. Проверки механизма идут на выдуманных наборах, настоящий рубрикатор
сверяется с настоящим списком модулей (`run_parallel.list_modules`).
"""
import json
import unittest
from pathlib import Path

import run_parallel as rp

TESTS = Path(__file__).resolve().parent
RUBRIC = TESTS / "suite_split.json"


class RealSuiteSplit(unittest.TestCase):
    def setUp(self):
        self.modules = rp.list_modules(TESTS)
        self.rubric = rp.load_suite_split(RUBRIC)
        self.split = rp.split_modules(self.modules, self.rubric)

    def test_both_sets_cover_every_module_exactly_once(self):
        self.assertEqual(rp.verify_split(self.modules, self.split, self.rubric["modules"]), [])
        both = self.split["functional"] + self.split["environment"]
        self.assertEqual(sorted(both), self.modules)
        self.assertEqual(len(both), len(set(both)))

    def test_environment_set_is_not_empty_and_holds_the_installer_and_acceptance(self):
        self.assertTrue(self.split["environment"])
        for name in ("test_p6_acceptance", "test_install_layout"):
            self.assertIn(name, self.split["environment"], name)

    def test_a_new_module_is_functional_by_default(self):
        split = rp.split_modules(["test_brand_new"], self.rubric)
        self.assertEqual(split, {"functional": ["test_brand_new"], "environment": []})

    def test_the_rubric_file_is_readable_json_with_only_names_and_prefixes(self):
        data = json.loads(RUBRIC.read_text(encoding="utf-8"))
        self.assertEqual(sorted(data["environment"]), ["modules", "prefixes"])
        self.assertTrue(all(isinstance(m, str) and m for m in data["environment"]["modules"]))
        self.assertTrue(all(isinstance(p, str) and p for p in data["environment"]["prefixes"]))


class CompletenessCheck(unittest.TestCase):
    """Сам механизм сверки: потерянный модуль и пустой средовой набор должны быть замечены (мутации)."""

    def setUp(self):
        self.modules = ["test_a", "test_b", "test_c"]
        self.split = {"functional": ["test_a", "test_b"], "environment": ["test_c"]}

    def test_a_complete_split_has_no_problems(self):
        self.assertEqual(rp.verify_split(self.modules, self.split), [])

    def test_a_module_lost_from_both_sets_is_caught(self):
        lost = {"functional": ["test_a"], "environment": ["test_c"]}
        self.assertIn("модуль test_b не попал ни в один набор", rp.verify_split(self.modules, lost))

    def test_an_empty_environment_set_is_caught(self):
        empty = {"functional": list(self.modules), "environment": []}
        self.assertIn("набор environment пуст", rp.verify_split(self.modules, empty))

    def test_a_module_in_both_sets_is_caught(self):
        twice = {"functional": ["test_a", "test_b"], "environment": ["test_b", "test_c"]}
        self.assertIn("модуль test_b в нескольких наборах: ['functional', 'environment']",
                      rp.verify_split(self.modules, twice))

    def test_a_module_outside_the_suite_is_caught(self):
        extra = {"functional": ["test_a", "test_b"], "environment": ["test_c", "test_z"]}
        self.assertIn("в наборах есть модуль test_z, которого нет в наборе тестов",
                      rp.verify_split(self.modules, extra))


if __name__ == "__main__":
    unittest.main()
