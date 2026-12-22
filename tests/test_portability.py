"""Exercise actual capture operations against non-MIUI device interfaces."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SKILL = Path(__file__).resolve().parents[1] / "android-watcher"
sys.path.insert(0, str(SKILL))
from scripts.adapters import ui
from scripts.adapters.android import MediaChanges, camera_info, resolve
from scripts.backends.base import CaptureRequest, RecordingUnconfirmed
from scripts.backends.manager import BackendManager
from scripts.backends.native import NativeBackend
from scripts.capabilities import CapabilityProbe
from scripts.device import ADBClient, CommandOutput, Device, DeviceError

CAMERA2 = """Number of camera devices: 2
== Camera HAL device device@3.4/internal/0 (v3.4) static information: ==
    android.lens.facing (80005): byte[1]
        [FRONT ]
== Camera HAL device device@3.5/internal/2 (v3.5) static information: ==
    android.lens.facing (80005): byte[1]
        [1 ]
    android.scaler.availableStreamConfigurations (d000a): int32[8]
        [BLOB 4032 3024 OUTPUT ]
        [34 1920 1080 0 ]
Active Camera Clients:
[(Camera ID: 2, Client Package Name: org.example.capture, PID: 2)]
"""


def reply(text):
    return CommandOutput([], 0, text)


def button(label, bounds="[10,20][130,160]", package="org.example.capture", enabled="true", key="toggle"):
    return (
        f'<node package="{package}" resource-id="{package}:id/{key}" '
        f'content-desc="{label}" bounds="{bounds}" enabled="{enabled}" clickable="true"/>'
    )


class GenericPhone:
    """An app with no readable activity hierarchy, named paths or camera key support."""

    def __init__(self, kind):
        self.kind = kind
        self.active = False
        self.inputs = []
        self.exported = None
        self.labels = {
            "audio": ["开始录音", "停止录音", "保存录音"],
            "video": ["Start video recording", "Stop recording", "Use video"],
            "photo": ["Take picture"],
        }[kind]

    def shell(self, serial, command, **kwargs):
        if isinstance(command, str):
            if command.startswith("dumpsys window"):
                pkg = "org.example.capture" if self.active else "org.example.home"
                return reply(f"mCurrentFocus=Window{{d0 u0 {pkg}/.Main}}")
            if command.startswith("stat "):
                return reply("")
            if command.startswith("content query") and "head -n 1" in command:
                return reply("Row: 0 _id=86")
        elif "resolve-activity" in command:
            return reply("org.example.capture/.Main")
        elif command[:2] == ["am", "start"]:
            self.active = True
            return reply("Activity: org.example.capture/.Main")
        elif command[:2] == ["dumpsys", "activity"]:
            return reply("No dump available")
        elif command == ["dumpsys", "media.camera"]:
            return reply(CAMERA2)
        elif command[:2] == ["input", "tap"]:
            self.inputs.append(tuple(command[2:]))
            self.labels.pop(0)
            if not self.labels and self.kind != "photo":
                self.active = False
            return reply("")
        elif command == ["input", "keyevent", "4"] and self.kind == "photo":
            self.active = False
            return reply("")
        elif command[:2] == ["content", "query"]:
            if "--sort" in command:
                return reply("Invalid token LIMIT")
            if "_id>86" not in command:
                raise AssertionError("missing MediaStore high-water filter")
            if "_id:_data:_size" in command:
                return reply("Row: 0 _id=87, _data=NULL, _size=5")
            suffix = {"photo": "jpg", "video": "mp4", "audio": "m4a"}[self.kind]
            return reply(f"Row: 0 _id=87, _display_name=My capture.{suffix}, _size=5")
        raise AssertionError(command)

    def exec_out(self, serial, command, **kwargs):
        if command != ["uiautomator", "dump", "/dev/tty"]:
            raise AssertionError(command)
        return reply("<hierarchy>" + button(self.labels[0]) + "</hierarchy>\nUI hierarchy dumped")

    def read_content(self, serial, uri, target):
        self.exported = uri
        target.write_bytes(b"fresh")


class PortabilityTests(unittest.TestCase):
    def setUp(self):
        # Simulate the optional label table supplied by the repository launcher.
        labels = SKILL.parent / "locales" / "zh-CN.json"
        env = patch.dict(os.environ, WATCHER_DEVICE_LABELS=str(labels))
        env.start()
        self.addCleanup(env.stop)

    @patch("scripts.backends.native.time.sleep")
    def test_generic_capture_with_scoped_storage(self, _):
        for kind, table, count in [("photo", "images", 1), ("video", "video", 3), ("audio", "audio", 3)]:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                phone = GenericPhone(kind)
                req = CaptureRequest(
                    kind, Path(tmp), duration=1, facing="back" if kind != "audio" else None
                )
                req.wait = Mock()
                result = NativeBackend(phone, "generic").capture(req)
                self.assertEqual(result.parameters["controls"], "uiautomator")
                self.assertEqual(phone.inputs, [("70", "90")] * count)
                self.assertEqual(phone.exported, f"content://media/external/{table}/media/87")
                self.assertEqual(Path(result.files[0]).read_bytes(), b"fresh")
                self.assertFalse(phone.active)

    def test_camera2_facing_and_resolution(self):
        info = camera_info(CAMERA2)
        self.assertEqual(info["facing"], {"0": "front", "2": "back"})
        self.assertIn("4032x3024", info["picture_sizes"])
        self.assertIn("1920x1080", info["preview_sizes"])

    def test_legacy_resolve(self):
        adb = Mock()
        adb.shell.side_effect = [CommandOutput([], 1, stderr="unknown command"), reply("org.a/.Photo")]
        self.assertEqual(resolve(adb, "serial", "photo"), "org.a")
        self.assertEqual(adb.shell.call_args.args[1][:2], ["pm", "resolve-activity"])

    def test_xml_excludes_disabled_foreign_and_ambiguous_controls(self):
        xml = (
            "<hierarchy>"
            + button("拍照", enabled="false")
            + button("Take picture", package="system")
            + button("Take picture")
            + button("拍照", "[300,100][400,200]")
            + button("Allow")
            + "</hierarchy>"
        )
        self.assertIsNone(ui.point(ui.accessibility_controls(xml, "org.example.capture"), ui.PHOTO))
        self.assertEqual(ui.accessibility_controls("bad xml", "org.example.capture"), {})
        toggle = "<hierarchy>" + button("停止录像", key="shutter_button") + "</hierarchy>"
        views = ui.accessibility_controls(toggle, "org.example.capture")
        self.assertIsNone(ui.point(views, ui.VIDEO))
        self.assertEqual(ui.point(views, ui.VIDEO_STOP), (70, 90))

    def test_during_miui_transition_keep_polling_resource_tree(self):
        adb = Mock()
        adb.shell.side_effect = [
            reply("View{abc G.E.... ... 0,0-0,0 app:id/v9_shutter_button_internal}"),
            reply("No active views"),
        ]
        backend = NativeBackend(adb, "test")
        backend.package = "org.example"
        self.assertEqual(backend.views(ui.VIDEO), {})
        self.assertEqual(backend.views(ui.VIDEO_STOP), {})
        adb.exec_out.assert_not_called()

    def test_never_guess_how_to_stop_a_recording(self):
        backend = NativeBackend(Mock(), "test")
        backend.video_state = Mock(return_value=("recording", None))
        backend.send = Mock()
        with self.assertRaises(RecordingUnconfirmed):
            backend.finish_video()
        backend.send.assert_not_called()

    def test_pull_denied_uses_same_content_item(self):
        adb = Mock()
        adb.shell.side_effect = [
            reply("Row: 0 _id=8"),
            reply("Row: 0 _id=9, _data=/storage/ABCD/DCIM/Camera/image.jpg, _size=50"),
        ]
        adb.pull.side_effect = DeviceError("permission denied")
        changes = MediaChanges(adb, "serial", "photo")
        path = next(iter(changes.fresh()))
        with tempfile.TemporaryDirectory() as d:
            changes.export(path, Path(d))
            adb.read_content.assert_called_once_with(
                "serial", "content://media/external/images/media/9", Path(d) / "photo.jpg"
            )

    def test_uri_export_rejects_arbitrary_uri_and_streams_binary(self):
        def runner(cmd, stdout, **kw):
            self.assertEqual(
                cmd,
                [
                    "adb",
                    "-s",
                    "serial",
                    "exec-out",
                    "content",
                    "read",
                    "--uri",
                    "content://media/external/video/media/123",
                ],
            )
            stdout.write(b"\x00\xff\r\n")
            return subprocess.CompletedProcess(cmd, 0)

        adb = ADBClient("adb", runner=runner)
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "video.mp4"
            with self.assertRaises(DeviceError):
                adb.read_content("serial", "content://other/item", target)
            adb.read_content("serial", "content://media/external/video/media/123", target)
            self.assertEqual(target.read_bytes(), b"\x00\xff\r\n")

    def test_browser_probe_routing_and_default_app_change(self):
        device = Device("example", "device", api_level=29)
        adb = Mock()
        adb.enrich.return_value = device
        adb.version.return_value = "37"
        browser = "org.first"

        def shell(serial, cmd, **kwargs):
            if "android.intent.action.VIEW" in cmd:
                return reply(browser + "/.Browser")
            if "sensorservice" in cmd:
                return reply("Accelerometer: last 1 events\n 1 (ts=12.2, wall=01:02) 1,2,3,")
            return reply("No result found.")

        adb.shell.side_effect = shell
        with tempfile.TemporaryDirectory() as d:
            probe = CapabilityProbe(adb, Path(d) / "cache", scrcpy="/missing")
            report = probe.probe(device)
            probe.update_browser(device, report, dict(photo=True, audio=False, video=False, imu=False))
            cached = probe.probe(device)
            self.assertTrue(cached.cached)
            manager = BackendManager(adb, device, cached)
            self.assertEqual([b.name for b in manager.ordered("audio")], ["native"])
            self.assertEqual(manager.ordered("imu")[0].name, "sensorservice")
            self.assertEqual(manager.ordered("photo")[0].name, "browser")
            browser = "org.second"
            new = probe.probe(device)
            self.assertFalse(new.cached)
            self.assertNotIn("observed", new.browser)
            self.assertEqual(new.recommended_backends["audio"], "browser")

    @unittest.skipUnless(shutil.which("node"), "node optional")
    def test_web_probe_never_opens_camera_microphone_or_sensors(self):
        script = (SKILL / "assets" / "capture.html").read_text().split("<script>")[1].split("</script>")[0]
        setup = """
global.window=global;global.location={search:'?kind=probe'};
global.document={getElementById(){return {}}};
global.MediaRecorder={isTypeSupported:format=>format==='video/mp4'};
global.Accelerometer=class {constructor(){throw new Error('sensor opened')}};
Object.defineProperty(global,'navigator',{value:{mediaDevices:{getUserMedia(){throw new Error('camera opened')}}}});
global.fetch=async(name,opts)=>{console.log(opts.body);return {ok:true}};
"""
        proc = subprocess.run(
            ["node", "-e", setup + script], capture_output=True, text=True, timeout=3, check=True
        )
        observed = json.loads(proc.stdout)["observed"]
        self.assertTrue(observed["imu"])
        self.assertFalse(observed["audio"])
        self.assertTrue(observed["photo"])
        self.assertEqual(observed["api"]["videoCodecs"], ["video/mp4"])


@unittest.skipUnless(shutil.which("node"), "node optional")
class BrowserCaptureTests(unittest.TestCase):
    def run_page(self, kind, fixture):
        script = (SKILL / "assets" / "capture.html").read_text().split("<script>")[1].split("</script>")[0]
        setup = (
            """
global.window=global;global.location={search:'?kind=%s&duration=0.04'};
global.document={getElementById(){return {click(){this.onclick()}}},createElement(){return {play:async()=>{}}}};
global.addEventListener=global.removeEventListener=()=>{};
global.fetch=async(name,opts)=>{
  if (name==='event') console.log(opts.body);
  if (name==='imu.csv') console.log(JSON.stringify({csv:await opts.body.text()}));
  if (name==='photo.jpg') console.log(JSON.stringify({jpeg:opts.body.size}));
  return {ok:true};
};
"""
            % kind
        )
        result = subprocess.run(
            ["node", "-e", setup + fixture + script], capture_output=True, text=True, timeout=5, check=True
        )
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_generic_sensor_without_device_motion(self):
        events = self.run_page(
            "imu",
            """
global.Accelerometer=class {start(){this.x=1;this.y=2;this.z=3;this.onreading()} stop(){}};
global.Gyroscope=class {start(){this.z=Math.PI;this.onreading()} stop(){}};
""",
        )
        self.assertEqual(events[-1]["samples"], 2)
        csv = next(event["csv"] for event in events if "csv" in event).splitlines()
        self.assertEqual(csv[1].split(",")[2:8], ["1", "2", "3", "", "", ""])
        self.assertEqual(csv[2].split(",")[2:8], ["", "", "", "180", "", ""])

    def test_image_capture_and_lens_selection(self):
        events = self.run_page(
            "photo",
            """
const track={getSettings:()=>({facingMode:'environment'}),stop(){}};
Object.defineProperty(global,'navigator',{value:{mediaDevices:{getUserMedia:async()=>({
  getVideoTracks:()=>[track],getTracks:()=>[track]})}}});
global.ImageCapture=class {async takePhoto(){return new Blob(['jpeg'],{type:'image/jpeg'})}};
""",
        )
        self.assertEqual(events[0]["api"]["camera"]["facing"], "environment")
        self.assertIn({"jpeg": 4}, events)
        self.assertIn({"type": "photo", "source": "ImageCapture"}, events)
        self.assertEqual(events[-1]["type"], "finished")
