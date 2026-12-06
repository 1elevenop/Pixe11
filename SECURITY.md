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
  or over USB with `adb forward`.
- The 4-digit pairing code stops casual connections. After 5 wrong codes the phone locks pairing for a
  while, and after 20 it shows a new code.
