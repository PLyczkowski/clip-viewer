import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from reviewer import Library, Server, byte_range

class ReviewerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "A 🌀.mp4").write_bytes(b"0123456789")
        (self.root / "B.mp4").write_bytes(b"clip B")
        (self.root / "ignore.txt").write_text("not media")
        self.lib = Library(self.root)
        self.server = Server(self.lib)
        self.worker = threading.Thread(target=self.server.serve_forever)
        self.worker.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.worker.join()
        self.server.server_close()

    def api(self, path, body=None, authorized=True):
        headers = {}
        if body is not None:
            headers = {"Content-Type": "application/json", "X-Reviewer": "1"}
            if authorized:
                headers["Origin"] = f"http://{self.server.host}"
            body = json.dumps(body).encode()
        with urlopen(Request(self.server.url + "api/" + path, body, headers), timeout=3) as res:
            return json.load(res)

    def test_move_restore_and_undo(self):
        self.assertEqual(len(self.api("state")["clips"]), 2)
        self.api("reject", {"name":"A 🌀.mp4"})
        self.assertFalse((self.root / "A 🌀.mp4").exists())
        self.assertEqual(self.api("state")["clips"][0]["name"], "B.mp4")
        self.assertEqual(self.api("state?bin=1")["clips"][0]["name"], "A 🌀.mp4")
        self.api("restore", {"name":"A 🌀.mp4"})
        self.assertEqual((self.root / "A 🌀.mp4").read_bytes(), b"0123456789")
        self.api("undo", {})
        self.assertFalse((self.root / "A 🌀.mp4").exists())
        self.api("undo", {})
        self.assertEqual((self.root / "A 🌀.mp4").read_bytes(), b"0123456789")

    def test_never_overwrite(self):
        (self.root / "Rejected").mkdir()
        (self.root / "Rejected" / "B.mp4").write_bytes(b"other")
        self.assertEqual(self.api("reject", {"name":"B.mp4"})["name"], "B (2).mp4")
        (self.root / "B.mp4").write_bytes(b"new")
        with self.assertRaises(HTTPError) as err:
            self.api("undo", {})
        self.assertEqual(err.exception.code, 409)
        self.assertEqual((self.root / "B.mp4").read_bytes(), b"new")
        self.assertEqual((self.root / "Rejected" / "B.mp4").read_bytes(), b"other")

    def test_range_and_ui(self):
        with urlopen(self.server.url, timeout=3) as res:
            self.assertIn(b"VFX Clip Reviewer", res.read())
        url = self.server.url + "media/A%20%F0%9F%8C%80.mp4"
        with urlopen(Request(url, headers={"Range":"bytes=2-5"}), timeout=3) as res:
            self.assertEqual(res.status, 206)
            self.assertEqual(res.headers["Content-Range"],"bytes 2-5/10")
            self.assertEqual(res.read(),b"2345")
        self.assertEqual(byte_range("bytes=-3",10), (7,9))
        with self.assertRaises(ValueError):
            byte_range("bytes=30-",10)

    def test_mutation_guards(self):
        for name, auth, code in [("B.mp4",False,403),("../B.mp4",True,409),
                                 ("B.mp4:stream",True,409),("ignore.txt",True,409)]:
            with self.assertRaises(HTTPError) as err:
                self.api("reject", {"name":name}, authorized=auth)
            self.assertEqual(err.exception.code, code)
        self.assertTrue((self.root / "B.mp4").exists())

if __name__ == "__main__":
    unittest.main()

