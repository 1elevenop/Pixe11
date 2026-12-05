# Installs (or with -Uninstall removes) the Pixe11 Media Foundation camera (Windows 11, build 22000+).
# Run elevated:
#   powershell -ExecutionPolicy Bypass -File pc\tools\install_mfcam.ps1 [-Uninstall] [-Log FILE]
# Copies pc\vcam\mf (from build_mfcam.ps1) to %ProgramFiles%\EyeX1\mf, registers the COM DLL and creates a
# System-lifetime "Pixe11" camera that survives reboots. Frame Server (LOCAL SERVICE) and packaged apps load the
# DLL, so it must live where they can read it: Program Files inherits read access for Users and
# ALL APPLICATION PACKAGES.
# It stops the Frame Server service (so no old DLL stays loaded), which interrupts every camera in use,
# including a real webcam in a call.
param([switch]$Uninstall, [string]$Log)
$ErrorActionPreference = 'Stop'
if ($Log) { Start-Transcript -Path $Log -Force | Out-Null }
try {
    $dir = Join-Path $env:ProgramFiles 'EyeX1\mf'
    $dll = Join-Path $dir 'eyex1mfcam.dll'
    $reg = Join-Path $dir 'eyex1mfreg.exe'

    function Remove-Camera {
        if (Test-Path $reg) { & $reg uninstall; Write-Output "eyex1mfreg uninstall exit $LASTEXITCODE" }
        if (Test-Path $dll) { & regsvr32.exe /s /u $dll | Out-Null }
    }

    Remove-Camera
    # Frame Server keeps a camera DLL loaded once any app has used the camera; stop it so files can be
    # replaced or deleted (it restarts on demand).
    Stop-Service FrameServer -Force -ErrorAction SilentlyContinue
    Stop-Service FrameServerMonitor -Force -ErrorAction SilentlyContinue

    # Phase 0 leftover: the VCamSample test source (2026-12-02). Session camera only, so just unregister it.
    $test = Join-Path $env:ProgramFiles 'EyeX1-test'
    if (Test-Path $test) {
        $p = Start-Process regsvr32.exe -ArgumentList '/s', '/u', "`"$test\VCamSampleSource.dll`"" -Wait -PassThru
        Remove-Item $test -Recurse -Force
        Write-Output "removed VCamSample test camera (regsvr32 /u exit $($p.ExitCode))"
    }

    if ($Uninstall) {
        if (Test-Path $dir) { Remove-Item $dir -Recurse -Force }   # throws if a file is still loaded
        if (Test-Path $dir) { throw "could not delete $dir" }
        Write-Output 'Windows camera uninstalled'
        exit 0
    }

    $src = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\vcam\mf'))
    if (-not (Test-Path (Join-Path $src 'eyex1mfcam.dll'))) { throw "Build it first: pc\tools\build_mfcam.ps1 ($src)" }
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    Copy-Item (Join-Path $src 'eyex1mfcam.dll'), (Join-Path $src 'eyex1mfreg.exe') $dir -Force

    $p = Start-Process regsvr32.exe -ArgumentList '/s', "`"$dll`"" -Wait -PassThru
    if ($p.ExitCode -ne 0) { throw "regsvr32 failed ($($p.ExitCode))" }
    & $reg install
    if ($LASTEXITCODE -ne 0) { throw "eyex1mfreg install failed ($LASTEXITCODE)" }
    Write-Output "Windows camera installed: $dll"
    exit 0
}
catch {
    Write-Output "ERROR: $_"
    exit 1
}
finally {
    if ($Log) { Stop-Transcript | Out-Null }
}
