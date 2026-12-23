from types import SimpleNamespace
import pytest
import socket
import threading

from zeroconf import ServiceInfo, Zeroconf

from phonecam.discovery import FoundPhone, PhoneBrowser

TYPE = "_phonecam._tcp.local."


def _service(name: str, port: int = 4747) -> ServiceInfo:
    return ServiceInfo(
        TYPE,
        f"{name}.{TYPE}",
        port=port,
        addresses=[socket.inet_aton("127.0.0.1")],
        server=f"{name.replace(' ', '-')}.local.",
    )


def test_finds_registered_service_and_reports_removal():
    changes: list[list[FoundPhone]] = []
    found = threading.Event()
    gone = threading.Event()

    test_phone = FoundPhone("Test", "127.0.0.1", 4747)

    def on_change(phones: list[FoundPhone]) -> None:
        # a real PhoneCam phone on the LAN may show up too: only track the test service
        changes.append(phones)
        if test_phone in phones:
            found.set()
        elif found.is_set():
            gone.set()

    registrar = Zeroconf(interfaces=["127.0.0.1"])
    browser = PhoneBrowser(on_change)
    info = _service("Test")
    try:
        browser.start()
        registrar.register_service(info)
        assert found.wait(5), f"no phone found, saw {changes}"
        registrar.unregister_service(info)
        assert gone.wait(5), f"removal not reported, saw {changes}"
    finally:
        browser.stop()
        browser.stop()  # idempotent
        registrar.close()


class _Info:
    properties = {}
    def __init__(self, addresses: list[str], port: int = 4747) -> None:
        self._addresses = addresses
        self.port = port

    def parsed_addresses(self) -> list[str]:
        return self._addresses


class _FakeZc:
    """Stands in for Zeroconf; get_service_info replays scripted results."""

    def __init__(self, results, gate: threading.Event | None = None) -> None:
        self.results = list(results)
        self.calls = 0
        self.gate = gate

    def get_service_info(self, type_, name, timeout=3000):
        self.calls += 1
        if self.gate is not None:
            self.gate.wait(5)
        return self.results.pop(0) if self.results else None


NAME = f"Late.{TYPE}"


def test_failed_resolve_is_retried_until_address_arrives():
    seen: list[list[FoundPhone]] = []
    browser = PhoneBrowser(seen.append)
    browser.RETRY_DELAY_S = 0.01
    zc = _FakeZc([None, _Info([]), _Info(["::1", "192.168.1.9"])])
    browser.add_service(zc, TYPE, NAME)
    assert zc.calls == 3
    assert seen == [[FoundPhone("Late", "192.168.1.9", 4747)]]


def test_gives_up_after_three_attempts_without_notifying():
    seen: list[list[FoundPhone]] = []
    browser = PhoneBrowser(seen.append)
    browser.RETRY_DELAY_S = 0.01
    zc = _FakeZc([])
    browser.add_service(zc, TYPE, NAME)
    assert zc.calls == 3
    assert seen == []


def test_no_on_change_after_stop_even_if_resolve_in_flight():
    seen: list[list[FoundPhone]] = []
    gate = threading.Event()
    browser = PhoneBrowser(seen.append)
    zc = _FakeZc([_Info(["192.168.1.9"])], gate=gate)
    worker = threading.Thread(target=browser.add_service, args=(zc, TYPE, NAME))
    worker.start()
    browser.stop()
    gate.set()
    worker.join(5)
    assert not worker.is_alive()
    assert seen == []


def test_stop_is_safe_from_inside_on_change():
    done = threading.Event()
    errors: list[BaseException] = []
    registrar = Zeroconf(interfaces=["127.0.0.1"])
    info = _service("Reentrant")

    def on_change(phones: list[FoundPhone]) -> None:
        try:
            browser.stop()
        except BaseException as e:  # noqa: BLE001
            errors.append(e)
        done.set()

    browser = PhoneBrowser(on_change)
    try:
        browser.start()
        registrar.register_service(info)
        assert done.wait(5)
        assert errors == []
    finally:
        browser.stop()
        registrar.close()


@pytest.mark.parametrize("properties, tls", [({b"tls": b"1"}, True), ({}, False), (None, False), ({b"tls": None}, False)])
def test_the_tls_mark(properties, tls):
    info = SimpleNamespace(port=4747, properties=properties, parsed_addresses=lambda: ["10.0.0.5"])
    seen = []
    browser = PhoneBrowser(seen.append)
    browser.add_service(SimpleNamespace(get_service_info=lambda *_a, **_k: info), "_t.", "P._t.")
    assert seen == [[FoundPhone("P", "10.0.0.5", 4747, tls)]]
