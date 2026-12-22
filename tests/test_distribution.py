"""Verify both the standalone skill and the repository installer without a phone."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "android-watcher"


class DistributionTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="watcher project ")
        self.addCleanup(work.cleanup)
        self.home = Path(work.name)
        self.env = dict(
            os.environ, HOME=str(self.home), USERPROFILE=str(self.home), PYTHONDONTWRITEBYTECODE="1"
        )
        for key in (
            "CODEX_HOME",
            "WATCHER_SKILLS_DIR",
            "WATCHER_BIN_DIR",
            "WATCHER_DEVICE_LABELS",
            "PYTHONPATH",
        ):
            self.env.pop(key, None)
        self.cli = self.home / ".local/bin/watcher"
        if os.name == "nt":
            self.cli = self.cli.with_suffix(".cmd")
        self.installed = self.home / ".codex/skills/android-watcher"

    def install(self, **kwargs):
        return subprocess.run(
            [sys.executable, str(ROOT / "install.py")] if os.name == "nt" else [str(ROOT / "install.sh")],
            cwd=self.home,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
            **kwargs,
        )

    def test_install_and_run_from_another_project(self):
        self.install(check=True)
        self.install(check=True)
        if os.name == "nt":
            self.assertFalse(self.installed.is_symlink())
            self.assertEqual((self.installed / "SKILL.md").read_bytes(), (SKILL / "SKILL.md").read_bytes())
        else:
            self.assertTrue(self.installed.samefile(SKILL))
            self.assertTrue(self.cli.samefile(ROOT / "watcher"))
        result = subprocess.run(
            [str(self.cli), "--help"],
            cwd=self.home,
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertIn("doctor", result.stdout)

    @unittest.skipIf(os.name == "nt", "POSIX symlink migration")
    def test_migrate_only_the_old_link_for_this_checkout(self):
        self.installed.parent.mkdir(parents=True)
        self.installed.symlink_to(ROOT / "skills/android-watcher")
        self.install(check=True)
        self.assertTrue(self.installed.samefile(SKILL))

    @unittest.skipIf(os.name == "nt", "POSIX symlink migration")
    def test_conflict_keeps_foreign_link_and_does_not_install_cli(self):
        self.installed.parent.mkdir(parents=True)
        unrelated = self.home / "other-checkout/skills/android-watcher"
        self.installed.symlink_to(unrelated)
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.installed.readlink(), unrelated)
        self.assertFalse(self.cli.is_symlink())

    def test_conflict_keeps_existing_skill(self):
        self.installed.mkdir(parents=True)
        existing = self.installed / "SKILL.md"
        existing.write_text("user copy")
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(existing.read_text(), "user copy")
        self.assertFalse(self.cli.exists())

    def test_conflict_keeps_existing_launcher(self):
        self.cli.parent.mkdir(parents=True)
        self.cli.write_text("existing command")
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.cli.read_text(), "existing command")
        self.assertFalse(self.installed.is_symlink())

    def test_standalone_copy(self):
        shutil.copytree(SKILL, self.installed, ignore=shutil.ignore_patterns("__pycache__"))
        subprocess.run(
            [sys.executable, "-I", "-B", str(self.installed / "scripts/watcher.py"), "--help"],
            env=self.env,
            cwd=self.home,
            check=True,
            capture_output=True,
            timeout=10,
        )
        # Use the copied package only. The checkout and optional locales are absent.
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                """
from scripts.adapters.ui import accessibility_controls
from scripts.backends.browser import BrowserBackend
from scripts.device import ADBClient

xml = '<hierarchy><node package="test" enabled="true" clickable="true" text="Take photo" bounds="[0,0][30,50]"/></hierarchy>'
assert accessibility_controls(xml, "test")["@photo"] == (15, 25)
assert BrowserBackend(ADBClient("adb"), "test").asset.is_file()
""",
            ],
            env=self.env,
            cwd=self.installed,
            check=True,
            timeout=10,
        )

    def test_skill_files_and_links(self):
        self.assertIn("name: android-watcher\n", (SKILL / "SKILL.md").read_text(encoding="utf-8"))
        self.assertIn("$android-watcher", (SKILL / "agents/openai.yaml").read_text(encoding="utf-8"))
        for path in SKILL.rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                self.assertFalse(path.is_symlink(), str(path))
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"[\u3400-\u9fff]", str(path))
        for doc in [ROOT / "README.md", *SKILL.rglob("*.md")]:
            for target in re.findall(r"\]\(([^)#]+)\)", doc.read_text(encoding="utf-8")):
                if "://" not in target:
                    self.assertTrue((doc.parent / target).exists(), f"{doc.name} links to {target}")
