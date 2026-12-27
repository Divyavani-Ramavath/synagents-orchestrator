<#
.SYNOPSIS
    SIMULATED LOAD that rises slowly, so the failure prediction model has
    run-ups to learn from and to be tested on.

.DESCRIPTION
    *** THIS SCRIPT CREATES SIMULATED LOAD. ***

    What is simulated: the WORK (stress-ng in a container).
    What is NOT simulated: the measurements, and the CPU incidents they open.

    One round:
      1. wait until the machine is calm
      2. raise the Docker VM's CPU in small steps over 8 to 12 minutes
           limit round: until a real CPU incident opens, hold briefly, stop
           decoy round: to 42-54%, well below the 70% limit, hold, stop
      3. wait until the incident is resolved and the machine is calm again

    The full run is 12 rounds, 8 limit and 4 decoy, in the fixed order below.
    It was drawn once with Python's random.Random(20261227).shuffle, BEFORE any
    round was run, and must not be edited afterwards.

    Every round's start, end and type is saved in
    backend/simulated/ramp-rounds.json, so these incidents can be labelled
    SIMULATED. Run the same command again after an interruption: finished
    rounds are skipped and an interrupted one is repeated. The interrupted
    attempt stays in the file, because its load was simulated too.

    The load stops with Ctrl+C. If this window is killed, the container still
    ends by itself when its last step is over.

.PARAMETER Trial
    Run ONE full limit round (round 0) and stop.

.PARAMETER ShowPlan
    Print the plan and what is already done. Starts nothing.

.EXAMPLE
    .\scripts\demo-ramp.ps1 -Trial
.EXAMPLE
    .\scripts\demo-ramp.ps1
    The full run: about 4 hours. Leave the computer on and plugged in.
#>

[CmdletBinding()]
param(
    [switch]$Trial,
    [switch]$ShowPlan
)

$ErrorActionPreference = 'Stop'

# --- The fixed plan ---------------------------------------------------------
# n = round, minutes = from the first step to the peak, step = seconds per step,
# peak = CPU %
$plan = @(
    [pscustomobject]@{ n = 1; type = 'limit'; minutes = 10.5; step = 45; peak = 78 }
    [pscustomobject]@{ n = 2; type = 'limit'; minutes = 8; step = 30; peak = 78 }
    [pscustomobject]@{ n = 3; type = 'decoy'; minutes = 8; step = 30; peak = 54 }
    [pscustomobject]@{ n = 4; type = 'limit'; minutes = 9.5; step = 30; peak = 78 }
    [pscustomobject]@{ n = 5; type = 'limit'; minutes = 9; step = 60; peak = 78 }
    [pscustomobject]@{ n = 6; type = 'limit'; minutes = 12; step = 45; peak = 78 }
    [pscustomobject]@{ n = 7; type = 'limit'; minutes = 11.5; step = 30; peak = 78 }
    [pscustomobject]@{ n = 8; type = 'decoy'; minutes = 9.5; step = 45; peak = 42 }
    [pscustomobject]@{ n = 9; type = 'limit'; minutes = 11; step = 60; peak = 78 }
    [pscustomobject]@{ n = 10; type = 'decoy'; minutes = 11; step = 60; peak = 50 }
    [pscustomobject]@{ n = 11; type = 'limit'; minutes = 8.5; step = 45; peak = 78 }
    [pscustomobject]@{ n = 12; type = 'decoy'; minutes = 12; step = 45; peak = 46 }
)
$trialRound = [pscustomobject]@{ n = 0; type = 'limit'; minutes = 10; step = 45; peak = 78 }

$firstStep = 10       # CPU % of the first step
$holdSeconds = 45     # how long to hold after the incident opened, or at a decoy's peak
$calmPercent = 15     # "calm" means CPU below this ...
$calmChecks = 8       # ... in this many checks in a row, 15 s apart (2 minutes)
$calmMinutes = 8      # and at least this long after the load stopped
$container = 'synagents-demo-ramp'
$image = 'colinianking/stress-ng:latest'

$folder = Join-Path $PSScriptRoot '..\backend\simulated'
$file = Join-Path $folder 'ramp-rounds.json'

# The backend's port, from .env if it is there. Nothing else is read from it.
$backendPort = 8000
$envFile = Join-Path $PSScriptRoot '..\.env'
if (Test-Path $envFile) {
    $match = Select-String -Path $envFile -Pattern '^\s*BACKEND_PORT\s*=\s*(\d+)' |
        Select-Object -First 1
    if ($match) { $backendPort = [int]$match.Matches[0].Groups[1].Value }
}
$api = "http://127.0.0.1:$backendPort"

# --- Helpers ----------------------------------------------------------------

function Get-Now { [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.fffZ') }
function ConvertTo-Utc($text) { ([DateTimeOffset]::Parse([string]$text, [Globalization.CultureInfo]::InvariantCulture)).UtcDateTime }
function Write-Step($text, $colour = 'Gray') {
    Write-Host ("[{0}] {1}" -f (Get-Date).ToString('HH:mm:ss'), $text) -ForegroundColor $colour
}

function Invoke-Docker {
    # Windows PowerShell turns docker's stderr into an error; judge by exit code.
    $ErrorActionPreference = 'Continue'
    $out = & docker @args 2>$null
    [pscustomobject]@{ Ok = ($LASTEXITCODE -eq 0); Out = (@($out) -join "`n").Trim() }
}

function Read-Log {
    if (Test-Path $file) { return Get-Content $file -Raw -Encoding UTF8 | ConvertFrom-Json }
    [pscustomobject]@{
        note   = 'SIMULATED LOAD. Written by scripts/demo-ramp.ps1. Times are UTC. A real CPU incident that opened between started_at and ended_at of a round was caused by simulated work.'
        rounds = @()
    }
}

function Save-Log($log) {
    New-Item -ItemType Directory -Force $folder | Out-Null
    # A temporary file first, so a crash cannot leave half a file behind.
    $text = ($log | ConvertTo-Json -Depth 6) + "`n"
    [IO.File]::WriteAllText("$file.tmp", $text, (New-Object Text.UTF8Encoding($false)))
    Move-Item -Force "$file.tmp" $file
}

function Get-Cpu {
    try { return (Invoke-RestMethod "$api/api/metrics/current" -TimeoutSec 10).cpu_percent } catch { return $null }
}

function Get-CpuIncidents {
    # Host CPU incidents only (a container's incident has a target).
    # $null means "could not ask", which is not the same as "none".
    try {
        $reply = Invoke-RestMethod "$api/api/incidents?limit=30" -TimeoutSec 10
        return , @($reply.incidents | Where-Object { $_.metric -eq 'cpu' -and -not $_.target })
    } catch { return $null }
}

function Wait-Calm([int]$atLeastSeconds, [int]$limitMinutes = 25) {
    $begin = Get-Date
    $calm = 0
    while ($true) {
        $cpu = Get-Cpu
        $incidents = Get-CpuIncidents
        $open = if ($null -eq $incidents) { $true } else { @($incidents | Where-Object { $_.status -eq 'open' }).Count -gt 0 }
        if ($null -ne $cpu -and $cpu -lt $calmPercent -and -not $open) { $calm++ } else { $calm = 0 }
        $waited = ((Get-Date) - $begin).TotalSeconds
        if ($calm -ge $calmChecks -and $waited -ge $atLeastSeconds) { return $true }
        if ($waited -gt $limitMinutes * 60) { return $false }
        Start-Sleep -Seconds 15
    }
}

function Get-Steps($type, [double]$minutes, [int]$seconds, [int]$peak) {
    # Evenly rising steps: the last one reaches the peak when the minutes are over.
    $count = [int][Math]::Max(2, [Math]::Round($minutes * 60 / $seconds))
    $steps = @(for ($i = 0; $i -lt $count; $i++) {
        , @([int][Math]::Round($firstStep + ($peak - $firstStep) * $i / ($count - 1)), $seconds)
    })
    if ($type -eq 'decoy') { $steps += , @($peak, $holdSeconds) }
    # A limit round goes on a little if the incident has not opened yet.
    else { $steps += , @(84, 60); $steps += , @(90, 60); $steps += , @(96, 120) }
    return , $steps
}

function Invoke-Round($round) {
    $number = $round.n; $type = $round.type; $minutes = $round.minutes
    $seconds = $round.step; $peak = $round.peak
    Write-Host ''
    Write-Step "Round $number ($type, $minutes min to $peak%, $seconds s steps): waiting for a calm machine" 'Cyan'
    if (-not (Wait-Calm 0)) { throw 'The machine did not become calm in 25 minutes. Close busy programs and run this again.' }

    $steps = Get-Steps $type $minutes $seconds $peak
    $total = ($steps | ForEach-Object { $_[1] } | Measure-Object -Sum).Sum
    $script = ($steps | ForEach-Object { "stress-ng --cpu $cores --cpu-load $($_[0]) --timeout $($_[1])s -q" }) -join '; '

    $log = Read-Log
    $entry = [pscustomobject]@{
        round = $number; type = $type; status = 'running'; ramp_minutes = $minutes
        step_seconds = $seconds; peak_percent = $peak
        started_at = (Get-Now); load_stopped_at = $null; ended_at = $null
        latest_possible_end = [DateTime]::UtcNow.AddSeconds($total + 60).ToString('yyyy-MM-ddTHH:mm:ss.fffZ')
        incident_id = $null; incident_opened_at = $null; incident_resolved_at = $null
        highest_cpu_percent = $null
    }
    $log.rounds = @($log.rounds) + $entry
    Save-Log $log

    $finished = $false
    $begin = Get-Date
    $highest = 0.0
    try {
        $run = Invoke-Docker run -d --rm --name $container --label synagents.simulated=true --entrypoint sh $image -c $script
        if (-not $run.Ok) { throw 'The stress-ng container could not be started.' }

        $openedSeen = $null
        $lastPrint = $null
        while ((Invoke-Docker ps -q --filter "name=^$container`$").Out) {
            $elapsed = ((Get-Date) - $begin).TotalSeconds
            $cpu = Get-Cpu
            if ($null -ne $cpu -and $cpu -gt $highest) { $highest = $cpu }
            if (-not $openedSeen) {
                $start = ConvertTo-Utc $entry.started_at
                $mine = @((Get-CpuIncidents) | Where-Object { $_ -and (ConvertTo-Utc $_.opened_at) -ge $start } |
                    Sort-Object id) | Select-Object -First 1
                if ($mine) {
                    $openedSeen = Get-Date
                    $entry.incident_id = $mine.id
                    $entry.incident_opened_at = $mine.opened_at
                    Save-Log $log
                    Write-Step ("A REAL CPU incident opened: #{0} ({1}). Holding {2} s." -f $mine.id, $mine.severity, $holdSeconds) 'Yellow'
                }
            } elseif (((Get-Date) - $openedSeen).TotalSeconds -ge $holdSeconds) { break }
            if ($null -eq $lastPrint -or $elapsed - $lastPrint -ge 30) {
                $lastPrint = $elapsed
                $sum = 0; $aim = $steps[-1][0]
                foreach ($s in $steps) { $sum += $s[1]; if ($elapsed -lt $sum) { $aim = $s[0]; break } }
                Write-Step ("{0,5:N1} min  step {1,2}%  measured CPU {2:N1}%" -f ($elapsed / 60), $aim, $cpu)
            }
            Start-Sleep -Seconds 5
        }
        # Gone before its last step, and not because an incident ended the round:
        # something else stopped it (Docker, a person), so the round does not count.
        if (-not $openedSeen -and ((Get-Date) - $begin).TotalSeconds -lt $total - 15) {
            throw 'The load container stopped too early.'
        }
        Invoke-Docker stop -t 2 $container | Out-Null
        $entry.load_stopped_at = Get-Now
        $entry.highest_cpu_percent = [Math]::Round($highest, 1)
        Save-Log $log

        Write-Step "Load stopped. Waiting for the incident to resolve and at least $calmMinutes calm minutes."
        $calm = Wait-Calm ($calmMinutes * 60)
        if ($entry.incident_id) {
            $after = @((Get-CpuIncidents) | Where-Object { $_ -and $_.id -eq $entry.incident_id }) | Select-Object -First 1
            if ($after) { $entry.incident_resolved_at = $after.resolved_at }
        }
        if (-not $calm) { throw 'The machine did not calm down in 25 minutes.' }
        $entry.status = 'completed'
        $finished = $true
    } finally {
        # Always, also after Ctrl+C: stop the load and write down when it ended.
        if ((Invoke-Docker ps -aq --filter "name=^$container`$").Out) { Invoke-Docker rm -f $container | Out-Null }
        if (-not $finished) { $entry.status = 'interrupted' }
        if (-not $entry.load_stopped_at) { $entry.load_stopped_at = Get-Now }
        $entry.highest_cpu_percent = [Math]::Round($highest, 1)
        $entry.ended_at = Get-Now
        Save-Log $log
        if (-not $finished) { Write-Step "Round $number was interrupted. The load is stopped. Run the same command to continue." 'Yellow' }
    }

    if ($type -eq 'limit' -and -not $entry.incident_id) { Write-Step "Round ${number}: NO incident opened. Recorded as it is." 'Red' }
    elseif ($type -eq 'decoy' -and $entry.incident_id) { Write-Step "Round ${number}: this decoy DID open an incident. Recorded as it is." 'Red' }
    else { Write-Step ("Round {0} done. Highest CPU {1}%." -f $number, $entry.highest_cpu_percent) 'Green' }
}

# --- Start ------------------------------------------------------------------

Write-Host ''
Write-Host '  *** SIMULATED LOAD ***  The work is artificial. The measurements are real.' -ForegroundColor Yellow

$log = Read-Log
$done = @($log.rounds | Where-Object { $_.status -eq 'completed' } | ForEach-Object { [int]$_.round })
if ($ShowPlan) {
    foreach ($r in @($trialRound) + $plan) {
        $state = if ($done -contains $r.n) { 'done' } else { 'to do' }
        Write-Host ("  round {0,2}  {1}  {2,4} min to {3}%  {4} s steps  {5}" -f $r.n, $r.type, $r.minutes, $r.peak, $r.step, $state)
    }
    exit 0
}

$cores = (Invoke-Docker info --format '{{.NCPU}}').Out
if (-not $cores) { Write-Host 'Docker is not running. Start Docker Desktop and try again.' -ForegroundColor Red; exit 1 }
if ($null -eq (Get-Cpu)) { Write-Host "The backend does not answer at $api. Run: docker compose up -d" -ForegroundColor Red; exit 1 }
$busy = (Invoke-Docker ps --format '{{.Names}}').Out -split "`n" | Where-Object { $_ -match 'synagents-demo-(ramp|load)' }
if ($busy) { Write-Host "Another test load is running ($($busy -join ', ')). Wait for it or stop it first." -ForegroundColor Red; exit 1 }
if (-not (Invoke-Docker image inspect $image).Ok) {
    Write-Host "Pulling $image ..."
    if (-not (Invoke-Docker pull $image).Ok) { Write-Host 'stress-ng could not be pulled.' -ForegroundColor Red; exit 1 }
}

# A round left "running" means the window was killed. Its load ended by itself.
$changed = $false
foreach ($r in @($log.rounds | Where-Object { $_.status -eq 'running' })) {
    $latest = ConvertTo-Utc $r.latest_possible_end
    $end = if ($latest -lt [DateTime]::UtcNow) { $latest } else { [DateTime]::UtcNow }
    $r.status = 'interrupted'
    $r.ended_at = $end.ToString('yyyy-MM-ddTHH:mm:ss.fffZ')
    if (-not $r.load_stopped_at) { $r.load_stopped_at = $r.ended_at }
    $changed = $true
}
if ($changed) { Save-Log $log }

$rounds = if ($Trial) { $trialRound } else { $plan }
$todo = @($rounds | Where-Object { $done -notcontains $_.n })
if (-not $todo.Count) { Write-Host 'Every round is already done.' -ForegroundColor Green; exit 0 }
Write-Host "  $($todo.Count) round(s) to do. Press Ctrl+C to stop; run it again to continue."

# Keep Windows awake while this runs. Windows forgets this when the script ends.
Add-Type -Namespace Synagents -Name Power -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint flags);'
[Synagents.Power]::SetThreadExecutionState([uint32]2147483649) | Out-Null
try {
    foreach ($r in $todo) { Invoke-Round $r }
    Write-Host ''
    Write-Step "All done. Rounds are recorded in backend/simulated/ramp-rounds.json" 'Green'
} finally {
    [Synagents.Power]::SetThreadExecutionState([uint32]2147483648) | Out-Null
}
