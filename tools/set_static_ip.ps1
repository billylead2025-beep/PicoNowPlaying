# Make this PC's active IPv4 address MANUAL (static), keeping the same
# IP / prefix / gateway / DNS it currently has via DHCP.
# Self-elevates (UAC prompt). Result is written to static_ip_result.txt
# next to this script. Rollback: see the commands printed at the end.
$ErrorActionPreference = "Stop"
$resultFile = Join-Path $PSScriptRoot "static_ip_result.txt"

function Write-Result([string]$text) {
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $text"
    Write-Host $line
    Add-Content -LiteralPath $resultFile -Value $line -Encoding UTF8
}

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Result "Not elevated - relaunching as administrator (approve the UAC prompt)..."
    $p = Start-Process -FilePath "powershell.exe" -Verb RunAs -Wait -PassThru `
        -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    Write-Result "Elevated run finished with exit code $($p.ExitCode)."
    exit $p.ExitCode
}

try {
    # Find the interface that owns the default route and freeze its
    # current DHCP address as static (same IP/prefix/gateway/DNS).
    $configs = @(Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.IPv4Address })
    $target = $configs | Select-Object -First 1
    if (-not $target) { throw "No IPv4 interface with a default gateway found." }

    $idx = $target.InterfaceIndex
    $alias = $target.InterfaceAlias
    $ip = $target.IPv4Address.IPAddress
    $prefix = $target.IPv4Address.PrefixLength
    $gw = $target.IPv4DefaultGateway.NextHop
    $dns = @($target.DNSServer.ServerAddresses | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' })
    if (-not $dns) { $dns = @("1.1.1.1", "1.0.0.1") }

    Write-Result "Target: $alias (idx $idx) $ip/$prefix gw $gw dns $($dns -join ',')"

    Set-NetIPInterface -InterfaceIndex $idx -Dhcp Disabled
    Write-Result "DHCP disabled on $alias."

    # NOTE: disabling DHCP usually drops the leased address itself, so
    # removal must tolerate "no address present" (learned the hard way).
    $existing = @(Get-NetIPAddress -InterfaceIndex $idx -AddressFamily IPv4 -ErrorAction SilentlyContinue)
    foreach ($old in $existing) {
        if ($old.IPAddress -ne "127.0.0.1") {
            Remove-NetIPAddress -InterfaceIndex $idx -IPAddress $old.IPAddress -Confirm:$false -ErrorAction SilentlyContinue
        }
    }
    try {
        New-NetIPAddress -InterfaceIndex $idx -IPAddress $ip -PrefixLength $prefix -DefaultGateway $gw | Out-Null
    } catch {
        Write-Result "New-NetIPAddress failed ($($_.Exception.Message)) - falling back to Set-NetIPAddress."
        Set-NetIPAddress -InterfaceIndex $idx -IPAddress $ip -PrefixLength $prefix -DefaultGateway $gw | Out-Null
    }
    Set-DnsClientServerAddress -InterfaceIndex $idx -ServerAddresses $dns
    Write-Result "Static IPv4 set: $ip/$prefix via $gw, DNS $($dns -join ',')."

    Start-Sleep -Seconds 2
    $addr = Get-NetIPAddress -InterfaceIndex $idx -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -eq $ip } | Select-Object -First 1
    if (-not $addr) {
        Write-Result "VERIFY FAILED: $ip not present after static set - rolling back to DHCP."
        Set-NetIPInterface -InterfaceIndex $idx -Dhcp Enabled
        Start-Process -FilePath "ipconfig.exe" -ArgumentList "/renew" -Wait
        throw "Static address did not take; rolled back to DHCP."
    }
    $ping = Test-Connection -ComputerName $gw -Count 2 -Quiet
    Write-Result "Gateway ping: $ping"
    $dhcp = (Get-NetIPInterface -InterfaceIndex $idx -AddressFamily IPv4).Dhcp
    Write-Result "Verify: Address=$($addr.IPAddress) Prefix=$($addr.PrefixLength) Dhcp=$dhcp"
    Write-Result "DONE static IP $ip on $alias. Pico PC_HOST should be $ip."
    Write-Result "Rollback to DHCP: Set-NetIPInterface -InterfaceIndex $idx -Dhcp Enabled; Remove-NetIPAddress -IPAddress $ip -Confirm:`$false"
} catch {
    Write-Result "FAILED: $($_.Exception.Message)"
    throw
}
