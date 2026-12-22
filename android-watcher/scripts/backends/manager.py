"""Choose compatible capture paths and validate each requested stream."""

from __future__ import annotations

import csv
import dataclasses
import math
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..adapters import miui
from ..analysis.common import ffprobe
from ..capabilities import CapabilityProbe
from ..device import DeviceError
from .base import (
    BackendError,
    BackendUnavailable,
    CaptureRequest,
    CaptureResult,
    RecordingUnconfirmed,
)
from .browser import BrowserBackend
from .native import NativeBackend
from .scrcpy import ScrcpyBackend
from .sensors import SensorSampler


def valid_sample(row):
    for key in ("x", "y", "z", "alpha", "beta", "gamma", "yaw", "pitch", "roll"):
        try:
            if math.isfinite(float(row.get(key, ""))):
                return True
        except (ValueError, TypeError):
            pass
    return False


def validate(result: CaptureResult, require_audio=False):
    if not result.success:
        raise BackendError(", ".join(result.limitations) or "unsuccessful capture")
    path = next((Path(p) for p in result.files if Path(p).stem == result.kind), None)
    if not path or not path.is_file() or not path.stat().st_size:
        raise BackendError(f"missing or empty {result.kind} capture")
    if result.kind == "imu":
        with path.open(encoding="utf-8", newline="") as stream:
            if not any(valid_sample(row) for row in csv.DictReader(stream)):
                raise BackendError("no usable IMU sample")
        return
    if not shutil.which("ffprobe"):
        result.limitations.append("ffprobe unavailable; media stream types and duration unverified")
        return
    probe = ffprobe(path) or {}
    fields = (
        "codec_name",
        "width",
        "height",
        "avg_frame_rate",
        "duration",
        "sample_rate",
        "channels",
        "start_time",
    )
    streams = {
        stream["codec_type"]: {k: stream[k] for k in fields if k in stream}
        for stream in probe.get("streams", [])
        if not stream.get("disposition", {}).get("attached_pic")
    }
    required = "audio" if result.kind == "audio" else "video"
    if required not in streams or (require_audio and "audio" not in streams):
        raise BackendError(f"missing {required} or requested microphone stream in {path.name}")
    if result.kind == "video" and probe.get("format", {}).get("format_name", "").endswith("_pipe"):
        raise BackendError("still image returned for video")
    result.parameters["streams"] = streams
    if result.kind == "video":
        if "audio" not in streams:
            result.limitations.append("no audio track")
        elif all(s.get("duration") for s in (streams["video"], streams["audio"])):
            difference = float(streams["audio"]["duration"]) - float(streams["video"]["duration"])
            if abs(difference) > 0.2:
                result.limitations.append(
                    f"Audio duration minus video duration is {difference:.3f}s; timing is approximate."
                )


class BackendManager:
    def __init__(self, adb, device, report, forced=None):
        self.adb, self.device, self.report, self.forced = adb, device, report, forced
        self.backends = {
            "scrcpy": ScrcpyBackend(adb),
            "native": NativeBackend(
                adb, device.serial, recorder_dirs=(miui.RECORDER_DIR,) if device.miui else ()
            ),
            "browser": BrowserBackend(adb, device.serial),
            "sensorservice": SensorSampler(adb, device.serial),
        }

    def ordered(self, kind):
        names = self.report.backend_order[kind]
        if self.forced:
            # Explicit browser requests may retest a changed app or permission.
            if self.forced != "browser" and self.forced not in names:
                raise BackendUnavailable(f"{self.forced} does not support {kind} on this device")
            names = [self.forced]
        if not names:
            raise BackendUnavailable(f"no compatible backend for {kind}; run watcher doctor --refresh")
        return [self.backends[n] for n in names]

    def _capture_once(self, backend, request, work):
        sampler = None
        extra = []

        def trigger():
            nonlocal sampler
            if request.options.get("imu") and backend.name != "browser" and not sampler:
                sampler = SensorSampler(self.adb, self.device.serial)
                sampler.start()

        def begin(name):
            trigger()
            self.active = True
            request.on_start(name)

        def finish():
            nonlocal sampler
            if sampler:
                current, sampler = sampler, None
                try:
                    extra.append(current.finish(work))
                except BackendError as exc:
                    extra.append(CaptureResult(current.name, "imu", limitations=[str(exc)], success=False))
            if self.active:
                request.on_finish()

        attempt = dataclasses.replace(
            request, output_dir=work, on_trigger=trigger, on_start=begin, on_finish=finish
        )
        try:
            result = backend.capture(attempt)
        finally:
            if sampler:
                finish()
        validate(result, request.options.get("audio", False))
        if request.options.get("imu") and backend.name == "browser":
            imu = CaptureResult(
                "browser",
                "imu",
                [f for f in result.files if f.endswith("imu.csv")],
                result.started_at,
                result.finished_at,
            )
            try:
                validate(imu)
            except BackendError as exc:
                imu.success = False
                imu.limitations.append(str(exc))
            result.files = [p for p in result.files if p not in imu.files]
            extra.append(imu)
        for item in [result, *extra]:
            item.files = [str(Path(p).replace(request.output_dir / Path(p).name)) for p in item.files]
        return [result, *extra]

    def capture(self, request: CaptureRequest):
        failures = []
        candidates = self.ordered(request.kind)
        if (
            request.options.get("imu")
            and not self.forced
            and "browser" not in self.report.backend_order["imu"]
        ):
            candidates = [b for b in candidates if b.name != "browser"]
        if (
            request.options.get("imu")
            and not self.forced
            and self.report.browser["available"]
            and not self.report.sensors.get("readable_buffers")
        ):
            # Only the Web API path can request fresh sensor events in this case.
            candidates.sort(key=lambda backend: backend.name != "browser")
        for backend in candidates:
            if request.stopped():
                break
            if not backend.available():
                continue
            self.active = False
            try:
                with tempfile.TemporaryDirectory(dir=request.output_dir) as temp:
                    results = self._capture_once(backend, request, Path(temp))
                    results[0].limitations[:0] = failures
                    return results
            except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
                failures.append(f"{backend.name}: {exc}")
                if isinstance(exc, RecordingUnconfirmed):
                    break
                if isinstance(exc, DeviceError) and any(
                    x in str(exc).lower() for x in ("offline", "not found", "unauthorized", "disconnected")
                ):
                    break
                try:
                    self.report = CapabilityProbe(self.adb).probe(self.device, refresh=True)
                except (OSError, DeviceError):
                    pass
                # A background mark or a stop request must never shift to a second recording.
                if self.forced or request.stopped() or (self.active and request.options.get("background")):
                    break
        raise BackendUnavailable("capture failed: " + "; ".join(failures))
