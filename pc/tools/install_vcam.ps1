# Installs (or with -Uninstall removes) the EyeX1 virtual camera: copies eyex1cam.dll to
# C:\Program Files\EyeX1 and registers it, so camera apps list "EyeX1". Asks for admin rights (UAC).
#
#   powershell -ExecutionPolicy Bypass -File pc\tools\install_vcam.ps1 [-Uninstall]
param([switch]$Uninstall)
$ErrorActionPreference = 'Stop'

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
    if ($Uninstall) { $argList += '-Uninstall' }
    $p = Start-Process powershell -Verb RunAs -ArgumentList $argList -Wait -PassThru
    exit $p.ExitCode
}

$dir = Join-Path $env:ProgramFiles 'EyeX1'
$dll = Join-Path $dir 'eyex1cam.dll'
if ($Uninstall) {
    if (Test-Path $dll) { & regsvr32.exe /s /u $dll; Remove-Item $dll -Force }
    Write-Output 'EyeX1 camera removed'
    exit 0
}

$src = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\vcam\eyex1cam.dll'))
if (-not (Test-Path $src)) { Write-Error "Build it first: pc\tools\build_vcam.ps1 ($src missing)"; exit 1 }
New-Item -ItemType Directory -Force -Path $dir | Out-Null
if (Test-Path $dll) { & regsvr32.exe /s /u $dll }   # an app using the camera keeps the old file locked
Copy-Item $src $dll -Force
$p = Start-Process regsvr32.exe -ArgumentList '/s', "`"$dll`"" -Wait -PassThru
if ($p.ExitCode -ne 0) { Write-Error "regsvr32 failed ($($p.ExitCode))"; exit $p.ExitCode }
Write-Output "EyeX1 camera installed: $dll"
