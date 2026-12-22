"""Exercise native host behavior and simulate the USB probes on other systems."""

import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SKILL = Path(__file__).resolve().parents[1] / "android-watcher"
sys.path.insert(0, str(SKILL))
from scripts.device import ADBClient, Device, connection_diagnostics, find_adb
from scripts.host import file_lock, recorder_options, stop_recorder, worker_options


class HostTests(unittest.TestCase):
    @patch("scripts.device.shutil.which", return_value=None)
    def test_sdk_fallback_and_override(self, _):
        with tempfile.TemporaryDirectory(prefix="Android SDK ") as temp:
            adb = Path(temp) / "platform-tools" / ("adb.exe" if os.name == "nt" else "adb")
            adb.parent.mkdir()
            adb.touch(mode=0o700)
            with patch.dict(os.environ, ADB="", ANDROID_HOME=temp):
                self.assertEqual(find_adb(), str(adb.resolve()))
                os.environ["ADB"] = "custom-adb"
                self.assertEqual(find_adb(), "custom-adb")

    def test_adb_uses_utf8_text_and_unmodified_binary_output(self):
        runner = Mock(return_value=subprocess.CompletedProcess([], 0, "ok", ""))
        adb = ADBClient("adb", runner=runner)
        adb.shell("phone", ["ls", "/sdcard/Camera"])
        self.assertEqual(runner.call_args.kwargs["encoding"], "utf-8")
        runner.return_value.stdout = b"\xff\r\n"
        self.assertEqual(adb.exec_out_bytes("phone", ["echo"]), b"\xff\r\n")
        self.assertNotIn("encoding", runner.call_args.kwargs)

    def test_host_usb_diagnostics(self):
        adb = Mock(available=True, executable="adb")
        adb.version.return_value = "1"
        for host, commands, hint in (
            ("Windows", ["powershell.exe"], "Device Manager"),
            ("Darwin", ["system_profiler"], "System Information"),
            ("Linux", ["lsusb", "journalctl"], "udev"),
            ("FreeBSD", [], "manually"),
        ):
            with (
                self.subTest(host=host),
                patch("scripts.device.platform.system", return_value=host),
                patch("scripts.device._host_output", return_value=None) as probe,
                patch("scripts.device._linux_endpoints", return_value=[{"read_write": False}]) as nodes,
            ):
                info = connection_diagnostics(adb, [])
                self.assertEqual(info["host"], host)
                self.assertEqual([call.args[0] for call in probe.call_args_list], commands)
                self.assertEqual(nodes.called, host == "Linux")
                self.assertIn(hint, " ".join(info["hints"]))
                self.assertIsNone(info["usb"])
                auth = connection_diagnostics(adb, [Device("A", "unauthorized")])
                self.assertIn("RSA", " ".join(auth["hints"]))

    def test_lock_excludes_another_process_and_releases(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.lock"
            command = [
                sys.executable,
                "-B",
                "-c",
                """import sys
from pathlib import Path
from scripts.host import file_lock
try:
    with file_lock(Path(sys.argv[1]), blocking=False):
        print("free")
except BlockingIOError:
    print("busy")
""",
                str(path),
            ]

            def check():
                return subprocess.check_output(command, cwd=SKILL, text=True, timeout=10).strip()

            with file_lock(path):
                self.assertEqual(check(), "busy")
            self.assertEqual(check(), "free")

    def test_recorder_graceful_stop_and_timeout(self):
        process = Mock()
        process.poll.return_value = None
        stop_recorder(process)
        if os.name == "nt":
            self.assertEqual(recorder_options()["creationflags"], subprocess.CREATE_NEW_PROCESS_GROUP)
            self.assertEqual(worker_options()["creationflags"], subprocess.CREATE_NEW_CONSOLE)
            process.send_signal.assert_called_once_with(signal.CTRL_BREAK_EVENT)
        else:
            self.assertTrue(worker_options()["start_new_session"])
            process.send_signal.assert_called_once_with(signal.SIGINT)
        process.kill.assert_not_called()
        process.wait.side_effect = [subprocess.TimeoutExpired("scrcpy", 10), 1]
        stop_recorder(process)
        process.kill.assert_called_once()
