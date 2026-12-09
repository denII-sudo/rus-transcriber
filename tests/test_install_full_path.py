"""Папки установщика — только полным путём «буква:\\…» (нужен PowerShell и Windows).

Функция берётся из install.ps1 разбором кода; установщик не запускается, папки не создаются.
Случай 09.12.2026: Git Bash съел обратные слэши у D:\\lab\\batch\\prog, и установщик принял «D:labbatchprog»
за папку D:\\labbatchprog в корне диска."""
import json
import os
import shutil
import subprocess
import unittest

import buildinfo
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = buildinfo.installation_root(ROOT) / "install.ps1"
REFUSAL = "Укажите полный путь с буквой диска"


def _shell():
    for name in ("powershell", "pwsh"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _errors(paths):
    code = (
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false);"
        "$errs = $null; $ast = [Management.Automation.Language.Parser]::ParseFile($env:RT_SCRIPT, [ref]$null, [ref]$errs);"
        "if ($errs) { exit 3 };"
        "$f = $ast.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and "
        "$n.Name -eq 'Get-CanonicalInstallPath' }, $true);"
        "if (-not $f) { exit 4 };"
        ". ([scriptblock]::Create($f.Extent.Text));"
        "$out = @(); foreach ($p in ($env:RT_PATHS | ConvertFrom-Json)) {"
        "  try { $null = Get-CanonicalInstallPath $p; $out += '' } catch { $out += [string]$_.Exception.Message } };"
        "ConvertTo-Json -Compress -InputObject @($out)"
    )
    env = dict(os.environ, RT_SCRIPT=str(SCRIPT), RT_PATHS=json.dumps(paths))
    run = subprocess.run([_shell(), "-NoProfile", "-NonInteractive", "-Command", code], env=env,
                         capture_output=True, timeout=120)
    if run.returncode:
        raise AssertionError(f"PowerShell завершился с кодом {run.returncode}: {run.stderr.decode('utf-8', 'replace')}")
    return json.loads(run.stdout.decode("utf-8"))


@unittest.skipUnless(os.name == "nt" and _shell(), "нужен PowerShell на Windows")
class FullPathOnly(unittest.TestCase):
    def test_drive_relative_and_relative_paths_are_refused(self):
        bad = ["D:labbatch-index-1209prog", "C:rus-transcriber", "lab\\prog", ".\\prog", "\\lab\\prog", "prog"]
        for path, message in zip(bad, _errors(bad)):
            with self.subTest(path=path):
                self.assertIn(REFUSAL, message)
                self.assertIn(path, message)

    def test_full_paths_pass_this_check(self):
        drive = os.environ.get("SystemDrive", "C:")
        good = [drive + "\\rt-full-path-probe\\prog", drive + "/rt-full-path-probe/prog"]
        for path, message in zip(good, _errors(good)):
            with self.subTest(path=path):
                self.assertNotIn(REFUSAL, message)


if __name__ == "__main__":
    unittest.main()
