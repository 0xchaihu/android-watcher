"""Reserved adapter for a future dedicated Android capture APK."""

from __future__ import annotations

from typing import Any

from ..backends.base import BackendUnavailable, CaptureRequest, CaptureResult


class ApkBackend:
    name = "apk"

    def __init__(self, *_: Any, **__: Any):
        pass

    def available(self) -> bool:
        return False

    def capture(self, request: CaptureRequest) -> CaptureResult:
        raise BackendUnavailable("the optional capture APK is not installed")

    def start(self, requests: Any) -> list[Any]:
        raise BackendUnavailable("the optional capture APK is not installed")
