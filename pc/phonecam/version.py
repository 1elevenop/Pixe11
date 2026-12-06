"""The app version. Its one source is the VERSION file at the repo root, which the Android build reads
too; the packaged app carries a copy next to its other data (phonecam.spec)."""
from __future__ import annotations

import sys
from pathlib import Path


def _read() -> str:
    roots = [Path(__file__).resolve().parents[2]]  # source checkout: <repo>/pc/phonecam/version.py
    if getattr(sys, "frozen", False):
        roots.insert(0, Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)))
    for root in roots:
        try:
            return (root / "VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            continue
    return "0.0.0"


__version__ = _read()
