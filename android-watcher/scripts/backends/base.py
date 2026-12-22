"""One blocking capture lifecycle for foreground calls and background workers."""

from __future__ import annotations

import dataclasses
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol


class BackendError(RuntimeError):
    """A backend cannot provide the requested capture."""


class RecordingUnconfirmed(BackendError):
    """Do not open another application over a potentially active recording."""


class BackendUnavailable(BackendError):
    """The backend is not installed or not supported by this device."""


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclasses.dataclass
class CaptureRequest:
    kind: str
    output_dir: Path
    duration: float | None = None
    facing: str | None = None
    serial: str | None = None
    options: dict[str, Any] = dataclasses.field(default_factory=dict)
    on_trigger: Callable[[], None] = lambda: None
    on_start: Callable[[str], None] = lambda backend: None
    on_finish: Callable[[], None] = lambda: None
    stopped: Callable[[], bool] = lambda: False

    def wait(self, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.stopped():
                return True
            time.sleep(max(0, min(0.1, deadline - time.monotonic())))
        return False


@dataclasses.dataclass
class CaptureResult:
    backend: str
    kind: str
    files: list[str] = dataclasses.field(default_factory=list)
    started_at: str | None = None
    finished_at: str | None = None
    parameters: dict[str, Any] = dataclasses.field(default_factory=dict)
    limitations: list[str] = dataclasses.field(default_factory=list)
    success: bool = True

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


class Backend(Protocol):
    name: str

    def available(self) -> bool: ...
    def capture(self, request: CaptureRequest) -> CaptureResult: ...
