"""USB tethering: finding the phone's adapter, the internet warning, the metric change and TetherWatcher."""
import ctypes
import socket
import threading

import pytest

from phonecam import tether
from phonecam.tether import (Adapter, TetheredPhone, TetherState, TetherWatcher, internet_index, phone_listening,
                             prefer_other_internet, tethered)

WIFI = Adapter("Intel(R) Wi-Fi 6 AX200 160MHz", 7, "192.168.1.20", "192.168.1.1", "192.168.1.1")
PHONE = Adapter("Remote NDIS based Internet Sharing Device", 23, "192.168.42.10", "192.168.42.129", "192.168.42.129")


@pytest.mark.parametrize("description", [
    "Remote NDIS based Internet Sharing Device", "Remote NDIS Compatible Device #2", "UsbNcm Host Device",
    "SAMSUNG Mobile USB Remote NDIS Network Device"])
def test_tethering_adapters_are_recognised(description):
    adapter = Adapter(description, 23, "10.1.2.3", "10.1.2.1", "")
    assert tethered([WIFI, adapter]) == [("10.1.2.1", 23)]


def test_phone_address_falls_back_to_the_dhcp_server():
    assert tethered([Adapter(PHONE.description, 23, "10.0.0.5", "0.0.0.0", "10.0.0.1")]) == [("10.0.0.1", 23)]
    assert tethered([Adapter(PHONE.description, 23, "10.0.0.5", "0.0.0.0", "")]) == []


def test_unplugged_and_ordinary_adapters_are_left_out():
    down = Adapter(PHONE.description, 23, "0.0.0.0", "0.0.0.0", "")
    assert tethered([WIFI, down, Adapter("Realtek USB GbE Family Controller", 9, "10.0.0.5", "10.0.0.1", "")]) == []


def test_internet_warning_only_when_another_adapter_could_carry_it():
    assert internet_index([WIFI, PHONE], (23,)) == 23
    assert internet_index([WIFI, PHONE], (7,)) is None
    assert internet_index([WIFI, PHONE], ()) is None
    assert internet_index([WIFI, PHONE], (7, 23)) == 23  # IPv4 on Wi-Fi, IPv6 through the phone
    assert internet_index([PHONE], (23,)) is None  # the phone is the only internet
    no_gateway = Adapter("VirtualBox Host-Only Ethernet Adapter", 4, "192.168.56.1", "0.0.0.0", "")
    assert internet_index([no_gateway, PHONE], (23,)) is None


@pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason="64-bit layout")
def test_adapter_info_has_windows_size():
    assert ctypes.sizeof(tether._IpAdapterInfo) == 704  # sizeof(IP_ADAPTER_INFO) on x64
    assert ctypes.sizeof(tether._SockaddrIn6) == 28  # sizeof(SOCKADDR_IN6)


def test_reading_this_pc_does_not_fail():
    assert all(isinstance(a, Adapter) for a in tether.adapters())
    assert all(index > 0 for index in tether.internet_routes())


def test_phone_listening():
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        assert phone_listening("127.0.0.1", port)
    assert not phone_listening("127.0.0.1", port)


def test_metric_change_command_and_refused_prompt():
    calls = []
    assert prefer_other_internet(23, lambda exe, args: calls.append((exe, args)) or 42)
    exe, args = calls[0]
    assert exe == "powershell.exe" and "-InterfaceIndex 23 " in args and "-InterfaceMetric 5000" in args
    assert "-InterfaceIndex 23 -AddressFamily IPv6 -IgnoreDefaultRoutes Enabled" in args
    assert "Remove-NetRoute -InterfaceIndex 23 -DestinationPrefix ::/0 " in args
    assert not prefer_other_internet(23, lambda *_: 5)  # SE_ERR_ACCESSDENIED: "No" in the UAC prompt
    with pytest.raises(ValueError):
        prefer_other_internet("23; calc", lambda *_: 42)


class Pc:
    """A PC whose adapters, route, phone and clock a test sets."""

    def __init__(self):
        self.adapters, self.best, self.open, self.now, self.asked, self.events = [WIFI], (7,), True, 100.0, [], []
        self.watcher = TetherWatcher(self.events.append, lambda: self.adapters, lambda: self.best, self.ask,
                                     poll_s=0.01, clock=lambda: self.now)

    def ask(self, host):
        self.asked.append(host)
        return self.open


def test_watcher_reports_plug_new_address_and_unplug():
    pc = Pc()
    pc.watcher._poll()
    assert pc.events == [] and pc.asked == []  # nothing tethered: nothing said, nobody asked

    pc.adapters, pc.best = [WIFI, PHONE], (23,)
    pc.watcher._poll()
    pc.watcher._poll()
    assert pc.events == [TetherState((TetheredPhone("192.168.42.129", 23, True),), 23)]

    pc.best = (7, 23)  # the metric was changed, but IPv6 still goes through the phone
    pc.watcher._poll()
    assert pc.events[-1].internet_index == 23

    pc.best = (7,)
    pc.watcher._poll()
    assert pc.events[-1].internet_index is None

    pc.adapters = [WIFI, Adapter(PHONE.description, 31, "10.9.8.7", "10.9.8.1", "10.9.8.1")]
    pc.watcher._poll()
    assert pc.events[-1] == TetherState((TetheredPhone("10.9.8.1", 31, True),))

    pc.adapters = [WIFI]
    pc.watcher._poll()
    assert pc.events[-1] == TetherState()


def test_watcher_asks_a_listening_phone_rarely_and_not_while_streaming():
    pc = Pc()
    pc.adapters, pc.open = [WIFI, PHONE], False
    pc.watcher._poll()
    pc.open = True
    pc.watcher._poll()  # closed is asked on every poll, so Start on the phone shows at once
    pc.watcher._poll()
    assert len(pc.asked) == 2 and pc.events[-1].phones[0].listening

    pc.now += tether.RECHECK_S
    pc.open = False
    pc.watcher.set_enabled(True, probe=False)
    pc.watcher._poll()
    assert len(pc.asked) == 2 and pc.events[-1].phones[0].listening
    pc.watcher.set_enabled(True)
    pc.watcher._poll()
    assert len(pc.asked) == 3 and not pc.events[-1].phones[0].listening


def test_watcher_asks_a_new_phone_while_connected_to_another():
    pc = Pc()
    pc.watcher.set_enabled(True, probe=False)  # streaming from, or reconnecting to, another phone
    pc.adapters = [WIFI, PHONE]
    pc.watcher._poll()
    pc.watcher._poll()
    assert pc.asked == ["192.168.42.129"] and pc.events[-1].phones[0].listening

    pc.adapters, pc.open = [WIFI], False
    pc.watcher._poll()
    pc.adapters = [WIFI, PHONE]  # back, with Pixe11 on the phone not started yet
    pc.watcher._poll()
    assert not pc.events[-1].phones[0].listening
    pc.open = True
    pc.watcher._poll()
    assert pc.events[-1].phones[0].listening


def test_watcher_thread_polls_while_enabled_and_stops(monkeypatch):
    monkeypatch.setattr(tether, "ENABLED", True)
    pc = Pc()
    pc.adapters = [WIFI, PHONE]
    seen = threading.Event()
    pc.watcher._on_change = lambda state: seen.set()
    pc.watcher.start()
    try:
        assert not seen.wait(0.1)  # not enabled yet
        pc.watcher.set_enabled(True)
        assert seen.wait(2)
    finally:
        thread = pc.watcher._thread
        pc.watcher.stop()
    assert not thread.is_alive()
