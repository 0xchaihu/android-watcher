"""Extract a bounded sequence of frames and screen for black or static intervals."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from .common import ffprobe
from .image import analyze_image


def analyze_video(path):
    path = Path(path)
    probe = ffprobe(path) or {}
    stream = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video"), {})
    duration = float(stream.get("duration") or probe.get("format", {}).get("duration") or 0)
    result = {
        "path": str(path),
        "duration_seconds": duration,
        "width": stream.get("width"),
        "height": stream.get("height"),
        "frame_rate": stream.get("avg_frame_rate"),
    }
    if not shutil.which("ffmpeg"):
        return {**result, "limitations": ["ffmpeg unavailable"]}
    folder = path.parent / "frames"
    folder.mkdir(exist_ok=True)
    rate = min(3, 24 / duration) if duration else 2
    filters = f"scale=640:-2,blackdetect=d=0.15:pix_th=0.08,freezedetect=n=-50dB:d=0.5,fps={rate}:round=up"
    process = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-hide_banner",
            "-i",
            str(path),
            "-an",
            "-vf",
            filters,
            "-q:v",
            "2",
            "-frames:v",
            "24",
            str(folder / "%03d.jpg"),
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=150,
    )
    if process.returncode:
        raise ValueError("frame extraction failed: " + process.stderr[-300:])
    for tag in ("freeze_start", "freeze_end", "black_start", "black_end"):
        result[tag + "_seconds"] = [float(s) for s in re.findall(tag + r"[:= ]+([\d.]+)", process.stderr)]
    samples = []
    previous = None
    for index, frame in enumerate(sorted(folder.glob("*.jpg"))):
        item = analyze_image(frame, compare=previous)
        item["offset_seconds"] = round(index / rate, 4)
        samples.append(item)
        previous = frame
    if samples:
        sharpest = max(samples, key=lambda item: item.get("edge_variance", 0))
        result["sharpest_frame"] = sharpest["path"]
    result["preview"] = samples
    result["limitations"] = ["Low motion can be a static scene. Preview times are approximate."]
    return result
