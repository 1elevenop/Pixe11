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
    """Thread-safe PCM FIFO that holds playback latency near `target_ms`.

    - Silence until `target_ms` is buffered (and again after an underrun).
    - Burst: when a push takes the buffer above `high_ms` (the phone flushing its backlog after
      a Wi-Fi stall, which it never drops), the oldest audio is dropped down to `target_ms`, so
      latency recovers at once instead of staying at the high-water mark.
    - Clock drift (phone mic vs. output device, ~50-100 ppm): while the buffer sits more than
      `slack_ms` above the target, each pull drops one sample; more than `slack_ms` below it,
      each pull repeats one. That is at most 1 sample per 10 ms block, which is inaudible.
    """

    def __init__(self, target_ms: int = 40, high_ms: int = 80, slack_ms: int = 20, rate: int = RATE):
        self._bytes_per_ms = rate * BYTES_PER_FRAME // 1000
        self._target = target_ms * self._bytes_per_ms
        self._high = high_ms * self._bytes_per_ms
        self._slack = slack_ms * self._bytes_per_ms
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
            if len(self._buf) > self._high:
                excess = len(self._buf) - self._target
                del self._buf[:excess + (excess & 1)]  # keep sample alignment
            if not self._playing and len(self._buf) >= self._target:
                self._playing = True

    def pull(self, n_frames: int) -> bytes:
        n = n_frames * BYTES_PER_FRAME
        with self._lock:
            if not self._playing:
                return bytes(n)
            level = len(self._buf)
            if level >= n + BYTES_PER_FRAME:  # never adjust on the edge of an underrun
                if level > self._target + self._slack:
                    del self._buf[:BYTES_PER_FRAME]  # drop one sample
                elif level < self._target - self._slack:
                    out = bytes(self._buf[:n - BYTES_PER_FRAME])
                    del self._buf[:n - BYTES_PER_FRAME]
                    return out + out[-BYTES_PER_FRAME:]  # repeat one sample
            out = bytes(self._buf[:n])
            del self._buf[:n]
            if len(out) < n:  # underrun: pad and refill before resuming
                self._playing = False
                out += bytes(n - len(out))
            return out


MIC_SUBSTR = "CABLE Output"
MIC_SUFFIX = "(VB-Audio Virtual Cable)"  # Windows adds the interface name; a rename keeps it
# What apps list as the microphone Pixe11 feeds (VB-Cable's recording side); used when it can't be looked up.
MIC_FALLBACK = "CABLE Output (VB-Audio Virtual Cable)"


def find_device(substr: str, output: bool = True) -> int | None:
    """Index of the output (or input) device whose name contains `substr` (WASAPI preferred)."""
    needle = substr.lower()
    key = "max_output_channels" if output else "max_input_channels"
    matches = [
        (i, d) for i, d in enumerate(sd.query_devices())
        if d.get(key, 0) > 0 and needle in d["name"].lower()
    ]
    if not matches:
        return None
    if len(matches) > 1:
        apis = sd.query_hostapis()
        for i, d in matches:
            if "wasapi" in apis[d["hostapi"]]["name"].lower():
                return i
    return matches[0][0]


def find_output_device(substr: str = "CABLE Input") -> int | None:
    return find_device(substr, output=True)


def cable_present(substr: str = "CABLE Input") -> bool:
    """True when VB-Cable's playback side (where Pixe11 plays the phone mic) exists."""
    try:
        return find_output_device(substr) is not None
    except Exception:
        log.exception("could not list audio devices")
        return False


def mic_name() -> str | None:
    """The full name apps show for the microphone Pixe11 feeds, or None when VB-Cable is missing.
    WASAPI is preferred because MME cuts names to 31 characters."""
    try:
        # By the "(VB-Audio Virtual Cable)" suffix first: it survives a rename (tools/rename_mic.ps1 or Windows
        # Sound settings), while WDM-KS keeps listing the kernel pin as "CABLE Output (VB-Audio Point)".
        idx = find_device(MIC_SUFFIX, output=False)
        if idx is None:
            idx = find_device(MIC_SUBSTR, output=False)
        return None if idx is None else str(sd.query_devices(idx)["name"])
    except Exception:
        log.exception("could not look up the VB-Cable microphone")
        return None


def wasapi_settings(idx: int):
    """WasapiSettings(auto_convert=True) for a WASAPI device, else None. In shared mode WASAPI only
    accepts the mixer's own format, so a VB-Cable set to 44.1 kHz (or stereo) would refuse our
    48 kHz mono int16 stream unless Windows is allowed to convert it."""
    try:
        api = sd.query_hostapis(sd.query_devices(idx)["hostapi"])["name"]
    except Exception:
        return None
    return sd.WasapiSettings(auto_convert=True) if "wasapi" in str(api).lower() else None


class AudioOut:
    def __init__(self, device_substr: str = "CABLE Input"):
        self._substr = device_substr
        self._jitter = JitterBuffer()
        self._stream = None
        self.error: str = ""
        self.mic: str = MIC_FALLBACK  # the recording device apps must pick; set by start()

    def start(self) -> bool:
        self.error = ""
        idx = find_output_device(self._substr)
        if idx is None:
            self.error = VBCABLE_MISSING
            log.warning(self.error)
            return False
        self.mic = mic_name() or MIC_FALLBACK
        try:
            stream = sd.RawOutputStream(
                samplerate=RATE, channels=1, dtype="int16", device=idx,
                blocksize=BLOCK_FRAMES, latency="low", callback=self._callback,
                extra_settings=wasapi_settings(idx),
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
