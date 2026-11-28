# Builds the EyeX1 virtual camera DLL (pc\native\eyex1-cam, x64 Release) and copies it to
# pc\vcam\eyex1cam.dll, where the app and install_vcam.ps1 pick it up. Needs VS 2022 Build Tools (C++).
$ErrorActionPreference = 'Stop'
$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$sln = Join-Path $root 'native\eyex1-cam\softcam.sln'

$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$msbuild = & $vswhere -latest -products * -requires Microsoft.Component.MSBuild -find 'MSBuild\**\Bin\amd64\MSBuild.exe' | Select-Object -First 1
if (-not $msbuild) { Write-Error 'MSBuild not found: install Visual Studio 2022 Build Tools with C++.'; exit 1 }

# PostBuildEventUseInBuild=false: upstream's post-build copy breaks on paths with spaces and is not needed.
& $msbuild $sln -t:softcam -p:Configuration=Release -p:Platform=x64 -p:PostBuildEventUseInBuild=false -m -v:minimal -nologo
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$out = Join-Path $root 'vcam'
New-Item -ItemType Directory -Force -Path $out | Out-Null
Copy-Item (Join-Path $root 'native\eyex1-cam\x64\Release\softcam.dll') (Join-Path $out 'eyex1cam.dll') -Force
Write-Output "built: $(Join-Path $out 'eyex1cam.dll')"
