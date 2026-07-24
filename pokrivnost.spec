# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec za Pokrivnost - onedir build sa spakiranim Ghostscriptom.
#
# Build:  build_exe.bat   (ili:  pyinstaller --noconfirm pokrivnost.spec)
# Rezultat: dist\Pokrivnost\  (cijela mapa se kopira/zipa kolegama)

import os
from pathlib import Path

PROJ = Path(os.getcwd())

# Ghostscript se uzima iz lokalne instalacije; pakiraju se samo runtime mape
# (bin, lib, Resource, iccprofiles) - doc i examples se preskacu.
_GS_MOGUCE = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ghostscript",
    *sorted(Path(r"C:\Program Files\gs").glob("gs*")),
]
GS_ROOT = next((p for p in _GS_MOGUCE if (p / "bin" / "gswin64c.exe").is_file()), None)
if GS_ROOT is None:
    raise SystemExit("Ghostscript nije pronaden - ne mogu ga spakirati u .exe.")

gs_datoteke = []
for pod in ("bin", "lib", "Resource", "iccprofiles"):
    baza = GS_ROOT / pod
    for put in baza.rglob("*"):
        if put.is_file() and put.name not in ("gswin64.exe", "gsdll64.lib"):
            odrediste = "ghostscript/" + str(put.parent.relative_to(GS_ROOT)).replace("\\", "/")
            gs_datoteke.append((str(put), odrediste))

a = Analysis(
    [str(PROJ / "pokrivnost.py")],
    pathex=[str(PROJ)],
    binaries=[],
    datas=gs_datoteke,
    hiddenimports=["openpyxl", "PIL._tkinter_finder"],
    hookspath=[],
    excludes=["matplotlib", "pandas", "PyQt5", "PySide2", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Pokrivnost",
    console=False,
    icon=str(PROJ / "pokrivnost.ico") if (PROJ / "pokrivnost.ico").exists() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    name="Pokrivnost",
)
