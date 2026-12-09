"""Desktop launcher entrypoint for DataHarvest Pro (also used by PyInstaller Windows packaging)."""

from __future__ import annotations

import multiprocessing
import sys

from dataharvest.desktop.app import main


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main(sys.argv[1:]))
