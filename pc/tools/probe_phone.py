"""Probe a real (or fake) phone: connect, print HELLO/CONFIG, count and decode VIDEO for N seconds.

Over USB (phone Wi-Fi not needed):
    adb forward tcp:4747 tcp:4747
    uv run python tools/probe_phone.py 127.0.0.1 1234
Over Wi-Fi:
    uv run python tools/probe_phone.py 192.168.1.23 1234 --seconds 5

Audio: counts AUDIO packets (expect ~100/s), the non-zero-sample ratio and peak level; with --mic-test
sends {"cmd":"mic","on":false} after 2 s and checks everything received afterwards is all zeros.

--stream WxH@FPS:KBPS[:CODEC] (e.g. 3840x2160@30:35000:hevc) asks the phone for that stream config,
measures only once the phone's CONFIG confirms it (FAIL when it is rejected), and restores the default
1080p30 H.264 16 Mbit/s afterwards (the phone keeps its stream config across clients; a phone whose
encoder cannot do 1080p rejects the restore and keeps the config it started with, usually 720p).

--camera ID switches to that camera (sends switch_camera) before any --stream request; the camera
ids and their per-codec sizes/max fps from HELLO are printed at start. The camera is not switched back.

Timing: for every VIDEO packet the phone's pts_us is compared with the PC receive time. The spread of
(receive - pts) around its minimum is the network/queueing jitter, and its trend over the run is
queue growth (a link that cannot keep up grows without bound). This is NOT glass-to-glass latency:
the phone and PC clocks are unrelated, so only differences are meaningful. Decoding runs on its own
thread so a slow decoder does not distort the receive times.

Exit code 0 when at least one keyframe arrived and frames decoded (and, with --mic-test, audio flowed
and muting worked); 1 otherwise.
"""

import argparse
import array
import json
import logging
import queue
import re
import statistics
import sys
import threading
import time
from pathlib import Path

if __package__ in (None, ""):  # run as a script: make `phonecam` importable
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from phonecam.decoder import Decoder  # noqa: E402
from phonecam import net
from phonecam.net import PhoneClient  # noqa: E402
from phonecam.protocol import AudioPacket, VideoPacket  # noqa: E402


STREAM_KEYS = ("width", "height", "fps", "bitrate_kbps", "codec")
DEFAULT_STREAM = {"cmd": "stream", "width": 1920, "height": 1080, "fps": 30, "bitrate_kbps": 16000, "codec": "h264"}
_SPEC = re.compile(r"^(\d+)x(\d+)@(\d+):(\d+)(?::(h264|hevc))?$")


def parse_stream_spec(spec: str) -> dict:
    """`WxH@FPS:KBPS[:CODEC]` -> a `stream` CONTROL message (codec defaults to h264)."""
    m = _SPEC.match(spec.strip())
    if not m:
        raise ValueError(f"bad stream spec {spec!r}; expected WxH@FPS:KBPS[:h264|hevc]")
    w, h, fps, kbps, codec = m.groups()
    return {"cmd": "stream", "width": int(w), "height": int(h), "fps": int(fps),
            "bitrate_kbps": int(kbps), "codec": codec or "h264"}


def control_message(text: str) -> dict:
    """A CONTROL message typed as JSON."""
    msg = json.loads(text)  # a JSONDecodeError is a ValueError
    if not isinstance(msg, dict) or "cmd" not in msg:
        raise ValueError(f"not a CONTROL message: {text!r}")
    return msg


def describe_cameras(hello: dict | None) -> list[str]:
    """One line per camera in a HELLO: id, facing and the `[w,h,maxFps]` sizes per codec."""
    lines = []
    for cam in (hello or {}).get("cameras", []):
        per_codec = cam.get("codec_sizes") or {"any": cam.get("sizes", [])}
        sizes = "; ".join(
            f"{codec}: " + ", ".join(f"{w}x{h}@{fps}" for w, h, fps in caps) for codec, caps in per_codec.items())
        lines.append(f"camera id={cam.get('id')} facing={cam.get('facing')}  {sizes}")
    return lines


def resolve_camera(hello: dict | None, wanted: str) -> dict:
    """`switch_camera` CONTROL for the HELLO camera whose id (compared as text) is `wanted`."""
    for cam in (hello or {}).get("cameras", []):
        if str(cam.get("id")) == wanted:
            return {"cmd": "switch_camera", "id": cam["id"]}
    known = ", ".join(str(c.get("id")) for c in (hello or {}).get("cameras", [])) or "none"
    raise ValueError(f"camera {wanted!r} not in HELLO (available: {known})")


def _pct(sorted_vals: list[float], q: float) -> float:
    return sorted_vals[min(len(sorted_vals) - 1, int(round(q * (len(sorted_vals) - 1))))]


def timing_stats(samples: list[tuple[int, float]]) -> dict | None:
    """Jitter / queue growth from (pts_us, receive_monotonic_s) pairs; None with < 2 samples.

    offset = receive - pts (plus an unknown constant: the clocks are unrelated). jitter_* are
    percentiles of offset above its minimum (the least-delayed frame); growth_ms_per_min is the
    least-squares slope of offset over receive time; gap_* are receive inter-arrival times.
    """
    if len(samples) < 2:
        return None
    t = [r for _, r in samples]
    off = [r * 1000.0 - p / 1000.0 for p, r in samples]
    base = min(off)
    rel = sorted(o - base for o in off)
    t_mean, o_mean = statistics.fmean(t), statistics.fmean(off)
    var = sum((x - t_mean) ** 2 for x in t)
    slope = sum((x - t_mean) * (y - o_mean) for x, y in zip(t, off)) / var if var else 0.0  # ms per s
    gaps = sorted((b - a) * 1000.0 for a, b in zip(t, t[1:]))
    return {
        "n": len(samples),
        "jitter_p05_ms": _pct(rel, 0.05),
        "jitter_p50_ms": _pct(rel, 0.50),
        "jitter_p95_ms": _pct(rel, 0.95),
        "jitter_p99_ms": _pct(rel, 0.99),
        "jitter_max_ms": rel[-1],
        "growth_ms_per_min": slope * 60.0,
        "gap_p99_ms": _pct(gaps, 0.99),
        "gap_max_ms": gaps[-1],
    }


class _Probe:
    def __init__(self, want: dict | None = None, video: bool = True) -> None:
        self.lock = threading.Lock()
        self.decoder = Decoder()
        self.configured = False
        # --stream: only measure once a CONFIG matching `want` arrived
        self.want = want
        self.video = video  # False: the phone sends sound only
        self.measuring = want is None
        self.sent_at: float | None = None
        self.rejected: dict | None = None
        self.measure_start: float | None = None
        self.timing: list[tuple[int, float]] = []
        self.statuses: list[dict] = []
        self.decode_backlog_max = 0
        self._decode_q: queue.Queue = queue.Queue()
        self._decode_thread = threading.Thread(target=self._decode_loop, name="probe-decode", daemon=True)
        self._decode_thread.start()
        self.hello: dict | None = None
        self.config: dict | None = None
        self.packets = 0
        self.keyframes = 0
        self.bytes = 0
        self.frames = 0
        self.size: tuple[int, int] | None = None
        self.first_frame: object = None
        self.video_before_config = 0
        self.states: list[str] = []
        self.status_count = 0
        self.audio_packets = 0
        self.audio_bad_size = 0
        self.audio_samples = 0
        self.audio_nonzero = 0
        self.audio_peak = 0
        self.audio_pts_regressions = 0
        self._last_audio_pts: int | None = None
        # after mute_mark is set: packets / non-zero samples received since then
        self.mute_mark = False
        self.muted_packets = 0
        self.muted_nonzero = 0

    def on_state(self, state: str) -> None:
        self.states.append(state)
        print(f"state: {state}")

    def on_hello(self, msg: dict) -> None:
        self.hello = msg
        print(f"HELLO: {msg}")

    def on_config(self, msg: dict) -> None:
        print(f"CONFIG: {msg}")
        with self.lock:
            self.config = msg
            self.configured = True
            if self.want is not None and not self.measuring and self.sent_at is not None:
                if all(msg.get(k) == self.want[k] for k in STREAM_KEYS):
                    self.measuring = True
                else:
                    self.rejected = msg  # the phone re-stated a different config after our request
        self._decode_q.put(("config", msg))

    def on_video(self, pkt: VideoPacket) -> None:
        now = time.monotonic()
        with self.lock:
            if not self.configured:
                self.video_before_config += 1
                return
            if not self.measuring:
                return
            if self.packets == 0:
                if not pkt.keyframe:
                    return  # every measurement starts at a keyframe
                self.measure_start = now
            self.packets += 1
            self.keyframes += pkt.keyframe
            self.bytes += len(pkt.data)
            self.timing.append((pkt.pts_us, now))
        self._decode_q.put(("video", pkt))
        self.decode_backlog_max = max(self.decode_backlog_max, self._decode_q.qsize())

    def _decode_loop(self) -> None:
        while True:
            kind, item = self._decode_q.get()
            if kind == "stop":
                return
            if kind == "config":
                self.decoder.configure(item["codec"], item["width"], item["height"])
                continue
            frames = self.decoder.decode(item)
            with self.lock:
                for f in frames:
                    self.frames += 1
                    self.size = (f.width, f.height)
                    if self.first_frame is None:
                        self.first_frame = f

    def finish_decoding(self, timeout: float = 30.0) -> None:
        self._decode_q.put(("stop", None))
        self._decode_thread.join(timeout)

    def on_audio(self, pkt: AudioPacket) -> None:
        samples = array.array("h")
        samples.frombytes(pkt.pcm[: len(pkt.pcm) // 2 * 2])
        if sys.byteorder == "big":
            samples.byteswap()
        nonzero = sum(1 for v in samples if v)
        with self.lock:
            if not (self.measuring and (self.packets or not self.video)):
                return  # count audio over the same window as video
            self.audio_packets += 1
            self.audio_bad_size += len(pkt.pcm) != 960
            if self._last_audio_pts is not None and pkt.pts_us <= self._last_audio_pts:
                self.audio_pts_regressions += 1
            self._last_audio_pts = pkt.pts_us
            self.audio_samples += len(samples)
            self.audio_nonzero += nonzero
            if samples:
                self.audio_peak = max(self.audio_peak, max(samples), -min(samples))
            if self.mute_mark:
                self.muted_packets += 1
                self.muted_nonzero += nonzero

    def on_status(self, msg: dict) -> None:
        with self.lock:
            self.status_count += 1
            # the first STATUS after the switch still averages over the encoder restart: skip it
            if self.measuring and self.packets and time.monotonic() - (self.measure_start or 0) > 1.0:
                self.statuses.append(msg)
        print(
            f"STATUS: battery {msg.get('battery')}% charging={msg.get('charging')} "
            f"temp {msg.get('temp_c')} C fps {msg.get('fps')} bitrate {msg.get('bitrate_kbps')} kbps"
            f" rotation {msg.get('rotation', '-')}"
            + (" HOT" if msg.get("hot") else "")
        )


def _save_png(frame, path: str) -> None:
    """Encode with FFmpeg's PNG encoder (no Pillow dependency)."""
    import av

    ctx = av.CodecContext.create("png", "w")
    ctx.width, ctx.height, ctx.pix_fmt = frame.width, frame.height, "rgb24"
    with open(path, "wb") as fh:
        for pkt in ctx.encode(frame.reformat(format="rgb24")):
            fh.write(bytes(pkt))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host")
    ap.add_argument("code")
    ap.add_argument("--port", type=int, default=4747)
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--mic-test", action="store_true", help="mute the mic after 2 s and verify silence")
    ap.add_argument("--save", metavar="PNG", help="save the first decoded frame as PNG")
    ap.add_argument("--stream", metavar="WxH@FPS:KBPS[:CODEC]", type=parse_stream_spec,
                    help="request this stream config first, measure it, then restore the default")
    ap.add_argument("--camera", metavar="ID",
                    help="switch to this camera id (see the 'camera id=' lines) before any --stream request")
    ap.add_argument("--send", metavar="JSON", type=control_message, action="append", default=[],
                    help='send this CONTROL message before measuring, e.g. \'{"cmd":"zoom","ratio":2}\'; may be repeated')
    ap.add_argument("--no-video", action="store_true", help="the phone's camera is off: expect sound and no picture")
    ap.add_argument("--patience", type=float, metavar="S",
                    help="seconds without data before reconnecting (a slow simulator needs more than the app's 3)")
    args = ap.parse_args()
    if args.patience:
        net.IDLE_TIMEOUT = args.patience
    logging.basicConfig(level=logging.WARNING)

    probe = _Probe(want=args.stream, video=not args.no_video)
    if args.camera is not None:
        probe.measuring = False  # nothing of the first camera
    client = PhoneClient(args.host, args.port, args.code, probe)
    client.start()
    deadline = time.monotonic() + 10.0
    while client.state != "streaming" and time.monotonic() < deadline:
        time.sleep(0.05)
    if args.camera is not None or args.stream or args.send:
        time.sleep(1.0)  # let the session's HELLO / CONFIG arrive first
    for line in describe_cameras(probe.hello):
        print(line)
    if args.camera is not None:
        try:
            switch = resolve_camera(probe.hello, args.camera)
        except ValueError as e:
            print(e)
            client.stop()
            probe.finish_decoding()
            print("FAIL")
            return 1
        print(f"switching camera: {switch}")
        client.send_control(switch)
        time.sleep(2.0)  # the camera and encoder restart; the new CONFIG follows
        with probe.lock:
            probe.measuring = args.stream is None
    for message in args.send:
        print(f"sending {message}")
        client.send_control(message)
    failed = False
    elapsed = 0.0
    try:
        if args.stream:
            with probe.lock:
                probe.sent_at = time.monotonic()
                if probe.config and all(probe.config.get(k) == args.stream[k] for k in STREAM_KEYS):
                    probe.measuring = True  # already running it: the phone just re-states CONFIG
            print(f"requesting {args.stream}")
            client.send_control(args.stream)
            deadline = time.monotonic() + max(15.0, args.patience or 0)
            while time.monotonic() < deadline:
                with probe.lock:
                    if (probe.measuring and probe.packets) or probe.rejected:
                        break
                time.sleep(0.05)
            with probe.lock:
                applied = probe.measuring and probe.packets > 0
            if not applied:
                print(f"stream request NOT applied (phone CONFIG: {probe.rejected or probe.config})")
                failed = True
        if not failed:
            t0 = time.monotonic()
            if args.mic_test:
                time.sleep(2.0)
                # packets already in flight may still carry sound: only count those after a short settle
                client.send_control({"cmd": "mic", "on": False})
                time.sleep(0.5)
                with probe.lock:
                    probe.mute_mark = True
                time.sleep(max(0.0, args.seconds - 2.5))
            else:
                time.sleep(args.seconds)
            elapsed = time.monotonic() - t0
            with probe.lock:
                probe.measuring = False  # nothing after this point is counted
                if probe.timing and probe.measure_start is not None:
                    elapsed = max(0.1, probe.timing[-1][1] - probe.measure_start)
    finally:
        # The phone keeps its stream config and mic switch across clients: put them back even
        # when the run fails or is interrupted (Ctrl+C).
        if args.mic_test:
            client.send_control({"cmd": "mic", "on": True})
        if args.stream and args.stream != DEFAULT_STREAM:
            client.send_control(DEFAULT_STREAM)
            time.sleep(1.5)
            print(f"restored {DEFAULT_STREAM}")
        client.stop()
        probe.finish_decoding()
    if failed:
        print("FAIL")
        return 1

    with probe.lock:
        print(
            f"in {elapsed:.1f}s: {probe.packets} VIDEO packets ({probe.packets / elapsed:.1f}/s), "
            f"{probe.keyframes} keyframes, {probe.bytes * 8 / elapsed / 1000:.0f} kbit/s, "
            f"{probe.frames} decoded frames at {probe.size}, decoder hw={probe.decoder.hw}, "
            f"video before CONFIG={probe.video_before_config}"
        )
        if args.save and probe.first_frame is not None:
            _save_png(probe.first_frame, args.save)
            print(f"saved first frame to {args.save}")
        ratio = probe.audio_nonzero / probe.audio_samples if probe.audio_samples else 0.0
        print(
            f"audio: {probe.audio_packets} packets ({probe.audio_packets / elapsed:.1f}/s), "
            f"non-zero samples {ratio * 100:.1f}%, peak {probe.audio_peak} "
            f"({probe.audio_peak / 32768 * 100:.1f}% FS), bad-size packets {probe.audio_bad_size}, "
            f"pts regressions {probe.audio_pts_regressions}"
        )
        print(f"status: {probe.status_count} messages")
        fps_vals = [m["fps"] for m in probe.statuses if isinstance(m.get("fps"), (int, float))]
        temps = [m["temp_c"] for m in probe.statuses if isinstance(m.get("temp_c"), (int, float))]
        if fps_vals:
            print(f"phone STATUS while measuring: fps min {min(fps_vals):.1f} / mean {statistics.fmean(fps_vals):.1f}, "
                  f"temp {min(temps, default=0):.1f}..{max(temps, default=0):.1f} C")
        ts = timing_stats(probe.timing)
        if ts:
            print(
                f"timing ({ts['n']} frames; receive vs pts, NOT absolute latency): jitter p05 {ts['jitter_p05_ms']:.1f} / p50 {ts['jitter_p50_ms']:.1f} / "
                f"p95 {ts['jitter_p95_ms']:.1f} / p99 {ts['jitter_p99_ms']:.1f} / max {ts['jitter_max_ms']:.1f} ms, "
                f"queue growth {ts['growth_ms_per_min']:+.1f} ms/min, inter-arrival p99 {ts['gap_p99_ms']:.1f} / "
                f"max {ts['gap_max_ms']:.1f} ms, decode backlog max {probe.decode_backlog_max}"
            )
        ok = probe.keyframes > 0 and probe.frames > 0 and probe.video_before_config == 0
        if args.no_video:
            ok = (probe.packets == 0 and probe.audio_packets > 0 and probe.audio_nonzero > 0
                  and probe.audio_bad_size == 0 and probe.audio_pts_regressions == 0)
        if args.mic_test:
            muted_ok = probe.muted_packets > 0 and probe.muted_nonzero == 0
            print(f"mic muted: {probe.muted_packets} packets after mute, {probe.muted_nonzero} non-zero samples -> "
                  f"{'silent' if muted_ok else 'NOT silent'}")
            ok = ok and muted_ok and probe.audio_packets > 0 and probe.audio_bad_size == 0 and probe.audio_pts_regressions == 0
    print("OK" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
