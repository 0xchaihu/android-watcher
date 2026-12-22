# Troubleshoot ADB and capture without installing phone software

Use the same ADB executable and host account throughout diagnosis. In PowerShell, locate the executable with `Get-Command adb`. In a macOS or Linux shell, use `command -v adb`. Then check the transport state.

```bash
adb version
adb devices -l
watcher doctor --refresh
```

If the shell runner or `bwrap` fails before any command executes, restore the runner or use an available authorized environment. USB connectivity is still unknown at this point. If ADB is missing, install Android SDK Platform-Tools for the host. Add the directory to `PATH` or set `ADB` to the executable path. Watcher also looks in `ANDROID_HOME`, `ANDROID_SDK_ROOT` and the platform's default Android Studio SDK directory.

## Identify the failing layer

| ADB state | Next step |
|---|---|
| No device listed | Check whether the operating system sees the phone and its ADB interface. Unlock the phone, reconnect with a data cable, try another port, select File transfer in the USB notification and enable USB debugging in Developer options. |
| `no permissions` | Check host access to the USB device using the operating system instructions below. |
| `unauthorized` | Unlock the phone, verify the computer's RSA fingerprint and accept the USB debugging prompt. Select Always allow only for a trusted host. If the prompt is missing, reconnect or toggle USB debugging. Preserve existing ADB keys and authorizations. |
| `offline` | Run `adb -s SERIAL reconnect`, wait briefly and run `adb devices -l` again. This restored the Mi 6X connection without interrupting other ADB sessions. |
| `device` | The transport is authorized. Check the lock screen, foreground app, permissions and actual output. Use `--serial SERIAL` when several phones are online. |

## Check Windows USB access

Use native Windows Python and `adb.exe` in the same environment. Run `where.exe adb` to identify multiple installations. If using the default Android Studio SDK, try the following in PowerShell.

```powershell
& "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe" devices -l
Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -like 'USB*' } | Format-Table Status,Class,FriendlyName
```

Check Device Manager for an Android ADB Interface or a device with a warning icon. A working file transfer interface alone does not confirm ADB driver support. Use the device manufacturer's USB driver or the Google USB driver for supported devices. Reconnect and verify authorization. If WSL cannot see a phone that Windows sees, use the Windows CLI directly or verify USB forwarding.

## Check macOS USB access

Run `system_profiler SPUSBDataType` or open System Information and select USB. Unlock the Mac and allow the accessory if prompted. If the phone is missing, try a direct data cable and another port. If USB detects it, check debugging authorization and the ADB installation. The default Android Studio executable is `$HOME/Library/Android/sdk/platform-tools/adb`. macOS normally requires no extra Android USB driver.

## Check Linux USB access

```bash
lsusb
lsusb -t
journalctl -k -b --since '15 minutes ago' --no-pager | grep -Ei 'usb|xhci|typec|mtp|android|xiaomi'
udevadm info --query=property --name=/dev/bus/usb/BBB/DDD | grep ID_USB_INTERFACES
getfacl /dev/bus/usb/BBB/DDD
```

Replace `BBB` and `DDD` with the bus and device numbers from `lsusb`. These can change after reconnection. The Mi 6X appeared as `2717:ff48` with `:ff4201:` in its interface list. An integrated XiaoMi USB Webcam can be mistaken for the phone. MTP, charging, modem mode and a Qualcomm `05c6` identifier alone cannot establish ADB readiness. For repeated disconnects, try another cable or a direct USB port.

When Watcher cannot select a device, `watcher doctor` includes USB details, ADB interface node permissions, recent kernel messages and suggestions. Prefer existing vendor rules. If access is missing and host changes are authorized, run `scripts/install_udev_rules.sh` from the skill directory. It uses sudo to add a udev rule for devices with an ADB interface and grants access to the local desktop user. Reconnect and check again. On a headless host, follow the local group access policy.

## Diagnose a connected phone

1. Inspect `mCurrentFocus`, `mDreamingLockscreen` and `isStatusBarKeyguard` in `adb -s SERIAL shell dumpsys window`. Keep the phone unlocked, the display on and the capture app in front. Ask the user to handle any first-use permission prompt or default app selection.
2. On MIUI, if `INJECT_EVENTS` appears or the shutter, stop or confirmation control ignores input, run `adb -s SERIAL shell getprop persist.security.adbinput`. A value of `1` indicated enabled input on the tested device. An empty value is inconclusive on other phones. If necessary, ask the user to open Developer options, enable **USB debugging (Security settings)** and confirm. USB installation can remain disabled. Enable this additional input permission only on a trusted host and turn it off after capture if desired.
3. Check **Active Camera Clients** in `adb -s SERIAL shell dumpsys media.camera`. If the camera cannot connect, close the app holding it and reopen the camera. Check for ongoing recordings or unsaved media before restarting an app. Avoid automatically force-stopping apps, accepting permissions or changing security settings.
4. Use `STILL_IMAGE_CAMERA` for photos and `VIDEO_CAPTURE` with `durationLimit` for video. On MIUI, `VIDEO_CAMERA` opened photo mode. Watcher reads controls from `dumpsys activity PACKAGE` and can also use `adb -s SERIAL exec-out uiautomator dump /dev/tty` for accessibility labels. A regular shell may return only a status message. MIUI briefly hides controls during recording transitions. Wait for them to stabilize. Check `result.parameters.controls` for the method used. Avoid tapping when a target is ambiguous, disabled or outside the foreground app. After an interruption, disconnection or screen lock, check the phone for an active recording and stop and save it manually if needed.
5. Verify that the media is new. If MediaStore rejects `LIMIT`, Watcher sorts by ID and reads the highest ID. For hidden paths or failed pulls, Watcher can read the same new item through its content URI and verify its size. If access is still denied, try the browser or a supported scrcpy version. Some recorders delay indexing, so check new files against the initial directory snapshot. Preserve spaces and non-ASCII characters in filenames. Investigate multiple candidates, empty files or missing streams. Never substitute older media, screenshots or screen recordings for a camera capture.
6. If the image is blurry, check the lens for obstructions, center the target and adjust the lighting and distance. Inspect `result.parameters.autofocus` and a crop. The value `tap_preview_center` records a focus request. The flag `lens_stable` means successive lens readings matched. If `lock_confirmed` is false, the system did not explicitly report a lock. Move off-center text into the focus area if needed.

## Browser and combined capture

- Run `watcher doctor --refresh --probe-browser` on a new device. Use `backend_order` to inspect candidates for each operation. Browser probes report visible APIs and candidate codecs. Verify permissions and stream delivery with a short capture.
- Inspect mappings with `adb -s SERIAL reverse --list`. The browser connects to a temporary service on `127.0.0.1`. Resolve port conflicts and remove only mappings known to belong to the current capture.
- Keep the page in front and tap **Start** if needed. Allow access to the requested camera, microphone or motion sensors. Both site and app permissions matter. On the tested MIUI browser, microphone access still failed after both prompts were accepted. Use `watcher audio --backend native --duration 5` in that case. Android 9 lacks direct scrcpy camera and microphone support.
- For missing IMU samples, check that the page is visible, motion access is allowed and acceleration changes when the phone moves. Try `watcher imu --backend sensorservice --duration 5`. If a combined capture lacks IMU data, preserve usable media and run browser IMU separately. Report the different time windows.
- Run `watcher stop` to wait for saving and analysis. After a failure, inspect `.worker.log`, `.outcome.json` and `report.json` in the run directory. Verify that **Active Camera Clients** is empty, `adb -s SERIAL shell dumpsys audio` shows `rec stop` for the same recording session and the reverse mapping is gone. If USB disconnects, check ongoing recordings on the phone first.
