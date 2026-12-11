# Creates (or updates) "Pixe11" shortcuts on the Desktop and in the Start menu that start the
# packaged app, pc\dist\Pixe11\Pixe11.exe. Safe to run again: existing shortcuts are overwritten, and
# the old "PhoneCam" and "EyeX1" shortcuts are removed.
#
#   powershell -ExecutionPolicy Bypass -File pc\tools\make_shortcut.ps1
#
# Build the exe first (in pc\: uv run python -m PyInstaller --noconfirm phonecam.spec).
$ErrorActionPreference = 'Stop'

$exe = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\dist\Pixe11\Pixe11.exe'))
if (-not (Test-Path -LiteralPath $exe)) {
    Write-Error "Pixe11.exe not found at $exe. Build it first: in pc\, run 'uv run python -m PyInstaller --noconfirm phonecam.spec'."
    exit 1
}
$workDir = Split-Path -Parent $exe

$folders = @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))  # Programs = Start menu
foreach ($f in $folders) {
    foreach ($name in 'PhoneCam.lnk', 'EyeX1.lnk') {  # the app was called PhoneCam, then EyeX1
        $old = Join-Path $f $name
        if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old -Force }
    }
}
$targets = $folders | ForEach-Object { Join-Path $_ 'Pixe11.lnk' }

$shell = New-Object -ComObject WScript.Shell
foreach ($lnk in $targets) {
    $dir = Split-Path -Parent $lnk
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
    $shortcut = $shell.CreateShortcut($lnk)
    $shortcut.TargetPath = $exe
    $shortcut.WorkingDirectory = $workDir
    $shortcut.IconLocation = "$exe,0"
    $shortcut.Description = 'Pixe11 - phone, webcam or image as a virtual camera'
    $shortcut.Save()
    Write-Output "shortcut: $lnk -> $exe"
}
