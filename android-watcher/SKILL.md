---
name: android-watcher
description: Use a USB-connected Android phone as an external camera, microphone, video recorder or motion sensor to debug embedded GUI, hardware, sound, orientation and vibration. Use for Android Watcher captures, event-marked sessions, phone compatibility checks and ADB troubleshooting.
---

# Android Watcher

Run commands from the target project on a host with access to the phone through ADB. Use the installed `watcher` command when available. Otherwise, resolve `scripts/watcher.py` relative to this file and replace `watcher` in each example with `python3 "/absolute/path/to/scripts/watcher.py"` on macOS or Linux, or `python "C:\path\to\scripts\watcher.py"` on Windows. Use Python 3.10 or later. Keep media local and preserve the phone's originals. No APK, root access, or cloud service is required.

## Prepare

1. Run `watcher devices` and `watcher doctor`. For multiple phones, choose the intended serial and pass `--serial SERIAL` to each command. If the intended phone is ambiguous, ask which one to use.
2. Read `recommended_backends`, `backend_order` and `limitations`. Let the device's Android API, available tools, resolved applications and current UI determine the path. For a new phone or changed browser, use `watcher doctor --refresh --probe-browser` when browser capabilities matter. This opens a local page and checks interfaces and codecs without capturing media or sensor samples. Permissions and usable streams require actual capture. Prefer a short trial of the requested capability before a long run. See [compatibility](references/compatibility.md) for verification status.
3. For connection or permission issues, follow [troubleshooting](references/troubleshooting.md). Identify the failing layer before asking the user for a specific action. Once authorized, continue without repeated prompts. Apply vendor-specific settings only if supported by the connected device and relevant to the failing path.
4. Keep the phone unlocked and the capture app visible. For an external display, place the target near the center of the rear camera's view, with adequate light and distance. Avoid switching apps while a capture is active.

## Collect evidence

```bash
watcher photo --facing back
watcher audio --duration 5
watcher video --duration 10
watcher imu --duration 5
watcher start --video --audio --imu --duration 60
watcher mark "Board powered on"
watcher stop
watcher inspect after.jpg --compare before.jpg --crop 100 100 640 480
```

- Prefer automatic selection. Use `--backend scrcpy|native|browser|sensorservice` to reproduce a specific path. Forced selection disables fallback. The APK adapter is reserved.
- For photos, check `result.parameters.autofocus` on native. When the preview, shutter and active camera are identifiable, Watcher can tap the center before shutter. Otherwise it relies on camera autofocus. Confirm sharpness by opening the photo or a crop. In browsers, check whether the source was ImageCapture or a video frame.
- For standalone IMU, prefer the browser in the foreground. When needed, tap the page's Start button and accept motion permission. The page uses a loopback-only service through ADB reverse. DeviceMotion and Generic Sensor APIs vary by browser. Missing axes remain blank.
- For video and audio together, use a single recording and extract the audio track. With IMU, the system camera can stay in front while Watcher polls recent sensorservice events. Some phones expose no fresh buffers. On those devices the browser is tried for joint capture. Check actual rates and gaps before drawing conclusions.
- Wait for start to report readiness before performing the operation and marking it. Start defaults to 60 seconds. The host worker saves and analyzes on timeout or on stop. Stop also retrieves the most recent completed session. Use one output root per simultaneous session and the same `--output DIR` for start, mark and stop. The default root is `./capture` or `WATCHER_CAPTURE_DIR`.
- If a phone reports an unconfirmed recording state, check for a running recording or unsaved review on the phone before retrying. A failure or `IncompleteCapture` needs inspection. Report missing streams explicitly. Never present an old file, screenshot or preview as a successful camera capture.

## Interpret and verify

Read `run_dir` in the command's JSON output, then inspect `device.json`, `events.json` and `report.json` in that directory. Check actual streams, durations, failures and limitations. Use FFmpeg, ffprobe and Pillow for full analysis. If the agent cannot view images or play audio, report the measured values and relevant file paths. Flag any visual or listening checks that still need review.

- Open `photo.jpg`, `contact-sheet.jpg` and the sharpest or event-adjacent frame. Read the visible UI, indicator, label or error. Use `inspect` on aligned images to compare the same region in oriented pixels. Review `region.png` and `difference.png`. Exposure changes and camera movement affect pixel differences.
- Check waveform, spectrum, RMS, peaks, first sound, quiet intervals and clipping. Silence may be intentional. Static scenes can trigger freeze detection. Verify against the device's expected behavior.
- Check IMU samples, mean rate, maximum gaps, tilt, angular velocity and vibration RMS. Empty axes are missing observations. Ignore unreliable frequency estimates from sparse or irregular samples. Keep frequency claims below the usable sampling limit.
- Compare host event offsets with the nearest preview and actual track lengths. Treat `approx_capture_seconds` as an estimate. Do not claim frame-accurate synchronization. Reproduce with the same scene, placement, backend and event after a code change. Report the observed change and link to the relevant artifacts.
