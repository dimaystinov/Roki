[CmdletBinding(DefaultParameterSetName='Check')]
param(
    [Parameter(ParameterSetName='Allow', Mandatory)][switch]$Allow,
    [Parameter(ParameterSetName='Undo', Mandatory)][switch]$Undo,
    [Parameter(ParameterSetName='Allow')][string]$ServerIP
)
$ErrorActionPreference = 'Stop'
$ruleName = 'Roki-FPV-Video-From-Server'
if ($Allow -or $Undo) {
    $who = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not $who.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Right-click the CMD file and choose Run as administrator.'
    }
    $existing = Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue
    if ($Undo) {
        if ($existing) { Remove-NetFirewallRule -Name $ruleName }
        Write-Host 'FPV video rule removed or already absent.'
        return
    }
}
$processes = @(Get-Process -Name 'FPV Roki' -ErrorAction SilentlyContinue)
$paths = @($processes | Select-Object -ExpandProperty Path | Where-Object { $_ } | Sort-Object -Unique)
if ($paths.Count -ne 1) { throw 'Start one copy of FPV Roki and leave it open.' }
$exePath = $paths[0]
Write-Host "FPV: $exePath"
if ($Allow) {
    if (-not $ServerIP) { $ServerIP = Read-Host 'Enter the private IPv4 of the match server shown in FPV' }
    $ip = $null
    if (-not [ipaddress]::TryParse($ServerIP, [ref]$ip) -or $ip.ToString() -ne $ServerIP -or
        $ServerIP -notmatch '^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)') {
        throw 'Expected a single private IPv4 address. No rule changed.'
    }
} else {
    $logs = @(Get-ChildItem -Path "$env:APPDATA\ROKI\*\video.log","$env:LOCALAPPDATA\ROKI\*\video.log" -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending)
    if ($logs.Count) {
        Write-Host "Latest video log: $($logs[0].FullName)"
        Get-Content -LiteralPath $logs[0].FullName -Encoding UTF8 -Tail 8
    } else { Write-Host 'Check the FPV log in the app.' }
    Write-Host 'FPV UDP sockets:'
    $processes | ForEach-Object {
        Get-NetUDPEndpoint -OwningProcess $_.Id -ErrorAction SilentlyContinue |
            Select-Object LocalAddress,LocalPort,OwningProcess
    } | Format-Table
}
$blocks = @(Get-NetFirewallRule -PolicyStore ActiveStore -Direction Inbound -Enabled True -Action Block |
    Get-NetFirewallApplicationFilter | Where-Object { $_.Program -eq $exePath } |
    Get-NetFirewallRule | Where-Object {
        ($_ | Get-NetFirewallPortFilter).Protocol -in 'UDP','Any',17
    })
if ($blocks.Count) {
    $blocks | Select-Object DisplayName,Profile,Name | Format-Table
    Write-Warning 'Check the active network profile. A matching explicit block takes priority over an allow rule.'
}
if ($Allow) {
    $settings = @{
        Name = $ruleName
        Direction = 'Inbound'
        Protocol = 'UDP'
        Action = 'Allow'
        RemoteAddress = $ServerIP
        Program = $exePath
        Enabled = 'True'
        Profile = 'Any'
    }
    if ($existing) {
        Set-NetFirewallRule @settings
    } else {
        New-NetFirewallRule @settings -DisplayName 'FPV Roki video from match server' | Out-Null
    }
    Write-Host "Allowed UDP from $ServerIP for FPV. Reopen the video stream."
}
