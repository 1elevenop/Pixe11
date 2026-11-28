"""mDNS discovery of phones advertising `_phonecam._tcp`."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

SERVICE_TYPE = "_phonecam._tcp.local."
RESOLVE_TIMEOUT_MS = 3000

log = logging.getLogger("phonecam.discovery")


@dataclass(frozen=True)
class FoundPhone:
    name: str
    host: str
    port: int


class PhoneBrowser(ServiceListener):
    """Browses for phones; calls `on_change(full_list)` from zeroconf's thread
    whenever the set of found phones changes."""

    def __init__(self, on_change: Callable[[list[FoundPhone]], None]) -> None:
        self._on_change = on_change
        self._lock = threading.Lock()
        self._phones: dict[str, FoundPhone] = {}
        self._zc: Zeroconf | None = None
        self._browser: ServiceBrowser | None = None

    def start(self) -> None:
        if self._zc is not None:
            return
        self._zc = Zeroconf()
        self._browser = ServiceBrowser(self._zc, SERVICE_TYPE, self)

    def stop(self) -> None:
        zc, self._zc, self._browser = self._zc, None, None
        if zc is not None:
            zc.close()

    # ServiceListener -------------------------------------------------------
    def add_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        self._refresh(zc, type_, name)

    def update_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        self._refresh(zc, type_, name)

    def remove_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        with self._lock:
            if self._phones.pop(name, None) is None:
                return
            snapshot = self._snapshot()
        self._notify(snapshot)

    # internals -------------------------------------------------------------
    def _refresh(self, zc: Zeroconf, type_: str, name: str) -> None:
        info = zc.get_service_info(type_, name, timeout=RESOLVE_TIMEOUT_MS)
        if info is None:
            return
        addresses = info.parsed_addresses()
        if not addresses:
            return
        host = next((a for a in addresses if "." in a), addresses[0])  # prefer IPv4
        suffix = "." + type_
        short = name[: -len(suffix)] if name.endswith(suffix) else name
        phone = FoundPhone(short, host, info.port)
        with self._lock:
            if self._phones.get(name) == phone:
                return
            self._phones[name] = phone
            snapshot = self._snapshot()
        self._notify(snapshot)

    def _snapshot(self) -> list[FoundPhone]:
        return sorted(self._phones.values(), key=lambda p: (p.name, p.host, p.port))

    def _notify(self, snapshot: list[FoundPhone]) -> None:
        try:
            self._on_change(snapshot)
        except Exception:
            log.exception("on_change callback failed")
