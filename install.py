#!/usr/bin/env python3
"""Install the standalone skill and CLI without administrator privileges."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILL = ROOT / "android-watcher"
LAUNCHER = ROOT / "watcher"


def conflict(path: Path):
    raise SystemExit(f"Existing path left untouched: {path}")


def install_links(skill: Path, launcher: Path):
    legacy = ROOT / "skills/android-watcher"
    migrate = skill.is_symlink() and skill.readlink() == legacy and not legacy.exists()
    for src, dest in ((SKILL, skill), (LAUNCHER, launcher)):
        if dest == skill and migrate:
            continue
        if dest.is_symlink() and dest.exists() and dest.samefile(src):
            continue
        if dest.is_symlink() or dest.exists():
            conflict(dest)
    if not launcher.is_symlink():
        launcher.symlink_to(LAUNCHER)
    if migrate:
        skill.unlink()
    if not skill.is_symlink():
        skill.symlink_to(SKILL, target_is_directory=True)


def install_windows(skill: Path, launcher: Path):
    # Directory links can require Developer Mode or elevation. Copy plain files instead.
    # Keep paths in a Python file so cmd.exe never has to decode the checkout path.
    cmd = launcher.with_suffix(".cmd")
    entries = {
        launcher: f"import runpy\nrunpy.run_path({ascii(str(LAUNCHER))}, run_name='__main__')\n",
        cmd: '@echo off\npython "%~dp0watcher" %*\n',
    }
    for path, content in entries.items():
        if path.is_symlink() or (
            path.exists() and (not path.is_file() or path.read_text(encoding="utf-8") != content)
        ):
            conflict(path)
    if skill.is_symlink() or (skill.exists() and not (skill / "SKILL.md").is_file()):
        conflict(skill)
    if skill.exists():
        # Never overwrite a local edit or a different version of the standalone skill.
        for src in SKILL.rglob("*"):
            if src.is_file() and "__pycache__" not in src.parts:
                target = skill / src.relative_to(SKILL)
                if not target.is_file() or target.read_bytes() != src.read_bytes():
                    conflict(target)
    else:
        shutil.copytree(SKILL, skill, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for path, content in entries.items():
        if not path.exists():
            with path.open("x", encoding="utf-8") as output:
                output.write(content)
    return cmd


def main():
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    skill = Path(os.environ.get("WATCHER_SKILLS_DIR") or codex / "skills") / SKILL.name
    launcher = Path(os.environ.get("WATCHER_BIN_DIR") or home / ".local/bin") / "watcher"
    if not (SKILL / "SKILL.md").is_file() or not LAUNCHER.is_file():
        raise SystemExit("Run the installer from a complete checkout.")
    for path in (skill, launcher):
        path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        launcher = install_windows(skill, launcher)
    else:
        install_links(skill, launcher)
    print(f"Installed {launcher} and {skill}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        main()
    except (OSError, UnicodeError) as exc:
        sys.exit(f"Installation failed: {exc}")
