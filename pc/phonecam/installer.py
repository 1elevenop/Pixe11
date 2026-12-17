"""One-click update of the packaged PC app: download the release zip, check it, swap the app folder, restart.

A running exe can't replace its own folder, so the swap is done by a small PowerShell script started just
before Pixe11 quits (`HELPER`). It waits for Pixe11 to end, renames the app folder aside, renames the new
one (unpacked next to it, so on the same drive) into its place, starts Pixe11 again and deletes the old one.
If any rename fails it puts the old folder back. Settings (registry) and presets, models and adb
(%LOCALAPPDATA%\\Pixe11) live outside the app folder, so they stay.

`pending.json` in the data folder records what was started; the next start reads it (`take_result`) to say
whether the update went through. Nothing here touches Qt.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import updates
from .appdata import data_dir

EXE_NAME = "Pixe11.exe"
CAMERA_DLLS = ("vcam/pixe11cam.dll", "vcam/mf/pixe11mfcam.dll")
INSTALLED_CAMERAS = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Pixe11"
TRUSTED_HOSTS = ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com")
CHUNK = 1 << 20


class UpdateError(RuntimeError):
    pass


class Cancelled(UpdateError):
    pass


def app_dir() -> Path | None:
    """The packaged app's folder (the one holding Pixe11.exe); None when running from source."""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent


def can_update_in_place(folder: Path | None = None) -> bool:
    """True when the app is packaged and its folder's parent is writable (the new folder goes next to it)."""
    folder = folder or app_dir()
    if folder is None or Path(sys.executable).name.lower() != EXE_NAME.lower():
        return False
    probe = folder.parent / f".pixe11-write-test-{os.getpid()}"
    try:
        probe.mkdir()
        probe.rmdir()
        return True
    except OSError:
        return False


def trusted_url(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https" and parts.hostname in TRUSTED_HOSTS:
        return True
    override = os.environ.get("PIXE11_UPDATE_URL")  # a test server: its own host only
    return bool(override) and parts.hostname == urllib.parse.urlsplit(override).hostname


def download(release: updates.Release, dest: Path, progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None, opener=urllib.request.urlopen) -> Path:
    """Downloads the release zip to `dest` and checks its size and SHA-256 against GitHub's.

    Raises UpdateError (untrusted URL, size or hash mismatch), Cancelled, or OSError (network)."""
    if not trusted_url(release.download_url) or not release.download_url.endswith(".zip"):
        raise UpdateError("this release has no Windows zip from GitHub")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    digest = hashlib.sha256()
    done = 0
    req = urllib.request.Request(release.download_url, headers={"User-Agent": f"Pixe11/{updates.__version__}"})
    try:
        with opener(req, timeout=30) as resp, open(part, "wb") as f:
            total = release.size or int(resp.headers.get("Content-Length") or 0)
            while chunk := resp.read(CHUNK):
                if cancel is not None and cancel.is_set():
                    raise Cancelled("cancelled")
                f.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress is not None:
                    progress(done, total)
        if release.size and done != release.size:
            raise UpdateError(f"the download is {done} bytes, GitHub says {release.size}")
        if release.sha256 and digest.hexdigest() != release.sha256:
            raise UpdateError("the download doesn't match GitHub's checksum")
        os.replace(part, dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return dest


@dataclass(frozen=True)
class Staged:
    new_dir: Path          # the unpacked app folder, next to the current one
    cameras_changed: bool  # the zip's camera DLLs differ from the installed ones: run Install cameras.cmd


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_size == b.stat().st_size and a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def stage(zip_path: Path, folder: Path, version: str, installed_cameras: Path = INSTALLED_CAMERAS) -> Staged:
    """Unpacks the zip next to `folder` as `<folder>.new-<version>` and checks it holds Pixe11.exe."""
    new_dir = folder.with_name(f"{folder.name}.new-{version}")
    unpack = folder.with_name(f"{folder.name}.unpack-{version}")
    for d in (new_dir, unpack):
        shutil.rmtree(d, ignore_errors=True)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():  # no path may leave the unpack folder
                target = (unpack / info.filename).resolve()
                if not target.is_relative_to(unpack.resolve()):
                    raise UpdateError(f"unsafe path in the zip: {info.filename}")
            zf.extractall(unpack)
    except zipfile.BadZipFile as e:
        shutil.rmtree(unpack, ignore_errors=True)
        raise UpdateError("the download is not a zip") from e
    # The release zip has one top folder (Pixe11\); accept a flat zip too.
    root = unpack if (unpack / EXE_NAME).is_file() else next(
        (d for d in unpack.iterdir() if d.is_dir() and (d / EXE_NAME).is_file()), None)
    if root is None:
        shutil.rmtree(unpack, ignore_errors=True)
        raise UpdateError(f"the zip has no {EXE_NAME}")
    root.rename(new_dir)
    shutil.rmtree(unpack, ignore_errors=True)
    changed = installed_cameras.is_dir() and any(
        (new_dir / dll).is_file() and not _same_file(new_dir / dll, installed_cameras / dll) for dll in CAMERA_DLLS)
    return Staged(new_dir, changed)


HELPER = r"""
param([int]$ProcessId, [string]$App, [string]$New, [string]$Exe, [string]$Log)
$ErrorActionPreference = 'Stop'
function Note($t) { Add-Content -LiteralPath $Log -Value ("{0:HH:mm:ss} {1}" -f (Get-Date), $t) -Encoding utf8 }
try { Wait-Process -Id $ProcessId -Timeout 60 -ErrorAction SilentlyContinue } catch {}
Get-Process adb -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$App\*" } | Stop-Process -Force
$old = "$App.old"
if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old -Recurse -Force -ErrorAction SilentlyContinue }
$moved = $false
for ($i = 0; $i -lt 30 -and -not $moved; $i++) {
    try { Rename-Item -LiteralPath $App -NewName (Split-Path $old -Leaf); $moved = $true }
    catch { Start-Sleep -Milliseconds 1000 }
}
if (-not $moved) { Note "failed: the Pixe11 folder is in use"; Start-Process -FilePath (Join-Path $App $Exe); exit 1 }
try {
    Rename-Item -LiteralPath $New -NewName (Split-Path $App -Leaf)
} catch {
    Rename-Item -LiteralPath $old -NewName (Split-Path $App -Leaf)
    Note "failed: $($_.Exception.Message)"
    Start-Process -FilePath (Join-Path $App $Exe)
    exit 1
}
Note "done"
Start-Process -FilePath (Join-Path $App $Exe)
Start-Sleep -Seconds 3
Remove-Item -LiteralPath $old -Recurse -Force -ErrorAction SilentlyContinue
"""


def _pending_file() -> Path:
    return data_dir() / "update" / "pending.json"


def launch_swap(staged: Staged, folder: Path, version: str, pid: int | None = None,
                popen=subprocess.Popen) -> None:
    """Writes the helper and starts it detached; the caller then quits Pixe11 at once."""
    work = data_dir() / "update"
    work.mkdir(parents=True, exist_ok=True)
    script = work / "swap.ps1"
    script.write_text(HELPER, encoding="utf-8-sig")
    log = work / "swap.log"
    log.unlink(missing_ok=True)
    _pending_file().write_text(json.dumps({"version": version, "from": updates.__version__,
                                           "cameras_changed": staged.cameras_changed}), encoding="utf-8")
    # A hidden console of its own: PowerShell started with DETACHED_PROCESS (no console) exits at once, doing
    # nothing.
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    # Out of Pixe11's job object, if it is in one that kills its processes when Pixe11 ends (some launchers
    # use such jobs); a job that forbids breaking away refuses the flag, so try once without it.
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File",
            str(script), "-ProcessId", str(pid or os.getpid()), "-App", str(folder), "-New", str(staged.new_dir),
            "-Exe", EXE_NAME, "-Log", str(log)]
    io = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    try:
        popen(args, creationflags=flags | breakaway, **io)
    except OSError:
        if not breakaway:
            raise
        popen(args, creationflags=flags, **io)


@dataclass(frozen=True)
class Result:
    ok: bool
    version: str
    cameras_changed: bool
    detail: str  # the helper's last log line when it failed


def take_result(current: str = updates.__version__) -> Result | None:
    """What the last one-click update did, once (the record is removed); None when none was pending."""
    pending = _pending_file()
    try:
        data = json.loads(pending.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pending.unlink(missing_ok=True)
    version = str(data.get("version", ""))
    ok = version == current
    detail = ""
    if not ok:
        try:
            lines = (pending.parent / "swap.log").read_text(encoding="utf-8-sig").strip().splitlines()
            detail = lines[-1].split(" ", 1)[-1] if lines else ""
        except OSError:
            pass
    return Result(ok, version, bool(data.get("cameras_changed")), detail)
