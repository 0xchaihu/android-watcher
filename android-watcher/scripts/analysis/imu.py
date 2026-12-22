"""Summarize independent, possibly sparse acceleration and rotation samples."""

from __future__ import annotations

import csv
import math
import statistics
from pathlib import Path

from .common import rms, spectrum


def numeric(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def timing(points):
    gaps = [b[0] - a[0] for a, b in zip(points, points[1:])]
    if not gaps or min(gaps) <= 0:
        return {}
    median = statistics.median(gaps)
    return {
        "mean_hz": round(1000 / statistics.mean(gaps), 3),
        "max_gap_ms": round(max(gaps), 3),
        "regular": max(gaps) <= 2 * median and statistics.pstdev(gaps) < 0.2 * median,
    }


def uniform_samples(points, axis):
    """Resample mild timestamp jitter only for the FFT. Preserve the raw CSV."""
    step = (points[-1][0] - points[0][0]) / (len(points) - 1)
    index = 1
    values = []
    for i in range(len(points)):
        t = points[0][0] + step * i
        while index < len(points) - 1 and points[index][0] < t:
            index += 1
        (a, left), (b, right) = points[index - 1], points[index]
        values.append(left[axis] + (right[axis] - left[axis]) * (t - a) / (b - a))
    return values


def analyze_imu(path):
    path = Path(path)
    with path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    stats, series = {}, {}
    for axis in ("x", "y", "z", "alpha", "beta", "gamma", "yaw", "pitch", "roll"):
        series[axis] = [numeric(row.get(axis)) for row in rows]
        values = [n for n in series[axis] if n is not None]
        if values:
            stats[axis] = {"min": min(values), "max": max(values), "mean": statistics.mean(values)}
    result = {
        "path": str(path),
        "samples": len(rows),
        "axes": stats,
        "units": {"x/y/z": "m/s²", "alpha/beta/gamma": "deg/s", "yaw/pitch/roll": "deg"},
    }
    for name, axes in (("acceleration", ("x", "y", "z")), ("angular_velocity", ("alpha", "beta", "gamma"))):
        points = []
        vectors = []
        for i, row in enumerate(rows):
            vector = tuple(series[axis][i] for axis in axes)
            if None in vector:
                continue
            vectors.append(vector)
            stamp = numeric(row.get("monotonic_ms"))
            if stamp is not None:
                points.append((stamp, vector))
        info = {"samples": len(vectors), **timing(points)}
        result[name] = info
        if not vectors:
            continue
        info["peak"] = max(math.hypot(*v) for v in vectors)
        if name != "acceleration":
            continue
        means = tuple(map(statistics.mean, zip(*vectors)))
        ax, ay, az = means
        result["magnitude_rms"] = rms([math.hypot(*v) for v in vectors])
        info["vibration_rms"] = rms([math.dist(v, means) for v in vectors])
        info["mean_tilt_deg"] = round(math.degrees(math.atan2(math.hypot(ax, ay), az)), 2)
        if info.get("regular") and len(points) == len(vectors) and len(points) >= 32:
            axis = max(range(3), key=lambda i: statistics.pvariance(v[i] for v in vectors))
            _, freq = spectrum(uniform_samples(points, axis), info["mean_hz"])
            info["frequency_method"] = "Hann FFT on evenly resampled acceleration"
            info.update(dominant_axis=axes[axis], dominant_hz=freq, nyquist_hz=info["mean_hz"] / 2)
        else:
            info["frequency_limit"] = "Insufficient regular data for frequency analysis"
    try:
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (840, 430), "white")
        draw = ImageDraw.Draw(image)
        times = [numeric(row.get("monotonic_ms")) for row in rows]
        if None in times:
            times = list(range(len(rows)))
        span = max(times, default=0) - min(times, default=0)
        for middle, labels, unit in (
            (110, ("x", "y", "z"), "m/s^2"),
            (310, ("alpha", "beta", "gamma"), "deg/s"),
        ):
            peak = max((abs(n) for axis in labels for n in series[axis] if n is not None), default=0)
            draw.text((24, middle - 99), f"{unit}    peak axis {peak:.3f}", fill="black")
            draw.line((30, middle, 810, middle), fill="#cccccc")
            for k, (axis, color) in enumerate(zip(labels, ("#a92125", "#168240", "#1b55b2"))):
                draw.text((280 + 95 * k, middle - 99), axis, fill=color)
                for t, value in zip(times, series[axis]):
                    if value is not None:
                        x = 30 + (t - times[0]) * 780 / (span or 1)
                        y = middle - value / (peak or 1) * 76
                        draw.ellipse((x - 1, y - 1, x + 1, y + 1), fill=color)
        draw.text(
            (30, 403),
            f"Elapsed {span / 1000:.3f} s" if rows and rows[0].get("monotonic_ms") else "Sample index",
            fill="black",
        )
        image.save(path.with_name("imu.png"))
        result["generated_files"] = [str(path.with_name("imu.png"))]
    except ImportError:
        result["limitations"] = ["Pillow unavailable"]
    return result
