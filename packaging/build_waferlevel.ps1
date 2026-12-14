# Build WaferLevel.exe from a fresh Windows checkout.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Python = Join-Path $Root "venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -m venv (Join-Path $Root "venv")
    } else {
        & python -m venv (Join-Path $Root "venv")
    }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $Python)) {
        throw "Could not create venv. Install 64-bit Python 3 and retry."
    }
}

& $Python -m pip install -r requirements.txt -r requirements-build.txt
if ($LASTEXITCODE -ne 0) {
    throw "Installing build dependencies failed."
}
& $Python -m PyInstaller packaging\waferlevel.spec --noconfirm --clean
if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller exit code $LASTEXITCODE"
}

$Dist = Join-Path $Root "dist"
$Out = Join-Path $Dist "WaferLevel.exe"
if (-not (Test-Path $Out)) {
    Write-Error "Build failed: WaferLevel.exe was not created."
}

if (Test-Path (Join-Path $Root "prober_tcp_settings.json")) {
    Copy-Item (Join-Path $Root "prober_tcp_settings.json") (Join-Path $Dist "prober_tcp_settings.json") -Force
}
Copy-Item (Join-Path $Root "instruments\panels\dsa\Settings_DSA.toml") (Join-Path $Dist "Settings_DSA.toml") -Force

Write-Host ""
Write-Host "Done: $Out"
Write-Host "Copy dist\WaferLevel.exe together with:"
Write-Host "  dist\prober_tcp_settings.json"
Write-Host "  dist\Settings_DSA.toml"
Write-Host "First launch may be slow (one-file extract). Install NI-VISA / NI-DAQmx / libusb on the target PC."
