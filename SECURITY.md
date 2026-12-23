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

- The phone app's TCP server (port 4747), pairing, and the pairing code check for old versions.
- The PC app, the protocol parser and the virtual camera drivers.

## Things to know

- **Encrypted (since 0.6).** Video, sound and commands between phone and PC go through TLS 1.3 (1.2 on Android 9).
- **Pairing.** A PC pairs once, with a QR code or by comparing 6 digits, and only while **Pair a PC** is open on the
  phone. When you compare the digits, look at all six: a device in the middle shows other digits, except for
  1 chance in 1 000 000.
- The PC knows a phone by its certificate and tells you when another phone takes its place. The phone knows a PC by a
  random 256-bit token. The phone stores only a hash of it. The PC stores it encrypted for your Windows user (DPAPI).
- **Paired PCs** on the phone lists the PCs that may connect. Remove one there and its stream ends.
- Somebody on your network can disturb pairing (keep the phone busy or end it), but not pair without you.
- **Not covered:** an unlocked phone in somebody else's hands, a PC with malware on it, and who may use the Pixe11
  camera on the PC. Others on the network can still see that a Pixe11 phone is there, its name, and how much it sends.

### Old versions (not encrypted)

**Allow old versions (not encrypted)** is off by default on both sides. It is for a phone or PC with Pixe11 0.5 or
older. While it is on, others on the network can see and hear a stream of an old version, and only the 4-digit code
protects it. Use it only on a network you trust, or over a USB cable. The PC never uses it with a paired phone,
known by its name in the list or by its address. Once you have paired a phone, the PC asks you before it connects
without encryption at any other address. Say no if it should be a phone that you paired.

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
