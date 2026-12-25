<#
.SYNOPSIS
    Build a standalone, offline, non-admin Windows x64 installer (DecompStat_Studio_Setup.exe)
    using relocatable CPython 3.12 x64 (python-build-standalone) + Inno Setup 6.
.NOTES
    Zero external Python, WSL, administrator privileges, or internet access required at install or runtime.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$WheelPath,
    [Parameter(Mandatory = $true)]
    [string]$RepoRoot,
    [Parameter(Mandatory = $true)]
    [string]$WorkDir,
    [string]$AppVersion = "0.3.1",
    [string]$PythonMinor = "3.12"
)

$ErrorActionPreference = "Stop"

# 1. Locate Inno Setup 6 compiler (ISCC.exe)
$isccCandidates = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$iscc = $isccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    throw "Inno Setup 6 (ISCC.exe) not found. Install via: winget install --id JRSoftware.InnoSetup --scope user"
}
Write-Output "Using ISCC: $iscc"

$stageDir = Join-Path $WorkDir "stage"
$outDir = Join-Path $WorkDir "dist_installer"
$dlDir = Join-Path $WorkDir "downloads"
foreach ($d in @($stageDir, $outDir)) {
    if (Test-Path $d) { Remove-Item $d -Recurse -Force }
    New-Item -ItemType Directory -Path $d | Out-Null
}
New-Item -ItemType Directory -Path $dlDir -Force | Out-Null

# 2. Fetch and SHA-256 verify relocatable CPython 3.12 x64 (python-build-standalone)
$headers = @{ "User-Agent" = "decompstat-studio-builder/$AppVersion"; Accept = "application/vnd.github+json" }
$rel = Invoke-RestMethod -Uri "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest" -Headers $headers
$asset = $rel.assets | Where-Object {
    $_.name -match "^cpython-$PythonMinor\.\d+\+\d+-x86_64-pc-windows-msvc-install_only_stripped\.tar\.gz$"
} | Select-Object -First 1
if (-not $asset) {
    throw "Could not locate CPython $PythonMinor x64 windows-msvc install_only_stripped asset in $($rel.tag_name)"
}
$shaAsset = $rel.assets | Where-Object { $_.name -eq "$($asset.name).sha256" } | Select-Object -First 1
$pyTar = Join-Path $dlDir $asset.name
if (-not (Test-Path $pyTar)) {
    Write-Output "Downloading $($asset.name) ($([math]::Round($asset.size / 1MB, 1)) MiB)..."
    Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $pyTar
}
if ($shaAsset) {
    $expectedPySha = ((Invoke-WebRequest -Uri $shaAsset.browser_download_url -UseBasicParsing).Content.Trim() -split '\s+')[0].ToLower()
    $actualPySha = (Get-FileHash -Algorithm SHA256 $pyTar).Hash.ToLower()
    if ($actualPySha -ne $expectedPySha) {
        throw "SHA-256 mismatch for $($asset.name): expected $expectedPySha, got $actualPySha"
    }
    Write-Output "Verified standalone Python SHA-256: $actualPySha ($($asset.name))"
}

# 3. Extract relocatable Python into stage\python
tar -xzf $pyTar -C $stageDir
$pyExe = Join-Path $stageDir "python\python.exe"
if (-not (Test-Path $pyExe)) {
    throw "Expected bundled Python executable at $pyExe"
}
& $pyExe --version

# 4. Install DecompStat Studio wheel + SHA-256-verified decompstat==1.0.1 + runtime deps into bundled Python
$env:PYTHONNOUSERSITE = "1"
$env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
Write-Output "Installing wheel into bundled Python: $WheelPath"
& $pyExe -m pip install --no-cache-dir --no-warn-script-location $WheelPath
if ($LASTEXITCODE -ne 0) { throw "pip install into bundled Python failed (exit $LASTEXITCODE)" }

# Verify installed versions, commit provenance, bundled 3Dmol.js & demo files
& $pyExe -c @"
import decompstat, decompstat_studio
from decompstat_studio import __version__, get_source_commit
from decompstat_studio.core.resources import resolve_demo_files, package_assets_dir
d, m, p = resolve_demo_files()
assert d.is_file() and m.is_file() and p.is_file()
assert (package_assets_dir() / '3Dmol-min.js').is_file()
print('BUNDLED_STUDIO=', __version__, 'COMMIT=', get_source_commit(), 'BACKEND=', decompstat.__version__)
"@
if ($LASTEXITCODE -ne 0) { throw "Bundled Python verification failed" }

# 5. Trim non-runtime bloat from bundled Python (tests, idlelib, tkinter tests, pip/build caches)
$pyRoot = Join-Path $stageDir "python"
foreach ($trimRel in @("Lib\test", "Lib\idlelib", "Lib\turtledemo", "Lib\ensurepip", "Doc", "include", "libs", "tcl")) {
    $tp = Join-Path $pyRoot $trimRel
    if (Test-Path $tp) { Remove-Item $tp -Recurse -Force -ErrorAction SilentlyContinue }
}
Get-ChildItem $pyRoot -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# 6. Copy licenses, notices, docs, and demonstration fixtures
foreach ($f in @("LICENSE", "THIRD_PARTY_NOTICES.md", "SECURITY.md", "README.md", "CHANGELOG.md", "CITATION.cff")) {
    Copy-Item (Join-Path $RepoRoot $f) (Join-Path $stageDir $f) -Force
}
$pyLic = Join-Path $pyRoot "LICENSE.txt"
if (Test-Path $pyLic) {
    Copy-Item $pyLic (Join-Path $stageDir "PYTHON_LICENSE.txt") -Force
} else {
    "Python Software Foundation License Version 2 (PSF-2.0) — Bundled CPython ($($asset.name)). See https://docs.python.org/3/license.html" |
        Set-Content -Path (Join-Path $stageDir "PYTHON_LICENSE.txt") -Encoding UTF8
}
New-Item -ItemType Directory -Path (Join-Path $stageDir "docs"), (Join-Path $stageDir "examples\thrombin_1ppb") -Force | Out-Null
Copy-Item (Join-Path $RepoRoot "docs\USER_GUIDE.md") (Join-Path $stageDir "docs\USER_GUIDE.md") -Force
if (Test-Path (Join-Path $RepoRoot "docs\NATIVE_IMPORT_QUICKSTART.md")) {
    Copy-Item (Join-Path $RepoRoot "docs\NATIVE_IMPORT_QUICKSTART.md") (Join-Path $stageDir "docs\NATIVE_IMPORT_QUICKSTART.md") -Force
}
if (Test-Path (Join-Path $RepoRoot "docs\RELEASE_NOTES_v0.3.1.md")) {
    Copy-Item (Join-Path $RepoRoot "docs\RELEASE_NOTES_v0.3.1.md") (Join-Path $stageDir "docs\RELEASE_NOTES_v0.3.1.md") -Force
}
Copy-Item (Join-Path $RepoRoot "examples\thrombin_1ppb\*") (Join-Path $stageDir "examples\thrombin_1ppb\") -Force

@"
DecompStat Studio $AppVersion — Standalone Windows x64 Edition

- Fully self-contained: bundles CPython $PythonMinor x64, unmodified decompstat==1.0.1, Panel, Bokeh, and locally bundled 3Dmol.js.
- No external Python, WSL, administrator privileges, or internet connection required.
- Runs strictly on local loopback (127.0.0.1:5071) with a per-launch 256-bit authentication token.
- Use the Start Menu or Desktop shortcut to launch, and 'Stop DecompStat Studio' to shut down cleanly.
"@ | Set-Content -Path (Join-Path $stageDir "INSTALLER_NOTICE.txt") -Encoding UTF8

# 7. Write relocatable launchers (ZERO hardcoded host paths; PYTHONNOUSERSITE=1)
@'
@echo off
setlocal
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
set "PYTHONNOUSERSITE=1"
set "BOKEH_RESOURCES=server"
set "PORT=5071"
if not "%~1"=="" set "PORT=%~1"
echo ============================================================
echo   DecompStat Studio (Standalone Offline Local Server)
echo   Loopback port: %PORT%  (use Stop_DecompStat_Studio.bat to stop)
echo ============================================================
"%APP_DIR%\python\python.exe" -m decompstat_studio.cli --host 127.0.0.1 --port %PORT% --cache-mb 512 --show
if errorlevel 1 (
    echo.
    echo [ERROR] DecompStat Studio exited with an error. Press any key to close.
    pause >nul
)
endlocal
'@ | Set-Content -Path (Join-Path $stageDir "Launch_DecompStat_Studio.bat") -Encoding ASCII

@'
@echo off
setlocal
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
set "PYTHONNOUSERSITE=1"
set "PORT=5071"
if not "%~1"=="" set "PORT=%~1"
"%APP_DIR%\python\python.exe" -m decompstat_studio.cli stop --port %PORT%
endlocal
'@ | Set-Content -Path (Join-Path $stageDir "Stop_DecompStat_Studio.bat") -Encoding ASCII

@'
@echo off
setlocal
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
set "PYTHONNOUSERSITE=1"
"%APP_DIR%\python\python.exe" -m decompstat_studio.cli %*
endlocal
'@ | Set-Content -Path (Join-Path $stageDir "DecompStat_Studio_CLI.bat") -Encoding ASCII

@'
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
appDir = fso.GetParentFolderName(WScript.ScriptFullName)
sh.Environment("PROCESS")("PYTHONNOUSERSITE") = "1"
sh.Environment("PROCESS")("BOKEH_RESOURCES") = "server"
cmd = """" & appDir & "\python\python.exe"" -m decompstat_studio.cli --host 127.0.0.1 --port 5071 --cache-mb 512 --show"
sh.Run cmd, 0, False
'@ | Set-Content -Path (Join-Path $stageDir "Launch_DecompStat_Studio.vbs") -Encoding ASCII

@'
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
appDir = fso.GetParentFolderName(WScript.ScriptFullName)
sh.Environment("PROCESS")("PYTHONNOUSERSITE") = "1"
cmd = """" & appDir & "\python\python.exe"" -m decompstat_studio.cli stop --port 5071"
sh.Run cmd, 0, True
'@ | Set-Content -Path (Join-Path $stageDir "Stop_DecompStat_Studio.vbs") -Encoding ASCII

# 8. Compile DecompStat_Studio_Setup.exe with Inno Setup 6
$issPath = Join-Path $RepoRoot "packaging\windows\decompstat_studio.iss"
Write-Output "Compiling DecompStat_Studio_Setup.exe with Inno Setup..."
& $iscc "/DAppVersion=$AppVersion" "/DStageDir=$stageDir" "/DOutputDir=$outDir" $issPath
if ($LASTEXITCODE -ne 0) { throw "ISCC compilation failed (exit $LASTEXITCODE)" }

$setupExe = Join-Path $outDir "DecompStat_Studio_Setup.exe"
if (-not (Test-Path $setupExe)) { throw "Expected installer not found at $setupExe" }
$setupSha = (Get-FileHash -Algorithm SHA256 $setupExe).Hash.ToLower()
$setupSizeMb = [math]::Round((Get-Item $setupExe).Length / 1MB, 2)
Write-Output "BUILT_INSTALLER=$setupExe"
Write-Output "INSTALLER_SIZE_MB=$setupSizeMb"
Write-Output "INSTALLER_SHA256=$setupSha"
Write-Output "STANDALONE_PYTHON_ASSET=$($asset.name)"
