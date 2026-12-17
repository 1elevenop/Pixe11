"""Tests for the packaged Windows one-click updater (`phonecam.installer`)."""
import hashlib
import json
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
    url = "https://github.com/1elevenop/Pixe11/releases/download/v0.5.0/Pixe11-windows.zip"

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
    url = "https://objects.githubusercontent.com/Pixe11-windows.zip"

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

    missing_cams = tmp_path / "missing-cams"
    staged = installer.stage(z, folder, "0.5.0", installed_cameras=missing_cams)
    assert staged.new_dir == folder.with_name("Pixe11.new-0.5.0")
    assert (staged.new_dir / "Pixe11.exe").read_bytes() == b"exe-bytes"
    assert not folder.with_name("Pixe11.unpack-0.5.0").exists()
    assert staged.cameras_changed is False

    cams = tmp_path / "cams"
    (cams / "vcam").mkdir(parents=True)
    (cams / "vcam" / "pixe11cam.dll").write_bytes(dll_bytes)
    assert installer.stage(z, folder, "0.5.0", installed_cameras=cams).cameras_changed is False

    (cams / "vcam" / "pixe11cam.dll").write_bytes(b"dll-old")
    assert installer.stage(z, folder, "0.5.0", installed_cameras=cams).cameras_changed is True

    flat = _make_zip(tmp_path / "flat.zip", {"Pixe11.exe": b"flat-exe"})
    staged_flat = installer.stage(flat, folder, "0.5.1", installed_cameras=missing_cams)
    assert staged_flat.new_dir == folder.with_name("Pixe11.new-0.5.1")
    assert (staged_flat.new_dir / "Pixe11.exe").read_bytes() == b"flat-exe"


def test_stage_rejects_invalid_zips(tmp_path):
    folder = tmp_path / "apps" / "Pixe11"
    folder.mkdir(parents=True)
    cams = tmp_path / "missing-cams"

    no_exe = _make_zip(tmp_path / "no_exe.zip", {"Pixe11/readme.txt": b"hi"})
    with pytest.raises(installer.UpdateError):
        installer.stage(no_exe, folder, "0.5.0", installed_cameras=cams)

    traversal = _make_zip(tmp_path / "evil.zip", {"../evil.txt": b"boom"})
    with pytest.raises(installer.UpdateError):
        installer.stage(traversal, folder, "0.5.0", installed_cameras=cams)
    assert not (folder.parent / "evil.txt").exists()
    assert not (tmp_path / "evil.txt").exists()

    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(installer.UpdateError):
        installer.stage(bad, folder, "0.5.0", installed_cameras=cams)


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
    assert script.is_file() and "Rename-Item" in script.read_text(encoding="utf-8-sig")
    assert json.loads(pending.read_text(encoding="utf-8"))["version"] == "0.5.0"
    assert len(calls) == 1
    cmd = calls[0][0]
    for flag, val in (("-File", str(script)), ("-ProcessId", "4321"),
                      ("-App", str(folder)), ("-New", str(new_dir))):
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


def test_can_update_in_place_false_when_not_frozen(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert installer.app_dir() is None
    assert installer.can_update_in_place() is False
