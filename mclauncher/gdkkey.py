# SPDX-License-Identifier: GPL-3.0-only
"""Find the GDK test key in Microsoft's own GDK download.

The key is a constant in Gaming Services, which is part of the GDK. Only that
part is downloaded, straight from Microsoft's GitHub release. Its files are
searched for the 32 bytes with the known checksum, as XvdTool's
DurangoKeyExtractor does; nothing in them is run.
"""
import concurrent.futures
import hashlib
import http.client
import io
import multiprocessing
import os
import shutil
import signal
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import msixvc

GDK_URL = ("https://github.com/microsoft/GDK/releases/download/"
           "April-2026-Update-2-v2604.2.7849/GDK_2604.2.7849.zip")
LICENSE_URL = "https://github.com/microsoft/GDK/blob/Main/LICENSE-EN-US.MD"
BUNDLE = "Installers/GamingServices.appxbundle"
# Where the key has been found before; other programs follow, smallest first.
LIKELY = ("gamingservices.dll", "microsoft.xbox.packaging.native.dll",
          "xvdd.sys", "xvdstreamsvc.dll")
PROGRAMS = (".dll", ".sys", ".exe")
SPACE = 1 << 30
CHUNK = 1 << 20
NETWORK_ERRORS = (urllib.error.URLError, http.client.HTTPException, OSError)


class RemoteFile(io.RawIOBase):
    """A file on a web server that is read in parts, for ``zipfile``."""

    def __init__(self, url):
        self.url, self.at, self.response, self.response_at = url, 0, None, 0
        self.error = None       # zipfile hides why a read failed
        request = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(request, timeout=30) as response:
            self.size = int(response.headers["Content-Length"])

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.at

    def seek(self, offset, whence=io.SEEK_SET):
        self.at = offset + (0, self.at, self.size)[whence]
        return self.at

    def _open(self):
        self._drop()
        request = urllib.request.Request(
            self.url, headers={"Range": f"bytes={self.at}-"})
        response = urllib.request.urlopen(request, timeout=30)
        if response.status != 206:
            response.close()
            raise OSError("the server cannot send part of a file")
        self.response, self.response_at = response, self.at

    def _drop(self):
        if self.response is not None:
            self.response.close()
            self.response = None

    def readinto(self, buffer):
        if self.at >= self.size or not len(buffer):
            return 0
        for attempt in range(4):
            try:
                if self.response is None or self.response_at != self.at:
                    self._open()
                data = self.response.read(min(len(buffer),
                                              self.size - self.at))
                if data:
                    break
                raise OSError("the connection was closed")
            except NETWORK_ERRORS as exc:
                self._drop()
                if attempt == 3:
                    self.error = exc
                    raise
        buffer[:len(data)] = data
        self.at += len(data)
        self.response_at = self.at
        return len(data)

    def close(self):
        self._drop()
        super().close()


def _search(path, start, end, step):
    """The key among the 32 bytes at start, start + step, ... below end."""
    with open(path, "rb") as handle:
        handle.seek(start)
        data = handle.read(end - start + 31)
    wanted, sha256 = bytes.fromhex(msixvc.TEST_KEY_SHA256), hashlib.sha256
    for at in range(0, min(end - start, len(data) - 31), step):
        if sha256(data[at:at + 32]).digest() == wanted:
            return data[at:at + 32]
    return None


def _quiet_worker():
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def search_files(paths, progress):
    """The test key from the first of ``paths`` that holds it, or None."""
    parts = [(path, start, min(start + CHUNK, path.stat().st_size))
             for path in paths
             for start in range(0, path.stat().st_size, CHUNK)]
    total, done = sum(end - start for _path, start, end in parts), 0
    workers = max(1, min(4, (os.cpu_count() or 2) - 1))
    with concurrent.futures.ProcessPoolExecutor(
            workers, multiprocessing.get_context("fork"),
            _quiet_worker) as pool:
        waiting = {pool.submit(_search, *part, 1): part for part in parts}
        try:
            while waiting:
                progress(done, total)       # raises when cancelled
                finished, _rest = concurrent.futures.wait(
                    waiting, 0.3, concurrent.futures.FIRST_COMPLETED)
                for future in finished:
                    _path, start, end = waiting.pop(future)
                    done += end - start
                    if future.result():
                        return future.result()
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    return None


def _copy(source, target, total, progress):
    done = 0
    with open(target, "wb") as out:
        while data := source.read(CHUNK):
            out.write(data)
            done += len(data)
            progress(done, total)


def _programs(bundle, folder):
    """Unpack the x64 programs of the app bundle; the likely ones first."""
    folder.mkdir()
    found = []
    with zipfile.ZipFile(bundle) as outer:
        name = next((n for n in outer.namelist()
                     if n.lower().endswith("_x64.appx")), None)
        if name is None:
            raise msixvc.PackageError(
                "Microsoft's GDK download has no 64-bit Gaming Services.")
        package = folder / "x64.appx"
        with outer.open(name) as source, open(package, "wb") as out:
            shutil.copyfileobj(source, out, CHUNK)
    with zipfile.ZipFile(package) as inner:
        for number, info in enumerate(inner.infolist()):
            base = info.filename.rsplit("/", 1)[-1].lower()
            if not base.endswith(PROGRAMS):
                continue
            target = folder / f"{number}.bin"       # never a name from inside
            with inner.open(info) as source, open(target, "wb") as out:
                shutil.copyfileobj(source, out, CHUNK)
            rank = LIKELY.index(base) if base in LIKELY else len(LIKELY)
            found.append((rank, info.file_size, target))
    package.unlink()
    return [path for _rank, _size, path in sorted(found)]


def find_key(staging, downloading, searching, url=GDK_URL):
    """Download Gaming Services into ``staging`` and return the test key."""
    folder = Path(staging) / "gdk"
    folder.mkdir()
    bundle, remote = folder / "bundle", None
    try:
        try:
            remote = RemoteFile(url)
            with remote, zipfile.ZipFile(
                    io.BufferedReader(remote, 1 << 16)) as archive:
                info = archive.getinfo(BUNDLE)
                with archive.open(info) as source:
                    _copy(source, bundle, info.file_size, downloading)
        except (*NETWORK_ERRORS, zipfile.BadZipFile, KeyError) as exc:
            raise msixvc.PackageError(
                "The GDK could not be downloaded from Microsoft: "
                f"{remote and remote.error or exc}") from exc
        try:
            programs = _programs(bundle, folder / "files")
        except zipfile.BadZipFile as exc:
            raise msixvc.PackageError(
                f"Microsoft's GDK download is damaged: {exc}") from exc
        key = search_files(programs, searching)
        if key is None:
            raise msixvc.PackageError(
                "The test key was not found in Microsoft's GDK. Choose a "
                ".cik file instead.")
        return key
    finally:
        shutil.rmtree(folder, ignore_errors=True)
