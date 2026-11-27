# Install SMIB auto-start on a Windows PC that runs SMIB inside WSL (Ubuntu-22.04).
# Run in an ADMINISTRATOR PowerShell window:
#   powershell -ExecutionPolicy Bypass -File install-autostart.ps1
#
# Creates two scheduled tasks for the current Windows user:
#   "SMIB service"      at log-on: runs smib-service.sh in WSL (nodes + pool + payouts) and keeps WSL awake.
#   "SMIB port forward" at log-on, with admin rights: points Windows port 7350 (stratum) at WSL's current IP
#                       (WSL's IP can change after a reboot) and makes sure the LAN-only firewall rule exists.
# Remove both with uninstall-autostart.ps1.

param(
    [string]$Distro = "Ubuntu-22.04",
    [string]$LinuxUser = "YOUR_LINUX_USER",
    [string]$ServiceScript = "/home/YOUR_LINUX_USER/nexa/contrib/smib-bridge/smib-service.sh",
    [int]$StratumPort = 7350
)
$ErrorActionPreference = "Stop"

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { throw "Run this in an Administrator PowerShell window." }

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$portScript = Join-Path $dir "update-portproxy.ps1"
if (-not (Test-Path $portScript)) { throw "update-portproxy.ps1 not found next to this script." }

# Sanity checks: the distro exists and the service script is there.
$distros = (wsl.exe -l -q) -replace "`0", "" | Where-Object { $_.Trim() -ne "" } | ForEach-Object { $_.Trim() }
if ($distros -notcontains $Distro) { throw "WSL distro '$Distro' not found. Installed: $($distros -join ', ')" }
wsl.exe -d $Distro -u $LinuxUser -- test -x $ServiceScript
if ($LASTEXITCODE -ne 0) { throw "$ServiceScript not found or not executable in $Distro." }

$user = "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user

# 1) The service. Started hidden through PowerShell; wsl.exe keeps running as long as the service does,
#    which also keeps the WSL distro from shutting down when no terminal is open.
$svcCmd = "wsl.exe -d $Distro -u $LinuxUser -- $ServiceScript run"
$svcAction = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -Command `"$svcCmd`""
$svcPrincipal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName "SMIB service" -Description "SMIB node, stratum pool and payouts (WSL $Distro)" `
    -Action $svcAction -Trigger $trigger -Settings $settings -Principal $svcPrincipal -Force | Out-Null

# 2) The port forward (needs admin). Runs 30 s after log-on so WSL is up.
$pfTrigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$pfTrigger.Delay = "PT30S"
$pfAction = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$portScript`" -Distro $Distro -Port $StratumPort"
$pfPrincipal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
Register-ScheduledTask -TaskName "SMIB port forward" -Description "Forward port $StratumPort to WSL $Distro" `
    -Action $pfAction -Trigger $pfTrigger -Settings $settings -Principal $pfPrincipal -Force | Out-Null

Write-Host "Installed scheduled tasks 'SMIB service' and 'SMIB port forward' for $user."
Write-Host "They start at your next log-on. To start them now:"
Write-Host "  Start-ScheduledTask 'SMIB port forward'; Start-ScheduledTask 'SMIB service'"
Write-Host "Check: wsl -d $Distro -- $ServiceScript status"
