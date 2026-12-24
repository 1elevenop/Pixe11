# Pixe11 media kit

Everything you need to write about Pixe11 or link to it. All files here are rebuilt from the app's own logo
and design tokens by [`pc/tools/make_media_kit.py`](../../pc/tools/make_media_kit.py), so they match the apps.

![Social preview](social/social-preview@2x.jpg)

## In one line

**Pixe11** turns an Android phone into a Windows webcam and microphone over Wi-Fi, with film looks and colour
grading on the PC. Free and open source (MIT).

Write the name as **Pixe11**: capital P, two ones at the end, no space.

## Logo

| File | Use |
|---|---|
| [`logo/pixe11-mark-rounded.png`](logo/pixe11-mark-rounded.png) | One Pixel, white on its rounded cobalt tile, 1024 px, transparent corners. The default. |
| [`logo/pixe11-mark-square.png`](logo/pixe11-mark-square.png) | The same on a square cobalt tile, for places that round or crop it themselves. |
| [`logo/pixe11-lockup-midnight.png`](logo/pixe11-lockup-midnight.png) | Mark, wordmark and tagline on Midnight. |
| [`logo/pixe11-lockup-light.png`](logo/pixe11-lockup-light.png) | The same on Light. |

The logo is **One Pixel**: a rounded pixel with one slot that makes two ears, and two eye cuts that make a scowl.
Use it white on the cobalt `#2057D4` tile. Without the tile, use one colour: cobalt on a light background, white on
a dark one. Don't redraw, outline, stretch or tilt it, and don't use another colour. Sources:
[`art/logo/master-black.svg`](../../art/logo/master-black.svg) and
[`art/logo/master-white.svg`](../../art/logo/master-white.svg).

The mascot is the same character with a body, in cobalt vinyl. It is not the logo. It stands where there is no
picture yet. Sources: [`art/mascot/one-pixel`](../../art/mascot/one-pixel).

## App icons

| File | Use |
|---|---|
| [`icons/pixe11-app-icon.png`](icons/pixe11-app-icon.png) | The PC app's window icon. |
| [`icons/pixe11.ico`](icons/pixe11.ico) | Windows icon, 16 to 256 px. |
| [`icons/pixe11-mascot-figure.png`](icons/pixe11-mascot-figure.png) | The mascot: full body, transparent, for empty states. |

## Colour

![Colour](brand/palette.png)

Two themes, **Midnight** (deep charcoal, ivory ink) and **Light** (warm ivory paper, charcoal ink), with one
accent, **cobalt `#2057D4`**. Cobalt is kept for what is live: streaming, the active connection, focus. The
logo tile and the mascot are the two exceptions. It is never decoration. Danger stays red whatever the accent.

| Token | Midnight | Light |
|---|---|---|
| Background | `#111317` | `#F6F4EC` |
| Surface | `#17191D` | `#FFFDF7` |
| Preview well | `#0B0C0F` | `#E9E6DC` |
| Raised | `#22252B` | `#EFECE2` |
| Ink | `#ECE9DF` | `#17191D` |
| Ink 2 | `#A9A69B` | `#4E5058` |
| Ink 3 | `#85837B` | `#6B6C72` |
| Success | `#36B879` | `#1F8A56` |
| Warning | `#E3A64D` | `#A8701C` |
| Danger | `#E45D65` | `#C9434C` |
| Accent | `#2057D4` | `#2057D4` |

The source of truth is `PALETTES` in [`pc/phonecam/theme.py`](../../pc/phonecam/theme.py); the phone app
carries the same values in `android/app/src/main/res/values*/colors.xml`.

## Type

![Type](brand/type.png)

- **Geist** for names, titles and controls.
- **Geist Mono** for numbers, addresses, codes, states and the uppercase, tracked eyebrows (`01   SOURCE`).

Both are by Vercel under the SIL Open Font License 1.1 and ship with the apps.

## Screenshots

| | |
|---|---|
| [PC, live look](../screenshots/live.png) | The PC app with a picture as the source, through Kodak Portra 400. |
| [PC, Midnight](../screenshots/midnight.png) | The PC app, idle. |
| [PC, Light](../screenshots/light.png) | The PC app, idle, Light theme. |
| [Phone, Midnight](../screenshots/phone-midnight.png) | The phone app before the stream, with a USB cable plugged in. |
| [Phone, Light](../screenshots/phone-light.png) | The same in light mode. |

The PC shots are rendered at 3200 x 1800 (2x) by `pc/tools/screenshots.py`, with the mascot
`art/mascot/one-pixel/portrait.png` as the live picture. The phone shots come from a real phone over adb,
with the notification icons removed.

## Social preview

[`social/social-preview.jpg`](social/social-preview.jpg) is 1280 x 640 for GitHub (Settings, then Social
preview) and link cards. [`social/social-preview@2x.jpg`](social/social-preview@2x.jpg) is the same at
2560 x 1280, the banner at the top of the README. Keep text away from the outer 40 px; some sites crop it.
