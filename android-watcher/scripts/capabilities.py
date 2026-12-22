"""Capability probing, caching, and backend recommendation."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from .adapters import miui
from .adapters.android import MediaChanges, camera_info, resolve
from .backends.sensors import parse_events
from .device import ADBClient, Device, DeviceError


@dataclasses.dataclass
class CapabilityReport:
    device: dict[str, Any]
    adb_version: str | None
    scrcpy: dict[str, Any]
    camera: dict[str, Any]
    audio: dict[str, Any]
    sensors: dict[str, Any]
    browser: dict[str, Any]
    recommended_backends: dict[str, str]
    limitations: list[str]
    cache_key: str
    probed_at: str
    cached: bool = False
    backend_order: dict[str, list[str]] = dataclasses.field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    def select(self, device):
        """Rank detected handlers first. Some older ROMs cannot resolve an Intent until launch."""
        native = {
            "photo": self.camera["photo_app"],
            "video": self.camera["video_app"],
            "audio": self.audio["recorder_app"],
        }
        observed = self.browser.get("observed", {})
        for kind in ("photo", "video", "audio", "imu"):
            confirmed, unknown = [], []
            if kind != "imu":
                direct = self.audio["scrcpy"] if kind == "audio" else self.camera["scrcpy"]
                if direct and (kind != "video" or self.audio["scrcpy"]):
                    confirmed.append("scrcpy")
                if not miui.input_blocked(device):
                    (confirmed if native[kind] else unknown).append("native")
            if observed.get(kind) is not False:
                (confirmed if self.browser["available"] else unknown).append("browser")
            if kind == "imu":
                (confirmed if self.sensors["readable_buffers"] else unknown).append("sensorservice")
            self.backend_order[kind] = confirmed + unknown
            self.recommended_backends[kind] = confirmed[0] if confirmed else "unconfirmed"


class CapabilityProbe:
    def __init__(
        self, adb: ADBClient, cache_path: str | os.PathLike[str] | None = None, scrcpy: str | None = None
    ):
        self.adb = adb
        self.scrcpy_path = scrcpy or os.environ.get("SCRCPY") or shutil.which("scrcpy")
        self.cache_path = Path(
            cache_path
            or os.environ.get(
                "WATCHER_CACHE", Path.home() / ".cache" / "android-watcher" / "capabilities.json"
            )
        )

    def probe(self, device: Device, *, refresh: bool = False) -> CapabilityReport:
        device = self.adb.enrich(device)
        adb_version = self.adb.version()
        scrcpy = self._scrcpy_info()
        api = device.api_level or 0
        targets = {}
        for kind in ("photo", "video", "audio", "browser"):
            try:
                targets[kind] = resolve(self.adb, device.serial, kind)
            except DeviceError:
                targets[kind] = None

        cache_key = self._cache_key(device, adb_version, scrcpy.get("version"), targets)
        if not refresh:
            cached = self._load(cache_key)
            if cached:
                cached.device = device.to_dict()
                cached.cached = True
                return cached

        def dump(service):
            try:
                return self.adb.shell(device.serial, ["dumpsys", service], timeout=15).stdout
            except DeviceError:
                return ""

        camera = camera_info(dump("media.camera"))
        camera.update(
            available=bool(camera["count"] or targets["photo"]),
            native=bool(targets["photo"]),
            photo_app=targets["photo"],
            video_app=targets["video"],
            scrcpy=bool(api >= 31 and scrcpy["camera"]),
            input_control="checked during capture",
        )
        camera["media_query"] = {}
        for kind in ("photo", "video"):
            try:
                camera["media_query"][kind] = (
                    MediaChanges(self.adb, device.serial, kind).baseline is not None
                )
            except DeviceError:
                camera["media_query"][kind] = False
        audio = {
            "available": bool(targets["audio"] or "input" in dump("media.audio_flinger").lower()),
            "native": bool(targets["audio"]),
            "recorder_app": targets["audio"],
            "scrcpy": bool(api >= 30 and scrcpy["audio"]),
        }
        raw = dump("sensorservice")
        sensors = {
            name: name.replace("_", " ") in raw.lower().replace("_", " ")
            for name in ("accelerometer", "gyroscope", "rotation_vector")
        }
        sensors.update(
            available=any(sensors.values()), readable_buffers=sorted({s for s, _, _ in parse_events(raw)})
        )
        browser = {
            "handler": targets["browser"],
            "available": bool(targets["browser"]),
            "apis": "Web API, permissions, sampling and codecs checked during capture",
        }
        limits = ["Intent resolution and hardware detection do not guarantee permission or usable data."]
        if miui.input_blocked(device):
            limits.append(
                "MIUI input is disabled. Enable USB debugging (Security settings) to use system controls."
            )
        if not scrcpy.get("available"):
            limits.append("scrcpy unavailable on host")
        if not sensors["available"]:
            limits.append("No motion sensors identified. Check actual browser events.")
        if api < 31:
            limits.append("scrcpy camera requires API 31+")
        if api < 30:
            limits.append("scrcpy microphone requires API 30+")
        report = CapabilityReport(
            device=device.to_dict(),
            adb_version=adb_version,
            scrcpy=scrcpy,
            camera=camera,
            audio=audio,
            sensors=sensors,
            browser=browser,
            recommended_backends={},
            limitations=limits,
            cache_key=cache_key,
            probed_at=_now(),
        )
        report.select(device)
        self._save(report)
        return report

    def update_browser(self, device, report, observed):
        report.browser.update(
            available=True,
            observed=observed,
            tested_at=_now(),
            apis="Interface checks only. Actual permissions, recording and sampling are verified at capture.",
        )
        report.select(device)
        self._save(report)

    def _cache_key(
        self, device: Device, adb_version: str | None, scrcpy_version: str | None, targets: dict
    ) -> str:
        return "|".join(
            str(value or "unknown")
            for value in (
                "v5",
                *targets.values(),
                device.serial,
                device.build,
                device.api_level,
                device.android_version,
                device.adb_input,
                adb_version,
                self.scrcpy_path,
                scrcpy_version,
            )
        )

    def _scrcpy_info(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "available": bool(self.scrcpy_path),
            "path": self.scrcpy_path,
            "version": None,
            "camera": False,
            "audio": False,
        }
        if not self.scrcpy_path:
            return info
        try:
            version = subprocess.run(
                [self.scrcpy_path, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            text = (version.stdout or "") + (version.stderr or "")
            match = re.search(r"scrcpy\s+([0-9]+(?:\.[0-9]+)+)", text)
            info["version"] = match.group(1) if match else None
            help_result = subprocess.run(
                [self.scrcpy_path, "--help"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            flags = (help_result.stdout or "") + (help_result.stderr or "")
            info["camera"] = "--video-source" in flags and "camera" in flags
            info["audio"] = "--audio-source" in flags and "mic" in flags and "--no-video" in flags
        except (OSError, subprocess.SubprocessError):
            info["available"] = False
        return info

    def _load(self, key: str) -> CapabilityReport | None:
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            raw = data.get(key) if isinstance(data, dict) else None
            if not raw:
                return None
            return CapabilityReport(**raw)
        except (OSError, ValueError, TypeError):
            return None

    def _save(self, report: CapabilityReport) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            data: dict[str, Any] = {}
            if self.cache_path.exists():
                try:
                    data = json.loads(self.cache_path.read_text(encoding="utf-8"))
                except ValueError:
                    data = {}
            if not isinstance(data, dict):
                data = {}
            data[report.cache_key] = report.to_dict()
            temp = self.cache_path.with_suffix(f".{os.getpid()}.tmp")
            temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            temp.replace(self.cache_path)
        except (OSError, ValueError):
            pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
