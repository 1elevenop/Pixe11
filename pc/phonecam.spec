# PyInstaller spec: `uv run pyinstaller phonecam.spec` -> dist/PhoneCam/PhoneCam.exe
#
# One-folder build (starts faster than one-file, which unpacks ~150 MB to %TEMP% on every launch),
# windowed (no console; logs go to %LOCALAPPDATA%/PhoneCam/phonecam.log). Ship the whole
# dist/PhoneCam folder.
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

hiddenimports = (
    collect_submodules("zeroconf")      # Cython modules imported from compiled code
    + collect_submodules("pyvirtualcam")  # _native_windows_obs is imported inside a function
)
binaries = collect_dynamic_libs("pyvirtualcam")
datas = collect_data_files("pyvirtualcam") + [("phonecam/fonts", "phonecam/fonts")]  # Geist TTFs + OFL licence

a = Analysis(
    ["phonecam_launcher.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtWebEngineCore",
              "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtPdf"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PhoneCam",
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="PhoneCam", upx=False)
