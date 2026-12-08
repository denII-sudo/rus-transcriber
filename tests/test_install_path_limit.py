"""Предел длины папки программы в install.ps1 (нужен PowerShell и Windows).

Функция берётся из install.ps1 разбором кода; установщик не запускается, реестр и папки не затрагиваются."""
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import buildinfo

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = buildinfo.installation_root(ROOT) / "install.ps1"
MAX_PATH = 259
LONGEST_DLL = 117      # самая длинная .pyd в .venv от корня программы (sklearn, проба 07.12.2026)
LONGEST_FILE = 154     # самый длинный файл PyTorch 2.15 в .venv
# Путь по умолчанию %LOCALAPPDATA%\rus-transcriber при имени пользователя в 20 знаков (предел имени в Windows)
DEFAULT_TARGET = "C:\\Users\\" + "u" * 20 + "\\AppData\\Local\\rus-transcriber"


def _shell():
    for name in ("powershell", "pwsh"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _limits():
    code = (
        "$errs = $null; $ast = [Management.Automation.Language.Parser]::ParseFile($env:RT_SCRIPT, [ref]$null, [ref]$errs);"
        "if ($errs) { exit 3 };"
        "$f = $ast.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Get-TargetPathLimit' }, $true);"
        "if (-not $f) { exit 4 };"
        ". ([scriptblock]::Create($f.Extent.Text));"
        "Write-Output ('{0} {1}' -f (Get-TargetPathLimit $true), (Get-TargetPathLimit $false))")
    result = subprocess.run([_shell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", code],
                            env={**os.environ, "RT_SCRIPT": str(SCRIPT)}, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise AssertionError("разбор install.ps1: код %d %s" % (result.returncode, result.stderr[-2000:]))
    on, off = result.stdout.split()
    return int(on), int(off)


@unittest.skipUnless(os.name == "nt" and _shell(), "нужны Windows и PowerShell")
class TargetPathLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.with_long_paths, cls.without_long_paths = _limits()

    def test_limit_leaves_room_for_longest_files(self):
        # Загрузка DLL ограничена MAX_PATH и при включённых длинных путях: предел есть всегда
        self.assertLessEqual(self.with_long_paths + 1 + LONGEST_DLL, MAX_PATH)
        self.assertLessEqual(self.without_long_paths + 1 + LONGEST_FILE, MAX_PATH)
        self.assertLessEqual(self.without_long_paths, self.with_long_paths)

    def test_trial_long_path_is_refused_and_default_path_passes(self):
        # Проба 07.12.2026: папка в 208 знаков при LongPathsEnabled=1 — DLL не загружались
        self.assertGreater(208, self.with_long_paths)
        for limit in (self.with_long_paths, self.without_long_paths):
            self.assertLessEqual(len(DEFAULT_TARGET) + 20, limit, "путь по умолчанию — без запаса")

    def test_check_runs_always_before_downloads(self):
        text = SCRIPT.read_text(encoding="utf-8-sig")
        check = text.index("if ($Target.Length -gt $pathLimit)")
        self.assertLess(check, text.index('Step "2/11"'))
        self.assertNotRegex(text, re.compile(r"LongPathsEnabled\)?\s*-ne\s*1"))


if __name__ == "__main__":
    unittest.main()
