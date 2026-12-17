"""VFX Clip Reviewer: a local-only, standard library Windows app."""
import argparse
import ctypes
import hmac
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlsplit

FORMATS = {".mp4", ".m4v", ".webm", ".mov", ".ogv"}
APP = Path(__file__).resolve().parent

def plain(path):
    return not path.is_symlink() and not getattr(path, "is_junction", lambda: False)()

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
    def __init__(self, path):
        self.root = Path(path).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("Choose a folder containing clips.")
        self.bin = self.root / "Rejected"
        self.history = []
        self.lock = threading.Lock()

    def directory(self, rejected=False):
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

class Server(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, library):
        self.library = library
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
            static = {"": ("index.html", "text/html"), "ui.js": ("ui.js", "text/javascript"),
                      "ui.css": ("ui.css", "text/css")}
            if target in static:
                name, mime = static[target]
                self.reply(200, mime + "; charset=utf-8", (APP / name).read_bytes())
            elif target == "api/state":
                self.json({"clips": lib.items(rejected), "rejected": len(lib.items(True)),
                           "folder": lib.root.name, "canUndo": bool(lib.history)})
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
                or self.headers.get("X-Reviewer") != "1"
                or self.headers.get("Content-Type") != "application/json"):
            self.json({"error": "Requests must come from the reviewer."}, 403)
            return
        if target not in ("api/reject", "api/restore", "api/undo"):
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
            result = lib.undo() if target == "api/undo" else {
                "name": lib.move(data.get("name"), restore=target == "api/restore")}
        except (ValueError, FileNotFoundError) as exc:
            self.json({"error": str(exc)}, 409)
        except OSError:
            self.json({"error": "Could not move the clip. Close other players using it and retry."}, 409)
        else:
            self.json(result)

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
    parser.add_argument("folder", type=Path)
    parser.add_argument("--no-browser", action="store_true", help="Print address for testing instead.")
    args = parser.parse_args()
    with Server(Library(args.folder)) as server:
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
        if os.name == "nt" and os.path.basename(os.sys.executable).lower() == "pythonw.exe":
            ctypes.windll.user32.MessageBoxW(None, str(exc), "VFX Clip Reviewer", 0x10)
        else:
            raise

