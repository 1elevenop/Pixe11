"""Prints the EyeX1 Windows camera's counters every few seconds: what a client asked for, frames served,
repeats (the same frame served again) and gaps (app frames the camera skipped).
The buffer exists only while an app has the camera open.

    uv run python tools/mfcam_stats.py [interval_s=5] [duration_s=300]
"""
import sys
import time

from phonecam.vcam import MF_MAPPING, _Mapping

interval = float(sys.argv[1]) if len(sys.argv) > 1 else 5.0
duration = float(sys.argv[2]) if len(sys.argv) > 2 else 300.0
try:
    m = _Mapping(MF_MAPPING)
except OSError as e:
    sys.exit(f"no buffer: open the EyeX1 camera in an app first ({e})")

u = m.u32
start = [int(u[8]), int(u[9]), int(u[10])]
t0 = time.monotonic()
print(f"client asked for {u[5]}x{u[6]} @ {u[7]} fps; app pid {u[12]}, source pid {u[11]}")
while time.monotonic() - t0 < duration:
    time.sleep(interval)
    served, repeats, gaps = (int(u[i]) - s for i, s in zip((8, 9, 10), start))
    print(f"{time.monotonic() - t0:6.0f} s  served {served:6d}  repeats {repeats:5d}  gaps {gaps:5d}  "
          f"({served / (time.monotonic() - t0):.1f} fps)", flush=True)
m.close()
