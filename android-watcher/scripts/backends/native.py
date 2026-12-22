"""Drive existing foreground apps and pull only newly created, stable originals."""

from __future__ import annotations

import math
import re
import time

from ..adapters import miui, ui
from ..adapters.android import (
    ACTIONS,
    MediaChanges,
    active_camera,
    camera_info,
    resolve,
)
from ..device import ADBClient, DeviceError
from .base import (
    BackendError,
    BackendUnavailable,
    CaptureRequest,
    CaptureResult,
    RecordingUnconfirmed,
    iso_now,
)


class NativeBackend:
    name = "native"

    def __init__(self, adb: ADBClient, serial: str, *, recorder_dirs=()):
        self.adb, self.serial = adb, serial
        self.recorder_dirs = recorder_dirs
        self.package = ""
        self.ui_source = None
        self.known_layout = False
        self.use_key = False

    def available(self):
        return self.adb.available

    def shell(self, args):
        reply = self.adb.shell(self.serial, args, check=True, timeout=15)
        if re.search(r"Error:|Exception|INJECT_EVENTS|Permission Denial", reply.stdout + reply.stderr):
            raise BackendError((reply.stdout + reply.stderr).strip()[:600])
        return reply.stdout

    def focus(self):
        dump = self.shell(
            "dumpsys window | grep -E 'mCurrentFocus|mFocusedApp|isStatusBarKeyguard|mDreamingLockscreen|mShowingLockscreen'"
        )
        if re.search(r"(isStatusBarKeyguard|mDreamingLockscreen|mShowingLockscreen)=true", dump):
            raise BackendError("unlock the phone and keep the display on")
        app = re.search(r"mCurrentFocus=.*?\s([\w.]+)/", dump)
        if not app and "mCurrentFocus=" not in dump:
            app = re.search(r"mFocusedApp=.*?\s([\w.]+)/", dump)
        return app[1] if app else None

    def send(self, *event):
        if not self.package or self.focus() != self.package:
            raise BackendError("capture app lost focus; no input sent")
        self.shell(["input", *map(str, event)])

    def views(self, needed=()):
        """Use resource IDs first, then a live accessibility tree for unknown controls."""
        views = {}
        if self.ui_source != "uiautomator":
            data = self.adb.shell(self.serial, ["dumpsys", "activity", self.package], timeout=8)
            views = ui.controls(data.stdout, self.package)
            # MIUI temporarily hides all actionable views on transitions. Its
            # accessibility tree can contain only the status bar. Keep polling
            # this app's resource tree once the layout has been recognized.
            self.known_layout |= miui.recognized(data.stdout)
            if self.known_layout:
                self.ui_source = "activity"
                return views
            if views.keys() & set(needed):
                self.ui_source = "activity"
                return views
        if self.focus() != self.package:
            return {}
        try:
            dump = self.adb.exec_out(self.serial, ["uiautomator", "dump", "/dev/tty"], timeout=7)
            accessible = ui.accessibility_controls(dump.stdout, self.package)
        except DeviceError:
            return views
        if accessible and (not views or not needed or accessible.keys() & set(needed)):
            self.ui_source = "uiautomator"
            return accessible
        return views

    def control(self, ids, timeout=3, *, tap=False):
        end = time.monotonic() + timeout
        while True:
            views = self.views(ids)
            point = ui.point(views, ids)
            if point:
                if tap:
                    self.send("tap", *point)
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.16)

    def tap(self, ids):
        if not self.control(ids, tap=True):
            raise BackendUnavailable("no unique visible enabled control for " + "/".join(ids))

    def shutter(self, kind):
        keys = ui.PHOTO if kind == "photo" else ui.VIDEO
        views = self.views(keys)
        if views.keys() & set(ui.RECORDING + ui.VIDEO_STOP + ui.REVIEW):
            raise RecordingUnconfirmed("capture app has an existing recording or pending review")
        point = ui.point(views, keys)
        self.use_key = miui.SHUTTER in views
        if (self.use_key and point) or (kind == "photo" and not point and not views.keys() & set(keys)):
            self.send("keyevent", 27)
            return "KEYCODE_CAMERA"
        if not point:
            raise BackendUnavailable("cannot uniquely identify shutter")
        self.send("tap", *point)
        return "tap"

    def open(self, req):
        kind = req.kind
        package = resolve(self.adb, self.serial, kind)
        if self.focus() == package and package:
            self.package = package
            if self.views().keys() & set(ui.RECORDING + ui.VIDEO_STOP + ui.REVIEW + ui.FINISH):
                raise RecordingUnconfirmed("capture app has an existing recording or pending review")
        args = ["am", "start", "-W", "-a", ACTIONS[kind]]
        if kind == "video":
            args += ["--ei", "android.intent.extra.durationLimit", str(math.ceil(req.duration))]
        launched = self.shell(args)
        activity = re.search(r"Activity:\s*([\w.]+)/(\S+)", launched)
        if activity and "ResolverActivity" not in activity[2]:
            package = package or activity[1]
        if not package or package == "android" or self.focus() != package:
            raise BackendUnavailable(
                "choose a default capture app, unlock the phone and allow app permissions"
            )
        self.package = package

    def camera(self, req):
        time.sleep(1.5)
        for attempt in range(2):
            dump = self.shell(["dumpsys", "media.camera"])
            idx = active_camera(dump, self.package)
            if idx is None and "Active Camera Clients:" in dump:
                raise BackendError("camera did not open; close other camera clients and reopen the camera")
            facing = camera_info(dump)["facing"].get(idx)
            if not req.facing or facing == req.facing:
                return {"camera_id": idx, "facing": facing}
            if attempt or not facing or req.facing == "external":
                raise BackendError("cannot verify requested camera facing")
            self.tap(ui.PICKER)
            time.sleep(1.5)

    def autofocus(self, camera_id):
        """Request a focus scan only on a known camera preview. Never tap an arbitrary screen."""
        fallback = {"method": "camera_default", "lock_confirmed": False}
        if camera_id is None:
            return fallback
        try:
            views = self.views(ui.FOCUS)
        except (BackendError, DeviceError):
            return fallback
        point = ui.point(views, ui.FOCUS)
        if not point or not ui.point(views, ui.PHOTO):
            return fallback
        self.send("tap", *point)
        state = {"method": "tap_preview_center", "lock_confirmed": False}
        if miui.FOCUS not in views:
            time.sleep(0.8)
            return state
        previous = None
        # A stable lens reading indicates settling, not a guarantee of sharpness.
        for i in range(5):
            time.sleep(0.35)
            dump = self.shell(["dumpsys", "media.camera"])
            if active_camera(dump, self.package) != camera_id:
                raise BackendError("camera changed during autofocus")
            current = miui.focus_state(dump)
            state.update(current)
            diopter = current.get("diopter")
            if i >= 1 and diopter and previous == diopter:
                state["lens_stable"] = True
                break
            previous = diopter
            if i >= 2 and not diopter:
                break
        return state

    def record_audio(self, req):
        self.tap(ui.RECORD)
        started = iso_now()
        begin = time.monotonic()
        try:
            req.on_trigger()
            if not self.control(ui.STOP):
                raise BackendError("recorder did not show a stop control; check microphone permission")
            req.on_start(self.name)
            req.wait(req.duration - (time.monotonic() - begin))
        finally:
            try:
                self.tap(ui.STOP)
            except (BackendError, DeviceError) as exc:
                raise RecordingUnconfirmed(
                    "cannot verify recorder stop; check the phone and save manually"
                ) from exc
            try:
                req.on_finish()
            finally:
                if self.focus() == self.package:
                    self.control(ui.FINISH, 2, tap=True)  # Some recorders immediately save and return.
        return started

    def video_state(self, timeout):
        """One snapshot per poll avoids pressing a shutter after automatic stop."""
        deadline = time.monotonic() + timeout
        while True:
            if self.focus() != self.package:
                return "left", None
            views = self.views(ui.VIDEO_STOP + ui.RECORDING + ui.REVIEW)
            stop = ui.point(views, ui.VIDEO_STOP)
            review = ui.point(views, ui.REVIEW)
            if review and not stop and not views.keys() & set(ui.RECORDING):
                return "review", review
            if stop and not review:
                return "recording", stop
            if not review and views.keys() & set(ui.RECORDING):
                return "recording", None
            if time.monotonic() >= deadline:
                return "unknown", None
            time.sleep(0.15)

    def finish_video(self):
        state, point = self.video_state(2)
        if state == "recording":
            if point:
                self.send("tap", *point)
            elif self.use_key:
                self.send("keyevent", 27)
            else:
                raise RecordingUnconfirmed("no verified video stop control; check the camera")
            state, point = self.video_state(3)
        if state == "review":
            self.send("tap", *point)
        elif state != "left":
            raise RecordingUnconfirmed("cannot confirm video completion; check the camera review screen")

    def record_video(self, req, params):
        params["shutter"] = self.shutter("video")
        started = iso_now()
        begin = time.monotonic()
        try:
            req.on_trigger()
            state, _ = self.video_state(max(3, min(req.duration, 5)))
            if state not in ("recording", "review"):
                raise RecordingUnconfirmed(
                    "recording state unknown; check the camera and stop manually if necessary"
                )
            req.on_start(self.name)
            if state == "recording":
                req.wait(req.duration + 0.35 - (time.monotonic() - begin))
        finally:
            try:
                self.finish_video()
            except (BackendError, DeviceError) as exc:
                raise RecordingUnconfirmed(f"verify camera stop on the phone: {exc}") from exc
            finally:
                req.on_finish()
        return started

    def pull_new(self, changes, req):
        deadline = time.monotonic() + 12
        previous = {}
        while time.monotonic() < deadline:
            files = changes.fresh()
            if len(files) > 1:
                raise BackendError("multiple new media files; cannot identify the requested capture safely")
            if files and files == previous:
                remote, size = next(iter(files.items()))
                local = changes.export(remote, req.output_dir)
                if local.is_file() and local.stat().st_size == size:
                    return remote, local
            previous = files
            time.sleep(0.35)
        raise BackendError("no new completed media file; check shutter control and storage access")

    def capture(self, request: CaptureRequest) -> CaptureResult:
        req = request
        params = {"requested_seconds": req.duration}
        self.package = ""
        self.ui_source = None
        self.known_layout = False
        self.open(req)
        triggered = False
        try:
            if req.kind != "audio":
                params.update(self.camera(req))
            changes = MediaChanges(self.adb, self.serial, req.kind, recorder_dirs=self.recorder_dirs)
            if req.stopped():
                raise BackendError("stopped before capture")
            if req.kind == "audio":
                if not self.control(ui.RECORD):
                    raise BackendUnavailable("no supported recorder controls")
                triggered = True
                started = self.record_audio(req)
            elif req.kind == "video":
                if not self.control(ui.VIDEO, 1):
                    raise BackendUnavailable("no recognized video shutter and stop controls")
                triggered = True
                started = self.record_video(req, params)
            else:
                params["autofocus"] = self.autofocus(params["camera_id"])
                params["shutter"] = self.shutter("photo")
                started = iso_now()
                req.on_start(self.name)
                req.on_finish()
            finished = iso_now()
            remote, local = self.pull_new(changes, req)
            params.update(package=self.package, original=remote, controls=self.ui_source)
            return CaptureResult(self.name, req.kind, [str(local)], started, finished, params)
        finally:
            try:
                if not triggered and self.focus() == self.package:
                    self.send("keyevent", 4)
            except (BackendError, DeviceError):
                pass
