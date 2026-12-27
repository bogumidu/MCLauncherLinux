# SPDX-License-Identifier: GPL-3.0-only
"""The only part that talks to BedrockOnLinux's Python code.

Each operation runs in its own process, so a failure cannot take the window
down and the game outlives the launcher. Events are JSON lines on stdout;
everything BedrockOnLinux prints goes to stderr, which is the operation's log.

    python3 bridge.py BOL_ROOT list [--refresh]
    python3 bridge.py BOL_ROOT install EDITION VERSION
    python3 bridge.py BOL_ROOT import PATH [--find-key]
    python3 bridge.py BOL_ROOT launch (EDITION VERSION | PATH)
    python3 bridge.py BOL_ROOT add-key FILE
    python3 bridge.py BOL_ROOT remove (EDITION VERSION | PATH)
"""
import json
import mmap
import os
import re
import shutil
import signal
import stat
import sys
import threading
import time
import zipfile
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mclauncher import gdkkey, msixvc, paths  # noqa: E402

EXE = "Minecraft.Windows.exe"
MANIFESTS = ("appxmanifest.xml", "AppxManifest.xml")
METADATA = ".mclauncher-import.json"
STAGING = ".staging"
# The function every failed assertion of an internal build ends in:
# sub rsp,28h; call ?; test al,al; je +1; int3; add rsp,28h; ret
# Its first byte is C3 (ret) once it has been switched off.
ASSERT_TRAP = re.compile(rb"[\x48\xc3]\x83\xec\x28\xe8....\x84\xc0\x74\x01\xcc"
                         rb"\x48\x83\xc4\x28\xc3", re.S)
EDITIONS = ("release", "preview", "uwp")
GDK_SUFFIXES = (".msixvc",)
UWP_SUFFIXES = (".appx", ".msix", ".appxbundle", ".msixbundle")

_events = None
_cancelled = threading.Event()


class BridgeError(Exception):
    """A failure whose message is meant for the user."""


class KeyNeeded(BridgeError):
    """The package needs the GDK test key, and there is none yet."""


class Stopped(Exception):
    """The user cancelled one of our own copy loops."""


def emit(event, **fields):
    if _events is None:
        return
    try:
        _events.write(json.dumps({"event": event, **fields}) + "\n")
        _events.flush()
    except (OSError, ValueError):
        pass  # the window was closed; the operation carries on


class Progress:
    """progress(done, total), throttled; also where a cancel takes effect."""

    def __init__(self, stop=Stopped, label=None):
        self.stop = stop
        self.extra = {"label": label} if label else {}
        self.last = 0.0

    def __call__(self, done, total=0):
        if _cancelled.is_set():
            raise self.stop()
        now = time.monotonic()
        if now - self.last >= 0.2 or (total and done >= total):
            self.last = now
            emit("progress", done=int(done or 0), total=int(total or 0),
                 **self.extra)


# ------------------------------------------------------------- game folders


def game_folder(folder):
    """The folder at or below ``folder`` with the exe and its manifest."""
    for parent, dirs, files in os.walk(folder):
        dirs.sort()
        if EXE in files and any(name in files for name in MANIFESTS):
            return Path(parent)
    return None


def has_game_config(folder):
    return any(entry.name.lower() == "microsoftgame.config"
               for entry in Path(folder).iterdir())


def check_gdk_folder(folder, has_package):
    """Refuse a folder that would only fail later, saying why."""
    if not has_game_config(folder):
        raise BridgeError(
            "This is an old UWP build. Import its .appx package instead of "
            "the extracted folder.")
    with open(folder / EXE, "rb") as handle:
        plain = handle.read(2) == b"MZ"
    if not plain and not has_package:
        raise BridgeError(
            f"{EXE} is still encrypted and the package that decrypts it is "
            "not in this folder. Import the .msixvc file instead.")


def disable_assertions(exe):
    """Stop assertions from closing the game; True when they are off.

    Internal builds assert on two things Wine does not provide and run fine
    past them. Public releases have no such function and are left alone, and
    so is anything but a single match. Only ever called on our own copy.
    """
    os.chmod(exe, os.stat(exe).st_mode | stat.S_IWUSR)
    with open(exe, "r+b") as handle:
        if handle.read(2) != b"MZ":
            return False
        with mmap.mmap(handle.fileno(), 0) as data:
            found = [match.start() for match in ASSERT_TRAP.finditer(data)]
            if len(found) != 1:
                return False
            data[found[0]] = 0xC3
            return True


def is_preview(folder):
    """Whether a game folder holds Preview, by the identity in its manifest."""
    for name in MANIFESTS:
        try:
            text = (Path(folder) / name).read_text("utf-8", errors="ignore")
        except OSError:
            continue
        return "Microsoft.MinecraftWindowsBeta" in text
    return False


def folder_size(folder):
    total = 0
    for parent, _dirs, files in os.walk(folder):
        for name in files:
            try:
                total += os.lstat(os.path.join(parent, name)).st_size
            except OSError:
                pass
    return total


def require_space(where, needed):
    free = shutil.disk_usage(where).free
    if free < needed:
        raise BridgeError(
            f"Not enough free disk space: {needed / 2**30:.1f} GiB needed, "
            f"{free / 2**30:.1f} GiB free.")


def copy_folder(source, dest, progress):
    source, dest = Path(source).resolve(), Path(dest)
    if dest.resolve().is_relative_to(source):
        raise BridgeError("This folder contains the launcher's own data. "
                          "Choose the game's folder itself.")
    total, done = folder_size(source), 0
    require_space(dest.parent, total)
    for parent, _dirs, files in os.walk(source):
        target = dest / Path(parent).relative_to(source)
        target.mkdir(parents=True, exist_ok=True)
        for name in files:
            origin = Path(parent) / name
            if not stat.S_ISREG(origin.stat().st_mode):
                continue
            progress(done, total)
            shutil.copy2(origin, target / name)
            done += origin.stat().st_size
    progress(total, total)


def extract_zip(source, dest, progress):
    """Unpack only the game's folder out of a .zip."""
    try:
        archive = zipfile.ZipFile(source)
    except zipfile.BadZipFile as exc:
        raise BridgeError(f"{Path(source).name} is not a valid zip file.") \
            from exc
    with archive:
        exe = next((n for n in archive.namelist()
                    if n.rsplit("/", 1)[-1] == EXE), None)
        if exe is None:
            raise BridgeError(f"There is no {EXE} in {Path(source).name}.")
        prefix = exe[:-len(EXE)]
        members = [m for m in archive.infolist()
                   if m.filename.startswith(prefix) and not m.is_dir()]
        total, done = sum(m.file_size for m in members), 0
        require_space(Path(dest).parent, total)
        root = Path(dest).resolve()
        for member in members:
            target = (root / member.filename[len(prefix):]).resolve()
            if not target.is_relative_to(root):
                raise BridgeError("This zip has file names that point outside "
                                  "of it, so it was not unpacked.")
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as src, open(target, "wb") as out:
                while chunk := src.read(1 << 20):
                    out.write(chunk)
                    done += len(chunk)
                    progress(done, total)


def test_key(staging, find):
    if not paths.KEY.is_file() and find:
        require_space(staging, gdkkey.SPACE)
        store_key(gdkkey.find_key(
            staging, Progress(label="Downloading from Microsoft"),
            Progress(label="Looking for the test key")))
    if not paths.KEY.is_file():
        raise KeyNeeded(
            "This is a development package, encrypted with the test key of "
            "Microsoft's GDK. The launcher needs that key to unpack it "
            f"({msixvc.TEST_KEY}).")
    return msixvc.read_key(paths.KEY)


def cmd_add_key(path):
    """Keep the test key out of a key file, once it is known to be right."""
    store_key(msixvc.read_key(path))


def store_key(key):
    paths.KEY.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    staged = paths.KEY.with_suffix(".tmp")
    with open(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600),
              "wb") as handle:
        handle.write(msixvc.TEST_KEY.bytes_le + key)
    staged.replace(paths.KEY)


def unique_folder(parent, name):
    name = "".join(c if c.isalnum() or c in ".-_" else "_" for c in name)
    name = name.strip(".") or "minecraft"
    candidate, number = Path(parent) / name, 2
    while candidate.exists():
        candidate, number = Path(parent) / f"{name}-{number}", number + 1
    return candidate


def read_metadata(folder):
    try:
        value = json.loads((Path(folder) / METADATA).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def imported_folder(path):
    """``path`` if it is one of our imports; anything else is refused."""
    folder = Path(path).resolve()
    if folder.parent != paths.IMPORTED.resolve() \
            or read_metadata(folder) is None:
        raise BridgeError(f"{path} is not a version imported by this "
                          "launcher.")
    return folder


# --------------------------------------------------------------- operations


def cmd_list(refresh=False):
    from bol import games, xodus
    items, errors = [], []
    for edition in EDITIONS:
        try:
            builds = games.list_versions(edition, ignore_cache=refresh)
        except Exception as exc:  # noqa: BLE001 - the other lists still show
            errors.append(f"{edition}: {exc}")
            continue
        for build in builds:
            version = build["version"]
            item = {"tab": "preview" if edition == "preview" else "release",
                    "edition": edition, "version": version,
                    "installed": bool(build["installed"])}
            if item["installed"]:
                folder = games.version_dir(edition, version)
                item["size"] = folder_size(folder)
                source = str(games._install_record(folder)
                             .get("source_url") or "")
                if source.startswith("file:"):
                    # The user's own .appx. BedrockOnLinux must keep it in its
                    # own folder, but it belongs under Imported. Its listed
                    # twin is dropped: both would be the same folder.
                    item.update(tab="imported", source=source[5:])
            items.append(item)
    if paths.IMPORTED.is_dir():
        for folder in sorted(paths.IMPORTED.iterdir()):
            data = None if folder.name.startswith(".") \
                else read_metadata(folder)
            if data:
                items.append({
                    "tab": "imported", "edition": data.get("edition"),
                    "version": data.get("version") or folder.name,
                    "installed": True, "path": str(folder),
                    "source": data.get("source"),
                    "assertions_off": bool(data.get("assertions_off")),
                    "size": folder_size(folder)})
    emit("list", items=items, errors=errors, signed_in=xodus.signed_in())


def cmd_install(edition_id, version):
    from bol import games, gamesetup, xodus
    from bol.log import Cancelled
    edition = xodus.edition(edition_id)
    if edition_id not in EDITIONS or edition is None:
        raise BridgeError(f"Unknown edition: {edition_id}")
    # install_game() falls back to the newest build when one is not listed.
    if version not in {b["version"] for b in games.list_versions(edition_id)}:
        raise BridgeError(f"{version} is no longer available.")
    gamesetup.install_build_only(edition, version, Progress(Cancelled))


def cmd_import(path, find_key=False):
    source = Path(path).expanduser().resolve()
    if not source.exists():
        raise BridgeError(f"{source} does not exist.")
    suffix = source.suffix.lower()
    if source.is_file() and suffix in UWP_SUFFIXES:
        from bol import gamesetup
        from bol.log import Cancelled
        gamesetup.import_uwp_package(source, Progress(Cancelled))
        return
    if source.is_file() and suffix not in (*GDK_SUFFIXES, ".zip"):
        raise BridgeError("Choose an .msixvc, .appx, .msix or .zip file, or "
                          "a folder with the extracted game.")

    from bol import games, xodus
    from bol.log import Cancelled
    from bol.prefix import build_install_lock
    paths.IMPORTED.mkdir(parents=True, exist_ok=True)
    with build_install_lock("import Minecraft"):
        # The lock makes us the only importer: what is here is left over from
        # an import that was killed.
        staging = paths.IMPORTED / STAGING
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir()
        try:
            game = staging / "game"
            if source.is_dir():
                found = game_folder(source)
                if found is None:
                    raise BridgeError(
                        f"There is no {EXE} with an appxmanifest.xml in "
                        f"{source.name}.")
                check_gdk_folder(found, xodus.has_package_cache(found))
                copy_folder(found, game, Progress())
            elif suffix == ".zip":
                extract_zip(source, game, Progress())
            elif msixvc.read_package(source).test_encrypted:
                # Encrypted with the GDK's development key: there is no Store
                # licence for it, so it is unpacked here.
                key = test_key(staging, find_key)
                require_space(staging, int(source.stat().st_size * 2.1))
                msixvc.extract(source, key, game, staging, Progress())
            else:
                require_space(staging, int(source.stat().st_size * 1.15))
                # A plain name: the path is handed over as a file:// address.
                link = staging / "package.msixvc"
                link.symlink_to(source)
                try:
                    xodus.install([f"file://{link}"], game,
                                  Progress(Cancelled))
                except xodus.XodusError as exc:
                    if "ContentIdNotInCatalog" not in str(exc):
                        raise
                    raise BridgeError(
                        "This package is not in the Microsoft Store's "
                        "catalogue and does not use the GDK test key, so "
                        "there is no key to unpack it with here. "
                        "Extract it on Windows and import the folder "
                        "instead.") from exc
            root = game_folder(game)
            if root is None:
                raise BridgeError(f"No complete game was found in "
                                  f"{source.name}.")
            check_gdk_folder(root, xodus.has_package_cache(root))
            version = games.mc_version_str(root) or source.stem
            assertions_off = disable_assertions(root / EXE)
            (root / METADATA).write_text(json.dumps({
                "version": version, "source": source.name,
                "edition": "preview" if is_preview(root) else "release",
                "assertions_off": assertions_off,
                "imported_at": int(time.time())}), encoding="utf-8")
            root.rename(unique_folder(paths.IMPORTED, version))
        finally:
            shutil.rmtree(staging, ignore_errors=True)


def cmd_launch(root, *target):
    from bol import games, gamesetup, prefix, util, xodus
    # Before anything is changed: selecting another version under a running
    # game would swap its files.
    if prefix._mc_running():
        raise BridgeError("Minecraft is already running. Close it before "
                          "starting another version.")
    if len(target) == 2:
        edition_id, version = target
        folder = games.version_dir(edition_id, version)
        if version not in games.installed_versions(edition_id):
            raise BridgeError(f"{version} is not completely installed. "
                              "Remove it and download it again.")
        gamesetup.setup_or_join(xodus.edition(edition_id), version,
                                Progress())
    else:
        folder = imported_folder(target[0])
        if prefix.shared_assets_holder():
            # Something is downloading; the engine is there already.
            games.use_game_dir(folder)
        else:
            gamesetup.do_setup(game_dir=folder, progress=Progress())
    selected = Path(util.load_settings().get("game_dir") or "/").resolve()
    if not selected.is_relative_to(folder.resolve()):
        raise BridgeError("BedrockOnLinux could not select this version.")
    emit("launching")
    sys.stderr.flush()
    command = paths.bol_command(root, "play")
    os.execv(command[0], command)


def cmd_remove(*target):
    from bol import games, instances, util
    if len(target) == 2:
        games.remove_build(games.version_dir(*target))
        return
    folder = imported_folder(target[0])
    if instances.game_dir_in_use(folder):
        raise BridgeError("This version is running. Close Minecraft first.")
    settings = util.load_settings()
    selected = settings.get("game_dir")
    # The name goes first, so a removal cut short never lists half a game.
    (folder / METADATA).unlink()
    shutil.rmtree(folder)
    if selected and Path(selected).resolve() == folder:
        # BedrockOnLinux would otherwise try to start a folder that is gone.
        from bol.config import CONTENT
        if CONTENT.is_symlink():
            CONTENT.unlink()
        settings.pop("game_dir", None)
        util.save_settings(settings)


# --------------------------------------------------------------------- main


def _on_terminate(_signum, _frame):
    if _cancelled.is_set():
        return
    _cancelled.set()

    def stop_download():
        # On a thread: the main one may hold the lock this needs. Repeated,
        # because the download may be between two of its stages.
        from bol import xodus
        while True:
            xodus.cancel_download()
            time.sleep(0.5)

    threading.Thread(target=stop_download, daemon=True).start()


def main(argv=None):
    global _events
    argv = list(sys.argv[1:] if argv is None else argv)
    root, command, args = argv[0], argv[1], argv[2:]
    # Keep the real stdout for events (not inherited by child processes) and
    # send everything else that prints to the log.
    _events = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    sys.path.insert(0, root)
    try:
        from bol import log, proxy, util, xodus
        from bol.log import BolError, Cancelled
        util.refuse_sudo()
        util._ensure_xdg_storage()
        util.use_system_certificates()
        proxy.apply()
        log._LOG_SINK = lambda line: emit(
            "message", level=line[:2], text=line[3:])
    except Exception as exc:  # noqa: BLE001
        emit("error", code="bol",
             message=f"BedrockOnLinux could not be loaded: {exc}")
        raise
    if command in ("install", "import"):
        signal.signal(signal.SIGTERM, _on_terminate)
    try:
        if command == "list":
            cmd_list("--refresh" in args)
        elif command == "install":
            cmd_install(*args)
        elif command == "import":
            cmd_import(args[0], "--find-key" in args[1:])
        elif command == "launch":
            cmd_launch(root, *args)
        elif command == "add-key":
            cmd_add_key(*args)
        elif command == "remove":
            cmd_remove(*args)
        else:
            raise BridgeError(f"Unknown command: {command}")
    except (Cancelled, Stopped):
        emit("cancelled")
        return 3
    except xodus.NotSignedIn as exc:
        emit("error", code="signin", message=str(exc))
        return 1
    except KeyNeeded as exc:
        emit("error", code="key", message=str(exc))
        return 1
    except (BridgeError, BolError, msixvc.PackageError, OSError) as exc:
        if _cancelled.is_set():
            emit("cancelled")
            return 3
        print(f"error: {exc}", file=sys.stderr)
        emit("error", code="failed", message=str(exc))
        return 1
    except SystemExit as exc:
        emit("error", code="failed", message=str(exc.code or "Failed."))
        return 1
    emit("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
