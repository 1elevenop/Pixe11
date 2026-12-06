"""Prints the Pixe11 Windows camera's counters every few seconds: what a client asked for, frames served,
repeats (the same frame served again) and gaps (app frames the camera skipped). Over minutes the app's
and the client's clocks drift, so about max(0, sent - served) gaps are expected; more than that is real loss.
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
    sys.exit(f"no buffer: open the Pixe11 camera in an app first ({e})")

u = m.u32
start = [int(u[8]), int(u[9]), int(u[10]), int(u[14])]
t0 = time.monotonic()
print(f"client asked for {u[5]}x{u[6]} @ {u[7]} fps; app pid {u[12]}, source pid {u[11]}")
while time.monotonic() - t0 < duration:
    time.sleep(interval)
    served, repeats, gaps, sent = (int(u[i]) - s for i, s in zip((8, 9, 10, 14), start))
    # the app's and the client's clocks drift: max(0, sent - served) gaps are expected, more is real loss
    drift = max(0, sent - served)
    print(f"{time.monotonic() - t0:6.0f} s  app sent {sent:6d}  served {served:6d}  repeats {repeats:5d}  "
          f"gaps {gaps:5d} (drift allows {drift})  {served / (time.monotonic() - t0):.1f} fps", flush=True)
m.close()
