"""Overlays: pictures on top of the camera output (a logo, a frame, a name tag, an animated sticker, a
looping video). No Qt here.

Each `Layer` is a file and where it goes: one of 9 anchors plus an offset (dragged on the preview), a size
(percent of the frame width), a margin (percent of the frame's short side), an opacity, a rotation and an
optional chroma key (green or blue screen); a GIF or video also has a speed and plays on a loop or once.
`OverlayStack.apply` blends the visible layers, in list order (the first is at the bottom), onto an NV12
buffer in place. It runs on the video thread after every effect and before the aspect bars
(`pipeline._transformed`), so overlays are never mirrored and keep their own colours; a layer marked `under`
is blended earlier instead, after the transform and Zoom but before the colour table and effects
(`pipeline._chain`), so the look applies to it too. Photos and recordings include them.

A still picture is decoded once and converted once per output size. A GIF or a video plays on a loop on its
own thread (`_Player`), which converts each new frame to NV12 + alpha at the layer's size there; the video
thread only blends the newest one. The chroma key and the rotation are done on the RGBA picture before that
conversion (once for a still, per frame on the player's thread). Transparency (PNG, WebP, GIF) is kept. The blend is integer maths on the layer's
rectangle only, with the layer's half precomputed: dst = (dst * (256 - a) + src * a + 128) >> 8, alpha
scaled to 0..256; a fully opaque layer is copied.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import math
import time
from dataclasses import asdict, dataclass
from typing import NamedTuple

import av
import numpy as np

log = logging.getLogger("phonecam.overlay")

ANCHORS = ("Top left", "Top", "Top right", "Left", "Centre", "Right", "Bottom left", "Bottom", "Bottom right")
MEDIA_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov", ".mkv")  # in lower case
FILE_FILTER = f"Pictures and videos ({' '.join('*' + e for e in MEDIA_EXTENSIONS)})"
MAX_SIDE = 1920  # a layer is decoded no bigger than this (it is scaled again to its place in the frame)
KEYS = ("Off", "Green screen", "Blue screen")  # chroma key choices
_DRIVE_PATH = re.compile(r"[A-Za-z]:[\\/][^\x00-\x1f]*")  # Windows allows no control characters
# FFmpeg uses its file protocol only, also for what a file refers to, so no web addresses. That protocol
# can still open a network path.
_OPEN_OPTIONS = {"protocol_whitelist": "file"}


def is_local_path(path: str) -> bool:
    """A full path on a drive of this PC (C:\\...). Text only: merely asking Windows about a network path
    would contact that server."""
    return _DRIVE_PATH.fullmatch(path) is not None


@dataclass(frozen=True)
class Layer:
    path: str
    visible: bool = True
    anchor: int = 8  # ANCHORS index: bottom right
    size: int = 20  # width, percent of the frame width (1..100)
    margin: int = 3  # distance from the edges, percent of the frame's short side (0..25)
    opacity: int = 100  # percent
    rotation: int = 0  # degrees, clockwise (-180..180)
    key: int = 0  # KEYS index: 0 = no chroma key
    tolerance: int = 40  # how much of the key colour is removed (0..100)
    speed: int = 100  # GIF / video playback speed, percent (25..400)
    loop: bool = True  # False: play once and hold the last frame
    under: bool = False  # True: under the colour table and effects instead of on top
    dx: int = 0  # offset from the anchor, per mille of the frame width (dragged on the preview)
    dy: int = 0  # ... per mille of the frame height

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
                     num("margin", 0, 25, 3), num("opacity", 0, 100, 100), num("rotation", -180, 180, 0),
                     num("key", 0, len(KEYS) - 1, 0), num("tolerance", 0, 100, 40), num("speed", 25, 400, 100),
                     bool(d.get("loop", True)), bool(d.get("under", False)), num("dx", -1000, 1000, 0),
                     num("dy", -1000, 1000, 0))

    @property
    def spec(self) -> tuple:
        """What the prepared picture depends on besides its size (see `Spec`)."""
        return self.opacity, self.rotation, self.key, self.tolerance


class Spec(NamedTuple):
    """How a layer's picture is prepared: its size in the frame before rotation, and the layer's look."""
    w: int
    h: int
    opacity: int = 100
    rotation: int = 0
    key: int = 0
    tolerance: int = 40


def _even(v: float) -> int:
    n = math.ceil(v - 1e-6)
    return max(2, n + n % 2)


def rotated_size(w: int, h: int, degrees: int) -> tuple[int, int]:
    """The even size of the box holding a w x h picture turned by `degrees`."""
    if degrees % 180 == 0:
        return w, h
    if degrees % 90 == 0:
        return h, w
    a = math.radians(degrees)
    c, s = abs(math.cos(a)), abs(math.sin(a))
    return _even(w * c + h * s), _even(w * s + h * c)


def layer_size(layer: Layer, frame_w: int, media_w: int, media_h: int) -> tuple[int, int]:
    """The layer's even size in the frame before rotation."""
    w = max(2, round(frame_w * layer.size / 100) // 2 * 2)
    return w, max(2, round(w * media_h / max(1, media_w)) // 2 * 2)


def place(layer: Layer, frame_w: int, frame_h: int, media_w: int, media_h: int) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the layer's box in the frame (after rotation), all even (NV12); the rectangle may
    reach past the edges (the blend clips it)."""
    w, h = rotated_size(*layer_size(layer, frame_w, media_w, media_h), layer.rotation)
    m = round(min(frame_w, frame_h) * layer.margin / 100)
    col, row = layer.anchor % 3, layer.anchor // 3
    x = (m, (frame_w - w) // 2, frame_w - w - m)[col] + round(frame_w * layer.dx / 1000)
    y = (m, (frame_h - h) // 2, frame_h - h - m)[row] + round(frame_h * layer.dy / 1000)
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
    a8: np.ndarray | None = None  # alpha x opacity, 0..255 (None: opaque), for the GPU pass
    _luma_rg: np.ndarray | None = None

    @property
    def shape(self) -> tuple[int, int]:
        return self.y.shape

    def luma_rg(self) -> np.ndarray:
        """Y and alpha interleaved (h, w, 2), the GPU pass's luma texture (made once)."""
        if self._luma_rg is None:
            a = self.a8 if self.a8 is not None else np.full_like(self.y, 255)
            self._luma_rg = np.ascontiguousarray(np.stack([self.y, a], axis=-1))
        return self._luma_rg


def _striped(n: int, fn) -> None:
    """fn(a, b) over row stripes of n rows, on lens.py's thread pool when it is worth it (numpy releases
    the GIL)."""
    if n < 256:
        fn(0, n)
        return
    from . import lens

    for f in [lens._executor().submit(fn, a, b) for a, b in lens._stripes(n, lens._THREADS * 2)]:
        f.result()


def chroma_key(rgba: np.ndarray, key: int, tolerance: int) -> np.ndarray:
    """`rgba` with the green (key 1) or blue (key 2) screen made transparent: a pixel goes when its key
    channel is well above both others; `tolerance` widens what counts. The key colour's spill is taken out
    of the edges that stay partly."""
    if key not in (1, 2):
        return rgba
    out = rgba.copy()
    k, o1, o2 = (1, 0, 2) if key == 1 else (2, 0, 1)
    hi = int(120 - 0.6 * tolerance)  # d at or above: gone; 40 below: kept

    def part(a: int, b: int) -> None:
        px = out[a:b]
        others = np.maximum(px[..., o1], px[..., o2])
        d = px[..., k].astype(np.int32) - others
        keep = np.clip((hi - d) * 256 // 40, 0, 256).astype(np.uint16)  # 0..256
        px[..., 3] = (px[..., 3] * keep + 128) >> 8
        spill = (keep < 256) & (d > 0)
        px[..., k][spill] = others[spill]

    _striped(out.shape[0], part)
    return out


_ROT_MAPS: dict[tuple, tuple] = {}
_UNPREMUL = np.concatenate([[0], np.round(255 * 256 / np.arange(1, 256))]).astype(np.uint32)  # 256 * 255 / a


def _rot_maps(w: int, h: int, degrees: int) -> tuple:
    key = (w, h, degrees)
    maps = _ROT_MAPS.get(key)
    if maps is None:
        bw, bh = rotated_size(w, h, degrees)
        a = math.radians(degrees)
        ys, xs = np.mgrid[0:bh, 0:bw].astype(np.float32)
        xs -= (bw - 1) / 2
        ys -= (bh - 1) / 2
        sx = xs * math.cos(a) + ys * math.sin(a) + (w - 1) / 2 + 1  # +1: the transparent border
        sy = -xs * math.sin(a) + ys * math.cos(a) + (h - 1) / 2 + 1
        sx = np.clip(sx, 0, w + 0.999)
        sy = np.clip(sy, 0, h + 0.999)
        x0, y0 = sx.astype(np.intp), sy.astype(np.intp)
        fx = np.round((sx - x0) * 256).astype(np.uint16)[..., None]
        fy = np.round((sy - y0) * 256).astype(np.uint16)[..., None]
        near = np.round(sy).astype(np.intp) * (w + 2) + np.round(sx).astype(np.intp)
        maps = (bw, bh, y0 * (w + 2) + x0, fx, fy, near)
        if len(_ROT_MAPS) > 16:
            _ROT_MAPS.clear()
        _ROT_MAPS[key] = maps
    return maps


FAST_ROTATE_PIXELS = 1_000_000  # an animated layer's box bigger than this turns with the nearest pixel


def rotate(rgba: np.ndarray, degrees: int, fast: bool = False) -> np.ndarray:
    """`rgba` turned clockwise by `degrees` into the box `rotated_size` gives, the corners transparent.
    Quarter turns are exact; other angles are bilinear on premultiplied colour (no dark fringes), in integer
    maths over row stripes: each pixel is one uint32, so a neighbour is one gather. `fast` (a big video
    frame, every frame): the nearest pixel, one gather."""
    degrees = int(degrees)
    if degrees % 360 == 0:
        return rgba
    if degrees % 90 == 0:
        return np.ascontiguousarray(np.rot90(rgba, -(degrees // 90) % 4))
    h, w = rgba.shape[:2]
    bw, bh, idx, fx, fy, near = _rot_maps(w, h, degrees)
    src = np.zeros((h + 2, w + 2, 4), np.uint8)
    if fast:
        src[1:-1, 1:-1] = rgba
        return src.view(np.uint32).reshape(-1).take(near).view(np.uint8).reshape(bh, bw, 4)
    alpha = rgba[..., 3:4].astype(np.uint16)
    src[1:-1, 1:-1, :3] = (rgba[..., :3] * alpha + 127) // 255  # premultiplied
    src[1:-1, 1:-1, 3:] = rgba[..., 3:4]
    flat = src.view(np.uint32).reshape(-1)
    out = np.empty((bh, bw, 4), np.uint8)
    pw = w + 2

    def part(a: int, b: int) -> None:
        i = idx[a:b]
        gx, gy = fx[a:b], fy[a:b]
        def px(off: int) -> np.ndarray:
            return flat.take(i + off).view(np.uint8).reshape(b - a, bw, 4).astype(np.uint16)
        top = (px(0) * (256 - gx) + px(1) * gx + 128) >> 8
        bottom = (px(pw) * (256 - gx) + px(pw + 1) * gx + 128) >> 8
        v = ((top * (256 - gy) + bottom * gy + 128) >> 8).astype(np.uint32)
        al = v[..., 3]
        out[a:b, :, :3] = np.minimum((v[..., :3] * _UNPREMUL[al][..., None] + 128) >> 8, 255)
        out[a:b, :, 3] = al

    _striped(bh, part)
    return out


def prepare(rgba: np.ndarray, spec: Spec, animated: bool = False) -> Prepared:
    """An RGBA picture scaled to the spec's size (unless it is that size), keyed, rotated and converted
    like the camera output (BT.709, limited range). `animated`: a frame of a GIF or video, so a big box
    turns with the nearest pixel (`rotate`'s fast)."""
    sized = av.VideoFrame.from_ndarray(np.ascontiguousarray(rgba), format="rgba")
    if (sized.width, sized.height) != (spec.w, spec.h):
        sized = sized.reformat(width=spec.w, height=spec.h)
        rgba = sized.to_ndarray()
    if spec.key or spec.rotation % 360:
        fast = animated and spec.w * spec.h > FAST_ROTATE_PIXELS
        rgba = rotate(chroma_key(rgba, spec.key, spec.tolerance), spec.rotation, fast)
        sized = av.VideoFrame.from_ndarray(np.ascontiguousarray(rgba), format="rgba")
    h = rgba.shape[0]
    opacity = spec.opacity
    nv12 = sized.reformat(format="nv12", dst_colorspace="ITU709", dst_color_range="MPEG").to_ndarray()
    y, uv = nv12[:h], nv12[h:h + h // 2]
    alpha = rgba[..., 3]
    if opacity >= 100 and alpha.min() == 255:
        return Prepared(y, uv)
    a = alpha.astype(np.uint16)
    a = (a * opacity + 50) // 100
    a8 = a.astype(np.uint8)
    a += a >> 7  # 0..255 -> 0..256, so 255 covers fully (gpu.py's overlay shader does the same)
    a_c = ((a[0::2, 0::2] + a[1::2, 0::2] + a[0::2, 1::2] + a[1::2, 1::2] + 2) // 4)  # one alpha per U, V pair
    a_uv = np.repeat(a_c, 2, axis=1)
    return Prepared(y, uv, y.astype(np.uint16) * a + 128, 256 - a, uv.astype(np.uint16) * a_uv + 128, 256 - a_uv, a8)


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


def _gpu_on() -> bool:
    from . import gpu  # Qt only once a GPU is in use

    return gpu.available()


def _even_fit(w: int, h: int) -> tuple[int, int]:
    s = min(1.0, MAX_SIDE / max(w, h))
    return max(2, int(w * s) // 2 * 2), max(2, int(h * s) // 2 * 2)


class _Player:
    """Plays an animated file on its own thread, on a loop or once (then the last frame stays), at `speed`
    percent. Each new frame is converted on that thread for the Spec the stack last asked for (`want`), so
    the video thread only blends; `frame()` is the newest one: (RGBA picture, serial, Prepared or None, the
    Spec it was made for)."""

    def __init__(self, path: str, first: np.ndarray, speed: int = 100, loop: bool = True):
        self.path = path
        self.speed = max(25, speed) / 100
        self.loop = loop
        self.want: Spec | None = None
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
                with av.open(self.path, options=_OPEN_OPTIONS) as c:
                    stream = c.streams.video[0]
                    stream.thread_type = "AUTO"
                    start, origin = time.monotonic(), None
                    for f in c.decode(stream):
                        if self._stop.is_set():
                            return
                        t = f.time if f.time is not None else 0.0
                        origin = t if origin is None else origin
                        delay = start + (t - origin) / self.speed - time.monotonic()
                        if delay > 0 and self._stop.wait(min(delay, 1.0)):
                            return
                        if delay < -0.1:  # behind (a slow PC): skip this frame's conversion
                            continue
                        want = self.want
                        if want is not None:
                            rgba = f.reformat(width=want.w, height=want.h, format="rgba").to_ndarray()
                            prepared = prepare(rgba, want, animated=True)
                            if _gpu_on():
                                prepared.luma_rg()  # the GPU pass's texture, made here, not on the video thread
                        else:
                            rgba, prepared = f.reformat(*_even_fit(f.width, f.height), format="rgba").to_ndarray(), None
                        serial += 1
                        with self._lock:
                            self._latest = (rgba, serial, prepared, want)
                    # the last frame shows for its own duration (a GIF's delay) before the loop restarts
                    self._stop.wait(0.04 / self.speed)
                if not self.loop:  # played once: the last frame stays
                    self._stop.wait()
                    return
            except (OSError, av.FFmpegError, IndexError) as e:
                log.warning("overlay %s stopped: %s", self.path, e)
                return

    def close(self) -> None:
        self._stop.set()


def is_media_file(path: str) -> bool:
    """A picture, GIF or video by its extension (the types the Add dialog offers)."""
    return os.path.splitext(path)[1].lower() in MEDIA_EXTENSIONS


def media_key(layer: Layer) -> tuple:
    """Layers with the same key share one opened file (and one player)."""
    return layer.path, layer.speed, layer.loop


class Media:
    """A layer's file: a still picture, or an animated one played by a `_Player`. `size` is its picture size
    (for the aspect)."""

    def __init__(self, path: str, speed: int = 100, loop: bool = True):
        self.path = path
        self.player: _Player | None = None
        if not is_local_path(path):
            raise OverlayError(f"{os.path.basename(path)} is not a file on this PC. "
                               "Copy it to a folder on this PC and add it again.")
        try:
            with av.open(path, options=_OPEN_OPTIONS) as c:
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
            self.player = _Player(path, self._still, speed, loop)

    @property
    def animated(self) -> bool:
        return self.player is not None

    def frame(self) -> tuple:
        """(RGBA picture, serial, Prepared or None, the Spec it was prepared for)."""
        return self.player.frame() if self.player else (self._still, 0, None, None)

    def close(self) -> None:
        if self.player:
            self.player.close()


class OverlayError(Exception):
    """An overlay file could not be opened; the message says why."""


@dataclass
class _Entry:
    index: int  # the layer's place in the full list (hidden ones included)
    layer: Layer
    media: Media
    cache_key: tuple = ()
    prepared: Prepared | None = None


class OverlayStack:
    """The layers on the camera. `set_layers` (GUI thread) opens new files and closes dropped ones;
    `apply` (video thread) blends. Files that cannot be opened are left out and listed in `errors`.
    `rects` holds where each visible layer was last drawn, for dragging on the preview."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entries: list[_Entry] = []
        self._media: dict[tuple, Media] = {}
        self.errors: dict[str, str] = {}
        self.rects: dict[int, tuple[float, float, float, float]] = {}  # index -> (x, y, w, h), 0..1 of the frame

    def set_layers(self, layers: list[Layer]) -> None:
        wanted = {media_key(l): l for l in layers if l.visible}
        failed: set[str] = set()
        for key, l in wanted.items():
            if key in self._media or l.path in failed:
                continue
            try:
                self._media[key] = Media(l.path, l.speed, l.loop)
                self.errors.pop(l.path, None)
            except OverlayError as e:
                self.errors[l.path] = str(e)
                failed.add(l.path)
                log.warning("%s", e)
        with self._lock:
            old = {(e.index, media_key(e.layer)): e for e in self._entries}
            self._entries = []
            for i, l in enumerate(layers):
                media = self._media.get(media_key(l)) if l.visible else None
                if media is not None:
                    prev = old.get((i, media_key(l)))  # its cache stays valid: apply checks what it was made for
                    self._entries.append(_Entry(i, l, media, *((prev.cache_key, prev.prepared) if prev else ())))
            for key in set(self._media) - set(wanted):
                self._media.pop(key).close()
            shown = {e.index for e in self._entries}
            self.rects = {i: r for i, r in list(self.rects.items()) if i in shown}  # apply may add one meanwhile

    def __bool__(self) -> bool:
        return bool(self._entries)

    def has_under(self) -> bool:
        """Any layer under the effects (the pipeline then blends it before the colour table)."""
        return any(e.layer.under for e in self._entries)

    def has_over(self) -> bool:
        return any(not e.layer.under for e in self._entries)

    def apply(self, buf: np.ndarray, w: int, h: int, under: bool = False) -> None:
        """Blend the layers on top (or, with `under`, the ones under the effects) onto `buf`."""
        for x, y, p in self.prepared(w, h, under):
            blend(buf, w, h, x, y, p)

    def prepared(self, w: int, h: int, under: bool = False) -> list[tuple[int, int, Prepared]]:
        """(x, y, Prepared) of each layer on top (or under the effects) for a w x h frame, bottom first: what
        `apply` blends, or what gpu.py's overlay pass draws. Video thread."""
        with self._lock:
            entries = [e for e in self._entries if e.layer.under == under]
        out = []
        for e in entries:
            x, y, bw, bh = place(e.layer, w, h, *e.media.size)
            target = Spec(*layer_size(e.layer, w, *e.media.size), *e.layer.spec)
            if e.media.player is not None:
                e.media.player.want = target  # its thread prepares the next frames for this
            rgba, serial, ready, made_for = e.media.frame()
            key = (target, serial)
            if key != e.cache_key or e.prepared is None:
                e.prepared = ready if made_for == target else prepare(rgba, target, e.media.animated)
                e.cache_key = key
            out.append((x, y, e.prepared))
            self.rects[e.index] = (x / w, y / h, bw / w, bh / h)
        return out

    def layer_at(self, x: float, y: float) -> int | None:
        """The index of the top visible layer drawn at (x, y) (0..1 of the frame), or None."""
        with self._lock:
            order = [e.index for e in sorted(self._entries, key=lambda e: (not e.layer.under, e.index))]
        for i in reversed(order):  # the top one first: layers on top, then the ones under the effects
            r = self.rects.get(i)
            if r is not None and r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3]:
                return i
        return None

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
