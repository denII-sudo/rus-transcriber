"""Проверки таймаута запуска модуля тестов на синтетической задержке."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

from run_module_timed import run_command


class TimedRunnerTests(unittest.TestCase):
    def test_timeout_stops_synthetic_sleep(self):
        with tempfile.TemporaryDirectory(prefix="rt-timeout-test-") as root:
            sandbox = Path(root)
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
            )
            result = run_command(
                [sys.executable, "-B", "-c", "import time; time.sleep(30)"],
                cwd=sandbox,
                env=env,
                timeout=0.2,
                output_path=sandbox / "sleep.log",
            )

        self.assertTrue(result.timed_out)
        self.assertLess(result.elapsed, 10)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
