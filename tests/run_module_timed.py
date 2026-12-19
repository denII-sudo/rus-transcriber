"""Запуск одного unittest-модуля с таймаутом, дампом стека и замером времени."""
import argparse
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent


class RunResult(NamedTuple):
    returncode: int
    elapsed: float
    output: str
    timed_out: bool


def kill_tree(proc):
    """Останавливает тест и его дочерние процессы, не оставляя чтение вывода без конца."""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10,
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def run_command(argv, *, cwd, env, timeout, output_path):
    """Запускает команду с жёстким сроком; stdout/stderr сохраняет в файл."""
    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {"start_new_session": True}
    started = time.monotonic()
    timed_out = False
    with Path(output_path).open("wb") as output:
        proc = subprocess.Popen(
            argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
            stdout=output, stderr=subprocess.STDOUT, **kwargs,
        )
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
    elapsed = time.monotonic() - started
    text = Path(output_path).read_text(encoding="utf-8", errors="replace")
    return RunResult(proc.returncode, elapsed, text, timed_out)


def module_command(pattern, dump_after):
    code = (
        "import faulthandler,runpy,sys;"
        f"faulthandler.dump_traceback_later({dump_after!r},repeat=True);"
        "sys.argv=['unittest','discover','-s','tests','-p',sys.argv[1]];"
        "runpy.run_module('unittest',run_name='__main__')"
    )
    return [sys.executable, "-B", "-c", code, pattern]


def run_module(pattern, timeout, dump_after):
    sandbox = Path(tempfile.mkdtemp(prefix="rt-module-test-"))
    data = sandbox / "data"
    tmp = sandbox / "tmp"
    data.mkdir()
    tmp.mkdir()
    env = dict(
        os.environ,
        RUS_TRANSCRIBER_DATA=str(data),
        TEMP=str(tmp),
        TMP=str(tmp),
        TMPDIR=str(tmp),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
        PYTHONIOENCODING="utf-8",
        PYTHONUNBUFFERED="1",
        GIT_OPTIONAL_LOCKS="0",
    )
    env.pop("HF_HUB_CACHE", None)
    output_path = sandbox / "run.log"
    result = run_command(
        module_command(pattern, dump_after),
        cwd=REPO,
        env=env,
        timeout=timeout,
        output_path=output_path,
    )
    if not result.timed_out and result.returncode == 0:
        shutil.rmtree(sandbox)
        return result, None
    return result, sandbox


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pattern", help="имя файла модуля, например test_text_hygiene.py")
    parser.add_argument("--timeout", type=float, default=600, help="лимит на запуск в секундах (по умолчанию 600)")
    parser.add_argument("--dump-after", type=float, default=300,
                        help="период дампа стека faulthandler (по умолчанию 300)")
    parser.add_argument("--repeat", type=int, default=1, help="число запусков в отдельных песочницах")
    args = parser.parse_args()
    if Path(args.pattern).name != args.pattern or not args.pattern.startswith("test") or not args.pattern.endswith(".py"):
        parser.error("pattern должен быть именем файла вида test_имя.py без пути")
    if args.timeout <= 0 or args.dump_after <= 0 or args.dump_after >= args.timeout:
        parser.error("--timeout и --dump-after должны быть положительными, --dump-after меньше --timeout")
    if args.repeat < 1:
        parser.error("--repeat должен быть не меньше 1")
    return args


def main():
    args = arguments()
    durations = []
    failed = False
    for number in range(1, args.repeat + 1):
        result, sandbox = run_module(args.pattern, args.timeout, args.dump_after)
        if result.output:
            sys.stdout.write(result.output)
            if not result.output.endswith("\n"):
                sys.stdout.write("\n")
        if result.timed_out:
            print(f"{args.pattern}: запуск {number}/{args.repeat} завис на {result.elapsed:.1f} с "
                  f"(лимит {args.timeout:g} с); дерево процессов остановлено")
            failed = True
        else:
            print(f"{args.pattern}: запуск {number}/{args.repeat}: {result.elapsed:.3f} с, код {result.returncode}")
            if result.returncode == 0:
                durations.append(result.elapsed)
            else:
                failed = True
        if sandbox:
            print(f"Песочница оставлена: {sandbox}")
    if len(durations) == args.repeat:
        print(f"Медиана ({len(durations)} запусков): {statistics.median(durations):.3f} с")
    elif durations:
        print(f"Медиана не рассчитана: успешны {len(durations)} из {args.repeat} запусков")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
