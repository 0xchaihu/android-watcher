"""Read only in-window Android sensor events without taking over the foreground."""

from __future__ import annotations

import csv
import math
import re
import threading
import time
from datetime import datetime, timezone

from ..device import DeviceError
from .base import BackendError, CaptureResult, iso_now


def parse_events(dump: str):
    sensor = None
    for line in dump.splitlines():
        if ": last " in line:
            name = line.split(": last ")[0].strip().lower()
            sensor = next((s for s in ("accelerometer", "gyroscope") if name.endswith(s)), None)
        elif sensor:
            event = re.search(r"\(ts=([\d.]+)[^)]*\)\s*([^,]+),\s*([^,]+),\s*([^,]+)", line)
            if event:
                try:
                    values = tuple(float(x) for x in event.groups())
                except ValueError:
                    continue
                if all(map(math.isfinite, values)):
                    yield sensor, values[0], values[1:]


class SensorSampler:
    """dumpsys exposes rolling buffers, with independent sample clocks per sensor."""

    name = "sensorservice"

    def __init__(self, adb, serial):
        self.adb, self.serial = adb, serial
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.poll, daemon=True)
        self.samples = {}
        self.error = None

    def start(self):
        self.started = iso_now()
        self.begin = time.monotonic()
        self.wall = time.time()
        self.thread.start()

    def poll(self):
        origin = None
        while True:
            try:
                before = time.monotonic()
                dump = self.adb.shell(
                    self.serial, "cat /proc/uptime; dumpsys sensorservice", check=True, timeout=5
                ).stdout
                if origin is None:
                    origin = float(dump.split()[0]) - (before - self.begin)
                for sensor, stamp, vector in parse_events(dump):
                    if stamp >= origin:
                        self.samples[(stamp - origin, sensor)] = vector
            except (DeviceError, IndexError, ValueError) as exc:
                self.error = str(exc)
                break
            if self.done.wait(0.12):
                break

    def finish(self, directory):
        self.done.set()
        elapsed = time.monotonic() - self.begin
        self.thread.join(6)
        target = directory / "imu.csv"
        rows = []
        for (offset, sensor), values in sorted(self.samples.items()):
            if offset > elapsed:
                continue
            stamp = datetime.fromtimestamp(self.wall + offset, timezone.utc).isoformat(
                timespec="milliseconds"
            )
            blank = ("", "", "")
            # W3C rotationRate alpha/beta/gamma correspond to Android z/x/y.
            if sensor == "gyroscope":
                x, y, z = map(math.degrees, values)
                fields = (*blank, z, x, y)
            else:
                fields = (*values, *blank)
            rows.append((stamp, round(offset * 1000, 4), *fields))
        if not rows:
            raise BackendError(self.error or "sensorservice returned no fresh sensor events")
        with target.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(("timestamp", "monotonic_ms", "x", "y", "z", "alpha", "beta", "gamma"))
            writer.writerows(rows)
        limits = [
            "Passive sensor buffers can be sparse or discontinuous; device uptime alignment is approximate."
        ]
        if self.error:
            limits.append(self.error)
        return CaptureResult(
            self.name,
            "imu",
            [str(target)],
            self.started,
            iso_now(),
            {"duration_seconds": elapsed, "acceleration": "m/s²", "rotation_rate": "deg/s"},
            limits,
        )

    def available(self):
        return self.adb.available

    def capture(self, request):
        self.start()
        try:
            request.on_start(self.name)
            request.wait(request.duration)
        finally:
            request.on_finish()
            result = self.finish(request.output_dir)
        return result
