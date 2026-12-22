"""Tests for the packaged Windows one-click updater (`phonecam.installer`)."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

import pytest

from phonecam import installer
from phonecam.updates import Release


@pytest.fixture(autouse=True)
def _data_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(installer, "data_dir", lambda: tmp_path / "data")


def _fake_opener(chunks: list[bytes], total: int | None = None, called: list | None = None):
    class _Resp:
        def __init__(self):
            self._it = iter(chunks)
            self.headers = {} if total is None else {"Content-Length": str(total)}

        def read(self, _n: int = -1) -> bytes:
            return next(self._it, b"")

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    def opener(req, timeout=30):
        if called is not None:
            called.append((req.full_url, timeout))
        return _Resp()

    return opener


def _make_zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


def test_trusted_url(monkeypatch):
    monkeypatch.delenv("PIXE11_UPDATE_URL", raising=False)
    for host in ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"):
        assert installer.trusted_url(f"https://{host}/1elevenop/Pixe11/releases/download/v0.5.0/Pixe11.zip")
    assert not installer.trusted_url("http://github.com/1elevenop/Pixe11/Pixe11.zip")
    assert not installer.trusted_url("https://example.com/Pixe11.zip")

    monkeypatch.setenv("PIXE11_UPDATE_URL", "http://127.0.0.1:8000/latest.json")
    assert installer.trusted_url("http://127.0.0.1:8000/x.zip")
    assert not installer.trusted_url("http://example.com/x.zip")

    monkeypatch.delenv("PIXE11_UPDATE_URL")
    assert not installer.trusted_url("http://127.0.0.1:8000/x.zip")


def test_download_valid_and_skip_empty_sha(tmp_path):
    payload = b"hello " + b"world!"
    sha = hashlib.sha256(payload).hexdigest()
    url = "https://github.com/1elevenop/Pixe11/releases/download/v0.5.0/Pixe11-windows-x64.zip"

    dest = tmp_path / "dl" / "Pixe11.zip"
    progress = []
    rel = Release("0.5.0", "", "https://github.com/x", url, size=len(payload), sha256=sha)
    out = installer.download(rel, dest, progress=lambda d, t: progress.append((d, t)),
                             opener=_fake_opener([payload[:6], payload[6:]], total=len(payload)))
    assert out == dest
    assert dest.read_bytes() == payload
    assert not dest.with_name(dest.name + ".part").exists()
    assert progress[-1] == (len(payload), len(payload))

    dest2 = tmp_path / "dl" / "Pixe11-nosha.zip"
    rel_no_sha = Release("0.5.0", "", "https://github.com/x", url, size=len(payload), sha256="")
    installer.download(rel_no_sha, dest2, opener=_fake_opener([payload], total=len(payload)))
    assert dest2.read_bytes() == payload


def test_download_errors_and_cancel_leave_no_files(tmp_path):
    payload = b"zip-payload"
    sha = hashlib.sha256(payload).hexdigest()
    url = "https://objects.githubusercontent.com/Pixe11-windows-x64.zip"

    # Wrong sha256
    dest = tmp_path / "bad_sha.zip"
    rel = Release("0.5.0", "", "https://github.com/x", url, size=len(payload), sha256="0" * 64)
    with pytest.raises(installer.UpdateError):
        installer.download(rel, dest, opener=_fake_opener([payload], total=len(payload)))
    assert not dest.exists() and not dest.with_name(dest.name + ".part").exists()

    # Wrong size
    dest_size = tmp_path / "bad_size.zip"
    rel_size = Release("0.5.0", "", "https://github.com/x", url, size=len(payload) + 1, sha256=sha)
    with pytest.raises(installer.UpdateError):
        installer.download(rel_size, dest_size, opener=_fake_opener([payload], total=len(payload)))
    assert not dest_size.exists() and not dest_size.with_name(dest_size.name + ".part").exists()

    # Untrusted URL rejected before opener is called
    called = []
    dest_url = tmp_path / "untrusted.zip"
    rel_url = Release("0.5.0", "", "https://evil.example.com", "https://evil.example.com/x.zip",
                      size=len(payload), sha256=sha)
    with pytest.raises(installer.UpdateError):
        installer.download(rel_url, dest_url, opener=_fake_opener([payload], called=called))
    assert called == []
    assert not dest_url.exists() and not dest_url.with_name(dest_url.name + ".part").exists()

    # Cancelled before download
    ev = threading.Event()
    ev.set()
    dest_cancel = tmp_path / "cancelled.zip"
    rel_ok = Release("0.5.0", "", "https://github.com/x", url, size=len(payload), sha256=sha)
    with pytest.raises(installer.Cancelled):
        installer.download(rel_ok, dest_cancel, cancel=ev, opener=_fake_opener([payload], total=len(payload)))
    assert not dest_cancel.exists() and not dest_cancel.with_name(dest_cancel.name + ".part").exists()


def test_stage_nested_flat_and_cameras(tmp_path):
    folder = tmp_path / "apps" / "Pixe11"
    folder.mkdir(parents=True)
    dll_bytes = b"dll-v1"
    z = _make_zip(tmp_path / "rel.zip", {
        "Pixe11/Pixe11.exe": b"exe-bytes",
        "Pixe11/vcam/pixe11cam.dll": dll_bytes,
    })

    staged = installer.stage(z, folder, "0.5.0")
    assert staged.new_dir == folder.with_name("Pixe11.new-0.5.0")
    assert (staged.new_dir / "Pixe11.exe").read_bytes() == b"exe-bytes"
    assert not folder.with_name("Pixe11.unpack-0.5.0").exists()
    assert staged.cameras_changed is False
    # the release notes say when the cameras changed
    assert installer.stage(z, folder, "0.5.0", "## Cameras\n- Run **Install Cameras.cmd** again").cameras_changed

    flat = _make_zip(tmp_path / "flat.zip", {"Pixe11.exe": b"flat-exe"})
    staged_flat = installer.stage(flat, folder, "0.5.1")
    assert staged_flat.new_dir == folder.with_name("Pixe11.new-0.5.1")
    assert (staged_flat.new_dir / "Pixe11.exe").read_bytes() == b"flat-exe"


def test_stage_rejects_invalid_zips(tmp_path):
    folder = tmp_path / "apps" / "Pixe11"
    folder.mkdir(parents=True)

    no_exe = _make_zip(tmp_path / "no_exe.zip", {"Pixe11/readme.txt": b"hi"})
    with pytest.raises(installer.UpdateError):
        installer.stage(no_exe, folder, "0.5.0")

    traversal = _make_zip(tmp_path / "evil.zip", {"../evil.txt": b"boom"})
    with pytest.raises(installer.UpdateError):
        installer.stage(traversal, folder, "0.5.0")
    assert not (folder.parent / "evil.txt").exists()
    assert not (tmp_path / "evil.txt").exists()

    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(installer.UpdateError):
        installer.stage(bad, folder, "0.5.0")


def test_launch_swap_and_take_result(tmp_path):
    assert installer.take_result(current="0.5.0") is None

    folder = tmp_path / "apps" / "Pixe11"
    new_dir = tmp_path / "apps" / "Pixe11.new-0.5.0"
    staged = installer.Staged(new_dir=new_dir, cameras_changed=True)
    calls = []

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))

    installer.launch_swap(staged, folder, "0.5.0", pid=4321, popen=fake_popen)
    work = tmp_path / "data" / "update"
    script = work / "swap.ps1"
    pending = work / "pending.json"
    assert script.is_file() and "release-files.txt" in script.read_text(encoding="utf-8-sig")
    assert json.loads(pending.read_text(encoding="utf-8"))["version"] == "0.5.0"
    assert len(calls) == 1
    cmd = calls[0][0]
    for flag, val in (("-File", str(script)), ("-ProcessId", "4321"),
                      ("-App", str(folder)), ("-New", str(new_dir)),
                      ("-Old", str(folder.with_name(f"Pixe11.old-{installer.updates.__version__}")))):
        assert cmd[cmd.index(flag) + 1] == val

    assert installer.take_result(current="0.5.0") == installer.Result(
        ok=True, version="0.5.0", cameras_changed=True, detail="")
    assert not pending.exists()
    assert installer.take_result(current="0.5.0") is None

    installer.launch_swap(installer.Staged(new_dir=new_dir, cameras_changed=False), folder, "0.5.0",
                          pid=4321, popen=fake_popen)
    (work / "swap.log").write_text("11:59:59 starting\n12:00:00 failed: the Pixe11 folder is in use\n",
                                    encoding="utf-8-sig")
    assert installer.take_result(current="0.4.0") == installer.Result(
        ok=False, version="0.5.0", cameras_changed=False, detail="failed: the Pixe11 folder is in use")


def test_free_old_dir_never_returns_a_path_that_exists(tmp_path):
    folder = tmp_path / "Pixe11"
    assert installer.free_old_dir(folder, "0.5.0") == tmp_path / "Pixe11.old-0.5.0"
    (tmp_path / "Pixe11.old-0.5.0").mkdir()
    (tmp_path / "Pixe11.old-0.5.0-2").write_text("a file")
    assert installer.free_old_dir(folder, "0.5.0") == tmp_path / "Pixe11.old-0.5.0-3"


def test_take_result_reports_the_kept_folder(tmp_path):
    staged = installer.Staged(new_dir=tmp_path / "new", cameras_changed=False)
    installer.launch_swap(staged, tmp_path / "Pixe11", "0.5.0", pid=1, popen=lambda *a, **k: None)
    (tmp_path / "data" / "update" / "swap.log").write_text(
        "12:00:00 kept: C:\\x\n12:00:00 done\n", encoding="utf-8-sig")
    assert installer.take_result(current="0.5.0") == installer.Result(
        ok=True, version="0.5.0", cameras_changed=False, detail="", kept=r"C:\x")


# -- the real swap script, in Windows PowerShell, on a small app folder below tmp_path --------------------

VERSION = "0.5.1"
OWN_FILES = {r"My LUTs\wed [1] आ.cube": b"my lut", "logo.png": b"my logo"}
APP_NAME = "Pixe11 [1] आ"  # brackets and non-English letters in the app's own path


def files_in(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def make_app(folder: Path, version: str, listed: bool = True) -> dict[str, bytes]:
    """A small app folder; returns its program files."""
    files = {
        r"_internal\VERSION": version.encode(),
        r"_internal\lib [x]\data.bin": version.encode(),
        r"tools\install.ps1": version.encode(),
        f"only-{version}.txt": version.encode(),
    }
    for name, data in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    exe = folder / installer.EXE_NAME
    shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "hostname.exe", exe)
    files[installer.EXE_NAME] = exe.read_bytes()
    if listed:
        names = [*files, installer.RELEASE_FILES]
        (folder / installer.RELEASE_FILES).write_text("\n".join(names) + "\n", encoding="utf-8")
        files[installer.RELEASE_FILES] = (folder / installer.RELEASE_FILES).read_bytes()
    return files


class Swap:
    def __init__(self, tmp_path: Path, monkeypatch, listed: bool = True):
        monkeypatch.setattr(installer.updates, "__version__", VERSION)
        self.apps = tmp_path / "apps"
        self.app = self.apps / APP_NAME
        self.new = self.apps / f"{APP_NAME}.new-0.6.0"
        self.old = self.apps / f"{APP_NAME}.old-{VERSION}"
        self.log = tmp_path / "data" / "update" / "swap.log"
        self.old_files = make_app(self.app, VERSION, listed)
        self.new_files = make_app(self.new, "0.6.0")
        for name, data in OWN_FILES.items():
            (self.app / name).parent.mkdir(parents=True, exist_ok=True)
            (self.app / name).write_bytes(data)

    def run(self, *extra: str) -> int:
        calls = []
        ended = subprocess.Popen(["cmd", "/c", "exit"])
        ended.wait()
        installer.launch_swap(installer.Staged(self.new, False), self.app, "0.6.0", pid=ended.pid,
                              popen=lambda args, **kw: calls.append((args, kw)))
        args, kw = calls[0]
        env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}  # pytest may run in pwsh
        return subprocess.run([*args, *extra], cwd=kw["cwd"], env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=120).returncode

    def log_text(self) -> str:
        return self.log.read_text(encoding="utf-8-sig")

    def folders(self) -> list[str]:
        return sorted(p.name for p in self.apps.iterdir())


needs_powershell = pytest.mark.skipif(sys.platform != "win32", reason="the swap script is Windows PowerShell")


@needs_powershell
def test_swap_keeps_own_files(tmp_path, monkeypatch):
    s = Swap(tmp_path, monkeypatch)
    assert s.run() == 0
    assert files_in(s.app) == {**s.new_files, **OWN_FILES}
    assert s.folders() == [APP_NAME]
    assert "kept:" not in s.log_text() and "not started:" not in s.log_text()


@needs_powershell
def test_swap_keeps_old_copy_with_own_files_inside(tmp_path, monkeypatch):
    s = Swap(tmp_path, monkeypatch)
    (s.app / "tools" / "mine.ps1").write_bytes(b"my script")
    (s.app / "_internal" / "mine [2].txt").write_bytes(b"mine")
    assert s.run() == 0
    assert (s.old / "tools" / "mine.ps1").read_bytes() == b"my script"
    assert (s.old / "_internal" / "mine [2].txt").read_bytes() == b"mine"
    assert files_in(s.app) == {**s.new_files, **OWN_FILES}
    assert f"kept: {s.old}" in s.log_text()
    assert installer.take_result(current="0.6.0").kept == str(s.old)


@needs_powershell
def test_swap_without_a_list_keeps_the_old_copy(tmp_path, monkeypatch):
    s = Swap(tmp_path, monkeypatch, listed=False)
    assert s.run() == 0
    # an entry the new release doesn't have stays put: with no list, nothing says it is Pixe11's
    stays = f"only-{VERSION}.txt"
    assert files_in(s.app) == {**s.new_files, **OWN_FILES, stays: s.old_files[stays]}
    assert files_in(s.old) == {k: v for k, v in s.old_files.items() if k != stays}
    assert f"kept: {s.old}" in s.log_text()


@needs_powershell
def test_swap_rolls_back_when_a_file_is_locked(tmp_path, monkeypatch):
    s = Swap(tmp_path, monkeypatch)
    with open(s.app / "tools" / "install.ps1", "rb"):
        assert s.run("-Retries", "1") == 1
    assert files_in(s.app) == {**s.old_files, **OWN_FILES}
    assert files_in(s.new) == s.new_files
    assert not s.old.exists()
    assert "failed:" in s.log_text() and "not started:" not in s.log_text()


@needs_powershell
def test_existing_old_folder_is_not_touched(tmp_path, monkeypatch):
    s = Swap(tmp_path, monkeypatch)
    s.old.mkdir()
    (s.old / "earlier.txt").write_bytes(b"earlier")
    assert installer.free_old_dir(s.app, VERSION) == s.apps / f"{APP_NAME}.old-{VERSION}-2"
    assert s.run() == 0
    assert files_in(s.old) == {"earlier.txt": b"earlier"}
    assert files_in(s.app) == {**s.new_files, **OWN_FILES}
    assert s.folders() == [APP_NAME, s.old.name]


@needs_powershell
def test_swap_keeps_the_old_copy_with_a_link_inside(tmp_path, monkeypatch):
    s = Swap(tmp_path, monkeypatch)
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "precious.txt").write_bytes(b"precious")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(s.app / "tools" / "link"), str(target)],
                   check=True, capture_output=True)
    assert s.run() == 0
    assert files_in(target) == {"precious.txt": b"precious"}
    assert (s.old / "tools" / "link").exists()
    assert f"kept: {s.old}" in s.log_text()


def test_can_update_in_place_false_when_not_frozen(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert installer.app_dir() is None
    assert installer.can_update_in_place() is False
