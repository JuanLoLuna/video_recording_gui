<#
Laptop load logger for satellite video streaming bench runs (Windows PowerShell 5.1).

What it does, in plain language:
  Run it once before a bench run and press Ctrl+C after the run. While it runs it
  records how busy the laptop is (CPU total and per core, memory, network, disk
  writes, and CPU / private memory of every process) once per second, and the Wi-Fi
  link (name, access point, channel, link speed, signal) every 5 seconds. It uses
  only tools that ship with Windows (typeperf and netsh); nothing is installed.

Usage:
  powershell -ExecutionPolicy Bypass -File scripts\laptop_load_logger.ps1 [-OutDir C:\thalamus_recordings\load_logs] [-Label cable_quick]

  -OutDir  folder for the files (created if missing). Default C:\thalamus_recordings\load_logs
  -Label   short name of the run, put in the file names. Default "run"
  -Seconds stop by itself after this many seconds (0 = run until Ctrl+C). Default 0

Files written (all start with load_<yyyyMMdd_HHmmss>_<Label>_):
  ..._counters.csv     one row per second, one column per counter (typeperf)
  ..._counters.txt     the counter list given to typeperf
  ..._typeperf.log     messages printed by typeperf
  ..._wifi.csv         one row per 5 seconds from "netsh wlan show interfaces"
  ..._processes.txt    python / Thalamus processes at start, with PIDs and command lines

Note: typeperf names processes python, python#1, python#2 ... in the counters CSV.
These numbers are NOT PIDs and can change when a process starts or exits; the
..._processes.txt file lists the mapping as it was at the start of the run.
#>

param(
    [string]$OutDir = "C:\thalamus_recordings\load_logs",
    [string]$Label = "run",
    [int]$Seconds = 0
)

$ErrorActionPreference = "Continue"

# ---------- paths ----------
$safeLabel = $Label -replace '[^A-Za-z0-9_\-]', '_'
if (-not (Test-Path -LiteralPath $OutDir)) {
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
}
$OutDir = (Resolve-Path -LiteralPath $OutDir).Path
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$base = Join-Path $OutDir ("load_" + $stamp + "_" + $safeLabel)
$counterList = $base + "_counters.txt"
$counterCsv = $base + "_counters.csv"
$typeperfLog = $base + "_typeperf.log"
$wifiCsv = $base + "_wifi.csv"
$procTxt = $base + "_processes.txt"

# ---------- helpers ----------
function Csv-Field([string]$v) {
    if ($null -eq $v) { $v = "" }
    return '"' + ($v -replace '"', '""') + '"'
}

function Get-WifiInfo {
    # Returns a hashtable of the wanted fields, or $null when there is no Wi-Fi interface.
    $wanted = @("SSID", "BSSID", "Radio type", "Channel", "Receive rate (Mbps)", "Transmit rate (Mbps)", "Signal", "State")
    $info = @{}
    $lines = $null
    try { $lines = & netsh wlan show interfaces 2>$null } catch { $lines = $null }
    if (-not $lines) { return $null }
    foreach ($line in $lines) {
        $idx = $line.IndexOf(":")
        if ($idx -lt 1) { continue }
        $name = $line.Substring(0, $idx).Trim()
        $value = $line.Substring($idx + 1).Trim()
        if ($wanted -contains $name -and -not $info.ContainsKey($name)) {
            $info[$name] = $value
        }
        if ($name -eq "AP BSSID" -and -not $info.ContainsKey("AP BSSID")) {
            $info["AP BSSID"] = $value
        }
    }
    if (-not $info.ContainsKey("State")) { return $null }
    if ((-not $info.ContainsKey("BSSID")) -and $info.ContainsKey("AP BSSID")) {
        $info["BSSID"] = $info["AP BSSID"]
    }
    return $info
}

# ---------- 1. processes file (once, at start) ----------
$out = New-Object System.Collections.ArrayList
[void]$out.Add("Processes at start of run: " + (Get-Date -Format "yyyy-MM-ddTHH:mm:ss"))
[void]$out.Add("NOTE: typeperf names process counters by instance name (python, python#1, python#2 ...).")
[void]$out.Add("These are NOT PIDs and are not stable: if a process exits, the numbers of the others can shift.")
[void]$out.Add("Use the mapping below (taken at start) to match columns of the counters CSV to PIDs.")
[void]$out.Add("")
[void]$out.Add("--- python*.exe and Thalamus-related processes: PID | name | command line ---")
try {
    $procs = Get-CimInstance Win32_Process | Where-Object {
        ($_.Name -like 'python*' -or $_.CommandLine -like '*thalamus*') -and $_.ProcessId -ne $PID
    }
    foreach ($p in $procs) {
        [void]$out.Add(("{0} | {1} | {2}" -f $p.ProcessId, $p.Name, $p.CommandLine))
    }
} catch {
    [void]$out.Add("Could not list processes: " + $_.Exception.Message)
}
[void]$out.Add("")
[void]$out.Add("--- typeperf instance name -> PID (Get-Counter, taken at start) ---")
foreach ($pattern in @("python*", "thalamus*")) {
    try {
        $res = Get-Counter ("\Process(" + $pattern + ")\ID Process") -ErrorAction Stop
        foreach ($s in $res.CounterSamples) {
            [void]$out.Add(("Process({0}) -> PID {1}" -f $s.InstanceName, [int]$s.CookedValue))
        }
    } catch {
        [void]$out.Add("(no instances for " + $pattern + " or Get-Counter failed: " + $_.Exception.Message + ")")
    }
}
Set-Content -LiteralPath $procTxt -Value $out -Encoding UTF8

# ---------- 2. counter file and typeperf ----------
$counters = @(
    '\Processor(_Total)\% Processor Time',
    '\Processor(*)\% Processor Time',
    '\Memory\Available MBytes',
    '\Memory\% Committed Bytes In Use',
    '\Network Interface(*)\Bytes Received/sec',
    '\Network Interface(*)\Bytes Sent/sec',
    '\PhysicalDisk(_Total)\Disk Write Bytes/sec',
    '\PhysicalDisk(_Total)\Avg. Disk sec/Write',
    '\Process(*)\% Processor Time',
    '\Process(*)\Working Set - Private'
)
Set-Content -LiteralPath $counterList -Value $counters -Encoding ASCII

$typeperfArgs = '-cf "' + $counterList + '" -si 1 -f CSV -o "' + $counterCsv + '" -y'

$tp = $null
$wifiWriter = $null
$rows = 0

Write-Host ""
Write-Host "Load logger started. Files go to: $OutDir"
Write-Host "  counters : $counterCsv"
Write-Host "  wifi     : $wifiCsv"
Write-Host "  processes: $procTxt"
Write-Host "Press Ctrl+C to stop."
Write-Host ""

try {
    $tp = Start-Process -FilePath "typeperf" -ArgumentList $typeperfArgs -PassThru -NoNewWindow -RedirectStandardOutput $typeperfLog

    # ---------- 3. Wi-Fi loop (every 5 s) ----------
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $wifiWriter = New-Object System.IO.StreamWriter($wifiCsv, $false, $utf8NoBom)
    $wifiWriter.AutoFlush = $true
    $wifiWriter.WriteLine("time,ssid,bssid,radio_type,channel,receive_rate_mbps,transmit_rate_mbps,signal_pct,state")

    $deadline = $null
    if ($Seconds -gt 0) { $deadline = (Get-Date).AddSeconds($Seconds) }
    while ($true) {
        if (($null -ne $deadline) -and ((Get-Date) -ge $deadline)) { break }
        $t = Get-Date -Format "yyyy-MM-ddTHH:mm:ss.fff"
        $w = Get-WifiInfo
        if ($null -eq $w) {
            $wifiWriter.WriteLine((Csv-Field $t) + "," + (Csv-Field "no wifi"))
        } else {
            $fields = @($t, $w["SSID"], $w["BSSID"], $w["Radio type"], $w["Channel"],
                        $w["Receive rate (Mbps)"], $w["Transmit rate (Mbps)"], $w["Signal"], $w["State"])
            $wifiWriter.WriteLine((($fields | ForEach-Object { Csv-Field ([string]$_) }) -join ","))
        }
        $rows++
        Start-Sleep -Seconds 5
    }
}
finally {
    Write-Host ""
    Write-Host "Stopping..."
    if ($null -ne $tp) {
        try {
            if (-not $tp.HasExited) {
                # Ctrl+C normally reaches typeperf too (same console); give it a moment, then force.
                # With -Seconds nothing stops typeperf, so it is force-stopped here (rows are already on disk).
                [void]$tp.WaitForExit(3000)
            }
            if (-not $tp.HasExited) { Stop-Process -Id $tp.Id -Force }
        } catch {
            Write-Host "Could not stop typeperf cleanly: $($_.Exception.Message)"
        }
    }
    if ($null -ne $wifiWriter) {
        try { $wifiWriter.Flush(); $wifiWriter.Close() } catch { }
    }
    Write-Host "Files:"
    Write-Host "  counters : $counterCsv"
    Write-Host "  wifi     : $wifiCsv"
    Write-Host "  processes: $procTxt"
    Write-Host "Wi-Fi rows written: $rows"
}
