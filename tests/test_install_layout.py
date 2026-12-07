"""Публикация, повтор, удаление и настройки Claude в синтетических папках."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import buildinfo
import install_client
import install_layout
import storage


class InstallerLayoutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="layout-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.target = self.root / "program"
        self.data = self.root / "data"
        self.source.mkdir()
        self.target.mkdir()
        for name in (*buildinfo.INSTALL_ROOT_FILES, "buildinfo.py", "server.py"):
            (self.source / name).write_text('VERSION = "2099.1.1.1"\n', encoding="utf-8")

    def install(self):
        buildinfo.stage_application(self.source, self.target)
        return install_layout.publish_installation(self.source, self.target, self.data)

    def test_install_creates_empty_v5_and_removal_plan_excludes_data_and_changed_files(self):
        first = self.install()
        self.assertEqual(first["layout"], 1)
        db = self.data / "state.sqlite3"
        self.assertEqual(set(self.data.iterdir()), {db})
        store = storage.open_snapshot_readonly(db)
        try:
            self.assertEqual(store.current_identity()["display_name"], "")
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM recordings").fetchone()[0], 0)
        finally:
            store.close()
        changed = self.target / "app/buildinfo.py"
        changed.write_text("# user edited", encoding="utf-8")
        unknown = self.target / "hf.txt"
        unknown.write_text("synthetic", encoding="utf-8")
        before = db.read_bytes()
        plan = install_layout.uninstall_report(self.target, self.data)
        self.assertNotIn("app/buildinfo.py", plan["files"])
        self.assertNotIn("hf.txt", plan["files"])
        self.assertIn("app/server.py", plan["files"])
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(changed.read_text(encoding="utf-8"), "# user edited")
        self.assertEqual(unknown.read_text(encoding="utf-8"), "synthetic")
        self.assertTrue((self.target / "app/server.py").exists())

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell removal")
    def test_powershell_removes_only_approved_files_and_owned_environment(self):
        for path in (self.target / "runtime/base.bin", buildinfo.windows_venv_python(self.target).with_name("launcher.bin"),
                     self.target / "cache/pip/download.bin"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic environment")
        self.install()
        report = install_layout.uninstall_report(self.target, self.data)
        self.assertIn("runtime/base.bin", report["files"])
        self.assertIn("cache/pip/download.bin", report["files"])
        previous = self.target / "runtime/notes.txt"
        previous.write_text("keep", encoding="utf-8")
        modified = self.target / "app/buildinfo.py"
        modified.write_text("# user edited after seeing the report", encoding="utf-8")
        operation = self.target / "install-operation.json"
        record = {"schema": 1, "action": "uninstall", "target_dir": str(self.target), "data_dir": str(self.data),
                  "files": report["files"], "manifest_sha256": report["manifest_sha256"]}
        operation.write_text(json.dumps(record), encoding="utf-8")
        repo = buildinfo.installation_root(Path(__file__).resolve().parents[1])
        script = r"""
$ErrorActionPreference = 'Stop'
$root = $env:RT_TEST_REPO
$Target = $env:RT_TEST_TARGET
$passportPath = Join-Path $Target 'build-info.json'
$operationPath = Join-Path $Target 'install-operation.json'
Import-Module (Join-Path $root 'install-runtime.psm1')
$tokens = $null
$errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile((Join-Path $root 'install.ps1'), [ref]$tokens, [ref]$errors)
foreach ($func in $ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]}, $true)) {
    if ($func.Name -in @('Get-InstallFileHash','Write-InstallOperation','Complete-VerifiedRemoval','Remove-VerifiedInstallation')) {
        . ([scriptblock]::Create($func.Extent.Text))
    }
}
$record = Get-Content -LiteralPath $operationPath -Raw -Encoding UTF8 | ConvertFrom-Json
Remove-VerifiedInstallation $record
"""
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            env=dict(os.environ, RT_TEST_REPO=str(repo), RT_TEST_TARGET=str(self.target)),
            capture_output=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr).decode(errors="replace"))
        self.assertTrue((self.data / "state.sqlite3").is_file())
        self.assertEqual(modified.read_text(encoding="utf-8"), "# user edited after seeing the report")
        self.assertEqual(previous.read_text(encoding="utf-8"), "keep")
        self.assertFalse(operation.exists())
        self.assertFalse((self.target / "cache/pip/download.bin").exists())
        self.assertFalse((self.target / ".venv").exists())
        self.assertFalse((self.target / "runtime/base.bin").exists())

    def reserve(self, name, *, extra=None):
        folder = self.target / name
        files = {}
        for relative, text in ((".venv/Lib/site-packages/mod.py", "pkg"), ("runtime/python.exe", "py")):
            path = folder.joinpath(*relative.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            files[relative] = buildinfo.file_hash(path)
        (folder / "runtime/runtime-info.json").write_text(json.dumps({"by": "install.ps1"}), encoding="utf-8")
        (folder / install_layout.ENVIRONMENT_INVENTORY).write_text(
            json.dumps({"schema": 1, "files": files}), encoding="utf-8")
        if extra:
            (folder / extra).parent.mkdir(parents=True, exist_ok=True)
            (folder / extra).write_text("user", encoding="utf-8")
        return folder

    def test_next_successful_update_retires_older_environment_reserves_by_inventory(self):
        self.install()
        old = self.reserve("environment.previous-" + "a" * 32)
        changed = self.reserve("environment.previous-" + "b" * 32, extra=".venv/notes.txt")
        current = self.reserve("environment.previous-" + "c" * 32)
        foreign = self.target / "environment.previous-other"
        foreign.mkdir()
        self.assertEqual(install_layout.retire_reserved_environments(self.target, keep=current.name),
                         [str(changed)])
        self.assertFalse(old.exists())
        # the unknown file and the inventory that explains the reserve stay
        self.assertEqual(sorted(p.relative_to(changed).as_posix() for p in changed.rglob("*") if p.is_file()),
                         [".venv/notes.txt", install_layout.ENVIRONMENT_INVENTORY])
        self.assertTrue((current / "runtime/python.exe").is_file())
        self.assertTrue(foreign.is_dir())
        (self.source / "server.py").write_text('VERSION = "2099.1.1.2"\n', encoding="utf-8")
        summary = self.install()
        self.assertEqual(summary["kept_previous_environments"], [str(changed)])
        self.assertFalse(current.exists())

    def test_update_preserves_existing_database_and_refuses_a_different_data_dir(self):
        self.install()
        db = self.data / "state.sqlite3"
        before = db.read_bytes()
        (self.source / "server.py").write_text('VERSION = "2099.1.1.2"', encoding="utf-8")
        buildinfo.stage_application(self.source, self.target)
        with self.assertRaisesRegex(ValueError, "отличается"):
            install_layout.publish_installation(self.source, self.target, self.root / "different-data")
        install_layout.publish_installation(self.source, self.target, self.data)
        self.assertEqual(db.read_bytes(), before)
        self.assertFalse((self.target / "app.old").exists())

    def test_update_preserves_changed_obsolete_files_and_keeps_stale_when_requested(self):
        for name in ("obsolete.py", "changed.py"):
            (self.source / name).write_bytes(b"# previous delivery")
        self.install()
        for name in ("obsolete.py", "changed.py"):
            (self.source / name).unlink()
        changed = self.target / "app/changed.py"
        changed.write_bytes(b"# user edit")
        plan = install_layout.check_installed_application(self.source, self.target, self.data)
        self.assertIn("obsolete.py", plan["stale"])
        self.assertIn("changed.py", plan["preserved"])
        buildinfo.stage_application(self.source, self.target)
        install_layout.publish_installation(self.source, self.target, self.data, keep_stale=True)
        self.assertEqual(changed.read_bytes(), b"# user edit")
        self.assertEqual((self.target / "app/obsolete.py").read_bytes(), b"# previous delivery")

    def test_resumes_after_database_creation_with_the_same_database(self):
        buildinfo.stage_application(self.source, self.target)
        with patch.object(install_layout, "publish_root_files", side_effect=PermissionError("blocked")):
            with self.assertRaises(PermissionError):
                install_layout.publish_installation(self.source, self.target, self.data)
        db = self.data / "state.sqlite3"
        before = db.read_bytes()
        self.assertTrue((self.target / buildinfo.INSTALL_OPERATION).is_file())
        self.assertFalse((self.target / buildinfo.MANIFEST).exists())
        install_layout.publish_installation(self.source, self.target, self.data)
        self.assertEqual(db.read_bytes(), before)
        self.assertFalse((self.target / buildinfo.INSTALL_OPERATION).exists())

    def test_refuses_occupied_data_and_never_opens_unknown_target_for_uninstall(self):
        self.data.mkdir()
        note = self.data / "reserved.json"
        note.write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Папка данных занята"):
            self.install()
        with self.assertRaisesRegex(ValueError, "паспорт"):
            install_layout.uninstall_report(self.target, self.data)
        self.assertEqual(note.read_text(encoding="utf-8"), "keep")
        self.assertFalse((self.target / "app").exists())


class ClaudeConnectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="claude-layout-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "claude.json"
        self.data = self.root / "data"
        self.target = self.root / "program"

    def test_existing_connection_backup_contains_only_reconstructable_fields(self):
        old_target = self.root / "old"
        command = str(buildinfo.windows_venv_python(old_target))
        args = [str(old_target / "app" / "server.py")]
        original = {"theme": {"width": 10000000000000001}, "mcpServers": {
            "other": {"command": "other", "env": {"TOKEN": "synthetic-other"}},
            "rus-transcriber": {"command": command, "args": args,
                                "env": {"HF_TOKEN": "synthetic-token", "OTHER": "synthetic-secret"}},
        }}
        self.path.write_text(json.dumps(original), encoding="utf-8-sig")
        before = self.path.read_bytes()
        with self.assertRaises(install_client.OtherInstallation):
            install_client.change_connection(self.path, self.target, self.data)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(self.data.exists())
        self.assertTrue(install_client.change_connection(self.path, self.target, self.data, replace_other=True))
        updated = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(updated["theme"], original["theme"])
        self.assertEqual(updated["mcpServers"]["other"], original["mcpServers"]["other"])
        replaced = updated["mcpServers"]["rus-transcriber"]["env"]
        self.assertEqual(replaced["HF_TOKEN"], "synthetic-token")
        self.assertNotIn("OTHER", replaced)
        backup, = (self.data / "backups/install").iterdir()
        saved = json.loads(backup.read_text(encoding="utf-8"))
        self.assertEqual(saved["rus-transcriber"], {"command": command, "args": args})
        self.assertEqual(Path(saved["config"]), self.path)
        self.assertIn("created_at", saved)
        self.assertFalse(install_client.change_connection(self.path, self.target, self.data))
        self.assertEqual(list(backup.parent.iterdir()), [backup])
        self.assertFalse(install_client.change_connection(self.path, old_target, self.data, remove=True))
        self.assertTrue(install_client.change_connection(self.path, self.target, self.data, remove=True))

    def test_replacement_takes_a_new_token_or_the_placeholder_without_a_saved_one(self):
        old_target = self.root / "old"
        entry = {"command": str(buildinfo.windows_venv_python(old_target)),
                 "args": [str(old_target / "app/server.py")]}
        for saved_env, token, expected in (
                ({"HF_TOKEN": "synthetic-token"}, "synthetic-new", "synthetic-new"),
                ({}, None, install_client.TOKEN_PLACEHOLDER),
                ({"HF_TOKEN": " "}, None, install_client.TOKEN_PLACEHOLDER)):
            with self.subTest(saved_env=saved_env, token=token):
                self.path.write_text(json.dumps({"mcpServers": {"rus-transcriber": dict(entry, env=saved_env)}}),
                                     encoding="utf-8")
                self.assertTrue(install_client.change_connection(
                    self.path, self.target, self.data, token=token, replace_other=True))
                active = json.loads(self.path.read_text(encoding="utf-8"))
                self.assertEqual(active["mcpServers"]["rus-transcriber"]["env"]["HF_TOKEN"], expected)

    def test_same_installation_keeps_the_saved_token(self):
        command = str(buildinfo.windows_venv_python(self.target))
        server = str(self.target / "app/server.py")
        self.path.write_text(json.dumps({"mcpServers": {"rus-transcriber": {
            "command": command, "args": [server], "env": {"HF_TOKEN": "synthetic-token"},
        }}}), encoding="utf-8")
        self.assertTrue(install_client.change_connection(self.path, self.target, self.data))
        active = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(active["mcpServers"]["rus-transcriber"]["env"]["HF_TOKEN"], "synthetic-token")

    def test_refuses_to_change_another_setting_with_a_high_precision_number(self):
        raw = b'{"a": 0.12345678901234567890123456789, "mcpServers": {}}'
        self.path.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "изменение других настроек"):
            install_client.change_connection(self.path, self.target, self.data)
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertFalse(self.data.exists())
