# Upload PicoNowPlaying firmware files to a connected Pico (MicroPython).
# Requires mpremote:  pip install mpremote
# Usage:  powershell -File upload.ps1            (auto-selects the Pico port)
#         powershell -File upload.ps1 -Port COM5
param([string]$Port = "")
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

# Regenerate pico\config.py from the single .env secrets file first
# (so the board always gets exactly what's in .env).
$envFile = Join-Path $PSScriptRoot "..\.env"
$generator = Join-Path $PSScriptRoot "..\tools\generate_pico_config.ps1"
if ((Test-Path -LiteralPath $envFile) -and (Test-Path -LiteralPath $generator)) {
    & $generator
    if ($LASTEXITCODE -ne 0) { throw "config generation from .env failed" }
}

# mpremote >= 1.26 syntax:  mpremote connect port:COM4 <command> ... (or "auto")
$connect = if ($Port) { "port:$Port" } else { "auto" }

Write-Host "Copying main.py / config.py to the Pico ($connect)..."
& $mpExe connect $connect cp main.py :main.py
if ($LASTEXITCODE -ne 0) { throw "mpremote copy of main.py failed (is the Pico plugged in and running MicroPython? Is Thonny holding the port?)" }
& $mpExe connect $connect cp config.py :config.py
if ($LASTEXITCODE -ne 0) { throw "mpremote copy of config.py failed" }

Write-Host "Hard-resetting Pico - it should reboot into PicoNowPlaying."
# NOTE: 'soft-reset' can leave the board sitting at the REPL prompt on
# some mpremote versions (the bridge's JSON then gets interpreted as
# Python). 'reset' reliably reboots into main.py.
& $mpExe connect $connect reset
Write-Host "Done. If Thonny is open, close it so the PC bridge can use the serial port."
