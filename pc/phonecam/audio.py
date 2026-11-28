"""Audio output: jitter buffer plus playback into the VB-Cable virtual mic."""
from __future__ import annotations

import logging
import threading

import sounddevice as sd

log = logging.getLogger("phonecam.audio")

RATE = 48000
BYTES_PER_FRAME = 2  # mono s16le
BLOCK_FRAMES = 480  # 10 ms
VBCABLE_MISSING = "VB-Cable not found: install VB-Audio Virtual Cable to use the phone microphone"


class JitterBuffer:
    """Thread-safe PCM FIFO: silence until `target_ms` buffered, drops oldest past `max_ms`."""

    def __init__(self, target_ms: int = 40, max_ms: int = 200, rate: int = RATE):
        self._bytes_per_ms = rate * BYTES_PER_FRAME // 1000
        self._target = target_ms * self._bytes_per_ms
        self._max = max_ms * self._bytes_per_ms
        self._buf = bytearray()
        self._playing = False
        self._lock = threading.Lock()

    @property
    def buffered_ms(self) -> float:
        with self._lock:
            return len(self._buf) / self._bytes_per_ms

    def push(self, pcm: bytes) -> None:
        with self._lock:
            self._buf += pcm
            excess = len(self._buf) - self._max
            if excess > 0:
                del self._buf[:excess + (excess & 1)]  # keep sample alignment
            if not self._playing and len(self._buf) >= self._target:
                self._playing = True

    def pull(self, n_frames: int) -> bytes:
        n = n_frames * BYTES_PER_FRAME
        with self._lock:
            if not self._playing:
                return bytes(n)
            out = bytes(self._buf[:n])
            del self._buf[:n]
            if len(out) < n:  # underrun: pad and refill before resuming
                self._playing = False
                out += bytes(n - len(out))
            return out


def find_output_device(substr: str = "CABLE Input") -> int | None:
    """Index of the output device whose name contains `substr` (WASAPI preferred)."""
    needle = substr.lower()
    matches = [
        (i, d) for i, d in enumerate(sd.query_devices())
        if d["max_output_channels"] > 0 and needle in d["name"].lower()
    ]
    if not matches:
        return None
    if len(matches) > 1:
        apis = sd.query_hostapis()
        for i, d in matches:
            if "wasapi" in apis[d["hostapi"]]["name"].lower():
                return i
    return matches[0][0]


class AudioOut:
    def __init__(self, device_substr: str = "CABLE Input"):
        self._substr = device_substr
        self._jitter = JitterBuffer()
        self._stream = None
        self.error: str = ""

    def start(self) -> bool:
        self.error = ""
        idx = find_output_device(self._substr)
        if idx is None:
            self.error = VBCABLE_MISSING
            log.warning(self.error)
            return False
        try:
            stream = sd.RawOutputStream(
                samplerate=RATE, channels=1, dtype="int16", device=idx,
                blocksize=BLOCK_FRAMES, latency="low", callback=self._callback,
            )
            stream.start()
        except Exception as exc:
            self.error = str(exc)
            log.warning("could not open audio output: %s", exc)
            return False
        self._stream = stream
        log.info("audio output started on device %d", idx)
        return True

    def _callback(self, outdata, frames, time_info, status) -> None:
        if status:
            log.debug("audio status: %s", status)
        outdata[:] = self._jitter.pull(frames)

    def push(self, pcm: bytes) -> None:
        self._jitter.push(pcm)

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        try:
            stream.stop()
            stream.close()
        except Exception:
            log.exception("error closing audio stream")
