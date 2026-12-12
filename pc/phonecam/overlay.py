"""Overlays: pictures on top of the camera output (a logo, a frame, a name tag, an animated sticker, a
looping video). No Qt here.

Each `Layer` is a file and where it goes: one of 9 anchors, a size (percent of the frame width), a margin
(percent of the frame's short side) and an opacity. `OverlayStack.apply` blends the visible layers, in
list order (the first is at the bottom), onto an NV12 buffer in place. It runs on the video thread after
every effect and before the aspect bars (`pipeline._transformed`), so overlays are never mirrored and keep
their own colours; photos and recordings include them.

A still picture is decoded once and converted once per output size. A GIF or a video plays on a loop on its
own thread (`_Player`), which converts each new frame to NV12 + alpha at the layer's size there; the video
thread only blends the newest one. Transparency (PNG, WebP, GIF) is kept. The blend is integer maths on the layer's
rectangle only, with the layer's half precomputed: dst = (dst * (256 - a) + src * a + 128) >> 8, alpha
scaled to 0..256; a fully opaque layer is copied.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import asdict, dataclass

import av
import numpy as np

log = logging.getLogger("phonecam.overlay")

ANCHORS = ("Top left", "Top", "Top right", "Left", "Centre", "Right", "Bottom left", "Bottom", "Bottom right")
FILE_FILTER = "Pictures and videos (*.png *.jpg *.jpeg *.webp *.gif *.mp4 *.webm *.mov *.mkv)"
MAX_SIDE = 1920  # a layer is decoded no bigger than this (it is scaled again to its place in the frame)


@dataclass(frozen=True)
class Layer:
    path: str
    visible: bool = True
    anchor: int = 8  # ANCHORS index: bottom right
    size: int = 20  # width, percent of the frame width (1..100)
    margin: int = 3  # distance from the edges, percent of the frame's short side (0..25)
    opacity: int = 100  # percent

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> Layer | None:
        """A stored layer; None when it isn't one (a hand-edited or damaged setting)."""
        if not isinstance(d, dict) or not isinstance(d.get("path"), str) or not d["path"]:
            return None
        def num(key: str, lo: int, hi: int, default: int) -> int:
            v = d.get(key, default)
            return default if isinstance(v, bool) or not isinstance(v, (int, float)) else int(min(hi, max(lo, v)))
        return Layer(d["path"], bool(d.get("visible", True)), num("anchor", 0, 8, 8), num("size", 1, 100, 20),
                     num("margin", 0, 25, 3), num("opacity", 0, 100, 100))


def place(layer: Layer, frame_w: int, frame_h: int, media_w: int, media_h: int) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the layer in the frame, all even (NV12); the rectangle may reach past the edges
    (the blend clips it)."""
    w = max(2, round(frame_w * layer.size / 100) // 2 * 2)
    h = max(2, round(w * media_h / max(1, media_w)) // 2 * 2)
    m = round(min(frame_w, frame_h) * layer.margin / 100)
    col, row = layer.anchor % 3, layer.anchor // 3
    x = (m, (frame_w - w) // 2, frame_w - w - m)[col]
    y = (m, (frame_h - h) // 2, frame_h - h - m)[row]
    return x // 2 * 2, y // 2 * 2, w, h


@dataclass
class Prepared:
    """A layer frame ready to blend, at its size in the frame. `y`, `uv`: the layer's NV12 planes (uint8; UV
    interleaved, h/2 rows). For a layer with transparency or opacity below 100%, uint16 extras: the source times
    alpha plus 128 (`y_pre`, `uv_pre`) and 256 - alpha (`y_inv`, `uv_inv`); None when it is fully opaque
    (then the blend is a copy)."""
    y: np.ndarray
    uv: np.ndarray
    y_pre: np.ndarray | None = None
    y_inv: np.ndarray | None = None
    uv_pre: np.ndarray | None = None
    uv_inv: np.ndarray | None = None

    @property
    def shape(self) -> tuple[int, int]:
        return self.y.shape


def prepare(rgba: np.ndarray, w: int, h: int, opacity: int) -> Prepared:
    """An RGBA picture scaled to w x h (unless it is that size) and converted like the camera output
    (BT.709, limited range)."""
    sized = av.VideoFrame.from_ndarray(np.ascontiguousarray(rgba), format="rgba")
    if (sized.width, sized.height) != (w, h):
        sized = sized.reformat(width=w, height=h)
        rgba = sized.to_ndarray()
    nv12 = sized.reformat(format="nv12", dst_colorspace="ITU709", dst_color_range="MPEG").to_ndarray()
    y, uv = nv12[:h], nv12[h:h + h // 2]
    alpha = rgba[..., 3]
    if opacity >= 100 and alpha.min() == 255:
        return Prepared(y, uv)
    a = alpha.astype(np.uint16)
    a = (a * opacity + 50) // 100
    a += a >> 7  # 0..255 -> 0..256, so 255 covers fully
    a_c = ((a[0::2, 0::2] + a[1::2, 0::2] + a[0::2, 1::2] + a[1::2, 1::2] + 2) // 4)  # one alpha per U, V pair
    a_uv = np.repeat(a_c, 2, axis=1)
    return Prepared(y, uv, y.astype(np.uint16) * a + 128, 256 - a, uv.astype(np.uint16) * a_uv + 128, 256 - a_uv)


def blend(buf: np.ndarray, frame_w: int, frame_h: int, x: int, y: int, p: Prepared) -> None:
    """Blend `p` onto the NV12 `buf` at (x, y), clipped to the frame, in place."""
    h, w = p.shape
    x0, y0, x1, y1 = max(0, x), max(0, y), min(frame_w, x + w), min(frame_h, y + h)
    if x1 <= x0 or y1 <= y0:
        return
    sx, sy = x0 - x, y0 - y
    rows, cols = slice(sy, sy + y1 - y0), slice(sx, sx + x1 - x0)
    cy0, cy1, csy = y0 // 2, y1 // 2, sy // 2
    crows = slice(csy, csy + cy1 - cy0)
    dst_y, dst_uv = buf[y0:y1, x0:x1], buf[frame_h + cy0:frame_h + cy1, x0:x1]
    if p.y_pre is None:  # opaque: a copy
        dst_y[...] = p.y[rows, cols]
        dst_uv[...] = p.uv[crows, cols]
        return
    y_pre, y_inv = p.y_pre[rows, cols], p.y_inv[rows, cols]
    uv_pre, uv_inv = p.uv_pre[crows, cols], p.uv_inv[crows, cols]
    n = dst_uv.shape[0]
    if dst_y.size < 640 * 360:
        _mix(dst_y, y_pre, y_inv)
        _mix(dst_uv, uv_pre, uv_inv)
        return
    from . import lens  # its thread pool and stripes (numpy releases the GIL)

    def part(a: int, b: int) -> None:  # chroma rows a..b and the luma rows over them
        _mix(dst_y[2 * a:2 * b], y_pre[2 * a:2 * b], y_inv[2 * a:2 * b])
        _mix(dst_uv[a:b], uv_pre[a:b], uv_inv[a:b])

    for f in [lens._executor().submit(part, a, b) for a, b in lens._stripes(n, lens._THREADS * 2)]:
        f.result()


def _mix(dst: np.ndarray, pre: np.ndarray, inv: np.ndarray) -> None:
    acc = np.multiply(dst, inv, dtype=np.uint16)
    acc += pre
    acc >>= 8
    dst[...] = acc


def _even_fit(w: int, h: int) -> tuple[int, int]:
    s = min(1.0, MAX_SIDE / max(w, h))
    return max(2, int(w * s) // 2 * 2), max(2, int(h * s) // 2 * 2)


class _Player:
    """Plays an animated file on a loop on its own thread. Each new frame is converted on that thread for the
    size and opacity the stack last asked for (`want`), so the video thread only blends; `frame()` is the
    newest one: (RGBA picture, serial, Prepared or None, the (w, h, opacity) it was made for)."""

    def __init__(self, path: str, first: np.ndarray):
        self.path = path
        self.want: tuple[int, int, int] | None = None
        self._latest: tuple = (first, 0, None, None)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="pixe11-overlay", daemon=True)
        self._thread.start()

    def frame(self) -> tuple:
        with self._lock:
            return self._latest

    def _run(self) -> None:
        serial = 0
        while not self._stop.is_set():
            try:
                with av.open(self.path) as c:
                    stream = c.streams.video[0]
                    stream.thread_type = "AUTO"
                    start, origin = time.monotonic(), None
                    for f in c.decode(stream):
                        if self._stop.is_set():
                            return
                        t = f.time if f.time is not None else 0.0
                        origin = t if origin is None else origin
                        delay = start + (t - origin) - time.monotonic()
                        if delay > 0 and self._stop.wait(min(delay, 1.0)):
                            return
                        if delay < -0.1:  # behind (a slow PC): skip this frame's conversion
                            continue
                        want = self.want
                        if want is not None:
                            rgba = f.reformat(width=want[0], height=want[1], format="rgba").to_ndarray()
                            prepared = prepare(rgba, *want)
                        else:
                            rgba, prepared = f.reformat(*_even_fit(f.width, f.height), format="rgba").to_ndarray(), None
                        serial += 1
                        with self._lock:
                            self._latest = (rgba, serial, prepared, want)
                    # the last frame shows for its own duration (a GIF's delay) before the loop restarts
                    self._stop.wait(0.04)
            except (OSError, av.FFmpegError, IndexError) as e:
                log.warning("overlay %s stopped: %s", self.path, e)
                return

    def close(self) -> None:
        self._stop.set()


class Media:
    """A layer's file: a still picture, or an animated one played by a `_Player`. `size` is its picture size
    (for the aspect)."""

    def __init__(self, path: str):
        self.path = path
        self.player: _Player | None = None
        try:
            with av.open(path) as c:
                if not c.streams.video:
                    raise OverlayError(f"{os.path.basename(path)} has no picture")
                frames = c.decode(c.streams.video[0])
                first = next(frames)
                animated = next(frames, None) is not None
        except (OSError, av.FFmpegError, StopIteration) as e:
            raise OverlayError(f"cannot open {os.path.basename(path)}: {e or 'no picture'}") from None
        self.size = (first.width, first.height)
        self._still = first.reformat(*_even_fit(first.width, first.height), format="rgba").to_ndarray()
        if animated:
            self.player = _Player(path, self._still)

    @property
    def animated(self) -> bool:
        return self.player is not None

    def frame(self) -> tuple:
        """(RGBA picture, serial, Prepared or None, what it was prepared for)."""
        return self.player.frame() if self.player else (self._still, 0, None, None)

    def close(self) -> None:
        if self.player:
            self.player.close()


class OverlayError(Exception):
    """An overlay file could not be opened; the message says why."""


@dataclass
class _Entry:
    layer: Layer
    media: Media
    cache_key: tuple = ()
    prepared: Prepared | None = None


class OverlayStack:
    """The layers on the camera. `set_layers` (GUI thread) opens new files and closes dropped ones;
    `apply` (video thread) blends. Files that cannot be opened are left out and listed in `errors`."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entries: list[_Entry] = []
        self._media: dict[str, Media] = {}
        self.errors: dict[str, str] = {}

    def set_layers(self, layers: list[Layer]) -> None:
        wanted = {l.path for l in layers if l.visible}
        for path in wanted - set(self._media):
            try:
                self._media[path] = Media(path)
                self.errors.pop(path, None)
            except OverlayError as e:
                self.errors[path] = str(e)
                log.warning("%s", e)
        with self._lock:
            old = {e.layer.path: e for e in self._entries}
            self._entries = []
            for l in layers:
                if l.visible and l.path in self._media:
                    prev = old.get(l.path)
                    keep = prev is not None and prev.layer == l
                    self._entries.append(_Entry(l, self._media[l.path], *(
                        (prev.cache_key, prev.prepared) if keep else ())))
            for path in set(self._media) - wanted:
                self._media.pop(path).close()

    def __bool__(self) -> bool:
        return bool(self._entries)

    def apply(self, buf: np.ndarray, w: int, h: int) -> None:
        with self._lock:
            entries = list(self._entries)
        for e in entries:
            x, y, lw, lh = place(e.layer, w, h, *e.media.size)
            target = (lw, lh, e.layer.opacity)
            if e.media.player is not None:
                e.media.player.want = target  # its thread prepares the next frames for this
            rgba, serial, ready, made_for = e.media.frame()
            key = (target, serial)
            if key != e.cache_key or e.prepared is None:
                e.prepared = ready if made_for == target else prepare(rgba, lw, lh, e.layer.opacity)
                e.cache_key = key
            blend(buf, w, h, x, y, e.prepared)

    def close(self) -> None:
        with self._lock:
            self._entries = []
        for m in self._media.values():
            m.close()
        self._media.clear()


def layers_to_json(layers: list[Layer]) -> list[dict]:
    return [l.to_dict() for l in layers]


def layers_from_json(items) -> list[Layer]:
    if not isinstance(items, list):
        return []
    return [l for l in (Layer.from_dict(d) for d in items) if l is not None]
