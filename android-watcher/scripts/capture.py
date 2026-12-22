"""Capture run directories, event markers, and analysis report generation."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .analysis import analyze_audio, analyze_image, analyze_imu, analyze_video
from .backends.base import CaptureResult, iso_now
from .host import file_lock


class CaptureRun:
    def __init__(self, root: str | os.PathLike[str] | None = None, *, path: Path | None = None):
        if path is not None:
            self.path = Path(path)
        else:
            base = Path(root or os.environ.get("WATCHER_CAPTURE_DIR", Path.cwd() / "capture"))
            self.path = base / f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{secrets.token_hex(3)}"
        self.path = self.path.resolve()
        self.path.mkdir(parents=True, exist_ok=True)
        self.events_path = self.path / "events.json"
        if not self.events_path.exists():
            self.write_json(self.events_path, [])

    def write_json(self, path: Path, value: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name("." + path.name + "-" + secrets.token_hex(5))
        temp.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        temp.replace(path)

    def save_device(self, device: Any, report: Any | None = None) -> None:
        data = device.to_dict() if hasattr(device, "to_dict") else device
        if report is not None:
            data = {
                "device": data,
                "capabilities": report.to_dict() if hasattr(report, "to_dict") else report,
            }
        self.write_json(self.path / "device.json", data)

    def mark(self, message: str, **metadata: Any) -> dict[str, Any]:
        with file_lock(self.path / ".events.lock"):
            events = json.loads(self.events_path.read_text(encoding="utf-8"))
            now = time.monotonic_ns()
            event = {"timestamp": iso_now(), "monotonic_ns": now, "message": message, **metadata}
            event["offset_seconds"] = round((now - events[0]["monotonic_ns"]) / 1e9, 6) if events else 0
            events.append(event)
            self.write_json(self.events_path, events)
            return event

    def normalize_audio(self, source: Path):
        target = self.path / "audio.wav"
        if source == target:
            return target
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-i",
                str(source),
                "-map",
                "0:a:0",
                "-acodec",
                "pcm_s16le",
                str(target),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        return target

    def _contact_sheet(self) -> None:
        frames = sorted((self.path / "frames").glob("*.jpg")) + sorted((self.path / "frames").glob("*.png"))
        if not frames or (self.path / "contact-sheet.jpg").exists():
            return
        try:
            from PIL import Image, ImageDraw  # type: ignore

            thumbs = []
            for frame in frames[:24]:
                with Image.open(frame) as image:
                    thumb = image.convert("RGB")
                    thumb.thumbnail((240, 160))
                    canvas = Image.new("RGB", (240, 190), "white")
                    canvas.paste(thumb, ((240 - thumb.width) // 2, 4))
                    ImageDraw.Draw(canvas).text((8, 168), frame.name, fill="black")
                    thumbs.append(canvas)
            if thumbs:
                columns = 4
                rows = (len(thumbs) + columns - 1) // columns
                sheet = Image.new("RGB", (columns * 240, rows * 190), "white")
                for index, thumb in enumerate(thumbs):
                    sheet.paste(thumb, ((index % columns) * 240, (index // columns) * 190))
                sheet.save(self.path / "contact-sheet.jpg", quality=90)
        except (ImportError, OSError):
            return

    def analyze(self, extra_results: Iterable[CaptureResult] = ()) -> dict[str, Any]:
        results = list(extra_results)
        analyses = []
        audio = next(self.path.glob("audio.*"), None)
        video = next(self.path.glob("video.*"), None)
        if (
            not audio
            and video
            and (not results or "audio" in results[0].parameters.get("streams", {"audio": {}}))
        ):
            audio = video
        if audio:
            try:
                wav = self.normalize_audio(audio)
                analyses.append(analyze_audio(wav))
                if audio == video:
                    results.append(
                        CaptureResult(
                            results[0].backend if results else "video",
                            "audio",
                            [str(wav)],
                            results[0].started_at if results else None,
                            results[0].finished_at if results else None,
                            {"source": "video audio track"},
                        )
                    )
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                analyses.append({"path": str(audio), "error": f"audio extraction failed: {exc}"})
        for file in sorted(self.path.iterdir()):
            try:
                if file.stem == "photo":
                    analyses.append(analyze_image(file))
                elif file == video:
                    analyses.append(analyze_video(file))
                    self._contact_sheet()
                elif file.name == "imu.csv":
                    analyses.append(analyze_imu(file))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                analyses.append({"path": str(file), "error": str(exc)})
        media = [
            str(p)
            for p in sorted(self.path.rglob("*"))
            if p.is_file() and not p.name.startswith(".") and p.suffix not in {".json", ".log"}
        ]
        result_data = [item.to_dict() for item in results]
        events = json.loads(self.events_path.read_text(encoding="utf-8"))
        if events and results and results[0].started_at:
            # A control becoming visible can lag behind the actual shutter event.
            delta = (
                datetime.fromisoformat(events[0]["timestamp"].replace("Z", "+00:00"))
                - datetime.fromisoformat(results[0].started_at.replace("Z", "+00:00"))
            ).total_seconds()
            preview = next((item["preview"] for item in analyses if item.get("preview")), [])
            for event in events:
                offset = round(event["offset_seconds"] + delta, 4)
                event["approx_capture_seconds"] = offset
                if preview:
                    frame = min(preview, key=lambda f: abs(f["offset_seconds"] - offset))
                    event["nearest_preview"] = frame["path"]
        report = {
            "run_dir": str(self.path),
            "generated_at": iso_now(),
            "files": media,
            "results": result_data,
            "analysis": analyses,
            "events": events,
            "timing": "Host monotonic offsets from capture readiness. Device and stream offsets are approximate.",
        }
        self.write_json(self.path / "result.json", result_data)
        self.write_json(self.path / "report.json", report)
        return report
