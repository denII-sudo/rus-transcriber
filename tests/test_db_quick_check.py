import tempfile
import unittest
from pathlib import Path
from unittest import mock

import paths
import storage


class QuickCheckTests(unittest.TestCase):
    def test_main_is_checked_once_before_writable_open(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.sqlite3"
            storage.initialize(path).close()
            with mock.patch.object(paths, "STATE_DB", path), \
                    mock.patch.object(storage, "quick_check", wraps=storage.quick_check) as check:
                storage.open_store(path).close()
                storage.open_store(path).close()
                self.assertEqual(check.call_count, 1)

    def test_failed_check_blocks_writable_open(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.sqlite3"
            storage.initialize(path).close()
            with mock.patch.object(paths, "STATE_DB", path), \
                    mock.patch.object(storage, "quick_check", side_effect=storage.StorageError("damaged")):
                with self.assertRaisesRegex(storage.StorageError, "damaged"):
                    storage.open_store(path)
            storage.open_store_readonly(path).close()

    def test_broken_database_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.sqlite3"
            path.write_bytes(b"not a database")
            with self.assertRaises(storage.StorageError):
                storage.quick_check(path)


if __name__ == "__main__":
    unittest.main()
