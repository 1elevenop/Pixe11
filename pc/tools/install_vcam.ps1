# Installs (or with -Uninstall removes) the Pixe11 cameras, asking for admin rights once (UAC).
#   - The DirectShow camera "Pixe11" (eyex1cam.dll in C:\Program Files\EyeX1): Zoom, Meet, Teams, Discord, OBS.
#     Several apps can use it at once.
#   - Windows 11 (build 22000+) also: the Windows (Media Foundation) camera (install_mfcam.ps1,
#     C:\Program Files\EyeX1\mf), for WhatsApp and the Camera app. It is listed as "Pixe11 (Windows Virtual
#     Camera)" (just "Pixe11" in the Camera app), also in DirectShow apps, so those show Pixe11 twice. Windows
#     lets only one app at a time use a virtual camera (Phone Link's too), which is why the DirectShow camera
#     stays. -WindowsCameraOnly installs the Windows camera alone: one Pixe11 everywhere, one app at a time.
#     Installing or removing stops the Windows Frame Server service, which interrupts any camera in use,
#     including a webcam in a call.
# Build first with build_vcam.ps1. Restart the Pixe11 app afterwards, and re-pick the camera in apps that
# remembered another one.
#
#   powershell -ExecutionPolicy Bypass -File pc\tools\install_vcam.ps1 [-Uninstall] [-WindowsCameraOnly]
param([switch]$Uninstall, [switch]$WindowsCameraOnly, [string]$Log)
$ErrorActionPreference = 'Stop'

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    # The elevated copy runs in its own window, which closes when it ends: it writes to a log we print here.
    $Log = Join-Path $env:TEMP "eyex1-install-$PID.log"
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-Log', "`"$Log`"")
    if ($Uninstall) { $argList += '-Uninstall' }
    if ($WindowsCameraOnly) { $argList += '-WindowsCameraOnly' }
    $p = Start-Process powershell -Verb RunAs -ArgumentList $argList -Wait -PassThru
    if (Test-Path $Log) { Get-Content $Log; Remove-Item $Log -Force }
    exit $p.ExitCode
}

if ($Log) { Start-Transcript -Path $Log -Force | Out-Null }
$code = 0
try {
    $dir = Join-Path $env:ProgramFiles 'EyeX1'
    $dll = Join-Path $dir 'eyex1cam.dll'
    $mfDir = Join-Path $dir 'mf'
    $mfScript = Join-Path $PSScriptRoot 'install_mfcam.ps1'
    $win11 = [Environment]::OSVersion.Version.Build -ge 22000

    Add-Type -Namespace Pixe11 -Name Native -MemberDefinition @'
[DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
public static extern bool MoveFileEx(string from, string to, int flags);
'@
    function Remove-AtReboot([string]$path) {
        # [NullString]: PowerShell would pass $null as "" and MoveFileEx would fail
        if ([Pixe11.Native]::MoveFileEx($path, [NullString]::Value, 4)) {   # MOVEFILE_DELAY_UNTIL_REBOOT
            Write-Output "in use by an app, deleted at next reboot: $path"
        } else {
            Write-Output "WARNING: could not schedule $path for deletion (error $([Runtime.InteropServices.Marshal]::GetLastWin32Error()))"
        }
    }

    # A camera DLL an app still has open can't be deleted or overwritten, but it can be renamed: move it
    # aside and delete it at the next reboot.
    function Remove-LockedFile([string]$path) {
        try { [IO.File]::Delete($path) }
        catch {
            $old = "$path.$([DateTime]::Now.Ticks).old"
            [IO.File]::Move($path, $old)
            Remove-AtReboot $old
        }
    }

    # regsvr32 is a GUI program: `&` would not wait for it
    function Unregister-Dll([string]$path) {
        [void](Start-Process regsvr32.exe -ArgumentList '/s', '/u', "`"$path`"" -Wait -PassThru)
    }

    function Invoke-MF([switch]$Remove) {
        if ($Remove) { & $mfScript -Uninstall } else { & $mfScript }
        if ($LASTEXITCODE -ne 0) { throw "install_mfcam.ps1 failed ($LASTEXITCODE)" }
    }

    if ($Uninstall) {
        if (Test-Path $mfDir) { Invoke-MF -Remove }
        if (Test-Path $dll) {
            Unregister-Dll $dll
            Remove-LockedFile $dll
        }
        Get-ChildItem $dir -Filter '*.old' -ErrorAction SilentlyContinue | ForEach-Object {
            $old = $_.FullName   # from an earlier run; inside catch, $_ is the error
            try { [IO.File]::Delete($old) } catch { Remove-AtReboot $old }
        }
        if (Test-Path $dir) {
            if (Get-ChildItem $dir -Force -Exclude '*.old') { Write-Output "left in place (not ours?): $dir" }
            elseif (Get-ChildItem $dir -Force) { Remove-AtReboot $dir }   # after the .old files above
            else { Remove-Item $dir -Force }
        }
        Write-Output 'Pixe11 cameras removed'
    }
    else {
        if ($win11) { Invoke-MF }   # first: if it fails, a DirectShow camera already here stays
        if (-not ($win11 -and $WindowsCameraOnly)) {
            $src = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\vcam\eyex1cam.dll'))
            if (-not (Test-Path $src)) { throw "Build it first: pc\tools\build_vcam.ps1 ($src missing)" }
            New-Item -ItemType Directory -Force -Path $dir | Out-Null
            if (Test-Path $dll) {
                Unregister-Dll $dll
                Remove-LockedFile $dll
            }
            Copy-Item $src $dll -Force
            $p = Start-Process regsvr32.exe -ArgumentList '/s', "`"$dll`"" -Wait -PassThru
            if ($p.ExitCode -ne 0) { throw "regsvr32 failed ($($p.ExitCode))" }
            Write-Output "DirectShow camera installed: $dll"
        }
        elseif (Test-Path $dll) {
            Unregister-Dll $dll
            Remove-LockedFile $dll
            Write-Output 'DirectShow camera removed (-WindowsCameraOnly)'
        }
    }
}
catch {
    Write-Output "ERROR: $_"
    $code = 1
}
finally {
    if ($Log) { Stop-Transcript | Out-Null }
}
exit $code
