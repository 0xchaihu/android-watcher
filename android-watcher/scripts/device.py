"""ADB discovery and device information for android-watcher.

The module deliberately keeps ADB invocation in one small class.  Tests and
alternative transports can provide a compatible runner without needing a
phone or an adb binary on the test machine.
"""

from __future__ import annotations

import dataclasses
import os
import platform
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence


class DeviceError(RuntimeError):
    """An ADB operation could not be completed."""


class ToolUnavailable(DeviceError):
    """A required local executable is not installed."""


@dataclasses.dataclass
class Device:
    serial: str
    state: str = "unknown"
    product: str | None = None
    model: str | None = None
    device: str | None = None
    transport_id: str | None = None
    usb: bool | None = None
    api_level: int | None = None
    android_version: str | None = None
    manufacturer: str | None = None
    brand: str | None = None
    build: str | None = None
    miui: str | None = None
    adb_input: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class CommandOutput:
    args: list[str]
    returncode: int
    stdout: str = ""
    stderr: str = ""


Runner = Callable[..., subprocess.CompletedProcess[str]]


def find_adb() -> str | None:
    executable = os.environ.get("ADB") or shutil.which("adb")
    if executable:
        return executable
    roots = [
        Path(os.environ[name]) for name in ("ANDROID_HOME", "ANDROID_SDK_ROOT") if os.environ.get(name)
    ]
    try:
        home = Path.home()
    except RuntimeError:
        home = None
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk")
    elif home:
        locations = {"Darwin": "Library/Android/sdk", "Windows": "AppData/Local/Android/Sdk"}
        roots.append(home / locations.get(platform.system(), "Android/Sdk"))
    for root in roots:
        candidate = root / "platform-tools" / ("adb.exe" if os.name == "nt" else "adb")
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate.resolve())
    return None


class ADBClient:
    """Small, injectable wrapper around the host adb executable."""

    def __init__(self, executable: str | None = None, runner: Runner | None = None):
        self.executable = executable or find_adb()
        self.runner = runner or subprocess.run

    @property
    def available(self) -> bool:
        return bool(self.executable)

    def _run(
        self,
        args: Sequence[str],
        *,
        serial: str | None = None,
        timeout: float = 30,
        check: bool = False,
    ) -> CommandOutput:
        if not self.executable:
            raise ToolUnavailable("adb was not found. Install Android platform-tools or set ADB.")
        command = [self.executable]
        if serial:
            command += ["-s", serial]
        command += list(args)
        try:
            completed = self.runner(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            self.executable = None
            raise ToolUnavailable(f"adb executable is unavailable: {command[0]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise DeviceError(f"adb timed out after {timeout:g}s: {' '.join(command)}") from exc
        output = CommandOutput(
            args=command,
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )
        if check and output.returncode:
            detail = (output.stderr or output.stdout).strip()
            raise DeviceError(f"adb failed ({output.returncode}): {detail}")
        return output

    def version(self) -> str | None:
        try:
            result = self._run(["version"], timeout=10)
        except DeviceError:
            return None
        match = re.search(r"(?m)^Version\s+(\S+)", result.stdout) or re.search(
            r"Android Debug Bridge version\s+([^\s]+)", result.stdout
        )
        return (
            match.group(1)
            if match
            else result.stdout.strip().splitlines()[0]
            if result.stdout.strip()
            else None
        )

    def list_devices(self) -> list[Device]:
        result = self._run(["devices", "-l"], timeout=15, check=True)
        devices: list[Device] = []
        for raw in result.stdout.splitlines():
            line = raw.strip()
            if not line or line.startswith("List of devices attached"):
                continue
            state_match = re.match(r"^(\S+)\s+(no permissions|unauthorized|offline|device)\b", line)
            if state_match:
                serial, state = state_match.group(1), state_match.group(2)
                rest = line[state_match.end() :].split()
            else:
                parts = line.split()
                if len(parts) < 2:
                    continue
                serial, state, rest = parts[0], parts[1], parts[2:]
            fields: dict[str, str] = {}
            for token in rest:
                if ":" in token:
                    key, value = token.split(":", 1)
                    fields[key] = value
            devices.append(
                Device(
                    serial=serial,
                    state=state,
                    product=fields.get("product"),
                    model=fields.get("model"),
                    device=fields.get("device"),
                    transport_id=fields.get("transport_id"),
                    usb=not serial.startswith("emulator-") and ":" not in serial,
                )
            )
        return devices

    def shell(
        self, serial: str, command: str | Sequence[str], *, timeout: float = 30, check: bool = False
    ) -> CommandOutput:
        args = ["shell"] + (
            [command] if isinstance(command, str) else [shlex.quote(str(arg)) for arg in command]
        )
        return self._run(args, serial=serial, timeout=timeout, check=check)

    def exec_out(
        self, serial: str, command: Sequence[str], *, timeout: float = 60, check: bool = False
    ) -> CommandOutput:
        return self._run(["exec-out", *command], serial=serial, timeout=timeout, check=check)

    def exec_out_bytes(
        self, serial: str, command: Sequence[str], *, timeout: float = 60, check: bool = False
    ) -> bytes:
        if not self.executable:
            raise ToolUnavailable("adb was not found. Install Android platform-tools or set ADB.")
        args = [self.executable, "-s", serial, "exec-out", *command]
        try:
            completed = self.runner(args, capture_output=True, text=False, timeout=timeout, check=False)
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise DeviceError(f"adb exec-out failed: {' '.join(args)}") from exc
        if check and completed.returncode:
            detail = (
                completed.stderr.decode(errors="replace")
                if isinstance(completed.stderr, bytes)
                else str(completed.stderr or "")
            )
            raise DeviceError(f"adb exec-out failed ({completed.returncode}): {detail.strip()}")
        return completed.stdout or b""

    def pull(
        self, serial: str, remote: str, local: str, *, timeout: float = 120, check: bool = True
    ) -> CommandOutput:
        return self._run(["pull", remote, local], serial=serial, timeout=timeout, check=check)

    def read_content(self, serial: str, uri: str, target: Path, timeout: float = 120):
        if not re.fullmatch(r"content://media/external/(images|video|audio)/media/\d+", uri):
            raise DeviceError("invalid MediaStore item URI")
        if not self.executable:
            raise ToolUnavailable("adb is unavailable")
        args = [self.executable, "-s", serial, "exec-out", "content", "read", "--uri", uri]
        try:
            with target.open("wb") as stream:
                result = self.runner(
                    args, stdout=stream, stderr=subprocess.PIPE, timeout=timeout, check=False
                )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DeviceError(f"cannot export MediaStore item: {exc}") from exc
        if result.returncode:
            raise DeviceError(f"MediaStore read failed for {uri}")

    def reverse(self, serial: str, port: int, *, remove: bool = False) -> CommandOutput:
        args = (
            ["reverse", "--remove", f"tcp:{port}"]
            if remove
            else ["reverse", "--no-rebind", f"tcp:{port}", f"tcp:{port}"]
        )
        return self._run(args, serial=serial, timeout=15)

    def get_properties(self, serial: str) -> dict[str, str]:
        result = self.shell(serial, ["getprop"], timeout=20)
        props: dict[str, str] = {}
        for line in result.stdout.splitlines():
            match = re.match(r"\[([^]]+)\]: \[([^]]*)\]", line.strip())
            if match:
                props[match.group(1)] = match.group(2)
        return props

    def enrich(self, device: Device) -> Device:
        if device.state != "device":
            return device
        try:
            props = self.get_properties(device.serial)
        except DeviceError:
            return device
        device.api_level = _as_int(props.get("ro.build.version.sdk"))
        device.android_version = props.get("ro.build.version.release")
        device.manufacturer = props.get("ro.product.manufacturer") or props.get("ro.product.brand")
        device.brand = props.get("ro.product.brand")
        device.build = props.get("ro.build.fingerprint")
        device.miui = props.get("ro.miui.ui.version.name")
        device.adb_input = props.get("persist.security.adbinput")
        device.model = device.model or props.get("ro.product.model")
        device.product = device.product or props.get("ro.product.name")
        return device


def _as_int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def choose_device(devices: Iterable[Device], serial: str | None = None) -> Device:
    available = list(devices)
    if serial:
        for device in available:
            if device.serial == serial:
                if device.state != "device":
                    raise DeviceError(f"device {serial} is not ready (state: {device.state})")
                return device
        raise DeviceError(f"device {serial} is not connected")
    ready = [device for device in available if device.state == "device"]
    if not ready:
        if available:
            states = ", ".join(f"{d.serial}={d.state}" for d in available)
            raise DeviceError(f"no authorized device is ready ({states})")
        raise DeviceError("no Android device is connected")
    if len(ready) > 1:
        raise DeviceError(
            "multiple devices are connected; specify --serial. Available: "
            + ", ".join(d.serial for d in ready)
        )
    return ready[0]


def _linux_endpoints():
    endpoints = []
    for interface in Path("/sys/bus/usb/devices").glob("*:*"):
        try:
            attrs = ("bInterfaceClass", "bInterfaceSubClass", "bInterfaceProtocol")
            if "".join((interface / a).read_text().strip().lower() for a in attrs) != "ff4201":
                continue
            parent = interface.resolve().parent
            bus, dev = (int((parent / a).read_text().strip()) for a in ("busnum", "devnum"))
            node = f"/dev/bus/usb/{bus:03}/{dev:03}"
            endpoints.append({"node": node, "read_write": os.access(node, os.R_OK | os.W_OK)})
        except (OSError, ValueError):
            continue
    return endpoints


def _host_output(*command):
    try:
        result = subprocess.run(
            command, capture_output=True, encoding="utf-8", errors="replace", timeout=12, check=False
        )
        if not result.returncode:
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def connection_diagnostics(adb: ADBClient, devices: Iterable[Device] | None = None) -> dict[str, Any]:
    """Run only the host's own read-only USB checks. An unavailable check proves nothing."""
    devices = list(devices if devices is not None else adb.list_devices())
    system = platform.system()
    states = [
        {"serial": item.serial, "state": item.state, "transport": item.transport_id} for item in devices
    ]
    hints: list[str] = []
    state_values = {item.state for item in devices}
    if not adb.available:
        hints.append("install Android SDK Platform-Tools and set PATH or ADB to the executable")
    if "unauthorized" in state_values:
        hints.append("unlock the phone and accept the USB debugging RSA prompt")
    if "offline" in state_values:
        hints.append("run adb -s SERIAL reconnect for the offline transport, then adb devices -l")
    if len([d for d in devices if d.state == "device"]) > 1:
        hints.append("select the intended phone with --serial SERIAL")

    endpoints = []
    usb_text = kernel_text = None
    if system == "Linux":
        endpoints = _linux_endpoints()
        usb_text = _host_output("lsusb")
        journal = _host_output(
            "journalctl", "-k", "-b", "--since", "15 minutes ago", "--no-pager", "-o", "short-iso"
        )
        if journal is not None:
            kernel_text = "\n".join(
                line
                for line in journal.splitlines()
                if re.search(r"usb|xhci|typec|mtp|android|xiaomi", line, re.I)
            )[-6000:]
        if "no permissions" in state_values or (not devices and endpoints):
            if endpoints and all(item["read_write"] for item in endpoints):
                hints.append("USB access is already granted. Reconnect and check which user runs adb.")
            else:
                hints.append("check USB device ACLs and udev rules for the ADB interface, then reconnect")
    elif system == "Windows":
        usb_text = _host_output(
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
            "Get-PnpDevice -PresentOnly -ErrorAction Stop | Where-Object { $_.InstanceId -like 'USB*' } | "
            "Select-Object Status,Class,FriendlyName | Format-Table -AutoSize | Out-String -Width 200",
        )
        if not devices or "no permissions" in state_values:
            hints.append(
                "check Android ADB Interface in Device Manager and install the phone maker's USB driver if needed"
            )
    elif system == "Darwin":
        usb_text = _host_output("system_profiler", "SPUSBDataType", "-detailLevel", "mini")
        if not devices or "no permissions" in state_values:
            hints.append(
                "check USB in System Information and allow the accessory on the unlocked Mac if prompted"
            )
    if not devices:
        if usb_text is None and not endpoints:
            hints.append("USB enumeration unavailable. Check the host USB device list manually.")
        hints.append(
            "unlock the phone, enable USB debugging, choose File Transfer and check the USB data cable and port"
        )
    return {
        "host": system,
        "adb": {"path": adb.executable, "available": adb.available, "version": adb.version()},
        "devices": states,
        "usb": usb_text,
        "adb_interfaces": endpoints,
        "kernel": kernel_text,
        "hints": hints,
    }
