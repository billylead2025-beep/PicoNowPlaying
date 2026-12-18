# PicoNowPlaying plug-and-play autostart (scheduled task at logon).
# Installs a per-user scheduled task that starts the hidden bridge
# launcher (pc\run_hidden.ps1) when you log in. The bridge then waits
# for the Pico on USB and connects automatically whenever you plug it
# in - no scripts to run by hand. Also works over WiFi (HTTP enabled).
#
# Usage:  powershell -File autostart.ps1 -Install
#         powershell -File autostart.ps1 -Uninstall
param([switch]$Install, [switch]$Uninstall)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$taskName = "PicoNowPlaying Bridge"
$venvPy = Join-Path $root "pc\.venv\Scripts\python.exe"

# Legacy Startup-folder shortcut from earlier versions.
$legacyLink = Join-Path ([Environment]::GetFolderPath("Startup")) "PicoNowPlaying Bridge.lnk"

if ($Uninstall) {
    $t = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($t) { Unregister-ScheduledTask -TaskName $taskName -Confirm:$false; Write-Host "Scheduled task removed." }
    else { Write-Host "No scheduled task found." }
    if (Test-Path -LiteralPath $legacyLink) { Remove-Item -LiteralPath $legacyLink; Write-Host "Removed legacy startup shortcut." }
    Write-Host "Note: a currently-running bridge (if any) keeps running until stopped manually."
    return
}
if (-not $Install) {
    Write-Host "Usage: powershell -File autostart.ps1 -Install | -Uninstall"
    return
}
if (-not (Test-Path -LiteralPath $venvPy)) { throw "venv missing - run pc\setup.ps1 first." }

if (Test-Path -LiteralPath $legacyLink) { Remove-Item -LiteralPath $legacyLink }

# pythonw.exe = no console window; the bridge logs to pc\bridge.log
# itself via --log-file. Running pythonw directly as the task action
# means Stop-ScheduledTask cleanly stops the bridge (no orphans).
$pythonw = Join-Path $root "pc\.venv\Scripts\pythonw.exe"
$bridgePy = Join-Path $root "pc\now_playing_bridge.py"
$bridgeLog = Join-Path $root "pc\bridge.log"
if (-not (Test-Path -LiteralPath $pythonw)) { throw "pythonw missing - run pc\setup.ps1 first." }
$action = New-ScheduledTaskAction -Execute $pythonw `
    -Argument "`"$bridgePy`" --serial auto --log-file `"$bridgeLog`"" `
    -WorkingDirectory (Join-Path $root "pc")
$trigger = New-ScheduledTaskTrigger -AtLogon -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Days 3650)
try { $settings.Hidden = $true } catch {}

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Settings $settings -Description "PicoNowPlaying PC bridge (SMTC -> Pico over USB/WiFi, auto-start at logon)" `
    -Force | Out-Null

Write-Host "Installed scheduled task '$taskName' (starts at logon, hidden)."
Write-Host "Starting it now..."
Start-ScheduledTask -TaskName $taskName
Start-Sleep -Seconds 3
$t = Get-ScheduledTask -TaskName $taskName
Write-Host "Task state: $($t.State)"
Write-Host "Bridge log: $(Join-Path $root 'pc\bridge.log')"
Write-Host "Plug the Pico into any USB socket any time - the bridge finds it automatically."
Write-Host "First-run note: if Windows Firewall prompts about python.exe, click Allow (needed for WiFi mode; USB serial works regardless)."
