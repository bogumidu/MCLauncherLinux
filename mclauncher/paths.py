# SPDX-License-Identifier: GPL-3.0-only
"""Where things live, the launcher's own settings, and finding BedrockOnLinux."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import VERSION


def _xdg(variable, fallback):
    value = os.environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else Path.home() / fallback


DATA = _xdg("XDG_DATA_HOME", ".local/share") / "mclauncher-linux"
IMPORTED = DATA / "imported"
LOGS = DATA / "logs"
KEY = DATA / "keys" / "33ec8436-5a0e-4f0d-b1ce-3f29c3955039.cik"
SETTINGS = DATA / "settings.json"
BOL_ENV = "MCLAUNCHER_BOL"


def version():
    """The release's version, or what git makes of it in a clone."""
    repo = Path(__file__).resolve().parent.parent
    if (repo / ".git").exists():
        try:
            return subprocess.run(
                ["git", "-C", str(repo), "describe", "--tags", "--match",
                 "[0-9]*.[0-9]*.[0-9]*"], capture_output=True, text=True,
                timeout=5, check=True).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return VERSION


def load_settings():
    try:
        value = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def save_settings(settings):
    DATA.mkdir(parents=True, exist_ok=True)
    staged = SETTINGS.with_suffix(".tmp")
    staged.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    staged.replace(SETTINGS)


def bol_root_in(folder):
    """The folder holding the ``bol`` package in or below ``folder``, or None.

    Accepts a source checkout, /usr, and an extracted AppImage.
    """
    folder = Path(folder).expanduser()
    for sub in ("", "lib/bedrock-on-linux", "usr/lib/bedrock-on-linux"):
        candidate = folder / sub
        if (candidate / "bol" / "games.py").is_file():
            return candidate.resolve()
    return None


def find_bol(settings=None):
    """The BedrockOnLinux install to use, or None when there is none.

    A folder the user named wins; if it is wrong nothing else is guessed.
    """
    settings = load_settings() if settings is None else settings
    chosen = os.environ.get(BOL_ENV) or settings.get("bol_path")
    if chosen:
        return bol_root_in(chosen)
    places = []
    command = shutil.which("bedrock-on-linux")
    if command:
        folder = Path(command).resolve().parent
        places += [folder, folder.parent]
    places += [Path("/usr"), Path("/usr/local")]
    return next(filter(None, map(bol_root_in, places)), None)


def bol_command(root, *args):
    """The command line that runs BedrockOnLinux's own CLI from ``root``."""
    script = Path(root) / "bedrock-on-linux"
    if script.is_file():
        return [sys.executable, str(script), *args]
    code = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
            "from bol.__main__ import main; main()")
    return [sys.executable, "-c", code, str(root), *args]
