# Pixe11 virtual camera

A DirectShow virtual camera named **Pixe11**, built from [softcam](https://github.com/tshino/softcam)
(MIT, see LICENSE; upstream commit in UPSTREAM_COMMIT). Changes from upstream: the camera name
(`Pixe11`), its class id, and the shared-memory/mutex names, so it never clashes with another
softcam-based camera. The PC app sends frames to it through the exported `scCreateCamera` /
`scSendFrame` / `scDeleteCamera` functions (BGR24 frames).

Build (VS 2022 Build Tools, x64): `pc\tools\build_vcam.ps1`. Register once (admin):
`regsvr32 pixe11cam.dll`; unregister with `regsvr32 /u pixe11cam.dll`.
