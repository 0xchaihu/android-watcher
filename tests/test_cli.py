import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "android-watcher/scripts/watcher.py"


class CLITests(unittest.TestCase):
    def test_help(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn("doctor", result.stdout)

    def test_missing_adb_is_structured(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "devices"],
            capture_output=True,
            text=True,
            env=dict(os.environ, ADB=str(ROOT / "does-not-exist/adb"), PYTHONDONTWRITEBYTECODE="1"),
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("ToolUnavailable", result.stdout)


if __name__ == "__main__":
    unittest.main()
