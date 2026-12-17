"""USB cable mode: adb output parsing, adb discovery, UsbWatcher polling, and platform-tools download."""
import io
import zipfile

import pytest

from phonecam import usb
from phonecam.usb import UsbPhone, UsbWatcher, download_adb, find_adb, parse_devices, parse_forwards, serial_of


def test_parse_devices():
    out = (
        "* daemon not running; starting now at tcp:5037\n"
        "* daemon started successfully\n"
        "List of devices attached\n"
        "\n"
        "abc123                 device usb:1-2 product:begonia model:Redmi_Note_8_Pro device:begonia\n"
        "def456                 unauthorized usb:1-3\n"
        "ghi789                 no permissions (user in plugdev group); see [http://developer.android.com/tools/device.html]\n"
        "   \n"
    )
    assert parse_devices(out) == [
        ("abc123", "device", "Redmi Note 8 Pro"),
        ("def456", "unauthorized", ""),
        ("ghi789", "no permissions", ""),
    ]


def test_parse_forwards():
    out = (
        "abc123 tcp:52452 tcp:4747\n"
        "def456 tcp:52453 tcp:8080\n"
        "junk line\n"
        "ghi789 tcp:notaport tcp:4747\n"
        "jkl000 unix:foo tcp:4747\n"
    )
    assert parse_forwards(out) == {"abc123": 52452}


@pytest.mark.parametrize("address, want", [
    ("usb:abc", "abc"),
    ("  usb:abc  ", "abc"),
    ("usb:", None),
    (" usb: ", None),
    ("192.168.1.5:4747", None),
])
def test_serial_of(address, want):
    assert serial_of(address) == want


def _make_adb(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"exe")
    return str(path)


def test_find_adb_priority_and_missing(monkeypatch, tmp_path):
    own = tmp_path / "own"
    own.mkdir()
    monkeypatch.setattr(usb, "own_adb_dir", lambda: own)

    local = tmp_path / "local"
    sdk_adb = _make_adb(local / "Android" / "Sdk" / "platform-tools" / "adb.exe")
    home = tmp_path / "home"
    home_adb = _make_adb(home / "platform-tools" / "adb.exe")

    assert find_adb({"PATH": ""}) is None
    assert find_adb({"PATH": "", "LOCALAPPDATA": str(local)}) == sdk_adb
    assert find_adb({"PATH": "", "LOCALAPPDATA": str(local), "ANDROID_HOME": str(home)}) == home_adb

    own_adb = _make_adb(own / "adb.exe")
    assert find_adb({"PATH": "", "LOCALAPPDATA": str(local), "ANDROID_HOME": str(home)}) == own_adb


def test_usb_phone_ready_and_hint():
    ready = UsbPhone("s1", "Pixel", "device", 52452)
    assert ready.ready and ready.hint == ""

    unauth = UsbPhone("s2", "s2", "unauthorized", None)
    assert not unauth.ready and "Allow" in unauth.hint

    no_port = UsbPhone("s3", "Pixel", "device", None)
    assert not no_port.ready and no_port.hint == ""


class FakeAdb:
    def __init__(self, next_port=52452):
        self.device_list = []
        self.forward_map = {}
        self.forward_calls = []
        self.removed = []
        self.next_port = next_port

    def devices(self):
        return list(self.device_list)

    def forwards(self):
        return dict(self.forward_map)

    def forward(self, serial, local_port=0):
        self.forward_calls.append((serial, local_port))
        port = local_port or self.next_port
        self.forward_map[serial] = port
        return port

    def remove_forward(self, port):
        self.removed.append(port)


def test_usb_watcher_poll_replug_and_stop():
    adb = FakeAdb(next_port=52452)
    adb.device_list = [("s1", "device", "Redmi Note 8 Pro")]
    events = []
    watcher = UsbWatcher(events.append, adb_factory=lambda: adb)

    watcher._poll()
    assert adb.forward_calls == [("s1", 0)]
    assert watcher.port_for("s1") == 52452
    assert events == [[UsbPhone("s1", "Redmi Note 8 Pro", "device", 52452)]]

    # Nothing changed -> no duplicate callback and no extra forward().
    watcher._poll()
    assert len(events) == 1
    assert len(adb.forward_calls) == 1

    # Unplug, then replug with forwards() cleared -> forward() requests the remembered port.
    adb.device_list = []
    adb.forward_map = {}
    watcher._poll()
    assert events[-1] == []

    adb.device_list = [("s1", "device", "Redmi Note 8 Pro")]
    watcher._poll()
    assert adb.forward_calls[-1] == ("s1", 52452)
    assert watcher.port_for("s1") == 52452

    # Existing forward for another phone is reused without calling forward().
    adb.forward_map["s2"] = 53000
    adb.device_list.append(("s2", "device", "Pixel"))
    calls_before = len(adb.forward_calls)
    watcher._poll()
    assert len(adb.forward_calls) == calls_before
    assert watcher.port_for("s2") == 53000

    watcher.stop()
    assert sorted(adb.removed) == [52452, 53000]


def test_usb_watcher_missing_adb():
    events = []
    watcher = UsbWatcher(events.append, adb_factory=lambda: None)
    watcher._poll()
    assert watcher.adb_missing is True
    assert events == [[]]


def _zip_bytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_download_adb(monkeypatch, tmp_path):
    dest = tmp_path / "platform-tools"
    monkeypatch.setattr(usb, "own_adb_dir", lambda: dest)

    payload = _zip_bytes({"platform-tools/adb.exe": b"adb", "platform-tools/AdbWinApi.dll": b"dll"})
    path = download_adb(opener=lambda req, timeout: io.BytesIO(payload))
    assert path == dest / "adb.exe"
    assert path.name == "adb.exe"
    assert path.read_bytes() == b"adb"
    assert (dest / "AdbWinApi.dll").read_bytes() == b"dll"

    no_exe = _zip_bytes({"platform-tools/AdbWinApi.dll": b"dll"})
    with pytest.raises(ValueError):
        download_adb(opener=lambda req, timeout: io.BytesIO(no_exe))

    with pytest.raises(ValueError):
        download_adb(opener=lambda req, timeout: io.BytesIO(b"not a zip"))
