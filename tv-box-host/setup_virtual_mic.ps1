<#
.SYNOPSIS
    Installs VB-Audio Virtual Cable (free Microsoft-signed Windows kernel virtual mic driver)
    so RemotePlus can act as a standalone wireless microphone unit on Windows 11 with zero
    background mixer app required (just like Iriun Webcam's audio driver).

.NOTES
    Run PowerShell as Administrator:
        .\setup_virtual_mic.ps1
#>

$ErrorActionPreference = "Stop"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  RemotePlus Wireless Microphone Driver Setup (Windows 11)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Installing signed VB-Audio Virtual Cable via winget..."
Write-Host "After installation + a quick reboot:"
Write-Host "  1. RemotePlus will auto-detect 'CABLE Input (VB-Audio Virtual Cable)'."
Write-Host "  2. Select 'CABLE Output (VB-Audio Virtual Cable)' as your Microphone"
Write-Host "     in Windows Sound Settings, Discord, Zoom, or OBS."
Write-Host "     (Tip: You can rename 'CABLE Output' to 'RemotePlus Wireless Mic' in"
Write-Host "      Settings -> System -> Sound -> CABLE Output!)"
Write-Host ""

if (Get-Command winget -ErrorAction SilentlyContinue) {
    winget install --id VB-Audio.Cable --accept-package-agreements --accept-source-agreements
    Write-Host ""
    Write-Host "Done! Restart Windows once so the new Virtual Microphone appears in Device Manager." -ForegroundColor Green
} else {
    Write-Host "winget was not found. Download VB-Audio Virtual Cable from:" -ForegroundColor Yellow
    Write-Host "  https://vb-audio.com/Cable/" -ForegroundColor White
    Start-Process "https://vb-audio.com/Cable/"
}
