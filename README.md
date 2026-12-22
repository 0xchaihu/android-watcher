# Android Watcher

Give a coding agent a view of your hardware. Android Watcher uses a USB-connected Android phone as a camera, microphone and motion sensor. It can check what appeared on a board's display, when a startup tone played or how a motor vibrated.

Use it as an [Agent Skill](https://agentskills.io/) with **Claude Code, Codex, Gemini CLI or GitHub Copilot CLI**, or run the same commands from a terminal on Windows, macOS or Linux. Watcher processes captures locally. The phone needs no root access or additional app.

[Skill instructions](android-watcher/SKILL.md) · [Compatibility and test results](android-watcher/references/compatibility.md) · [Troubleshooting](android-watcher/references/troubleshooting.md) · [Apache 2.0 license](LICENSE)

> Record the board's display and microphone while I restart it. Mark the restart, find the first visible change and check whether the startup tone played. Show me the frame and timing evidence.

## Requirements

Run the agent on a computer that can access the phone through ADB. The agent needs permission to run local commands and read the resulting files. A remote session needs access to the same ADB server and capture directory.

- Install Python 3.10 or later and [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools). Put `adb` on PATH or set `ADB` to its full executable path. Watcher also checks `ANDROID_HOME`, `ANDROID_SDK_ROOT` and the default Android Studio SDK directory.
- For media analysis, install FFmpeg with ffprobe and the Python package Pillow. [scrcpy](https://github.com/Genymobile/scrcpy) is optional.
- On Windows, use `python` and install the phone's [OEM USB driver](https://developer.android.com/studio/run/oem-usb) if needed. On macOS and Linux, use `python3`. Unlock the Mac to allow USB accessories when prompted. On Linux, check USB device permissions if ADB reports `no permissions`.

## Install the skill

Clone this repository or use **Code → Download ZIP** on GitHub and extract the archive.

```sh
git clone https://github.com/0xchaihu/android-watcher.git
cd android-watcher
```

Copy the entire [`android-watcher/`](android-watcher/) directory **inside the checkout** into one of the parent directories below. Choose a personal directory for all projects or a project directory for one workspace. Project paths are relative to the project you want to debug. On Windows, `~` means your user profile.

| Agent | Personal directory | Project directory | How to start |
|---|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/skills) | `~/.claude/skills/` | `.claude/skills/` | `/android-watcher Check the connected phone.` |
| [Codex](https://developers.openai.com/codex/skills/) | `~/.codex/skills/` | `.agents/skills/` | `$android-watcher Check the connected phone.` |
| [Gemini CLI](https://geminicli.com/docs/cli/skills/) | `~/.gemini/skills/` | `.gemini/skills/` | Ask Gemini to use Android Watcher. |
| [GitHub Copilot CLI](https://docs.github.com/en/copilot/concepts/agents/about-agent-skills) | `~/.copilot/skills/` | `.github/skills/` | Ask Copilot to use Android Watcher. |

For example, Claude Code should find `~/.claude/skills/android-watcher/SKILL.md` with `scripts/`, `assets/` and `references/` beside it. Start a new session to pick up the skill.

If you use **Codex, Gemini CLI and GitHub Copilot CLI** in the same project, they can share one copy at `.agents/skills/android-watcher/`. The optional `agents/openai.yaml` file provides Codex interface metadata. All agents use the same instructions and Python tools.

You can also ask **Codex** to install the skill directly from GitHub.

> Use $skill-installer to install the skill at path `android-watcher` from `0xchaihu/android-watcher`.

For **other agents** that support Agent Skills, use the agent's documented skills directory. For an agent with shell access only, point it to [SKILL.md](android-watcher/SKILL.md) and tell it to run the bundled Python entry point from your project using its absolute path. To check that entry point without a phone, run `python3 android-watcher/scripts/watcher.py --help` from the checkout, or `python android-watcher/scripts/watcher.py --help` on Windows.

## Install the skill and CLI together

As an alternative to copying the skill, run the installer from the repository root. It adds the `watcher` command used in the examples below and includes supplementary labels for phones with Chinese system controls. These examples install for **Claude Code**. Change the skills directory to another personal directory from the table to use a different agent.

**Windows (PowerShell)**

```powershell
$env:WATCHER_SKILLS_DIR = "$HOME\.claude\skills"
python install.py
$env:Path = "$HOME\.local\bin;$env:Path"
watcher --help
```

The Windows installer copies the skill and creates a `watcher.cmd` launcher for Python on PATH. No administrator rights or Developer Mode are required. Add `%USERPROFILE%\.local\bin` to your user PATH for future sessions. When upgrading, move the previous skill copy aside and rerun the installer to refresh it.

**macOS and Linux**

```sh
WATCHER_SKILLS_DIR="$HOME/.claude/skills" ./install.sh
export PATH="$HOME/.local/bin:$PATH"
watcher --help
```

The Unix installer links the skill and `~/.local/bin/watcher` to this checkout. Add `~/.local/bin` to PATH in your shell profile for future sessions.

Keep the checkout in place for the CLI. Without `WATCHER_SKILLS_DIR`, the installer uses `$CODEX_HOME/skills` or `~/.codex/skills`. Set `WATCHER_BIN_DIR` to change the launcher directory. The installer preserves unrelated files. To try the CLI without installing, run `python watcher --help` on Windows or `python3 watcher --help` on macOS and Linux.

## Connect a phone

Enable USB debugging, connect a data cable, unlock the phone and accept the debugging prompt for your trusted computer. Use `--serial SERIAL` when multiple phones are connected.

```bash
watcher devices
watcher doctor --refresh
watcher photo --facing back
```

Check `recommended_backends` and `limitations` in the doctor output. To check browser interfaces and codecs without recording, run `watcher doctor --refresh --probe-browser`. This opens a local page on the phone. Actual access depends on app permissions and the device.

Watcher selects a backend per operation. Direct scrcpy capture requires Android 12 or later for the camera and Android 11 or later for the microphone. Other paths use existing system apps, browser APIs or Android sensor buffers. The Xiaomi Mi 6X running Android 9 has been tested on hardware. See the [test results](android-watcher/references/compatibility.md) for measured rates, timing limits and simulated coverage.

## Capture a debugging session

```bash
watcher start --video --audio --imu --duration 60
watcher mark "Board powered on"
watcher stop
```

Wait for `start` to report readiness, then mark the event as it happens. Use the same working directory or `--output DIR` for all three commands. The session saves automatically at the time limit. You can also stop it early.

| Task | Command |
|---|---|
| Record the microphone | `watcher audio --duration 5` |
| Record video | `watcher video --duration 10` |
| Sample motion | `watcher imu --duration 5` |
| Compare a display region | `watcher inspect after.jpg --compare before.jpg --crop 100 100 640 480` |

Commands return JSON. Open the reported `run_dir` to find the media, `report.json`, event timestamps and available plots or frame previews. Compare actual track lengths and sample gaps before drawing timing conclusions.

**Keep captures private.** The default output is `capture/` in the current project. Reports can include device identifiers, local paths and event text. This repository ignores the default output folder. In other projects, exclude the output directory from Git or set `WATCHER_CAPTURE_DIR` to a private location. Originals saved by phone apps stay on the phone. If you ask an agent to inspect a file, its own data handling settings apply.

## Repository layout

| Path | Purpose |
|---|---|
| [android-watcher/](android-watcher/) | Standalone skill and runtime |
| [locales/](locales/) | Optional device input labels loaded by the CLI |
| [watcher](watcher), [install.py](install.py) and [install.sh](install.sh) | Portable Python launcher, installer and Unix shell entry point |
| [tests/](tests/) | Simulated phones, browser checks and installation tests |

The CLI accepts `ADB` and `SCRCPY` executable overrides. To add localized device input labels to a standalone installation, set `WATCHER_DEVICE_LABELS` to the absolute path of a trusted table such as [locales/zh-CN.json](locales/zh-CN.json).

## Development

Run the tests without a phone. Install Node.js to include the browser tests. On Windows, use `python` in place of `python3`.

```bash
python3 -m unittest discover -s tests -v
```
