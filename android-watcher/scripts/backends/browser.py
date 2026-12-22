"""A single local, token-scoped Web API capture page per session."""

from __future__ import annotations

import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode, urlparse

from ..device import ADBClient, DeviceError
from .base import BackendError, CaptureRequest, CaptureResult, iso_now


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, mime="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        service = self.server.service
        path = urlparse(self.path).path
        if path == service.prefix + "capture.html":
            self.reply(service.asset.read_bytes(), "text/html; charset=utf-8")
        elif path == service.prefix + "status":
            self.reply(json.dumps({"stop": service.request.stopped()}).encode())
        else:
            self.send_error(404)

    def do_POST(self):
        service = self.server.service
        if not self.path.startswith(service.prefix):
            self.send_error(404)
            return
        name = self.path[len(service.prefix) :]
        try:
            size = int(self.headers.get("Content-Length", "0"))
            self.connection.settimeout(20)
            if name == "event" and 0 < size <= 8192:
                event = json.loads(self.rfile.read(size))
                if not isinstance(event, dict):
                    raise ValueError()
                service.events.append(event)
                if event.get("type") == "started":
                    service.ready.set()
                elif event.get("type") in ("error", "finished"):
                    service.done.set()
            elif name in service.expected and 0 < size <= 1024**3:
                target = service.request.output_dir / name
                with target.open("xb") as out:
                    while size:
                        chunk = self.rfile.read(min(size, 65536))
                        if not chunk:
                            raise ValueError()
                        out.write(chunk)
                        size -= len(chunk)
                service.files.append(str(target))
            else:
                raise ValueError()
        except (ValueError, OSError):
            self.send_error(400)
            return
        self.reply(b'{"ok":true}')

    def log_message(self, *_):
        pass


class BrowserService:
    def __init__(self, request, asset, port):
        self.request, self.asset = request, asset
        self.expected = {
            "probe": set(),
            "photo": {"photo.jpg"},
            "audio": {"audio.webm", "audio.mp4"},
            "video": {"video.webm", "video.mp4"},
            "imu": {"imu.csv"},
        }[request.kind]
        if request.options.get("imu"):
            self.expected.add("imu.csv")
        self.prefix = "/" + secrets.token_hex(16) + "/"
        self.events, self.files = [], []
        self.ready, self.done = threading.Event(), threading.Event()
        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.service = self
        self.port = self.server.server_port

    def start(self):
        threading.Thread(target=self.server.serve_forever, args=(0.1,), daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class BrowserBackend:
    name = "browser"

    def __init__(self, adb: ADBClient, serial: str, asset=None, port=8765):
        self.adb, self.serial, self.port = adb, serial, port
        self.asset = Path(asset or Path(__file__).resolve().parents[2] / "assets" / "capture.html")

    def available(self):
        return self.adb.available and self.asset.is_file()

    def capture(self, request: CaptureRequest) -> CaptureResult:
        try:
            service = BrowserService(request, self.asset, self.port)
        except OSError:
            service = BrowserService(request, self.asset, 0)
        service.start()
        mapped = active = False
        try:
            mapping = self.adb.reverse(self.serial, service.port)
            if mapping.returncode:
                raise BackendError(mapping.stderr or "adb reverse failed")
            mapped = True
            query = urlencode(
                {
                    "kind": request.kind,
                    "duration": request.duration or 0,
                    "imu": int(bool(request.options.get("imu"))),
                    "facing": request.facing or "",
                }
            )
            url = f"http://127.0.0.1:{service.port}{service.prefix}capture.html?{query}"
            launch = self.adb.shell(
                self.serial,
                ["am", "start", "-a", "android.intent.action.VIEW", "-d", url],
                timeout=15,
                check=True,
            )
            if "Error:" in launch.stdout or "unable to resolve" in launch.stdout:
                raise BackendError("no browser resolved the capture URL")
            deadline = time.monotonic() + 40
            while True:
                if service.ready.is_set() and not active:
                    started = iso_now()
                    active = True
                    request.on_start(self.name)
                    deadline = time.monotonic() + (request.duration or 1) + 35
                if service.done.is_set():
                    break
                if request.stopped():
                    deadline = min(deadline, time.monotonic() + 25)
                if time.monotonic() >= deadline:
                    raise BackendError("browser timed out; keep the page open and check permissions")
                time.sleep(0.08)
            errors = [str(e.get("message")) for e in service.events if e.get("type") == "error"]
            if request.kind == "probe" and not errors:
                observed = service.events[-1].get("observed")
                if not isinstance(observed, dict) or not all(
                    isinstance(observed.get(kind), bool) for kind in ("photo", "audio", "video", "imu")
                ):
                    raise BackendError("invalid browser capability report")
                return CaptureResult(self.name, request.kind, parameters=observed)
            if errors or not service.files or not active:
                raise BackendError(", ".join(errors) or "browser did not return a capture")
            return CaptureResult(
                self.name,
                request.kind,
                service.files,
                started,
                iso_now(),
                {"requested_seconds": request.duration, "events": service.events},
            )
        finally:
            if active:
                request.on_finish()
            service.stop()
            if mapped:
                try:
                    self.adb.reverse(self.serial, service.port, remove=True)
                except DeviceError:
                    pass
