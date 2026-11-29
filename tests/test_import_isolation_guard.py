"""Страж изоляции импорта (Ш-0в): модуль тестов, загружающий программу, обязан задать временную папку данных
ДО этого импорта.

Случай 25.11.2026: `tests/test_always_layer.py` импортировал `hypotheses`, `paths` и т. д. до того, как задал
`RUS_TRANSCRIBER_DATA`. PR прошёл: запускатель `tests/run_parallel.py` сам задаёт переменную каждой группе.
Красным стал только последовательный прогон `main` (`unittest discover` одним процессом), где
`test_data_safety.test_tests_run_in_temp_data_dir` увидел папку данных не во временной папке: `main` был красным
52 минуты (исправлено 410d16c). Этот страж ловит такое на PR, чтением исходников.

Правило «модуль импортирует программу». Программа — модули корня репозитория, а также `lab/` и `tools/`, которые
сами (по цепочке импортов верхнего уровня) тянут `paths`: от этого модуля зависит папка данных. Тестовый модуль
«загружает программу», если

  * на его верхнем уровне (включая `if`/`try`/`with`, но не тела функций и классов) стоит `import`/`from … import`
    такого модуля; либо
  * то же внутри функции, класса или `mock.patch("модуль.имя")`, `importlib.import_module("модуль")`,
    `__import__("модуль")` — это загрузка «лениво», при запуске теста: изоляция нужна и тут, потому что
    модуль можно запустить одним, без других тестов; либо
  * он импортирует другой модуль каталога `tests/`, который сам загружает программу, не задав папку данных
    (например, `db_record`).

Модуль «задаёт папку данных», если верхним уровнем его исходника выполняется оператор со строкой
`"RUS_TRANSCRIBER_DATA"` (присваивание `os.environ[...]`, `setdefault`, `update`; тела функций не считаются), либо
он импортирует тестовый модуль, который так делает («общий помощник»: `import test_overlap_unmeasured` — первым).

Нарушение: загрузка на верхнем уровне раньше задания (по номеру строки), либо ленивая загрузка в модуле,
который на верхнем уровне не задаёт папку вовсе. Модули без загрузки программы (читают исходники, запускают
процессы, работают только с `tempfile`) страж не касается. Служебные модули `tests/` без префикса `test_`
(`db_record`, `migrated_record`…) отдельно не проверяются, потому что сами не запускаются: их проверяют те, кто их
импортирует.

Что страж НЕ видит: загрузку через `getattr`/вычисляемые имена, `importlib` с неконстантным именем, программу,
которую подмодуль подгружает лениво внутри функции, импорт в других каталогах, а также то, что оператор
с `"RUS_TRANSCRIBER_DATA"` задаёт именно временную папку (это проверяет `test_data_safety`).

Список ALLOWED — храповик и долг на 29.11.2026: модули, которые не следуют правилу, но проходят на `main`, потому
что полагаются на порядок загрузки (раньше по алфавиту папку данных задаёт цепочка test_agent_conspect_quote_marks →
test_overlap_unmeasured) или на запускатель `run_parallel.py`. Список заморожен: новый модуль с нарушением роняет
тест (в этом цель стража); запись, с которой нарушения уже нет, тоже роняет тест («уберите из ALLOWED») — список
только сокращается. Чинить записи надо отдельными PR, пачками, в тихое окно (правка начала файла задевает файлы,
которые правят параллельные PR), через один общий помощник в tests/, а не копированием блока в каждый модуль.
Только чтение исходников (ast, без импорта paths, core, server)."""
import ast
import functools
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
SELF = Path(__file__).resolve()
ENV_NAME = "RUS_TRANSCRIBER_DATA"
PROGRAM_DIRS = (ROOT, ROOT / "lab", ROOT / "tools")
_PATCH_NAMES = {"patch"}

R_TOP = ("импорт программы на верхнем уровне без своего блока: в прогоне одним процессом папку данных "
         "задаёт модуль, загруженный раньше (test_agent_conspect_quote_marks → test_overlap_unmeasured), в PR — "
         "запускатель; один (python -m unittest tests.<модуль>) модуль не изолирован")
R_HELPER = ("импортирует служебный модуль db_record (он грузит paths) без своего блока; те же условия, что у R_TOP")
R_LAZY = ("программа грузится внутри теста, на верхнем уровне папка данных не задана; безопасно, пока модуль "
          "идёт после тех, что задали её, или под запускателем")

# Долг на 29.11.2026 (решение Архитектора №3: сейчас не чинить). Только сокращается; чинить пачками отдельными
# PR через общий помощник, не копией блока.
ALLOWED = {
    "test_backup_damaged": R_TOP,
    "test_check_before_write": R_TOP,
    "test_cloud_consent": R_TOP,
    "test_conflict_diagnostics": R_TOP,
    "test_conflict_replace": R_TOP,
    "test_conflict_write_guard": R_TOP,
    "test_conspect_content_staleness": R_TOP,
    "test_core_split": R_TOP,
    "test_edit_span_author": R_TOP,
    "test_hotspots": R_TOP,
    "test_hypotheses_save": R_TOP,
    "test_l4a_new_records_db_only": R_TOP,
    "test_leftovers": R_TOP,
    "test_legacy_speaker_review": R_TOP,
    "test_long_parts": R_TOP,
    "test_new_install_store": R_TOP,
    "test_p3_workflow": R_TOP,
    "test_p5_screen": R_TOP,
    "test_p6_acceptance": R_TOP,
    "test_precise_doubts": R_TOP,
    "test_quote_repair": R_TOP,
    "test_quote_slots": R_TOP,
    "test_quotes_one_by_one": R_TOP,
    "test_recordings": R_TOP,
    "test_review_page_port": R_TOP,
    "test_run_words_golden": R_TOP,
    "test_screen_port": R_TOP,
    "test_screen_quote_marks": R_TOP,
    "test_screen_small_fixes": R_TOP,
    "test_sections_contract": R_TOP,
    "test_speaker_hints": R_TOP,
    "test_stage5_status": R_TOP,
    "test_stage5_whisper_fallback": R_TOP,
    "test_stage6_identity_contract": R_TOP,
    "test_stage6_write_recovery": R_TOP,
    "test_storage_live_reader": R_TOP,
    "test_storage_readonly_side_files": R_TOP,
    "test_storage_switch": R_TOP,
    "test_voice_auto_learn": R_TOP,
    "test_voice_fingerprints_quality": R_TOP,
    "test_voice_profile_compat": R_TOP,
    "test_voice_sqlite": R_TOP,
    "test_voice_worker_update": R_TOP,
    "test_whisper_ct2": R_TOP,
    "test_workflow_transitions": R_TOP,
    "test_write_outcomes": R_TOP,
    "test_stage5_listening": R_HELPER,
    "test_voice_selection": R_HELPER,
    "test_buildinfo": R_LAZY,
    "test_conspect_header": R_LAZY,
    "test_lab_analyze": R_LAZY,
    "test_lab_experiment": R_LAZY,
    "test_p4_provider": R_LAZY,
}


# ---------------------------------------------------------------------------------------------------------------
# Разбор исходника
# ---------------------------------------------------------------------------------------------------------------

def _stems(directory):
    if not directory.is_dir():
        return set()
    return {p.stem for p in directory.glob("*.py")}


def _is_def(node):
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda))


def _child_blocks(node):
    for field in ("body", "orelse", "finalbody"):
        block = getattr(node, field, None)
        if isinstance(block, list):
            yield block
    for handler in getattr(node, "handlers", ()):
        yield handler.body
    for case in getattr(node, "cases", ()):
        yield case.body


def _walk_toplevel(statements):
    """Операторы верхнего уровня модуля, в том числе внутри if/try/with/for, но без тел функций и классов."""
    for node in statements:
        yield node
        if not _is_def(node):
            for block in _child_blocks(node):
                yield from _walk_toplevel(block)


def _own_nodes(node):
    """Все узлы оператора без тел вложенных функций и классов (но с их декораторами и значениями по умолчанию)."""
    stack = [node]
    while stack:
        cur = stack.pop()
        yield cur
        for child in ast.iter_child_nodes(cur):
            if _is_def(child):
                stack.extend(child.decorator_list)
                args = getattr(child, "args", None)
                if args is not None:
                    stack.extend(args.defaults)
                    stack.extend(d for d in args.kw_defaults if d is not None)
                continue
            stack.append(child)


def _imported_names(node):
    """Имена первых компонентов модулей, которые загружает узел (import, import_module, __import__, patch)."""
    if isinstance(node, ast.Import):
        return [a.name.split(".")[0] for a in node.names]
    if isinstance(node, ast.ImportFrom):
        if node.level == 0 and node.module:
            return [node.module.split(".")[0]]
        return []
    if isinstance(node, ast.Call):
        func = node.func
        fname = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        first = node.args[0] if node.args else None
        if isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value:
            if fname in ("import_module", "__import__"):
                return [first.value.split(".")[0]]
            if fname in _PATCH_NAMES:
                return [first.value.split(".")[0]]
    return []


def scan(source):
    """Что делает модуль: {'env': [строки верхнего уровня с RUS_TRANSCRIBER_DATA],
    'top': [(строка, имя)] — загрузки на верхнем уровне, 'lazy': [(строка, имя)] — загрузки внутри функций/классов}."""
    tree = ast.parse(source)
    env, top, lazy = [], [], []
    toplevel = list(_walk_toplevel(tree.body))
    top_ids = set()
    for stmt in toplevel:
        if _is_def(stmt):
            continue
        for node in _own_nodes(stmt):
            top_ids.add(id(node))
            if isinstance(node, ast.Constant) and node.value == ENV_NAME:
                env.append(getattr(stmt, "lineno", node.lineno))
            for name in _imported_names(node):
                top.append((node.lineno, name))
    for node in ast.walk(tree):
        if id(node) in top_ids:
            continue
        for name in _imported_names(node):
            lazy.append((node.lineno, name))
    return {"env": sorted(set(env)), "top": sorted(top), "lazy": sorted(lazy)}


# ---------------------------------------------------------------------------------------------------------------
# Какие модули тянут paths
# ---------------------------------------------------------------------------------------------------------------

def program_modules(root_dirs=PROGRAM_DIRS):
    """{стем: множество стемов, которые модуль импортирует на верхнем уровне} по корню, lab/ и tools/."""
    names = set()
    for d in root_dirs:
        names |= _stems(d)
    graph = {}
    for d in root_dirs:
        if not d.is_dir():
            continue
        for path in d.glob("*.py"):
            try:
                info = scan(path.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError):
                continue
            deps = {name for _line, name in info["top"] if name in names and name != path.stem}
            graph.setdefault(path.stem, set()).update(deps)
    return graph


def touches_paths(graph):
    """Модули, чья загрузка по цепочке верхних импортов загружает `paths` (в том числе сам `paths`)."""
    memo = {}

    def reach(name, seen):
        if name in memo:
            return memo[name]
        if name == "paths":
            return True
        if name in seen:
            return False
        seen = seen | {name}
        res = any(reach(dep, seen) for dep in graph.get(name, ()))
        memo[name] = res
        return res

    return {name for name in graph if reach(name, frozenset())} | ({"paths"} if "paths" in graph else set())


# ---------------------------------------------------------------------------------------------------------------
# Проверка модулей tests/
# ---------------------------------------------------------------------------------------------------------------

def analyse(sources, program):
    """sources — {стем тестового модуля: исходник}; program — множество стемов программы, тянущих paths.
    Возвращает {стем: {'violations': [описание…], 'sets_env': bool, 'exposes': bool}}.
    exposes — загрузка программы на верхнем уровне до задания папки (для служебных модулей: вина импортёра)."""
    scans = {name: scan(src) for name, src in sources.items()}
    result = {}
    in_progress = set()

    def sets_env(name):
        return bool(scans[name]["env"])

    def resolve(name):
        if name in result:
            return result[name]
        if name in in_progress:          # цикл импортов: считаем модуль безопасным, не зацикливаемся
            return {"violations": [], "sets_env": sets_env(name), "exposes": False}
        in_progress.add(name)
        info = scans[name]
        # события верхнего уровня: (строка, 'env'|'load', описание)
        events = [(line, "env", ENV_NAME) for line in info["env"]]
        lazy_loads = []
        for line, mod in info["top"]:
            kind = _kind(mod)
            if kind:
                events.append((line, kind[0], kind[1]))
        for line, mod in info["lazy"]:
            kind = _kind(mod)
            if kind and kind[0] == "load":
                lazy_loads.append((line, kind[1]))
            elif kind and kind[0] == "env":
                pass
        events.sort(key=lambda e: (e[0], 0 if e[1] == "env" else 1))
        violations = []
        first_env = next((e[0] for e in events if e[1] == "env"), None)
        for line, kind, what in events:
            if kind == "load" and (first_env is None or line < first_env):
                violations.append(f"строка {line}: загрузка {what} до задания {ENV_NAME}")
                break
        if first_env is None:
            for line, what in lazy_loads:
                violations.append(f"строка {line}: ленивая загрузка {what}, а {ENV_NAME} на верхнем уровне не задан")
                break
        # служебный модуль без префикса test_ сам не запускается: его вина — вина тех, кто его импортирует
        exposes = any(kind == "load" and (first_env is None or line < first_env) for line, kind, _w in events)
        result[name] = {"violations": violations, "sets_env": sets_env(name), "exposes": exposes}
        in_progress.discard(name)
        return result[name]

    def _kind(mod):
        if mod in program:
            return ("load", mod)
        if mod in sources and mod != "":
            sub = resolve(mod)
            if sub["exposes"]:
                return ("load", f"{mod} (он грузит программу без папки данных)")
            if sub["sets_env"]:
                return ("env", mod)
        return None

    for name in sources:
        resolve(name)
    return result


def tests_sources(tests_dir=TESTS):
    out = {}
    for path in sorted(tests_dir.glob("*.py")):
        if path.resolve() == SELF or path.name == "__init__.py":
            continue
        try:
            out[path.stem] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return out


@functools.lru_cache(maxsize=1)
def violators():
    """{стем тестового модуля (test_*): первое нарушение} для модулей, которые запускаются сами."""
    program = touches_paths(program_modules())
    found = analyse(tests_sources(), program)
    return {name: info["violations"][0] for name, info in found.items()
            if name.startswith("test_") and info["violations"]}


# ---------------------------------------------------------------------------------------------------------------
# Тесты
# ---------------------------------------------------------------------------------------------------------------

PROGRAM = {"paths", "core", "hypotheses", "freeform"}

# Начало tests/test_always_layer.py до коммита 410d16c (25.11.2026): программа импортируется без папки данных.
OLD_ALWAYS_LAYER = '''"""test_always_layer как был до 410d16c."""
import hashlib
import json
import re
import unittest
import uuid
from pathlib import Path
from unittest import mock

import numpy as np

import hypotheses
import hypstore
import paths
'''
FIXED_ALWAYS_LAYER = '''"""исправленный вид."""
import atexit
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

if "paths" not in sys.modules:
    os.environ["RUS_TRANSCRIBER_DATA"] = tempfile.mkdtemp(prefix="rt-always-data-")
    atexit.register(shutil.rmtree, os.environ["RUS_TRANSCRIBER_DATA"], ignore_errors=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import hypotheses
import paths
'''


def _check(sources, program=PROGRAM):
    found = analyse(sources, program)
    return {n: i["violations"] for n, i in found.items() if i["violations"]}


class DetectorOnSyntheticModules(unittest.TestCase):
    def test_case_of_25_11_is_red_and_fix_is_green(self):
        bad = _check({"test_always_layer": OLD_ALWAYS_LAYER})
        self.assertIn("test_always_layer", bad)
        self.assertIn("hypotheses", bad["test_always_layer"][0])
        self.assertEqual(_check({"test_always_layer": FIXED_ALWAYS_LAYER}), {})

    def test_env_after_first_import_is_a_violation(self):
        src = "import os\nimport paths\nos.environ['RUS_TRANSCRIBER_DATA'] = 'x'\n"
        self.assertIn("test_a", _check({"test_a": src}))

    def test_setdefault_and_update_before_import_are_fine(self):
        for body in ("os.environ.setdefault('RUS_TRANSCRIBER_DATA', d)\n",
                     "os.environ.update({'RUS_TRANSCRIBER_DATA': d})\n"):
            src = "import os\nd = '1'\n" + body + "import core\n"
            self.assertEqual(_check({"test_a": src}), {}, body)

    def test_env_inside_function_does_not_count(self):
        src = "import os\ndef setup():\n    os.environ['RUS_TRANSCRIBER_DATA'] = 'x'\nimport core\n"
        self.assertIn("test_a", _check({"test_a": src}))

    def test_import_in_try_or_if_at_top_level_counts(self):
        src = "try:\n    import core\nexcept ImportError:\n    core = None\nimport os\nos.environ['RUS_TRANSCRIBER_DATA']='x'\n"
        self.assertIn("test_a", _check({"test_a": src}))

    def test_lazy_import_needs_env_somewhere_at_top_level(self):
        lazy = "import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        import freeform\n"
        self.assertIn("test_a", _check({"test_a": lazy}))
        ok = "import os\nos.environ['RUS_TRANSCRIBER_DATA'] = 'x'\n" + lazy.split("\n", 1)[1]
        self.assertEqual(_check({"test_a": ok}), {})

    def test_lazy_patch_and_import_module_count(self):
        for call in ("mock.patch('core.run')", "importlib.import_module('server')", "__import__('paths')"):
            src = (f"import unittest\nfrom unittest import mock\nimport importlib\nclass T(unittest.TestCase):\n"
                   f"    def test_x(self):\n        {call}\n")
            program = PROGRAM | {"server"}
            self.assertIn("test_a", _check({"test_a": src}, program), call)

    def test_modules_without_program_are_not_touched(self):
        src = ("import ast\nimport json\nimport tempfile\nimport unittest\nfrom pathlib import Path\n"
               "import words\nclass T(unittest.TestCase):\n    def test_x(self):\n        import re\n        s = 'core'\n")
        self.assertEqual(_check({"test_a": src}), {})
        # строка с именем программы, комментарий и докстрока — не импорт
        src2 = '"""import core"""\n# import paths\nx = "import core"\n'
        self.assertEqual(_check({"test_b": src2}), {})

    def test_shared_helper_that_sets_env_protects_the_importer(self):
        helper = "import os\nos.environ['RUS_TRANSCRIBER_DATA'] = 'x'\nimport core\n"
        good = "import test_helper\nimport core\n"
        bad = "import core\nimport test_helper\n"
        self.assertEqual(_check({"test_helper": helper, "test_a": good}), {})
        self.assertIn("test_a", _check({"test_helper": helper, "test_a": bad}))

    def test_helper_that_loads_program_without_env_exposes_importer(self):
        helper = "import paths\n"                       # служебный модуль без папки данных (вроде db_record)
        a = "import os\nos.environ['RUS_TRANSCRIBER_DATA']='x'\nimport helper\n"
        b = "import helper\n"
        self.assertEqual(_check({"helper": helper, "test_a": a}).get("test_a"), None)
        self.assertIn("test_b", _check({"helper": helper, "test_b": b}))

    def test_import_cycle_does_not_hang(self):
        res = _check({"test_a": "import test_b\n", "test_b": "import test_a\nimport core\n"})
        self.assertIn("test_b", res)

    def test_touches_paths_is_transitive(self):
        graph = {"paths": set(), "core": {"paths"}, "server": {"core"}, "words": set(), "freeform": {"words"}}
        self.assertEqual(touches_paths(graph), {"paths", "core", "server"})


class RealRepository(unittest.TestCase):
    def test_paths_is_found_in_program(self):
        self.assertIn("paths", touches_paths(program_modules()))
        self.assertIn("core", touches_paths(program_modules()))

    def test_every_test_module_sets_data_dir_before_loading_the_program(self):
        found = violators()
        new = {n: why for n, why in found.items() if n not in ALLOWED}
        self.assertFalse(new, "модуль тестов загружает программу до задания RUS_TRANSCRIBER_DATA "
                              "(случай 25.11.2026, tests/test_always_layer.py). Задайте временную папку данных "
                              "до первого импорта программы (блок как в tests/test_always_layer.py) или "
                              f"импортируйте общий помощник первым:\n{new}")

    def test_allowed_list_has_no_stale_entries(self):
        found = violators()
        stale = sorted(n for n in ALLOWED if n not in found)
        self.assertFalse(stale, f"в ALLOWED нет нарушения — уберите записи из списка: {stale}")


if __name__ == "__main__":
    unittest.main()
