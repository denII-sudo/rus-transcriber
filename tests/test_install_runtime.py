"""Частный Python 3.13 и SQLite 3.54.1 в install.ps1: помощники, откат, сборка runtime (нужен PowerShell и Windows).

Сеть не используется: пакет Python и архив SQLite делаются из Python этого компьютера и «скачиваются» по file://."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = Path(sys.base_prefix)
# Что не нужно для работы Python из пакета и только удлиняет тест
SKIP_DIRS = {"site-packages", "test", "tests", "idlelib", "turtledemo", "__pycache__", "lib2to3", "ensurepip",
             "tkinter", "pydoc_data", "distutils", "venv"}


def _shell():
    for name in ("powershell", "pwsh"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _spec_values():
    """Закреплённая таблица из install.ps1 (имя -> строка)."""
    text = (ROOT / "install.ps1").read_text(encoding="utf-8-sig")
    block = text[text.index("$RuntimeSpec = @{"):]
    block = block[:block.index("\n}")]
    return dict(re.findall(r'^\s*(\w+)\s*=\s*"([^"]*)"\s*$', block, re.M))


def _layout_ok():
    return (os.name == "nt" and (BASE / "python.exe").is_file() and (BASE / "DLLs" / "sqlite3.dll").is_file()
            and (BASE / "Lib" / "os.py").is_file())


def _hash(path, algo):
    h = hashlib.new(algo)
    h.update(Path(path).read_bytes())
    return h.hexdigest()


def make_fixtures(folder):
    """Копия Python этого компьютера как «пакет с tools/» и архив с его sqlite3.dll + таблица со всеми хэшами."""
    folder = Path(folder)
    nupkg = folder / "python.fixture.nupkg"
    with zipfile.ZipFile(nupkg, "w", zipfile.ZIP_STORED) as z:
        z.writestr("python.nuspec", "<package/>")
        for name in ("python.exe", "pythonw.exe"):
            if (BASE / name).is_file():
                z.write(BASE / name, "tools/" + name)
        for pattern in ("python*.dll", "vcruntime*.dll", "LICENSE.txt"):
            for f in BASE.glob(pattern):
                z.write(f, "tools/" + f.name)
        for top in ("DLLs", "Lib"):
            for dirpath, dirnames, filenames in os.walk(BASE / top):
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
                for fn in filenames:
                    f = Path(dirpath) / fn
                    z.write(f, "tools/" + f.relative_to(BASE).as_posix())
    sqlite_zip = folder / "sqlite-fixture.zip"
    dll = BASE / "DLLs" / "sqlite3.dll"
    with zipfile.ZipFile(sqlite_zip, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(dll, "sqlite3.dll")
        z.writestr("sqlite3.def", "EXPORTS\n")
    import sqlite3
    spec = {
        "python_exe": str(BASE / "python.exe"),
        "python_version": "%d.%d.%d" % sys.version_info[:3],
        "python_url": nupkg.as_uri(), "python_sha512": _hash(nupkg, "sha512"),
        "sqlite_version": sqlite3.sqlite_version,
        "sqlite_url": sqlite_zip.as_uri(), "sqlite_zip_sha256": _hash(sqlite_zip, "sha256"),
        "sqlite_zip_sha3": _hash(sqlite_zip, "sha3_256"), "sqlite_dll_sha256": _hash(dll, "sha256"),
    }
    (folder / "spec.json").write_text(json.dumps(spec), encoding="utf-8")


@unittest.skipUnless(_shell() and _layout_ok(), "нужны Windows, PowerShell и обычная установка Python с DLLs/sqlite3.dll")
class InstallRuntimeHarnessTests(unittest.TestCase):
    def test_runtime_helpers_rollback_and_build(self):
        with tempfile.TemporaryDirectory(prefix="rt-fix-") as fx:
            make_fixtures(fx)
            result = subprocess.run(
                [_shell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(ROOT / "tests" / "install_runtime_harness.ps1"), "-Script", str(ROOT / "install.ps1"),
                 "-Fixtures", fx],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=900)
        tail = (result.stdout + result.stderr)[-6000:]
        self.assertEqual(result.returncode, 0, tail)
        self.assertIn("FAILED: 0", result.stdout, tail)


class PinnedValuesTests(unittest.TestCase):
    """Закреплённые хэши и версии совпадают в install.ps1, документе о сторонних компонентах и CI."""

    def setUp(self):
        self.spec = _spec_values()

    def test_table_has_all_keys(self):
        for key in ("PythonVersion", "PythonUrl", "PythonSha512", "SqliteVersion", "SqliteUrl", "SqliteZipSha256",
                    "SqliteZipSha3", "SqliteDllSha256"):
            self.assertIn(key, self.spec)

    def test_notices_repeat_the_pins(self):
        notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        for key in ("PythonVersion", "PythonSha512", "SqliteVersion", "SqliteZipSha256", "SqliteZipSha3", "SqliteDllSha256"):
            self.assertIn(self.spec[key], notices, key)

    def test_ci_uses_the_same_sqlite(self):
        workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        for key in ("SqliteVersion", "SqliteUrl", "SqliteZipSha256", "SqliteZipSha3", "SqliteDllSha256"):
            self.assertIn(self.spec[key], workflow, key)
        minor = ".".join(self.spec["PythonVersion"].split(".")[:2])
        self.assertIn('python-version: "%s"' % minor, workflow)


if __name__ == "__main__":
    unittest.main()
