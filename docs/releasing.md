# Publishing an update

Both apps check GitHub for a newer release. When you publish one, older copies show an
"Update available" notice: a strip at the top of the PC app, a card on the phone.

## How the check works

```
Pixe11 starts (and every hour while open)
        |
        v
asked GitHub in the last 6 hours? --yes--> show the saved answer
        | no
        v
GET api.github.com/repos/1elevenop/Pixe11/releases/latest
        |
        v
tag v0.3.0 > my version 0.2.0 ? --no--> nothing
        | yes
        v
skipped 0.3.0 before? --yes--> nothing
        | no
        v
show "Pixe11 0.3.0 is out" + What's new + Download + Skip
```

| | PC | Phone |
|---|---|---|
| Where | Strip above the signal path | Card above 01 Connection |
| Download opens | `Pixe11-windows-x64.zip` | `Pixe11-android.apk` |
| Switch off | Settings (gear) → Updates | (always on) |
| Check now | Settings → Check now | (on each app start, max every 6 h) |
| Offline | Nothing shown | Nothing shown |

The apps do not install anything on their own. The user downloads the file and installs it.

## Steps to publish

1. **Bump the version.** Edit `VERSION` at the repo root, for example `0.2.0` → `0.3.0`.
   It is the only place. The PC app reads it, and the Android build makes `versionName`
   (`0.3.0`) and `versionCode` (`300`) from it. Keep minor and patch under 100.
2. **Commit and merge** to `master`.
3. **Build the files.** From the repo root in PowerShell:
   `powershell -ExecutionPolicy Bypass -File pc\tools\make_release.ps1`
   It reads the version from `VERSION`.
4. **Write the notes** in a file, for example `notes.md`. Users see them under "What's new".
   Say if the cameras changed, so PC users know to run `Install cameras.cmd` again.
5. **Publish** with the tag `v` + the version:
   `gh release create v0.3.0 pc\release\Pixe11-windows-x64.zip pc\release\Pixe11-android.apk --title "Pixe11 0.3.0" --notes-file notes.md`

Done. Each app sees it on its next check (at start, or within 6 hours).

## Rules

- The tag must look like `v0.3.0`. Tags like `v0.3.0-beta` are ignored.
- Keep the file names `Pixe11-windows-x64.zip` and `Pixe11-android.apk`. The apps and the README look for them.
- Never publish a file named `Pixe11-windows.zip` again: 0.5.0 would install it with its old updater.
- A **pre-release** or a **draft** notifies no one. Use one to test a build first.
- Sign the APK with the same key every time (`docs/android-release.md`), or Android refuses to
  install it over the old app.
- GitHub allows 60 checks an hour per network without a login. The apps ask at most once in 6 hours.

## How users update

The phone app updates with one click from 0.5.0 on, the PC app from 0.5.1 on (`pc/phonecam/installer.py`,
`ApkInstaller.kt`). PC users on 0.5.0 install the new zip by hand once. Both apps check
the downloaded file against the asset's `size` and its SHA-256 `digest`, which GitHub's API reports for every
upload, so a broken or swapped file is refused.

- **PC (the packaged app):** Update now downloads the zip and unpacks it next to the Pixe11 folder. When
  Pixe11 has closed, a small PowerShell script swaps only Pixe11's own files, then starts it again. The
  user's own files in the folder do not move. The old program files go to `Pixe11.old-<version>`. That folder
  is deleted only when everything in it is on the old release's list (`_internal\release-files.txt`, written by
  `make_release.ps1`); else it stays and Pixe11 says where it is. If the swap fails, or the new version has no
  `Pixe11.exe` or `_internal`, the old files come back. If one can't come back, it stays in that folder, and
  Pixe11 names the folder and says what to do. If Pixe11 can't start because of that, the script shows the
  message. If Pixe11 does not close in 60 seconds, nothing changes.
  Settings and presets stay (they live in the registry and `%LOCALAPPDATA%\Pixe11`). From source, or when the
  folder's parent isn't writable, the button is Download and the manual steps apply: close Pixe11, unzip over
  the old folder. **When the camera DLLs changed, write "run Install cameras.cmd" in the release notes**: the
  updated app then repeats it (every build of the DLLs differs, so the app can't tell).
- **Phone:** Update now downloads the APK, checks it is a newer Pixe11 signed with the same key, and hands it
  to Android's installer, which asks to confirm. The first time Android asks to allow installs from Pixe11.
  The pairing code and settings stay. Installing ends a running stream.

### Testing the updaters before a release

Serve a `releases/latest`-shaped JSON and the files from a local server, and point a build at it:
- PC: set `PIXE11_UPDATE_URL=http://127.0.0.1:8000/latest.json` before starting a packaged copy whose
  `_internal\VERSION` says an older version.
- Phone: build with `VERSION` set older and `-Ppixe11UpdateUrl=http://127.0.0.1:8000/latest.json`, install it,
  and `adb reverse tcp:8000 tcp:8000`. Such a test build checks on every start and allows plain http.
Never publish a test build.
