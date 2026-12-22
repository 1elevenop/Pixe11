# Security policy

## Report a problem

Do not open a public issue for a security problem. Use GitHub's private reporting instead:
**Security** tab -> **Report a vulnerability**.

Tell us:

- what the problem is and what an attacker could do,
- the steps to reproduce it,
- the Pixe11 version (PC app and phone app) and your Windows and Android versions.

We try to answer within 7 days.

## What is in scope

- The phone app's TCP server (port 4747) and its pairing code check.
- The PC app, the protocol parser and the virtual camera drivers.

## Things to know

- The stream between phone and PC is not encrypted. Use Pixe11 on a network you trust (your home Wi-Fi),
  or over a USB cable.
- The 4-digit pairing code stops casual connections. After 5 wrong codes from one network address the
  phone locks pairing for that address for a while. All addresses together get 60 wrong codes, then 1
  more every 12 minutes, also after a restart of the phone app. The last 5 are kept for addresses that
  gave fewer than 2 wrong codes since you pressed Start on the phone. A PC that has paired since then
  skips this shared limit. After 100 wrong codes the phone shows a new code.
- A PC that has not paired may have to wait. The longest single wait is 72 minutes. Another device can use
  a returned try first; then the PC waits longer. Stop and Start on the phone end the lock of the PC and
  open the last 5 tries to it again. They give no tries back: if none is left, the next one comes 12
  minutes after Start.
- Several addresses together can still use up the limits that all addresses share, and a PC may then have
  to wait before it can pair.
