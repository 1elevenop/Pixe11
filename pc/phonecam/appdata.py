"""Where the app keeps its files (log, presets): %LOCALAPPDATA%\\Pixe11.

The app was called EyeX1 before. On first use the old %LOCALAPPDATA%\\EyeX1 folder is renamed to Pixe11,
so presets and the log carry over."""
from __future__ import annotations

import os
from pathlib import Path

NAME = "Pixe11"
OLD_NAMES = ("EyeX1",)


def data_dir(base: Path | None = None) -> Path:
    base = base or Path(os.environ.get("LOCALAPPDATA") or Path.home())
    new = base / NAME
    if not new.exists():
        for old in OLD_NAMES:
            if (base / old).is_dir():
                try:
                    (base / old).rename(new)
                except OSError:
                    pass  # in use or no rights: start fresh, the old folder stays
                break
    return new
