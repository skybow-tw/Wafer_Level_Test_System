# Build dist\WaferLevel\WaferLevel.exe (onedir mode for fast startup and rebuilds).
param(
    [switch]$InstallDeps,
    [switch]$Clean
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Python = Join-Path $Root "venv\Scripts\python.exe"
$VenvCreated = $false
if (-not (Test-Path $Python)) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -m venv (Join-Path $Root "venv")
    } else {
        & python -m venv (Join-Path $Root "venv")
    }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $Python)) {
        throw "Could not create venv. Install 64-bit Python 3 and retry."
    }
    $VenvCreated = $true
}

if ($VenvCreated -or $InstallDeps) {
    & $Python -m pip install -r requirements.txt -r requirements-build.txt
    if ($LASTEXITCODE -ne 0) {
        throw "Installing build dependencies failed."
    }
}

$PyInstallerArgs = @("-m", "PyInstaller", "packaging\waferlevel.spec", "--noconfirm")
if ($Clean) {
    $PyInstallerArgs += "--clean"
}
& $Python @PyInstallerArgs
if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller exit code $LASTEXITCODE"
}

$Dist = Join-Path $Root "dist\WaferLevel"
$Out = Join-Path $Dist "WaferLevel.exe"
if (-not (Test-Path $Out)) {
    Write-Error "Build failed: $Out was not created."
}

if (Test-Path (Join-Path $Root "prober_tcp_settings.json")) {
    Copy-Item (Join-Path $Root "prober_tcp_settings.json") (Join-Path $Dist "prober_tcp_settings.json") -Force
}
Copy-Item (Join-Path $Root "instruments\panels\dsa\Settings_DSA.toml") (Join-Path $Dist "Settings_DSA.toml") -Force

Write-Host ""
Write-Host "Done: $Out"
Write-Host "Copy the entire dist\WaferLevel\ folder together (settings are next to WaferLevel.exe)."
Write-Host "Install NI-VISA / NI-DAQmx / libusb on the target PC."
Write-Host "Options: -InstallDeps (re-run pip install), -Clean (clear PyInstaller cache)."
