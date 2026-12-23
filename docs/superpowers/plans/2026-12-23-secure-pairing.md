# Secure Pairing Implementation Plan (Pixe11 0.6)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Encrypt everything between phone and PC, and pair a PC once, by QR code or by comparing 6 digits.

**Architecture:** TLS on port 4747 with a certificate the phone makes for itself; the first byte separates it from the old protocol. The existing frames run unchanged inside TLS. Pairing gives the PC the phone's certificate hash `F` and a random token; later connections check `F`, then send the token.

**Tech Stack:** Kotlin (JSSE, Android KeyStore, ZXing core), Python 3.14 (`ssl`, ctypes DPAPI, segno), PySide6.

**Spec:** `docs/superpowers/specs/2026-12-23-secure-pairing-design.md`

## Global Constraints

- TLS 1.3 where the phone has it, else TLS 1.2 with ECDHE and AES-GCM or ChaCha20 only. No session resumption, no early data.
- `F` = SHA-256 of the phone's DER certificate. The PC compares only `F`, before it sends anything secret.
- Secret `S`: 128 bits, 2 minutes, one pairing. Token: 256 bits; the phone stores only its SHA-256, the PC stores it with DPAPI.
- Pairing only while **Pair a PC** is open (2 minutes); one at a time; 5 failures close it.
- A paired device never uses the old protocol. **Allow old versions (not encrypted)** is off by default on both sides.
- Never log or export `S`, tokens, digits or codes.
- minSdk 28. New libraries: ZXing core (phone), segno (PC), nothing else.
- Compare secrets in constant time (`MessageDigest.isEqual`, `hmac.compare_digest`).
- UI colours, spacing and icons come from `theme.py` / the phone's theme; texts are the spec's.
- Commit after every task. Run only the named tests while iterating; the full suites run in Task 9.

## Review Focus

1. The phone screen locks or the app goes to the background while pairing: the window closes, the PC says so, nothing is saved. (Task 6)
2. The user confirms on one side only, or Wi-Fi drops before the token arrives: neither side shows a saved device it cannot use; pairing again works. (Tasks 4, 5)
3. The phone's address changes: the PC finds its token by `F`, not by address. (Task 5)
4. Two phones with the same name: each keeps its own pairing. (Task 5)
5. The camera permission is refused, or the camera streams to another PC: the scanner says why and offers the digits. (Task 7)

## Files

| File | Job |
|---|---|
| `pc/phonecam/pairing.py` | proofs, digits, QR text (no I/O) |
| `pc/phonecam/secure.py` | TLS context, connect and check `F`, pairing conversation |
| `pc/phonecam/paired.py` | saved phones, DPAPI |
| `pc/phonecam/pair_panel.py` | QR and digits panel over the preview |
| `android/.../net/PairingProof.kt` | proofs, digits, QR text |
| `android/.../net/PhoneIdentity.kt` | key, certificate, `SSLContext`, `F` |
| `android/.../net/PairingSession.kt` | pairing window and conversation |
| `android/.../net/PairedPcs.kt` | saved PCs |
| `android/.../PairActivity.kt` | scanner, digits, Paired PCs list |
| Changed | `net.py`, `pipeline.py`, `ui.py`, `discovery.py`, `tools/fake_phone.py`, `StreamServer.kt`, `StreamService.kt`, `MainActivity.kt`, `Advertiser.kt`, `Protocol.kt`, `protocol.py` |

## Messages

New type `PAIR = 10`, JSON, both directions, only inside TLS and before AUTH_OK. Hex is lowercase.

| Step | Direction | Payload |
|---|---|---|
| start | PC to phone | `{"step":"start","how":"qr","name":"<PC>","np":"<hex>"}` or `{"step":"start","how":"digits","name":"<PC>"}` |
| commit | phone to PC, digits | `{"step":"commit","commit":"<hex>"}` |
| nonce | PC to phone, digits | `{"step":"nonce","np":"<hex>"}` |
| nonce | phone to PC | `{"step":"nonce","nh":"<hex>","name":"<phone>"}` |
| proof | both, qr | `{"step":"proof","mac":"<hex>"}`: the PC first, the phone after it has scanned and checked |
| ok | PC to phone | `{"step":"ok"}`: phone proof right (qr), or the user confirmed (digits) |
| token | phone to PC | `{"step":"token","token":"<hex>"}`, then AUTH_OK and the normal session |
| fail | both | `{"step":"fail","reason":"closed"\|"busy"\|"wrong"\|"cancelled"\|"timeout"}`, then close |

AUTH inside TLS: `{"token":"<hex>","client":"phonecam-pc","version":2}`. Unknown token: AUTH_FAIL `{"reason":"not_paired"}`.
Old protocol refused: AUTH_FAIL `{"reason":"update_needed"}`.

---

### Task 0: Throwaway checks (done 2026-12-23)

Results are in the spec. Scripts and the test app: `.claude/spikes-0.6` in the main folder (not in git). The tasks below use the outcome.

### Task 1: Proofs, digits and QR text

**Files:** Create `pc/phonecam/pairing.py`, `android/.../net/PairingProof.kt`, `protocol/pairing_vectors.json`; Test `pc/tests/test_pairing.py`, `PairingProofTest.kt`.

**Produces:** Python `proof(secret: bytes, who: str, f: bytes, np: bytes, nh: bytes) -> bytes`, `commit(nh: bytes) -> bytes`, `digits(f, np, nh) -> str`, `qr_text(secret: bytes, name: str) -> str`, `parse_qr(text: str) -> tuple[bytes, str] | None`. Kotlin object `PairingProof` with the same names in camelCase. `who` is `"pc"` or `"phone"`.

- [ ] **Step 1: Failing tests** in both languages, from this one vector file (`S`=00..0f, `F`=11 x32, `Np`=22 x32, `Nh`=33 x32):

```json
{"secret":"000102030405060708090a0b0c0d0e0f",
 "pc_proof":"2254ef2bc395966d9f696fb9ab391436ef216dccc1d939028635b748830347f8",
 "phone_proof":"a75823fd65c56714a62a3425260d1bb867734c13e9221728b424cae6a4c544b2",
 "commit":"629971e4e8f0784a0486d458f5d84f3d80e3e9a41451cc8236774a17020b7255",
 "digits":"375264",
 "qr":"pixe11:1:000102030405060708090a0b0c0d0e0f:Desk%20PC"}
```

  Also: digits keep leading zeros (always 6 characters); `parse_qr` returns None for another prefix, version 2, a 15-byte secret and an empty text; a name with `:` and `आ` survives a round trip (percent-encoded UTF-8, everything except letters, digits and `-_.~`). In the QR text the encoded name is at most 24 characters, cut between whole characters, never inside one (a long code is hard to scan; the full name goes over the connection): 40 x `आ` gives 2 of them, 40 x `a` gives 24.
- [ ] **Step 2:** Run both, expect failures: `uv run python -m pytest -q tests/test_pairing.py`; `gradlew.bat testDebugUnitTest --offline --tests "dev.phonecam.net.PairingProofTest"`.
- [ ] **Step 3:** Implement as in the spec: HMAC-SHA256 over the ASCII label and the raw bytes; digits = first 4 bytes, big-endian unsigned, modulo 1 000 000.
- [ ] **Step 4:** Both pass. **Step 5:** Commit.

### Task 2: The phone speaks TLS

**Files:** Create `PhoneIdentity.kt`; Modify `StreamServer.kt`, `Protocol.kt` (`PAIR(10)`); Test `StreamServerTlsTest.kt`, test certificate `android/app/src/test/resources/test-phone.p12`.

**Produces:** `class PhoneIdentity(val context: SSLContext, val fingerprint: ByteArray)` with `companion fun load(): PhoneIdentity` (KeyStore alias `pixe11-tls-1`, or the Task 0 fallback). New `StreamServer` parameters `identity: PhoneIdentity?` and `allowOld: () -> Boolean = { false }`.

- [ ] **Step 1: Failing tests:** `tlsClientHelloStartsTls`; `oldAuthIsRefusedWithUpdateNeeded` (allowOld false); `oldAuthWorksWhenAllowed`; `tls12WithoutEcdheIsRefused`; `otherFirstByteCloses`; `slowHandshakeEndsAtTheAuthTimeout`; `stopReturnsWithin2sDuringTlsWrite`.
- [ ] **Step 2:** Run `--tests "dev.phonecam.net.StreamServerTlsTest"`, expect failures.
- [ ] **Step 3:** In `handle`, look at the first byte with the auth deadline running. Do not consume it: Android has no `createSocket(socket, consumed, true)`. Peek with `ParcelFileDescriptor.fromSocket(s)`, `Os.poll` and `Os.recvfrom(MSG_PEEK)`, behind an interface `FirstByte { fun peek(s: Socket): Int }` so that JVM tests can replace it. Below API 29 that descriptor IS the socket's: keep it in `Client` until the socket is closed; from API 29 close it at once. `0x16`: `context.socketFactory.createSocket(s, host, port, true)`, `useClientMode = false`. Only TLSv1.2 and TLSv1.3; only `TLS_AES_*`, `TLS_CHACHA20_*` and `TLS_ECDHE_ECDSA_*` with GCM or CHACHA20 (the defaults accept CBC). A new `SSLContext` for each connection (a shared one resumes TLS 1.2). Key: `secp256r1`, `PURPOSE_SIGN`, digests NONE and SHA-256, with an `X509ExtendedKeyManager` that returns the alias for `EC`, `EC_EC` and `ECDSA`. Close the plain socket first, then the TLS one, everywhere (`Client.close`, `stop`, auth timer); `sockets` holds the plain ones. `0x02`: the old path when `allowOld()`. All later code uses the wrapped socket; the existing connection limits stay.
- [ ] **Step 4:** New tests and the whole of `StreamServerTest` pass. **Step 5:** Commit.

### Task 3: The PC speaks TLS

**Files:** Create `pc/phonecam/secure.py`; Modify `net.py`, `protocol.py` (`PAIR = 10`), `tools/fake_phone.py`; Test `pc/tests/test_secure.py`, test certificate `pc/tests/data/test-phone.pem`.

**Produces:** `wrap(sock: socket.socket) -> tuple[ssl.SSLSocket, bytes]` (socket and `F`); `PhoneClient(host, port, listener, *, token_for: Callable[[bytes], bytes | None], code: str = "", allow_old: bool = False)`; new states `"not_paired"` and `"update_needed"`; `FakePhone(tls=True, tokens={...})`.

- [ ] **Step 1: Failing tests:** `test_stream_over_tls`; `test_token_is_never_sent_to_an_unknown_certificate` (the fake phone records every byte); `test_not_paired_stops_without_retry`; `test_old_phone_gives_update_needed`; `test_paired_phone_is_never_reached_without_tls` (fake phone answers in the old protocol, `allow_old=True`); `test_reconnect_after_a_dropped_link`; `test_stop_during_the_handshake_returns_within_1s`; `test_commands_under_load` (30 s, a command every 5 ms, none lost); `test_quiet_link_ends_after_the_idle_timeout`; `test_peer_that_stops_reading_does_not_block_the_window`; `test_no_plain_bytes_after_the_handshake` (stop while sending); `test_queued_commands_do_not_survive_a_reconnect`.
- [ ] **Step 2:** Run `tests/test_secure.py`, expect failures.
- [ ] **Step 3:** `SSLContext(PROTOCOL_TLS_CLIENT)`, `check_hostname=False`, `verify_mode=CERT_NONE`, `getpeercert(binary_form=True)` hashed for `F`. Look the token up by `F`; none: state `not_paired`. One thread owns the TLS socket: non-blocking, a send queue for each session, a socket pair to wake it, `select`. Read until want-read before `select`, at most 16 reads before a send gets its turn, AUTH through the queue. `send_control` returns True for "queued". `stop()` only sets the flag and wakes the thread. The handshake is non-blocking and checks the flag. Reference: `.claude/spikes-0.6/pc/client.py`.
- [ ] **Step 4:** `tests/test_secure.py tests/test_net.py tests/test_pipeline.py` pass. **Step 5:** Commit.

### Task 4: Pairing on the phone

**Files:** Create `PairingSession.kt`, `PairedPcs.kt`; Modify `StreamServer.kt`; Test `PairingSessionTest.kt`, `PairedPcsTest.kt`.

**Consumes:** `PairingProof`, `PhoneIdentity.fingerprint`. **Produces:** `PairedPcs.add(name: String): ByteArray` (token), `find(token: ByteArray): PairedPc?`, `remove(id: String)`, `list(): List<PairedPc>`; `PairedPc(id, name, lastUsed)`. `PairingSession.open()`, `close()`, `scanned(secret: ByteArray)`, `confirmDigits()`, `state: Closed | Waiting | Digits(text, pcName) | Done(pcName) | Failed(reason)`.

- [ ] **Step 1: Failing tests:** both ways end with a token that `find` accepts; `closedWindowRefuses`; `secondPcGetsBusy`; `windowClosesAfter2Minutes` (fake clock); `fiveFailuresCloseIt`; `wrongProofSavesNothing`; `secretWorksOnce`; `digitsNeedBothSides`; `droppedLinkBeforeTokenIsWrittenSavesNothing`; `onlyTheTokenHashIsStored`; `removingThePcEndsItsStream`; `stepsOutOfOrderFail`.
- [ ] **Step 2:** Run them, expect failures. **Step 3:** Implement; while the window is open a pairing connection may stay for 2 minutes instead of `authTimeoutMs`. Save the PC, send the token, and remove it again if the write fails.
- [ ] **Step 4:** Pass, with `StreamServerTest`. **Step 5:** Commit.

### Task 5: Pairing on the PC

**Files:** Create `pc/phonecam/paired.py`; Modify `secure.py`, `tools/fake_phone.py`; Test `pc/tests/test_paired.py`, `pc/tests/test_secure.py`.

**Produces:** `PairedPhones(settings).get(f) -> bytes | None`, `.save(f, name, token)`, `.remove(f)`, `.names() -> dict[bytes, str]`; `pair_qr(host, port, secret, pc_name, cancel) -> Paired`, `pair_digits(host, port, pc_name, confirm: Callable[[str, str], bool], cancel) -> Paired`; `Paired(f, name, token)`; `PairError(reason)`.

- [ ] **Step 1: Failing tests:** both ways against `FakePhone`; `test_man_in_the_middle_fails_by_qr` and `test_man_in_the_middle_shows_other_digits` (a relay with its own certificate); `test_changed_nonce_breaks_the_commit`; `test_cancel_saves_nothing`; `test_lost_link_before_the_token_saves_nothing`; `test_token_found_after_an_address_change`; `test_same_name_two_phones`; `test_settings_hold_no_plain_token`; `test_unreadable_token_means_not_paired` (settings copied to another Windows user).
- [ ] **Step 2:** Expect failures. **Step 3:** DPAPI through ctypes `CryptProtectData` (current user); settings keys `paired/<F hex>/name` and `/token`. Presets and exports must not include `paired/`.
- [ ] **Step 4:** Pass. **Step 5:** Commit.

### Task 6: Pairing by numbers, on screen

**Files:** Create `pc/phonecam/pair_panel.py`, `PairActivity.kt`; Modify `ui.py`, `pipeline.py`, `MainActivity.kt`, `StreamService.kt`, `activity_main.xml`; Test `pc/tests/test_pair_panel.py`, `pc/tests/test_ui.py`.

- [ ] **Step 1: Failing tests (PC):** Connect to a paired phone needs no code; to an unknown phone opens the panel; the panel shows the digits as `123 456`, the phone's name, **They match** and **Cancel**; a changed `F` for a known name shows "This is not the phone you paired. Pair again only if you reinstalled Pixe11 on it." with **Pair again**; Disconnect closes the panel.
- [ ] **Step 2:** Expect failures. **Step 3:** Build the panel. The code field shows only while old versions are allowed. The phone gets **Pair a PC** (digits, PC name, **They match**, **Cancel**) and **Paired PCs** (name, last used, Remove). Leaving the screen or locking the phone calls `PairingSession.close()`.
- [ ] **Step 4:** Tests pass; pair the Redmi by numbers, reconnect without a code, lock the phone during pairing, remove the PC during a stream. **Step 5:** Commit.

### Task 7: QR code and scanner

**Files:** Modify `pair_panel.py`, `PairActivity.kt`, `pyproject.toml`, `build.gradle.kts`, `phonecam.spec`, `THIRD-PARTY-NOTICES.md`; Test `test_pair_panel.py`, `QrReaderTest.kt`.

**Produces:** `class QrReader { fun read(y: ByteArray, width: Int, height: Int, stride: Int): String? }`.

- [ ] **Step 1: Failing tests:** the panel shows the QR first, black on white in both themes, level M, with a 4-module quiet zone, at least 385 px wide with it; it renews `S` after 2 minutes; "Can't scan? Compare numbers" switches; `QrReader` reads a segno PNG (test resource) upright and turned by 90 degrees, and returns null for noise.
- [ ] **Step 2:** Expect failures. **Step 3:** The scanner uses the back camera only while no PC streams: 1280x720, the newest frame only, the centre 720x720, `QRCodeReader` with `HybridBinarizer`, then `GlobalHistogramBinarizer`. Permission refused, camera busy or no camera: say why and show the digits way.
- [ ] **Step 4:** Tests pass; scan on the Redmi in both themes and a dim room, and with the permission refused. **Step 5:** Commit.

### Task 8: Old versions

**Files:** Modify `ui.py`, `settings_panel.py`, `MainActivity.kt`, `StreamService.kt`, `Advertiser.kt`, `discovery.py`; Test `test_ui.py`, `StreamServerTlsTest.kt`.

- [ ] **Step 1: Failing tests:** the switch is off by default on both sides; "Update Pixe11 on the phone. This version is not encrypted."; card 01 shows "Not encrypted" during an old session; a paired phone is refused in the old protocol with the switch on.
- [ ] **Step 2:** Expect failures. **Step 3:** Implement; mDNS TXT `tls=1` only marks the list.
- [ ] **Step 4:** Pass; check 0.6 with the released 0.5.1 on each side, switch off and on. **Step 5:** Commit.

### Task 9: Documents, full tests, security review

**Files:** Modify `protocol.md`, `protocol/vectors.json` (a PAIR frame), `SECURITY.md`, `README.md`, `CLAUDE.md`, `AGENTS.md`, `ROADMAP.md`; Create `docs/release-notes/0.6.0.md`.

- [ ] **Step 1:** Update the documents. The release notes say: update both apps, pair once.
- [ ] **Step 2:** Full PC suite, Android unit tests, release build, packaged PC app (segno and `ssl` inside).
- [ ] **Step 3:** Real phones: QR and numbers, Wi-Fi break, USB tethering, adb, reinstall. S25 Ultra at 1080p60. Redmi 70 s at 1080p30: at least 29 fps.
- [ ] **Step 4:** Capture the network during pairing and streaming; no JSON, token or H.264 start code is readable.
- [ ] **Step 5:** A fresh reviewer checks the whole branch against the spec, security first. Fix, retest, commit. **The user approves the push, the PR and the release.**
