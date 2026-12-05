# Keep Pixe11 streaming with the screen off

Pixe11 streams from a foreground service with a notification, and it holds a wake lock and a Wi-Fi
lock while a PC is connected. Stock Android leaves that alone. Several brands add their own battery
savers that still stop background apps, and they then cut the stream a few minutes after the screen
turns off.

If the stream stops when the screen is off, change the settings below for Pixe11. Menu names move
between versions; if a path below does not match your phone, search the Settings app for "battery"
or "background", or look up your model on [dontkillmyapp.com](https://dontkillmyapp.com).

## All phones

- Keep the Pixe11 notification. Do not swipe it away or block it.
- Settings > Apps > Pixe11 > Battery: choose **Unrestricted** (Android 12 and newer) or
  **Don't optimise** (older versions).
- Use the app's **Dim screen** button instead of turning the screen off when you can. A phone that is
  awake is never put to sleep.

## Samsung (One UI)

- Settings > Apps > Pixe11 > Battery > **Unrestricted**.
- Settings > Battery > Background usage limits: make sure Pixe11 is not under **Sleeping apps** or
  **Deep sleeping apps**, and add it to **Never sleeping apps**.
- Turn off **Put unused apps to sleep** on the same screen if Pixe11 keeps reappearing in the
  sleeping lists.

## Xiaomi, Redmi, POCO (MIUI / HyperOS)

- Settings > Apps > Manage apps > Pixe11 > **Autostart**: on.
- Same screen > Battery saver (or Battery): **No restrictions**.
- Open the recent-apps screen, long-press Pixe11 and tap the **lock** icon, so "clear all" does not
  close it.

## OPPO, OnePlus, realme (ColorOS / OxygenOS)

- Settings > Battery > (More settings >) App battery management > Pixe11: allow **background
  activity** (and **auto launch** where offered).
- Lock Pixe11 in the recent-apps screen, as on Xiaomi.

## Google Pixel and other stock Android

Usually nothing is needed beyond the **Unrestricted** battery setting above.
