# Builds the Pixe11 cameras for install_vcam.ps1:
#   - the DirectShow camera (pc\native\pixe11-cam, x64 Release) -> pc\vcam\pixe11cam.dll;
#   - on Windows 11, the Media Foundation camera (build_mfcam.ps1) -> pc\vcam\mf\.
# Needs VS 2022 Build Tools (C++); the Windows camera also needs a Windows 11 SDK.
$ErrorActionPreference = 'Stop'
$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$sln = Join-Path $root 'native\pixe11-cam\softcam.sln'

$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$msbuild = & $vswhere -latest -products * -requires Microsoft.Component.MSBuild -find 'MSBuild\**\Bin\amd64\MSBuild.exe' | Select-Object -First 1
if (-not $msbuild) { Write-Error 'MSBuild not found: install Visual Studio 2022 Build Tools with C++.'; exit 1 }

# PostBuildEventUseInBuild=false: upstream's post-build copy breaks on paths with spaces and is not needed.
& $msbuild $sln -t:softcam -p:Configuration=Release -p:Platform=x64 -p:PostBuildEventUseInBuild=false -m -v:minimal -nologo
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$out = Join-Path $root 'vcam'
New-Item -ItemType Directory -Force -Path $out | Out-Null
Copy-Item (Join-Path $root 'native\pixe11-cam\x64\Release\softcam.dll') (Join-Path $out 'pixe11cam.dll') -Force
Write-Output "built: $(Join-Path $out 'pixe11cam.dll')"

if ([Environment]::OSVersion.Version.Build -ge 22000) {
    & (Join-Path $PSScriptRoot 'build_mfcam.ps1')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
