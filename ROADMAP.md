# EyeX1 roadmap

Living to-do list. Update the marks after every change: ✅ done · ❌ not done yet.

## Done so far

- ✅ Phone app (Android 9+, Kotlin): Camera2 + H.264/HEVC streaming, mic audio, pairing code with lockout, mDNS discovery
- ✅ Phone: both landscape directions, rotation reported to the PC, single Start/Stop toggle, Dim screen
- ✅ Phone: Epoch design (black theme, Geist fonts, card with index tab), EyeX1 name, logo and launcher icon
- ✅ PC app (Windows, Python/PySide6): decode, preview, mirror/flip/rotate, auto-rotate, all camera controls
- ✅ PC: Epoch design, cards 01–07, segmented controls, EyeX1 logo in the window, `EyeX1.exe` + Desktop/Start-menu shortcuts
- ✅ Own virtual camera named **EyeX1** (softcam-based driver, visible in Zoom/Meet/Teams/OBS), Start/Stop virtual camera button
- ✅ Sources: Phone, PC webcam, still image
- ✅ Custom 3D LUT (.cube) with strength
- ✅ 11 built-in film looks (Gold 200, Portra 400, Superia 400, Polaroid, 90s Disposable, Y2K Digicam, CineStill 800T, B&W, Instax, Faded 90s, Dreamy) with grain, vignette, glow, halation; gallery tool `pc/tools/looks_gallery.py`
- ✅ Bug hunt (Disconnect freeze, stale signals, lockout retry, pairing count), test suites (PC 330, Android unit tests)
- ✅ Project moved to `D:\Aa Dev\EyeX1`

## Next

### 1. Collapsible cards (PC) ✅
- ✅ Put the card name in the tab next to the number (e.g. `01 Source`) instead of a separate title inside the card
- ✅ Make every card a dropdown: click the tab/header to collapse or expand, with a smooth height animation (150–200 ms, Epoch motion)
- ✅ Remember which cards are open between runs
- ✅ Tests: toggle state, persistence; screenshot check (PC suite 333 passed)

### 2. Android 9+ on any phone ❌
- ✅ Already built for Android 9+ (minSdk 28), any CPU type, no root
- ✅ Installs and opens on Samsung Galaxy S25 Ultra, Android 17 (2026-11-29; streaming not tested yet)
- ❌ Test streaming on other phones (Samsung, Pixel/AOSP, other Xiaomi; Android 9, 12, 14/15)
- ❌ Handle phones without HEVC / with weak encoders gracefully (verify fallbacks on a low-end device)
- ❌ Release build: signed APK (keystore), versioning, install guide for sideloading
- ❌ Battery-optimisation guide per brand (MIUI, One UI, ColorOS)

### 3. Live effects panel for the virtual camera (PC card `08 Effects`) — in progress
Sliders that change the virtual camera's video in real time (not a photo editor). Order on the output:
transform → LUT → look → effects. Colour sliders are baked into one colour table (one pass per frame
however many are set); spatial effects (blur, grain, lens…) will be per-frame passes.
- ✅ Engine `pc/phonecam/effects.py`, card 08 with sliders, values remembered, Reset all, double-click resets one
- ✅ Measured (1080p, this PC): effects add 3.2 ms/frame; LUT + look + effects 21.5 ms (budget 33 ms at 30 fps);
  a slider change shows after ~0.3 s (60 ms wait + ~0.25 s bake on a worker thread; latest change wins);
  with colour mix and grading in use the bake is ~0.45 s; it is still one table pass per frame
  (3.2–4.5 ms at 1080p depending on the run)
- ❌ 1080p60: LUT + look + effects is over the 16.7 ms frame budget (effects alone are fine); needs merging
  the colour tables into one pass

**A. Basic light & tone**
- ✅ 1 Exposure · ✅ 2 Contrast · ✅ 3 Highlights · ✅ 4 Shadows · ✅ 5 Whites · ✅ 6 Blacks

**B. Colour control**
- ✅ 7 Temperature · ✅ 8 Tint · ✅ 9 Saturation · ✅ 10 Vibrance · ✅ 11 HSL / Colour Mix (8 bands × hue/saturation/luminance)
- ✅ 12 Colour Grading (shadows / midtones / highlights / global hue, saturation, luminance; blending, balance) · ❌ 13 RGB Calibration · ❌ 14 Split Toning (mostly covered by 12: shadows + highlights tint)

**C. Tone & curve control**
- ❌ 15 Tone Curve · ❌ 16 RGB Point Curve · ❌ 17 Red curve · ❌ 18 Green curve · ❌ 19 Blue curve

**D. Detail & atmosphere**
- ❌ 20 Texture · ❌ 21 Clarity · ❌ 22 Dehaze · ❌ 23 Sharpening (✅ engine exists in looks)
- ❌ 24 Noise Reduction · ❌ 25 Luminance NR · ❌ 26 Colour NR

**E. Vintage & film effects**
- ❌ 27 Grain · ❌ 28 Grain Size · ❌ 29 Grain Roughness (✅ grain engine exists; expose as sliders)
- ❌ 30 Fade · ❌ 31 Matte · ❌ 32 Halation · ❌ 33 Bloom/Glow (✅ engines exist in looks)
- ❌ 34 Light Leaks · ❌ 35 Dust & Scratches · ❌ 36 Vignette (✅ engine exists)
- ❌ 37 Film Emulation (✅ via the 11 looks) · ❌ 38 Film Borders/Frames · ❌ 39 Light Diffusion · ❌ 40 Soft Focus

**F. Optical & lens effects**
- ❌ 41 Chromatic Aberration · ❌ 42 Colour Fringing · ❌ 43 Lens Correction · ❌ 44 Lens Distortion
- ❌ 45 Optical Vignetting · ❌ 46 Lens Blur · ❌ 47 Bokeh · ❌ 48 Glow/Diffusion filters

**G. Composition & perspective**
- ❌ 49 Crop · ❌ 50 Straighten · ❌ 51 Geometry/Perspective · ❌ 52 Vertical correction
- ❌ 53 Horizontal correction · ❌ 54 Aspect ratio

**Presets from the slider recipes** ❌
- ❌ Re-express the 11 looks as slider presets using the user's recipe values (Section 2 of the guide below),
  so selecting a look sets visible sliders the user can tweak and save as their own preset
- ❌ Save / load / rename user presets

**Performance target**: all sliders together must keep 1080p at 30 fps (currently looks use 14–22 ms/frame).

#### Preset recipes (from the user's guide; approximate, not official film reproductions)
| Look | Exp | Con | Hi | Sh | Wh | Bl | Temp | Tint | Vib | Sat | Tex | Clar | Dehaze | Grain/Size/Rough | Vig |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Kodak Gold 200 | +0.20 | +10 | -30 | +20 | +10 | -12 | +18 | +5 | +15 | +5 | -5 | -5 | 0 | 35/25/55 | -12 |
| Kodak Portra 400 | +0.30 | -15 | -35 | +30 | -15 | +18 | +10 | +6 | +12 | -8 | -10 | -8 | -3 | 30/25/50 | -10 |
| Fuji Superia 400 | +0.15 | +12 | -30 | +18 | +5 | -15 | -5 | -5 | +12 | -5 | +5 | +3 | +2 | 32/25/55 | -15 |
| Polaroid Vintage | +0.25 | -20 | -35 | +30 | +15 | +25 | +12 | +8 | -10 | -12 | -15 | -12 | -5 | 25/30/45 | -8 |
| 90s Disposable | +0.35 | +20 | -25 | +10 | +15 | -20 | +8 | +4 | +10 | +8 | +5 | +10 | +3 | 40/28/65 | -15 |
| Y2K Digicam | +0.40 | +25 | -15 | +10 | +20 | -20 | -8 | +3 | +20 | +12 | +10 | +12 | +2 | 12/20/35 | -8 |
| CineStill 800T | +0.10 | +25 | -45 | +20 | +10 | -25 | -12 | +10 | +12 | -5 | +5 | +5 | +5 | 40/30/60 | -20 |
| Black & White | +0.20 | +25 | -30 | +20 | +15 | -25 | – | – | – | -100 | +10 | +10 | +5 | 45/28/65 | -18 |
| Instax Pastel | +0.40 | -25 | -25 | +35 | +15 | +20 | +8 | +10 | -10 | -12 | -15 | -15 | -5 | 18/25/40 | -5 |
| Faded 90s Film | +0.25 | -20 | -30 | +30 | -10 | +30 | +10 | +3 | -15 | -15 | -10 | -10 | -5 | 38/28/60 | -12 |
| Dreamy Soft Focus | +0.35 | -25 | -20 | +35 | +15 | +20 | +7 | +8 | +5 | -8 | -25 | -25 | -8 | 20/25/40 | -10 |

Notes: exposure depends on the source; grain size and roughness are separate controls; some effects
need overlays (light leaks, dust, borders); tone curve, HSL, colour grading and RGB calibration give the
most refined results.
