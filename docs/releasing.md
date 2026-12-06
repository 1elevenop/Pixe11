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
| Download opens | `Pixe11-windows.zip` | `Pixe11-android.apk` |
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
   `gh release create v0.3.0 pc\release\Pixe11-windows.zip pc\release\Pixe11-android.apk --title "Pixe11 0.3.0" --notes-file notes.md`

Done. Each app sees it on its next check (at start, or within 6 hours).

## Rules

- The tag must look like `v0.3.0`. Tags like `v0.3.0-beta` are ignored.
- Keep the file names `Pixe11-windows.zip` and `Pixe11-android.apk`. The apps and the README look for them.
- A **pre-release** or a **draft** notifies no one. Use one to test a build first.
- Sign the APK with the same key every time (`docs/android-release.md`), or Android refuses to
  install it over the old app.
- GitHub allows 60 checks an hour per network without a login. The apps ask at most once in 6 hours.

## How users update

- **PC:** click Download, close Pixe11, unzip over the old Pixe11 folder. Settings and presets stay
  (they live in the registry and `%LOCALAPPDATA%\Pixe11`, not in the folder).
- **Phone:** tap Download update, then open the APK. Android may ask to allow installs from the
  browser once. The pairing code and settings stay.
