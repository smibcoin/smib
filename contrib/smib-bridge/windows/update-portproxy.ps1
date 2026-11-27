# Point Windows port $Port at the WSL distro's current IP (it can change after a reboot) and make sure the
# LAN-only firewall rule exists. Needs admin. Run by the "SMIB port forward" task; safe to run by hand.
param([string]$Distro = "Ubuntu-22.04", [int]$Port = 7350)
$ErrorActionPreference = "Stop"

$ip = $null
for ($i = 0; $i -lt 30 -and -not $ip; $i++) {
    $out = (wsl.exe -d $Distro -- hostname -I) 2>$null
    if ($out) { $ip = ($out -split "\s+" | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' } | Select-Object -First 1) }
    if (-not $ip) { Start-Sleep -Seconds 2 }
}
if (-not $ip) { throw "Could not get the IP address of WSL distro $Distro." }

netsh interface portproxy delete v4tov4 listenaddress=0.0.0.0 listenport=$Port 2>$null | Out-Null
netsh interface portproxy add v4tov4 listenaddress=0.0.0.0 listenport=$Port connectaddress=$ip connectport=$Port | Out-Null

$rule = "SMIB stratum bridge $Port"
# Private networks only (home): on "Public" networks (hotel/cafe Wi-Fi) LocalSubnet means strangers on that Wi-Fi.
$existing = Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue
if (-not $existing) {
    New-NetFirewallRule -DisplayName $rule -Direction Inbound -Protocol TCP -LocalPort $Port `
        -RemoteAddress LocalSubnet -Profile Private -Action Allow | Out-Null
} elseif ($existing.Profile -ne 'Private') {
    Set-NetFirewallRule -DisplayName $rule -Profile Private   # older installs allowed every network type
}
Write-Host "Port $Port -> $ip`:$Port (firewall rule '$rule': LAN only, Private networks only)"
