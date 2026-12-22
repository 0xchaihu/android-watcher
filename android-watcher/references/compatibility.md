# Compatibility and test results

## Computer operating systems

| Host | Integration | Verification |
|---|---|---|
| Linux | POSIX locks, background sessions, USB interface permissions and kernel logs | Physical Android device and automated tests |
| Windows 10 and 11 | Native Python, per-user installer, Windows file locks, hidden worker console, USB Plug and Play diagnostics | Windows CPython under Wine with simulated ADB. Device discovery and capability checks also used Windows Platform-Tools against the Linux ADB server. Native USB drivers and scrcpy shutdown still need verification. |
| macOS | POSIX locks, background sessions, portable installer and System Information USB checks | Shared Unix paths tested on Linux and macOS USB commands tested with mocks. Native hardware still needs verification. |
| Other Unix systems | Direct Python entry point when Python provides `fcntl.flock` and ADB is available | Best effort. Use the host's USB device list for diagnostics. |

The repository CI matrix covers Windows, macOS and Linux with simulated devices. The physical device results below were recorded on Linux. The connected phone must run Android. Use the same host environment for Python and ADB. WSL and virtual machines need their own access to the USB device or ADB server.

## Check a new phone

1. Run `watcher devices` and `watcher doctor --refresh`. If several phones are connected, pass `--serial SERIAL`. Inspect `camera.facing`, `camera.picture_sizes`, `camera.video_sizes`, `audio.recorder_app` and `sensors.readable_buffers`. On Camera2 devices, `preview_sizes` describes preview output only. An empty list can mean the device did not expose metadata in a recognized format.
2. If browser support matters, run `watcher doctor --refresh --probe-browser`. Inspect `browser.observed`, including `api.audioCodecs` and `api.videoCodecs`. The local page checks interfaces without requesting capture permissions. A short capture is still needed to verify access, recording and sensor delivery.
3. Read `backend_order` for the candidates for each operation. The first choice appears in `recommended_backends`. A value of `unconfirmed` means a trial is needed. Some phones can launch an intent even when they cannot identify the default app in advance. Automatic selection skips a browser known to lack the required API.
4. Test only the requested capabilities. Record the actual backend, stream parameters, sample rates and limitations from the report. Keep device identifiers and captured content local.

The cache key includes the device serial, system build, default app package names and tool versions. Refresh manually after a permission change or an app upgrade that keeps the same package name.

When adding support for another phone, use observed resource IDs, accessibility labels or API differences. Add a test for the behavior and avoid fixed screen coordinates. The skill includes English accessibility labels and language-independent resource IDs. The repository launcher also loads `locales/zh-CN.json` for Chinese device controls. For a standalone installation, set `WATCHER_DEVICE_LABELS` to the absolute path of a trusted JSON label table if needed.

## Physical device tests

The Xiaomi Mi 6X (wayne) ran MIUI V12.0.2.0 on Android 9 (API 28). The Linux host used ADB 37.0.3, scrcpy 5.1, FFmpeg and Pillow. USB debugging and MIUI input control were authorized. No software was installed on the phone.

| Operation | Observed result |
|---|---|
| Discovery | Four camera IDs with facing directions and image and video sizes reported by the camera HAL. Multiple IDs can refer to the same physical lens. |
| Rear camera | The system camera saved a 4000 x 3000 JPEG. A tap on the detected preview changed the focus area. The lens reading stabilized and the label text was legible in a crop. |
| Audio | The system recorder saved a 48 kHz stereo MP3. A 3-second request produced about 3.36 seconds of audio. WAV conversion and a non-silent signal were verified. |
| Video | The system camera recorded 1920 x 1080 H.264 at about 30 fps with 48 kHz stereo AAC. A 5-second request produced about 4.03 seconds of video and 5.03 seconds of audio. |
| Motion | The MIUI browser delivered 295 to 298 motion events in 5 seconds. Orientation, acceleration and angular velocity were available. The measured gravity direction changed when the phone moved. |
| Background session | Start, mark, early stop, automatic completion and report retrieval worked. An 8-second request produced 7.04 seconds of video, 8.04 seconds of audio, 40 accelerometer events and 350 gyroscope events. Watcher released the camera, microphone and port mappings. |
| Browser probe | The browser reported WebM, ImageCapture, DeviceMotion, Accelerometer and Gyroscope support. Watcher removed the temporary reverse mapping. Motion events were verified separately. |
| Browser microphone | The MIUI browser returned `Permission denied` even after the site and app permissions were accepted. Prefer the system recorder on this phone. Combined browser audio and video remain unverified. |

Front camera switching, external cameras, other Android builds and direct scrcpy capture still need physical device tests.

## Sampling and timing

The `sensorservice` backend reads existing events within the capture window and deduplicates them by sensor and timestamp. On the Mi 6X, acceleration arrived at about 5 Hz and gyroscope readings arrived in bursts with gaps. Each sensor retains its own timestamps. The raw CSV contains no interpolated rows.

Watcher converts Android angular velocity to degrees per second to match the browser. The alpha, beta and gamma fields correspond to the z, x and y axes. Alignment between device uptime and the host monotonic clock is approximate. USB latency, camera startup and encoding affect timing.

For denser motion measurements, run browser IMU capture separately and check the actual sample intervals. Use dedicated hardware for vibrations above the usable sampling range.

## Simulated coverage

| Condition | Behavior tested |
|---|---|
| API 23 and 28 | System apps and browser fallback when scrcpy cannot capture the camera or microphone |
| API 30 | scrcpy microphone selection alongside the system camera |
| API 31 and later | scrcpy camera and microphone option selection. Actual capture also depends on the server, encoder and device. |
| Generic system apps | Photo, video stop and confirmation, audio recording and retrieval of new media using accessibility labels without MIUI resources or an activity view tree |
| Camera2 and scoped storage | Facing direction, preview sizes, restricted MediaStore sorting, hidden file paths and export by URI after a direct pull fails |
| Browser and app changes | Missing motion events, optional Generic Sensor APIs, different audio and video codecs and selection after a default browser change |
| Failure handling | Multiple phones, USB disconnects, timeouts, input permission denial, missing sensors or codecs, old media exclusion, focus changes, background markers and cleanup |

Android 5 through 7, 8 through 10, 11 and 12 or later are compatibility targets. Intent handling, control IDs, camera metadata and storage access vary across devices. Keep simulated results separate from physical device observations.
