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
            # PSModulePath от родительского pwsh 7 (шаги GitHub Actions) лишает Windows PowerShell 5.1 встроенных
            # модулей (Get-FileHash и др.): запускаем с обычным путём модулей, как у человека
            env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
            result = subprocess.run(
                [_shell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(ROOT / "tests" / "install_runtime_harness.ps1"), "-Script", str(ROOT / "install.ps1"),
                 "-Fixtures", fx],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=900, env=env)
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


class InstallerOrderTests(unittest.TestCase):
    """Порядок шагов install.ps1, который нельзя проверить без запуска установщика: снимок пакетов → резерв .venv →
    откат на случай ошибки → новая .venv; автооткат снимается только после проверки окружения, до шага «База записей»."""

    def setUp(self):
        self.text = (ROOT / "install.ps1").read_text(encoding="utf-8-sig")

    def at(self, needle, start=0):
        i = self.text.find(needle, start)
        self.assertGreaterEqual(i, 0, needle)
        return i

    def test_venv_is_backed_up_after_the_freeze_and_before_the_new_one_is_made(self):
        freeze = self.at("$freezeBefore = Get-PipFreeze")
        backup = self.at("$venvBak = Move-ToBackup $venvDir", freeze)
        rollback = self.at('Add-Rollback ".venv" $venvDir $venvBak', backup)
        create = self.at("& $runtimePy -m venv $venvDir", rollback)
        constraint = self.at("$env:PIP_CONSTRAINT = $constraintFile", backup)
        self.assertLess(create, self.at('Step "6/11"'))
        self.assertLess(constraint, self.at('Step "6/11"'))

    def test_runtime_is_replaced_only_after_it_was_built_and_checked(self):
        build = self.at('Build-PrivateRuntime "$runtimeDir.new"')
        backup = self.at("$runtimeBak = Move-ToBackup $runtimeDir", build)
        rollback = self.at('Add-Rollback "runtime" $runtimeDir $runtimeBak', backup)
        switch = self.at('[IO.Directory]::Move("$runtimeDir.new", $runtimeDir)', rollback)
        self.assertLess(switch, self.at('Step "4/11"'))

    def test_rollback_is_released_after_the_environment_check_and_before_the_database_step(self):
        check = self.at("$venvFacts = Get-RuntimeFacts $py", self.at('Step "7/11"'))
        release = self.at("$script:Rollbacks.Clear()", check)
        self.assertLess(release, self.at('Step "8/11"'))
        self.assertLess(self.at("Remove-Item Env:PIP_CONSTRAINT", self.at('Step "7/11"')), release)

    def test_links_are_refused_before_anything_is_replaced(self):
        step3 = self.at('Step "3/11"')
        links = self.at("Test-IsLink $p", step3)
        self.assertLess(self.at("foreach ($p in @($runtimeDir", step3), links)
        self.assertLess(links, self.at("Test-RuntimeOk $runtimeDir $RuntimeSpec", step3))
        self.assertLess(links, self.at("Build-PrivateRuntime", step3))
        self.assertLess(links, self.at("Move-ToBackup", step3))

    def test_old_code_is_saved_before_files_are_copied_and_comes_back_with_the_rollback(self):
        step4 = self.at('Step "4/11"')
        backup = self.at("Backup-ProgramCode $Target $codeBak", step4)
        rollback = self.at('Add-Rollback "код программы" $Target $codeBak "code" $rootFiles', backup)
        self.assertLess(rollback, self.at("Sync-NameCase $Source $Target -Only $rootFiles", step4))
        self.assertLess(rollback, self.at('Step "5/11"'))
        # откат кода записан раньше откатов runtime и .venv, поэтому возвращается последним и проверка запуска идёт после всех
        self.assertLess(self.at('Add-Rollback "runtime"'), step4)

    def test_packages_the_installer_does_not_install_itself_are_carried_over_before_the_comparison(self):
        step7 = self.at('Step "7/11"')
        carry = self.at("Get-MissingFromFreeze $freezeBefore", step7)
        pip = self.at("pip install --no-deps @missing", carry)
        self.assertLess(pip, self.at("Compare-PipFreeze $freezeBefore", pip))
        self.assertLess(pip, self.at("$script:Rollbacks.Clear()", pip))

    def test_the_rollback_checks_the_whole_pair_after_everything_is_restored(self):
        block = self.text[self.at("function Invoke-Rollbacks"):self.at("# ---------- где лежит конфиг приложения")]
        self.assertLess(block.index("Restore-ProgramCode"), block.index("Test-ProgramRuns"))
        self.assertLess(block.index("$script:Rollbacks.Clear()"), block.index("Test-ProgramRuns"))
        self.assertIn("ОТКАТ НЕ ПОДТВЕРЖДЁН", block)

    def test_the_sqlite_unpack_folder_is_unique_and_only_ours_is_removed(self):
        block = self.text[self.at("function Build-PrivateRuntime"):self.at("function Get-VenvState")]
        self.assertIn("NewGuid", block[block.index("$sqlTmp ="):block.index("$sqlTmp =") + 200])
        # перед распаковкой папка не удаляется (её имя уникально), убирается только своя — после распаковки и при ошибке
        self.assertLess(block.index("Expand-ZipEntries $sqlZip $sqlTmp"), block.index("Remove-DirNoFollow $sqlTmp"))

    def test_copies_of_old_code_are_never_removed_by_the_installer(self):
        block = self.text[self.at("$codeBak = Join-Path"):self.at("Sync-NameCase $Source $Target -Only $rootFiles")]
        for gone in ("Remove-", "Skip 3", "Skip "):
            self.assertNotIn(gone, block, gone)
        self.assertIn("Backup-ProgramCode $Target $codeBak $rootFiles", block)
        final = self.text[self.at("Get-ProgramBackupSummary (Join-Path $Target"):]
        self.assertIn("решение владельца", final[:600])

    def test_code_backup_and_restore_stop_on_every_error(self):
        for name, end in (("function Backup-ProgramCode", "function Restore-ProgramCode"), ("function Restore-ProgramCode", "function Get-ProgramBackupSummary")):
            block = self.text[self.at(name):self.at(end)]
            self.assertNotIn("SilentlyContinue", block, name)
            for line in block.splitlines():
                if any(c in line for c in ("Copy-Item ", "Remove-Item ", "New-Item ")) and not line.lstrip().startswith("#"):
                    self.assertIn("-ErrorAction Stop", line, line)

    def test_free_space_is_checked_before_the_copy_and_the_copy_is_compared_before_the_rollback_is_registered(self):
        block = self.text[self.at("function Backup-ProgramCode"):self.at("function Restore-ProgramCode")]
        self.assertLess(block.index("AvailableFreeSpace"), block.index("Copy-Item"))
        self.assertLess(block.index("Copy-Item"), block.index("копия не совпала"))
        step4 = self.text[self.at('Step "4/11"'):]
        self.assertLess(step4.index("Backup-ProgramCode $Target $codeBak"), step4.index('Add-Rollback "код программы"'))

    def test_restore_compares_size_and_sha256_after_the_return(self):
        block = self.text[self.at("function Restore-ProgramCode"):self.at("function Get-ProgramBackupSummary")]
        self.assertLess(block.index("Copy-Item"), block.index("Get-Sha256Hex $dest"))
        self.assertIn("расхождения с копией", block)

    def test_freeze_lines_that_are_not_carried_are_reported_in_the_result(self):
        carried = self.at("Get-FreezeNotCarried $freezeBefore")
        self.assertLess(carried, self.at("Compare-PipFreeze $freezeBefore", carried))
        self.assertIn("не перенесено", self.text[carried:carried + 400])
        self.assertIn("InstallProblems", self.text[carried:carried + 400])

    def test_manual_rollback_text_returns_the_pair_in_the_automatic_order(self):
        hint = self.text[self.at('$rtHint = ""'):self.at("Вернуться назад вручную")]
        self.assertIn("3)", hint)
        self.assertIn("if ($runtimeBak) {", hint)
        self.assertIn("удалите $runtimeDir и переименуйте $runtimeBak в runtime", hint)
        msg = self.text[self.at("Вернуться назад вручную"):self.at("Вернуться назад вручную") + 700]
        self.assertTrue(msg.index("1)") < msg.index("2)") < msg.index("$rtHint"))
        self.assertIn("$codeBak", msg)

    def test_manual_rollback_removes_only_the_manifest_if_missing_from_the_copy(self):
        msg = self.text[self.at("Вернуться назад вручную"):self.at("Вернуться назад вручную") + 900]
        msg = msg[:msg.index("-ForegroundColor")]
        self.assertIn("Если в $codeBak нет прежнего build-info.json, удалите в папке программы только файл build-info.json", msg)
        self.assertIn("остальные файлы, которых в копии нет, не удаляйте", msg)
        self.assertIn("новые файлы программы при ручном откате остаются, а при автоматическом удаляются", msg)
        for bad in ("удалите файлы", "удалить файлы", "новой версии, которых"):
            self.assertNotIn(bad, msg, bad)
        guide = (ROOT / "docs/guide-install.md").read_text(encoding="utf-8")
        self.assertIn("если в копии нет прежнего `build-info.json`, удалите в папке программы только файл `build-info.json`", guide)
        self.assertIn("новые файлы программы при ручном откате остаются, а при автоматическом удаляются", guide)
        for doc in ("docs/guide-install.md", "docs/development-and-installation.md"):
            text = (ROOT / doc).read_text(encoding="utf-8")
            self.assertNotIn("удалить файлы новой версии", text, doc)
            self.assertNotIn("которых в копии нет — их можно удалить", text, doc)

    def test_build_info_is_always_in_the_copy_and_in_the_return(self):
        always = self.text[self.at("$CodeBackupAlways = @("):][:60]
        self.assertIn('"build-info.json"', always)
        backup = self.text[self.at("function Backup-ProgramCode"):self.at("function Restore-ProgramCode")]
        restore = self.text[self.at("function Restore-ProgramCode"):self.at("function Get-ProgramBackupSummary")]
        self.assertIn("$CodeBackupAlways -contains $f.Name", backup)
        self.assertIn("$NewRootFiles = @($NewRootFiles) + $CodeBackupAlways", restore)

    def test_partial_copy_that_cannot_be_removed_is_reported_as_left_in_place(self):
        block = self.text[self.at("function Backup-ProgramCode"):self.at("function Restore-ProgramCode")]
        message = "Прежняя программа не изменена; неполная копия осталась: $BackupDir, удалите её вручную"
        self.assertLess(block.index("$removed = $false"), block.index(message))
        step4 = self.text[self.at("try { Backup-ProgramCode $Target"):self.at('Add-Rollback "код программы"')]
        self.assertIn('Fail "Не удалось сохранить прежний код программы: $($_.Exception.Message)"', step4)

    def test_fail_returns_the_old_state_before_exit(self):
        fail = self.text[self.at("function Fail($msg)"):self.at("function Check($what)")]
        self.assertLess(fail.index("Invoke-Rollbacks"), fail.index("exit 1"))

    def test_system_python_is_not_searched_any_more(self):
        for gone in ("Get-PyInfo", "$basePyExe", "winget install Python", "py -3"):
            self.assertNotIn(gone, self.text, gone)

    def test_acceptance_mode_skips_the_runtime(self):
        block = self.text[self.at("$runtimeDir = Join-Path $Target"):self.at('Step "4/11"')]
        self.assertIn("if ($AcceptanceCopyOnly)", block)
        self.assertLess(block.index("if ($AcceptanceCopyOnly)"), block.index("Build-PrivateRuntime"))


if __name__ == "__main__":
    unittest.main()
