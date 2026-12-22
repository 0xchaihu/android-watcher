"""Optional MIUI resources matched by the active app's view IDs."""

import re

SHUTTER = "v9_shutter_button_internal"
RECORDING = "v9_recording_pause"
REVIEW = "inten_done_apply"
PICKER = "v9_camera_picker"
FOCUS = "v6_focus_view"
RECORDER_DIR = "/sdcard/MIUI/sound_recorder"


def recognized(hierarchy):
    return any("app:id/" + key in hierarchy for key in (SHUTTER, RECORDING, REVIEW)) or (
        "app:id/btn_record_stop" in hierarchy and bool(re.search(r"app:id/btn_record\b", hierarchy))
    )


def input_blocked(device):
    return bool(device.miui and device.adb_input == "0")


def focus_state(dump):
    """Read active HAL values, which follow the static parameter lists on legacy MIUI."""
    state = {}
    for name, key in (("focus-mode", "mode"), ("focus-areas", "area"), ("cur-focus-diopter", "diopter")):
        values = re.findall(rf"(?m)^\s*{name}:\s*([^\r\n]+)", dump)
        if values:
            state[key] = values[-1].strip()
    return state
