#!/bin/bash
# Runs the app in an iPhone simulator and connects the PC app's client to it (on a Mac, with uv):
#   ios/tools/simulator_test.sh path/to/Pixe11.app folder-for-screenshots
set -euo pipefail
app=$1 shots=$2 bundle=io.github.1elevenop.pixe11 code=4827
mkdir -p "$shots"

probe() {  # probe CODE [options]: prints what the PC sees; fails when no video arrives
  uv run --no-project --python 3.14 --with av --with numpy --with pillow \
    python -u pc/tools/probe_phone.py 127.0.0.1 "$@" 2>&1 | tee "$shots/probe.txt"
}
step() { echo; echo "=== $*"; }
fail() { echo "FAILED: $*"; exit 1; }
app_log() { xcrun simctl spawn "$id" log show --last 15m --style compact --predicate 'subsystem == "pixe11"'; }
port_opens() { for _ in $(seq 60); do nc -z 127.0.0.1 4747 && return; sleep 1; done; fail "the app does not listen on port 4747"; }

id=$(xcrun simctl list devices available -j | python3 -c '
import json, sys
print([d["udid"] for r, l in json.load(sys.stdin)["devices"].items() if "iOS" in r
       for d in l if d["name"].startswith("iPhone")][-1])')
xcrun simctl bootstatus "$id" -b
xcrun simctl install "$id" "$app"
xcrun simctl privacy "$id" grant camera "$bundle" || true
trap 'app_log > "$shots/app-log.txt" || true' EXIT

step "The idle screen, dark and light"
for look in dark light; do
  xcrun simctl ui "$id" appearance $look
  xcrun simctl launch --terminate-running-process "$id" "$bundle"
  sleep 6
  xcrun simctl io "$id" screenshot "$shots/idle-$look.png"
done
xcrun simctl ui "$id" appearance dark

step "Start with a known code"
xcrun simctl launch --terminate-running-process "$id" "$bundle" -pairing_code $code -autostart YES
port_opens
(dns-sd -B _phonecam._tcp & pid=$!; sleep 4; kill $pid) > "$shots/bonjour.txt" 2>&1 || true
grep -q iPhone "$shots/bonjour.txt" || fail "the PC would not find the app (Bonjour)"

step "A wrong code is refused"
probe 0000 && fail "a wrong code got video"
grep -q auth_failed "$shots/probe.txt" || fail "no AUTH_FAIL"

step "The right code gets 60 s of video"
probe $code --seconds 60 --save "$shots/first-frame.png" & running=$!
sleep 25
xcrun simctl io "$id" screenshot "$shots/live.png"
wait $running || fail "no video"

step "Another bitrate"
probe $code --stream 1920x1080@30:8000 || fail "no video at 8 Mbit/s"

step "4K is not possible: the stream goes on"
probe $code --stream 3840x2160@30:40000 || true
probe $code || fail "no video after a refused size"

step "In the background the server is closed; back in front the same code works"
xcrun simctl launch "$id" com.apple.Preferences
# A slow Mac can need half a minute to change apps: count from the moment iOS tells the app.
for _ in $(seq 30); do app_log | grep -q "in the background" && break; sleep 2; done
app_log | grep -q "in the background" || fail "iOS never moved the app to the background"
sleep 3
xcrun simctl io "$id" screenshot "$shots/background.png"
nc -z 127.0.0.1 4747 && fail "still open in the background"
xcrun simctl launch "$id" "$bundle"
port_opens
probe $code || fail "no video after coming back"

step "All good"
