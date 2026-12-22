import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from array import array
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "android-watcher"
sys.path.insert(0, str(SKILL))
from scripts.adapters.android import MediaChanges, active_camera, camera_info
from scripts.adapters.ui import controls
from scripts.analysis import analyze_audio, analyze_imu
from scripts.backends.base import (
    BackendError,
    BackendUnavailable,
    CaptureRequest,
    CaptureResult,
)
from scripts.backends.browser import BrowserBackend, BrowserService
from scripts.backends.manager import BackendManager, validate
from scripts.backends.native import NativeBackend
from scripts.backends.scrcpy import ScrcpyBackend
from scripts.backends.sensors import parse_events
from scripts.capabilities import CapabilityProbe
from scripts.device import ADBClient, CommandOutput, Device, DeviceError


def reply(text):
    return CommandOutput([], 0, text)


class ProbeTests(unittest.TestCase):
    def probe(self, api, vendor="Google", miui_input=None):
        adb = Mock()
        dev = Device(
            "test",
            "device",
            api_level=api,
            manufacturer=vendor,
            miui="V12" if miui_input is not None else None,
            adb_input=miui_input,
        )
        adb.enrich.return_value = dev
        adb.version.return_value = "37"

        def shell(serial, cmd, **kwargs):
            if "resolve-activity" in cmd:
                return reply("org.oem.app/.Main")
            if "sensorservice" in cmd:
                return reply("Accelerometer only")
            return reply("Number of camera devices: 2")

        adb.shell.side_effect = shell
        with tempfile.TemporaryDirectory() as temp:
            probe = CapabilityProbe(adb, Path(temp) / "cache.json")
            with patch.object(
                probe, "_scrcpy_info", return_value={"available": True, "camera": True, "audio": True}
            ):
                report = probe.probe(dev)
        return BackendManager(adb, dev, report)

    def test_android_versions(self):
        for api, vendor, video, audio in (
            (23, "Huawei", "native", "native"),
            (28, "Xiaomi", "native", "native"),
            (30, "Samsung", "native", "scrcpy"),
            (31, "Google", "scrcpy", "scrcpy"),
        ):
            with self.subTest(api=api):
                manager = self.probe(api, vendor)
                self.assertEqual(manager.ordered("video")[0].name, video)
                self.assertEqual(manager.ordered("audio")[0].name, audio)
                self.assertEqual(manager.report.recommended_backends["photo"], video)
                self.assertFalse(manager.report.sensors["gyroscope"])
                self.assertTrue(manager.report.sensors["accelerometer"])

    def test_miui_input_disabled(self):
        manager = self.probe(28, "Xiaomi", "0")
        self.assertEqual([b.name for b in manager.ordered("photo")], ["browser"])
        manager.forced = "scrcpy"
        with self.assertRaises(BackendUnavailable):
            manager.ordered("audio")

    def test_microphone_explicit(self):
        backend = ScrcpyBackend(
            ADBClient("adb"), "scrcpy", "--no-window --audio-source=mic --no-video --require-audio"
        )
        args = backend._args(CaptureRequest("audio", Path("."), serial="ABC"), Path("audio.mka"))
        self.assertIn("--audio-source=mic", args)
        self.assertIn("--no-video", args)
        backend.help_text = "--no-audio"
        with self.assertRaises(BackendUnavailable):
            backend._args(CaptureRequest("audio", Path(".")), Path("audio.mka"))

    def test_failure_reprobes_then_falls_back_and_isolates_outputs(self):
        manager = self.probe(28)

        def failed(request):
            (request.output_dir / "audio.mp3").write_bytes(b"partial")
            raise BackendError("INJECT_EVENTS")

        def success(request):
            path = request.output_dir / "audio.webm"
            path.write_bytes(b"new")
            return CaptureResult("browser", "audio", [str(path)])

        manager.backends["native"].capture = failed
        manager.backends["browser"].capture = success
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(CapabilityProbe, "probe") as reprobe,
            patch(
                "scripts.backends.manager.ffprobe", return_value=dict(streams=[dict(codec_type="audio")])
            ),
        ):
            result = manager.capture(CaptureRequest("audio", Path(temp), 1))[0]
            self.assertEqual(result.backend, "browser")
            self.assertIn("INJECT_EVENTS", result.limitations[0])
            self.assertFalse((Path(temp) / "audio.mp3").exists())
            self.assertTrue(reprobe.call_args.kwargs["refresh"])

    def test_disconnect_stops_attempts(self):
        manager = self.probe(28)
        manager.backends["native"].capture = Mock(side_effect=DeviceError("device offline"))
        manager.backends["browser"].capture = Mock()
        with tempfile.TemporaryDirectory() as temp, self.assertRaisesRegex(BackendUnavailable, "offline"):
            manager.capture(CaptureRequest("video", Path(temp), 1))
        manager.backends["browser"].capture.assert_not_called()


class NativeTests(unittest.TestCase):
    def test_shell_quoting_and_timeout(self):
        runner = Mock(return_value=reply(""))
        adb = ADBClient("adb", runner=runner)
        adb.shell("test", ["content", "query", "--where", "_id>8", "--sort", "_id DESC LIMIT 1"])
        self.assertEqual(runner.call_args.args[0][-3:], ["'_id>8'", "--sort", "'_id DESC LIMIT 1'"])
        runner.side_effect = subprocess.TimeoutExpired("adb", 1)
        with self.assertRaisesRegex(DeviceError, "timed out"):
            adb.shell("test", ["dumpsys"], timeout=1)

    def test_relative_controls_and_visibility(self):
        layout = """  ACTIVITY other/.Main
    View Hierarchy:
      View{abc V.E.... ... 5,4-50,40 app:id/not_mine}
  ACTIVITY org.app/.Main
    View Hierarchy:
      View{abc V.E.... ... 5,4-50,40}
        View{abc V.E.... ... 2,3-12,9 app:id/available}
        View{abc V...... ... 0,0-10,10 app:id/disabled}
        View{abc G.E.... ... 0,0-10,10}
          View{abc V.E.... ... 0,0-10,10 app:id/hidden}
"""
        self.assertEqual(controls(layout, "org.app"), {"available": (12, 10)})

    def test_camera_metadata(self):
        dump = """Active Camera Clients:
[(Camera ID: 3, Client Package Name: oem.camera, PID: 2)]
== Camera HAL device device@1.0/legacy/3 (v1.0) static information: ==
  Resource cost: 100
  Facing: Back
  picture-size-values: 4000x3000,800x600"""
        self.assertEqual(camera_info(dump)["facing"], {"3": "back"})
        self.assertIn("4000x3000", camera_info(dump)["picture_sizes"])
        self.assertEqual(active_camera(dump, "oem.camera"), "3")
        self.assertIsNone(active_camera(dump, "other"))

    @patch("scripts.backends.native.time.sleep")
    def test_autofocus_requires_known_preview_and_stable_lens(self, _):
        native = NativeBackend(Mock(), "test")
        native.package = "oem.camera"
        native.views = Mock(
            return_value={"v6_focus_view": (45, 78), "v9_shutter_button_internal": (45, 900)}
        )
        native.send = Mock()
        native.shell = Mock(
            side_effect=[
                f"Active Camera Clients: [(Camera ID: 3, Client Package Name: oem.camera,)]\ncur-focus-diopter: {d}\nfocus-mode: auto"
                for d in (1, 4, 4)
            ]
        )
        self.assertTrue(native.autofocus("3")["lens_stable"])
        native.send.assert_called_once_with("tap", 45, 78)
        native.views = Mock(return_value={})
        self.assertEqual(native.autofocus("3")["method"], "camera_default")
        self.assertEqual(native.send.call_count, 1)

    def test_no_input_on_wrong_foreground(self):
        adb = Mock()
        adb.shell.return_value = reply("mCurrentFocus=Window{0 u0 other/.Activity}")
        native = NativeBackend(adb, "test")
        native.package = "expected"
        with self.assertRaises(BackendError):
            native.send("keyevent", 27)
        self.assertEqual(adb.shell.call_count, 1)

    def test_media_changes_exclude_old_and_empty(self):
        adb = Mock()
        adb.shell.side_effect = [
            reply("Row: 0 _id=42"),
            reply(
                "Row: 0 _id=42, _data=/sdcard/old.jpg, _size=2\nRow: 1 _id=43, _data=/sdcard/new.jpg, _size=0\nRow: 2 _id=44, _data=/sdcard/唯一 图片.jpg, _size=100"
            ),
        ]
        self.assertEqual(MediaChanges(adb, "test", "photo").fresh(), {"/sdcard/唯一 图片.jpg": 100})
        adb.shell.side_effect = [
            reply("No result found."),
            reply("1|/sdcard/old.mp3"),
            reply("20|/sdcard/old.mp3\n22|/sdcard/新 录音.mp3"),
        ]
        self.assertEqual(MediaChanges(adb, "test", "audio").fresh(), {"/sdcard/新 录音.mp3": 22})


class BrowserTests(unittest.TestCase):
    def test_upload_restrictions_and_no_empty_imu(self):
        with tempfile.TemporaryDirectory() as temp:
            req = CaptureRequest("imu", Path(temp))
            service = BrowserService(req, SKILL / "assets" / "capture.html", 0)
            service.start()
            try:
                url = f"http://127.0.0.1:{service.port}{service.prefix}"
                for name in ("report.json", "video.mp4", "../imu.csv"):
                    with self.assertRaises(HTTPError):
                        urlopen(url + name, b"invalid", timeout=3)
                with urlopen(url + "imu.csv", b"x,y,z\nNaN,,\n", timeout=3) as res:
                    self.assertEqual(res.status, 200)
                with self.assertRaises(BackendError):
                    validate(CaptureResult("browser", "imu", service.files))
                with self.assertRaises(BackendError):
                    validate(CaptureResult("browser", "audio", service.files))
            finally:
                service.stop()

    def test_browser_launch_failure_removes_only_owned_reverse(self):
        with tempfile.TemporaryDirectory() as temp:
            adb = Mock()
            adb.reverse.return_value = reply("")
            adb.shell.side_effect = DeviceError("permission denied")
            with self.assertRaises(DeviceError):
                BrowserBackend(adb, "test", port=0).capture(CaptureRequest("imu", Path(temp), 1))
            self.assertTrue(adb.reverse.call_args.kwargs["remove"])
            adb.reverse.reset_mock()
            adb.reverse.return_value = CommandOutput([], 1, stderr="already bound")
            with self.assertRaises(BackendError):
                BrowserBackend(adb, "test", port=0).capture(CaptureRequest("imu", Path(temp), 1))
            self.assertEqual(adb.reverse.call_count, 1)

    @unittest.skipUnless(shutil.which("node"), "node is optional")
    def test_missing_motion_and_codec(self):
        page = (SKILL / "assets" / "capture.html").read_text().split("<script>")[1].split("</script>")[0]
        for kind, msg in [("imu", "DeviceMotion unavailable"), ("audio", "No compatible recording codec")]:
            setup = (
                """
global.window=global;global.location={search:'?kind=%s&duration=1'};
global.document={getElementById(){return {click(){this.onclick()}}}};
global.addEventListener=global.removeEventListener=()=>{};
global.MediaRecorder={isTypeSupported:()=>false};
Object.defineProperty(global,"navigator",{value:{mediaDevices:{getUserMedia:async()=>({getTracks:()=>[]})}}});
global.fetch=async(name,opts)=>{console.log(opts.body);return {ok:true}};
"""
                % kind
            )
            r = subprocess.run(
                ["node", "-e", setup + page], check=True, capture_output=True, text=True, timeout=4
            )
            self.assertIn(msg, r.stdout)


class AnalysisTests(unittest.TestCase):
    def test_independent_sparse_and_missing_axes(self):
        dump = """BMI Gyroscope: last 10 events
 1 (ts=30.0123, wall=00:01) -1, 0, 2,
BMI Accelerometer: last 50 events
 1 (ts=30.215, wall=00:01) 1, 2, 3,
"""
        self.assertEqual([r[0] for r in parse_events(dump)], ["gyroscope", "accelerometer"])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "imu.csv"
            path.write_text("monotonic_ms,x,y,z,alpha,beta,gamma\n0,3,4,0,,,\n1,,,,1,2,3\n10,,5,NaN,,,\n")
            info = analyze_imu(path)
            self.assertEqual(info["angular_velocity"]["samples"], 1)
            self.assertEqual(info["acceleration"]["samples"], 1)
            self.assertEqual(info["magnitude_rms"], 5)
            json.dumps(info, allow_nan=False)

    def test_tone_and_silence(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "audio.wav"
            tone = [int(16000 * math.sin(math.tau * 500 * i / 8000)) for i in range(800)]
            with wave.open(str(path), "wb") as audio:
                audio.setparams((1, 2, 8000, 0, "NONE", "NONE"))
                audio.writeframes(array("h", tone + [0] * 800 + tone).tobytes())
            stats = analyze_audio(path)
            self.assertEqual(stats["dominant_hz"], 500)
            self.assertEqual(stats["possible_dropouts_seconds"], [[0.1, 0.2]])


class WorkerTests(unittest.TestCase):
    def test_start_mark_stop_without_real_device(self):
        with tempfile.TemporaryDirectory(prefix="watcher test ") as temp:
            fake = Path(temp) / "adb.py"
            fake.write_text("""#!/usr/bin/env python3
import time, sys
cmd=' '.join(sys.argv[1:])
if 'devices -l' in cmd: print('List of devices attached\\nFAKE device')
if 'sensorservice' in cmd:
 t=time.monotonic()
 print(t)
 print('Fake Accelerometer: last 1 events')
 print('1 (ts=%.9f, wall=0) 1, 2, 3,'%t)
""")
            fake.chmod(0o700)
            if os.name == "nt":
                fake = fake.with_suffix(".cmd")
                fake.write_text('@python "%~dp0adb.py" %*\n', encoding="ascii")
            env = dict(
                os.environ,
                ADB=str(fake),
                SCRCPY=str(Path(temp) / "no-scrcpy"),
                HOME=temp,
                USERPROFILE=temp,
                WATCHER_CACHE=str(Path(temp) / "cache.json"),
            )
            env.pop("WATCHER_SESSION", None)
            output = str(Path(temp) / "记录 1")

            def cli(*args, ok=True):
                proc = subprocess.run(
                    [sys.executable, str(ROOT / "watcher"), *args, "--output", output],
                    env=env,
                    cwd=temp,
                    encoding="utf-8",
                    capture_output=True,
                    timeout=60,
                )
                self.assertTrue(proc.stdout.strip(), proc.stderr)
                data = json.loads(proc.stdout)
                self.assertEqual(data["ok"], ok, data)
                return data

            data = cli("start", "--imu", "--duration", "45", "--backend", "sensorservice")
            cli("start", "--imu", ok=False)
            cli("mark", "invalid", "--serial", "OTHER", ok=False)
            cli("mark", "板卡上电")
            result = cli("stop")
            self.assertEqual(result["run_dir"], data["run_dir"])
            self.assertEqual(result["report"]["events"][1]["message"], "板卡上电")
            self.assertTrue(result["report"]["analysis"][0]["samples"])
            cli("mark", "too late", ok=False)
