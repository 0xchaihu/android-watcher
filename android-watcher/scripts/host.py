"""Host primitives shared by capture commands and background workers."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    # Use the native error code. The C runtime can lose the reason for lock failure.
    _lock_file = ctypes.WinDLL("kernel32", use_last_error=True).LockFile
    _lock_file.argtypes = [wintypes.HANDLE, *([wintypes.DWORD] * 4)]
    _lock_file.restype = wintypes.BOOL
    ERROR_LOCK_VIOLATION = 33
else:
    import fcntl


@contextmanager
def file_lock(path: Path, *, blocking: bool = True):
    """Lock a dedicated file. Closing the handle releases the lock, even after a crash."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if os.name == "nt":
            # Lock the same byte even for empty files. Windows permits locking beyond EOF.
            native = msvcrt.get_osfhandle(handle.fileno())
            while not _lock_file(native, 0, 0, 1, 0):
                error = ctypes.get_last_error()
                if error != ERROR_LOCK_VIOLATION:
                    raise ctypes.WinError(error)
                if not blocking:
                    raise BlockingIOError("lock already held")
                time.sleep(0.03)
        else:
            flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
            fcntl.flock(handle, flags)
        yield


def worker_options():
    if os.name != "nt":
        return {"start_new_session": True}
    # A private console lets a background worker signal its own scrcpy process group.
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": startup}


def recorder_options():
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {}


def stop_recorder(process):
    """Give scrcpy time to write its container trailer before any forced shutdown."""
    if process.poll() is not None:
        return
    try:
        process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
        process.wait(timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        if process.poll() is None:
            process.kill()
            process.wait()
