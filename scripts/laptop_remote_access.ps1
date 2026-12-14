<#
Remote help from Juan's Claude session on cortex for a TEST laptop (Windows PowerShell 5.1).
Never on a laptop that holds patient data.

Route: cortex -> satellite (its own tunnel, satellite/remote_access.sh) -> direct cable -> this laptop.
The laptop needs no internet. Claude's key is on this laptop; the satellite only passes the connection on.

  laptop_remote_access.ps1 up       allow it (PowerShell opened as administrator)
  laptop_remote_access.ps1 down     undo every change "up" made (as administrator)
  laptop_remote_access.ps1 status   show what is on

Run from the repo folder:
  powershell -ExecutionPolicy Bypass -File scripts\laptop_remote_access.ps1 up

What "up" changes on this laptop (all undone by "down"; the previous state is kept in
C:\ProgramData\ssh\remote-access-state.json and a backup of sshd_config):
  1. Windows OpenSSH Server installed if missing (a Windows optional feature; it stays installed).
     If the laptop has no internet, Windows may not be able to download it: then install it once while the
     laptop is on a network with internet (Settings > Apps > Optional features > OpenSSH Server).
  2. C:\ProgramData\ssh\sshd_config: first lines "ListenAddress <cable address>" and
     "PasswordAuthentication no": the SSH server answers only on the direct cable, and only with a key.
  3. Windows Firewall: the default rule "OpenSSH-Server-In-TCP" (any address) switched off, and a rule
     "Claude remote access (satellite only)" allowing TCP 22 only from the satellite's cable address.
  4. cortex's public key added (line ending in "cortex-juan-claude-laptop") to administrators_authorized_keys
     (this account is an administrator) or to this user's .ssh\authorized_keys.
  5. Default SSH shell = Windows PowerShell; SSH server started (start type Manual: after a reboot it stays
     off until "up" is run again).
Programs started over SSH run in a hidden session: they cannot click buttons in windows on the desktop.
#>

param(
    [Parameter(Position = 0)]
    [ValidateSet("up", "down", "status")]
    [string]$Action = "status",
    [string]$CableAddress = "192.168.50.20",
    [string]$SatelliteAddress = "192.168.50.10"
)

$ErrorActionPreference = "Stop"

$KeyId = "AAAAC3NzaC1lZDI1NTE5AAAAIGfJTibSAD6bBr+Xv7QRybbjII2YjmJZs69q5jLDAePt"
$KeyLine = "ssh-ed25519 $KeyId cortex-juan-claude-laptop"
$SshDir = "C:\ProgramData\ssh"
$Config = Join-Path $SshDir "sshd_config"
$Backup = Join-Path $SshDir "sshd_config.before-remote-access"
$StateFile = Join-Path $SshDir "remote-access-state.json"
$AdminKeys = Join-Path $SshDir "administrators_authorized_keys"
$UserKeys = Join-Path $env:USERPROFILE ".ssh\authorized_keys"
$Marker = "# added by laptop_remote_access.ps1"
$DefaultRule = "OpenSSH-Server-In-TCP"
$OurRule = "Claude-remote-access-satellite-only"
$ShellKey = "HKLM:\SOFTWARE\OpenSSH"
$PsExe = "C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

function Test-Admin {
    $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Test-UserIsAdmin {
    # Is this account in the Administrators group? That decides which key file sshd reads.
    foreach ($g in [Security.Principal.WindowsIdentity]::GetCurrent().Groups) {
        if ($g.Value -eq "S-1-5-32-544") { return $true }
    }
    return $false
}

function Write-Plain([string]$path, [string[]]$lines) {
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllLines($path, $lines, $enc)
}

function Remove-OurConfigLines {
    if (Test-Path $Config) {
        $kept = @(Get-Content $Config | Where-Object { $_ -notlike "*$Marker*" })
        Write-Plain $Config $kept
    }
}

function Show-Status {
    $svc = Get-Service sshd -ErrorAction SilentlyContinue
    if ($null -eq $svc) { Write-Host "SSH server:   not installed" }
    else { Write-Host ("SSH server:   " + $svc.Status + " (start type " + $svc.StartType + ")") }
    $listen = @(Get-NetTCPConnection -LocalPort 22 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { $_.LocalAddress })
    if ($listen.Count -eq 0) { Write-Host "Listening:    nothing on port 22" }
    else { Write-Host ("Listening:    port 22 on " + ($listen -join ", ") + "  (should be $CableAddress only)") }
    $cable = @(Get-NetIPAddress -IPAddress $CableAddress -ErrorAction SilentlyContinue)
    if ($cable.Count -gt 0) { Write-Host ("Cable:        $CableAddress on " + $cable[0].InterfaceAlias) }
    else { Write-Host "Cable:        no adapter has $CableAddress (is the direct cable to the satellite plugged in?)" }
    if ((Test-Path $Config) -and (Select-String -Path $Config -SimpleMatch $Marker -Quiet)) {
        Write-Host "sshd_config:  cable-only and key-only lines present"
    } else {
        Write-Host "sshd_config:  our lines absent"
    }
    $d = Get-NetFirewallRule -Name $DefaultRule -ErrorAction SilentlyContinue
    if ($null -ne $d) { Write-Host ("Firewall:     default OpenSSH rule enabled = " + $d.Enabled) }
    $o = Get-NetFirewallRule -Name $OurRule -ErrorAction SilentlyContinue
    if ($null -ne $o) { Write-Host ("Firewall:     satellite-only rule enabled = " + $o.Enabled) }
    else { Write-Host "Firewall:     no satellite-only rule" }
    $present = $false
    foreach ($f in @($AdminKeys, $UserKeys)) {
        if ((Test-Path $f) -and (Select-String -Path $f -SimpleMatch $KeyId -Quiet)) { $present = $true; Write-Host "cortex key:   present in $f" }
    }
    if (-not $present) { Write-Host "cortex key:   absent" }
}

function Do-Up {
    if (-not (Test-Admin)) { throw "Run 'up' in PowerShell opened as administrator (right-click > Run as administrator)." }
    if (@(Get-NetIPAddress -IPAddress $CableAddress -ErrorAction SilentlyContinue).Count -eq 0) {
        throw "No adapter has $CableAddress. Plug in the direct cable to the satellite and give it that address first."
    }
    Write-Host "Turning remote access ON."

    # 1. OpenSSH Server
    $cap = Get-WindowsCapability -Online | Where-Object { $_.Name -like "OpenSSH.Server*" }
    if ($null -eq $cap) { throw "This Windows has no OpenSSH Server feature to install." }
    if ($cap.State -ne "Installed") {
        Write-Host "Installing OpenSSH Server (needs internet, can take a few minutes)..."
        Add-WindowsCapability -Online -Name $cap.Name | Out-Null
    }
    if (-not (Test-Path $Config)) {
        # The first start writes the default sshd_config and host keys.
        Start-Service sshd
        Stop-Service sshd
    }

    # Previous state, once (a second "up" must not overwrite it)
    if (-not (Test-Path $StateFile)) {
        $d = Get-NetFirewallRule -Name $DefaultRule -ErrorAction SilentlyContinue
        $shell = (Get-ItemProperty -Path $ShellKey -Name DefaultShell -ErrorAction SilentlyContinue).DefaultShell
        $state = @{
            default_rule_enabled = $(if ($null -ne $d) { [string]$d.Enabled } else { "" })
            default_shell = $(if ($null -ne $shell) { [string]$shell } else { "" })
            sshd_start_type = [string](Get-Service sshd).StartType
        }
        $state | ConvertTo-Json | Set-Content -Path $StateFile -Encoding ASCII
        Copy-Item $Config $Backup -Force
    }

    # 2. sshd_config: our lines first (the first value of a keyword wins in sshd_config)
    Remove-OurConfigLines
    $rest = @(Get-Content $Config)
    $ours = @("ListenAddress $CableAddress $Marker", "PasswordAuthentication no $Marker")
    Write-Plain $Config ($ours + $rest)

    # 3. Firewall: only the satellite may reach port 22
    if ($null -ne (Get-NetFirewallRule -Name $DefaultRule -ErrorAction SilentlyContinue)) {
        Disable-NetFirewallRule -Name $DefaultRule
    }
    Remove-NetFirewallRule -Name $OurRule -ErrorAction SilentlyContinue
    New-NetFirewallRule -Name $OurRule -DisplayName "Claude remote access (satellite only)" -Direction Inbound `
        -Protocol TCP -LocalPort 22 -LocalAddress $CableAddress -RemoteAddress $SatelliteAddress `
        -Action Allow -Profile Any | Out-Null

    # 4. cortex key
    if (Test-UserIsAdmin) { $keyFile = $AdminKeys } else { $keyFile = $UserKeys }
    $dir = Split-Path $keyFile
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    if (-not (Test-Path $keyFile)) { New-Item -ItemType File -Path $keyFile -Force | Out-Null }
    if (-not (Select-String -Path $keyFile -SimpleMatch $KeyId -Quiet)) {
        Add-Content -Path $keyFile -Value $KeyLine -Encoding ASCII
    }
    if ($keyFile -eq $AdminKeys) {
        # sshd ignores administrators_authorized_keys unless only Administrators and SYSTEM can access it.
        & icacls.exe $AdminKeys /inheritance:r /grant "*S-1-5-32-544:F" /grant "*S-1-5-18:F" | Out-Null
    }

    # 5. Default shell and start
    if (-not (Test-Path $ShellKey)) { New-Item -Path $ShellKey -Force | Out-Null }
    New-ItemProperty -Path $ShellKey -Name DefaultShell -Value $PsExe -PropertyType String -Force | Out-Null
    Set-Service sshd -StartupType Manual
    Restart-Service sshd -ErrorAction SilentlyContinue
    if ((Get-Service sshd).Status -ne "Running") { Start-Service sshd }

    Write-Host ""
    Show-Status
    $listen = @(Get-NetTCPConnection -LocalPort 22 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { $_.LocalAddress })
    $bad = @($listen | Where-Object { $_ -ne $CableAddress })
    if ($listen.Count -eq 0 -or $bad.Count -gt 0) {
        Write-Host ""
        Write-Host "WARNING: the SSH server is not listening on $CableAddress only. Run 'down' and send Claude this status."
    } else {
        Write-Host ""
        Write-Host "Remote access is ON. Tell Claude; run 'down' (as administrator) when done."
    }
}

function Do-Down {
    if (-not (Test-Admin)) { throw "Run 'down' in PowerShell opened as administrator." }
    Write-Host "Turning remote access OFF."
    if ($null -ne (Get-Service sshd -ErrorAction SilentlyContinue)) { Stop-Service sshd -ErrorAction SilentlyContinue }
    foreach ($f in @($AdminKeys, $UserKeys)) {
        if ((Test-Path $f) -and (Select-String -Path $f -SimpleMatch $KeyId -Quiet)) {
            $kept = @(Get-Content $f | Where-Object { $_ -notlike "*$KeyId*" })
            Write-Plain $f $kept
        }
    }
    if (Test-Path $Backup) { Copy-Item $Backup $Config -Force; Remove-Item $Backup -Force } else { Remove-OurConfigLines }
    Remove-NetFirewallRule -Name $OurRule -ErrorAction SilentlyContinue
    if (Test-Path $StateFile) {
        $state = Get-Content $StateFile -Raw | ConvertFrom-Json
        if ($state.default_rule_enabled -eq "True") { Enable-NetFirewallRule -Name $DefaultRule -ErrorAction SilentlyContinue }
        if ($state.default_shell) {
            New-ItemProperty -Path $ShellKey -Name DefaultShell -Value $state.default_shell -PropertyType String -Force | Out-Null
        } else {
            Remove-ItemProperty -Path $ShellKey -Name DefaultShell -ErrorAction SilentlyContinue
        }
        if ($state.sshd_start_type) { Set-Service sshd -StartupType $state.sshd_start_type -ErrorAction SilentlyContinue }
        Remove-Item $StateFile -Force
    } else {
        Set-Service sshd -StartupType Disabled -ErrorAction SilentlyContinue
    }
    Write-Host ""
    Show-Status
}

switch ($Action) {
    "up" { Do-Up }
    "down" { Do-Down }
    "status" { Show-Status }
}
