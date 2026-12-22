"""Discover Android capture controls without depending on the phone model or screen size."""

import json
import os
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

from . import miui

# Only use exact, action-specific IDs and accessibility labels. A generic OK,
# Back or permission button must never be treated as a capture control.
RECORD = (
    "btn_record",
    "record_button",
    "start_recording",
    "recordButton",
    "record_start",
    "@record",
    "@start",
)
STOP = ("btn_record_stop", "stop_button", "stop_recording", "stopButton", "record_stop", "@stop")
FINISH = (
    "btn_finish",
    "save_button",
    "accept_button",
    "save_recording",
    "saveButton",
    "acceptButton",
    "@save",
)
REVIEW = (
    miui.REVIEW,
    "intent_done_apply",
    "done_button",
    "review_done",
    "review_done_button",
    "btn_done",
    "btn_save",
    "@save",
)
SHUTTER = (
    miui.SHUTTER,
    "shutter_button",
    "shutter",
    "shutterButton",
    "camera_shutter_button",
    "capture_button",
)
PHOTO = (*SHUTTER, "photo_shutter_button", "take_picture", "@photo")
VIDEO = (*SHUTTER, "video_shutter_button", "video_record_button", "start_video", "@video", "@start")
VIDEO_STOP = ("video_stop_button", "stop_video", "stop_recording_button", "stop_video_button", *STOP)
RECORDING = (miui.RECORDING, "recording_pause", "pause_recording", "pause_recording_button", "@pause")
PICKER = (
    miui.PICKER,
    "camera_switch_button",
    "switch_camera",
    "camera_switch",
    "switch_camera_button",
    "@switch",
)
FOCUS = (miui.FOCUS, "camera_focus_view", "focus_overlay", "camera_preview", "preview_view")
LABELS = {
    "@photo": ("take photo", "take picture", "capture photo"),
    "@video": ("start video recording", "record video", "start video"),
    "@start": ("start recording",),
    "@record": ("record audio", "start audio recording"),
    "@stop": ("stop recording", "stop audio recording", "stop video recording", "stop video"),
    "@pause": ("pause recording", "pause video recording"),
    "@save": ("save", "save recording", "save video", "use video", "done"),
    "@switch": ("switch camera", "switch cameras", "flip camera"),
}


@lru_cache(maxsize=1)
def _label_roles(table):
    roles = {text: role for role, labels in LABELS.items() for text in labels}
    if table:
        for role, words in json.loads(Path(table).read_text(encoding="utf-8")).items():
            if role not in LABELS:
                raise ValueError(f"Unknown device control role {role}")
            for word in words:
                label = word.strip().casefold()
                if not label or roles.setdefault(label, role) != role:
                    raise ValueError(f"Invalid or conflicting device label for {role}")
    return roles


def point(views, keys):
    candidates = {views[k] for k in keys if k in views}
    return next(iter(candidates)) if len(candidates) == 1 else None


def accessibility_controls(dump, package):
    """UIAutomator reports absolute screen bounds and may append a status line."""
    start = dump.find("<hierarchy")
    end = dump.rfind("</hierarchy>")
    if start < 0 or end < start:
        return {}
    try:
        root = ET.fromstring(dump[start : end + len("</hierarchy>")])
    except ET.ParseError:
        return {}
    roles = _label_roles(os.environ.get("WATCHER_DEVICE_LABELS"))
    found = {}
    for node in root.iter("node"):
        attrs = node.attrib
        if (
            attrs.get("package") != package
            or attrs.get("enabled") != "true"
            or attrs.get("visible-to-user") == "false"
        ):
            continue
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", attrs.get("bounds", ""))
        if not bounds:
            continue
        left, top, right, bottom = map(int, bounds.groups())
        if left >= right or top >= bottom:
            continue
        key = attrs.get("resource-id", "").split("/")[-1]
        if attrs.get("clickable") != "true" and key not in FOCUS:
            continue
        # A toggle often retains the same resource ID when its function changes.
        labels = {
            roles.get(attrs.get(k, "").strip().casefold()) for k in ("content-desc", "text")
        } - {None}
        if len(labels) > 1:
            continue
        if labels:
            key = labels.pop()
        if key:
            found.setdefault(key, set()).add(((left + right) // 2, (top + bottom) // 2))
    return {k: next(iter(points)) if len(points) == 1 else None for k, points in found.items()}


_VIEW = re.compile(r"\{[a-fA-F0-9]+\s+([VIG]\S+)\s+\S+\s+(-?\d+),(-?\d+)-(-?\d+),(-?\d+)")
_ID = re.compile(r"\b\w+:id/([\w_]+)")


def controls(dump: str, package: str) -> dict[str, tuple[int, int] | None]:
    result = {}
    stack = []
    matching = inside = False
    for line in dump.splitlines():
        content = line.lstrip()
        indent = len(line) - len(content)
        if content.startswith("ACTIVITY "):
            matching = content.startswith("ACTIVITY " + package + "/")
            inside = False
        elif matching and content == "View Hierarchy:":
            inside = True
            start = indent
            stack.clear()
            result.clear()
        elif inside and content:
            if indent <= start:
                inside = False
                continue
            while stack and stack[-1][0] >= indent:
                stack.pop()
            node = _VIEW.search(content)
            if not node:
                continue
            flags = node[1]
            left, top, right, bottom = map(int, node.groups()[1:])
            _, x, y, visible = stack[-1] if stack else (0, 0, 0, True)
            visible = visible and flags[0] == "V" and right > left and bottom > top
            stack.append((indent, x + left, y + top, visible))
            name = _ID.search(content)
            if name and visible and flags[2:3] == "E":
                center = (x + (left + right) // 2, y + (top + bottom) // 2)
                result[name[1]] = center if result.get(name[1], center) == center else None
    return result
