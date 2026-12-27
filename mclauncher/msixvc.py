# SPDX-License-Identifier: GPL-3.0-only
"""Unpack test-encrypted .msixvc packages (made with ``makepkg pack /lt``).

These use the fixed development key of Microsoft's GDK instead of a Store
licence, so the Store cannot unpack them. The key is not included: the user
supplies it as a .cik file. Packages with any other key are left to the Store.

The layout follows the documentation and code of XvdTool,
https://github.com/emoose/xvdtool.
"""
import hashlib
import multiprocessing
import os
import shutil
import signal
import struct
import uuid
from dataclasses import dataclass
from pathlib import Path

PAGE = 0x1000
HASHES_PER_PAGE = 170
HASH_ENTRY = 0x18
NO_KEY = 0xFFFF
CHUNK_PAGES = 4096
TEST_KEY = uuid.UUID("33ec8436-5a0e-4f0d-b1ce-3f29c3955039")
# Published by XvdTool, to tell the right key from a wrong file.
TEST_KEY_SHA256 = ("6786c11b788ed5cce3c7695425cb8297"
                   "0347180650893d1b5613b2efb33f9f4e")
ENCRYPTION_DISABLED, INTEGRITY_DISABLED, RESILIENT = 2, 4, 0x10


class PackageError(Exception):
    """The package or key cannot be used; the message is for the user."""


@dataclass(frozen=True)
class Region:
    id: int
    key: int
    offset: int
    length: int


@dataclass(frozen=True)
class Package:
    path: str
    encrypted: bool
    hashed: bool
    drive_id: bytes         # half of it is part of every page's tweak
    hash_offset: int        # the lowest level of the hash tree
    data_offset: int        # page 0 as the hash tree counts them
    drive_offset: int
    drive_size: int
    key_ids: tuple
    regions: tuple

    @property
    def test_encrypted(self):
        return self.encrypted and self.key_ids[:1] == (TEST_KEY,)


def _pages(size):
    return (size + PAGE - 1) // PAGE


def read_package(path):
    """Read a package's tables, which are never encrypted."""
    with open(path, "rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        handle.seek(0x200)
        head = handle.read(0xE00)
        if len(head) < 0xE00 or head[:8] != b"msft-xvd":
            raise PackageError("This is not an .msixvc package.")
        flags, = struct.unpack_from("<I", head, 8)
        drive_size, = struct.unpack_from("<Q", head, 0x18)
        kind, _content, embedded, user, info_size, dynamic = \
            struct.unpack_from("<6I", head, 0x80)
        if kind != 0 or dynamic:
            raise PackageError("This kind of .msixvc package (dynamic) is "
                               "not supported.")
        hashed = not flags & INTEGRITY_DISABLED
        tree = lowest = 0
        if hashed:
            count = _pages(drive_size) + _pages(user) + _pages(info_size)
            lowest = level = -(-count // HASHES_PER_PAGE)
            tree = level
            while level > 1:
                level = -(-level // HASHES_PER_PAGE)
                tree += level
            if flags & RESILIENT:
                raise PackageError("This kind of .msixvc package (resilient) "
                                   "is not supported.")
        tree_offset = 0x3000 + (_pages(embedded) + head[0x270]) * PAGE
        data_offset = tree_offset + tree * PAGE
        info_offset = data_offset + _pages(user) * PAGE
        drive_offset = info_offset + _pages(info_size) * PAGE
        if info_size < 0xDA8 or drive_offset + drive_size > size:
            raise PackageError("This .msixvc package is incomplete.")
        handle.seek(info_offset)
        info = handle.read(info_size)
    region_count, = struct.unpack_from("<I", info, 0xD14)
    key_count, = struct.unpack_from("<H", info, 0xD1E)
    if key_count > 0xC0 or 0xDA8 + region_count * 0x80 > len(info):
        raise PackageError("This .msixvc package is damaged.")
    regions = []
    for index in range(region_count):
        at = 0xDA8 + index * 0x80
        region_id, key = struct.unpack_from("<IH", info, at)
        offset, length = struct.unpack_from("<QQ", info, at + 0x50)
        if offset % PAGE or length % PAGE or offset + length > size:
            raise PackageError("This .msixvc package is damaged.")
        if length and offset >= drive_offset:
            regions.append(Region(region_id, key, offset, length))
    return Package(
        path=str(path), encrypted=not flags & ENCRYPTION_DISABLED,
        hashed=hashed, drive_id=head[0x20:0x30],
        # Upper levels come first in the tree, the lowest one last.
        hash_offset=tree_offset + (tree - lowest) * PAGE,
        data_offset=data_offset, drive_offset=drive_offset,
        drive_size=drive_size,
        key_ids=tuple(uuid.UUID(bytes_le=info[0x10 * i:0x10 * i + 0x10])
                      for i in range(1, key_count + 1)),
        regions=tuple(regions))


def read_key(path):
    """The test key in a .cik file (id + key, repeated) or a bare 32 bytes."""
    path = Path(path)
    if path.stat().st_size > 1 << 20:
        raise PackageError("This file is too large to be a key file.")
    data = path.read_bytes()
    keys = [data] if len(data) == 32 else [
        data[at + 16:at + 48] for at in range(0, len(data) - 47, 48)]
    for key in keys:
        if hashlib.sha256(key).hexdigest() == TEST_KEY_SHA256:
            return key
    raise PackageError(f"{path.name} does not contain the GDK test key "
                       f"({TEST_KEY}).")


# ------------------------------------------------------------- decryption


def _transform(package, key, region, first, data, encrypt=False):
    """Decrypt whole pages of ``region``, starting at its page ``first``."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
    from cryptography.hazmat.primitives.ciphers.modes import XTS
    count = len(data) // PAGE
    if package.hashed:
        # The number that makes each page's encryption unique is kept at the
        # end of its hash entry.
        page = (region.offset - package.data_offset) // PAGE + first
        begin = page // HASHES_PER_PAGE
        end = (page + count - 1) // HASHES_PER_PAGE + 1
        with open(package.path, "rb") as handle:
            handle.seek(package.hash_offset + begin * PAGE)
            table = handle.read((end - begin) * PAGE)
        units = []
        for number in range(page, page + count):
            block, entry = divmod(number, HASHES_PER_PAGE)
            units.append(table[(block - begin) * PAGE + entry * HASH_ENTRY
                               + 0x14:][:4])
    else:
        units = [struct.pack("<I", first + i) for i in range(count)]
    algorithm = algorithms.AES(key[16:] + key[:16])
    tail = struct.pack("<I", region.id) + package.drive_id[:8]
    out = bytearray(len(data))
    view = memoryview(data)
    for i, unit in enumerate(units):
        cipher = Cipher(algorithm, XTS(unit + tail))
        context = cipher.encryptor() if encrypt else cipher.decryptor()
        out[i * PAGE:(i + 1) * PAGE] = context.update(
            view[i * PAGE:(i + 1) * PAGE])
    return out


def _copy_chunk(task):
    package, key, image, base, region, first, count = task
    with open(package.path, "rb") as handle:
        handle.seek(region.offset + first * PAGE)
        data = handle.read(count * PAGE)
    if len(data) != count * PAGE:
        raise PackageError("This .msixvc package is incomplete.")
    if package.encrypted and region.key != NO_KEY:
        data = _transform(package, key, region, first, data)
    size = len(data)
    at = region.offset + first * PAGE - base
    if at < 0:
        data, at = data[-at:], 0
    with open(image, "r+b") as handle:
        handle.seek(at)
        handle.write(data)
    return size


def _worker_signals():
    # The parent's handler would keep a cancelled worker alive, and Ctrl+C is
    # the parent's to deal with.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def write_volume(package, key, image, progress):
    """Write the package's NTFS volume, decrypted, to the file ``image``."""
    if package.encrypted and not package.test_encrypted:
        raise PackageError("This package does not use the GDK test key.")
    # The partition table is at the start of the drive. 7-Zip does not read
    # one with 4 KiB sectors, so the volume is written without it.
    start = min(package.regions, key=lambda region: region.offset)
    with open(image, "wb"):
        pass
    _copy_chunk((package, key, str(image), package.drive_offset, start, 0,
                 min(CHUNK_PAGES, start.length // PAGE)))
    offset, size_of_volume = ntfs_partition(image)
    base = package.drive_offset + offset
    with open(image, "wb") as handle:
        handle.truncate(size_of_volume)
    tasks = [(package, key, str(image), base, region, first,
              min(CHUNK_PAGES, region.length // PAGE - first))
             for region in package.regions
             for first in range(0, region.length // PAGE, CHUNK_PAGES)]
    total, done = sum(region.length for region in package.regions), 0
    workers = max(1, min(4, (os.cpu_count() or 2) // 2))
    with multiprocessing.get_context("fork").Pool(
            workers, _worker_signals) as pool:
        for size in pool.imap_unordered(_copy_chunk, tasks):
            done += size
            progress(done, total)
    os.truncate(image, size_of_volume)


# ------------------------------------------------------------- file system


def _at(handle, offset):
    handle.seek(offset)
    return handle.read(512)


def ntfs_partition(image):
    """(offset, size) of the NTFS volume in ``image``."""
    def is_ntfs(handle, offset):
        handle.seek(offset)
        return handle.read(11)[3:] == b"NTFS    "

    with open(image, "rb") as handle:
        if is_ntfs(handle, 0):
            return 0, struct.unpack_from("<Q", _at(handle, 0), 0x28)[0] \
                * struct.unpack_from("<H", _at(handle, 0), 0x0B)[0]
        handle.seek(0)
        mbr = handle.read(512)
        for sector in (4096, 512):
            handle.seek(sector)
            header = handle.read(92)
            if header[:8] == b"EFI PART":
                table, count, entry = struct.unpack_from("<QII", header, 72)
                for index in range(min(count, 128)):
                    handle.seek(table * sector + index * entry)
                    first, last = struct.unpack(
                        "<QQ", handle.read(48)[32:48])
                    if first and is_ntfs(handle, first * sector):
                        return (first * sector,
                                (last - first + 1) * sector)
            for index in range(4):
                first, count = struct.unpack_from("<II", mbr,
                                                  446 + index * 16 + 8)
                if first and is_ntfs(handle, first * sector):
                    return first * sector, count * sector
    raise PackageError("No file system was found in this package.")


def _fix_record(raw):
    """Undo NTFS's per-sector check values; None for an unused record."""
    if raw[:4] != b"FILE":
        return None
    record = bytearray(raw)
    at, count = struct.unpack_from("<HH", record, 4)
    for index in range(1, count):
        end = index * 512
        if record[end - 2:end] != raw[at:at + 2]:
            raise PackageError("The file system in this package is damaged.")
        record[end - 2:end] = raw[at + index * 2:at + index * 2 + 2]
    return record


def _attributes(record):
    at, = struct.unpack_from("<H", record, 20)
    while at + 24 <= len(record):
        kind, length = struct.unpack_from("<II", record, at)
        if kind == 0xFFFFFFFF or not length:
            return
        yield kind, record[at:at + length]
        at += length


def _resident(attribute):
    size, at = struct.unpack_from("<IH", attribute, 16)
    return bytes(attribute[at:at + size])


def _runs(attribute):
    """The (cluster or None for a hole, count) pairs of a file's extent."""
    at, = struct.unpack_from("<H", attribute, 32)
    cluster = 0
    while attribute[at]:
        size, where = attribute[at] & 15, attribute[at] >> 4
        count = int.from_bytes(attribute[at + 1:at + 1 + size], "little")
        at += 1 + size
        if where:
            cluster += int.from_bytes(attribute[at:at + where], "little",
                                      signed=True)
        yield (cluster if where else None), count
        at += where


class _File:
    def __init__(self):
        self.name = self.parent = self.content = None
        self.folder = False
        self.size, self.extents = 0, []


def _read_files(handle):
    """Every file and folder of the volume by record number, cluster size."""
    boot = _at(handle, 0)
    sector, per_cluster = struct.unpack_from("<HB", boot, 11)
    cluster = sector * per_cluster
    start, = struct.unpack_from("<Q", boot, 0x30)
    size, = struct.unpack_from("<b", boot, 0x40)
    size = 1 << -size if size < 0 else size * cluster

    def records(extents, total):
        number = 0
        for first, count in extents:
            handle.seek(first * cluster)
            for _ in range(count * cluster // size):
                if number * size >= total:
                    return
                yield number, _fix_record(handle.read(size))
                number += 1

    # The table's first record describes where the rest of the table is.
    handle.seek(start * cluster)
    table = next(a for kind, a in _attributes(_fix_record(handle.read(size)))
                 if kind == 0x80)
    files = {}
    for number, record in records(list(_runs(table)),
                                  struct.unpack_from("<Q", table, 48)[0]):
        if record is None or not record[22] & 1:
            continue
        # A fragmented file continues in records that name the first one.
        base = int.from_bytes(record[32:38], "little") or number
        entry = files.setdefault(base, _File())
        if base == number:
            entry.folder = bool(record[22] & 2)
        for kind, attribute in _attributes(record):
            if kind == 0x30:
                value = _resident(attribute)
                if value[65] != 2:      # 2 is the short DOS name
                    entry.parent = int.from_bytes(value[:6], "little")
                    entry.name = value[66:66 + value[64] * 2].decode(
                        "utf-16-le")
            elif kind == 0x80 and not attribute[9]:     # not a named stream
                if struct.unpack_from("<H", attribute, 12)[0]:
                    raise PackageError("This package holds compressed files, "
                                       "which are not supported.")
                if not attribute[8]:
                    entry.content = _resident(attribute)
                    continue
                first, = struct.unpack_from("<Q", attribute, 16)
                if first == 0:
                    entry.size, = struct.unpack_from("<Q", attribute, 48)
                entry.extents.append((first, list(_runs(attribute))))
    return files, cluster


ROOT_RECORD, FIRST_USER_RECORD = 5, 16


def _path_of(files, number):
    parts = []
    while number != ROOT_RECORD:
        entry = files.get(number)
        if entry is None or number < FIRST_USER_RECORD or not entry.name \
                or len(parts) > 100:
            return None         # NTFS's own files
        if "/" in entry.name or entry.name in (".", "..") \
                or "\0" in entry.name:
            raise PackageError("This package has invalid file names.")
        parts.append(entry.name)
        number = entry.parent
    return Path(*reversed(parts)) if parts else None


def unpack_volume(volume, dest, progress):
    """Copy every file of an NTFS volume to the folder ``dest``."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with open(volume, "rb") as handle:
        files, cluster = _read_files(handle)
        found = [(path, entry) for number, entry in files.items()
                 if (path := _path_of(files, number)) is not None
                 and path.parts[0] != "System Volume Information"]
        total, done = sum(entry.size for _path, entry in found), 0
        for path, entry in found:
            target = dest / path
            if entry.folder:
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as out:
                if entry.content is not None:
                    out.write(entry.content)
                    continue
                out.truncate(entry.size)
                for first, runs in entry.extents:
                    at = first * cluster
                    for start, count in runs:
                        size = min(count * cluster, entry.size - at)
                        if start is not None and size > 0:
                            handle.seek(start * cluster)
                            out.seek(at)
                            shutil.copyfileobj(_Limited(handle, size), out,
                                               4 << 20)
                        at += count * cluster
            done += entry.size
            progress(done, total)


class _Limited:
    """The next ``size`` bytes of a file."""

    def __init__(self, handle, size):
        self.handle, self.left = handle, size

    def read(self, size):
        data = self.handle.read(min(size, self.left))
        self.left -= len(data)
        return data


def extract(path, key, dest, staging, progress):
    """Unpack a test-encrypted package into the new folder ``dest``."""
    volume = Path(staging) / "volume.ntfs"
    write_volume(read_package(path), key, volume, progress)
    unpack_volume(volume, dest, progress)
    volume.unlink()
