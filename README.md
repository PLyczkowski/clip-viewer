# Clip Viewer

A small Windows-first clip browser. Open an existing folder; click a clip for muted,
looping playback next to the file list. No imports, uploads, account, or dependencies
beyond Python 3.10+ and a browser. Microsoft Edge opens in its standalone app window
when installed. Playback uses the browser's codecs (H.264 MP4 recommended).

    py viewer.py
    py viewer.py "C:\path\to\clips"

When launched without a folder argument, Clip Viewer reopens the last folder you
chose (falling back to `--default` if provided). The current folder path is shown in
the header; click **Browse…** (`Ctrl+O`) to pick another folder with the Windows
folder browser, or edit/paste a path directly and press Enter.

| Action | Shortcut |
| --- | --- |
| Previous / next without moving | Up / Down |
| Play / pause | Space |
| Bin current clip and advance | Delete |
| Undo last move in this session | Ctrl+Z |
| Browse for a folder | Ctrl+O |
| Find by filename | / |

Bin & next **moves** the original into a `Rejected` subfolder on the same drive.
Nothing is permanently deleted by the app. Open **Rejected** to preview or restore
clips even after closing the app. Existing files are not overwritten. Use **Refresh**
to pick up files changed outside the app. Loop, mute, playback speed, fullscreen,
search, and sorting are in the UI.

Only the currently chosen folder's top-level video files (and its Rejected folder)
are exposed to the browser. The app binds to loopback with a random per-run access
token; no external services are called by the app. Don't share the local app URL.
Closing the last window stops its idle server after three minutes.

Run the tests: `py -B -m unittest -v test_viewer`. Tests use temporary fixture
files and do not touch your own clips or saved settings.

## Building on Windows

Build a standalone `ClipViewer.exe` bundle (with the embedded app icon) using PyInstaller:

    py -m venv .venv
    .venv\Scripts\pip install pyinstaller
    .venv\Scripts\python build.py

The executable is created at `dist\ClipViewer\ClipViewer.exe`.

## License

MIT — see [LICENSE](LICENSE).
