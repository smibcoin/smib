# Remove the SMIB auto-start tasks (run in an Administrator PowerShell window).
#   powershell -ExecutionPolicy Bypass -File uninstall-autostart.ps1 [-RemovePortForward]
# Stops nothing that is running right now; stop the service with: wsl -d Ubuntu-22.04 -- <smib-service.sh> stop
param([switch]$RemovePortForward, [int]$Port = 7350)
foreach ($t in "SMIB service", "SMIB port forward") {
    if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $t -Confirm:$false
        Write-Host "removed task '$t'"
    }
}
if ($RemovePortForward) {
    netsh interface portproxy delete v4tov4 listenaddress=0.0.0.0 listenport=$Port 2>$null | Out-Null
    Remove-NetFirewallRule -DisplayName "SMIB stratum bridge $Port" -ErrorAction SilentlyContinue
    Write-Host "removed the port $Port forward and its firewall rule"
}
