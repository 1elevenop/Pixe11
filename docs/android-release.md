# Pixe11 phone app: release build and install guide

The phone app has no store listing. You build a signed APK and sideload it.

## 1. Create the signing key (once)

The key is the app's permanent identity. Every later update must be signed with the same key, or
Android refuses to install it over the old one. Keep a backup of the `.jks` file and its password
somewhere safe outside the repo. Both are gitignored.

From `android\` in PowerShell. `keytool` comes with Android Studio's JDK and is usually not on PATH,
so call it by its full path:

```powershell
& "C:\Program Files\Android\Android Studio\jbr\bin\keytool.exe" -genkeypair -v -keystore eyex1-release.jks -alias eyex1 -keyalg RSA -keysize 4096 -validity 10000
```

Then create `android\keystore.properties`:

```properties
storeFile=eyex1-release.jks
storePassword=<the password you chose>
keyAlias=eyex1
keyPassword=<the key password>
```

## 2. Build

From `android\`:

```powershell
.\gradlew.bat assembleRelease --offline -x lintVitalAnalyzeRelease -x lintVitalReportRelease -x lintVitalRelease
```

The APK lands in `app\build\outputs\apk\release\app-release.apk`. Without `keystore.properties` it
is `app-release-unsigned.apk`, which Android will not install.

The `-x lintVital…` flags skip the release lint check, because it needs a lint download that is not
in the offline Gradle cache. Drop them (and `--offline`) on a machine that is online.

Before each release, raise `versionCode` (by 1) and `versionName` in `app\build.gradle.kts`.

## 3. Install on a phone

The app needs Android 9 or newer. It works on any CPU type and without root.

- **With a USB cable:** turn on USB debugging (Settings > About phone > tap Build number 7 times,
  then Developer options > USB debugging), then run
  `adb install -r app\build\outputs\apk\release\app-release.apk`.
- **Without a cable:** copy the APK to the phone (USB, cloud drive, a chat app), open it in the Files
  app, and allow "Install unknown apps" for that app when Android asks.

**Switching from a debug build:** a release-signed APK will not install over a debug build, because
the signatures differ. Uninstall the debug build first. This resets the phone app's settings and
pairing code.

On first start, allow Camera, Microphone and Notifications. Then follow
[android-battery.md](android-battery.md) so the phone does not stop the stream when the screen is off.
