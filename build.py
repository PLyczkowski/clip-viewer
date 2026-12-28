"""Build the standalone Windows ClipViewer.exe bundle with PyInstaller."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"


def main():
    sep = ";" if os.name == "nt" else ":"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name", "ClipViewer",
        "--icon", str(ASSETS / "icon.ico"),
        "--hidden-import", "tkinter",
        "--hidden-import", "tkinter.filedialog",
        "--add-data", f"{ROOT / 'index.html'}{sep}.",
        "--add-data", f"{ROOT / 'ui.css'}{sep}.",
        "--add-data", f"{ROOT / 'ui.js'}{sep}.",
        "--add-data", f"{ASSETS / 'icon.png'}{sep}assets",
        "--add-data", f"{ASSETS / 'icon.ico'}{sep}assets",
        str(ROOT / "viewer.py"),
    ]
    subprocess.run(cmd, cwd=ROOT, check=True)
    exe = ROOT / "dist" / "ClipViewer" / ("ClipViewer.exe" if os.name == "nt" else "ClipViewer")
    if not exe.is_file():
        raise RuntimeError(f"Expected build output not found: {exe}")
    print(f"Built: {exe}")


if __name__ == "__main__":
    main()
