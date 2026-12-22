"""Android intent resolution, camera metadata and fresh media discovery."""

from __future__ import annotations

import re
import shlex
from pathlib import PurePosixPath

from ..device import ADBClient, DeviceError

ACTIONS = {
    "photo": "android.media.action.STILL_IMAGE_CAMERA",
    "video": "android.media.action.VIDEO_CAPTURE",
    "audio": "android.provider.MediaStore.RECORD_SOUND",
    "browser": "android.intent.action.VIEW",
}
TABLES = {"photo": "images", "video": "video", "audio": "audio"}
EXTENSIONS = {
    "photo": (".jpg", ".jpeg", ".png", ".webp", ".heic"),
    "video": (".mp4", ".3gp", ".mkv", ".webm"),
    "audio": (".mp3", ".m4a", ".amr", ".3gp", ".wav", ".ogg", ".opus", ".mka", ".aac", ".flac"),
}


def resolve(adb: ADBClient, serial: str, kind: str) -> str | None:
    args = ["cmd", "package", "resolve-activity", "--brief", "-a", ACTIONS[kind]]
    if kind == "browser":
        args += ["-d", "http://127.0.0.1:8765/"]
    response = adb.shell(serial, args, timeout=6)
    if response.returncode or "Unknown command" in response.stdout:
        response = adb.shell(serial, ["pm", *args[2:]], timeout=6)
    output = response.stdout
    component = re.search(r"(?m)^([\w.]+)/([\w.$]+)\s*$", output)
    if component and "ResolverActivity" not in component[2]:
        return component[1]
    return None


def camera_info(dump: str) -> dict:
    count = re.search(r"(?:Number of camera devices|Device count)\s*[:=]\s*(\d+)", dump, re.I)
    facing = dict(
        (idx, side.lower())
        for idx, side in re.findall(
            r"(?im)^== Camera HAL device [^\n]*/(\d+) [^\n]+static information:[^\n]*\n(?: [^\n]*\n){0,10}\s*Facing:\s*(Back|Front|External)",
            dump,
        )
    )
    for idx, side in re.findall(r"(?i)Camera ID:\s*(\d+)[^\n]*Facing:\s*(Back|Front|External)", dump):
        facing[idx] = side.lower()
    # Camera2 reports typed metadata instead of legacy parameters. Keep each
    # lens direction scoped to its own static section.
    sections = re.split(
        r"(?im)^(?:== Camera HAL device [^\n]*/([\w.-]+) [^\n]*static information[^\n]*|Camera (?:ID:\s*)?([\w.-]+) static metadata[^\n]*)\n",
        dump,
    )
    for i in range(1, len(sections), 3):
        camera_id = sections[i] or sections[i + 1]
        metadata = sections[i + 2].split("\n==", 1)[0]
        lens = re.search(
            r"android\.lens\.facing\b(?:[^\n]*\n\s*|[^\n]*?[=:]\s*)\[\s*(FRONT|BACK|EXTERNAL|[012])\s*\]",
            metadata,
            re.I,
        )
        if lens:
            side = lens[1].lower()
            facing.setdefault(camera_id, {"0": "front", "1": "back", "2": "external"}.get(side, side))
    result = {"count": int(count[1]) if count else len(facing), "facing": facing}
    for label in ("picture", "video"):
        sizes = re.findall(rf"\b{label}-size-values:\s*([\dx,]+)", dump)
        result[label + "_sizes"] = list(
            dict.fromkeys(res for line in sizes for res in re.findall(r"\d+x\d{3,}", line))
        )
    for block in re.findall(
        r"android\.scaler\.availableStreamConfigurations\b[^\n]*\n((?:[ \t]*\[[^\n]+\][ \t]*\n?)+)", dump
    ):
        for fmt, width, height in re.findall(
            r"\[\s*(BLOB|JPEG|33|IMPLEMENTATION_DEFINED|34|YUV_420_888|35)\s+(\d+)\s+(\d+)\s+(?:OUTPUT|0)\s*\]",
            block,
        ):
            key = "picture_sizes" if fmt in {"BLOB", "JPEG", "33"} else "preview_sizes"
            sizes = result.setdefault(key, [])
            size = f"{width}x{height}"
            if size not in sizes:
                sizes.append(size)
    return result


def active_camera(dump: str, package: str) -> str | None:
    clients = re.search(r"Active Camera Clients:\s*\[(.*?)\]", dump, re.S)
    if clients:
        for idx, app in re.findall(
            r'Camera ID:\s*"?([\w.-]+)"?,[^\n]*Client Package Name:\s*([\w.]+)', clients[1]
        ):
            if app == package:
                return idx
    return None


class MediaChanges:
    """Use a high-water mark or a directory snapshot. Never select the latest existing file."""

    def __init__(self, adb: ADBClient, serial: str, kind: str, *, recorder_dirs=()):
        self.adb, self.serial, self.kind = adb, serial, kind
        self.uri = f"content://media/external/{TABLES[kind]}/media"
        self.baseline = self.latest_id()
        self.sources = {}
        self.directories = (
            (
                "/sdcard/Recordings",
                "/sdcard/Recordings/Voice Recorder",
                "/sdcard/Sounds",
                "/sdcard/Music/Recordings",
                *recorder_dirs,
            )
            if kind == "audio"
            else ("/sdcard/DCIM/Camera",)
        )
        self.before = self.snapshot() if kind == "audio" or self.baseline is None else None

    def latest_id(self):
        result = self.adb.shell(
            self.serial,
            ["content", "query", "--uri", self.uri, "--projection", "_id", "--sort", "_id DESC LIMIT 1"],
            timeout=8,
        )
        if "Row:" not in result.stdout and "No result found" not in result.stdout:
            # Scoped MediaStore commonly rejects LIMIT in the sort expression.
            query = ["content", "query", "--uri", self.uri, "--projection", "_id", "--sort", "_id DESC"]
            result = self.adb.shell(self.serial, shlex.join(query) + " | head -n 1", timeout=8)
        match = re.search(r"Row: \d+ _id=(\d+)", result.stdout)
        if match:
            return int(match[1])
        return 0 if "No result found" in result.stdout else None

    def snapshot(self) -> dict[str, int]:
        patterns = " ".join(shlex.quote(directory) + "/*" for directory in self.directories)
        result = self.adb.shell(self.serial, 'stat -c "%s|%n" ' + patterns + " 2>/dev/null", timeout=8)
        if result.stderr.strip():
            raise DeviceError("cannot read media directories: " + result.stderr.strip())
        return {
            path: int(size)
            for size, path in re.findall(r"(?m)^(\d+)\|(/sdcard/.+)$", result.stdout)
            if path.lower().endswith(EXTENSIONS[self.kind])
        }

    def fresh(self) -> dict[str, int]:
        if self.before is not None:
            files = {p: n for p, n in self.snapshot().items() if p not in self.before and n > 0}
            if files or self.baseline is None:
                return files
        files = {}
        for column in ("_data", "_display_name"):
            result = self.adb.shell(
                self.serial,
                [
                    "content",
                    "query",
                    "--uri",
                    self.uri,
                    "--projection",
                    f"_id:{column}:_size",
                    "--where",
                    f"_id>{self.baseline}",
                ],
                timeout=8,
            )
            if "No result found" in result.stdout:
                break
            if result.returncode or "Row:" not in result.stdout:
                continue
            rows = re.findall(rf"Row: \d+ _id=(\d+), {column}=([^\n]*?), _size=(\d+)", result.stdout)
            if not rows or (
                column == "_data"
                and any(not path.startswith(("/storage/", "/sdcard/")) for _, path, _ in rows)
            ):
                continue
            for idx, name, size in rows:
                if (
                    int(idx) <= self.baseline
                    or not int(size)
                    or not name.lower().endswith(EXTENSIONS[self.kind])
                ):
                    continue
                if ".." in PurePosixPath(name).parts:
                    continue
                uri = f"{self.uri}/{int(idx)}"
                key = name if column == "_data" else uri
                self.sources[key] = (uri, PurePosixPath(name).suffix.lower())
                files[key] = int(size)
            break
        return files

    def export(self, remote, directory):
        """Use MediaStore's read API if the provider hides the path or direct pull is denied."""
        uri, suffix = self.sources.get(remote, (None, PurePosixPath(remote).suffix.lower()))
        target = directory / (self.kind + suffix)
        if remote != uri:
            try:
                self.adb.pull(self.serial, remote, str(target))
                return target
            except DeviceError:
                if not uri:
                    raise
        self.adb.read_content(self.serial, uri, target)
        return target
