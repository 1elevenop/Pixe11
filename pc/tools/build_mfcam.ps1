# Builds the Pixe11 Media Foundation camera (Windows 11): pc\native\pixe11-mfcam -> pc\vcam\mf\
#   pixe11mfcam.dll  the media source the Windows Frame Server loads
#   pixe11mfreg.exe  registers / removes the camera (install, uninstall, hold <s>)
#   pixe11mftest.exe reads frames from the DLL in-process (no Frame Server, no admin)
# Needs VS 2022 Build Tools (C++, v143) and a Windows 11 SDK. The two NuGet packages (C++/WinRT, WIL) are
# fetched straight from nuget.org into pc\native\pixe11-mfcam\packages when missing, so no NuGet source
# needs to be configured.
$ErrorActionPreference = 'Stop'
$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$proj = Join-Path $root 'native\pixe11-mfcam'

$packages = @(
    @{ id = 'Microsoft.Windows.CppWinRT'; version = '3.0.260818.1' },
    @{ id = 'Microsoft.Windows.ImplementationLibrary'; version = '1.0.260126.7' }
)
foreach ($p in $packages) {
    $dst = Join-Path $proj "packages\$($p.id).$($p.version)"
    if (Test-Path $dst) { continue }
    $low = $p.id.ToLower()
    $zip = "$dst.zip"
    New-Item -ItemType Directory -Force -Path (Split-Path $dst) | Out-Null
    Invoke-WebRequest "https://api.nuget.org/v3-flatcontainer/$low/$($p.version)/$low.$($p.version).nupkg" -OutFile $zip
    Expand-Archive $zip $dst -Force
    Remove-Item $zip
}

$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vs = & $vswhere -latest -products * -requires Microsoft.Component.MSBuild -property installationPath
if (-not $vs) { Write-Error 'Visual Studio 2022 Build Tools with C++ not found.'; exit 1 }
$msbuild = Join-Path $vs 'MSBuild\Current\Bin\amd64\MSBuild.exe'

& $msbuild (Join-Path $proj 'src\pixe11mfcam.vcxproj') -p:Configuration=Release -p:Platform=x64 -m -v:minimal -nologo
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$out = Join-Path $root 'vcam\mf'
New-Item -ItemType Directory -Force -Path $out | Out-Null
Copy-Item (Join-Path $proj 'src\x64\Release\pixe11mfcam.dll') $out -Force

# the two small tools: one file each, built with cl
$tools = Join-Path $proj 'tools'
$obj = Join-Path $proj 'x64\tools'
New-Item -ItemType Directory -Force -Path $obj | Out-Null
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
foreach ($t in 'pixe11mfreg', 'pixe11mftest') {
    cmd /c "`"$vcvars`" >nul && cl /nologo /EHsc /O2 /MT /W3 `"/Fo$obj\\`" `"/Fe$out\$t.exe`" `"$tools\$t.cpp`""
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
Write-Output "built: $out (pixe11mfcam.dll, pixe11mfreg.exe, pixe11mftest.exe)"
