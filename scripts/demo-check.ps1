<#
.SYNOPSIS
    Checks that every part of SynAgents Orchestrator is healthy before a demo.

.DESCRIPTION
    Read-only: it changes nothing. Run it from the project folder:

        .\scripts\demo-check.ps1

    It reads the ports from .env, then checks, in order:
      1. Docker Desktop is running and .env exists (and APPROVER_TOKEN is set)
      2. every container is up (and healthy, where Docker checks health)
      3. the dashboard, the API, Prometheus and Grafana answer
      4. the API's own health check: Prometheus, Node Exporter, PostgreSQL
      5. the orchestrator ran in the last minute, through all its steps
      6. exactly one demo-app version runs, and Prometheus scrapes it
      7. what could block the demo: open critical incidents, a high predicted
         risk (deployments are refused at DEPLOY_MAX_RISK), pending approvals
      8. the socket proxy still refuses what it must (creating a container)

    PASS = fine. WARN = the demo works, but read the line. FAIL = fix it first.
    The exit code is the number of FAILs (0 = ready).

.EXAMPLE
    .\scripts\demo-check.ps1
#>

[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$script:fails = 0
$script:warns = 0

function Show-Result([string]$level, [string]$text, [string]$hint = '') {
    $colour = @{ PASS = 'Green'; WARN = 'Yellow'; FAIL = 'Red'; INFO = 'Gray' }[$level]
    Write-Host ("{0,-5} " -f $level) -ForegroundColor $colour -NoNewline
    Write-Host $text
    if ($hint) { Write-Host "      -> $hint" -ForegroundColor DarkGray }
    if ($level -eq 'FAIL') { $script:fails++ }
    if ($level -eq 'WARN') { $script:warns++ }
}

function Show-Section([string]$title) {
    Write-Host ''
    Write-Host $title -ForegroundColor Cyan
}

# Reads KEY=VALUE lines of .env (comments and blank lines are skipped).
function Read-DotEnv([string]$path) {
    $values = @{}
    if (Test-Path $path) {
        foreach ($line in Get-Content $path) {
            if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$') {
                $values[$Matches[1]] = $Matches[2]
            }
        }
    }
    return $values
}

function Get-Setting([hashtable]$envFile, [string]$name, [string]$default) {
    if ($envFile.ContainsKey($name) -and $envFile[$name] -ne '') { return $envFile[$name] }
    return $default
}

# GET a URL; returns the parsed JSON, or $null and the reason.
function Get-Json([string]$url) {
    try {
        return @{ ok = $true; body = Invoke-RestMethod -Uri $url -TimeoutSec 10 -UseBasicParsing }
    } catch {
        $message = $_.Exception.Message
        if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
            try { $message = ($_.ErrorDetails.Message | ConvertFrom-Json).error.message } catch { }
        }
        return @{ ok = $false; error = $message }
    }
}

Write-Host 'SynAgents Orchestrator - demo check' -ForegroundColor Cyan
Write-Host "Project folder: $root"

# --- 1. Docker and settings ---------------------------------------------------------
Show-Section '1. Docker and settings'
$null = docker info --format '{{.ServerVersion}}' 2>$null
if ($LASTEXITCODE -ne 0) {
    Show-Result FAIL 'Docker is not running.' 'Start Docker Desktop and wait until it says "Engine running".'
    Write-Host ''
    Write-Host 'Stopped: nothing else can be checked without Docker.' -ForegroundColor Red
    exit 1
}
Show-Result PASS 'Docker is running.'

$envFile = Read-DotEnv (Join-Path $root '.env')
if (Test-Path (Join-Path $root '.env')) {
    Show-Result PASS '.env exists.'
} else {
    Show-Result WARN '.env is missing, so every setting uses its default.' 'copy .env.example .env'
}
if ((Get-Setting $envFile 'APPROVER_TOKEN' '') -ne '') {
    Show-Result PASS 'APPROVER_TOKEN is set, so approvals work.'
} else {
    Show-Result FAIL 'APPROVER_TOKEN is empty: nothing can be approved, so the demo cannot show a fix or a deployment.' 'See APPROVER_TOKEN in .env.example, then: docker compose up -d backend'
}

$frontendPort = Get-Setting $envFile 'FRONTEND_PORT' '5173'
$backendPort = Get-Setting $envFile 'BACKEND_PORT' '8000'
$prometheusPort = Get-Setting $envFile 'PROMETHEUS_PORT' '9090'
$grafanaPort = Get-Setting $envFile 'GRAFANA_PORT' '3000'
$maxRisk = [double](Get-Setting $envFile 'DEPLOY_MAX_RISK' '60')
$interval = [int](Get-Setting $envFile 'POLL_INTERVAL_SECONDS' '15')
$api = "http://127.0.0.1:$backendPort"

# --- 2. Containers ----------------------------------------------------------------
Show-Section '2. Containers (docker compose ps)'
$lines = docker compose ps -a --format '{{.Service}}|{{.State}}|{{.Health}}|{{.Name}}' 2>$null
$containers = @{}
foreach ($line in $lines) {
    $parts = $line -split '\|'
    if ($parts.Count -ge 4) { $containers[$parts[0]] = @{ state = $parts[1]; health = $parts[2]; name = $parts[3] } }
}
$needed = 'frontend', 'backend', 'postgres', 'prometheus', 'grafana', 'node-exporter', 'socket-proxy'
foreach ($service in $needed) {
    $c = $containers[$service]
    if (-not $c) {
        Show-Result FAIL "$service does not exist." 'docker compose up -d --build'
    } elseif ($c.state -ne 'running') {
        Show-Result FAIL "$service is $($c.state)." "docker compose up -d $service   (why: docker compose logs $service)"
    } elseif ($c.health -and $c.health -ne 'healthy') {
        Show-Result WARN "$service is running but $($c.health)." "Wait 30 s and run this again; if it stays so: docker compose logs $service"
    } else {
        $extra = if ($c.health) { ', healthy' } else { '' }
        Show-Result PASS "$service is running$extra."
    }
}
$demoRunning = @('demo-v1', 'demo-v2', 'demo-v3-broken' | Where-Object { $containers[$_] -and $containers[$_].state -eq 'running' })
$demoMissing = @('demo-v1', 'demo-v2', 'demo-v3-broken' | Where-Object { -not $containers[$_] })
if ($demoMissing.Count -gt 0) {
    Show-Result FAIL "Demo containers missing: $($demoMissing -join ', ')." 'docker compose up -d --build'
} else {
    Show-Result PASS 'All three demo-app versions exist (v1, v2, v3-broken).'
}

# --- 3. Addresses ------------------------------------------------------------------
Show-Section '3. Addresses'
foreach ($site in @(
        @{ name = 'Dashboard'; url = "http://127.0.0.1:$frontendPort/" },
        @{ name = 'API (through the dashboard)'; url = "http://127.0.0.1:$frontendPort/api/health" },
        @{ name = 'API'; url = "$api/api/health" },
        @{ name = 'Prometheus'; url = "http://127.0.0.1:$prometheusPort/-/ready" },
        @{ name = 'Grafana'; url = "http://127.0.0.1:$grafanaPort/api/health" })) {
    try {
        $r = Invoke-WebRequest -Uri $site.url -TimeoutSec 10 -UseBasicParsing
        Show-Result PASS ("{0} answers: {1}" -f $site.name, ($site.url -replace '127.0.0.1', 'localhost'))
    } catch {
        Show-Result FAIL ("{0} does not answer at {1}: {2}" -f $site.name, $site.url, $_.Exception.Message) 'docker compose ps   and   docker compose logs <service>'
    }
}

# --- 4. The API's own health check -----------------------------------------------------
Show-Section '4. Health as the backend sees it (/api/health)'
$health = Get-Json "$api/api/health"
if (-not $health.ok) {
    Show-Result FAIL "The backend's health check did not answer: $($health.error)" 'docker compose logs backend'
} else {
    foreach ($part in 'prometheus', 'node_exporter', 'database') {
        $p = $health.body.$part
        if ($p.status -eq 'up') { Show-Result PASS "$part`: $($p.message)" }
        else { Show-Result FAIL "$part`: $($p.message)" $p.hint }
    }
}

# --- 5. Orchestrator ----------------------------------------------------------------
Show-Section '5. Orchestrator'
$status = Get-Json "$api/api/orchestrator/status"
if (-not $status.ok) {
    Show-Result FAIL "Orchestrator status did not answer: $($status.error)"
} else {
    $s = $status.body
    if ($s.scheduler.enabled) { Show-Result PASS "Runs automatically every $($s.scheduler.interval_seconds) s." }
    else { Show-Result WARN 'Automatic runs are switched off (ORCHESTRATOR_SCHEDULER_ENABLED=false).' 'Use "Run orchestrator now" during the demo.' }
    $last = $s.last_run
    if (-not $last) {
        Show-Result FAIL 'The orchestrator has not run yet.' 'Wait 15 seconds after starting, then run this again.'
    } else {
        $age = ((Get-Date).ToUniversalTime() - ([datetime]$last.finished_at).ToUniversalTime()).TotalSeconds
        $path = ($last.path -join ' > ')
        if ($last.status -ne 'completed') {
            Show-Result FAIL "The last run failed: $($last.error.message)" $last.error.hint
        } elseif ($s.scheduler.enabled -and $age -gt (4 * $interval + 10)) {
            Show-Result WARN ("The last run finished {0:N0} s ago (expected every {1} s)." -f $age, $interval) 'docker compose logs backend'
        } else {
            Show-Result PASS ("Last run {0:N0} s ago: {1}" -f $age, $path)
        }
        if ($last.monitoring_ok -eq $false) { Show-Result FAIL "The last run had no metrics: $($last.monitoring_error.message)" }
    }
    $graph = Get-Json "$api/api/orchestrator/graph"
    if ($graph.ok) {
        $agents = @($graph.body.nodes | Where-Object { $_.id -in 'monitor', 'predict', 'remediate', 'deploy', 'report' -and $_.implemented })
        if ($agents.Count -eq 5) { Show-Result PASS 'All 5 agents are in the LangGraph graph: Monitoring, Predictive, Remediation, Deployment, Reporting.' }
        else { Show-Result FAIL "Only $($agents.Count) of the 5 agents are in the graph." }
    }
}

# --- 6. Demo app --------------------------------------------------------------------
Show-Section '6. Demo app'
$versions = Get-Json "$api/api/deployments/versions"
if (-not $versions.ok) {
    Show-Result FAIL "Deployment status did not answer: $($versions.error)"
} else {
    $v = $versions.body
    if ($v.docker_error) {
        Show-Result FAIL "The backend cannot reach Docker: $($v.docker_error.message)" $v.docker_error.hint
    } elseif (@($v.running_versions).Count -eq 1) {
        $live = $v.versions | Where-Object { $_.live }
        Show-Result PASS "Exactly one version is live: $($v.live_version) at $($live.url)"
        if ($v.live_version -ne 'v1') {
            Show-Result WARN "The live version is $($v.live_version), not v1. The demo script starts from v1." 'Deployments tab: deploy v1 (or run scripts\demo-reset.ps1).'
        }
    } else {
        Show-Result WARN ("{0} versions are running ({1}). The backend stops the extra ones within about 10 s." -f @($v.running_versions).Count, (@($v.running_versions) -join ', ')) 'Run this check again in 15 seconds.'
    }
    $notBuilt = @($v.versions | Where-Object { $_.image_built -eq $false } | ForEach-Object { $_.version })
    if ($notBuilt.Count -gt 0) { Show-Result FAIL "Images not built: $($notBuilt -join ', ')" 'docker compose up -d --build' }
}
$targets = Get-Json "http://127.0.0.1:$prometheusPort/api/v1/targets"
if ($targets.ok) {
    foreach ($t in $targets.body.data.activeTargets) {
        $label = if ($t.labels.container) { "$($t.labels.job) $($t.labels.container)" } else { $t.labels.job }
        if ($t.health -eq 'up') { Show-Result PASS "Prometheus scrapes $label." }
        elseif ($t.labels.job -eq 'containers') { Show-Result INFO "Prometheus target $label is down (normal for a stopped version)." }
        else { Show-Result FAIL "Prometheus cannot scrape $label`: $($t.lastError)" }
    }
}

# --- 7. What could block the demo ----------------------------------------------------
Show-Section '7. Things that could block the demo'
$open = Get-Json "$api/api/incidents?status=open"
if ($open.ok) {
    $critical = @($open.body.incidents | Where-Object { $_.severity -eq 'critical' })
    if ($critical.Count -eq 0) { Show-Result PASS 'No open critical incident.' }
    else {
        $list = ($critical | ForEach-Object { "#$($_.id) $($_.metric) $($_.target)" }) -join '; '
        Show-Result WARN "Open critical incident(s): $list. Deployments are refused until they close." 'If the SIMULATED FAULT is still on, press "Stop" on the demo-app page.'
    }
}
$pred = Get-Json "$api/api/predictions/current"
if ($pred.ok) {
    if (-not $pred.body.prediction) {
        Show-Result WARN "No risk score yet: $($pred.body.message)" 'Deployments are refused while the risk is unknown. Wait one orchestrator run.'
    } else {
        $risk = [double]$pred.body.prediction.overall.risk
        if ($risk -lt $maxRisk) { Show-Result PASS ("Predicted risk {0:N0}/100 is below DEPLOY_MAX_RISK {1:N0}." -f $risk, $maxRisk) }
        else { Show-Result WARN ("Predicted risk {0:N0}/100 is at or above DEPLOY_MAX_RISK {1:N0}, so deployments are refused now. {2}" -f $risk, $maxRisk, $pred.body.prediction.overall.reason) 'Usually a short-lived rising trend right after "docker compose up". Start the stack 15 minutes before the demo.' }
    }
}
# An open predicted failure sends every run to the Remediation Agent, so a
# deployment request is refused until it closes (risk below 50 for 3 runs).
$predicted = Get-Json "$api/api/predicted-incidents?status=open"
if ($predicted.ok) {
    $openPredicted = @($predicted.body.predicted_incidents)
    if ($openPredicted.Count -eq 0) { Show-Result PASS 'No open predicted failure.' }
    else {
        $list = ($openPredicted | ForEach-Object { "#$($_.id) $($_.metric) (risk $([math]::Round($_.risk)))" }) -join '; '
        Show-Result WARN "Open predicted failure(s): $list. Until they close, deployment requests are refused." 'They close by themselves when the risk stays below 50 for 3 runs (about 45 s). A CPU-heavy rebuild often opens one: wait a few minutes.'
    }
}
$model = Get-Json "$api/api/model/info"
if ($model.ok) {
    if ($model.body.trained) { Show-Result PASS "Predictive model $($model.body.version) is trained." }
    else { Show-Result INFO "No model trained yet: $($model.body.message) Thresholds and trends still work; say so in the demo." }
}
$pending = Get-Json "$api/api/remediation/pending"
if ($pending.ok -and @($pending.body.pending).Count -gt 0) {
    Show-Result WARN "$(@($pending.body.pending).Count) remediation proposal(s) wait for approval from before the demo." 'Remediation tab: reject them, or run scripts\demo-reset.ps1.'
}
if ($versions.ok -and $versions.body.active) {
    Show-Result WARN "Deployment #$($versions.body.active.id) is still $($versions.body.active.status)." 'Deployments tab: approve or reject it first.'
}

# --- 8. Safety -----------------------------------------------------------------------
Show-Section '8. Safety'
$probe = "import urllib.request as u`ntry:`n    u.urlopen(u.Request('http://socket-proxy:2375/containers/create', data=b'{}', method='POST'), timeout=5); print('ALLOWED')`nexcept Exception as e:`n    print(getattr(e, 'code', e))"
$answer = ($probe | docker compose exec -T backend python - 2>$null | Select-Object -Last 1)
if ("$answer" -eq '403') { Show-Result PASS 'The socket proxy refuses "create a container" (HTTP 403), as it must.' }
else { Show-Result FAIL "The socket proxy did not refuse a container create: $answer" 'Check the socket-proxy settings in docker-compose.yml (POST: 0).' }
$mounts = docker inspect ((docker compose ps -q backend) | Select-Object -First 1) --format '{{range .Mounts}}{{.Source}} {{end}}' 2>$null
if ("$mounts" -match 'docker\.sock') { Show-Result FAIL 'The backend container has the Docker socket mounted.' }
else { Show-Result PASS 'The backend has no Docker socket; it reaches Docker only through the proxy.' }

# --- Summary ---------------------------------------------------------------------------
Write-Host ''
if ($script:fails -eq 0) {
    Write-Host ("READY FOR THE DEMO ({0} warning(s))" -f $script:warns) -ForegroundColor Green
    Write-Host "Dashboard: http://localhost:$frontendPort"
} else {
    Write-Host ("NOT READY: {0} problem(s), {1} warning(s). Fix the FAIL lines above." -f $script:fails, $script:warns) -ForegroundColor Red
}
exit $script:fails
