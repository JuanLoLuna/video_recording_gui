<#
.SYNOPSIS
  Puts two double-click shortcuts on the Desktop of the current Windows user:
  "Video recording" (main GUI) and "Satellite cameras" (satellite window).

.DESCRIPTION
  How to run (no admin needed), from the repo folder or anywhere:
    powershell -ExecutionPolicy Bypass -File scripts\laptop_shortcuts.ps1
  Options:
    -Force          overwrite a shortcut of the same name that points somewhere else
    -Remove         delete the two shortcuts, only if they point to this repo's .bat files
    -DryRun         print what would be done, change nothing
    -Desktop <dir>  use this folder instead of the Desktop (for testing)
  The repo location is taken from this script's own location (nothing is hard-coded).
  Each .bat is run with --check afterwards; a failed check is a warning only.
#>
[CmdletBinding()]
param(
    [switch]$Force,
    [switch]$Remove,
    [switch]$DryRun,
    [string]$Desktop
)

$ErrorActionPreference = 'Stop'

$RepoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
if (-not $Desktop) { $Desktop = [Environment]::GetFolderPath('Desktop') }

# Icons: change here if you do not like them (file,index).
$IconDir = Join-Path $env:SystemRoot 'System32'
$Specs = @(
    @{ Name = 'Video recording';    Bat = (Join-Path $RepoRoot 'scripts\launch_gui.bat');
       Icon = ((Join-Path $IconDir 'imageres.dll') + ',18');
       Description = 'Main video recording GUI (conda env video_recording_gui)' },
    @{ Name = 'Satellite cameras';  Bat = (Join-Path $RepoRoot 'satellite\launch_satellite_window.bat');
       Icon = ((Join-Path $IconDir 'imageres.dll') + ',41');
       Description = 'Satellite cameras window (conda env thalamus)' }
)

function Get-LinkTarget([string]$LnkPath, $Shell) {
    return $Shell.CreateShortcut($LnkPath).TargetPath
}

function Test-SamePath([string]$A, [string]$B) {
    return ([string]::Equals($A, $B, [System.StringComparison]::OrdinalIgnoreCase))
}

$shell = New-Object -ComObject WScript.Shell
$problems = 0

if ($Remove) {
    foreach ($s in $Specs) {
        $lnk = Join-Path $Desktop ($s.Name + '.lnk')
        if (-not (Test-Path -LiteralPath $lnk)) { Write-Host "Not there, nothing to remove: $lnk"; continue }
        $target = Get-LinkTarget $lnk $shell
        if (-not (Test-SamePath $target $s.Bat)) {
            Write-Warning "Left alone (points to '$target', not to this repo): $lnk"
            continue
        }
        if ($DryRun) { Write-Host "DRY RUN: would delete $lnk" }
        else { Remove-Item -LiteralPath $lnk; Write-Host "Deleted $lnk" }
    }
    exit 0
}

# First pass: every .bat must exist, and no foreign shortcut may be overwritten without -Force.
foreach ($s in $Specs) {
    if (-not (Test-Path -LiteralPath $s.Bat)) {
        Write-Error "Missing file in the repo: $($s.Bat)"
        exit 1
    }
    $lnk = Join-Path $Desktop ($s.Name + '.lnk')
    if (Test-Path -LiteralPath $lnk) {
        $target = Get-LinkTarget $lnk $shell
        if ((-not (Test-SamePath $target $s.Bat)) -and (-not $Force)) {
            Write-Warning "$lnk already exists and points to '$target', not to '$($s.Bat)'. Nothing was changed. Run again with -Force to overwrite it."
            $problems++
        }
    }
}
if ($problems -gt 0) { exit 1 }

if (-not (Test-Path -LiteralPath $Desktop)) {
    if ($DryRun) { Write-Host "DRY RUN: would create folder $Desktop" }
    else { New-Item -ItemType Directory -Path $Desktop | Out-Null }
}

foreach ($s in $Specs) {
    $lnk = Join-Path $Desktop ($s.Name + '.lnk')
    if ($DryRun) {
        Write-Host "DRY RUN: would create $lnk -> $($s.Bat) (start in $RepoRoot, minimized, icon $($s.Icon))"
    } else {
        $sc = $shell.CreateShortcut($lnk)
        $sc.TargetPath = $s.Bat
        $sc.WorkingDirectory = $RepoRoot
        $sc.WindowStyle = 7
        $sc.Description = $s.Description
        $sc.IconLocation = $s.Icon
        $sc.Save()
    }
}

# Check that each environment is found (read-only; a failure is only a warning).
foreach ($s in $Specs) {
    Write-Host ''
    Write-Host "Check: $($s.Bat) --check"
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $out = & cmd.exe /d /s /c "`"$($s.Bat)`" --check" 2>&1 | ForEach-Object { "$_" }
    $code = $LASTEXITCODE
    $ErrorActionPreference = $old
    $out | ForEach-Object { Write-Host "  $_" }
    if ($code -ne 0) {
        Write-Warning "Check failed for '$($s.Name)' (exit code $code). The shortcut is made anyway; see the messages above."
    }
}

Write-Host ''
Write-Host 'Shortcuts:'
foreach ($s in $Specs) {
    $lnk = Join-Path $Desktop ($s.Name + '.lnk')
    Write-Host "  $lnk"
    Write-Host "    -> $($s.Bat)"
}
