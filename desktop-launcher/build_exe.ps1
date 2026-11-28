<#
.SYNOPSIS
    Builds standalone RemotePlus.exe (Windows System Tray Launcher + Docker Hardware Bridge)
    and places it in the project root next to docker-compose.yml.
#>

$ErrorActionPreference = "Stop"

$LauncherDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $LauncherDir
$VenvPython  = Join-Path $ProjectRoot "tv-box-host\.venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "Creating Python build venv..." -ForegroundColor Cyan
    python -m venv (Join-Path $ProjectRoot "tv-box-host\.venv")
}

Write-Host "Installing launcher & PyInstaller build dependencies..." -ForegroundColor Cyan
& $VenvPython -m pip install -r (Join-Path $LauncherDir "requirements-launcher.txt")

Write-Host "Generating RemotePlus.ico..." -ForegroundColor Cyan
& $VenvPython (Join-Path $LauncherDir "make_icon.py")

Write-Host "Compiling RemotePlus.exe with PyInstaller..." -ForegroundColor Cyan
$OrigPath = $env:PATH
$env:PATH = "C:\Windows\System32;C:\Windows;$((Split-Path -Parent $VenvPython));$(Split-Path -Parent (Get-Command python).Source)"
Push-Location $LauncherDir
try {
    & $VenvPython -m PyInstaller `
        --noconfirm `
        --clean `
        --onefile `
        --windowed `
        --name "RemotePlus" `
        --icon (Join-Path $LauncherDir "remoteplus.ico") `
        --paths (Join-Path $ProjectRoot "tv-box-host") `
        --paths $LauncherDir `
        --hidden-import "pynput.keyboard._win32" `
        --hidden-import "pynput.mouse._win32" `
        --hidden-import "pystray._win32" `
        --hidden-import "zeroconf._utils.ipaddress" `
        --hidden-import "zeroconf._handlers.answers" `
        --collect-data "_sounddevice_data" `
        (Join-Path $LauncherDir "remoteplus_launcher.py")
} finally {
    Pop-Location
    $env:PATH = $OrigPath
}

$BuiltExe = Join-Path $LauncherDir "dist\RemotePlus.exe"
$RootExe  = Join-Path $ProjectRoot "RemotePlus.exe"
Copy-Item -Force $BuiltExe $RootExe

Write-Host ""
Write-Host "SUCCESS! Built executable:" -ForegroundColor Green
Write-Host "  $RootExe" -ForegroundColor White
Write-Host ""
Write-Host "Double-click RemotePlus.exe to start the Docker server, Wi-Fi bridge, and Setup Wizard + QR Code!" -ForegroundColor Cyan
