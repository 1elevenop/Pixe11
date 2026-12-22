# Builds the GitHub Release files into pc\release: Pixe11-windows-x64.zip and Pixe11-android.apk.
# Keep those names: the README links releases/latest/download/<name>.
#   - the zip: the packaged app (pc\dist\Pixe11), both camera DLLs in vcam\, the install scripts in tools\
#     (install_vcam.ps1 finds ..\vcam from there), Install/Uninstall cameras.cmd and README.txt
#     (pc\tools\release-readme.txt, with {version} filled in). _internal\release-files.txt lists every
#     file of the zip: the updater deletes an old copy only when all its files are on that list.
#   - the APK: the signed release build. Needs android\keystore.properties (docs/android-release.md).
# Then: gh release create v<version> pc\release\Pixe11-windows-x64.zip pc\release\Pixe11-android.apk --notes-file <notes>
#
# The version comes from the VERSION file at the repo root (both apps read it); -Version, if given,
# must match it. The tag must be v<version>: installed apps compare it with their own version to
# show "Update available" (docs/releasing.md).
#
#   powershell -ExecutionPolicy Bypass -File pc\tools\make_release.ps1
param([string]$Version)
$ErrorActionPreference = 'Stop'
$pc = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$fileVersion = (Get-Content (Join-Path $pc '..\VERSION') -Raw).Trim()
if (-not $Version) { $Version = $fileVersion }
if ($Version -ne $fileVersion) { throw "VERSION says $fileVersion, not $Version. Edit VERSION first (docs/releasing.md)" }
$android = Join-Path $pc '..\android'
$out = Join-Path $pc 'release'
if (-not (Test-Path (Join-Path $android 'keystore.properties'))) { throw 'android\keystore.properties missing: see docs/android-release.md' }

# Both cameras ship in every zip (the installer picks by Windows version), so build both; the file checks
# below are the success test (the build scripts can leave a stale non-zero $LASTEXITCODE).
Remove-Item (Join-Path $pc 'vcam') -Recurse -Force -ErrorAction SilentlyContinue
& (Join-Path $PSScriptRoot 'build_vcam.ps1')
& (Join-Path $PSScriptRoot 'build_mfcam.ps1')
foreach ($f in 'vcam\pixe11cam.dll', 'vcam\mf\pixe11mfcam.dll', 'vcam\mf\pixe11mfreg.exe') {
    if (-not (Test-Path (Join-Path $pc $f))) { throw "missing $f" }
}

Push-Location $pc
try { uv run python -m PyInstaller --noconfirm phonecam.spec; if ($LASTEXITCODE) { throw 'pyinstaller failed' } } finally { Pop-Location }
Push-Location $android
try {
    .\gradlew.bat assembleRelease --offline -x lintVitalAnalyzeRelease -x lintVitalReportRelease -x lintVitalRelease
    if ($LASTEXITCODE) { throw 'assembleRelease failed' }
} finally { Pop-Location }
$apk = Join-Path $android 'app\build\outputs\apk\release\app-release.apk'
if (-not (Test-Path $apk)) { throw "no signed APK at $apk" }

Remove-Item $out -Recurse -Force -ErrorAction SilentlyContinue
$dir = Join-Path $out 'Pixe11'
New-Item -ItemType Directory -Force (Join-Path $dir 'tools'), (Join-Path $dir 'vcam\mf') | Out-Null
Copy-Item (Join-Path $pc 'dist\Pixe11\*') $dir -Recurse
Copy-Item (Join-Path $PSScriptRoot 'install_vcam.ps1'), (Join-Path $PSScriptRoot 'install_mfcam.ps1'), (Join-Path $PSScriptRoot 'rename_mic.ps1') (Join-Path $dir 'tools')
Copy-Item (Join-Path $pc 'vcam\pixe11cam.dll') (Join-Path $dir 'vcam')
Copy-Item (Join-Path $pc 'vcam\mf\pixe11mfcam.dll'), (Join-Path $pc 'vcam\mf\pixe11mfreg.exe') (Join-Path $dir 'vcam\mf')
$run = 'powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\install_vcam.ps1"'
Set-Content (Join-Path $dir 'Install cameras.cmd') "@echo off`r`n$run`r`npause" -Encoding ascii
Set-Content (Join-Path $dir 'Uninstall cameras.cmd') "@echo off`r`n$run -Uninstall`r`npause" -Encoding ascii
(Get-Content (Join-Path $PSScriptRoot 'release-readme.txt') -Raw).Replace('{version}', $Version) |
    Set-Content (Join-Path $dir 'README.txt') -Encoding utf8

# The list of the zip's files, itself included (made empty first, so the listing finds it).
$list = Join-Path $dir '_internal\release-files.txt'
Set-Content -LiteralPath $list -Value $null
$files = Get-ChildItem -LiteralPath $dir -Recurse -File -Force | ForEach-Object { $_.FullName.Substring($dir.Length + 1) }
[IO.File]::WriteAllLines($list, [string[]]$files)

Compress-Archive -Path $dir -DestinationPath (Join-Path $out 'Pixe11-windows-x64.zip') -Force
Copy-Item $apk (Join-Path $out 'Pixe11-android.apk')
Get-ChildItem $out -File | ForEach-Object { '{0}  {1:N1} MB' -f $_.FullName, ($_.Length / 1MB) }
"Next: gh release create v$Version pc\release\Pixe11-windows-x64.zip pc\release\Pixe11-android.apk --title `"Pixe11 $Version`" --notes-file <notes.md>"
