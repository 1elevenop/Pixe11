#!/bin/bash
# Runs the app in an iPhone simulator and connects the PC app's client to it (on a Mac, with uv):
#   ios/tools/simulator_test.sh path/to/Pixe11.app folder-for-screenshots
set -euo pipefail
app=$1 shots=$2 bundle=io.github.1elevenop.pixe11 code=4827
mkdir -p "$shots"

probe() {  # probe CODE [options]: prints what the PC sees; fails when no video arrives
  uv run --no-project --python 3.14 --with av --with numpy --with pillow \
    python -u pc/tools/probe_phone.py 127.0.0.1 --patience 20 --seconds 12 "$@" 2>&1 | tee "$shots/probe.txt"
}
step() { echo; echo "=== $*"; }
failed=0
fail() { echo "FAILED: $*"; failed=1; }   # goes on: one run on a slow Mac shows every fault
stop() { echo "FAILED: $*"; exit 1; }
app_log() { xcrun simctl spawn "$id" log show --last 60m --style compact --predicate 'subsystem == "pixe11"' > "$shots/app-log.txt"; }
port_opens() { for _ in $(seq 60); do nc -z 127.0.0.1 4747 && return; sleep 1; done; stop "the app does not listen on port 4747"; }

id=$(xcrun simctl list devices available -j | python3 -c '
import json, sys
print([d["udid"] for r, l in json.load(sys.stdin)["devices"].items() if "iOS" in r
       for d in l if d["name"].startswith("iPhone")][-1])')
xcrun simctl bootstatus "$id" -b
xcrun simctl install "$id" "$app"
xcrun simctl privacy "$id" grant camera "$bundle" || true
trap 'app_log || true' EXIT

step "The idle screen, dark and light"
for look in dark light; do
  xcrun simctl ui "$id" appearance $look
  xcrun simctl launch --terminate-running-process "$id" "$bundle"
  sleep 6
  xcrun simctl io "$id" screenshot "$shots/idle-$look.png"
done
xcrun simctl ui "$id" appearance dark

step "Start with a known code, camera and microphone on"
launch() { xcrun simctl launch --terminate-running-process "$id" "$bundle" -pairing_code $code -autostart YES "$@"; sleep 2; port_opens; }
launch -send_audio YES
(dns-sd -B _phonecam._tcp & pid=$!; sleep 4; kill $pid) > "$shots/bonjour.txt" 2>&1 || true
grep -q iPhone "$shots/bonjour.txt" || fail "the PC would not find the app (Bonjour)"

step "A wrong code is refused"
probe 0000 --seconds 1 && fail "a wrong code got video"
grep -q auth_failed "$shots/probe.txt" || fail "no AUTH_FAIL"

step "The right code gets 20 s of video and sound; muted sound is silent"
probe $code --seconds 20 --mic-test --save "$shots/first-frame.png" || fail "no video, no sound, or sound after the mute"

step "Every size, codec and bitrate"
probe $code --stream 1920x1080@30:8000 || fail "no video at 8 Mbit/s"
probe $code --stream 1280x720@30:8000 || fail "no video at 720p"
probe $code --stream 3840x2160@30:40000 --patience 45 || fail "no video at 4K"
if grep -q "hevc: " "$shots/probe.txt"; then
  probe $code --stream 1920x1080@30:8000:hevc || fail "no HEVC video"
else
  echo "This simulator has no HEVC encoder: HEVC is not tested"
fi
probe $code --stream 4000x3000@30:40000 && fail "an impossible size was accepted"
grep -q "stream request NOT applied" "$shots/probe.txt" || fail "the impossible size was not refused"
probe $code || fail "no video after a refused size"

step "The front lens, and every control"
probe $code --camera simulator-front --save "$shots/front-frame.png" || fail "no video from the other lens"
uv run --no-project --with pillow python -c '
import sys
from PIL import Image
back, front = (Image.open(p).convert("L").getpixel((20, 20)) for p in sys.argv[1:])
print(f"left edge: back {back}, front {front}")
sys.exit(not (back > 150 and front < 40))' "$shots/first-frame.png" "$shots/front-frame.png" || fail "not the other lens's picture"
probe $code --send '{"cmd":"zoom","ratio":2.5}' --send '{"cmd":"torch","on":true}' --send '{"cmd":"focus_point","x":0.25,"y":0.75}' \
  --send '{"cmd":"af_lock","on":true}' --send '{"cmd":"ae_lock","on":true}' --send '{"cmd":"exposure_comp","index":3}' \
  --send '{"cmd":"wb","mode":"manual","kelvin":4000}' --send '{"cmd":"iso","value":400}' --send '{"cmd":"shutter","ns":10000000}' \
  --send '{"cmd":"focus_distance","diopters":2}' --send '{"cmd":"stabilization","on":true}' || fail "no video after the controls"
app_log
for value in "zoom: 2.5" "torch: true" "x: 0.25, y: 0.75" "afLock: true" "aeLock: true" "ev: 3" "Optional(4000)" "iso: Optional(400)" \
  "shutterNs: Optional(10000000)" "focusDiopters: Optional(2.0)" "stabilization: true"; do
  grep -qF "$value" "$shots/app-log.txt" || fail "the app did not get: $value"
done

step "In the background the server is closed; back in front the same code works"
xcrun simctl launch "$id" com.apple.Preferences
# A slow Mac can need half a minute to change apps: count from the moment iOS tells the app.
for _ in $(seq 30); do app_log; grep -q "in the background" "$shots/app-log.txt" && break; sleep 2; done
grep -q "in the background" "$shots/app-log.txt" || fail "iOS never moved the app to the background"
sleep 3
xcrun simctl io "$id" screenshot "$shots/background.png"
nc -z 127.0.0.1 4747 && fail "still open in the background"
xcrun simctl launch "$id" "$bundle"
port_opens
probe $code || fail "no video after coming back"

step "The live screen, and dimmed"
probe $code --seconds 90 > /dev/null &
sleep 8
xcrun simctl io "$id" screenshot "$shots/live.png"
pkill -f probe_phone.py || true
launch -dimmed YES
xcrun simctl io "$id" screenshot "$shots/dimmed.png"

step "The largest text"
xcrun simctl ui "$id" content_size accessibility-extra-extra-extra-large
launch -send_audio YES
xcrun simctl io "$id" screenshot "$shots/large-text.png"
xcrun simctl ui "$id" content_size large

step "Sound only"
launch -send_video NO -send_audio YES
probe $code --no-video || fail "no sound, or a picture, with the camera off"
xcrun simctl io "$id" screenshot "$shots/sound-only.png"

step "A small iPhone"
app_log
cp "$shots/app-log.txt" "$shots/app-log-large.txt"
xcrun simctl shutdown "$id"
id=$(xcrun simctl create "Pixe11 SE" com.apple.CoreSimulator.SimDeviceType.iPhone-SE-3rd-generation)
xcrun simctl bootstatus "$id" -b
xcrun simctl install "$id" "$app"
launch
xcrun simctl io "$id" screenshot "$shots/small-iphone.png"

app_log
[ $failed = 0 ] || stop "see the FAILED lines above"
step "All good"
