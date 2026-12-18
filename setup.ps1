# PicoNowPlaying - one-command setup (Windows 10/11, x64 recommended).
#
#   powershell -File .\setup.ps1
#       Installs PC deps, creates the single .env secrets file,
#       generates pico\config.py, installs the plug-and-play logon
#       task, uploads firmware files to a connected Pico, runs tests.
#
#   powershell -File .\setup.ps1 -SSID "MyWiFi" -Password "secret" -Flash
#       Same, with WiFi credentials given up front and the board
#       flashed with Pimoroni MicroPython first (via BOOTSEL).
#
# Parameters:
#   -SSID/-Password/-PCHost   WiFi + bridge address (else prompted / auto-detected)
#   -DisplayPack 2.0|2.8      Display Pack model (LED pins), default 2.0
#   -Board pico2_w|picow|pico2  Board to flash with -Flash (default pico2_w)
#   -Flash                    Reboot board into BOOTSEL and flash MicroPython
#   -NoAutostart              Don't install the logon scheduled task
#   -NoBoardUpload            Don't copy main.py/config.py to a connected Pico
#   -SkipTests                Don't run the host test suites at the end
#
# Secrets live in exactly ONE file: .\.env (git-ignored). pico\config.py
# is generated from it. Never commit either file.
param(
    [string]$SSID = "",
    [string]$Password = "",
    [string]$PCHost = "",
    [ValidateSet("2.0", "2.8")][string]$DisplayPack = "",
    [ValidateSet("pico2_w", "picow", "pico2")][string]$Board = "pico2_w",
    [switch]$Flash,
    [switch]$NoAutostart,
    [switch]$NoBoardUpload,
    [switch]$SkipTests
)
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$venvPy = Join-Path $root "pc\.venv\Scripts\python.exe"
$taskName = "PicoNowPlaying Bridge"

function Read-EnvFile([string]$path) {
    $values = @{}
    if (-not (Test-Path -LiteralPath $path)) { return $values }
    foreach ($line in Get-Content -LiteralPath $path) {
        $t = $line.Trim().TrimStart([char]0xFEFF)
        if (-not $t -or $t.StartsWith("#")) { continue }
        $eq = $t.IndexOf("=")
        if ($eq -lt 1) { continue }
        $values[$t.Substring(0, $eq).Trim()] = $t.Substring($eq + 1).Trim().Trim('"').Trim("'")
    }
    return $values
}

function Invoke-FlashBoard {
    $fwDir = Join-Path $root "tools\firmware"
    New-Item -ItemType Directory -Force -Path $fwDir | Out-Null

    # --- picotool (Windows prebuilt from pico-sdk-tools) ---
    $ptExe = Join-Path $fwDir "picotool\picotool\picotool.exe"
    if (-not (Test-Path -LiteralPath $ptExe)) {
        Write-Host "[flash] Downloading picotool..."
        $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/raspberrypi/pico-sdk-tools/releases/latest" -Headers @{"User-Agent" = "PicoNowPlaying-Setup" }
        $asset = $rel.assets | Where-Object { $_.name -like "picotool-*-x64-win.zip" } | Select-Object -First 1
        if (-not $asset) { throw "picotool Windows asset not found in latest pico-sdk-tools release." }
        $zip = Join-Path $fwDir $asset.name
        Invoke-WebRequest -UseBasicParsing -Uri $asset.browser_download_url -OutFile $zip
        $ptDir = Join-Path $fwDir "picotool"
        if (Test-Path -LiteralPath $ptDir) { Remove-Item -LiteralPath $ptDir -Recurse -Force }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($zip, $ptDir)
    }

    # --- Pimoroni MicroPython UF2 for the selected board ---
    $uf2 = Get-ChildItem -LiteralPath $fwDir -Filter "$Board-*.uf2" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $uf2) {
        Write-Host "[flash] Downloading Pimoroni MicroPython for $Board..."
        $rel2 = Invoke-RestMethod -Uri "https://api.github.com/repos/pimoroni/pimoroni-pico/releases/latest" -Headers @{"User-Agent" = "PicoNowPlaying-Setup" }
        $asset2 = $rel2.assets | Where-Object { $_.name -like "$Board-*" -and $_.name -like "*-pimoroni-micropython.uf2" } | Select-Object -First 1
        if (-not $asset2) { throw "Pimoroni UF2 asset for board '$Board' not found. Check -Board value." }
        $uf2Path = Join-Path $fwDir $asset2.name
        Invoke-WebRequest -UseBasicParsing -Uri $asset2.browser_download_url -OutFile $uf2Path
        $uf2 = Get-Item -LiteralPath $uf2Path
    }
    Write-Host "[flash] Firmware: $($uf2.Name)"

    Write-Host "[flash] Rebooting board into BOOTSEL via USB reset interface..."
    & $ptExe reboot -f -u 2>&1 | ForEach-Object { Write-Host "  picotool: $_" }

    $drive = $null
    for ($i = 0; $i -lt 40 -and -not $drive; $i++) {
        Start-Sleep -Milliseconds 750
        $d = Get-CimInstance Win32_LogicalDisk | Where-Object { $_.VolumeName -in @("RP2350", "RPI-RP2") } | Select-Object -First 1
        if ($d) { $drive = $d.DeviceID }
    }
    if (-not $drive) {
        throw "BOOTSEL drive did not appear. Hold BOOTSEL while plugging the USB cable in, then re-run: setup.ps1 -Flash"
    }
    Write-Host "[flash] BOOTSEL drive $drive - copying $($uf2.Name)..."
    Copy-Item -LiteralPath $uf2.FullName -Destination "$drive\"
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 750
        $gone = -not (Get-CimInstance Win32_LogicalDisk | Where-Object { $_.DeviceID -eq $drive })
        if ($gone) { break }
    }
    Write-Host "[flash] Board rebooted into MicroPython."
}

Write-Host "=== PicoNowPlaying setup ==="
Write-Host "OS: $([Environment]::OSVersion.VersionString)  Arch: $env:PROCESSOR_ARCHITECTURE"
if ($env:PROCESSOR_ARCHITECTURE -notmatch "AMD64|ARM64") {
    Write-Host "WARNING: non-x64/ARM64 architecture detected - winsdk wheels may be unavailable."
}

# ----------------------------------------------------------------------
Write-Host "`n[1/5] PC dependencies (Python venv + packages)..."
& (Join-Path $root "pc\setup.ps1")

# ----------------------------------------------------------------------
Write-Host "`n[2/5] Secrets (.env - the single secrets file)..."
$envPath = Join-Path $root ".env"
$envVals = Read-EnvFile $envPath
if (-not $SSID) { $SSID = $envVals["WIFI_SSID"] }
if (-not $Password) { $Password = $envVals["WIFI_PASSWORD"] }
if (-not $PCHost) { $PCHost = $envVals["PC_HOST"] }
if (-not $DisplayPack) { $DisplayPack = $envVals["DISPLAY_PACK"]; if (-not $DisplayPack) { $DisplayPack = "2.0" } }
$interactive = -not [Console]::IsInputRedirected

if (-not $SSID -and $interactive) {
    $SSID = Read-Host "WiFi SSID for the Pico (blank = USB-serial-only mode)"
}
if ($SSID -and -not $Password -and $interactive) {
    $secure = Read-Host "WiFi password for '$SSID'" -AsSecureString
    $Password = [System.Net.NetworkCredential]::new("", $secure).Password
}
if (-not $PCHost) {
    $cfg = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.IPv4Address } | Select-Object -First 1
    if ($cfg) { $PCHost = $cfg.IPv4Address.IPAddress }
}
if (-not $PCHost -and $interactive) {
    $PCHost = Read-Host "LAN IP of this PC (bridge address for the Pico)"
}
if (-not $PCHost) { $PCHost = "192.168.1.50" }
if ($DisplayPack -notin @("2.0", "2.8")) { $DisplayPack = "2.0" }

$port = $envVals["PC_PORT"]; if (-not $port) { $port = "8765" }
$rotate = $envVals["ROTATE"]; if (-not $rotate) { $rotate = "0" }
$bright = $envVals["BRIGHTNESS"]; if (-not $bright) { $bright = "0.9" }

$envLines = @(
    "WIFI_SSID=$SSID",
    "WIFI_PASSWORD=$Password",
    "PC_HOST=$PCHost",
    "PC_PORT=$port",
    "DISPLAY_PACK=$DisplayPack",
    "ROTATE=$rotate",
    "BRIGHTNESS=$bright"
)
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllLines($envPath, $envLines, $utf8NoBom)
Write-Host "Wrote $envPath (SSID='$SSID' PC_HOST=$PCHost PACK=$DisplayPack) - git-ignored, do not commit."

Write-Host "`n[3/5] Generating pico\config.py from .env..."
& (Join-Path $root "tools\generate_pico_config.ps1")

# ----------------------------------------------------------------------
Write-Host "`n[4/5] Autostart + board..."
$taskWasRunning = $false
try { $taskWasRunning = ((Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue).State -eq "Running") } catch {}

try {
    if (-not $NoAutostart) {
        & (Join-Path $root "tools\autostart.ps1") -Install
    }

    # Stop the bridge so the serial port is free for flashing/upload.
    try { Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue } catch {}
    Start-Sleep -Seconds 1

    if ($Flash) {
        Write-Host "`n[flash] Flashing $Board with Pimoroni MicroPython..."
        Invoke-FlashBoard
    }

    if (-not $NoBoardUpload) {
        $detected = ""
        if ((Test-Path -LiteralPath $venvPy)) {
            $env:PICONOW_PC = Join-Path $root "pc"
            $detected = (& $venvPy -c "import os,sys; sys.path.insert(0,os.environ['PICONOW_PC']); import now_playing_bridge as b; print(b.find_pico_port(quiet=True) or '')" 2>$null | Select-Object -Last 1)
            if ($detected) { $detected = $detected.Trim() }
        }
        if ($detected) {
            Write-Host "[board] Pico detected on $detected - uploading main.py + config.py..."
            & (Join-Path $root "pico\upload.ps1") -Port $detected
        } else {
            Write-Host "[board] No Pico found on USB - skipping upload (plug it in later and run pico\upload.ps1)."
        }
    }
} catch {
    Write-Host "WARNING: board step failed: $($_.Exception.Message)"
} finally {
    if (-not $NoAutostart) {
        try { Start-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue } catch {}
    }
}

# ----------------------------------------------------------------------
if (-not $SkipTests) {
    Write-Host "`n[5/5] Tests (host suites; failures are warnings only)..."
    foreach ($t in @("pc\test_bridge.py", "tools\test_pico_sim.py")) {
        Write-Host "--- $t"
        & $venvPy (Join-Path $root $t)
        if ($LASTEXITCODE -ne 0) { Write-Host "WARNING: $t reported failures (see above)." }
    }
} else {
    Write-Host "`n[5/5] Tests skipped (-SkipTests)."
}

Write-Host "`n=== Setup complete ==="
Write-Host "Plug the Pico into any USB socket (or power it near your WiFi)."
Write-Host "Open YouTube Music in Edge and press play - the display follows automatically."
Write-Host "Bridge log: $(Join-Path $root 'pc\bridge.log')   Task: $taskName (autostart $((-not $NoAutostart)))"
