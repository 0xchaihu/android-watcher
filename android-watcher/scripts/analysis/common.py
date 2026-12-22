"""Optional-media analysis helpers with dependency-free fallbacks."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any


def ffprobe(path: str | Path) -> dict[str, Any] | None:
    executable = shutil.which("ffprobe")
    if not executable:
        return None
    try:
        result = subprocess.run(
            [executable, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def rms(values: list[float]) -> float:
    return math.sqrt(sum(value * value for value in values) / len(values)) if values else 0.0


def spectrum(samples, rate, limit=4096):
    """Hann-windowed, one-sided FFT of a contiguous block."""
    import cmath

    if len(samples) < 8 or rate <= 0:
        return [], None
    n = 1 << (min(len(samples), limit).bit_length() - 1)
    mean = sum(samples[:n]) / n
    data = [
        (v - mean) * (0.5 - 0.5 * math.cos(2 * math.pi * i / (n - 1))) for i, v in enumerate(samples[:n])
    ]

    def fft(values):
        if len(values) == 1:
            return values
        even, odd = fft(values[::2]), fft(values[1::2])
        terms = [v * cmath.exp(-2j * math.pi * i / len(values)) for i, v in enumerate(odd)]
        return [a + b for a, b in zip(even, terms)] + [a - b for a, b in zip(even, terms)]

    amplitudes = [abs(x) * 4 / n for x in fft(data)[: n // 2]]
    amplitudes[0] = 0
    peak = max(range(len(amplitudes)), key=amplitudes.__getitem__)
    return amplitudes, round(peak * rate / n, 3) if amplitudes[peak] > 1e-8 else None
