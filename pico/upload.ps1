# Upload PicoNowPlaying firmware files to a connected Pico (MicroPython).
# Requires mpremote:  pip install mpremote
# Usage:  powershell -File upload.ps1            (auto-selects the Pico port)
#         powershell -File upload.ps1 -Port COM5
param([string]$Port = "COM4")
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$mpExe = $null
$cmd = Get-Command mpremote -ErrorAction SilentlyContinue
if ($cmd) { $mpExe = $cmd.Source }
else {
    $venvMp = "..\pc\.venv\Scripts\mpremote.exe"
    if (Test-Path -LiteralPath $venvMp) { $mpExe = (Resolve-Path -LiteralPath $venvMp).Path }
}
if (-not $mpExe) {
    throw "mpremote not found. Install it with:  pip install mpremote   (then re-run; or copy main.py + config.py via Thonny instead)"
}

# mpremote >= 1.26 syntax:  mpremote connect port:COM4 <command> ...
$connect = if ($Port) { "port:$Port" } else { "auto" }

Write-Host "Copying main.py / config.py to the Pico ($connect)..."
& $mpExe connect $connect cp main.py :main.py
if ($LASTEXITCODE -ne 0) { throw "mpremote copy of main.py failed (is the Pico plugged in and running MicroPython? Is Thonny holding the port?)" }
& $mpExe connect $connect cp config.py :config.py
if ($LASTEXITCODE -ne 0) { throw "mpremote copy of config.py failed" }

Write-Host "Soft-resetting Pico - it should reboot into PicoNowPlaying."
& $mpExe connect $connect soft-reset
Write-Host "Done. If Thonny is open, close it so the PC bridge can use the serial port."
