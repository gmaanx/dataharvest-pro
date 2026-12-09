"""Desktop launcher entrypoint for DataHarvest Pro (also used by PyInstaller Windows packaging)."""

from __future__ import annotations

import mimetypes
import multiprocessing
import sys

# Avoid slow/fragile Windows HKEY_CLASSES_ROOT registry MIME scans during startup
try:
    mimetypes.init(files=[])
except Exception:
    mimetypes.inited = True

from dataharvest.desktop.app import main


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main(sys.argv[1:]))
