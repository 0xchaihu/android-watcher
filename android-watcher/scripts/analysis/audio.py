"""Analyze PCM in short blocks with bounded sample memory."""

from __future__ import annotations

import math
import sys
import wave
from array import array
from pathlib import Path

from .common import ffprobe, spectrum


def chart(path, values, title, extent, unit, signed):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    image = Image.new("RGB", (820, 270), "white")
    draw = ImageDraw.Draw(image)
    draw.text((22, 8), title, fill="black")
    baseline = 132 if signed else 232
    draw.line((36, baseline, 796, baseline), fill="#b3bdc6")
    scale = (98 if signed else 190) / (max(map(abs, values), default=0) or 1)
    for i in range(760):
        group = values[i * len(values) // 760 : (i + 1) * len(values) // 760]
        if group:
            draw.line(
                (36 + i, baseline - max(group) * scale, 36 + i, baseline - min(min(group), 0) * scale),
                fill="#146992" if signed else "#b34a19",
            )
    for i in range(5):
        draw.text((22 + i * 185, 242), f"{extent * i / 4:.2f} {unit}", fill="black")
    image.save(path)
    return str(path)


def analyze_audio(path):
    path = Path(path)
    result = {"path": str(path), "size_bytes": path.stat().st_size}
    with wave.open(str(path), "rb") as source:
        if source.getsampwidth() != 2:
            return {**result, "probe": ffprobe(path), "limitations": ["PCM16 required for signal analysis"]}
        rate, channels, frames = source.getframerate(), source.getnchannels(), source.getnframes()
        duration = frames / rate
        blocks = max(1, rate // 10)
        energy = peak = clipped = 0
        loudest, window = -1, []
        quiet_since = first_sound = None
        silence, envelope = [], []
        for pos in range(0, frames, blocks):
            values = array("h", source.readframes(blocks))
            if sys.byteorder != "little":
                values.byteswap()
            if not values:
                break
            strength = sum(v * v for v in values)
            energy += strength
            peak = max(peak, max(map(abs, values)))
            clipped += sum(abs(v) >= 32760 for v in values)
            if strength / len(values) > loudest:
                loudest = strength / len(values)
                window = [v / 32768 for v in values[::channels]]
            step = max(1, len(values) // 12)
            for idx in range(0, len(values), step):
                group = values[idx : idx + step]
                envelope.extend((max(group), min(group)))
            if math.sqrt(strength / len(values)) / 32768 < 0.001:
                if quiet_since is None:
                    quiet_since = pos / rate
            else:
                if first_sound is None:
                    first_sound = pos / rate
                if quiet_since is not None:
                    silence.append([quiet_since, pos / rate])
                    quiet_since = None
        if quiet_since is not None:
            silence.append([quiet_since, duration])
    amplitudes, dominant = spectrum(window, rate)
    level = math.sqrt(energy / max(1, frames * channels)) / 32768
    result.update(
        channels=channels,
        sample_rate=rate,
        frames=frames,
        duration_seconds=round(duration, 6),
        rms=round(level, 7),
        rms_dbfs=round(20 * math.log10(level), 2) if level else None,
        peak=peak / 32768,
        clipped_samples=clipped,
        silent=first_sound is None,
        first_sound_seconds=first_sound,
        silence_seconds=silence,
        possible_dropouts_seconds=[gap for gap in silence if gap[0] > 0 and gap[1] < duration],
        dominant_hz=dominant,
        method="100 ms RMS below -60 dBFS is quiet. Spectrum uses the first channel of the loudest block.",
    )
    plots = [
        chart(
            path.with_name("waveform.png"),
            envelope,
            "Waveform   /   relative amplitude",
            duration,
            "s",
            True,
        ),
        chart(
            path.with_name("spectrum.png"),
            amplitudes,
            "Spectrum   /   relative amplitude",
            rate / 2,
            "Hz",
            False,
        ),
    ]
    result["generated_files"] = [p for p in plots if p]
    return result
