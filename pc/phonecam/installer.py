"""One-click update of the packaged PC app: download the release zip, check it, swap the program files, restart.

The app can't replace its own files while it runs, so the swap is done by a small PowerShell script started
just before Pixe11 quits (`HELPER`). It waits for Pixe11 to end (if Pixe11 doesn't, it changes nothing), then
moves Pixe11's own entries one by one: each old one into `<app folder>.old-<version>`, each new one (unpacked
next to the app folder, so on the same drive) into its place. Pixe11's own entries are the ones in the new
release and in the old release's list (`RELEASE_FILES`). Anything else in the app folder never moves. The old
folder is deleted only when everything in it is on that list; otherwise it stays and `take_result` names it.
Then the script starts Pixe11 again. Settings (registry) and presets, models and adb (%LOCALAPPDATA%\\Pixe11)
live outside the app folder, so they stay.

The new version must have Pixe11.exe and `_internal` before the first move, and the app folder after the last
one: a virus scanner can remove a new file at any time. If one is missing, or a move fails, the script puts the
old entries back and starts the old version. If it can't put one back, the old folder stays with the rest of the
old files and `take_result` names it; Pixe11 starts then only if Pixe11.exe and `_internal` are both the old ones
again. If not, a message box of the script tells the user what to do.

`pending.json` in the data folder records what was started, and `swap.log` what the script did; the next start
reads both (`take_result`) to say whether the update went through. Nothing here touches Qt.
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
# The release notes say this when the camera DLLs changed (docs/releasing.md); comparing the DLLs themselves
# doesn't work, as every build of them differs (the compiler stamps each one).
CAMERAS_NOTE = "install cameras.cmd"
TRUSTED_HOSTS = ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com")
CHUNK = 1 << 20
# The files of a release, inside it (pc/tools/make_release.ps1 writes it): UTF-8, one path per line, with `\`.
RELEASE_FILES = r"_internal\release-files.txt"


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
    cameras_changed: bool  # the release notes ask to run Install cameras.cmd again


def stage(zip_path: Path, folder: Path, version: str, notes: str = "") -> Staged:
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
    return Staged(new_dir, CAMERAS_NOTE in notes.lower())


HELPER = r"""
param([int]$ProcessId, [string]$App, [string]$New, [string]$Old, [string]$Exe, [string]$Log, [int]$Retries = 30,
      [int]$WaitSeconds = 60, [switch]$Quiet)
$ErrorActionPreference = 'Stop'
function Note($t) {   # one line of the log, which take_result reads
    $t = $t -replace '[\r\n]+', ' '
    try { Add-Content -LiteralPath $Log -Value ("{0:HH:mm:ss} {1}" -f (Get-Date), $t) -Encoding utf8 } catch {}
}
# Not Start-Process: it reads [ ] in the working folder as wildcards.
function Start-App {
    Note 'starting'
    try {
        $i = New-Object Diagnostics.ProcessStartInfo
        $i.FileName = Join-Path $App $Exe
        $i.WorkingDirectory = $App
        [void][Diagnostics.Process]::Start($i)
    } catch { Note "not started: $($_.Exception.Message)" }
}
# A rename, for files and folders: an entry is always whole in one of the two places. Virus scanners and
# other programs hold files for a moment, so it tries again.
function Move-Entry($from, $to) {
    for ($i = 0; ; $i++) {
        try { [IO.Directory]::Move($from, $to); return }
        catch { if ($i -ge $Retries) { throw }; Start-Sleep -Seconds 1 }
    }
}
# A virus scanner can remove a new file at any time, so the script looks before the first move and after the last.
function Assert-Complete($folder) {
    if (-not (Test-Path -LiteralPath (Join-Path $folder $Exe) -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $folder '_internal') -PathType Container)) {
        throw 'the new version is not complete'
    }
}
# For when Pixe11 can't start and say it itself. The log comes first: the box waits for the user.
function Show-Message($text) {
    Note "telling the user: $text"
    if ($Quiet) { return }
    try { [void](New-Object -ComObject WScript.Shell).Popup($text, 0, 'Pixe11', 0x1030) }   # a warning, on top
    catch { Note "no message box: $($_.Exception.Message)" }
}
# Windows can move a folder while a program runs from it, so make sure that Pixe11 has ended.
$closed = $true
try {
    $p = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if ($p) { $closed = $p.WaitForExit($WaitSeconds * 1000) }
} catch { $closed = $false }
if (-not $closed) { Note 'failed: Pixe11 did not close'; exit 1 }
try {
    Get-Process adb -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -and $_.Path.StartsWith("$App\", [StringComparison]::OrdinalIgnoreCase) } |
        Stop-Process -Force
} catch {}
$listed = @{}
$done = New-Object System.Collections.Stack   # each move: from, to, the entry's name
$made = $false
try {
    Assert-Complete $New
    $list = Join-Path $App '_internal\release-files.txt'
    if (Test-Path -LiteralPath $list) {
        Get-Content -LiteralPath $list -Encoding utf8 | Where-Object { $_ } | ForEach-Object { $listed[$_] = 1 }
    }
    # _internal and the exe first, one after the other: Pixe11 starts only when both are from one version.
    $names = @('_internal', $Exe) + @(Get-ChildItem -LiteralPath $New -Force | ForEach-Object Name) +
             @($listed.Keys | ForEach-Object { $_.Split('\')[0] })
    $seen = @{}   # names compare without case, as Windows does
    [void](New-Item -ItemType Directory -Path $Old)   # an error when it exists
    $made = $true
    foreach ($n in $names) {
        if (-not $n -or $seen.ContainsKey($n)) { continue }
        $seen[$n] = 1
        $a = Join-Path $App $n; $o = Join-Path $Old $n; $w = Join-Path $New $n
        if (Test-Path -LiteralPath $a) { Move-Entry $a $o; $done.Push(@($a, $o, $n)) }
        if (Test-Path -LiteralPath $w) { Move-Entry $w $a; $done.Push(@($w, $a, $n)) }
    }
    Assert-Complete $App
} catch {
    $why = $_.Exception.Message
    $stuck = @()
    while ($done.Count) {
        $from, $to, $n = $done.Pop()
        try {
            # A new entry that is gone has nothing to put back, and leaves room for the old one.
            if ($from -eq (Join-Path $New $n) -and -not (Test-Path -LiteralPath $to)) { continue }
            Move-Entry $to $from
        } catch { $stuck += $n; Note "not put back: $to" }
    }
    if ($made) {
        try { [IO.Directory]::Delete($Old) } catch {}   # only when empty
        if ($stuck.Count -and (Test-Path -LiteralPath $Old)) { Note "kept: $Old" }
    }
    Note "failed: $why"
    if ($stuck -contains '_internal' -or $stuck -contains $Exe) {
        Note 'not started: parts of two versions'
        $where = if (Test-Path -LiteralPath $Old) { "Your old files are in $Old. " }
        Show-Message "The Pixe11 update did not finish. ${where}Download Pixe11 again and unzip it over $App."
    } else { Start-App }
    exit 1
}
# Keep the old folder unless everything in it is on the old release's list. A link, an empty folder that is
# not Pixe11's, or anything that can't be read, keeps it too.
try {
    $folders = @{}   # the folders of the listed files
    foreach ($f in $listed.Keys) { while ($f = [IO.Path]::GetDirectoryName($f)) { $folders[$f] = 1 } }
    $extra = @(Get-ChildItem -LiteralPath $Old -Recurse -Force | Where-Object {
        $known = if ($_.PSIsContainer) { $folders } else { $listed }
        ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        -not $known.ContainsKey($_.FullName.Substring($Old.Length + 1))
    }).Count -gt 0
} catch { $extra = $true }
if ($extra) { Note "kept: $Old" }
Note 'done'
# Before the start: the new Pixe11 reads the log at once.
if (-not $extra) {
    try {
        Remove-Item -LiteralPath $Old -Recurse -Force -ErrorAction SilentlyContinue
        $extra = Test-Path -LiteralPath $Old
    } catch { $extra = $true }
    if ($extra) { Note "kept: $Old" }
}
Start-App
Remove-Item -LiteralPath $New -Recurse -Force -ErrorAction SilentlyContinue
"""


def free_old_dir(folder: Path, version: str) -> Path:
    """Where the replaced program files go: `<folder>.old-<version>`, or `-2`, `-3`, ... if that exists."""
    old = folder.with_name(f"{folder.name}.old-{version}")
    n = 2
    while os.path.lexists(old):
        old = folder.with_name(f"{folder.name}.old-{version}-{n}")
        n += 1
    return old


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
    old = str(free_old_dir(folder, updates.__version__))
    _pending_file().write_text(json.dumps({"version": version, "from": updates.__version__, "old": old,
                                           "cameras_changed": staged.cameras_changed}), encoding="utf-8")
    # A hidden console of its own: PowerShell started with DETACHED_PROCESS (no console) exits at once, doing
    # nothing.
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    # Out of Pixe11's job object, if it is in one that kills its processes when Pixe11 ends (some launchers
    # use such jobs); a job that forbids breaking away refuses the flag, so try once without it.
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File",
            str(script), "-ProcessId", str(pid or os.getpid()), "-App", str(folder), "-New", str(staged.new_dir),
            "-Old", old, "-Exe", EXE_NAME, "-Log", str(log)]
    # cwd: not inside the app folder (Pixe11's own working directory when started by a double-click), which a
    # process sitting in it would keep from being moved.
    io = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
              cwd=str(work))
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
    detail: str  # why it failed, from the helper's log
    kept: str = ""  # the old program folder, when it still has files


def take_result(current: str = updates.__version__) -> Result | None:
    """What the last one-click update did, once (the record is removed); None when none was pending."""
    pending = _pending_file()
    try:
        data = json.loads(pending.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pending.unlink(missing_ok=True)
    version = str(data.get("version", ""))
    old = str(data.get("old", ""))
    try:
        lines = (pending.parent / "swap.log").read_text(encoding="utf-8-sig").strip().splitlines()
    except (OSError, ValueError):
        lines = []
    notes = [line.split(" ", 1)[-1] for line in lines]  # each line: the time, a space, the note
    failed = next((n for n in notes if n.startswith("failed:")), "")
    kept = next((n.removeprefix("kept: ") for n in notes if n.startswith("kept: ")), "")
    # Without a "failed:" line, an old folder that is still there means that the script was stopped early: before
    # "done" while it moved entries, after it while it deleted the folder.
    left = not failed and os.path.isdir(old)
    stopped = left and "done" not in notes
    if left and not kept:
        kept = old
    # Not the version alone: it comes from `_internal`, which may be the only new part.
    ok = version == current and not failed and not stopped
    detail = "it was stopped" if stopped else failed
    return Result(ok, version, bool(data.get("cameras_changed")), detail, kept)
