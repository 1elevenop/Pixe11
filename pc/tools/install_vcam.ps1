# Installs (or with -Uninstall removes) the Pixe11 cameras, asking for admin rights once (UAC).
#   - The DirectShow camera "Pixe11" (pixe11cam.dll in C:\Program Files\Pixe11): Zoom, Meet, Teams, Discord, OBS.
#     Several apps can use it at once.
#   - Windows 11 (build 22000+) also: the Windows (Media Foundation) camera (install_mfcam.ps1,
#     C:\Program Files\Pixe11\mf), for WhatsApp and the Camera app. It is listed as "Pixe11 (Windows Virtual
#     Camera)" (just "Pixe11" in the Camera app), also in DirectShow apps, so those show Pixe11 twice. Windows
#     lets only one app at a time use a virtual camera (Phone Link's too), which is why the DirectShow camera
#     stays. -WindowsCameraOnly installs the Windows camera alone: one Pixe11 everywhere, one app at a time.
#     Installing or removing stops the Windows Frame Server service, which interrupts any camera in use,
#     including a webcam in a call.
# Installing also lists Pixe11 in Windows' installed apps (Settings > Apps, Control Panel > Programs);
# its Uninstall runs this script with -Uninstall from a copy in C:\Program Files\Pixe11\uninstall, which
# removes the cameras and the listing. An install from before the rename (C:\Program Files\EyeX1, eyex1cam.dll,
# the same camera IDs) is removed first, so apps keep the camera they had picked. The app itself is portable: delete its folder to remove it.
# Build first with build_vcam.ps1. Restart the Pixe11 app afterwards, and re-pick the camera in apps that
# remembered another one.
#
#   powershell -ExecutionPolicy Bypass -File pc\tools\install_vcam.ps1 [-Uninstall] [-WindowsCameraOnly]
param([switch]$Uninstall, [switch]$WindowsCameraOnly, [string]$Log)
$ErrorActionPreference = 'Stop'

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    # The elevated copy runs in its own window, which closes when it ends: it writes to a log we print here.
    $Log = Join-Path $env:TEMP "pixe11-install-$PID.log"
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
    $dir = Join-Path $env:ProgramFiles 'Pixe11'
    $oldDir = Join-Path $env:ProgramFiles 'EyeX1'   # the folder before the rename
    $dll = Join-Path $dir 'pixe11cam.dll'
    $mfDir = Join-Path $dir 'mf'
    $mfScript = Join-Path $PSScriptRoot 'install_mfcam.ps1'
    $win11 = [Environment]::OSVersion.Version.Build -ge 22000
    $uninstDir = Join-Path $dir 'uninstall'
    $appKey = 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Pixe11'

    # The installed-apps listing. The app is found next to these scripts: the release zip has tools\ beside
    # Pixe11.exe, a checkout has the build in pc\dist\Pixe11.
    function Register-App {
        $root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
        $appDir = @($root, (Join-Path $root 'dist\Pixe11')) | Where-Object { Test-Path (Join-Path $_ 'Pixe11.exe') } |
            Select-Object -First 1
        $versionFiles = @()
        if ($appDir) { $versionFiles += (Join-Path $appDir '_internal\VERSION'), (Join-Path $appDir 'VERSION') }
        $versionFiles += Join-Path $root '..\VERSION'   # a checkout (pc\..\VERSION)
        $versionFile = $versionFiles | Where-Object { Test-Path $_ } | Select-Object -First 1
        $version = if ($versionFile) { (Get-Content $versionFile -Raw).Trim() } else { '' }
        New-Item -ItemType Directory -Force -Path $uninstDir | Out-Null
        foreach ($f in 'install_vcam.ps1', 'install_mfcam.ps1') {
            $from = Join-Path $PSScriptRoot $f
            $to = Join-Path $uninstDir $f
            if ($from -ne $to) { Copy-Item $from $to -Force }
        }
        $icons = @(Join-Path $root 'phonecam\assets\pixe11.ico')   # a checkout
        if ($appDir) { $icons = @(Join-Path $appDir '_internal\phonecam\assets\pixe11.ico') + $icons }
        $icon = $icons | Where-Object { Test-Path $_ } | Select-Object -First 1
        $iconCopy = Join-Path $uninstDir 'pixe11.ico'   # kept: the app's folder may move or go
        if ($icon) { Copy-Item $icon $iconCopy -Force }
        $script = Join-Path $uninstDir 'install_vcam.ps1'
        New-Item -Path $appKey -Force | Out-Null
        $values = @{
            DisplayName     = 'Pixe11'
            Publisher       = 'Pixe11'
            UninstallString = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$script`" -Uninstall"
            NoModify        = 1
            NoRepair        = 1
            EstimatedSize   = 1024   # KB: the cameras; the portable app's folder isn't counted
        }
        if ($version) { $values.DisplayVersion = $version }
        if ($appDir) { $values.InstallLocation = $appDir }
        if (Test-Path $iconCopy) { $values.DisplayIcon = $iconCopy }
        foreach ($k in $values.Keys) {
            $type = if ($values[$k] -is [int]) { 'DWord' } else { 'String' }
            New-ItemProperty -Path $appKey -Name $k -Value $values[$k] -PropertyType $type -Force | Out-Null
        }
        Write-Output "listed in installed apps: Pixe11 $version"
    }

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

    # The DirectShow camera from before the rename: unregistered before the new one is registered (both use
    # the same CLSID, so the order matters), then its folder goes.
    function Remove-OldInstall {
        if (-not (Test-Path $oldDir)) { return }
        $oldDll = Join-Path $oldDir 'eyex1cam.dll'
        if (Test-Path $oldDll) {
            Unregister-Dll $oldDll
            Remove-LockedFile $oldDll
        }
        $oldUninst = Join-Path $oldDir 'uninstall'
        if (Test-Path $oldUninst) { Remove-Item $oldUninst -Recurse -Force }
        Get-ChildItem $oldDir -Filter '*.old' -ErrorAction SilentlyContinue | ForEach-Object {
            $old = $_.FullName
            try { [IO.File]::Delete($old) } catch { Remove-AtReboot $old }
        }
        if (Get-ChildItem $oldDir -Force -Exclude '*.old') { Write-Output "left in place (not ours?): $oldDir" }
        elseif (Get-ChildItem $oldDir -Force) { Remove-AtReboot $oldDir }
        else { Remove-Item $oldDir -Force }
        Write-Output "removed the install from before the rename: $oldDir"
    }

    function Invoke-MF([switch]$Remove) {
        if ($Remove) { & $mfScript -Uninstall } else { & $mfScript }
        if ($LASTEXITCODE -ne 0) { throw "install_mfcam.ps1 failed ($LASTEXITCODE)" }
    }

    if ($Uninstall) {
        if ((Test-Path $mfDir) -or (Test-Path (Join-Path $oldDir 'mf'))) { Invoke-MF -Remove }   # also takes an old EyeX1\mf camera away
        Remove-OldInstall
        if (Test-Path $dll) {
            Unregister-Dll $dll
            Remove-LockedFile $dll
        }
        if (Test-Path $appKey) { Remove-Item $appKey -Recurse -Force }
        if (Test-Path $uninstDir) { Remove-Item $uninstDir -Recurse -Force }   # this script may be running from it: it's in memory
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
        Remove-OldInstall
        if (-not ($win11 -and $WindowsCameraOnly)) {
            $src = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\vcam\pixe11cam.dll'))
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
        Register-App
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
