"""Clip Viewer: a local-only, standard library Windows app."""
import argparse
import ctypes
import hmac
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlsplit

FORMATS = {".mp4", ".m4v", ".webm", ".mov", ".ogv"}
APP = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
APP_NAME = "Clip Viewer"
LOG = logging.getLogger("clip_viewer")


def plain(path):
    return not path.is_symlink() and not getattr(path, "is_junction", lambda: False)()


def default_config_path():
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "ClipViewer" / "config.json"
    return Path.home() / ".config" / "clip-viewer" / "config.json"


def load_last_folder(config_path):
    if not config_path:
        return None
    path = Path(config_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        LOG.warning("Could not read saved settings from %s: %s", path, exc)
        return None
    raw = data.get("last_folder") if isinstance(data, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        folder = Path(raw).resolve(strict=True)
    except OSError as exc:
        LOG.warning("Remembered folder %r is no longer available: %s", raw, exc)
        return None
    if not folder.is_dir():
        LOG.warning("Remembered path %r is not a folder.", raw)
        return None
    return folder


def save_last_folder(config_path, folder):
    if not config_path or folder is None:
        return
    path = Path(config_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"last_folder": str(folder)}, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        LOG.warning("Could not save last folder to %s: %s", path, exc)


def resolve_initial_folder(explicit=None, default_folder=None, config_path=None):
    if explicit is not None:
        folder = Path(explicit).expanduser().resolve(strict=True)
        if not folder.is_dir():
            raise ValueError("Choose a folder containing clips.")
        save_last_folder(config_path, folder)
        return folder
    remembered = load_last_folder(config_path)
    if remembered is not None:
        return remembered
    if default_folder is not None:
        try:
            folder = Path(default_folder).expanduser().resolve(strict=True)
        except OSError as exc:
            LOG.warning("Default folder %r is unavailable: %s", str(default_folder), exc)
            return None
        if folder.is_dir():
            save_last_folder(config_path, folder)
            return folder
    return None


def byte_range(value, size):
    if not value:
        return 0, size - 1
    match = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", value)
    if not match or size == 0:
        raise ValueError("Invalid byte range")
    left, right = match.groups()
    if not left:
        tail = int(right)
        if tail < 1:
            raise ValueError("Invalid suffix")
        return max(size - tail, 0), size - 1
    start, end = int(left), min(int(right), size - 1) if right else size - 1
    if start > end:
        raise ValueError("Range outside file")
    return start, end


class Library:
    def __init__(self, path=None, config_path=None):
        self.config_path = Path(config_path) if config_path else None
        self.root = None
        self.bin = None
        self.history = []
        self.lock = threading.Lock()
        if path is not None:
            self.set_root(path, persist=False)

    def _resolve_folder(self, path):
        if isinstance(path, Path):
            raw = str(path)
        elif isinstance(path, str):
            raw = path.strip()
            if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
                raw = raw[1:-1].strip()
        else:
            raise ValueError("Choose an existing folder.")
        if not raw:
            raise ValueError("Choose an existing folder.")
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute() and self.root is not None:
            candidate = self.root / candidate
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise ValueError("Folder does not exist.") from exc
        if not resolved.is_dir():
            raise ValueError("Choose a folder containing clips.")
        return resolved

    def set_root(self, path, persist=True):
        with self.lock:
            resolved = self._resolve_folder(path)
            if resolved != self.root:
                self.root = resolved
                self.bin = self.root / "Rejected"
                self.history.clear()
            if persist:
                save_last_folder(self.config_path, self.root)
            return {"folder": self.root.name or str(self.root), "folderPath": str(self.root)}

    def directory(self, rejected=False):
        if self.root is None:
            raise ValueError("Choose a folder first.")
        if not rejected:
            return self.root
        if not plain(self.bin) or (self.bin.exists() and not self.bin.is_dir()):
            raise ValueError("Rejected must be a regular folder inside the clip folder.")
        return self.bin

    def clip(self, name, rejected=False):
        if (not isinstance(name, str) or not name or Path(name).name != name
                or any(c in name for c in "/\\:\0") or Path(name).suffix.lower() not in FORMATS):
            raise ValueError("Invalid clip name.")
        p = self.directory(rejected) / name
        if not plain(p) or not p.is_file():
            raise FileNotFoundError("Clip no longer exists in this folder.")
        return p

    def items(self, rejected=False):
        if self.root is None:
            return []
        d = self.directory(rejected)
        data = []
        if d.is_dir():
            for p in d.iterdir():
                if p.suffix.lower() not in FORMATS or not plain(p) or not p.is_file():
                    continue
                try:
                    stat = p.stat()
                    data.append({"name": p.name, "size": stat.st_size, "time": stat.st_mtime})
                except FileNotFoundError:
                    pass
        return sorted(data, key=lambda x: (x["name"].casefold(), x["name"]))

    def state(self, rejected=False):
        with self.lock:
            if self.root is None:
                return {
                    "clips": [],
                    "rejected": 0,
                    "folder": "",
                    "folderPath": "",
                    "hasFolder": False,
                    "canUndo": False,
                }
            return {
                "clips": self.items(rejected),
                "rejected": len(self.items(True)),
                "folder": self.root.name or str(self.root),
                "folderPath": str(self.root),
                "hasFolder": True,
                "canUndo": bool(self.history),
            }

    def move(self, name, restore=False):
        with self.lock:
            src = self.clip(name, rejected=restore)
            dest_dir = self.directory(not restore)
            dest_dir.mkdir(exist_ok=True)
            dest = dest_dir / name
            counter = 2
            while dest.exists() or dest.is_symlink():
                dest = dest_dir / f"{src.stem} ({counter}){src.suffix}"
                counter += 1
            self.rename(src, dest)
            self.history.append((src, dest))
            return dest.name

    @staticmethod
    def rename(src, dest):
        # Windows rename refuses to overwrite an existing destination.
        # Hard linking first provides the same guarantee on other platforms.
        for attempt in range(8):
            try:
                if os.name == "nt":
                    src.rename(dest)
                else:
                    os.link(src, dest)
                    try:
                        src.unlink()
                    except OSError:
                        dest.unlink()
                        raise
                return
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(.075)

    def undo(self):
        with self.lock:
            if not self.history:
                raise ValueError("Nothing to undo in this session.")
            src, dest = self.history[-1]
            self.directory(src.parent == self.bin)
            self.clip(dest.name, rejected=dest.parent == self.bin)
            if src.exists() or src.is_symlink():
                raise ValueError("Undo would overwrite an existing file. Nothing was changed.")
            self.rename(dest, src)
            self.history.pop()
            return {"name": src.name, "rejected": src.parent == self.bin}


def run_folder_picker(initial_dir=None):
    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except (AttributeError, OSError):
                pass
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    root.update()
    options = {"parent": root, "title": f"{APP_NAME} — Choose folder", "mustexist": True}
    if initial_dir:
        candidate = Path(initial_dir)
        if candidate.is_dir():
            options["initialdir"] = str(candidate)
    selected = filedialog.askdirectory(**options)
    root.destroy()
    return selected or None


def pick_folder(initial_dir=None):
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--pick-folder"]
    else:
        cmd = [sys.executable, "-B", str(Path(__file__).resolve()), "--pick-folder"]
    if initial_dir and Path(initial_dir).is_dir():
        cmd.append(str(initial_dir))
    kwargs = {"capture_output": True, "text": True}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(cmd, **kwargs)
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip()
        raise RuntimeError(detail or "Could not open the folder browser.")
    payload = json.loads(proc.stdout.strip() or "{}")
    return payload.get("path") or None


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, library, picker=pick_folder):
        self.library = library
        self.picker = picker
        self.browse_lock = threading.Lock()
        self.token = secrets.token_urlsafe(24)
        self.last_seen = time.monotonic()
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.url = f"http://{self.host}/{self.token}/"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, content_type, data=b"", headers=None, length=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data) if length is None else length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "media-src 'self'; connect-src 'self'; img-src 'self'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD" and data:
            self.wfile.write(data)

    def json(self, data, status=200):
        self.reply(status, "application/json; charset=utf-8", json.dumps(data).encode())

    def route(self):
        parsed = urlsplit(self.path)
        parts = parsed.path.split("/", 2)
        if (self.headers.get("Host") != self.server.host or len(parts) != 3
                or not hmac.compare_digest(parts[1].encode(), self.server.token.encode())):
            self.json({"error": "Not found."}, 404)
            return
        self.server.last_seen = time.monotonic()
        return parts[2], parsed.query == "bin=1"

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            route = self.route()
            if route is None:
                return
            target, rejected = route
            lib = self.server.library
            static = {
                "": ("index.html", "text/html; charset=utf-8"),
                "ui.js": ("ui.js", "text/javascript; charset=utf-8"),
                "ui.css": ("ui.css", "text/css; charset=utf-8"),
                "icon.png": ("assets/icon.png", "image/png"),
                "favicon.ico": ("assets/icon.ico", "image/x-icon"),
            }
            if target in static:
                name, mime = static[target]
                self.reply(200, mime, (APP / name).read_bytes())
            elif target == "api/state":
                self.json(lib.state(rejected))
            elif target == "api/ping":
                self.reply(204, "text/plain")
            elif target.startswith("media/"):
                self.stream(lib.clip(unquote(target[6:]), rejected))
            else:
                self.json({"error": "Not found."}, 404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except (OSError, ValueError):
            self.json({"error": "Clip or folder is no longer available."}, 404)

    def stream(self, path):
        with path.open("rb") as f:
            size = os.fstat(f.fileno()).st_size
            header = self.headers.get("Range")
            try:
                start, end = byte_range(header, size)
            except ValueError:
                self.reply(416, "text/plain", headers={"Content-Range": f"bytes */{size}"})
                return
            length = end - start + 1
            headers = {"Accept-Ranges": "bytes"}
            if header:
                headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            self.reply(206 if header else 200, mimetypes.guess_type(path.name)[0] or
                       "application/octet-stream", headers=headers, length=length)
            if self.command == "HEAD":
                return
            f.seek(start)
            while length:
                chunk = f.read(min(length, 128 * 1024))
                if not chunk:
                    break
                self.wfile.write(chunk)
                length -= len(chunk)

    def do_POST(self):
        route = self.route()
        if route is None:
            return
        target, _ = route
        if (self.headers.get("Origin") != f"http://{self.server.host}"
                or self.headers.get("X-Viewer") != "1"
                or self.headers.get("Content-Type") != "application/json"):
            self.json({"error": "Requests must come from Clip Viewer."}, 403)
            return
        if target not in ("api/reject", "api/restore", "api/undo", "api/folder", "api/browse"):
            self.json({"error": "Not found."}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 4096:
                raise ValueError("Invalid request size.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Invalid request.")
            lib = self.server.library
            if target == "api/undo":
                result = lib.undo()
            elif target == "api/folder":
                result = lib.set_root(data.get("path"))
            elif target == "api/browse":
                result = self.browse_folder()
            else:
                result = {"name": lib.move(data.get("name"), restore=target == "api/restore")}
        except (ValueError, FileNotFoundError) as exc:
            self.json({"error": str(exc)}, 409)
        except RuntimeError as exc:
            LOG.warning("Folder browser failed: %s", exc)
            self.json({"error": str(exc)}, 500)
        except OSError:
            self.json({"error": "Could not move the clip. Close other players using it and retry."}, 409)
        else:
            self.json(result)

    def browse_folder(self):
        if not self.server.browse_lock.acquire(blocking=False):
            raise ValueError("Folder browser is already open.")
        try:
            selected = self.server.picker(self.server.library.root)
            self.server.last_seen = time.monotonic()
            if not selected:
                return {"cancelled": True}
            info = self.server.library.set_root(selected)
            return {"cancelled": False, **info}
        finally:
            self.server.browse_lock.release()


def launch(url):
    if os.name == "nt":
        for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            if not os.environ.get(key):
                continue
            edge = Path(os.environ[key]) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if edge.is_file():
                subprocess.Popen([str(edge), "--app=" + url, "--window-size=1280,850"])
                return
    if not webbrowser.open(url):
        raise RuntimeError("Could not start the browser.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", nargs="?", type=Path, default=None,
                        help="Folder of clips to open (defaults to last opened folder).")
    parser.add_argument("--default", dest="default_folder", type=Path, default=None,
                        help="Fallback folder used when no last folder is saved.")
    parser.add_argument("--config", type=Path, default=None,
                        help="Path to settings file for remembering the last folder.")
    parser.add_argument("--no-browser", action="store_true",
                        help="Print address for testing instead.")
    parser.add_argument("--pick-folder", nargs="?", const="", default=None,
                        help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.pick_folder is not None:
        selected = run_folder_picker(args.pick_folder or None)
        print(json.dumps({"path": selected}), flush=True)
        return

    config_path = args.config or default_config_path()
    initial = resolve_initial_folder(args.folder, args.default_folder, config_path)
    with Server(Library(initial, config_path=config_path)) as server:
        server.timeout = .5
        if args.no_browser:
            print(server.url, flush=True)
        else:
            launch(server.url)
        while time.monotonic() - server.last_seen < 180:
            server.handle_request()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        if os.name == "nt" and (getattr(sys, "frozen", False) or os.path.basename(sys.executable).lower() == "pythonw.exe"):
            ctypes.windll.user32.MessageBoxW(None, str(exc), APP_NAME, 0x10)
        else:
            raise
