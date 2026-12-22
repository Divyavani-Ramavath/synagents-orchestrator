<#
.SYNOPSIS
    SIMULATED LOAD for the Phase 3 demo: makes the real machine genuinely busy
    so the Predictive Failure Agent has something to predict.

.DESCRIPTION
    *** THIS SCRIPT CREATES SIMULATED LOAD. ***

    What is simulated: the WORK. A container is told to burn CPU and fill
    memory for a while. Nothing on this machine actually needs that work done.

    What is NOT simulated: the measurements. Node Exporter reads the real
    kernel counters, Prometheus collects them, and the agent scores the real
    numbers. No metric, risk score or prediction is faked anywhere.

    The load runs inside a container, so it stops when the container stops and
    nothing is left behind.

    Remember that on Windows and macOS, Docker Desktop runs a Linux virtual
    machine, and that VM is what gets loaded and measured - not Windows itself.
    Task Manager will therefore show less than the dashboard does.

.PARAMETER Seconds
    How long to keep the machine busy. Default 180.

.PARAMETER Cpu
    How many CPU workers to start. Default: every core the Docker VM has, which
    is what it takes to push CPU over its 85% limit.

.PARAMETER MemoryMb
    How much memory to fill, in MB. Default 0 (no memory load). Keep this well
    under the VM's free memory: see `docker info`.

.PARAMETER Watch
    Print the orchestrator's risk scores every few seconds while the load runs.

.EXAMPLE
    .\scripts\demo-load.ps1
    Three minutes of CPU load, enough to open a real CPU incident.

.EXAMPLE
    .\scripts\demo-load.ps1 -Seconds 300 -MemoryMb 1500 -Watch
    Five minutes of CPU and memory load, printing risk scores as they change.
#>

[CmdletBinding()]
param(
    [int]$Seconds = 180,
    [int]$Cpu = 0,
    [int]$MemoryMb = 0,
    [switch]$Watch
)

$ErrorActionPreference = 'Stop'

# The backend's port, from .env if it is there, so this works on a changed port.
$backendPort = 8000
$envFile = Join-Path $PSScriptRoot '..\.env'
if (Test-Path $envFile) {
    $match = Select-String -Path $envFile -Pattern '^\s*BACKEND_PORT\s*=\s*(\d+)' |
        Select-Object -First 1
    if ($match) { $backendPort = [int]$match.Matches[0].Groups[1].Value }
}
$api = "http://127.0.0.1:$backendPort"

Write-Host ''
Write-Host '  *** SIMULATED LOAD ***' -ForegroundColor Yellow
Write-Host '  The work below is artificial. The measurements it produces are real.' -ForegroundColor Yellow
Write-Host ''

# Check Docker is actually running before trying to start anything.
try { docker info --format '{{.ServerVersion}}' | Out-Null }
catch {
    Write-Host 'Docker is not running. Start Docker Desktop and try again.' -ForegroundColor Red
    exit 1
}

if ($Cpu -le 0) {
    $Cpu = [int](docker info --format '{{.NCPU}}')
    Write-Host "Using all $Cpu cores of the Docker VM (that is what it takes to pass 85%)."
}

# stress-ng is the usual tool for this. If the image is not available (a slow
# or blocked network), fall back to busybox, which every Docker install has.
$image = 'colinianking/stress-ng:latest'
$haveStressNg = $null -ne (docker image inspect $image 2>$null)
if (-not $haveStressNg) {
    Write-Host "Pulling $image ..."
    docker pull $image 2>&1 | Out-Null
    $haveStressNg = $LASTEXITCODE -eq 0
}

$name = "synagents-demo-load-$(Get-Random -Maximum 99999)"

if ($haveStressNg) {
    $stressArgs = @('--cpu', $Cpu, '--timeout', "${Seconds}s", '--metrics-brief')
    if ($MemoryMb -gt 0) {
        # One virtual-memory worker holding the requested amount.
        $stressArgs += @('--vm', '1', '--vm-bytes', "${MemoryMb}m", '--vm-keep')
    }
    Write-Host "Starting stress-ng: $Cpu CPU workers, ${MemoryMb}MB memory, ${Seconds}s."
    docker run -d --rm --name $name $image @stressArgs | Out-Null
} else {
    # Fallback: busy loops in a shell. CPU only - busybox cannot hold memory.
    Write-Host 'stress-ng could not be pulled; falling back to busybox CPU load.' -ForegroundColor Yellow
    if ($MemoryMb -gt 0) {
        Write-Host 'Memory load needs stress-ng, so it is skipped.' -ForegroundColor Yellow
    }
    $script = "for i in `$(seq 1 $Cpu); do timeout $Seconds yes > /dev/null & done; sleep $($Seconds + 1)"
    docker run -d --rm --name $name busybox:1.37 sh -c $script | Out-Null
}

Write-Host "Container: $name" -ForegroundColor DarkGray
Write-Host ''
Write-Host 'What to expect, in order:' -ForegroundColor Cyan
Write-Host '  ~30s  CPU climbs (the reading is a 30-second average, so it lags)'
Write-Host '  ~40s  risk score rises; a predicted failure opens around 70/100'
Write-Host '  ~60s  CPU passes 85% and a REAL incident opens as well'
Write-Host '        the orchestrator then routes to remediation (a Phase 4 stub)'
Write-Host "  after the load ends, both close again within about a minute"
Write-Host ''
Write-Host "Watch it on the Predictions page, or press Ctrl+C to stop early."
Write-Host "To stop the load by hand:  docker stop $name"
Write-Host ''

try {
    if ($Watch) {
        $deadline = (Get-Date).AddSeconds($Seconds + 60)
        while ((Get-Date) -lt $deadline) {
            try {
                $current = Invoke-RestMethod "$api/api/predictions/current" -TimeoutSec 5
                $p = $current.prediction
                if ($null -ne $p) {
                    $cpu = ($p.metrics | Where-Object { $_.metric -eq 'cpu' })
                    $stamp = (Get-Date).ToString('HH:mm:ss')
                    Write-Host ("[{0}] overall risk {1,5:N1}  cpu risk {2,5:N1}  {3}" -f `
                        $stamp, $p.overall.risk, $cpu.risk, $p.overall.reason)
                }
            } catch {
                Write-Host "[$((Get-Date).ToString('HH:mm:ss'))] backend not answering: $($_.Exception.Message)" -ForegroundColor DarkYellow
            }
            Start-Sleep -Seconds 10
            if (-not (docker ps --filter "name=$name" --format '{{.Names}}')) {
                Write-Host 'Load finished.' -ForegroundColor Green
                break
            }
        }
    } else {
        docker wait $name | Out-Null
        Write-Host 'Load finished.' -ForegroundColor Green
    }
} finally {
    # Always clean up, including after Ctrl+C.
    if (docker ps --filter "name=$name" --format '{{.Names}}') {
        Write-Host "Stopping $name ..."
        docker stop $name 2>&1 | Out-Null
    }
}

Write-Host ''
Write-Host 'The load has stopped. The metrics were real; the work was not.' -ForegroundColor Yellow
