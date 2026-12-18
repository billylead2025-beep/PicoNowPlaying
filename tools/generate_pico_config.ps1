# Generate pico\config.py (the file copied to the Pico) from the repo
# root .env - the single secrets/settings source file.
# Usage: powershell -File tools\generate_pico_config.ps1 [-EnvFile .env] [-OutFile pico\config.py]
param(
    [string]$EnvFile = "",
    [string]$OutFile = ""
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $EnvFile) { $EnvFile = Join-Path $root ".env" }
if (-not $OutFile) { $OutFile = Join-Path $root "pico\config.py" }
if (-not (Test-Path -LiteralPath $EnvFile)) {
    throw ".env not found at $EnvFile - copy .env.example to .env and fill it in (or run setup.ps1)."
}

$values = @{}
foreach ($line in Get-Content -LiteralPath $EnvFile) {
    $t = $line.Trim().TrimStart([char]0xFEFF)
    if (-not $t -or $t.StartsWith("#")) { continue }
    $eq = $t.IndexOf("=")
    if ($eq -lt 1) { continue }
    $k = $t.Substring(0, $eq).Trim()
    $v = $t.Substring($eq + 1).Trim().Trim('"').Trim("'")
    $values[$k] = $v
}

function Get-Val([string]$key, [string]$default) {
    if ($values.ContainsKey($key) -and $values[$key] -ne "") { return $values[$key] }
    return $default
}
function PyStr([string]$s) {
    return '"' + ($s -replace '\\', '\\' -replace '"', '\"') + '"'
}

$ssid = Get-Val "WIFI_SSID" ""
$pwd = Get-Val "WIFI_PASSWORD" ""
$hostIp = Get-Val "PC_HOST" "192.168.1.50"
$port = Get-Val "PC_PORT" "8765"
$rotate = Get-Val "ROTATE" "0"
$bright = Get-Val "BRIGHTNESS" "0.9"
$pack = (Get-Val "DISPLAY_PACK" "2.0").Trim()
switch ($pack) {
    "2.8" { $ledPins = "(26, 27, 28)" }
    default { $ledPins = "(6, 7, 8)"; $pack = "2.0" }
}

$content = @"
# GENERATED from repo-root .env by tools/generate_pico_config.ps1 - do not edit/commit.
# Edit .env instead, then re-run the generator (or setup.ps1 / pico/upload.ps1).
WIFI_SSID = $(PyStr $ssid)
WIFI_PASSWORD = $(PyStr $pwd)
PC_HOST = $(PyStr $hostIp)
PC_PORT = $port
ROTATE = $rotate
BRIGHTNESS = $bright
DISPLAY_PACK = $(PyStr $pack)
LED_PINS = $ledPins
"@

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($OutFile, $content, $utf8NoBom)
Write-Host "Generated $OutFile from $EnvFile (SSID='$ssid' PC_HOST=$hostIp PACK=$pack LED_PINS=$ledPins)"
