# Super Download Manager (SDM)

> An open-source alternative to Internet Download Manager (IDM) for macOS and Windows. One Python core, a native SwiftUI client on macOS and a web UI on Windows, no Electron, no bundled browser runtime.

IDM does it on Windows. macOS had no good equivalent. This one runs on both.

[中文文档](./README.zh-CN.md)

![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Windows-blue.svg)
![Python](https://img.shields.io/badge/Python-3.11%2B-blue.svg)
![License](https://img.shields.io/badge/License-MIT-yellow.svg)

## Features

- **Dynamic segmentation.** The segment layout grows while the transfer runs instead of being cut once at the start. The engine opens two connections, and only widens out once real progress arrives. A long-running segment gets split in half and the second half continues on a fresh connection.
- **Graceful fallback.** A server that answers a Range request with `200` instead of `206` makes the engine fall back to a single stream instead of writing a corrupt file.
- **Real streaming.** Bytes land on disk as they arrive. The progress bar moves while data is coming in, and a stalled connection is caught by an idle watchdog instead of a total-time limit.
- **Resume from expired links.** When a server returns 403/410/451 mid-download, the task waits for a new link. The replacement URL is checked against the ETag and Content-Length before the download continues from the bytes already on disk.
- **Session files.** The segment layout is written to `<name>.sdm.session.json`, so a crash or a kill can be resumed against the same layout.
- **Structured errors.** Failures are classified into twelve categories, each with a plain-language explanation of what happened and whether a retry can fix it.
- **Per-task and global speed limits,** plus time-of-day rules that throttle at night and unthrottle during the day.
- **Proxies, checksums and post-completion actions.** Per-task or global HTTP/SOCKS proxies, optional md5/sha1/sha256 verification, and open-file / open-folder / run-script / sleep on completion.
- **Automatic file categorization.** Downloads land in `~/Downloads/Video/`, `~/Downloads/Archives/` and so on. Files without extensions are identified by magic bytes.
- **Browser takeover over Native Messaging.** Chrome, Edge, Firefox and Safari extensions hand downloads to the app and carry the page's Cookie, User-Agent and Referer with them.
- **A task queue.** Only a bounded number of downloads run at once; the rest wait their turn and can be moved to the front or the back.
- **`sdm` CLI.** Human-readable tables by default, `--json` (or a pipe) for machine-readable output.
- **Backend service.** Downloads, settings, history, schedules and clipboard monitoring run in one Python service (`sdmd`) exposed over a loopback HTTP API. Every client is just a UI.
- **Native macOS client.** SwiftUI app for macOS 15 and later with menu bar status, clipboard confirmation window and URL scheme support.
- **Windows client.** Pywebview with a flat, solid-colour interface, system tray and a registered `superdownloadmanager://` URL scheme.
- **Userscript support.** A Tampermonkey / Violentmonkey script captures links, media and attachment responses without installing the unsigned browser extension.

## Requirements

- macOS 15 or later (native SwiftUI client), or Windows 22H2 or later
- Python 3.11 or later when running from source

## Install

Download the archive for your platform from [Releases](https://github.com/Mofan2020/SuperDownloadManager/releases), then extract it.

Releases come in two flavours. The **Latest** tag is the tested one. Anything
marked **Pre-release** is a newer version that is still being put through its
paces — it gets promoted to Latest once testing is done.

macOS:

```sh
ditto -x -k SuperDownloadManager-macOS.zip /Applications
open /Applications/SuperDownloadManager.app
```

Windows: extract the zip and run `SuperDownloadManager.exe`.

The CLI and the background daemon ship inside the app. The first launch puts
`sdm` on your PATH and registers a logon task that keeps the daemon running —
nothing else to run. Open a new terminal window afterwards so it picks up the
updated PATH.

```sh
sdm ping
```

## Run from source

```sh
git clone https://github.com/Mofan2020/SuperDownloadManager.git
cd SuperDownloadManager/pymain
python -m pip install -r requirements.txt
# backend service
SDM_DAEMON=1 python -m sdm.daemon.main

# Windows client
python -m sdm.gui.main
```

macOS SwiftUI client (macOS 15+):

```sh
cd SuperDownloadManager/macos
xcodegen generate
open SDM.xcodeproj   # or: xcodebuild -project SDM.xcodeproj -scheme SDM -configuration Debug build
```

The macOS app looks for `sdmd` in its bundle, then `/usr/local/bin/sdmd` and
`~/.local/bin/sdmd`; set `SDM_BACKEND_CMD` to launch it from another location.

## CLI

The `sdm` command talks to the background daemon. It is installed on your
PATH the first time the app launches:

```sh
sdm ping
```

```
sdm add <url>... [--filename F] [--dir D] [--category C] [--threads N] [--wait]
sdm list [--state downloading,paused]
sdm status
sdm watch
sdm pause <id|all> | resume <id|all> | cancel <id>
sdm remove <id> [--delete-file]
sdm retry <id> | relink <id> <new_url> | clear
sdm open <id> | reveal <id> | show
sdm config speed 512k | config threads 16
sdm settings [get [key] | set <key> <value>]
sdm history [--limit N]
sdm ping | version | doctor
```

Output is a readable table on a terminal. Add `--json` (or redirect/pipeline
the output) for JSON meant for scripts and AI agents. Task IDs may be given as
a unique prefix.

## Browser extensions

See [`docs/extension-install.md`](docs/extension-install.md).

The extensions talk to the app over **Native Messaging**. The app ships a small
`sdmd-native-host` binary and installs the host manifest into your browser
profile on first launch — no setup needed. The fallback channel is a loopback
HTTP server that requires a pairing token.

- **Chrome / Edge** — load the unpacked extension from `Extensions/Chrome/` or `Extensions/Edge/`. Downloads are intercepted and the page's cookies travel with them.
- **Firefox** — load `Extensions/Firefox/manifest.json` as a temporary add-on for full download interception.
- **Safari** — allow the unsigned extension manually. Apple does not permit download interception in Safari, so the extension sniffs links and hands them off instead.
- **Userscript** — install `Extensions/userscript/sdm-capture.user.js` in Tampermonkey or Violentmonkey. The script in Settings → Browser capture is pre-filled with the pairing token; it adds a hover button next to links, captures download links on click and sniffs attachment responses.

## AppleScript (macOS)

The app ships an AppleScript dictionary, so it can be driven from Script Editor
or any script that speaks Apple events:

```applescript
tell application "Super Download Manager"
    set taskId to add download "https://example.com/big.zip"
    pause all downloads
    resume all downloads
    get download list
end tell
```

The commands go through the same task service as the GUI and the CLI — they
never bypass the engine's state machine.

## File categorization

| Category | Path |
| --- | --- |
| Video | `~/Downloads/Video/` |
| Pictures | `~/Downloads/Pictures/` |
| Audio | `~/Downloads/Audio/` |
| Archives | `~/Downloads/Archives/` |
| Documents | `~/Downloads/Documents/` |
| Software | `~/Downloads/Software/` |
| Other | `~/Downloads/` |

## Resume from expired links

If the server returns 403/410/451 mid-download, SDM marks the task as "waiting for new link":

1. An orange banner appears at the top of the GUI.
2. Click "Refresh link" and paste the new URL.
3. SDM validates the ETag and Content-Length, then resumes from the segments already on disk.

CLI path: `sdm relink <task_id> <new_url>`.

## Build (developers)

```sh
cd pymain
python -m pip install -r requirements.txt pyinstaller
python scripts/build.py          # macOS .app (requires xcodegen) or Windows .exe
```

On macOS the script builds the SwiftUI app with XcodeGen + `xcodebuild` and bundles the Python helpers (`sdm`, `sdmd`, native host) inside `Contents/Resources`.

Run tests:

```sh
cd pymain
python -m pytest tests -q
python -m sdm.gui.main --self-test
```

## Repository layout

| Path | What |
|---|---|
| `pymain/` | The application: `sdm/engine` (httpx download engine), `sdm/gui` (pywebview shell), `sdm/ipc`, `sdm/cli` |
| `pymain/tests/` | pytest suite |
| `Extensions/` | Chrome / Edge / Firefox / Safari browser extensions |
| `docs/` | API contract, UI spec, release process, decision log |

## Repository conventions

- Auto-commit + auto-push. A tag triggers the release workflow.
- `docs/notes.md` records what was deliberately not changed, and why.
- Public docs stay short and direct. Technical depth lives in `docs/release.md` and `docs/notes.md`.

## License

MIT. See [LICENSE](./LICENSE).
