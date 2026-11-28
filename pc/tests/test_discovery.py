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

    def on_change(phones: list[FoundPhone]) -> None:
        changes.append(phones)
        if phones == [FoundPhone("Test", "127.0.0.1", 4747)]:
            found.set()
        elif found.is_set() and not phones:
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
