"""Direct USB camera and microphone capture on supported scrcpy versions."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from ..device import ADBClient
from ..host import recorder_options, stop_recorder
from .base import (
    BackendError,
    BackendUnavailable,
    CaptureRequest,
    CaptureResult,
    iso_now,
)


class ScrcpyBackend:
    name = "scrcpy"

    def __init__(self, adb: ADBClient, executable: str | None = None, help_text: str | None = None):
        self.adb = adb
        self.executable = executable or os.environ.get("SCRCPY") or shutil.which("scrcpy")
        self.help_text = help_text

    def available(self) -> bool:
        return bool(self.executable)

    def _args(self, request: CaptureRequest, output: Path) -> list[str]:
        if not self.executable:
            raise BackendUnavailable("scrcpy is not installed")
        if self.help_text is None:
            result = subprocess.run(
                [self.executable, "--help"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            self.help_text = result.stdout + result.stderr
        flags = self.help_text
        args = [self.executable]
        if request.serial:
            args += ["--serial", request.serial]
        args += ["--no-window" if "--no-window" in flags else "--no-display", "--record", str(output)]
        if "--no-playback" in flags:
            args.append("--no-playback")
        if request.kind in {"photo", "video"}:
            if "--video-source" not in flags or "camera" not in flags:
                raise BackendUnavailable("no direct camera source")
            args.append("--video-source=camera")
            if request.facing:
                if "--camera-facing" not in flags:
                    raise BackendUnavailable("cannot select camera facing")
                args += ["--camera-facing", request.facing]
        if request.kind in {"audio", "video"}:
            if "--audio-source" not in flags or "mic" not in flags:
                raise BackendUnavailable("no microphone source")
            args += ["--audio-source=mic"]
            if "--require-audio" in flags:
                args.append("--require-audio")
            if request.kind == "audio":
                args.append("--no-video")
        elif "--no-audio" in flags:
            args.append("--no-audio")
        return args

    def capture(self, request: CaptureRequest) -> CaptureResult:
        output = (
            request.output_dir
            / {"video": "video.mp4", "audio": "audio.mka", "photo": "still.mp4"}[request.kind]
        )
        args = self._args(request, output)
        started = None
        with tempfile.TemporaryFile() as log:
            env = dict(os.environ)
            if self.adb.executable:
                env["ADB"] = self.adb.executable
            process = subprocess.Popen(args, stdout=log, stderr=log, env=env, **recorder_options())
            try:
                deadline = time.monotonic() + 15
                while process.poll() is None and not output.exists():
                    if time.monotonic() >= deadline or request.stopped():
                        raise BackendError("scrcpy did not start a stream")
                    time.sleep(0.1)
                if process.poll() is None:
                    started = iso_now()
                    request.on_start(self.name)
                    deadline = time.monotonic() + (request.duration or 1.5)
                    while process.poll() is None and not request.stopped() and time.monotonic() < deadline:
                        time.sleep(0.08)
            finally:
                stop_recorder(process)
                request.on_finish()
            if process.returncode not in (0, 130, -2) or started is None:
                log.seek(0)
                raise BackendError("scrcpy failed: " + log.read().decode(errors="replace")[-700:])
        if request.kind == "photo":
            still = request.output_dir / "photo.jpg"
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-y",
                    "-i",
                    str(output),
                    "-vf",
                    "thumbnail=20",
                    "-frames:v",
                    "1",
                    str(still),
                ],
                capture_output=True,
                timeout=30,
                check=True,
            )
            output.unlink()
            output = still
        return CaptureResult(
            self.name,
            request.kind,
            [str(output)],
            started,
            iso_now(),
            {"command": args, "requested_seconds": request.duration},
        )
