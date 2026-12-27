# SPDX-License-Identifier: GPL-3.0-only
"""The key finder, on a small stand-in for the GDK with a made-up key."""
import hashlib
import http.server
import io
import os
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mclauncher import gdkkey, msixvc  # noqa: E402

KEY = bytes(range(100, 132))


def zipped(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return data.getvalue()


def gdk(programs):
    return zipped({
        "PGDK.exe": os.urandom(300_000),
        gdkkey.BUNDLE: zipped({"GS_arm64.appx": zipped({"a.dll": KEY}),
                               "GS_x64.appx": zipped(programs)})})


class Server(http.server.BaseHTTPRequestHandler):
    content, ranges, drop = b"", True, 0

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.content)))
        self.end_headers()

    def do_GET(self):
        start = int(self.headers["Range"][6:].split("-")[0])
        data = self.content[start:]
        self.send_response(206 if self.ranges else 200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if Server.drop and len(data) > 100_000:
            Server.drop -= 1
            data = data[:70_000]
        try:
            self.wfile.write(data)
        except OSError:
            pass

    def log_message(self, *_args):
        pass


class GdkKeyTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/gdk.zip"
        Server.ranges, Server.drop = True, 0
        for patch in (
                mock.patch.object(msixvc, "TEST_KEY_SHA256",
                                  hashlib.sha256(KEY).hexdigest()),
                mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1"})):
            patch.start()
            self.addCleanup(patch.stop)

    def find(self, progress=lambda *_: None):
        try:
            return gdkkey.find_key(self.tmp, progress, progress, self.url)
        finally:
            self.assertEqual(list(self.tmp.iterdir()), [])

    def test_found_at_an_odd_place_across_a_chunk_edge(self):
        body = bytearray(os.urandom(gdkkey.CHUNK + 5000))
        body[gdkkey.CHUNK - 13:gdkkey.CHUNK + 19] = KEY
        Server.content = gdk({"x/other.exe": b"MZ", "drivers/xvdd.sys":
                              bytes(body), "short.dll": b""})
        self.assertEqual(self.find(), KEY)

    def test_dropped_connection_is_resumed(self):
        Server.content, Server.drop = gdk({"a.dll": os.urandom(400_000)
                                           + KEY}), 2
        self.assertEqual(self.find(), KEY)
        self.assertEqual(Server.drop, 0)

    def test_failures_are_explained(self):
        Server.content = gdk({"a.dll": os.urandom(5000), "key.txt": KEY})
        with self.assertRaisesRegex(msixvc.PackageError, "not found"):
            self.find()
        Server.content = b"not a zip file"
        with self.assertRaisesRegex(msixvc.PackageError, "downloaded"):
            self.find()
        Server.content, Server.ranges = gdk({"a.dll": KEY}), False
        with self.assertRaisesRegex(msixvc.PackageError, "part of a file"):
            self.find()

    def test_cancel(self):
        class Stop(Exception):
            pass

        def stop(*_args):
            raise Stop
        Server.content = gdk({"a.dll": KEY})
        with self.assertRaises(Stop):
            self.find(stop)


if __name__ == "__main__":
    unittest.main()
