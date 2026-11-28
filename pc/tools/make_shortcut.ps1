# Creates (or updates) "PhoneCam" shortcuts on the Desktop and in the Start menu that start the
# packaged app, pc\dist\PhoneCam\PhoneCam.exe. Safe to run again: existing shortcuts are overwritten.
#
#   powershell -ExecutionPolicy Bypass -File pc\tools\make_shortcut.ps1
#
# Build the exe first (in pc\: uv run pyinstaller --noconfirm phonecam.spec).
$ErrorActionPreference = 'Stop'

$exe = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\dist\PhoneCam\PhoneCam.exe'))
if (-not (Test-Path -LiteralPath $exe)) {
    Write-Error "PhoneCam.exe not found at $exe. Build it first: in pc\, run 'uv run pyinstaller --noconfirm phonecam.spec'."
    exit 1
}
$workDir = Split-Path -Parent $exe

$targets = @(
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'PhoneCam.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'PhoneCam.lnk')  # Start menu (current user)
)

$shell = New-Object -ComObject WScript.Shell
foreach ($lnk in $targets) {
    $dir = Split-Path -Parent $lnk
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
    $shortcut = $shell.CreateShortcut($lnk)
    $shortcut.TargetPath = $exe
    $shortcut.WorkingDirectory = $workDir
    $shortcut.IconLocation = "$exe,0"
    $shortcut.Description = 'PhoneCam - use the phone as a webcam and microphone'
    $shortcut.Save()
    Write-Output "shortcut: $lnk -> $exe"
}
