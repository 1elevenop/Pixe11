# Secure pairing and encrypted stream (Pixe11 0.6)

Status: approved by the user on 2026-12-23.

## Why

Pixe11 2.0 is for public users. Today the 4-digit code, the video, the sound and the commands cross the network
unencrypted (`SECURITY.md`), and the PC cannot tell a fake phone from the real one. 0.6 closes both gaps and makes the
first connection easier.

**Goals**
- Nobody else on the network can read or change the stream, also not with a fake phone or PC in the middle.
- A new PC pairs in a few seconds. After that no code is needed.
- Wi-Fi, USB tethering and adb work the same way.
- No loss of frame rate: 1080p30 on the Redmi and 1080p60 on the S25 Ultra as in 0.5.1.

**Not goals:** use over the internet, accounts, a cloud service, the iPhone app, protection of an unlocked phone or a PC
with malware on it.

**It has failed if** a paired device can be moved back to the unencrypted protocol without the user, or if users switch
encryption off because it is slow or keeps asking.

## Decided by the user (2026-12-23)

- 0.6 comes first on the way to 2.0, which is for public users.
- Pairing: a QR code inside Pixe11, with 6 digits to compare when scanning is not possible.

## Approaches

| | For | Against |
|---|---|---|
| **A. QR plus numbers (picked)** | Quick, nothing to compare, works without a camera too | A QR library in the phone app |
| B. Numbers only | Least to build | Users may tap Match without looking |
| C. QR through the phone's camera app | No scanner to build | Camera apps treat custom links differently |

Dropped: our own encryption (mistakes are easy and hard to see), and the typed 4-digit code inside TLS (a device in the
middle can pass the code on).

## What the user sees

**First time**
1. The phone shows "Press Start", then its address and **Pair a PC**.
2. On the PC the user picks the phone and clicks Connect. A panel over the preview shows a QR code
   (card 01 is too narrow for one that scans well) and "Can't scan? Compare numbers".
3. On the phone the user taps **Pair a PC** and points it at the QR code. The video starts.

**Without scanning:** both screens show the same 6 digits, the PC's name (on the phone) and the phone's name (on the PC),
and **They match** / **Cancel**. The user confirms on both. Nothing is saved until both have.

**Later:** pick the phone, Connect. No code.

**Phone, Paired PCs:** name, last used, Remove. Removing a PC ends its running stream.

**Messages**
- The phone is not the one that was paired: "This is not the phone you paired. Pair again only if you reinstalled Pixe11
  on it." The connection is closed. There is no "connect anyway".
- Old Pixe11 on the other side: "Update Pixe11 on the phone / PC. This version is not encrypted."

**Old versions:** a switch on each side, **Allow old versions (not encrypted)**, off by default. While on, card 01 shows
"Not encrypted". It never applies to a device that is already paired. The switch goes away in 2.0.

## How it works

**Transport.** TLS on the same port 4747. The first byte tells the phone which protocol it is: `0x16` is TLS, `0x02` is the
old AUTH. The frames inside TLS stay as they are. TLS 1.3 where the phone has it, else TLS 1.2 with ECDHE and AES-GCM or
ChaCha20 only. No session resumption and no early data.

**Phone identity.** An EC P-256 key with a self-signed certificate, made once in Android's KeyStore. `F` is the SHA-256 of
the certificate. The PC ignores names and dates in it and compares only `F`.

**PC identity.** At pairing the phone makes a random 256-bit token for this PC and sends it inside TLS. The phone keeps
only its SHA-256; the PC keeps the token encrypted with Windows DPAPI, next to `F`. On later connections the PC first
checks `F` and only then sends the token. So a fake phone never sees it.

**QR pairing.** The PC makes a random 128-bit secret `S`, valid for 2 minutes and for one pairing. The QR code holds
`pixe11:1:<S>:<PC name>`; it is only shown on screen and never sent.
1. Each side sends a random 32-byte nonce, `Np` (PC) and `Nh` (phone).
2. PC to phone: `HMAC-SHA256(S, "pc" | F as the PC sees it | Np | Nh)`. The phone checks it with its own `F`.
3. Phone to PC: `HMAC-SHA256(S, "phone" | F | Np | Nh)`. The PC checks it.
4. The phone sends the token.

A device in the middle has another certificate, so its `F` differs, and it does not know `S`. Both checks fail.

**Numbers.**
1. The phone sends `SHA-256("commit" | Nh)`, the PC sends `Np`, then the phone sends `Nh`. The PC checks the first value.
2. Both show the first 32 bits of `SHA-256("digits" | F | Np | Nh)` modulo 1 000 000, as 6 digits.
3. The phone sends the token when both sides have confirmed.

The first step stops an attacker from trying values until the digits agree. One attempt has a 1 in 1 000 000 chance.

**Limits.** One pairing at a time, and only while the user has **Pair a PC** open on the phone (2 minutes). 5 failed
pairings close it until the user opens it again. The limits for connections without AUTH stay. The 4-digit code and
its lockouts stay only for the old protocol, and the code is hidden while the switch is off.

**Protocol.** New message types from 10 up for pairing, and an AUTH with `token`; exact names and vectors go into
`protocol.md` and `protocol/vectors.json`, checked by both test suites. mDNS gets `tls=1`, only as a hint for the list.

**New libraries**
- Phone: ZXing core (Apache 2.0), the decoder only. It is the first third-party library in the phone app.
- PC: segno (BSD) to draw the QR code. Both go into `THIRD-PARTY-NOTICES.md`.

## Checks before the build (2026-12-23, throwaway code)

| Check | Result |
|---|---|
| TLS with an Android KeyStore key | Works on the Redmi (Android 16), the S25 Ultra (17) and an Android 9 emulator. TLS 1.3, on Android 9 only 1.2. The same `F` after 6 app restarts. No software key needed |
| One Python TLS socket, two threads | **Fails**: the reader crashed in 6 of 6 runs with TLS 1.3. One thread that owns the socket: no errors, send p99 0.24 ms at 35 Mbit/s |
| Speed | Redmi 1080p30: 29.6 fps with and without a 12 Mbit/s TLS stream beside it, 3-4 % of one core. S25 1080p60: 59.1 and 59.2 fps beside 35 Mbit/s |
| Closing during a blocked write | `SSLSocket.close()` hung over 8 s (Redmi 5 of 10, S25 1 of 3). The plain socket first: under 2 ms |
| QR code | Decodes drawn pictures in 12-36 ms. Needs at least 65 mm, better 85 mm, on the monitor. A real screen was not scanned yet |

Not measured: Pixe11's own stream inside TLS, 4K30, real Android 9 hardware.

## Tests

- Both languages produce the same proofs, digits and frames from shared vectors.
- Attacks with a fake device in the middle: other certificate, wrong or old `S`, replayed messages, changed nonce, cut-off
  handshake, a paired PC offered the old protocol. All must end without a saved pairing and without sending the token.
- Upgrades: 0.6 with 0.5.1 on either side, with the switch off and on.
- On real phones: pair by QR and by numbers, reconnect after a Wi-Fi break, remove a PC, reinstall the phone app.
- The security part gets its own review before the release.

## Order of work

1. The five checks above.
2. TLS and the protocol, both sides, with tests.
3. Pairing by numbers, saved devices, Paired PCs list.
4. QR code and scanner.
5. Old-version switch and messages, `SECURITY.md`, `protocol.md`, README.
6. Real-phone checks and the security review.

Also in the 0.6 release, outside this design: Google developer verification (the user's identity step), the S25 Ultra
speed test over USB, and the noise removal check with real clips.

## Left to the builder

Message names, file layout, wording of small texts, and the look of the QR panel within the Pixe11 design.
