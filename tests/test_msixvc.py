# SPDX-License-Identifier: GPL-3.0-only
"""The .msixvc reader, on a small package built here with a made-up key."""
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mclauncher import msixvc as m  # noqa: E402

KEY = bytes(range(32))
TOOLS = shutil.which("mkntfs", path=os.environ["PATH"] + ":/usr/sbin:/sbin")


def build(path, volume, key_id=m.TEST_KEY):
    """A package laid out as makepkg does: tables, hash tree, 4K GPT, NTFS."""
    page = m.PAGE
    drive = bytearray(4 * page) + volume
    drive[510:512] = b"\x55\xaa"
    drive[page:page + 8] = b"EFI PART"
    struct.pack_into("<QII", drive, page + 72, 2, 1, 128)
    struct.pack_into("<QQ", drive, 2 * page + 32, 4, len(drive) // page - 1)
    user, info_pages, drive_pages = 3, 2, len(drive) // page
    count = lowest = -(-(user + info_pages + drive_pages) // 170)
    level = lowest
    while level > 1:
        level = -(-level // 170)
        count += level
    data = 0x4000 + count * page
    start = data + (user + info_pages) * page
    head = bytearray(0x3000)
    head[0x200:0x208] = b"msft-xvd"
    struct.pack_into("<IIQQ", head, 0x208, 0x41, 3, 0, len(drive))
    head[0x220:0x230] = os.urandom(16)
    struct.pack_into("<6I", head, 0x280, 0, 1, 0, user * page,
                     info_pages * page, 0)
    head[0x470] = 1
    info = bytearray(info_pages * page)
    info[16:32] = key_id.bytes_le
    struct.pack_into("<I", info, 0xD14, 2)
    struct.pack_into("<H", info, 0xD1E, 1)
    plain = 5 * page
    for i, region in enumerate(((0x40000002, m.NO_KEY, start, plain),
                                (2, 0, start + plain, len(drive) - plain))):
        struct.pack_into("<IH", info, 0xDA8 + i * 0x80, *region[:2])
        struct.pack_into("<QQ", info, 0xDF8 + i * 0x80, *region[2:])
    tree = bytearray(os.urandom(count * page))
    Path(path).write_bytes(head + bytes(page) + tree + bytes(user * page)
                           + info + drive)
    package = m.read_package(path)
    secret = package.regions[1]
    with open(path, "r+b") as handle:
        handle.seek(secret.offset)
        clear = handle.read(secret.length)
        handle.seek(secret.offset)
        handle.write(m._transform(package, KEY, secret, 0, clear, True))


@unittest.skipUnless(TOOLS and shutil.which("ntfscp"), "needs ntfs-3g's tools")
class MsixvcTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.files = {"small.txt": b"resident", "Ünï.bin": os.urandom(3 << 20),
                      "empty": b""}
        image = self.tmp / "ntfs"
        with open(image, "wb") as handle:
            handle.truncate(16 << 20)
        subprocess.run([TOOLS, "-F", "-q", "-s", "4096", "-c", "4096", "-p",
                        "0", "-H", "0", "-S", "0", image], check=True,
                       capture_output=True)
        for name, data in self.files.items():
            (self.tmp / "in").write_bytes(data)
            subprocess.run(["ntfscp", "-f", image, self.tmp / "in", name],
                           check=True, capture_output=True)
        self.volume = image.read_bytes()
        self.package = self.tmp / "p.msixvc"
        build(self.package, self.volume)

    def test_extract(self):
        self.assertNotIn(self.files["Ünï.bin"][:64],
                         self.package.read_bytes())
        m.extract(self.package, KEY, self.tmp / "out", self.tmp,
                  lambda *_: None)
        found = {p.name: p.read_bytes() for p in (self.tmp / "out").iterdir()}
        self.assertEqual(found, self.files)

    def test_other_keys_are_left_to_the_store(self):
        build(self.package, self.volume, m.uuid.uuid4())
        self.assertFalse(m.read_package(self.package).test_encrypted)
        with self.assertRaises(m.PackageError):
            m.extract(self.package, KEY, self.tmp / "out", self.tmp,
                      lambda *_: None)

    def test_key_files(self):
        digest = hashlib.sha256(KEY).hexdigest()
        with mock.patch.object(m, "TEST_KEY_SHA256", digest):
            for data in (KEY, os.urandom(48) + os.urandom(16) + KEY):
                (self.tmp / "k.cik").write_bytes(data)
                self.assertEqual(m.read_key(self.tmp / "k.cik"), KEY)
        with self.assertRaises(m.PackageError):
            m.read_key(self.tmp / "k.cik")

    def test_truncated_package(self):
        with open(self.package, "r+b") as handle:
            handle.truncate(self.package.stat().st_size - m.PAGE)
        with self.assertRaises(m.PackageError):
            m.read_package(self.package)


if __name__ == "__main__":
    unittest.main()
