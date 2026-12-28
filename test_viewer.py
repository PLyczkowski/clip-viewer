import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from viewer import Library, Server, byte_range, load_last_folder, resolve_initial_folder


class ViewerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "clips_a"
        self.other = self.base / "clips_b"
        self.root.mkdir()
        self.other.mkdir()
        self.config_path = self.base / "settings" / "config.json"
        (self.root / "A 🌀.mp4").write_bytes(b"0123456789")
        (self.root / "B.mp4").write_bytes(b"clip B")
        (self.root / "ignore.txt").write_text("not media")
        (self.other / "C.mp4").write_bytes(b"clip C")
        self.picked = None
        self.picker_calls = []
        self.lib = Library(self.root, config_path=self.config_path)
        self.server = Server(self.lib, picker=self._fake_picker)
        self.worker = threading.Thread(target=self.server.serve_forever)
        self.worker.start()
        self.addCleanup(self.stop)

    def _fake_picker(self, initial_dir):
        self.picker_calls.append(initial_dir)
        return self.picked

    def stop(self):
        self.server.shutdown()
        self.worker.join()
        self.server.server_close()

    def api(self, path, body=None, authorized=True):
        headers = {}
        if body is not None:
            headers = {"Content-Type": "application/json", "X-Viewer": "1"}
            if authorized:
                headers["Origin"] = f"http://{self.server.host}"
            body = json.dumps(body).encode()
        with urlopen(Request(self.server.url + "api/" + path, body, headers), timeout=3) as res:
            return json.load(res)

    def test_move_restore_and_undo(self):
        state = self.api("state")
        self.assertEqual(len(state["clips"]), 2)
        self.assertEqual(state["folderPath"], str(self.root.resolve()))
        self.assertTrue(state["hasFolder"])
        self.api("reject", {"name": "A 🌀.mp4"})
        self.assertFalse((self.root / "A 🌀.mp4").exists())
        self.assertEqual(self.api("state")["clips"][0]["name"], "B.mp4")
        self.assertEqual(self.api("state?bin=1")["clips"][0]["name"], "A 🌀.mp4")
        self.api("restore", {"name": "A 🌀.mp4"})
        self.assertEqual((self.root / "A 🌀.mp4").read_bytes(), b"0123456789")
        self.api("undo", {})
        self.assertFalse((self.root / "A 🌀.mp4").exists())
        self.api("undo", {})
        self.assertEqual((self.root / "A 🌀.mp4").read_bytes(), b"0123456789")

    def test_never_overwrite(self):
        (self.root / "Rejected").mkdir()
        (self.root / "Rejected" / "B.mp4").write_bytes(b"other")
        self.assertEqual(self.api("reject", {"name": "B.mp4"})["name"], "B (2).mp4")
        (self.root / "B.mp4").write_bytes(b"new")
        with self.assertRaises(HTTPError) as err:
            self.api("undo", {})
        self.assertEqual(err.exception.code, 409)
        self.assertEqual((self.root / "B.mp4").read_bytes(), b"new")
        self.assertEqual((self.root / "Rejected" / "B.mp4").read_bytes(), b"other")

    def test_range_and_ui(self):
        with urlopen(self.server.url, timeout=3) as res:
            html = res.read()
            self.assertIn(b"Clip Viewer", html)
            self.assertNotIn(b"Clip Reviewer", html)
            self.assertIn(b'id="folder-path"', html)
            self.assertIn(b'id="browse"', html)
            self.assertIn(b'href="icon.png"', html)
        with urlopen(self.server.url + "icon.png", timeout=3) as res:
            self.assertEqual(res.status, 200)
            self.assertTrue(res.read().startswith(b"\x89PNG\r\n\x1a\n"))
        with urlopen(self.server.url + "favicon.ico", timeout=3) as res:
            self.assertEqual(res.status, 200)
            self.assertTrue(res.read().startswith(b"\x00\x00\x01\x00"))
        url = self.server.url + "media/A%20%F0%9F%8C%80.mp4"
        with urlopen(Request(url, headers={"Range": "bytes=2-5"}), timeout=3) as res:
            self.assertEqual(res.status, 206)
            self.assertEqual(res.headers["Content-Range"], "bytes 2-5/10")
            self.assertEqual(res.read(), b"2345")
        self.assertEqual(byte_range("bytes=-3", 10), (7, 9))
        with self.assertRaises(ValueError):
            byte_range("bytes=30-", 10)

    def test_browse_switch_and_remember_folder(self):
        # Cancel leaves current folder untouched
        self.picked = None
        cancelled = self.api("browse", {})
        self.assertTrue(cancelled["cancelled"])
        self.assertEqual(self.picker_calls[-1], self.root.resolve())
        self.assertEqual(self.api("state")["folderPath"], str(self.root.resolve()))

        # Perform a move so undo history is non-empty, then switch folders via browse
        self.api("reject", {"name": "B.mp4"})
        self.assertTrue(self.api("state")["canUndo"])

        self.picked = str(self.other)
        switched = self.api("browse", {})
        self.assertFalse(switched["cancelled"])
        self.assertEqual(switched["folderPath"], str(self.other.resolve()))

        # New folder is loaded, undo history cleared, and persisted
        state = self.api("state")
        self.assertEqual(state["folder"], "clips_b")
        self.assertEqual(state["folderPath"], str(self.other.resolve()))
        self.assertEqual([c["name"] for c in state["clips"]], ["C.mp4"])
        self.assertFalse(state["canUndo"])
        self.assertEqual(load_last_folder(self.config_path), self.other.resolve())

        # Direct path entry supports quoted paths from Windows Explorer "Copy as path"
        quoted = f'"{self.root}"'
        reopened = self.api("folder", {"path": quoted})
        self.assertEqual(reopened["folderPath"], str(self.root.resolve()))
        self.assertEqual(load_last_folder(self.config_path), self.root.resolve())

        # Invalid folder path returns 409 without changing active folder
        with self.assertRaises(HTTPError) as err:
            self.api("folder", {"path": str(self.base / "does_not_exist")})
        self.assertEqual(err.exception.code, 409)
        self.assertEqual(self.api("state")["folderPath"], str(self.root.resolve()))

    def test_initial_folder_resolution_and_empty_start(self):
        cfg = self.base / "startup.json"
        # Falls back to default when no saved folder exists
        self.assertEqual(
            resolve_initial_folder(None, self.root, cfg),
            self.root.resolve(),
        )
        # Remembers saved folder even when a different default is passed
        self.assertEqual(
            resolve_initial_folder(None, self.other, cfg),
            self.root.resolve(),
        )
        # Explicit CLI folder overrides remembered and updates config
        self.assertEqual(
            resolve_initial_folder(self.other, self.root, cfg),
            self.other.resolve(),
        )
        self.assertEqual(
            resolve_initial_folder(None, self.root, cfg),
            self.other.resolve(),
        )
        # Empty start works cleanly until user chooses a folder
        empty_lib = Library(None, config_path=cfg)
        empty_state = empty_lib.state()
        self.assertFalse(empty_state["hasFolder"])
        self.assertEqual(empty_state["clips"], [])
        self.assertEqual(empty_state["folderPath"], "")

    def test_mutation_guards(self):
        for name, auth, code in [
            ("B.mp4", False, 403),
            ("../B.mp4", True, 409),
            ("B.mp4:stream", True, 409),
            ("ignore.txt", True, 409),
        ]:
            with self.assertRaises(HTTPError) as err:
                self.api("reject", {"name": name}, authorized=auth)
            self.assertEqual(err.exception.code, code)
        for endpoint, body in [("browse", {}), ("folder", {"path": str(self.other)})]:
            with self.assertRaises(HTTPError) as err:
                self.api(endpoint, body, authorized=False)
            self.assertEqual(err.exception.code, 403)
        self.assertTrue((self.root / "B.mp4").exists())


if __name__ == "__main__":
    unittest.main()
