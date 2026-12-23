# PyInstaller spec: `uv run pyinstaller phonecam.spec` -> dist/Pixe11/Pixe11.exe
#
# One-folder build (starts faster than one-file, which unpacks ~150 MB to %TEMP% on every launch),
# windowed (no console; logs go to %LOCALAPPDATA%/Pixe11/pixe11.log). Ship the whole
# dist/Pixe11 folder. The Pixe11 cameras (DirectShow, and the Windows camera on Windows 11) are
# installed separately with tools/install_vcam.ps1; vcam.py reaches both through ctypes, so nothing extra is bundled.
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

hiddenimports = collect_submodules("zeroconf")  # Cython modules imported from compiled code
binaries = []
datas = [("phonecam/fonts", "phonecam/fonts"),   # Geist TTFs + OFL licence
         ("phonecam/assets", "phonecam/assets"),  # Pixe11 logo
         ("../VERSION", "."),                     # the app version (phonecam/version.py)
         ("../LICENSE", "."),                     # licences: see THIRD-PARTY-NOTICES.md
         ("../THIRD-PARTY-NOTICES.md", "."),
         ("../licenses", "licenses")]
for dist in ("av", "numpy", "PySide6", "shiboken6", "sounddevice", "zeroconf", "ifaddr", "cffi", "pycparser",
             "onnxruntime-directml", "segno"):
    datas += copy_metadata(dist)  # each package's *.dist-info, licence files included
# ONNX Runtime (the Depth effect): its DLLs (onnxruntime.dll, DirectML.dll, onnxruntime_providers_shared.dll) come
# with PyInstaller's own onnxruntime hook; its licence and third-party notices live in the package, not the dist-info.
datas += collect_data_files("onnxruntime", includes=["LICENSE", "ThirdPartyNotices.txt", "Privacy.md"])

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
    name="Pixe11",
    icon="phonecam/assets/pixe11.ico",
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Pixe11", upx=False)
