"""Builds the Windows portable DataHarvestPro.exe package and exports the application .ico file."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def generate_icon() -> Path:
    from PySide6.QtWidgets import QApplication
    from dataharvest.desktop.icons import export_brand_ico

    _app = QApplication.instance() or QApplication([])
    ico_path = PROJECT_ROOT / "assets" / "dataharvest.ico"
    export_brand_ico(ico_path)
    print(f"Generated Windows application icon: {ico_path}")
    return ico_path


def build_portable_exe(ico_path: Path) -> Path:
    pyinstaller_exe = Path(sys.executable).parent / "pyinstaller.exe"
    excludes = [
        "streamlit",
        "altair",
        "pydeck",
        "pandas",
        "pyarrow",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtPdf",
        "PySide6.Qt3DCore",
        "PySide6.QtQuick",
        "PySide6.QtQml",
        "pytest",
    ]
    cmd = [
        str(pyinstaller_exe),
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "DataHarvestPro",
        "--icon",
        str(ico_path),
        "--add-data",
        f"{PROJECT_ROOT / 'configs'};configs",
    ]
    for mod in excludes:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(PROJECT_ROOT / "run_desktop.py"))

    print("Running PyInstaller portable Windows build...")
    subprocess.run(cmd, cwd=str(PROJECT_ROOT), check=True)
    exe_path = PROJECT_ROOT / "dist" / "DataHarvestPro" / "DataHarvestPro.exe"
    if not exe_path.exists():
        raise RuntimeError(f"Expected packaged executable was not produced at {exe_path}")
    print(f"Built portable Windows package: {exe_path}")
    return exe_path


if __name__ == "__main__":
    ico = generate_icon()
    build_portable_exe(ico)
