"""Параллельный запуск набора тестов: модули делятся на группы (до 4 параллельных слотов), каждый модуль идёт
своим процессом unittest, а модули одной группы — по очереди.

Запуск из корня клона (или откуда угодно: путь к репозиторию берётся от этого файла):

    python -B tests/run_parallel.py            # N = min(4, число ядер) групп
    python -B tests/run_parallel.py -v         # подробный вывод, строки модулей с метками g1 … g4
    python -B tests/run_parallel.py --shuffle  # случайный порядок модулей внутри групп (состав групп прежний); seed печатается
    python -B tests/run_parallel.py --shuffle 12345   # повторить тот же порядок
    python -B tests/run_parallel.py --sequential      # прежний путь: один процесс, `unittest discover -s tests`

Что гарантирует запуск (иначе итог — FAILED и код выхода 1):
  * каждый модуль набора попал ровно в одну группу (сверка до запуска);
  * список модулей и число тестов каждого модуля совпали с тем, что находит `discover` (отдельный процесс);
  * у каждого модуля есть итоговая строка unittest (убитый, зависший или вылетевший модуль — отказ);
  * дерево репозитория после запуска то же, что до него (`git status --porcelain --ignored`); без Git (установленная
    копия) эту сверку выполнить нельзя: об этом печатается одна строка «предупреждение: …», код выхода не меняется.
Остаток файлов во временной папке модуля — предупреждение (`--strict-tmp` делает его отказом).

У каждого модуля свои каталоги `data` и `tmp` в его песочнице: `RUS_TRANSCRIBER_DATA`, `TEMP`, `TMP`, а также кэши
моделей `HF_HOME` и `TORCH_HOME` (тесты не видят кэш установленной программы). Успешный запуск песочницу модуля убирает;
неудачный, исключение или Ctrl-C (процессы при этом убиваются) оставляют её; корень песочниц печатается последней
строкой итога.
Модуль с ненулевым кодом выхода считается упавшим, даже если unittest напечатал OK.
Переменные окружения, патчи и модульные кэши между модулями не делятся (разные процессы); общее вне процесса
(порты, файлы, git) разобрано в аудите плана ускорения тестов; для git задано GIT_OPTIONAL_LOCKS=0.

Имя файла не подходит под `test*.py`, поэтому `discover` его не подхватывает. Таблица длительностей модулей —
`tests/parallel_durations.json` (только для баланса: устаревшая таблица портит скорость, не результат);
обновить: `--update-table` (после прогона; при упавшей группе или модуле таблица не пишется) или `--table-from ЖУРНАЛ`
(из сохранённого вывода с `--durations`).


`--plan` печатает раскладку и ожидаемую нагрузку групп, ничего не запуская.

Для частых полных прогонов после больших правок (одна команда, без обёрток):

    python -B tests/run_parallel.py --sandbox --durations-out durations.txt   # новая песочница, секунды по тестам в файл
    python -B tests/run_parallel.py --sandbox --rerun-failed ПЕСОЧНИЦА/last-failed.txt   # повторить только упавшее
    python -B tests/run_parallel.py --sandbox --changed origin/main           # первый круг по диффу; приёмка — полный прогон

`--sandbox [КОРЕНЬ]` — корень прогона создаётся новым в КОРНЕ (по умолчанию во временной папке системы) с `data/` и
`tmp/`; результат песочницы тот же (убирается после успеха, остаётся после неудачи, путь печатается). `last-failed.txt`
(упавшие модули, по одному в строке) пишется в песочницу при любой неудаче. `--durations-out ФАЙЛ` пишет секунды по
тестам независимо от `-v`. Каждый модуль по завершении печатает строку с числом тестов, секундами и остатком групп.
`--modules-file ФАЙЛ` запускает только названные модули (по одному в строке; выборка PR — `tests/select_tests.py`).
`--suite functional|environment` запускает один набор из рубрикатора `tests/suite_split.json` (среда и установщик —
только явным списком и префиксами, остальное функциональное); ночной контроль CI идёт обоими наборами.
Сверка с `discover` при этом прежняя: весь список модулей и число тестов каждого запущенного модуля.

`--module-timeout СЕК` (по умолчанию 900, 0 — без предела) ограничивает каждый модуль отдельно: модуль идёт своим
процессом с `faulthandler`, и зависший убивается с дампом стека, а остальные модули группы продолжаются. Таймер
модуля не длиннее остатка до общего срока группы (`--timeout`): дамп успевает напечататься раньше жёсткого убийства,
после общего срока новые модули не запускаются, а модуль с урезанным таймером по таймауту заканчивает очередь группы.
`--flaky-list ФАЙЛ` (по умолчанию `tests/flaky_modules.json`) повторяет модуль из списка один раз после падения:
прошёл — прогон зелёный с пометкой «повтор после флейка: … прошёл», упал снова — красный. Список — JSON
`{"modules": [...]}` или список строк; нет файла — повторов нет.
"""
import argparse
import fnmatch
import json
import os
import random
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent
PATTERN = "test*.py"                  # как у `unittest discover` по умолчанию
MAX_JOBS = 4
GROUP_TIMEOUT = 900                   # секунд на группу; предел CI — 20 минут на всё задание
MODULE_TIMEOUT = 900                  # секунд на модуль внутри группы; зависший модуль убивается с дампом стека
KILL_GRACE = 5                        # запас после общего срока: таймер модуля должен успеть напечатать дамп стека
FLAKY_FILE = "flaky_modules.json"      # список модулей для одного повтора после падения (рядом с этим файлом)
SUITE_FILE = "suite_split.json"        # рубрикатор наборов «функциональный» и «среда/установщик» (рядом с этим файлом)
SUITES = ("functional", "environment")
SUMMARY_RAN = re.compile(r"^Ran (\d+) tests? in ([\d.]+)s\s*$", re.M)
SUMMARY_STATUS = re.compile(r"^(OK|FAILED)(?: \((.*)\))?\s*$", re.M)
# класс или модуль, пропущенный целиком (SkipTest в setUpClass/setUpModule): unittest не засчитывает их тесты в «Ran»
SETUP_SKIPPED = re.compile(r"(setUpClass|setUpModule) \(([\w.]+)\) \.\.\. skipped")
DURATION_LINE = re.compile(r"(?:^|\s)(\d+\.\d+)s\s+\S+ \(([\w.]+)\)\s*$", re.M)
DATA_SUBDIR = "data"                  # папка данных модуля внутри его TEMP
TIMEOUT_MARK = "Timeout ("

# Один модуль в своём процессе: предел времени ставится до загрузки (импорт, фикстуры, тесты) и по превышении
# faulthandler печатает стек и завершает процесс (exit=True). Аргументы: предел модуля в секундах (0 — без
# предела), печатать длительности (1/0), имя модуля.
MODULE_CODE = r'''
import faulthandler, runpy, sys
timeout = float(sys.argv[1])
durations = int(sys.argv[2])
name = sys.argv[3]
if timeout > 0:
    faulthandler.dump_traceback_later(timeout, repeat=False, exit=True)
sys.argv = ["unittest", "-v", name] + (["--durations", "0"] if durations else [])
runpy.run_module("unittest", run_name="__main__")
'''


def default_jobs():
    if sys.platform == "linux":
        if str(REPO) not in sys.path:
            sys.path.insert(0, str(REPO))
        from resource_limits import cpu_budget
        return min(MAX_JOBS, cpu_budget()["effective"])
    return min(MAX_JOBS, os.cpu_count() or 1)

# ---------- модули и раскладка ----------

def list_modules(tests_dir):
    """Имена модулей набора — как их находит `discover -s tests` (файлы test*.py в корне папки)."""
    tests_dir = Path(tests_dir)
    for sub in tests_dir.iterdir():
        if sub.is_dir() and (sub / "__init__.py").exists():
            raise SystemExit(f"в {tests_dir.name}/ есть пакет {sub.name}: запускатель его не поддерживает")
    return sorted(p.stem for p in tests_dir.iterdir()
                  if p.is_file() and p.suffix == ".py" and fnmatch.fnmatch(p.name, PATTERN))


def _read_table(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _seconds(section):
    return {k: float(v) for k, v in (section or {}).items() if isinstance(v, (int, float))}


def load_table(path):
    """-> (секунды по модулям, списки модулей, которые держать в одной группе)."""
    data = _read_table(path)
    return _seconds(data.get("modules")), [list(g) for g in (data.get("together") or []) if isinstance(g, list)]


def load_flaky(path):
    """Модули для одного повтора после падения: JSON {"modules": [...]} или список строк.

    Нет файла или он испорчен — пусто (повтор просто не включается): обычный прогон из-за этого не падает."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if isinstance(data, dict):
        data = data.get("modules") or []
    if not isinstance(data, list):
        return set()
    return {m for m in data if isinstance(m, str) and m}


def load_suite_split(path):
    """Рубрикатор наборов: {"modules": [...], "prefixes": [...]} средового набора (среда и установщик).

    Нет файла или он испорчен — пустой рубрикатор (весь набор функциональный): обычный прогон из-за этого не падает.
    Средовой набор задаётся только явно, именем модуля или префиксом имени; всё остальное, в том числе новый модуль,
    идёт в функциональный."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"modules": [], "prefixes": []}
    env = data.get("environment") if isinstance(data, dict) else None
    if not isinstance(env, dict):
        return {"modules": [], "prefixes": []}
    names = [m for m in (env.get("modules") or []) if isinstance(m, str) and m]
    prefixes = [p for p in (env.get("prefixes") or []) if isinstance(p, str) and p]
    return {"modules": names, "prefixes": prefixes}


def split_modules(modules, rubric):
    """-> {"functional": [...], "environment": [...]}: средовой набор по имени или префиксу рубрикатора."""
    named = set(rubric["modules"])
    prefixes = tuple(rubric["prefixes"])
    environment = sorted(m for m in modules if m in named or m.startswith(prefixes))
    chosen = set(environment)
    return {"functional": [m for m in modules if m not in chosen], "environment": environment}


def verify_split(modules, split, rubric=()):
    """Сверка наборов с полным списком модулей. -> список замечаний (пустой — всё верно).

    Каждый модуль ровно в одном наборе, ни одного лишнего, ни один набор не пуст; точное имя рубрикатора,
    которого больше нет в наборе тестов, — тоже замечание (иначе оно молча пропало бы из обоих наборов)."""
    problems = []
    seen = {}
    for name, part in split.items():
        for m in part:
            seen.setdefault(m, []).append(name)
    for m in modules:
        if m not in seen:
            problems.append(f"модуль {m} не попал ни в один набор")
        elif len(seen[m]) > 1:
            problems.append(f"модуль {m} в нескольких наборах: {seen[m]}")
    for m in seen:
        if m not in modules:
            problems.append(f"в наборах есть модуль {m}, которого нет в наборе тестов")
    for name, part in split.items():
        if not part:
            problems.append(f"набор {name} пуст")
    for m in rubric:
        if m not in modules:
            problems.append(f"рубрикатор называет модуль {m}, которого нет в наборе тестов")
    return problems


def plan_groups(modules, seconds, jobs, together=(), seed=None):
    """Делит модули на группы по ожидаемому времени; пустые группы исключаются.

    Сначала каждый кусок идёт в самую лёгкую группу, затем переносы и обмены уменьшают перекос.
    Seed меняет порядок модулей внутри групп, а состав групп остаётся детерминированным."""
    known = [seconds[m] for m in modules if m in seconds]
    default = (sum(known) / len(known)) if known else 1.0
    now = {m: seconds.get(m, default) for m in modules}
    left, units = set(modules), []
    for glue in together:
        part = [m for m in glue if m in left]
        if part:
            units.append(part)
            left -= set(part)
    units += [[m] for m in sorted(left)]
    jobs = max(1, min(jobs, len(units)))
    weight = {tuple(u): sum(now[m] for m in u) for u in units}
    units.sort(key=lambda u: (-weight[tuple(u)], u[0]))
    groups, load = [[] for _ in range(jobs)], [0.0] * jobs
    for unit in units:
        index = load.index(min(load))
        groups[index].append(unit)
        load[index] += weight[tuple(unit)]

    def cost(loads):
        return max(loads), sum(value ** 2 for value in loads)

    for _ in range(200):                         # доводка: перенос или обмен кусков, пока что-то улучшается
        loads = [sum(weight[tuple(u)] for u in g) for g in groups]
        best, move = cost(loads), None
        for gi in range(jobs):
            for ui, u in enumerate(groups[gi]):
                wu = weight[tuple(u)]
                for gj in range(jobs):
                    if gj == gi:
                        continue
                    trial = loads.copy()
                    trial[gi] -= wu
                    trial[gj] += wu
                    if len(groups[gi]) > 1 and cost(trial) < best:
                        best, move = cost(trial), ("move", gi, ui, gj, None)
                    for vi, v in enumerate(groups[gj]):
                        wv = weight[tuple(v)]
                        swap = loads.copy()
                        swap[gi] += wv - wu
                        swap[gj] += wu - wv
                        if cost(swap) < best:
                            best, move = cost(swap), ("swap", gi, ui, gj, vi)
        if not move:
            break
        kind, gi, ui, gj, vi = move
        if kind == "move":
            groups[gj].append(groups[gi].pop(ui))
        else:
            groups[gi][ui], groups[gj][vi] = groups[gj][vi], groups[gi][ui]
    result = [g for g in (sorted(m for unit in grp for m in unit) for grp in groups) if g]
    if seed is not None:
        rng = random.Random(seed)
        for g in result:
            rng.shuffle(g)
    return result


def verify_plan(modules, groups):
    """Сверка «каждый модуль ровно один раз». -> список замечаний (пустой — всё верно)."""
    seen, problems = {}, []
    for i, group in enumerate(groups, 1):
        for m in group:
            seen.setdefault(m, []).append(i)
    for m in modules:
        if m not in seen:
            problems.append(f"модуль {m} не попал ни в одну группу")
        elif len(seen[m]) > 1:
            problems.append(f"модуль {m} в нескольких группах: {seen[m]}")
    for m in seen:
        if m not in modules:
            problems.append(f"в группах есть модуль {m}, которого нет в наборе")
    return problems


# ---------- итог unittest ----------

def parse_summary(text):
    """Итог одного процесса unittest: {ran, seconds, ok, failures, errors, skipped, expected, unexpected} или None."""
    ran = SUMMARY_RAN.findall(text)
    status = SUMMARY_STATUS.findall(text)
    if not ran or not status:
        return None
    n, secs = ran[-1]
    word, detail = status[-1]
    items = {}
    for part in (detail or "").split(","):
        key, _, val = part.strip().partition("=")
        if val.isdigit():
            items[key.strip()] = int(val)
    return {"ran": int(n), "seconds": float(secs), "ok": word == "OK",
            "failures": items.get("failures", 0), "errors": items.get("errors", 0),
            "skipped": items.get("skipped", 0), "expected": items.get("expected failures", 0),
            "unexpected": items.get("unexpected successes", 0)}


def test_durations(text):
    """Секунды по тестам {модуль.Класс.тест: с} из блоков `--durations 0` (метки групп и времени перед строкой — не помеха)."""
    out = {}
    for secs, test_id in DURATION_LINE.findall(text.split("Slowest test durations", 1)[-1]):
        out[test_id] = out.get(test_id, 0.0) + float(secs)
    return out


def module_durations(text):
    """Секунды по модулям из блока `--durations 0`."""
    out = {}
    for test_id, secs in test_durations(text).items():
        mod = test_id.split(".")[0]
        out[mod] = out.get(mod, 0.0) + secs
    return out


def build_table(test_times, together=()):
    """Таблица длительностей модулей из секунд по тестам."""
    seconds = {}
    for test_id, duration in test_times.items():
        module = test_id.split(".")[0]
        seconds[module] = seconds.get(module, 0.0) + duration
    return {"modules": {module: round(value, 1) for module, value in sorted(seconds.items())},
            "together": [list(group) for group in together]}


def keep_old_seconds(table, seconds, modules):
    """Сохраняет прежнее время для модулей вне журнала и исключает удалённые модули."""
    for module in set(seconds) & set(modules) - set(table["modules"]):
        table["modules"][module] = round(seconds[module], 1)
    table["modules"] = {module: value for module, value in table["modules"].items() if module in modules}
    return table


def write_table(path, table):
    Path(path).write_text(json.dumps(table, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


# ---------- процессы ----------

def group_env(sandbox, tests_dir):
    # данные — внутри временной папки: tests/test_data_safety проверяет, что папка данных лежит под TEMP
    temp = Path(sandbox) / "tmp"
    data = temp / DATA_SUBDIR
    data.mkdir(parents=True, exist_ok=True)
    # кэши моделей — тоже в песочнице: тесты не должны видеть кэш установленной программы (защита в глубину к №163)
    cache = Path(sandbox) / "cache"
    env = dict(os.environ, RUS_TRANSCRIBER_DATA=str(data), TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp),
               HF_HOME=str(cache / "huggingface"), TORCH_HOME=str(cache / "torch"),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
               GIT_OPTIONAL_LOCKS="0")
    env.pop("HF_HUB_CACHE", None)
    old = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(tests_dir) + (os.pathsep + old if old else "")
    return env, temp


def module_command(py, module, want_times, module_timeout):
    """Команда одного модуля: unittest по имени плюс предел времени и дамп стека (faulthandler)."""
    return [py, "-B", "-X", "faulthandler", "-c", MODULE_CODE, str(module_timeout),
            "1" if want_times else "0", module]


def spawn(argv, cwd, env):
    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {"start_new_session": True}
    return subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, **kwargs)


def kill_tree(proc):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=60)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


class Run:
    """Один процесс unittest: свой каталог, вывод собирается потоком (и печатается сразу при verbose)."""

    def __init__(self, label, argv, cwd, tests_dir, root, modules, verbose, say):
        self.label, self.modules, self.argv, self.cwd = label, modules, argv, cwd
        self.sandbox = Path(root) / label
        self.env, self.tmp = group_env(self.sandbox, tests_dir)
        self.verbose, self.say = verbose, say
        self.lines, self.proc, self.thread = [], None, None
        self.started = self.ended = None
        self.timed_out = False
        self.summary = None
        self.returncode = None
        self.leftover = []

    def start(self):
        self.started = time.time()
        self.proc = spawn(self.argv, self.cwd, self.env)
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        for raw in iter(self.proc.stdout.readline, b""):
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            self.lines.append(line)
            if self.verbose:
                self.say(f"[{self.label}] {line}")

    def wait(self, deadline):
        try:
            self.proc.wait(timeout=max(0.0, deadline - time.time()))
        except subprocess.TimeoutExpired:
            self.timed_out = True
            kill_tree(self.proc)
            self.proc.wait()
        self.thread.join(timeout=30)
        if self.thread.is_alive():                 # внучатый процесс держит конец трубы: добить дерево, не ждать вечно
            kill_tree(self.proc)
            self.thread.join(timeout=10)
        self.returncode = self.proc.returncode
        closer = threading.Thread(target=self._close_stdout, daemon=True)
        closer.start()
        closer.join(timeout=10)                    # close() в Windows может зависнуть, пока кто-то читает трубу
        self.ended = time.time()
        self.summary = parse_summary(self.output)
        try:
            self.leftover = sorted(p.name for p in self.tmp.iterdir() if p.name != DATA_SUBDIR)
        except OSError:
            self.leftover = []

    def _close_stdout(self):
        try:
            self.proc.stdout.close()
        except (OSError, ValueError):
            pass

    @property
    def output(self):
        return "\n".join(self.lines) + "\n"

    @property
    def seconds(self):
        return (self.ended or time.time()) - (self.started or time.time())


def tree_state(repo):
    """Снимок дерева репозитория (отслеживаемые изменения, неотслеживаемые и игнорируемые файлы) или None."""
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-c", "core.quotePath=false", "-C", str(repo), "status",
                            "--porcelain", "--ignored", "--untracked-files=all"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    return sorted(r.stdout.splitlines()) if r.returncode == 0 else None


COUNT_CODE = (
    "import json, unittest\n"
    "counts, classes, broken = {}, {}, {}\n"
    "def walk(suite):\n"
    "    for t in suite:\n"
    "        if isinstance(t, unittest.TestSuite):\n"
    "            walk(t)\n"
    "        else:\n"
    "            failed = type(t).__name__ == '_FailedTest'\n"
    "            mod = t._testMethodName if failed else type(t).__module__\n"
    "            counts[mod] = counts.get(mod, 0) + 1\n"
    "            if failed:\n"
    "                broken[mod] = (str(getattr(t, '_exception', '') or '').strip().splitlines() or [''])[-1]\n"
    "            if not failed:\n"
    "                cls = mod + '.' + type(t).__qualname__\n"
    "                classes[cls] = classes.get(cls, 0) + 1\n"
    "walk(unittest.defaultTestLoader.discover('tests'))\n"
    "print('@@COUNTS@@' + json.dumps(counts))\n"
    "print('@@CLASSES@@' + json.dumps(classes))\n"
    "print('@@BROKEN@@' + json.dumps(broken))\n")


def skipped_whole(text):
    """[(setUpClass|setUpModule, имя)] — классы и модули, пропущенные целиком: из подробного вывода группы."""
    return SETUP_SKIPPED.findall(text)


FAILED_TEST = re.compile(r"^(?:FAIL|ERROR): \S+ \(([\w.]+)\)", re.M)      # у subTest после скобок ещё «[msg]» или «(i=1)»


def failed_modules_of(bad_runs, known):
    """Модули упавших тестов по строкам `FAIL:`/`ERROR:`; запуск без итога (убит, вылетел) — все его модули."""
    names = set()
    for r in bad_runs:
        found = set()
        for test_id in FAILED_TEST.findall(r.output):
            parts = test_id.split(".")
            found.add(parts[-1] if "_FailedTest" in parts else parts[0])      # не загрузился модуль: имя — последнее
        names |= (found & set(known)) if found and r.summary else set(r.modules)
    return sorted(names)


def timed_out_module(r):
    """Имя модуля, если его процесс завершился по пределу времени (faulthandler напечатал дамп стека), иначе None."""
    if r.summary is not None or TIMEOUT_MARK not in r.output or not r.modules:
        return None
    return r.modules[0]


def shown_output(r, verbose):
    """Вывод запуска для людей: без строк «… ok» подробного режима, который включён ради сверки (иначе — как есть)."""
    if verbose:
        return r.output
    return "\n".join(line for line in r.lines if not line.endswith(" ... ok")) + "\n"


def read_counts(run, marker="@@COUNTS@@"):
    for line in run.lines:
        if line.startswith(marker):
            try:
                return json.loads(line[len(marker):])
            except ValueError:
                return None
    return None


# ---------- запуск ----------

def run(argv=None, *, repo=REPO, out=None, mutate=None):
    """Весь запуск. -> код выхода: 0 — всё хорошо, 1 — падения или нарушения запуска, 2 — неверная раскладка."""
    out = out or sys.stdout
    lock = threading.Lock()

    def say(text=""):
        with lock:
            print(text, file=out, flush=True)

    ap = argparse.ArgumentParser(description="Параллельный запуск тестов (по группам модулей)")
    ap.add_argument("-v", "--verbose", action="store_true", help="подробный вывод unittest с метками групп")
    ap.add_argument("--jobs", type=int, help=f"число групп (по умолчанию min({MAX_JOBS}, число ядер))")
    ap.add_argument("--shuffle", nargs="?", const="random", metavar="SEED",
                    help="случайный порядок модулей внутри групп (состав групп не меняется); без числа — seed выбирается и печатается")
    ap.add_argument("--sequential", action="store_true", help="один процесс: unittest discover -s tests")
    ap.add_argument("--timeout", type=int, default=GROUP_TIMEOUT, help="секунд на группу (по умолчанию %(default)s)")
    ap.add_argument("--module-timeout", type=int, default=MODULE_TIMEOUT,
                    help="секунд на модуль внутри группы, 0 — без предела (по умолчанию %(default)s): зависший модуль "
                         "убивается с дампом стека")
    ap.add_argument("--flaky-list", metavar="ФАЙЛ",
                    help=f"список модулей для одного повтора после падения (по умолчанию tests/{FLAKY_FILE})")
    ap.add_argument("--table", help="таблица длительностей модулей (по умолчанию tests/parallel_durations.json)")
    ap.add_argument("--update-table", action="store_true", help="записать длительности модулей этого запуска в таблицу")
    ap.add_argument("--table-from", metavar="ЖУРНАЛ", help="пересчитать таблицу из сохранённого вывода запуска с "
                                                            "--durations (в том числе журнал CI) и выйти")
    ap.add_argument("--durations", action="store_true", help="группы печатают секунды по тестам (для --table-from)")
    ap.add_argument("--plan", action="store_true", help="напечатать раскладку и нагрузку групп, ничего не запуская")
    ap.add_argument("--no-count", action="store_true", help="не сверять число тестов с discover")
    ap.add_argument("--strict-tmp", action="store_true", help="остаток во временной папке группы — отказ")
    ap.add_argument("--modules-file", metavar="ФАЙЛ", help="запустить только эти модули (по одному в строке)")
    ap.add_argument("--suite", choices=SUITES, metavar="НАБОР",
                    help="только набор из tests/suite_split.json: functional или environment (среда/установщик)")
    ap.add_argument("--sandbox", nargs="?", const="", metavar="КОРЕНЬ",
                    help="новая песочница прогона (data/ и tmp/) во временной папке системы или в КОРНЕ: убирается после "
                         "успеха, остаётся после неудачи")
    ap.add_argument("--durations-out", metavar="ФАЙЛ", help="записать секунды по тестам в файл (независимо от -v)")
    ap.add_argument("--rerun-failed", metavar="ФАЙЛ", help="прогнать только модули из last-failed.txt прошлого прогона")
    ap.add_argument("--changed", nargs="?", const="origin/main", metavar="БАЗА",
                    help="модули по диффу БАЗА..HEAD (только закоммиченное; по умолчанию origin/main) через tests/select_tests.py; только для "
                         "первого круга, приёмка — полный прогон")
    args = ap.parse_args(argv)

    repo = Path(repo)
    tests_dir = repo / "tests"
    table_path = Path(args.table) if args.table else tests_dir / "parallel_durations.json"
    all_modules = modules = list_modules(tests_dir)
    pickers = [f for f, v in (("--modules-file", args.modules_file), ("--rerun-failed", args.rerun_failed),
                              ("--changed", args.changed), ("--suite", args.suite)) if v]
    if len(pickers) > 1:
        print(f"{' и '.join(pickers)} не сочетаются друг с другом", file=out)
        return 2
    if pickers and args.sequential:
        print(f"{pickers[0]} не сочетается с --sequential", file=out)
        return 2
    if args.changed:
        try:
            import select_tests
            chosen, full, reasons = select_tests.select(
                repo, select_tests.changed_files(repo, args.changed, "HEAD"), durations=load_table(table_path)[0])
        except Exception as exc:                  # сбой выбора не должен молча сузить прогон
            print(f"--changed: выбор не удался ({exc}); запустите полный набор", file=out)
            return 2
        print("Набор по диффу: " + ("ПОЛНЫЙ" if full else "выборка") + "".join("\n  " + r for r in reasons), file=out)
        chosen = sorted(set(chosen) & set(all_modules))
        modules = chosen or modules
    elif args.suite:
        rubric = load_suite_split(tests_dir / SUITE_FILE)
        split = split_modules(all_modules, rubric)
        problems = verify_split(all_modules, split, rubric["modules"])
        if problems:                             # потерянный или лишний модуль, пустой набор: не запускать молча неполный прогон
            for p in problems:
                print("НАБОРЫ: " + p, file=out)
            return 2
        modules = split[args.suite]
    elif pickers:
        flag, path = ("--modules-file", args.modules_file) if args.modules_file else ("--rerun-failed", args.rerun_failed)
        try:
            chosen = sorted(set(Path(path).read_text(encoding="utf-8").split()))
        except OSError as exc:
            print(f"{flag}: файл не читается ({exc})", file=out)
            return 2
        unknown = [m for m in chosen if m not in all_modules]
        if unknown or not chosen:
            print(f"{flag}: " + (f"нет в наборе: {', '.join(unknown)}" if unknown else "список пуст"), file=out)
            return 2
        modules = chosen
    seed = None
    if args.shuffle is not None:
        seed = secrets.randbelow(10 ** 9) if args.shuffle == "random" else int(args.shuffle)
    jobs = args.jobs or default_jobs()
    problems = []
    py = sys.executable

    seconds, together = load_table(table_path)
    flaky = load_flaky(Path(args.flaky_list) if args.flaky_list else tests_dir / FLAKY_FILE)
    if args.table_from:
        times = test_durations(Path(args.table_from).read_text(encoding="utf-8", errors="replace"))
        if not times:
            print("в журнале нет блока «Slowest test durations»: запустите с --durations", file=out)
            return 2
        table = build_table(times, together)
        keep_old_seconds(table, seconds, all_modules)
        write_table(table_path, table)
        print(f"таблица пересчитана из журнала: {len(table['modules'])} модулей, "
              f"{sum(table['modules'].values()):.0f} с", file=out)
        return 0
    if args.plan:
        plan = plan_groups(modules, seconds, jobs, together, seed)
        known = [seconds[module] for module in modules if module in seconds]
        default = sum(known) / len(known) if known else 1.0
        loads = [sum(seconds.get(module, default) for module in group) for group in plan]
        for i, (group, load) in enumerate(zip(plan, loads), 1):
            print(f"g{i}: модулей {len(group)}, {load:.0f} с", file=out)
        print(f"самая длинная группа: {max(loads):.0f} с", file=out)
        return 0
    if args.sequential:
        groups = []
    else:
        groups = plan_groups(modules, seconds, jobs, together, seed)
        if mutate:
            groups = mutate(groups)
        plan_problems = verify_plan(modules, groups)
        if plan_problems:
            for p in plan_problems:
                say("РАСКЛАДКА: " + p)
            say("----------------------------------------------------------------------")
            say("Ran 0 tests in 0.000s\n")
            say(f"FAILED (run problems={len(plan_problems)})")
            return 2

    if args.sandbox is not None and args.sandbox:
        Path(args.sandbox).mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="rt-par-", dir=args.sandbox or None))
    if args.sandbox is not None:                   # песочница прогона: свои data/ и tmp/ у самого запускателя
        for sub_dir in ("data", "tmp"):
            (root / sub_dir).mkdir(exist_ok=True)
        say(f"песочница прогона: {root}")
    tree_before = tree_state(repo)
    want_times = args.update_table or args.durations or bool(args.durations_out)
    extra = (["-v"] if args.verbose else []) + (["--durations", "0"] if want_times else [])
    runs, retries, counter, clean = [], [], None, False
    not_run = []                              # модули, которые не запускались: общий срок группы истёк
    try:
        if args.sequential:
            runs.append(Run("seq", [py, "-B", "-m", "unittest", "discover", "-s", "tests", *extra], repo, tests_dir, root,
                            modules, args.verbose, say))
        if not args.sequential and not args.no_count:
            counter = Run("count", [py, "-B", "-c", COUNT_CODE], repo, tests_dir, root, [], False, say)
        started = time.time()
        if seed is not None:
            say(f"порядок модулей в группах: seed={seed} (повтор: python -B tests/run_parallel.py --jobs {len(groups)} --shuffle {seed})")
        say(f"запуск: {'последовательно, один процесс' if args.sequential else f'{len(groups)} групп(ы) параллельно'}"
            f", модулей {len(modules)}" + (f" из {len(all_modules)} (выборка)" if modules != all_modules else "")
            + (f", набор {args.suite}" if args.suite else ""))
        if counter:
            counter.start()
        deadline = started + args.timeout

        def report(r, left):
            s = r.summary
            say(f"{r.label}: " + ("не уложилась в %d с, убита" % args.timeout if r.timed_out else
                                  "нет итоговой строки unittest" if not s else
                                  f"Ran {s['ran']} за {s['seconds']:.1f} с, {'OK' if s['ok'] else 'FAILED'}")
                + f" (по часам {r.seconds:.1f} с); осталось групп: {left}")

        if args.sequential:
            r = runs[0]
            r.start()
            say("seq: начата")
            r.wait(deadline)
            report(r, 0)
        else:
            # Группа — очередь модулей на один слот: каждый модуль идёт своим процессом (свой предел времени и
            # дамп стека), а следующая группа не ждёт зависший модуль дольше его предела.
            queues = {i: list(g) for i, g in enumerate(groups, 1)}
            numbers, active = dict.fromkeys(queues, 0), {}
            kill_deadline = deadline + KILL_GRACE   # жёсткая страховка после срока: таймер модуля успевает напечатать дамп

            def launch(i):
                """Запускает следующий модуль группы. -> имя модуля или None, если общий срок уже истёк."""
                left = deadline - time.time()
                if left <= 0:
                    return None
                module = queues[i].pop(0)
                # таймер модуля не длиннее остатка до общего срока: иначе дедлайн убил бы процесс раньше дампа
                limit = max(1, int(min(args.module_timeout, left))) if args.module_timeout > 0 else 0
                numbers[i] += 1
                label = f"g{i}" if numbers[i] == 1 else f"g{i}-{numbers[i]}"
                r = Run(label, module_command(py, module, want_times, limit),
                        repo, tests_dir, root, [module], args.verbose, say)
                r.limit = limit
                r.capped = args.module_timeout <= 0 or left < args.module_timeout
                runs.append(r)
                active[i] = r
                r.start()
                say(f"{label}: начата, модуль {module}" + (f" (предел {limit} с)" if limit else ""))
                return module

            def skip_rest(i):
                if queues[i]:
                    problems.append(f"g{i}: после общего срока не запущены модули: " + ", ".join(queues[i]))
                    not_run.extend(queues[i])
                    queues[i] = []

            for i in queues:
                launch(i)
            while active:                           # строка прогресса — в порядке завершения, не запуска
                now = time.time()
                ready = [i for i, r in active.items() if r.proc.poll() is not None] or (
                    list(active) if now >= kill_deadline else [])
                for i in ready:
                    r = active.pop(i)
                    r.wait(kill_deadline)
                    # модуль, чей таймер был урезан остатком срока, по таймауту заканчивает очередь группы:
                    # иначе следующие модули стартовали бы на секунды и тут же умирали
                    if queues[i] and ((r.capped and (r.timed_out or timed_out_module(r))) or launch(i) is None):
                        skip_rest(i)
                    report(r, len(active))
                if active and not ready:
                    time.sleep(0.2)
        if counter:
            counter.wait(time.time() + args.timeout)
        wall = time.time() - started

        # сверки
        retry_timeouts = []                     # модули, упавшие по пределу времени и стоящие в списке флейков
        totals = dict.fromkeys(("ran", "failures", "errors", "skipped", "expected", "unexpected"), 0)
        for r in runs:
            if r.timed_out:
                problems.append(f"{r.label}: превышен срок {args.timeout} с, группа убита")
            elif not r.summary:
                hung = timed_out_module(r)
                if hung and hung in flaky:         # сообщение решает повтор: прошёл — нарушения нет
                    retry_timeouts.append((r, hung))
                else:
                    problems.append(f"{r.label}: модуль {hung} не уложился в {getattr(r, 'limit', args.module_timeout)} с, "
                                    "дамп стека в выводе" if hung else
                                    f"{r.label}: нет итоговой строки unittest (процесс вылетел или вывод оборван)")
            else:
                for k in totals:
                    totals[k] += r.summary[k]
                if r.returncode != 0 and r.summary["ok"]:
                    problems.append(f"{r.label}: итог unittest OK, но процесс вышел с кодом {r.returncode}")
                if r.leftover:
                    text = f"{r.label}: во временной папке группы остались {len(r.leftover)} объектов (первые: " \
                           f"{', '.join(r.leftover[:3])})"
                    if args.strict_tmp:
                        problems.append(text)
                    else:
                        say("предупреждение: " + text)
        if counter:
            counts, classes = read_counts(counter), read_counts(counter, "@@CLASSES@@")
            if counts is None or classes is None:
                problems.append("не удалось посчитать тесты через discover: " + (counter.output.strip()[-300:] or "нет вывода"))
            else:
                # Модуль, который discover не смог загрузить (_FailedTest), но не вошёл в выборку, — нарушение: иначе
                # выборка зелёная, а полный набор упал бы на ошибке импорта. Выбранный модуль падает в своей группе.
                for name, why in sorted((read_counts(counter, "@@BROKEN@@") or {}).items()):
                    if name not in modules:
                        problems.append(f"discover не загрузил модуль {name} (вне выборки): {why}")
                if sorted(counts) != all_modules:
                    problems.append("список модулей не совпал с найденным discover: только в discover "
                                    f"{sorted(set(counts) - set(all_modules))}, только у запускателя {sorted(set(all_modules) - set(counts))}")
                for r in runs:
                    want = sum(counts.get(m, 0) for m in r.modules)
                    skipped = 0                     # тесты классов и модулей, пропущенных целиком, в «Ran» не входят
                    for kind, name in skipped_whole(r.output):
                        skipped += counts.get(name, 0) if kind == "setUpModule" else classes.get(name, 0)
                    if r.summary and r.summary["ran"] + skipped != want:
                        problems.append(f"{r.label}: запущено {r.summary['ran']} тестов"
                                        + (f" и ещё {skipped} в пропущенных целиком классах или модулях" if skipped else "")
                                        + f", по discover у её модулей {want}")
        tree_after = tree_state(repo)
        if tree_before is None or tree_after is None:
            say("предупреждение: сверка «дерево репозитория не изменилось» не выполнена (нет Git или это не его копия)")
        elif tree_before != tree_after:
            changed = sorted(set(tree_before) ^ set(tree_after))
            problems.append("дерево репозитория изменилось за время запуска: " + "; ".join(changed[:5]))

        bad = [r for r in runs if r.timed_out or not r.summary or not r.summary["ok"] or r.returncode != 0]
        if args.durations_out:
            times = {}
            for r in runs:
                times.update(test_durations(r.output))
            Path(args.durations_out).write_text(
                "".join(f"{secs:.3f} {test_id}\n" for test_id, secs in sorted(times.items(), key=lambda kv: (-kv[1], kv[0]))),
                encoding="utf-8", newline="\n")
            say(f"секунды по тестам записаны: {args.durations_out}")
        recovered = set()
        if flaky:                                  # известный флейк: один повтор отдельным процессом, второй провал остаётся красным
            for r in list(bad):
                suspects = failed_modules_of([r], modules) if r.summary else list(r.modules)
                for name in sorted(set(suspects) & flaky):
                    # F9: повтор получает только остаток общего срока группы (и не больше своего предела модуля);
                    # после дедлайна он не начинается, и итог остаётся красным
                    left = deadline - time.time()
                    if left <= 0:
                        say(f"повтор после флейка: {name} не начат: общий срок истёк, итог красный")
                        continue
                    limit = max(1, int(min(args.module_timeout, left))) if args.module_timeout > 0 else 0
                    retry = Run(f"{r.label}-retry-{name}", module_command(py, name, want_times, limit),
                                repo, tests_dir, root, [name], args.verbose, say)
                    retries.append(retry)
                    retry.start()
                    retry.wait(deadline)
                    passed = bool(retry.summary and retry.summary["ok"] and retry.returncode == 0
                                  and not retry.timed_out)
                    say(f"повтор после флейка: {name} " + ("прошёл" if passed else "упал снова, итог красный"))
                    if passed:
                        recovered.add(name)
                    else:
                        say(f"===== {name}: вывод повтора =====")
                        say(shown_output(retry, args.verbose).rstrip("\n"))
            for r in list(bad):
                suspects = failed_modules_of([r], modules) if r.summary else list(r.modules)
                if suspects and set(suspects) <= recovered:
                    bad.remove(r)
                    if r.summary:                  # первый круг зачёл падения в итог: снимаем только их
                        for key in ("failures", "errors"):
                            totals[key] -= r.summary[key]
        for r, hung in retry_timeouts:
            if hung not in recovered:
                problems.append(f"{r.label}: модуль {hung} не уложился в {getattr(r, 'limit', args.module_timeout)} с, "
                                "дамп стека в выводе")
        failed_modules = [m for m in dict.fromkeys(failed_modules_of(bad, modules) + not_run) if m not in recovered]
        if args.update_table and not bad and not problems:
            times = {}
            for r in runs:
                times.update(test_durations(r.output))
            table = build_table(times, together)
            keep_old_seconds(table, seconds, all_modules)
            write_table(table_path, table)
            say(f"таблица длительностей записана: {table_path.name}")
        for r in bad:
            say(f"===== {r.label}: полный вывод упавшей группы =====")
            say(shown_output(r, args.verbose).rstrip("\n"))
            say(f"===== конец вывода {r.label} =====")
        for p in problems:
            say("НАРУШЕНИЕ: " + p)

        parts = []
        if totals["failures"] or bad:
            parts.append(f"failures={totals['failures']}")
        if totals["errors"]:
            parts.append(f"errors={totals['errors']}")
        if problems:
            parts.append(f"run problems={len(problems)}")
        failed = bool(bad or problems or totals["failures"] or totals["errors"] or totals["unexpected"])
        for key, label in (("skipped", "skipped"), ("expected", "expected failures"), ("unexpected", "unexpected successes")):
            if totals[key]:
                parts.append(f"{label}={totals[key]}")
        say("----------------------------------------------------------------------")
        say(f"Ran {totals['ran']} tests in {wall:.3f}s\n")
        say(("FAILED" if failed else "OK") + (f" ({', '.join(parts)})" if parts else ""))
        if not args.sequential:
            say(f"групп {len(groups)}" + (f", seed {seed}" if seed is not None else "") +
                "; суммарное время процессов " + f"{sum(r.seconds for r in runs):.0f} с")
            say(f"запусков модулей {len(runs)}")
        if failed and not failed_modules:           # упало не в тесте (нарушение запуска): повтор — весь выбор
            failed_modules = sorted(modules)
        if failed:
            (root / "last-failed.txt").write_text("".join(m + "\n" for m in failed_modules), encoding="utf-8", newline="\n")
            say(f"упавшие модули: {root / 'last-failed.txt'} (повтор: --rerun-failed)")
        clean = not failed
        return 1 if failed else 0
    finally:
        for r in runs + retries + ([counter] if counter else []):    # Ctrl-C или исключение: группы не остаются работать
            if r.proc is not None and r.proc.poll() is None:
                kill_tree(r.proc)
        if clean:
            shutil.rmtree(root, ignore_errors=True)
        else:                                              # AGENTS.md: песочница после неудачного прогона остаётся
            say(f"песочница оставлена для разбора: {root}")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    sys.exit(run())
