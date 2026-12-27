# SPDX-License-Identifier: GPL-3.0-only
import sys


def main():
    try:
        from .app import main as run
    except (ImportError, ValueError) as exc:
        sys.exit(f"MCLauncher Linux needs PyGObject, GTK 4 and libadwaita 1.5 "
                 f"or newer ({exc}). See README.md for the packages.")
    return run()


if __name__ == "__main__":
    sys.exit(main())
