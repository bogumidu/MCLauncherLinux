# SPDX-License-Identifier: GPL-3.0-only
"""Running bridge operations without blocking the window."""
import itertools
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import paths

BRIDGE = Path(__file__).with_name("bridge.py")
KEPT_LOGS = 20
_numbers = itertools.count(1)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def new_log(kind):
    paths.LOGS.mkdir(parents=True, exist_ok=True)
    old = sorted(paths.LOGS.glob("*.log"), key=lambda p: p.stat().st_mtime)
    for path in old[:-KEPT_LOGS]:
        path.unlink(missing_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return paths.LOGS / f"{stamp}-{os.getpid()}-{next(_numbers)}-{kind}.log"


def last_error(log):
    """The last error a finished process left in its log, or None."""
    try:
        text = Path(log).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in reversed(_ANSI.sub("", text[-200_000:]).splitlines()):
        if re.match(r"error:?\s", line):
            return line.split(None, 1)[1].strip()
    return None


class Job:
    """One process. ``on_event(dict)`` gets its events, ``on_exit(code)`` its
    end; both are called through ``dispatch``, i.e. on the UI thread."""

    def __init__(self, kind, command, on_event, on_exit, dispatch):
        self.kind = kind
        self.log = new_log(kind)
        self._on_event, self._on_exit = on_event, on_exit
        self._dispatch = dispatch
        with open(self.log, "wb") as log:
            # A session of its own: the game must survive this launcher and
            # a Ctrl+C in the terminal it was started from.
            self.process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=log, start_new_session=True)
        threading.Thread(target=self._read, daemon=True).start()

    @classmethod
    def bridge(cls, kind, root, args, on_event, on_exit, dispatch):
        return cls(kind, [sys.executable, str(BRIDGE), str(root), kind, *args],
                   on_event, on_exit, dispatch)

    def _read(self):
        for line in self.process.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                self._dispatch(self._on_event, event)
        self._dispatch(self._on_exit, self.process.wait())

    def cancel(self):
        if self.process.poll() is None:
            self.process.terminate()
