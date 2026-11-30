"""Устройство кода: новых кругов импорта и обращений к закрытым именам чужих модулей быть не должно.

Нынешнее положение записано в `tools/structure_baseline.json` (исключения); список можно только сокращать.
Если тест красный на настоящем коде — прочитайте сообщение: оно говорит, что исправить. Проверка механизма
идёт на выдуманных модулях во временной папке. В копии без `tools/` тесты пропускаются.
"""
import contextlib
import io
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
AVAILABLE = (TOOLS / "check_structure.py").is_file() and (TOOLS / "structure_baseline.json").is_file()


def _load():
    sys.path.insert(0, str(TOOLS))
    try:
        import check_structure
    finally:
        sys.path.remove(str(TOOLS))
    return check_structure


@unittest.skipUnless(AVAILABLE, "нет tools/check_structure.py или tools/structure_baseline.json (установленная копия)")
class RealCode(unittest.TestCase):
    def test_no_new_cycles_or_private_access(self):
        cs = _load()
        new, stale = cs.compare(cs.analyze(ROOT), cs.load_baseline())
        self.assertEqual([], new, "\n" + "\n".join(new))
        self.assertEqual([], stale, "\n" + "\n".join(stale))


@unittest.skipUnless(AVAILABLE, "нет tools/check_structure.py (установленная копия)")
class Mechanism(unittest.TestCase):
    """Выдуманные модули: проверяем, что проверка ловит то, что должна, и не ловит лишнего."""

    @classmethod
    def setUpClass(cls):
        cls.cs = _load()

    def tree(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, text in files.items():
            (Path(tmp.name) / name).write_text(text, encoding="utf-8")
        return tmp.name

    @staticmethod
    def empty():
        return {"cycle_edges": set(), "private_access": set()}

    def test_one_way_imports_are_fine(self):
        root = self.tree({"a.py": "import b\n", "b.py": "import c\n", "c.py": "X = 1\n"})
        self.assertEqual({"cycle_edges": [], "private_access": []}, self.cs.analyze(root))

    def test_function_level_import_closes_cycle(self):
        root = self.tree({"a.py": "import b\n", "b.py": "def f():\n    from a import g\n"})
        current = self.cs.analyze(root)
        self.assertEqual(["a -> b", "b -> a"], current["cycle_edges"])
        new, stale = self.cs.compare(current, self.empty())
        self.assertEqual(2, len(new))
        self.assertEqual([], stale)
        self.assertIn("круге импортов", new[0])

    def test_new_link_inside_existing_group_is_new(self):
        files = {"a.py": "import b\n", "b.py": "import a\nimport c\n", "c.py": "import a\n"}
        baseline = {"cycle_edges": {"a -> b", "b -> a"}, "private_access": set()}
        new, _ = self.cs.compare(self.cs.analyze(self.tree(files)), baseline)
        self.assertEqual(2, len(new))                    # b -> c и c -> a вошли в круг
        self.assertTrue(any("b -> c" in line for line in new))

    def test_private_access_found_and_alias_followed(self):
        root = self.tree({"a.py": "import b\nimport c as cc\nb._x()\ncc._y\n", "b.py": "", "c.py": ""})
        self.assertEqual(["a.py -> b._x", "a.py -> c._y"], self.cs.analyze(root)["private_access"])

    def test_private_access_ignores_own_module_dunder_and_unimported_names(self):
        root = self.tree({
            "a.py": "import b\nb.__version__\nb.public\nb_._z\nlocal = object()\nlocal._w\n",
            "b.py": "import b as me\nme._own\n",
        })
        self.assertEqual([], self.cs.analyze(root)["private_access"])

    def test_private_access_is_new_and_has_fix_hint(self):
        root = self.tree({"a.py": "import b\nb._x()\n", "b.py": ""})
        new, _ = self.cs.compare(self.cs.analyze(root), self.empty())
        self.assertEqual(1, len(new))
        self.assertIn("a.py -> b._x", new[0])
        self.assertIn("публичн", new[0])

    def test_stale_baseline_line_fails(self):
        root = self.tree({"a.py": "import b\n", "b.py": ""})
        baseline = {"cycle_edges": {"a -> b", "b -> a"}, "private_access": {"a.py -> b._x"}}
        new, stale = self.cs.compare(self.cs.analyze(root), baseline)
        self.assertEqual([], new)
        self.assertEqual(3, len(stale))
        self.assertTrue(all("Удалите" in line for line in stale))

    def test_main_exit_codes(self):
        root = self.tree({"a.py": "import b\nb._x()\n", "b.py": ""})
        baseline = Path(root) / "baseline.json"
        baseline.write_text('{"cycle_edges": [], "private_access": []}\n', encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(1, self.cs.main(["--root", root, "--baseline", str(baseline)]))
            baseline.write_text('{"cycle_edges": [], "private_access": ["a.py -> b._x"]}\n', encoding="utf-8")
            self.assertEqual(0, self.cs.main(["--root", root, "--baseline", str(baseline)]))


if __name__ == "__main__":
    unittest.main()
