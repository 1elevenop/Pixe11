"""Effect presets: built-in film recipes, JSON serialization, and user preset storage (may carry overlay layers)."""
from __future__ import annotations

from collections.abc import Callable, Iterable
import hashlib
import json
import logging
import math
import os
import re
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from . import overlay
from .effects import SLIDERS, SLIDERS_BY_KEY, Adjustments

logger = logging.getLogger("phonecam.presets")

FRAME_KEYS: frozenset[str] = frozenset({"fx_zoom", "fx_pan_x", "fx_pan_y"})
_FORMAT_VERSION = 1
_RECIPE_KEYS = (
    "exposure", "contrast", "highlights", "shadows", "whites", "blacks",
    "temperature", "tint", "vibrance", "saturation",
    "fx_clarity", "fx_grain", "fx_grain_size", "fx_vignette",
)


class PresetError(Exception):
    """Raised when a preset file or operation is invalid."""


@dataclass(frozen=True)
class Preset:
    """A named effect recipe; may carry ASCII text and overlay layers."""
    name: str
    values: dict[str, float]
    builtin: bool = False
    text: str = ""  # the ASCII effect's custom characters (JSON "ascii_text"; absent in older files)
    overlays: tuple[overlay.Layer, ...] = ()  # overlay layers (JSON "overlays"; absent when empty)


def _clamp(key: str, value: float) -> float:
    """Round to the slider's step (as the slider shows it) and keep within its range."""
    s = SLIDERS_BY_KEY[key]
    value = round(round(value / s.step) * s.step, 2)
    return float(min(s.hi, max(s.lo, value)))


def _recipe(name: str, *nums: float) -> Preset:
    return Preset(name=name, values={k: float(v) for k, v in zip(_RECIPE_KEYS, nums, strict=True)}, builtin=True)


BUILTINS: list[Preset] = [
    _recipe("Kodak Gold 200",    0.20,  10, -30, 20,  10, -12,  18,  5,  15,    5,  -5, 35, 25, -12),
    _recipe("Kodak Portra 400",  0.30, -15, -35, 30, -15,  18,  10,  6,  12,   -8,  -8, 30, 25, -10),
    _recipe("Fuji Superia 400",  0.15,  12, -30, 18,   5, -15,  -5, -5,  12,   -5,   3, 32, 25, -15),
    _recipe("Polaroid Vintage",  0.25, -20, -35, 30,  15,  25,  12,  8, -10,  -12, -12, 25, 30,  -8),
    _recipe("90s Disposable",    0.35,  20, -25, 10,  15, -20,   8,  4,  10,    8,  10, 40, 28, -15),
    _recipe("Y2K Digicam",       0.40,  25, -15, 10,  20, -20,  -8,  3,  20,   12,  12, 12, 20,  -8),
    _recipe("CineStill 800T",    0.10,  25, -45, 20,  10, -25, -12, 10,  12,   -5,   5, 40, 30, -20),
    _recipe("Black & White",     0.20,  25, -30, 20,  15, -25,   0,  0,   0, -100,  10, 45, 28, -18),
    _recipe("Instax Pastel",     0.40, -25, -25, 35,  15,  20,   8, 10, -10,  -12, -15, 18, 25,  -5),
    _recipe("Faded 90s Film",    0.25, -20, -30, 30, -10,  30,  10,  3, -15,  -15, -10, 38, 28, -12),
    _recipe("Dreamy Soft Focus", 0.35, -25, -20, 35,  15,  20,   7,  8,   5,   -8, -25, 20, 25, -10),
]
# ASCII styles (ascii_fx.py): green terminal in small cells, black type on paper, the picture's own colours.
# ascii_fg is 0xFFFFFF - the text colour (0 = white); ascii_bg is the fill colour.
BUILTINS += [Preset(name, {"ascii": 1.0, **values}, builtin=True) for name, values in [
    ("Matrix", {"ascii_size": -2.0, "ascii_colour": 2.0, "ascii_contrast": 30.0}),
    ("Typewriter", {"ascii_size": 2.0, "ascii_colour": 1.0, "ascii_fg": float(0xFFFFFF - 0x1A1A1A),
                    "ascii_background": 2.0, "ascii_bg": float(0xF4F1E8), "ascii_invert": 1.0, "ascii_contrast": 20.0}),
    ("Colour ASCII", {"ascii_contrast": 20.0}),
]]


def from_adjustments(name: str, adj: Adjustments, text: str = "",
                     overlays: Iterable[overlay.Layer] = ()) -> Preset:
    values = {s.key: float(getattr(adj, s.key)) for s in SLIDERS if s.key not in FRAME_KEYS}
    return Preset(name=name, values=values, text=text, overlays=tuple(overlays))


def apply(preset: Preset | None, current: Adjustments) -> Adjustments:
    kwargs: dict[str, float] = {k: float(getattr(current, k)) for k in FRAME_KEYS}
    if preset is not None:
        for k, v in preset.values.items():
            if k in SLIDERS_BY_KEY and k not in FRAME_KEYS:
                kwargs[k] = _clamp(k, float(v))
    return Adjustments(**kwargs)


def to_json(p: Preset) -> str:
    values = {k: float(v) for k, v in p.values.items() if k in SLIDERS_BY_KEY and k not in FRAME_KEYS}
    data = {"pixe11_preset": _FORMAT_VERSION, "name": p.name, "values": values}
    if p.text:
        data["ascii_text"] = p.text
    if p.overlays:
        data["overlays"] = overlay.layers_to_json(list(p.overlays))
    return json.dumps(data, indent=2) + "\n"


def from_json(text: str) -> Preset:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise PresetError("Invalid preset JSON") from exc
    if not isinstance(data, dict):
        raise PresetError("Preset JSON must be an object")
    version = data.get("pixe11_preset", data.get("eyex1_preset"))  # files saved before the rename say eyex1
    if isinstance(version, bool) or version != _FORMAT_VERSION:
        raise PresetError(f"Unsupported preset version: {version!r}")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise PresetError("Preset name is missing or blank")
    name = name.strip()
    raw_values = data.get("values")
    if not isinstance(raw_values, dict):
        raise PresetError("Preset values must be an object")
    values: dict[str, float] = {}
    for k, v in raw_values.items():
        if k not in SLIDERS_BY_KEY or k in FRAME_KEYS:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise PresetError(f"Invalid value for {k!r}: {v!r}")
        values[k] = _clamp(k, float(v))
    text = data.get("ascii_text", "")
    overlays = tuple(overlay.layers_from_json(data.get("overlays")))
    return Preset(name=name, values=values, text=text[:64] if isinstance(text, str) else "", overlays=overlays)


def safe_stem(name: str) -> str:
    """`name` made safe for a file name (no hash)."""
    return re.sub(r"[^A-Za-z0-9 _.-]", "_", name)[:64]


def _filename_for(name: str) -> str:
    safe = safe_stem(name)
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return f"{safe}_{digest}.json"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}_", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class PresetStore:
    """User presets in `folder`, one .json file each. The listing is cached: it is read when the store
    is first used and again on `refresh()` and after every change made through the store."""

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self._user: list[Preset] | None = None
        self._paths: dict[str, list[Path]] = {}  # casefolded name -> files carrying it

    def _iter_user_files(self):
        if not self.folder.is_dir():
            return
        for path in sorted(self.folder.glob("*.json")):
            try:
                yield path, from_json(path.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeDecodeError, PresetError) as exc:
                logger.warning("Skipping invalid preset file %s: %s", path, exc)

    def refresh(self) -> None:
        """Read the folder again: one entry per (casefolded) name, built-in names skipped."""
        builtin = {b.name.casefold() for b in BUILTINS}
        found: dict[str, Preset] = {}
        paths: dict[str, list[Path]] = {}
        for path, preset in self._iter_user_files():
            key = preset.name.casefold()
            if key in builtin:
                logger.warning("Skipping preset file %s: %r is a built-in name", path, preset.name)
                continue
            files = paths.setdefault(key, [])
            if path.name == _filename_for(preset.name):
                files.insert(0, path)  # the app's own file is the one that is written
            else:
                files.append(path)
            if key not in found or files[0] == path:
                found[key] = preset
        self._paths = paths
        self._user = sorted(found.values(), key=lambda p: (p.name.casefold(), p.name))

    def user(self) -> list[Preset]:
        if self._user is None:
            self.refresh()
        return list(self._user)

    def all(self) -> list[Preset]:
        return list(BUILTINS) + self.user()

    def get(self, name: str) -> Preset | None:
        for p in self.all():
            if p.name == name:
                return p
        return None

    def _files_for(self, name: str) -> list[Path]:
        self.user()
        return list(self._paths.get(name.strip().casefold(), []))

    def save(self, p: Preset) -> None:
        name = p.name.strip()
        if not name:
            raise PresetError("Preset name cannot be blank")
        if any(b.name.casefold() == name.casefold() for b in BUILTINS):
            raise PresetError(f"Cannot overwrite built-in preset {p.name!r}")
        files = self._files_for(name)
        _atomic_write(files[0] if files else self.folder / _filename_for(name),
                      to_json(replace(p, name=name, builtin=False)))
        self.refresh()

    def rename(self, old: str, new: str) -> None:
        old_files = self._files_for(old)
        existing = self.get(old.strip())
        if not old_files or existing is None:
            raise PresetError(f"User preset not found: {old!r}")
        new = new.strip()
        if old.strip() == new:
            return
        if err := _check_name(self, new, ignore_casefold=old.strip().casefold()):
            raise PresetError(err)
        target = old_files[0] if new.casefold() == old.strip().casefold() else self.folder / _filename_for(new)
        _atomic_write(target, to_json(replace(existing, name=new, builtin=False)))
        for path in old_files:
            if path != target:
                path.unlink(missing_ok=True)
        self.refresh()

    def delete(self, name: str) -> None:
        if any(b.name.casefold() == name.strip().casefold() for b in BUILTINS):
            raise PresetError(f"Cannot delete built-in preset {name!r}")
        for path in self._files_for(name):
            path.unlink(missing_ok=True)
        self.refresh()

    def import_file(self, path: Path,
                    keep_overlays: Callable[[tuple[overlay.Layer, ...]], bool] = lambda layers: False) -> Preset:
        """Store a preset file from elsewhere under a free name. Its overlay layers stay only when they are
        pictures, GIFs or videos on this PC and `keep_overlays` (given just those) says yes."""
        try:
            text = Path(path).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise PresetError(f"Cannot read preset file {path}: {exc}") from exc
        preset = from_json(text)
        existing = {p.name.casefold() for p in self.all()}
        name = preset.name
        if name.casefold() in existing:
            n = 2
            while f"{preset.name} ({n})".casefold() in existing:
                n += 1
            name = f"{preset.name} ({n})"
        layers = tuple(l for l in preset.overlays
                       if overlay.is_local_path(l.path) and overlay.is_media_file(l.path))
        if layers and not keep_overlays(layers):
            layers = ()
        imported = replace(preset, name=name, overlays=layers)
        self.save(imported)
        return imported

    def export_file(self, name: str, path: Path) -> None:
        preset = self.get(name)
        if preset is None:
            raise PresetError(f"Preset not found: {name!r}")
        _atomic_write(Path(path), to_json(preset))


def _check_name(store: PresetStore, name: str, *, ignore_casefold: str | None = None) -> str | None:
    stripped = name.strip()
    if not stripped:
        return "Preset name cannot be empty."
    folded = stripped.casefold()
    if any(b.name.casefold() == folded for b in BUILTINS):
        return f'"{stripped}" is a built-in preset.'
    if any(p.name.strip().casefold() == folded and p.name.strip().casefold() != ignore_casefold for p in store.user()):
        return f'A preset named "{stripped}" already exists.'
    return None


def check_name(store: PresetStore, name: str) -> str | None:
    return _check_name(store, name)
