# Contributing to Pixe11

Thanks for helping. This page tells you how to build, test and send a change.

## Before you start

- For a bug, open an issue with the **Bug report** form. Add your Windows version, phone model and the log.
- For a new feature, open an issue with the **Feature request** form first, so we can agree on the idea.
- Small fixes (typos, docs) can go straight to a pull request.

## Project layout

| Folder | What it is | Language |
|---|---|---|
| `android/` | Phone app | Kotlin, no third-party libraries |
| `pc/` | Windows app | Python 3.14, PySide6, managed with [uv](https://docs.astral.sh/uv/) |
| `pc/native/` | Virtual camera drivers | C++ (Visual Studio 2022) |
| `protocol.md` | Phone-to-PC wire protocol | |

`CLAUDE.md` has the detailed architecture notes. `ROADMAP.md` is the living plan.

## Build and test

PC app (from `pc/`):

```
uv sync
uv run python -m phonecam              # run from source
uv run pytest -q tests/test_effects.py  # one test file (prefer this while you work)
uv run pytest -q                        # full suite, about 20 minutes
```

Phone app (from `android/`):

```
gradlew.bat testDebugUnitTest
gradlew.bat assembleDebug
```

Virtual cameras (PowerShell, from the repo root): `pc\tools\build_vcam.ps1`, then `pc\tools\install_vcam.ps1`.

## Rules for a change

1. Keep the phone and PC protocol backward compatible. New JSON keys are optional on both sides, and
   `protocol.md` documents each one. Shared test vectors live in `protocol/vectors.json`.
2. Frames stay NV12 from decode to output. Do not convert to RGB per frame on the CPU.
3. The GPU and CPU effect paths must give the same picture (see `pc/tests/test_gpu.py`).
4. Colours, spacing and fonts come from tokens in `pc/phonecam/theme.py`. Do not hard-code colours.
5. Add or update tests with your change. Update `ROADMAP.md` marks when you finish a roadmap item.
6. Write user-facing text in short, plain sentences.

## Pull requests

- One topic per pull request. Keep it small enough to review.
- Describe what changed and how you tested it (PC tests, Android unit tests, a real phone, which apps).
- By sending a pull request you agree that your work is released under the [MIT License](LICENSE).

## Code of conduct

Be kind and respectful. Criticise code, not people. Maintainers can remove comments or block users that
harass others.
