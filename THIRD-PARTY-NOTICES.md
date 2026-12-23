# Third-party notices

Pixe11's own code is MIT-licensed (`LICENSE`). It uses, and the packaged builds include, the parts below.
Full licence texts are in `licenses/` and, for the Python packages, in each package's `*.dist-info` folder
inside the packaged PC app (`dist/Pixe11/_internal/`).

## PC app (`Pixe11.exe`)

| Component | Version | Licence | Source |
|---|---|---|---|
| PySide6 / Shiboken6 (Qt for Python) and the Qt 6 libraries | 6.12.0 | LGPL-3.0 (`licenses/LGPL-3.0.txt`, `licenses/GPL-3.0.txt`) | https://code.qt.io/cgit/pyside/pyside-setup.git |
| PyAV | 19.0.2 | BSD-3-Clause | https://github.com/PyAV-Org/PyAV |
| FFmpeg (libavcodec, libavformat, libavutil, libswscale, ...; bundled by PyAV) | 9.0.2 | LGPL-3.0-or-later | https://ffmpeg.org/download.html |
| x264 (bundled by PyAV, linked by libavcodec) | | GPL-2.0-or-later (`licenses/GPL-2.0.txt`) | https://code.videolan.org/videolan/x264 |
| x265 (bundled by PyAV, linked by libavcodec) | | GPL-2.0-or-later (`licenses/GPL-2.0.txt`) | https://bitbucket.org/multicoreware/x265_git |
| Other codec libraries bundled by PyAV (dav1d, SVT-AV1, libvpx, libwebp, opus, zlib, libiconv, libvpl, libvmaf, MinGW runtime) | | BSD / ISC / zlib / LGPL, see each project | https://github.com/PyAV-Org/pyav-ffmpeg |
| NumPy | 2.5.5 | BSD-3-Clause (and bundled parts: 0BSD, MIT, Zlib, CC0-1.0) | https://github.com/numpy/numpy |
| python-sounddevice | 0.5.6 | MIT | https://github.com/spatialaudio/python-sounddevice |
| PortAudio (bundled by sounddevice) | | MIT | https://github.com/PortAudio/portaudio |
| python-zeroconf | 0.154.0 | LGPL-2.1-or-later (`licenses/LGPL-2.1.txt`) | https://github.com/python-zeroconf/python-zeroconf |
| segno (draws the pairing QR code) | 1.6.6 | BSD-3-Clause, Copyright (c) 2016-2025 Lars Heuer | https://github.com/heuer/segno |
| ifaddr | 0.2.0 | MIT | https://github.com/ifaddr/ifaddr |
| cffi | 2.1.1 | MIT-0 | https://github.com/python-cffi/cffi |
| pycparser | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser |
| CPython runtime | 3.14 | PSF-2.0 | https://www.python.org |
| ONNX Runtime (`onnxruntime-directml`, runs the Depth effect's model) | 1.24.4 | MIT, Copyright (c) Microsoft Corporation (its `LICENSE` and `ThirdPartyNotices.txt` are in `_internal/onnxruntime/`) | https://github.com/microsoft/onnxruntime |
| DirectML (`DirectML.dll`, bundled in the `onnxruntime-directml` wheel) | | Microsoft's DirectML redistributable terms (the wheel names no separate licence for it) | https://github.com/microsoft/DirectML |
| Geist and Geist Mono fonts | | SIL OFL 1.1 (`pc/phonecam/fonts/LICENSE-OFL.txt`) | https://github.com/vercel/geist-font |
| Lucide icons (13 SVGs) | 0.468.0 | ISC (`pc/phonecam/assets/lucide/LICENSE-ISC.txt`) | https://lucide.dev |

**The packaged PC app as a whole.** PyAV's FFmpeg build links x264 and x265, which are GPL-2.0-or-later.
Pixe11 only decodes video and never calls those encoders, but they are loaded with libavcodec, so the
packaged `Pixe11.exe` folder is distributed under the terms of the GNU GPL version 2 or later. Pixe11's own
source stays MIT (which is GPL-compatible) and is published in this repository; the sources of the
GPL and LGPL parts are at the links above. The LGPL libraries (Qt, FFmpeg, zeroconf) are separate DLLs and
Python modules in `dist/Pixe11/_internal/` and can be replaced with your own builds.

## Depth model (downloaded on first use, not bundled)

The Depth effect uses **Depth Anything V2 Small** (ONNX, fp16) by Lihe Yang, Bingyi Kang, Zilong Huang,
Zhen Zhao, Xiaogang Xu, Jiashi Feng and Hengshuang Zhao, licensed under the **Apache License 2.0**
(`licenses/Apache-2.0.txt`). Only the Small model is Apache-2.0 (the Base, Large and Giant models are under
CC-BY-NC-4.0); Pixe11 uses Small only.

It is not part of the app or its downloads. The first time Depth is switched on, the app asks, then downloads
the ONNX export from https://huggingface.co/onnx-community/depth-anything-v2-small (pinned revision
`4472b7362082ad9968fee890ca0f1e5aca36b93d`, `onnx/model_fp16.onnx`, 49.6 MB, checked against its SHA-256)
into `%LOCALAPPDATA%\Pixe11\models\`. Original model: https://github.com/DepthAnything/Depth-Anything-V2.

## Voice model (bundled)

Noise removal for the phone's microphone uses **DeepFilterNet3** by Hendrik Schröter and contributors, licensed under
the **MIT License** or the Apache License 2.0; Pixe11 uses it under MIT (`pc/phonecam/assets/voice/LICENSE-MIT`).
Source: https://github.com/Rikorose/DeepFilterNet. Changed: the ONNX files keep their weights, but the time padding is
removed and the GRU states are inputs and outputs, so that they run one frame at a time
(`pc/tools/make_voice_model.py` makes and checks them).

## Virtual cameras

| Component | Licence | Source |
|---|---|---|
| softcam, base of the Pixe11 DirectShow camera (`pc/native/pixe11-cam`) | MIT, Copyright (c) 2020 tshino (`pc/native/pixe11-cam/LICENSE`) | https://github.com/tshino/softcam |
| VCamSample, base of the Pixe11 Windows camera (`pc/native/pixe11-mfcam`) | MIT, Copyright (c) 2024-2026 Simon Mourier (`pc/native/pixe11-mfcam/LICENSE`) | https://github.com/smourier/VCamSample |

## Phone app

One third-party library, ZXing (below). The Geist fonts are bundled under the SIL OFL 1.1
(`android/app/src/main/assets/licenses/geist-OFL.txt`). Three Lucide icons (smartphone, radio, timer)
are bundled as vector drawables under the ISC licence (`android/app/src/main/assets/licenses/lucide-ISC.txt`).

## QR code reader (phone app)

Scanning the pairing code uses **ZXing** ("Zebra Crossing") `com.google.zxing:core` 3.5.4, its barcode decoder only,
by the ZXing authors, licensed under the **Apache License 2.0** (`licenses/Apache-2.0.txt`). It is used unchanged.
Source: https://github.com/zxing/zxing.

## Not included

VB-Cable (VB-Audio Virtual Cable) is not part of Pixe11 and is not redistributed. Users install it
themselves from https://vb-audio.com/Cable/ under VB-Audio's own terms.
