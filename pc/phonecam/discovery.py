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
    tls: bool = False  # it says that it speaks TLS: only a hint for the list, anybody can send it


class PhoneBrowser(ServiceListener):
    """Browses for phones; calls `on_change(full_list)` from zeroconf's thread
    whenever the set of found phones changes.

    A failed or addressless resolve is retried (RESOLVE_ATTEMPTS total), since
    a phone's PTR record can arrive before its A record. After `stop()` returns
    no further `on_change` calls are made. `stop()` may be called from inside
    `on_change`: it then closes Zeroconf on a helper thread, because the browser
    thread cannot join itself."""

    RESOLVE_ATTEMPTS = 3
    RETRY_DELAY_S = 0.5

    def __init__(self, on_change: Callable[[list[FoundPhone]], None]) -> None:
        self._on_change = on_change
        self._lock = threading.Lock()
        self._phones: dict[str, FoundPhone] = {}
        self._zc: Zeroconf | None = None
        self._browser: ServiceBrowser | None = None
        self._stopped = threading.Event()

    def start(self) -> None:
        if self._zc is not None:
            return
        self._stopped.clear()
        self._zc = Zeroconf()
        self._browser = ServiceBrowser(self._zc, SERVICE_TYPE, self)

    def stop(self) -> None:
        self._stopped.set()
        browser, zc, self._browser, self._zc = self._browser, self._zc, None, None
        with self._lock:
            self._phones.clear()
        if zc is None:
            return
        if browser is threading.current_thread():
            threading.Thread(target=zc.close, daemon=True).start()
        else:
            zc.close()

    # ServiceListener -------------------------------------------------------
    def add_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        self._refresh(zc, type_, name)

    def update_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        self._refresh(zc, type_, name)

    def remove_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        if self._stopped.is_set():
            return
        with self._lock:
            if self._phones.pop(name, None) is None:
                return
            snapshot = self._snapshot()
        self._notify(snapshot)

    # internals -------------------------------------------------------------
    def _refresh(self, zc: Zeroconf, type_: str, name: str) -> None:
        phone_info = None
        for attempt in range(1, self.RESOLVE_ATTEMPTS + 1):
            if self._stopped.is_set():
                return
            info = zc.get_service_info(type_, name, timeout=RESOLVE_TIMEOUT_MS)
            addresses = info.parsed_addresses() if info is not None else []
            if addresses:
                phone_info = (info, addresses)
                break
            log.debug("resolve %s failed (attempt %d/%d)", name, attempt, self.RESOLVE_ATTEMPTS)
            if attempt < self.RESOLVE_ATTEMPTS and self._stopped.wait(self.RETRY_DELAY_S):
                return
        if phone_info is None:
            log.warning("giving up resolving %s after %d attempts", name, self.RESOLVE_ATTEMPTS)
            return
        info, addresses = phone_info
        host = next((a for a in addresses if "." in a), addresses[0])  # prefer IPv4
        suffix = "." + type_
        short = name[: -len(suffix)] if name.endswith(suffix) else name
        phone = FoundPhone(short, host, info.port, (info.properties or {}).get(b"tls") == b"1")
        with self._lock:
            if self._stopped.is_set() or self._phones.get(name) == phone:
                return
            self._phones[name] = phone
            snapshot = self._snapshot()
        self._notify(snapshot)

    def _snapshot(self) -> list[FoundPhone]:
        return sorted(self._phones.values(), key=lambda p: (p.name, p.host, p.port))

    def _notify(self, snapshot: list[FoundPhone]) -> None:
        if self._stopped.is_set():
            return
        try:
            self._on_change(snapshot)
        except Exception:
            log.exception("on_change callback failed")
