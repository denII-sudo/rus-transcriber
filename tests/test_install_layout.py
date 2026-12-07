"""Публикация, повтор, удаление и настройки Claude в синтетических папках."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import buildinfo
import install_client
import install_database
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
        return install_database.publish_installation(self.source, self.target, self.data)

    def test_install_creates_empty_v5_and_uninstall_preserves_data_and_changed_files(self):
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
        plan = install_database.uninstall_application(self.target, self.data)
        self.assertNotIn("app/buildinfo.py", plan["files"])
        self.assertNotIn("hf.txt", plan["files"])
        self.assertIn("app/server.py", plan["files"])
        install_database.uninstall_application(self.target, self.data, apply=True)
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(changed.read_text(encoding="utf-8"), "# user edited")
        self.assertEqual(unknown.read_text(encoding="utf-8"), "synthetic")
        self.assertFalse((self.target / "app/server.py").exists())

    def test_update_preserves_existing_database_and_refuses_a_different_data_dir(self):
        self.install()
        db = self.data / "state.sqlite3"
        before = db.read_bytes()
        (self.source / "server.py").write_text('VERSION = "2099.1.1.2"', encoding="utf-8")
        buildinfo.stage_application(self.source, self.target)
        with self.assertRaisesRegex(ValueError, "отличается"):
            install_database.publish_installation(self.source, self.target, self.root / "different-data")
        install_database.publish_installation(self.source, self.target, self.data)
        self.assertEqual(db.read_bytes(), before)
        self.assertFalse((self.target / "app.old").exists())

    def test_resumes_after_database_creation_with_the_same_database(self):
        buildinfo.stage_application(self.source, self.target)
        with patch.object(install_database, "publish_root_files", side_effect=PermissionError("blocked")):
            with self.assertRaises(PermissionError):
                install_database.publish_installation(self.source, self.target, self.data)
        db = self.data / "state.sqlite3"
        before = db.read_bytes()
        self.assertTrue((self.target / buildinfo.INSTALL_OPERATION).is_file())
        self.assertFalse((self.target / buildinfo.MANIFEST).exists())
        install_database.publish_installation(self.source, self.target, self.data)
        self.assertEqual(db.read_bytes(), before)
        self.assertFalse((self.target / buildinfo.INSTALL_OPERATION).exists())

    def test_refuses_occupied_data_and_never_opens_unknown_target_for_uninstall(self):
        self.data.mkdir()
        note = self.data / "reserved.json"
        note.write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Папка данных занята"):
            self.install()
        with self.assertRaisesRegex(ValueError, "паспорт"):
            install_database.uninstall_application(self.target, self.data, apply=True)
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
        command = str(old_target / ".venv" / "Scripts" / "python.exe")
        args = [str(old_target / "app" / "server.py")]
        original = {"theme": {"width": 10000000000000001}, "mcpServers": {
            "other": {"command": "other", "env": {"TOKEN": "synthetic-other"}},
            "rus-transcriber": {"command": command, "args": args,
                                "env": {"HF_TOKEN": "synthetic-token", "OTHER": "synthetic-secret"}},
        }}
        self.path.write_text(json.dumps(original), encoding="utf-8-sig")
        self.assertTrue(install_client.change_connection(self.path, self.target, self.data))
        updated = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(updated["theme"], original["theme"])
        self.assertEqual(updated["mcpServers"]["other"], original["mcpServers"]["other"])
        self.assertEqual(updated["mcpServers"]["rus-transcriber"]["env"]["HF_TOKEN"], "synthetic-token")
        backup, = (self.data / "backups/install").iterdir()
        self.assertEqual(json.loads(backup.read_text(encoding="utf-8")),
                         {"rus-transcriber": {"command": command, "args": args}})
        self.assertFalse(install_client.change_connection(self.path, self.target, self.data))
        self.assertEqual(list(backup.parent.iterdir()), [backup])
        self.assertFalse(install_client.change_connection(self.path, old_target, self.data, remove=True))
        self.assertTrue(install_client.change_connection(self.path, self.target, self.data, remove=True))

    def test_refuses_to_change_another_setting_with_a_high_precision_number(self):
        raw = b'{"a": 0.12345678901234567890123456789, "mcpServers": {}}'
        self.path.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "изменение других настроек"):
            install_client.change_connection(self.path, self.target, self.data)
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertFalse(self.data.exists())
