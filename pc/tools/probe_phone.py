"""Probe a real (or fake) phone: connect, print HELLO/CONFIG, count and decode VIDEO for N seconds.

Over USB (phone Wi-Fi not needed):
    adb forward tcp:4747 tcp:4747
    uv run python tools/probe_phone.py 127.0.0.1 1234
Over Wi-Fi:
    uv run python tools/probe_phone.py 192.168.1.23 1234 --seconds 5

Exit code 0 when at least one keyframe arrived and frames decoded; 1 otherwise.
"""

import argparse
import logging
import sys
import threading
import time
from pathlib import Path

if __package__ in (None, ""):  # run as a script: make `phonecam` importable
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from phonecam.decoder import Decoder  # noqa: E402
from phonecam.net import PhoneClient  # noqa: E402
from phonecam.protocol import VideoPacket  # noqa: E402


class _Probe:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.decoder = Decoder()
        self.configured = False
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
            self.decoder.configure(msg["codec"], msg["width"], msg["height"])
            self.configured = True

    def on_video(self, pkt: VideoPacket) -> None:
        with self.lock:
            if not self.configured:
                self.video_before_config += 1
                return
            self.packets += 1
            self.keyframes += pkt.keyframe
            self.bytes += len(pkt.data)
            for f in self.decoder.decode(pkt):
                self.frames += 1
                self.size = (f.width, f.height)
                if self.first_frame is None:
                    self.first_frame = f

    def on_audio(self, pkt) -> None:
        pass

    def on_status(self, msg: dict) -> None:
        pass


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
    ap.add_argument("--save", metavar="PNG", help="save the first decoded frame as PNG")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)

    probe = _Probe()
    client = PhoneClient(args.host, args.port, args.code, probe)
    client.start()
    deadline = time.monotonic() + 10.0
    while client.state != "streaming" and time.monotonic() < deadline:
        time.sleep(0.05)
    t0 = time.monotonic()
    time.sleep(args.seconds)
    elapsed = time.monotonic() - t0
    client.stop()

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
        ok = probe.keyframes > 0 and probe.frames > 0 and probe.video_before_config == 0
    print("OK" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
