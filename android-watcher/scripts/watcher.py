#!/usr/bin/env python3
"""Unified command line interface for the Android Watcher skill."""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

# Permit both ``python -m scripts.watcher`` and direct execution from the skill.
SKILL_DIR = Path(__file__).resolve().parents[1]
if str(SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(SKILL_DIR))

from scripts.analysis import analyze_image
from scripts.backends.base import CaptureRequest  # type: ignore  # noqa: E402
from scripts.backends.browser import BrowserBackend
from scripts.backends.manager import BackendManager  # type: ignore  # noqa: E402
from scripts.capabilities import CapabilityProbe  # type: ignore  # noqa: E402
from scripts.capture import CaptureRun, iso_now  # type: ignore  # noqa: E402
from scripts.device import (  # type: ignore  # noqa: E402
    ADBClient,
    DeviceError,
    choose_device,
    connection_diagnostics,
)
from scripts.host import file_lock, worker_options

CAPTURE_ROOT = os.environ.get("WATCHER_CAPTURE_DIR", str(Path.cwd() / "capture"))


class JSONParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parser() -> argparse.ArgumentParser:
    p = JSONParser(
        prog="watcher",
        description="Use an Android phone as an external camera, microphone, and motion sensor.",
    )
    p.add_argument("--serial", help="ADB serial when more than one phone is connected")
    p.add_argument(
        "--backend",
        choices=["scrcpy", "native", "browser", "sensorservice"],
        help="force a capture backend",
    )
    p.add_argument("--output", help="capture root directory")
    sub = p.add_subparsers(dest="command", required=True)

    def common(command: argparse.ArgumentParser) -> argparse.ArgumentParser:
        # Keep the global form and the natural ``watcher photo --serial ...``
        # form equivalent. SUPPRESS prevents absent subcommand flags from
        # overwriting values parsed before the subcommand.
        command.add_argument(
            "--serial", default=argparse.SUPPRESS, help="ADB serial when more than one phone is connected"
        )
        command.add_argument(
            "--backend",
            choices=["scrcpy", "native", "browser", "sensorservice"],
            default=argparse.SUPPRESS,
            help="force a capture backend",
        )
        command.add_argument("--output", default=argparse.SUPPRESS, help="capture root directory")
        return command

    common(sub.add_parser("devices", help="list connected phones"))
    doctor = common(sub.add_parser("doctor", help="probe device capabilities"))
    doctor.add_argument(
        "--probe-browser", action="store_true", help="open a local Web API check without capturing media"
    )
    doctor.add_argument("--refresh", action="store_true", help="ignore cached capability results")
    photo = common(sub.add_parser("photo", help="capture a still image"))
    photo.add_argument("--facing", choices=["front", "back", "external"])
    audio = common(sub.add_parser("audio", help="record microphone audio"))
    audio.add_argument("--duration", type=float, default=5)
    video = common(sub.add_parser("video", help="record camera video"))
    video.add_argument("--facing", choices=["front", "back", "external"])
    video.add_argument("--duration", type=float, default=10)
    imu = common(sub.add_parser("imu", help="collect motion sensor samples"))
    imu.add_argument("--duration", type=float, default=5)
    start = common(sub.add_parser("start", help="start a background multi-sensor capture"))
    start.add_argument("--video", action="store_true")
    start.add_argument("--audio", action="store_true")
    start.add_argument("--imu", action="store_true")
    start.add_argument("--duration", type=float, default=60)
    start.add_argument("--facing", choices=["front", "back", "external"])
    mark = common(sub.add_parser("mark", help="add an event marker to a running capture"))
    mark.add_argument("message")
    common(sub.add_parser("stop", help="stop a background capture and write its report"))
    inspect = common(sub.add_parser("inspect", help="crop or compare captured GUI images"))
    inspect.add_argument("image", type=Path)
    inspect.add_argument("--compare", type=Path)
    inspect.add_argument("--crop", type=int, nargs=4, metavar=("X", "Y", "WIDTH", "HEIGHT"))
    return p


def output(data: Any, *, error: bool = False) -> int:
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 1 if error else 0


def error_payload(exc: Exception) -> dict[str, Any]:
    return {"ok": False, "error": type(exc).__name__, "message": str(exc), "timestamp": iso_now()}


def device_and_report(args: argparse.Namespace, *, refresh: bool = False):
    adb = ADBClient()
    devices = adb.list_devices()
    device = choose_device(devices, args.serial)
    report = CapabilityProbe(adb).probe(device, refresh=refresh)
    return adb, device, report


def cmd_devices(args: argparse.Namespace) -> dict[str, Any]:
    adb = ADBClient()
    devices = adb.list_devices()
    return {
        "ok": True,
        "devices": [adb.enrich(device).to_dict() for device in devices],
        "adb_version": adb.version(),
    }


def cmd_doctor(args: argparse.Namespace) -> dict[str, Any]:
    adb = ADBClient()
    devices = []
    try:
        devices = adb.list_devices()
        device = choose_device(devices, args.serial)
    except DeviceError as exc:
        return {
            "ok": False,
            "error": type(exc).__name__,
            "message": str(exc),
            "diagnostics": connection_diagnostics(adb, devices),
            "timestamp": iso_now(),
        }
    probe = CapabilityProbe(adb)
    report = probe.probe(device, refresh=args.refresh)
    if args.probe_browser:
        try:
            with exclusive(device_lock(device)):
                result = BrowserBackend(adb, device.serial).capture(CaptureRequest("probe", Path.cwd()))
            probe.update_browser(device, report, result.parameters)
        except (OSError, RuntimeError) as exc:
            return {**error_payload(exc), "capabilities": report.to_dict()}
    return {"ok": True, "capabilities": report.to_dict()}


def device_lock(device):
    return Path.home() / ".cache" / "android-watcher" / (device.serial.encode().hex() + ".lock")


def session_file(args):
    return Path(
        os.environ.get("WATCHER_SESSION", Path(args.output or CAPTURE_ROOT) / ".session.json")
    ).resolve()


@contextmanager
def exclusive(path):
    try:
        with file_lock(path, blocking=False):
            yield
    except BlockingIOError as exc:
        raise DeviceError("capture already running for this device or output") from exc


def collect(args, run, background=False):
    adb, device, report = device_and_report(args)
    run.save_device(device, report)
    kind = args.command if not background else ("video" if args.video else "audio" if args.audio else "imu")
    options = {
        "background": background,
        "imu": background and args.imu and kind != "imu",
        "audio": background and args.audio and kind == "video",
    }
    request = CaptureRequest(
        kind,
        run.path,
        getattr(args, "duration", None),
        getattr(args, "facing", None),
        device.serial,
        options,
    )
    manager = BackendManager(adb, device, report, args.backend)
    ready = False

    def begin(backend):
        nonlocal ready
        run.mark("capture started", backend=backend)
        ready = True
        if background:
            state = {
                "run_dir": str(run.path),
                "serial": device.serial,
                "started_at": iso_now(),
                "duration": request.duration,
                "backend": backend,
                "captures": [k for k in ("video", "audio", "imu") if getattr(args, k)],
            }
            run.write_json(run.path / "session.json", state)

    def finish():
        nonlocal ready
        if ready:
            ready = False
            run.mark("capture stopped")
            (run.path / ".finished").touch()

    request.on_start = begin
    request.on_finish = finish
    request.stopped = (run.path / ".stop").exists
    lock = device_lock(device)
    try:
        with exclusive(lock):
            results = manager.capture(request)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        failure = {**error_payload(exc), "run_dir": str(run.path), "device": device.to_dict()}
        run.write_json(run.path / "report.json", failure)
        return failure
    finally:
        finish()
    data = run.analyze(results)
    missing = []
    if background:
        for k in ("audio", "video", "imu"):
            if getattr(args, k) and not any(r["kind"] == k and r["success"] for r in data["results"]):
                missing.append(k)
    response = {
        "ok": not missing,
        "run_dir": str(run.path),
        "device": device.to_dict(),
        "backend": results[0].backend,
        "result": results[0].to_dict(),
        "report": data,
    }
    if missing:
        response.update(error="IncompleteCapture", message="missing streams: " + ", ".join(missing))
    return response


def worker(path):
    run = CaptureRun(path=path)
    try:
        args = argparse.Namespace(**json.loads((path / ".request.json").read_text(encoding="utf-8")))
        response = collect(args, run, background=True)
    except Exception as exc:
        response = {**error_payload(exc), "run_dir": str(path)}
    run.write_json(path / ".outcome.json", response)
    return 0 if response["ok"] else 1


def start(args):
    if not any((args.video, args.audio, args.imu)):
        raise DeviceError("start requires --video, --audio or --imu")
    args.serial = choose_device(ADBClient().list_devices(), args.serial).serial
    session = session_file(args)
    with exclusive(session.with_suffix(".lock")):
        if session.exists():
            previous = load_session(args, check_serial=False)
            if not (previous.path / ".outcome.json").exists():
                raise DeviceError(f"capture already active at {previous.path}; use watcher stop")
        run = CaptureRun(args.output or CAPTURE_ROOT)
        run.write_json(run.path / ".request.json", vars(args))
        with (run.path / ".worker.log").open("w") as log:
            proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--worker", str(run.path)],
                **worker_options(),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
            )
        run.write_json(session, {"run_dir": str(run.path), "serial": args.serial})
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline:
        if (run.path / "session.json").exists():
            return {
                "ok": True,
                "run_dir": str(run.path),
                "session": json.loads((run.path / "session.json").read_text(encoding="utf-8")),
            }
        if (run.path / ".outcome.json").exists():
            return json.loads((run.path / ".outcome.json").read_text(encoding="utf-8"))
        if proc.poll() is not None:
            raise DeviceError(f"capture worker exited; see {run.path}/.worker.log")
        time.sleep(0.1)
    (run.path / ".stop").touch()
    raise DeviceError(f"capture did not start in time; stop requested at {run.path}")


def load_session(args, *, check_serial=True):
    session = session_file(args)
    if not session.exists():
        raise DeviceError(f"no capture session at {session}")
    state = json.loads(session.read_text(encoding="utf-8"))
    if check_serial and args.serial and args.serial != state["serial"]:
        raise DeviceError("session belongs to a different phone")
    path = Path(state["run_dir"])
    if not (path / ".request.json").is_file():
        raise DeviceError("invalid session directory")
    return CaptureRun(path=path)


def interact(args):
    run = load_session(args)
    outcome = run.path / ".outcome.json"
    if args.command == "mark":
        if (
            not (run.path / "session.json").exists()
            or (run.path / ".finished").exists()
            or outcome.exists()
        ):
            raise DeviceError("capture is not recording")
        return {"ok": True, "run_dir": str(run.path), "event": run.mark(args.message)}
    (run.path / ".stop").touch()
    deadline = time.monotonic() + 180
    while not outcome.exists():
        if time.monotonic() >= deadline:
            raise DeviceError(f"stop requested; check {run.path}/.worker.log and retry watcher stop")
        time.sleep(0.15)
    return json.loads(outcome.read_text(encoding="utf-8"))


def main(argv=None):
    try:
        args = parser().parse_args(argv)
        duration = getattr(args, "duration", None)
        if duration is not None and (not math.isfinite(duration) or duration <= 0):
            raise ValueError("--duration must be finite and positive")
        if args.command == "devices":
            result = cmd_devices(args)
        elif args.command == "doctor":
            result = cmd_doctor(args)
        elif args.command == "inspect":
            run = CaptureRun(args.output or CAPTURE_ROOT)
            analysis = analyze_image(args.image, args.crop, args.compare, run.path)
            result = {"ok": "region" in analysis, "run_dir": str(run.path), "analysis": analysis}
            run.write_json(run.path / "report.json", result)
        elif args.command == "start":
            result = start(args)
        elif args.command in ("mark", "stop"):
            result = interact(args)
        else:
            result = collect(args, CaptureRun(args.output or CAPTURE_ROOT))
        return output(result, error=not result.get("ok"))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError) as exc:
        return output(error_payload(exc), error=True)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        raise SystemExit(worker(Path(sys.argv[2])))
    raise SystemExit(main())
