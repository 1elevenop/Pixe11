Pixe11 for Windows (v{version})
===========================

Pixe11 turns your Android phone, a PC webcam, or a picture/GIF/video into a Windows camera
named "Pixe11" for Zoom, Meet, Teams, Discord, OBS and more.

Needs Windows 10 or 11 (64-bit).

1. Before extracting
   Right-click the downloaded zip > Properties > tick "Unblock" > OK. Then extract it to a
   folder you keep, for example C:\Pixe11. (The app is not code-signed, so without this
   Windows SmartScreen may warn about it. Choose "More info" > "Run anyway".)

2. Install the Pixe11 camera (once)
   Double-click "Install cameras.cmd" and accept the admin prompt.
   - Installs the "Pixe11" camera for Zoom, Meet, Teams, Discord, OBS.
   - On Windows 11 it also installs the Windows camera for WhatsApp and the Camera app.
   - Installing restarts the Windows camera service, so close calls that use a webcam first.
   To remove the cameras later, double-click "Uninstall cameras.cmd".
   Options from PowerShell:
     powershell -ExecutionPolicy Bypass -File tools\install_vcam.ps1 -WindowsCameraOnly
     powershell -ExecutionPolicy Bypass -File tools\install_vcam.ps1 -Uninstall

3. Phone microphone (optional)
   Install VB-Cable from https://vb-audio.com/Cable/ (free). Pixe11 plays the phone mic into
   "CABLE Input"; pick "CABLE Output" as the microphone in your call app.
   Optional: tools\rename_mic.ps1 renames "CABLE Output" to "Pixe11 Microphone" in every app
   (-Restore undoes it).

4. Run
   Start Pixe11.exe. Install the Pixe11 phone app (Pixe11-android.apk from the same release),
   and tap Start on the phone. Press Connect on the PC, tap "Pair a PC" on the phone and scan
   the QR code (or choose "Compare numbers"). You pair only once.

Logs: %LOCALAPPDATA%\Pixe11\pixe11.log
More help: https://github.com/1elevenop/Pixe11

