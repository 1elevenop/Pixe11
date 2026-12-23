# PhoneCam wire protocol (version 1)

Transport: TCP, port 4747. mDNS service type `_phonecam._tcp`. Over a USB cable: an adb forward to that port, or
USB tethering, where the phone is the gateway of the PC's tethering adapter. The TXT record `tls=1` says that the
phone speaks TLS. It is only a hint for the list of phones: anybody can send it.

Since 0.6 everything below runs inside TLS on the same port (see TLS and Pairing). The first byte of a connection
tells the phone which protocol it is: `0x16` is TLS, `0x02` is an AUTH of the old, unencrypted protocol. The old
protocol works only while "Allow old versions (not encrypted)" is on, on both sides. It is off by default.

## Framing

```
type:u8 | len:u32 big-endian | payload (len bytes)
```

Maximum payload is 8 MiB (8388608 bytes). A receiver must treat an unknown type or a larger `len` as a protocol error and close the connection. JSON payloads are UTF-8, compact (`separators=(",", ":")`).

## Message types

| id | name | dir | payload |
|---|---|---|---|
| 1 | HELLO | phone to PC | JSON capabilities |
| 2 | AUTH | PC to phone | Inside TLS: JSON `{"token":"<64 hex>","client":"phonecam-pc","version":2}`. Old protocol: `{"code":"1234","client":"phonecam-pc","version":1}` |
| 3 | AUTH_OK | phone to PC | empty |
| 4 | AUTH_FAIL | phone to PC | JSON `{"reason":"bad_code"}` or `{"reason":"rate_limited","retry_after_s":30}` (old protocol), `{"reason":"not_paired"}` (unknown token) or `{"reason":"update_needed"}` (the old protocol is off), then the phone closes the connection |
| 5 | VIDEO | phone to PC | `flags:u8` (bit0 = keyframe), `pts_us:i64` BE, then Annex-B data. Keyframes always start with SPS/PPS (and VPS for hevc) |
| 6 | AUDIO | phone to PC | `pts_us:i64` BE, then PCM (s16le, mono, 48 kHz, 10 ms chunks of 960 bytes) |
| 7 | CONTROL | PC to phone | JSON `{"cmd":...}` |
| 8 | STATUS | phone to PC | JSON `{"battery":int,"charging":bool,"temp_c":float,"fps":float,"bitrate_kbps":int}` once per second, plus `"hot":true` only while the battery is at or above 45 C, `"rotation"` (see STATUS below), and `"video":false` / `"audio":false` (see STATUS below) |
| 9 | CONFIG | phone to PC | JSON `{"codec":"h264","width":1920,"height":1080,"fps":30,"bitrate_kbps":16000,"camera":"0"}`, sent before the first VIDEO and on every change (see CONFIG below) |
| 10 | PAIR | both | JSON `{"step":...}`, only inside TLS and before AUTH_OK (see Pairing) |

## Session order

PC sends AUTH; the phone replies AUTH_OK, then HELLO, CONFIG, then VIDEO / AUDIO / STATUS. No media is sent before AUTH_OK. On a bad code the phone sends AUTH_FAIL and closes.

## TLS

- TLS 1.3, or 1.2 with ECDHE and AES-GCM or ChaCha20-Poly1305. No session resumption and no early data.
- The phone makes an EC P-256 key and a certificate for itself, once. `F` is the SHA-256 of that certificate (DER).
  Names and dates in it mean nothing.
- The PC compares `F` with its saved phones before it sends anything. An unknown `F`: it closes the connection and
  offers to pair. A known one: AUTH with the token of that phone.
- A phone from before 0.6 closes the connection on a TLS hello. The PC then tries once more, after 0.3 s of silence, to
  tell it from a broken link. It never uses the old protocol once TLS has worked, or
  for a saved phone, known by its name in the list or its address. When any phone is saved, the PC asks the user before
  it uses the old protocol at another address.

## Pairing

Only while "Pair a PC" is open on the phone (2 minutes), one PC at a time; 5 failed attempts close it
(only those by digits, or after the phone has checked a proof). Until AUTH_OK a
message is at most 1024 bytes. Hex is lowercase. `np` and `nh` are random 32-byte values of the PC and the phone.

| Step | Direction | Payload |
|---|---|---|
| start | PC to phone | `{"step":"start","how":"qr","name":"<PC>","np":"<hex>"}` or `{"step":"start","how":"digits","name":"<PC>"}` |
| commit | phone to PC, digits | `{"step":"commit","commit":"<hex>"}` |
| nonce | PC to phone, digits | `{"step":"nonce","np":"<hex>"}` |
| nonce | phone to PC | `{"step":"nonce","nh":"<hex>","name":"<phone>"}` |
| proof | both, qr | `{"step":"proof","mac":"<hex>"}`: the PC first, the phone after it has scanned and checked |
| ok | PC to phone | `{"step":"ok"}`: the phone's proof is right (qr), or the user confirmed (digits) |
| token | phone to PC | `{"step":"token","token":"<hex>"}`, then AUTH_OK and a normal session |
| fail | both | `{"step":"fail","reason":"closed"\|"busy"\|"wrong"\|"cancelled"\|"timeout"\|"full"}`, then the connection closes |

- **QR:** the code holds `pixe11:1:<S as hex>:<PC name>`; `S` is 16 random bytes for one pairing, 2 minutes long. The name
  is percent-encoded UTF-8, at most 24 characters. `mac` = HMAC-SHA256(`S`, who + F + np + nh), who = `pc` or `phone`.
- **Digits:** `commit` = SHA-256("commit" + nh). The PC checks it, then both show the first 4 bytes of
  SHA-256("digits" + F + np + nh), big-endian, modulo 1 000 000, as 6 digits. The user confirms on both.
- **Token:** 32 random bytes. The phone stores only its SHA-256. It keeps the pairing only if the token went out, so
  the PC saves nothing before AUTH_OK. The PC must connect with the token (AUTH) within 10 s: only then the phone knows
  that it arrived, says "Paired" and lists the PC. Otherwise it drops the pairing. Pixe11 closes this connection after
  AUTH_OK and connects again at once.
- **closed / busy** do not count as failures: the PC asks again every second while its code is shown. A PC that waits for
  its scan gets `busy` when another one starts, or when the scanned code was not its own. The scanned `S` then waits up
  to 10 s for the right PC.
- `protocol/pairing_vectors.json` has values for the proofs, the digits and the QR text.

## Pairing code (old protocol only)

The phone counts wrong codes for each network address, and for all addresses together. There is no time window. An IPv4 or link-local IPv6 address counts as a whole. Other IPv6 addresses count as their /64 network, so devices in one global IPv6 /64 share one lock.

- **Lockout of one address:** every 5th wrong code from an address starts a lockout of 30 s for that address only. Each later lockout doubles (60 s, 120 s, and so on), up to 1 h. A successful AUTH from the address resets this.
- **Shared limit:** all addresses together get 60 wrong codes, then 1 more every 12 minutes. When none is left, an address waits for the next one. The last 5 are a reserve for addresses that gave fewer than 2 wrong codes since the phone service started; an address that gave 2 or more waits until more than 5 are left. An address that has paired since the phone service started does not wait for the shared limit, but it keeps its own lockout. Its wrong codes also count toward the limit.
- **Refused AUTH:** during either wait every AUTH from that address, right or wrong, gets `{"reason":"rate_limited","retry_after_s":n}`, and that attempt is not counted. `n` is the number of seconds left in the longer wait, from 1 to 3600. The longest single wait is 72 minutes: no try is left, and the address waits until more than 5 are left. The phone then sends 3600, and the rest at the next try. A try that comes back is for the first address that uses it. If another device takes it first, the wait gets longer.
- **New code:** every 100th wrong code since the last successful AUTH, from all addresses together, makes the phone generate and show a new pairing code. The old code stops working.
- **Restart:** the phone keeps two values across service restarts, each on its own: the total since the last successful AUTH, and the used part of the shared limit with its time. A successful AUTH does not change the used part. At the start, the used part gets 1 smaller for every full 12 minutes since that time. If that time is later than the phone's clock, the used part stays, and the phone saves it again with the current time. Lockouts, the list of paired addresses and the wrong codes of each address start empty. So after a restart an address can try at once if a shared try is left. If none is left, the next one comes 12 minutes after the start.
- **Connections without AUTH:** the phone keeps at most 2 open for each address and 16 in total, for up to 5 s each. It closes any further one.

The phone shows the number of failed attempts in its UI and notification. The PC reports `rate_limited` apart from `bad_code`. It does not retry automatically after `bad_code`. After `rate_limited` it waits and retries only if the phone accepted its code before, since the user pressed Connect.

## HELLO

`{"cameras":[...],"codecs":["h264","hevc"]}`. Each camera has `id`, `facing`, `sizes` (`[[w,h,maxFps],...]`: every size *some* codec can stream), `codec_sizes` (`{"h264":[[w,h,maxFps],...],"hevc":[...]}`: per codec, since an encoder's level can limit it, e.g. 2160p only with HEVC), and its control capabilities (`zoom`, `torch`, `ois`, `eis`, `iso`, `shutter_ns`, `focus_min_diopters`, `ev`, `ev_step`, `manual_wb`; unavailable ones are `null`/`false`). A PC must accept a HELLO without `codec_sizes` (older phones) and then treat every codec as able to do every size.

A camera may also have an optional `label`: the phone's name for it, such as `"Back"`, `"Ultrawide 0.6×"`, `"Tele 3×"`, `"Tele 5×"` or `"Front"`. The PC shows it in its camera list and falls back to `id (facing)` when it is missing (older phones). An `id` is either a public camera (`"0"`) or a hidden lens of a logical multi-camera written `"<logical>:<physical>"` (`"0:7"`). Some phones (the Galaxy S25 Ultra) never switch their logical camera to some lenses when zoomed, so the phone also lists those lenses and streams one by opening the logical camera and requesting the physical lens on every output. A hidden lens has a fixed zoom (`[1,1]`) and no metering regions. The PC treats the id as an opaque string, in HELLO, CONFIG `camera` and `switch_camera{id}`.

## CONFIG

`{"codec","width","height","fps","bitrate_kbps","camera"}`: what the phone is really streaming. It is sent after HELLO, after every change, and also when a `stream` or `switch_camera` command is rejected, or when the phone falls back to another config at runtime. `camera` is the id (as in HELLO) of the camera producing the stream. It is optional: a PC must accept a CONFIG without it (older phones) and ignore unknown keys. The PC mirrors every CONFIG in its controls. It reopens its decoder only when `codec`, `width` or `height` change, so a bitrate-only or fps-only CONFIG does not interrupt decoding.

## STATUS

Besides the keys in the table, `rotation` is how many degrees clockwise (0, 90, 180 or 270) the PC must turn the stream so the picture is upright, given how the phone is held right now. The stream itself is always the sensor's native (landscape) image. The phone works it out from its orientation sensor quantised to a quadrant with hysteresis, the camera's sensor orientation and lens facing (the Camera2 JPEG orientation formula; the front camera counts the device's turn backwards). It is sent in every STATUS once known, and in an extra STATUS as soon as it changes (also after `switch_camera`). The key is optional: a PC must treat a STATUS without it (older phones) as 0, and also any value other than 0/90/180/270. The PC adds it to the user's own output rotation while its "Auto-rotate" option is on.

`focus_diopters` (since 0.4) appears for a lens with manual focus (`focus_min_diopters` in HELLO): the manual focus distance in diopters, or `null` for autofocus. The phone has its own Focus card, and each lens remembers its last focus (restored when the camera opens, a client connects or the lens is switched to). It is in every STATUS, plus an extra STATUS when the phone's own card changes it, so the PC can mirror it. A PC must treat a missing key as "not reported" (older phones).

`video` and `audio` appear only as `false`: the phone is sending no VIDEO (`video`) or no AUDIO (`audio`) at all. The user can switch either one off on the phone (its card 02, "Send to PC": Camera / Microphone; at least one stays on), and `audio` is also false when the phone has no mic permission. Off really stops the work on the phone (no encoder or camera; no recording), unlike `mic{on:false}`, which keeps sending silence. The phone sends an extra STATUS as soon as either changes during a session. While `video` is false the phone still sends CONFIG (what it would stream), and answers `stream` / `switch_camera` with CONFIG without starting the camera; when video comes back, a new CONFIG and a keyframe follow as for any encoder restart. A missing key means on (older phones). Since 0.4 a new phone install starts with its Microphone off (`audio:false`) and asks for the mic permission only when it is switched on; an install updated from an earlier version keeps it on. `mic{on:true}` while `audio` is false asks the phone to switch its Microphone on: it does so when it has the permission (an extra STATUS follows), otherwise it shows its permission sheet and `audio` stays false until the user allows it. The PC releases its virtual camera while `video` is false (instead of holding the last frame) and disables its "Phone microphone" checkbox while `audio` is false.

## CONTROL commands

`switch_camera{id}`, `zoom{ratio}`, `torch{on}`, `focus_point{x,y}` (0..1 normalized in the stream frame), `af_lock{on}`, `ae_lock{on}`, `exposure_comp{index}`, `wb{mode,kelvin?}` with mode one of `auto|daylight|cloudy|incandescent|fluorescent|manual`, `iso{value|null}`, `shutter{ns|null}`, `focus_distance{diopters|null}` (null = autofocus), `stabilization{on}`, `stream{width,height,fps,bitrate_kbps,codec}`, `mic{on}`, `keyframe{}`.

## Golden vectors

`protocol/vectors.json` is a list of `{"name","type","payload_hex","frame_hex"}` (lowercase hex, no separators). Both the Python and Kotlin implementations must produce `frame_hex` from `type` + `payload_hex` and parse it back.
