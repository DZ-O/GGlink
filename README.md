# GGlink

[简体中文](README.zh-CN.md)

## Download GGlink

- **[Download for Mac (.dmg)](https://github.com/DZ-O/GGlink/releases/latest/download/GGlink-macOS-arm64.dmg)** · Apple silicon, macOS 13 or later
- **[Download for Windows (.exe)](https://github.com/DZ-O/GGlink/releases/latest/download/GGlink-Windows-x64-Setup.exe)** · x64, Windows 10 version 1809 or later

[All releases and installation notes](https://github.com/DZ-O/GGlink/releases)

GGlink shares a keyboard, mouse, and clipboard between a Mac and a Windows PC on the same local network. Move the pointer across the shared screen edge to switch computers. The keyboard follows the pointer, and either computer can take back control with its own keyboard or mouse.

## Run from source

Use Python 3.10 or later with `pip` on both computers. Get a copy of this repository on each computer and run the commands from its root directory.

**macOS**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m gglink
```

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m gglink
```

GGlink opens a native desktop window. The labels in parentheses below are the labels shown in the app.

## Pair and arrange your screens

1. Start GGlink in the signed-in desktop session on both computers. On macOS, open **Devices (设备)** and follow the prompts for Accessibility and Input Monitoring. Reopen GGlink if prompted, and allow Local Network access if macOS asks. On Windows, allow access on private networks if Windows Firewall prompts you.
2. In **Devices (设备)** on either computer, select the other computer from the nearby list or enter the IP address displayed on its GGlink window. Compare the pairing codes and confirm on both computers when they match.
3. In **Screen Layout (屏幕排列)**, choose one display per computer for sharing. Drag the other display to the left, right, top, or bottom of yours. Move your pointer through the highlighted shared edge to switch.

GGlink reconnects to the paired computer automatically. It uses TCP `48361` for pairing and encrypted connections and UDP `48362` for local discovery. Each computer saves the other's certificate fingerprint after pairing. Use **Unpair (解除配对)** on both sides before pairing with a different computer.

## Clipboard and file transfer

- Copy text, links, or images on one computer and paste them on the other. Common editing shortcuts use the modifier from the keyboard you are typing on, `⌘` on a Mac or `Ctrl` on Windows.
- To send files or folders, copy them in Finder or File Explorer, then use the paste shortcut in the destination folder. GGlink starts the transfer when you paste and shows progress in the desktop window. You can select multiple items at once. Folder transfer requires GGlink 0.3.0 or later on both computers and preserves nested and empty folders. If you switch away from the destination window during a transfer, return to it and press paste again.
- **Clipboard History (剪贴板历史)** is off by default. Enable it in **Settings (设置)** to keep up to 20 recently shared text, link, and image entries on that computer, with a total data limit of 64 MiB. Select an entry from Settings, the macOS menu bar, or the Windows system tray to restore it to the local clipboard. Turning off recording keeps existing entries available. **Clear History (清空历史)** removes them from GGlink's local history.

### Experimental cross-screen drag and drop

Run a desktop build with drag-and-drop support on both computers. Open the destination folder in Finder or File Explorer. Drag files or folders across the shared edge and release them inside that window. GGlink copies the items and gives incoming items new names when names already exist in the destination. You can follow the progress or cancel the transfer from the GGlink window. macOS may ask for permission to automate Finder. If it does, grant access and retry the drag.

Automated tests cover the transfer logic. End-to-end drag and drop between native Mac and Windows desktops still awaits hands-on verification.

## Keep GGlink running

In **Settings (设置)**, choose whether closing the window minimizes it or hides it in the macOS menu bar or Windows system tray. Sharing continues when the window closes. Use **Quit GGlink (退出 GGlink)** to end sharing and exit. You can also enable **Launch at Login (登录时启动)**. On macOS this option requires the packaged `GGlink.app` and macOS 13 or later.

## Software updates

Starting with GGlink 0.3.2, the installed app checks GitHub shortly after launch and once a day while running. In **Settings (设置) → Software Update (软件更新)**, use **Automatically Check for Updates (自动检查更新)** to change that preference or **Check for Updates (检查更新)** to check now. When a new version appears, select **Download and Install (下载并安装)** to confirm the update. GGlink verifies the installer's SHA-256 checksum before installation. Updates require access to GitHub.

## Build the desktop app

The download section above links to the GitHub release installers. To build a local app, run these commands from the repository root on the target operating system. Use the Python interpreter from the virtual environment created above.

```sh
python -m pip install -r requirements-build.txt
python packaging/build_desktop.py --output dist/native
```

- On **macOS**, open `dist/native/GGlink.app`, or move it to Applications first. If the current build needs input permissions after you replace an ad hoc-signed app, remove the old entries in System Settings and grant Accessibility and Input Monitoring to the current app.
- On **Windows**, launch `dist/native/GGlink/GGlink.exe`. Keep the entire `GGlink` folder together if you move it.

## Run the tests

From the repository root, run the suite after installing `requirements.txt`. The networking tests require permission to listen on a loopback address.

```sh
python -m unittest discover -s tests -v
```

The suite uses local TLS connections to exercise pairing, reconnection, clipboard sync, and file transfer. Use the signed-in desktop sessions on both computers to check keyboard and mouse handoff, lock-screen behavior, and file pasting in Finder and File Explorer.

## License

[MIT](LICENSE)
