# PicoNowPlaying PC setup: create .venv and install bridge dependencies.
# Works around broken/missing system Python by trying, in order:
#   py -3.12 / py -3.11 launcher, python on PATH, winget-installed Python.
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

function Find-Python {
    # 1. py launcher with a winsdk-friendly version
    foreach ($v in @("3.12", "3.11", "3.13", "3.10")) {
        try {
            $out = & py "-$v" -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) { return $out.Trim() }
        } catch {}
    }
    # 2. python / python3 on PATH (skip the WindowsApps stub)
    foreach ($c in @("python", "python3")) {
        $cmd = Get-Command $c -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source -notlike "*WindowsApps*") { return $cmd.Source }
    }
    # 3. common install locations
    foreach ($p in @(
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
        "C:\Python312\python.exe", "C:\Python311\python.exe",
        "C:\Python313\python.exe"
    )) { if (Test-Path -LiteralPath $p) { return $p } }
    return $null
}

$py = Find-Python
if (-not $py) {
    Write-Host "No usable Python found - installing Python 3.12 via winget..."
    winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
    $py = Find-Python
    if (-not $py) { throw "Python install did not produce a python.exe. Install Python 3.12 manually from python.org and re-run." }
}

Write-Host "Using Python: $py"
& $py --version
if (-not (Test-Path -LiteralPath ".venv\Scripts\python.exe")) {
    & $py -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "venv creation failed" }
}
$venvPy = ".venv\Scripts\python.exe"
& $venvPy -m pip install --upgrade pip
& $venvPy -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "pip install failed - check network / Python version (winsdk needs 3.10-3.13 on x64)" }

Write-Host ""
Write-Host "Verify SMTC + deps:"
& $venvPy -c "import winsdk.windows.media.control, serial, PIL; print('winsdk/pyserial/Pillow OK')"
Write-Host ""
Write-Host "Done. Start the bridge with:  .\run_bridge.bat"
Write-Host "For Pico bring-up without music:  .\.venv\Scripts\python.exe now_playing_bridge.py --demo"
