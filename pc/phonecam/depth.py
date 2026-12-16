"""Depth: a depth map from an AI model on the PC, shown as colours or as fog (ROADMAP §7 C).

The model is Depth Anything V2 Small (Apache-2.0), ONNX fp16, run with ONNX Runtime: DirectML on the GPU
(NVIDIA, AMD, Intel) when there is one, else the CPU. It is not bundled: the app downloads it once, after
asking, into %LOCALAPPDATA%\\Pixe11\\models (`download_model`, checked against MODEL_SHA256).

Threads: a `DepthEstimator` runs the model on its own thread. The video thread offers it the frame
(`offer`), already scaled down to the model's size on the video thread (one swscale call, only when the
estimator is free and its rate allows), and uses the latest finished map (`latest`); it never waits.
The map is smoothed over time (`DepthSmoother`) so colours and fog don't flicker.

Where it sits: transform -> Zoom & Pan -> lens -> colour table -> look effects -> **depth** -> aspect bars.
The model sees the frame before the depth effect (never its own fog or colours).

The effect is two 256-entry tables indexed by the depth code d (0 = far, 255 = near): a colour (Y, U, V)
and a weight a (0..256), applied per pixel as (v * (256 - a) + colour * a + 128) >> 8. Depth view: the
colour is a palette (near = warm), a = the blend. Depth fog: one colour, a grows with distance. Background
blur: the "colour" is the picture blurred (a mipmap level, as the GPU samples it; `blurred` copies that on the
CPU) and a grows with distance, so the far parts go soft. The small
map is upsampled bilinearly (texel centres, clamped at the edges) to the luma and to the chroma size;
`apply` is the CPU path, gpu.GpuEffects.depth the GPU one (the same tables and integer maths).

Settings (effects.Adjustments, all 0 = default):
- depth: 0 off, 1 on;  depth_mode: 0 Depth view, 1 Depth fog, 2 Background blur;
- depth_blur 0..100: how soft the background gets (0 = gently; blur mode);
- depth_palette: index into PALETTES;  depth_blend 0..100: how much of the picture shows through (view);
- depth_fog -100..100: how thick the fog gets (0 = 80 %);  depth_distance -100..100: where it starts
  (0 = half way back, -100 = right in front, +100 = only the far back);
- depth_fog_colour: index into FOG_COLOURS.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import appdata, heat
from .lut import _to_u8, rgb_to_yuv

log = logging.getLogger("phonecam.depth")

SECTION = "Depth"
KEYS = ("depth", "depth_mode", "depth_palette", "depth_blend", "depth_fog", "depth_distance", "depth_fog_colour",
        "depth_blur")
HINT = "An AI model guesses how far away each part of the picture is. Runs on this PC."

MODEL_NAME = "Depth Anything V2 Small"
MODEL_LICENCE = "Apache-2.0"
MODEL_FILE = "depth-anything-v2-small-fp16.onnx"
MODEL_URL = ("https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/"
             "4472b7362082ad9968fee890ca0f1e5aca36b93d/onnx/model_fp16.onnx")  # a pinned revision
MODEL_SHA256 = "2df6223f206b5164e21f664ace61dabeb9bb6a49b8b5a3e00510b4807d0f5b04"
MODEL_BYTES = 49_642_442

VIEW, FOG, BLUR = 0, 1, 2
MODES = [("Depth view", VIEW), ("Depth fog", FOG), ("Background blur", BLUR)]
# Depth view palettes: heat.py's, read with near = the hot end
PALETTES = [("Rainbow", 2), ("Ironbow", 1), ("Heat", 0), ("Light near", 3), ("Dark near", 4)]
# Fog colours (R'G'B' 0..1); None = the app's accent colour (passed in by the UI)
FOG_COLOURS: list[tuple[str, tuple[float, float, float] | None]] = [
    ("White", (0.93, 0.94, 0.95)), ("Grey", (0.55, 0.56, 0.58)), ("Black", (0.0, 0.0, 0.0)),
    ("Blue haze", (0.56, 0.68, 0.84)), ("Accent", None)]

# Model input sizes (multiples of 14): the long side; the short side follows the frame's shape.
GPU_LONG, CPU_LONG = 364, 266
GPU_FPS, CPU_FPS = 30.0, 12.0  # at most this many depth maps a second
_MEAN = np.array([0.485, 0.456, 0.406], np.float32)  # ImageNet normalisation (the model's preprocessing)
_STD = np.array([0.229, 0.224, 0.225], np.float32)


# -- the model file ----------------------------------------------------------------------------------

def models_dir() -> Path:
    return appdata.data_dir() / "models"


def model_path() -> Path:
    return models_dir() / MODEL_FILE


def model_ready(path: Path | None = None) -> bool:
    """The model is on disk with the right size (its hash was checked when it was downloaded)."""
    p = path or model_path()
    try:
        return p.is_file() and p.stat().st_size == MODEL_BYTES
    except OSError:
        return False


class DownloadError(RuntimeError):
    pass


class DownloadCancelled(DownloadError):
    pass


def download_model(dest: Path | None = None, progress: Callable[[int, int], None] | None = None,
                   cancel: threading.Event | None = None, url: str = MODEL_URL, sha256: str = MODEL_SHA256,
                   opener=urllib.request.urlopen, chunk: int = 1 << 16) -> Path:
    """Download the model to `dest` (default model_path()): into a .part file, checked against `sha256`,
    then renamed into place. `progress(done, total)` after each chunk; `cancel` set = stop (DownloadCancelled).
    Raises DownloadError with a plain message on any failure; a partial file is never left as the model."""
    dest = Path(dest or model_path())
    part = dest.with_name(dest.name + ".part")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": "Pixe11"})
        digest = hashlib.sha256()
        done = 0
        with opener(req, timeout=30) as resp, open(part, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0) or MODEL_BYTES
            while True:
                if cancel is not None and cancel.is_set():
                    raise DownloadCancelled("cancelled")
                data = resp.read(chunk)
                if not data:
                    break
                out.write(data)
                digest.update(data)
                done += len(data)
                if progress is not None:
                    progress(done, total)
        if digest.hexdigest() != sha256.lower():
            raise DownloadError("the downloaded file is not the expected model (checksum mismatch)")
        os.replace(part, dest)
        return dest
    except DownloadError:
        raise
    except OSError as e:  # urllib's URLError and HTTPError are OSErrors too
        raise DownloadError(f"download failed: {getattr(e, 'reason', None) or e}") from e
    finally:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass


# -- the effect tables -------------------------------------------------------------------------------

@dataclass(frozen=True)
class DepthTables:
    """Per depth code d (0 far .. 255 near): the colour as limited-range Y, U, V and the weight 0..256."""
    y: np.ndarray  # uint8 (256,)
    u: np.ndarray
    v: np.ndarray
    alpha: np.ndarray  # uint16 (256,), 0..256
    mixed: np.ndarray  # uint8 (3, 65536): the blend for Y, U, V, indexed by d << 8 | the pixel's value (apply)
    blur: float = 0.0  # Background blur: the mipmap level (LOD) blended in; 0 = a colour mode

    def texture(self) -> np.ndarray:
        """(1, 256, 4) float32 of Y, U, V, alpha (exact integers) for gpu.py."""
        return np.ascontiguousarray(np.stack([self.y, self.u, self.v, self.alpha], -1)
                                    .astype(np.float32)[None])


def fog_curve(fog: float, distance: float) -> np.ndarray:
    """Fog weight 0..1 per depth code (0 far .. 255 near) for the Fog and Distance sliders (-100..100)."""
    amax = 0.8 + 0.2 * fog / 100 if fog >= 0 else 0.8 * (1 + 0.9 * fog / 100)
    start = 0.45 + 0.4 * distance / 100  # how far back (0 = nearest, 1 = farthest) the fog begins
    far = 1.0 - np.arange(256) / 255.0
    t = np.clip((far - start) / 0.45, 0.0, 1.0)
    return amax * t * t * (3 - 2 * t)


def effect_tables(adj, accent: tuple[float, float, float] = (0.15, 0.4, 1.0)) -> DepthTables | None:
    """The tables for `adj` (effects.Adjustments); None when Depth is off. `accent` = the Accent fog colour."""
    if not adj.depth:
        return None
    if int(adj.depth_mode) == BLUR:
        a = np.clip(np.rint(fog_curve(100, adj.depth_distance) * 256), 0, 256).astype(np.uint16)
        zero = np.zeros(256, np.uint8)
        return DepthTables(zero, zero, zero, a, np.zeros((3, 0), np.uint8), blur_level(adj.depth_blur))
    if int(adj.depth_mode) == FOG:
        _name, rgb = FOG_COLOURS[int(adj.depth_fog_colour) % len(FOG_COLOURS)]
        rgb = np.array(accent if rgb is None else rgb, np.float32)
        colours = np.broadcast_to(rgb, (256, 3))
        alpha = fog_curve(adj.depth_fog, adj.depth_distance)
    else:
        _name, index = PALETTES[int(adj.depth_palette) % len(PALETTES)]
        colours = heat.palette_table(index, 256)  # position 0 = cold = far
        alpha = np.full(256, 1.0 - adj.depth_blend / 100)
    yuv = _to_u8(rgb_to_yuv(np.asarray(colours, np.float32)))
    a = np.clip(np.rint(alpha * 256), 0, 256).astype(np.int32)
    v = np.arange(256, dtype=np.int32)
    mixed = np.stack([((v[None] * (256 - a[:, None]) + yuv[:, c, None].astype(np.int32) * a[:, None] + 128) >> 8)
                      .astype(np.uint8).ravel() for c in range(3)])
    return DepthTables(yuv[:, 0].copy(), yuv[:, 1].copy(), yuv[:, 2].copy(), a.astype(np.uint16), mixed)


def blur_level(amount: float) -> float:
    """The Blur slider (0..100) as a mipmap level: 2 (a gentle blur) .. 5 (very soft)."""
    return 2.0 + 3.0 * max(0.0, min(100.0, amount)) / 100.0


# -- the effect on a frame (CPU) ---------------------------------------------------------------------

def _axis(n_out: int, n_in: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Bilinear taps along one axis, texel centres aligned and clamped at the edges (as GL_LINEAR with
    CLAMP_TO_EDGE): (index of the left tap, of the right tap, weight of the right tap 0..256)."""
    pos = (np.arange(n_out, dtype=np.float64) + 0.5) * n_in / n_out - 0.5
    pos = np.clip(pos, 0, n_in - 1)
    i0 = np.floor(pos).astype(np.intp)
    i1 = np.minimum(i0 + 1, n_in - 1)
    f = np.rint((pos - i0) * 256).astype(np.int32)
    return i0, i1, f


_up_cache: dict = {}


def upsample(dmap: np.ndarray, w: int, h: int) -> np.ndarray:
    """The u8 map bilinearly scaled to w x h (uint8), with 8-bit weights, rounded."""
    mh, mw = dmap.shape
    key = (mw, mh, w, h)
    taps = _up_cache.get(key)
    if taps is None:
        if len(_up_cache) > 8:
            _up_cache.clear()
        taps = _up_cache[key] = (_axis(w, mw), _axis(h, mh))
    (x0, x1, fx), (y0, y1, fy) = taps
    d = dmap.astype(np.int32)
    rows = d[:, x0] * (256 - fx) + d[:, x1] * fx  # (mh, w), x256
    out = rows[y0] * (256 - fy)[:, None] + rows[y1] * fy[:, None]  # x65536
    return ((out + 32768) >> 16).astype(np.uint8)


def apply(frame: np.ndarray, w: int, h: int, dmap: np.ndarray, tables: DepthTables,
          threads: int | None = None) -> np.ndarray:
    """The depth effect on an NV12 buffer (h*3//2, w); returns a new buffer, `frame` is not modified.
    Per sample one lookup in `tables.mixed` at (depth code << 8 | value), the blend of the GPU pass;
    in row stripes over threads for big frames (numpy releases the GIL)."""
    if w % 2 or h % 2 or frame.shape[0] < h * 3 // 2 or frame.shape[1] < w or frame.dtype != np.uint8:
        raise ValueError(f"expected a uint8 NV12 buffer of shape {(h * 3 // 2, w)}, got {frame.shape}")
    if tables.blur > 0:
        return _apply_blur(frame, w, h, dmap, tables)
    out = np.empty((h * 3 // 2, w), np.uint8)
    dy, dc = upsample(dmap, w, h), upsample(dmap, w // 2, h // 2)
    y, uv, out_y, out_uv = frame[:h, :w], frame[h:h * 3 // 2, :w], out[:h], out[h:]
    mix_y, mix_u, mix_v = tables.mixed

    def rows(a: int, b: int) -> None:  # chroma rows a..b and the luma rows over them
        _mix(dy[2 * a:2 * b], y[2 * a:2 * b], mix_y, out_y[2 * a:2 * b])
        _mix(dc[a:b], uv[a:b, 0::2], mix_u, out_uv[a:b, 0::2])
        _mix(dc[a:b], uv[a:b, 1::2], mix_v, out_uv[a:b, 1::2])

    from . import lens  # its thread pool and stripes

    if threads is None:
        threads = lens._THREADS if w * h >= 640 * 360 else 1
    if threads <= 1:
        rows(0, h // 2)
    else:
        for f in [lens._executor().submit(rows, a, b) for a, b in lens._stripes(h // 2, threads * 2)]:
            f.result()
    return out


def _mips(plane: np.ndarray, top: int) -> list[np.ndarray]:
    """Levels 0..top of a uint8 plane, each half the size of the one before (rounded down, at least 1) and
    each texel the rounded mean of the 2 x 2 below it (edge texels repeated), as gpu.py's _HALF pass."""
    levels = [plane]
    for _ in range(top):
        p = levels[-1].astype(np.uint16)
        h, w = p.shape
        r0 = np.arange(max(1, h // 2)) * 2
        c0 = np.arange(max(1, w // 2)) * 2
        r1, c1 = np.minimum(r0 + 1, h - 1), np.minimum(c0 + 1, w - 1)
        q = p[r0][:, c0] + p[r1][:, c0] + p[r0][:, c1] + p[r1][:, c1]
        levels.append(((q + 2) >> 2).astype(np.uint8))
    return levels


def _sampler(level: np.ndarray, w: int, h: int):
    """rows(a, b): output rows a..b of `level` sampled bilinearly at a w x h output's texel centres
    (GL_LINEAR, 8-bit weights), x256 (int32)."""
    lh, lw = level.shape
    (x0, x1, fx), (y0, y1, fy) = _axis(w, lw), _axis(h, lh)
    d = level.astype(np.int32)
    cols = d[:, x0] * (256 - fx) + d[:, x1] * fx  # (lh, w), small: once

    def rows(a: int, b: int) -> np.ndarray:
        return (cols[y0[a:b]] * (256 - fy[a:b])[:, None] + cols[y1[a:b]] * fy[a:b, None] + 128) >> 8
    return rows


def _blur_rows(plane: np.ndarray, lod: float):
    """rows(a, b): rows a..b of `plane` (uint8) blurred at level `lod`: levels floor(lod) and the next
    (`_mips`) sampled bilinearly at the plane's texel centres and mixed by the fraction, in integers, as
    gpu.py's blur pass. uint8."""
    h, w = plane.shape
    k = int(math.floor(lod))
    f = int(round((lod - k) * 256))
    levels = _mips(plane, k + 1)
    lo, hi = _sampler(levels[k], w, h), _sampler(levels[k + 1], w, h)

    def rows(a: int, b: int) -> np.ndarray:
        v = lo(a, b)
        if f > 0:
            v = (v * (256 - f) + hi(a, b) * f + 128) >> 8
        return ((v + 128) >> 8).astype(np.uint8)
    return rows


def blurred(plane: np.ndarray, lod: float) -> np.ndarray:
    """`plane` blurred at level `lod` (`_blur_rows`), whole."""
    return _blur_rows(plane, lod)(0, plane.shape[0])


def _apply_blur(frame: np.ndarray, w: int, h: int, dmap: np.ndarray, tables: DepthTables) -> np.ndarray:
    """Background blur on the CPU: per sample (v * (256 - a) + blurred * a + 128) >> 8, a from the depth;
    in row stripes over threads."""
    out = np.empty((h * 3 // 2, w), np.uint8)
    y, uv = frame[:h, :w], frame[h:h * 3 // 2, :w]
    alpha = tables.alpha.astype(np.int32)
    dc = upsample(dmap, w // 2, h // 2)
    planes = []
    for src, dst, dm in ((y, out[:h], upsample(dmap, w, h)), (uv[:, 0::2], out[h:, 0::2], dc),
                         (uv[:, 1::2], out[h:, 1::2], dc)):
        src = np.ascontiguousarray(src)
        planes.append((src, dst, dm, _blur_rows(src, tables.blur)))

    def part(a: int, b: int) -> None:  # chroma rows a..b and the luma rows over them
        for i, (src, dst, dm, blur) in enumerate(planes):
            r0, r1 = (2 * a, 2 * b) if i == 0 else (a, b)
            al = alpha[dm[r0:r1]]
            dst[r0:r1] = ((src[r0:r1].astype(np.int32) * (256 - al) + blur(r0, r1).astype(np.int32) * al + 128)
                          >> 8).astype(np.uint8)

    from . import lens

    for fut in [lens._executor().submit(part, a, b) for a, b in lens._stripes(h // 2, lens._THREADS * 2)]:
        fut.result()
    return out


def _mix(d: np.ndarray, src: np.ndarray, table: np.ndarray, dst: np.ndarray) -> None:
    idx = d.astype(np.uint16)
    idx <<= 8
    idx |= src
    dst[...] = table[idx]


# -- smoothing ---------------------------------------------------------------------------------------

class DepthSmoother:
    """Raw model output (relative inverse depth, any scale) -> a steady u8 map (0 far .. 255 near).

    Each raw map has its own scale, so the 2nd and 98th percentiles are smoothed first (RANGE_TAU), the
    raw map is normalised with the smoothed range, and only then the normalised maps are smoothed
    (MAP_TAU, kept short: it lags moving people)."""

    RANGE_TAU = 0.5
    MAP_TAU = 0.06

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._lo = self._hi = None
        self._map: np.ndarray | None = None
        self._t = 0.0

    def update(self, raw: np.ndarray, now: float | None = None) -> np.ndarray:
        now = time.monotonic() if now is None else now
        raw = np.asarray(raw, np.float32)
        lo, hi = (float(v) for v in np.percentile(raw, (2, 98)))
        if self._map is None or self._map.shape != raw.shape:
            self._lo, self._hi, self._map = lo, hi, None
            k_range = k_map = 1.0
        else:
            dt = min(max(now - self._t, 0.0), 1.0)
            k_range = 1.0 - math.exp(-dt / self.RANGE_TAU) if self.RANGE_TAU > 0 else 1.0
            k_map = 1.0 - math.exp(-dt / self.MAP_TAU) if self.MAP_TAU > 0 else 1.0
            self._lo += k_range * (lo - self._lo)
            self._hi += k_range * (hi - self._hi)
        self._t = now
        span = max(self._hi - self._lo, 1e-6)
        d = np.clip((raw - self._lo) / span, 0.0, 1.0)
        if self._map is None or k_map >= 1.0:
            self._map = d
        else:
            self._map += np.float32(k_map) * (d - self._map)
        return (self._map * 255 + 0.5).astype(np.uint8)


# -- the model ---------------------------------------------------------------------------------------

def model_size(w: int, h: int, long_side: int) -> tuple[int, int]:
    """(width, height) of the model input for a w x h frame: the long side `long_side`, the short side
    following the frame's shape, both multiples of 14."""
    if w >= h:
        return long_side, max(14, round(long_side * h / w / 14) * 14)
    return max(14, round(long_side * w / h / 14) * 14), long_side


class OnnxBackend:
    """Depth Anything V2 through ONNX Runtime. Made and used on the estimator thread only.

    DirectML when it is there and works ("GPU"), else the CPU ("CPU"). The input size is fixed per
    session (free-dimension overrides make DirectML several times faster), so a frame of another shape
    makes a new session."""

    def __init__(self, path: Path | None = None, prefer_gpu: bool = True):
        import onnxruntime as ort  # here, not at import: it loads its DLLs

        self._ort = ort
        self.path = str(path or model_path())
        self.gpu = prefer_gpu and not os.environ.get("PIXE11_NO_GPU") and \
            "DmlExecutionProvider" in ort.get_available_providers()
        self._session = None
        self._size: tuple[int, int] | None = None
        self._threads = max(2, (os.cpu_count() or 4) // 2)  # leave the rest for the video thread's work

    @property
    def provider(self) -> str:
        return "GPU" if self.gpu else "CPU"

    @property
    def long_side(self) -> int:
        return GPU_LONG if self.gpu else CPU_LONG

    @property
    def max_fps(self) -> float:
        return GPU_FPS if self.gpu else CPU_FPS

    def _make(self, size: tuple[int, int]):
        ort = self._ort
        so = ort.SessionOptions()
        so.enable_mem_pattern = False
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        so.log_severity_level = 3
        for name, value in (("batch_size", 1), ("height", size[1]), ("width", size[0])):
            so.add_free_dimension_override_by_name(name, value)
        if self.gpu:
            try:
                return ort.InferenceSession(self.path, so, providers=["DmlExecutionProvider"])
            except Exception as e:
                log.warning("depth: DirectML failed (%s); using the CPU", e)
                self.gpu = False
                return None
        # ORT_ENABLE_ALL breaks this fp16 model on the CPU (a layer-norm fusion); basic optimisation works
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
        so.intra_op_num_threads = self._threads
        return ort.InferenceSession(self.path, so, providers=["CPUExecutionProvider"])

    def run(self, rgb: np.ndarray) -> np.ndarray:
        """uint8 RGB (h, w, 3) at model_size -> raw relative inverse depth (h, w) float32."""
        size = (rgb.shape[1], rgb.shape[0])
        if self._session is None or size != self._size:
            self._session = None
            self._session = self._make(size)
            if self._session is None:  # DirectML failed: the CPU, at its own size from the next frame
                self._session = self._make(size)
            self._size = size
            log.info("depth model ready: %s, %dx%d", self.provider, *size)
        x = (rgb.astype(np.float32) * np.float32(1 / 255) - _MEAN) / _STD
        x = np.ascontiguousarray(x.transpose(2, 0, 1)[None])
        try:
            return self._session.run(None, {"pixel_values": x})[0][0]
        except Exception:
            if not self.gpu:
                raise
            log.exception("depth: DirectML run failed; using the CPU")
            self.gpu = False
            self._session = None
            return self.run(rgb)


@dataclass(frozen=True)
class DepthMap:
    data: np.ndarray  # uint8 (h, w): 0 far .. 255 near
    seq: int  # 1, 2, ... per finished map
    provider: str  # "GPU" or "CPU": where the model ran


class DepthEstimator:
    """The model on its own thread, latest frame wins.

    The video thread calls `offer(buf, w, h)` every frame (cheap: it only scales a frame down when the
    estimator is free and its rate allows) and `latest()` for the newest smoothed map (None until the first
    one). `backend_factory()` makes the model on the estimator thread (OnnxBackend by default; tests pass a
    fake with the same `run`, `provider`, `long_side`, `max_fps`)."""

    def __init__(self, backend_factory: Callable[[], object] | None = None) -> None:
        self._factory = backend_factory or OnnxBackend
        self._cond = threading.Condition()
        self._input: tuple[np.ndarray, int] | None = None  # (rgb, generation)
        self._busy = False
        self._next_at = 0.0
        self._latest: DepthMap | None = None
        self._seq = 0
        self._gen = 0  # bumped by reset(): drops maps of older frames
        self._smoother = DepthSmoother()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._backend = None
        self.ready = False  # the model is loaded
        self.error = ""  # why it stopped, if it did
        self.on_error: Callable[[str], None] = lambda _text: None  # called once, from the estimator thread
        self.ms = 0.0  # the last map's time (scale + inference + smoothing), for the bench tool

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="phonecam-depth", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        thread, self._thread = self._thread, None
        if thread is not None:
            self._stop.set()
            with self._cond:
                self._cond.notify_all()
            thread.join(timeout)

    @property
    def running(self) -> bool:
        return self._thread is not None and not self.error

    @property
    def provider(self) -> str:
        m = self._latest
        return m.provider if m is not None else ""

    def reset(self) -> None:
        """Forget the map and the smoothing (a new source, or Depth switched on again)."""
        with self._cond:
            self._gen += 1
            self._latest = None
            self._input = None
            self._smoother = DepthSmoother()

    def latest(self) -> DepthMap | None:
        return self._latest

    def wants(self) -> bool:
        return self.ready and not self._busy and self._input is None and time.monotonic() >= self._next_at

    def offer(self, buf: np.ndarray, w: int, h: int) -> bool:
        """Hand the estimator this NV12 frame if it wants one now; True when taken."""
        backend = self._backend
        if backend is None or not self.wants():
            return False
        mw, mh = model_size(w, h, backend.long_side)
        import av

        frame = av.VideoFrame.from_ndarray(np.ascontiguousarray(buf[:h * 3 // 2, :w]), format="nv12")
        rgb = frame.reformat(width=mw, height=mh, format="rgb24", interpolation="AREA",
                             src_colorspace="ITU709", src_color_range="MPEG").to_ndarray()
        with self._cond:
            if self._input is not None or self._busy:
                return False
            self._input = (rgb, self._gen)
            self._next_at = time.monotonic() + 1.0 / backend.max_fps
            self._cond.notify()
        return True

    def _loop(self) -> None:
        try:
            self._backend = self._factory()
            self.ready = True
        except Exception as e:
            self._fail(f"Depth: the model could not start ({e})")
            return
        while not self._stop.is_set():
            with self._cond:
                while self._input is None and not self._stop.is_set():
                    self._cond.wait(0.2)
                if self._stop.is_set():
                    return
                (rgb, gen), self._input = self._input, None
                self._busy = True
            t0 = time.perf_counter()
            try:
                raw = self._backend.run(rgb)
                with self._cond:
                    if gen != self._gen:
                        continue
                    u8 = self._smoother.update(raw)
                    self._seq += 1
                    self._latest = DepthMap(u8, self._seq, self._backend.provider)
                self.ms = (time.perf_counter() - t0) * 1000
            except Exception as e:
                log.exception("depth model failed")
                self._fail(f"Depth stopped: {e}")
                return
            finally:
                with self._cond:
                    self._busy = False

    def _fail(self, text: str) -> None:
        self.error = text
        self.ready = False
        log.warning("%s", text)
        try:
            self.on_error(text)
        except Exception:
            log.exception("depth error callback raised")
