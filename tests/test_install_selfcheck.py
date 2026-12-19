"""Шаг 11 install.ps1: короткий смоук по умолчанию, полный набор по -FullSelfCheck, -SkipSelfCheck и отказ.

Функция выбора проверки исполняется настоящей PowerShell с заглушкой selfcheck.py
(tests/install_selfcheck_harness.ps1), поэтому проверяется поведение, а не текст установщика."""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import buildinfo

ROOT = Path(__file__).resolve().parent.parent
INSTALL_ROOT = buildinfo.installation_root(ROOT)


def _shell():
    for name in (("powershell",) if os.name == "nt" else ()) + ("pwsh",):
        found = shutil.which(name)
        if found:
            return found
    return None


@unittest.skipUnless(os.name == "nt" and _shell(), "тест установщика рассчитан на Windows и PowerShell")
class InstallSelfCheckStepTests(unittest.TestCase):
    def test_smoke_default_full_on_request_skip_and_failure(self):
        result = subprocess.run(
            [_shell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
             str(ROOT / "tests" / "install_selfcheck_harness.ps1"),
             "-Script", str(INSTALL_ROOT / "install.ps1"), "-Python", sys.executable],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=600)
        tail = (result.stdout + result.stderr)[-4000:]
        self.assertEqual(result.returncode, 0, tail)
        self.assertIn("FAILED: 0", result.stdout, tail)


if __name__ == "__main__":
    unittest.main()
