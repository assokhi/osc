# Started by `osc uninstall` (a running Python can't delete its own folder). Lives in the install folder.
$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$tdl = Join-Path $Root 'tools\tdl.exe'
Write-Host 'Uninstalling osc...'
Start-Sleep -Seconds 2  # let `osc uninstall` exit first

if (Get-Process pythonw, python -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$Root\*" }) {
    Write-Host 'osc is still open. Close the osc window, then run: osc uninstall'
    Read-Host 'Press Enter to close'
    exit 1
}

# The firewall rule for osc's tdl needs admin to remove: one Windows prompt.
if (Get-NetFirewallApplicationFilter -Program $tdl -ErrorAction SilentlyContinue | Get-NetFirewallRule) {
    $q = $tdl -replace "'", "''"
    try {
        Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '-NoProfile', '-Command',
            "Get-NetFirewallApplicationFilter -Program '$q' | Get-NetFirewallRule | Remove-NetFirewallRule"
    } catch {
        Write-Host "  Windows didn't allow removing the firewall rule 'osc: block tdl inbound'. It's harmless to keep."
    }
}

if (Test-Path $tdl) { & $tdl extension remove osc *> $null }  # up to 0.11.2 osc kept a helper in tdl's folder
Remove-Item (Join-Path ([Environment]::GetFolderPath('Programs')) 'osc.lnk') -ErrorAction SilentlyContinue
$p = "$([Environment]::GetEnvironmentVariable('Path', 'User'))"
[Environment]::SetEnvironmentVariable('Path', (($p -split ';') | Where-Object { $_ -and $_ -ne $Root }) -join ';', 'User')
Remove-Item -Recurse -Force "$env:LOCALAPPDATA\osc" -ErrorAction SilentlyContinue  # window profile and lock only

Write-Host ''
Write-Host 'Your files on Telegram and on this PC are NOT touched either way.'
if (Test-Path "$env:APPDATA\osc\key.dpapi") {
    Write-Host "  $env:APPDATA\osc also holds your encryption key. Without it, encrypted documents open only with your recovery code."
}
if ((Read-Host "Also delete osc's settings and history ($env:APPDATA\osc)? [y/N]") -eq 'y') {
    Remove-Item -Recurse -Force "$env:APPDATA\osc" -ErrorAction SilentlyContinue
}
if ((Read-Host "Also sign osc out of Telegram on this PC (deletes $env:USERPROFILE\.tdl)? [y/N]") -eq 'y') {
    Remove-Item -Recurse -Force "$env:USERPROFILE\.tdl" -ErrorAction SilentlyContinue
    Write-Host '  To end the session everywhere: Telegram > Settings > Devices > terminate it.'
}

Set-Location $env:TEMP
Remove-Item -Recurse -Force $Root  # PowerShell already read this whole script, so deleting it is fine
Write-Host 'osc is uninstalled.'
Read-Host 'Press Enter to close'
