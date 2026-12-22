#!/usr/bin/env bash
set -euo pipefail
RULES="/etc/udev/rules.d/70-android-watcher.rules"
# ID_USB_INTERFACES is populated by the standard 50-udev-default.rules.
# ff/42/01 is the Android Debug Bridge interface.
printf '%s\n' 'SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ENV{ID_USB_INTERFACES}=="*:ff4201:*", TAG+="uaccess"' |
  sudo tee "$RULES" >/dev/null
sudo udevadm control --reload-rules
printf 'Installed %s. Reconnect the phone, then run adb devices -l.\n' "$RULES"
