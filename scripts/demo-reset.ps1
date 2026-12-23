<#
.SYNOPSIS
    Clears ONLY the simulated demo data, so a demo can start again from a clean
    state. Shows what it would delete and asks for confirmation first.

.DESCRIPTION
    Run it from the project folder:

        .\scripts\demo-reset.ps1           # shows what would go, then asks
        .\scripts\demo-reset.ps1 -Preview  # only shows what would go

    DELETED (everything produced by the SIMULATED demo):
      * incidents on the demo-app containers (the SIMULATED FAULT) and
        "deployment" incidents (a failed rollback of the demo app)
      * remediation actions on the demo-app containers or the demo temp folder,
        and every remediation action for those incidents
      * every deployment and rollback (only the demo app can be deployed)
      * the audit events of those actions and deployments
      * the paused LangGraph workflows (checkpoints) of those rows
      * reports that include any of the above: the incident reports of those
        incidents, and every daily / custom report whose period overlaps them.
        A report is a summary of the database, so once rows are gone its
        numbers would no longer match; it can be generated again at any time.
      * the files in demo/scratch (the demo temp folder), except .gitkeep

    KEPT (real data):
      * metrics snapshots, host incidents (cpu, memory, disk), risk scores,
        predicted failures, the orchestrator's run log, the trained model
      * Prometheus and Grafana data, and every Docker volume

    It also stops the SIMULATED FAULT if it is running and makes v1 the live
    demo-app version again. The backend is stopped while the rows are deleted
    (one transaction) and started again afterwards.

.PARAMETER Preview
    Only show what would be deleted. Changes nothing.
#>

[CmdletBinding()]
param([switch]$Preview)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Read-DotEnv([string]$path) {
    $values = @{}
    if (Test-Path $path) {
        foreach ($line in Get-Content $path) {
            if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$') { $values[$Matches[1]] = $Matches[2] }
        }
    }
    return $values
}
function Get-Setting([hashtable]$envFile, [string]$name, [string]$default) {
    if ($envFile.ContainsKey($name) -and $envFile[$name] -ne '') { return $envFile[$name] }
    return $default
}

$envFile = Read-DotEnv (Join-Path $root '.env')
$prefix = Get-Setting $envFile 'COMPOSE_PROJECT_NAME' 'synagents'
$dbUser = Get-Setting $envFile 'POSTGRES_USER' 'synagents'
$dbName = Get-Setting $envFile 'POSTGRES_DB' 'synagents'
$backendPort = Get-Setting $envFile 'BACKEND_PORT' '8000'
$demoPorts = @((Get-Setting $envFile 'DEMO_APP_PORT' '8088'), (Get-Setting $envFile 'DEMO_V2_PORT' '8089'), (Get-Setting $envFile 'DEMO_V3_PORT' '8090'))

# The names go into SQL text, so allow only what a container name can contain.
if ($prefix -notmatch '^[a-z0-9][a-z0-9_-]*$') { throw "COMPOSE_PROJECT_NAME '$prefix' has unexpected characters." }
$demo = "'$prefix-demo-v1','$prefix-demo-v2','$prefix-demo-v3-broken','$prefix-demo-app'"

$null = docker info --format '{{.ServerVersion}}' 2>$null
if ($LASTEXITCODE -ne 0) { throw 'Docker is not running. Start Docker Desktop first.' }
$pg = (docker compose ps --format '{{.Service}} {{.State}}' 2>$null) | Where-Object { $_ -eq 'postgres running' }
if (-not $pg) { throw 'PostgreSQL is not running. Start the project first: docker compose up -d' }

# Which rows are simulated demo data. Used for the preview and for the delete.
$select = @"
CREATE TEMP TABLE r_inc AS SELECT id, opened_at, resolved_at FROM incidents
  WHERE target IN ($demo) OR metric = 'deployment';
CREATE TEMP TABLE r_act AS SELECT id, proposed_at, finished_at FROM remediation_actions
  WHERE target IN ($demo, 'demo-temp-folder')
     OR (source = 'incident' AND incident_id IN (SELECT id FROM r_inc));
CREATE TEMP TABLE r_dep AS SELECT id, requested_at, finished_at FROM deployments;
CREATE TEMP TABLE r_evt AS SELECT id, created_at FROM events
  WHERE source = 'deploy'
     OR (source = 'remediate' AND (details->>'action_id')::int IN (SELECT id FROM r_act));
CREATE TEMP TABLE r_span AS SELECT min(t0) AS t0, max(t1) AS t1 FROM (
        SELECT opened_at, coalesce(resolved_at, now()) FROM r_inc
  UNION ALL SELECT proposed_at, coalesce(finished_at, now()) FROM r_act
  UNION ALL SELECT requested_at, coalesce(finished_at, now()) FROM r_dep
  UNION ALL SELECT created_at, created_at FROM r_evt) AS x(t0, t1);
CREATE TEMP TABLE r_rep AS SELECT id FROM reports
  WHERE incident_id IN (SELECT id FROM r_inc)
     OR (type <> 'incident' AND EXISTS (
          SELECT 1 FROM r_span WHERE t0 IS NOT NULL
             AND reports.period_start <= t1 AND reports.period_end >= t0));
CREATE TEMP TABLE r_thr AS
        SELECT 'remediation-' || id AS t FROM r_act
  UNION SELECT 'deployment-' || id FROM r_dep;
"@

$counts = @"
BEGIN;
$select
SELECT 'incidents on the demo app', count(*) FROM r_inc
UNION ALL SELECT 'remediation actions', count(*) FROM r_act
UNION ALL SELECT 'deployments and rollbacks', count(*) FROM r_dep
UNION ALL SELECT 'audit events of those', count(*) FROM r_evt
UNION ALL SELECT 'reports that include them', count(*) FROM r_rep
UNION ALL SELECT 'paused workflows (checkpoints)', count(DISTINCT thread_id) FROM checkpoints WHERE thread_id IN (SELECT t FROM r_thr);
ROLLBACK;
"@

Write-Host 'SynAgents Orchestrator - demo reset' -ForegroundColor Cyan
Write-Host ''
Write-Host 'Would DELETE (simulated demo data only):' -ForegroundColor Yellow
$rows = $counts | docker compose exec -T postgres psql -U $dbUser -d $dbName -At -F '|' -v ON_ERROR_STOP=1 -q
if ($LASTEXITCODE -ne 0) { throw 'Could not read the database.' }
foreach ($row in $rows) {
    $name, $n = $row -split '\|'
    if ($name) { Write-Host ("  {0,6}  {1}" -f $n, $name) }
}
$scratch = @(Get-ChildItem (Join-Path $root 'demo\scratch') -File -ErrorAction SilentlyContinue | Where-Object { $_.Name -ne '.gitkeep' })
Write-Host ("  {0,6}  files in demo\scratch" -f $scratch.Count)
Write-Host ''
Write-Host 'KEPT: metrics, host incidents, risk scores, predicted failures, the run log, the model,' -ForegroundColor Green
Write-Host '      Prometheus and Grafana data, and every Docker volume.' -ForegroundColor Green
Write-Host 'ALSO: stops the SIMULATED FAULT and makes v1 the live demo-app version again.'
Write-Host ''

if ($Preview) {
    Write-Host 'Preview only: nothing was changed.'
    exit 0
}

$answer = Read-Host 'Type RESET (in capitals) to delete these rows, or anything else to cancel'
if ($answer -cne 'RESET') {
    Write-Host 'Cancelled. Nothing was changed.' -ForegroundColor Green
    exit 0
}

# 1. Stop the SIMULATED FAULT on whichever version runs it (ignore versions that are down).
foreach ($port in $demoPorts) {
    try { Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$port/fault/stop" -TimeoutSec 3 | Out-Null } catch { }
}

# 2. Stop the backend, so nothing writes while the rows are deleted.
Write-Host 'Stopping the backend for a moment...'
docker compose stop backend | Out-Null

$failed = $false
try {
    # 3. Delete, in ONE transaction: either everything goes or nothing does.
    $delete = @"
BEGIN;
$select
DELETE FROM checkpoint_writes WHERE thread_id IN (SELECT t FROM r_thr);
DELETE FROM checkpoint_blobs  WHERE thread_id IN (SELECT t FROM r_thr);
DELETE FROM checkpoints       WHERE thread_id IN (SELECT t FROM r_thr);
DELETE FROM reports             WHERE id IN (SELECT id FROM r_rep);
DELETE FROM events              WHERE id IN (SELECT id FROM r_evt)
                                   OR (source = 'report' AND (details->>'report_id')::int IN (SELECT id FROM r_rep));
DELETE FROM deployments         WHERE id IN (SELECT id FROM r_dep);
DELETE FROM remediation_actions WHERE id IN (SELECT id FROM r_act);
DELETE FROM incidents           WHERE id IN (SELECT id FROM r_inc);
COMMIT;
"@
    $delete | docker compose exec -T postgres psql -U $dbUser -d $dbName -q -v ON_ERROR_STOP=1 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'The delete failed; the transaction was rolled back, so nothing was deleted.' }
    Write-Host 'Deleted the simulated demo data.' -ForegroundColor Green

    # 4. v1 live, the other versions stopped (never deleted).
    docker stop "$prefix-demo-v2" "$prefix-demo-v3-broken" 2>$null | Out-Null
    docker start "$prefix-demo-v1" | Out-Null
    Write-Host 'Demo app: v1 is live; v2 and v3-broken are stopped.'

    # 5. The demo temp folder.
    $scratch | Remove-Item -Force
    if ($scratch.Count) { Write-Host "Removed $($scratch.Count) file(s) from demo\scratch." }
} catch {
    $failed = $true
    Write-Host "FAILED: $($_.Exception.Message)" -ForegroundColor Red
} finally {
    # 6. Always start the backend again, even after a failure.
    docker compose start backend | Out-Null
}

Write-Host 'Waiting for the backend...'
$ready = $false
for ($i = 0; $i -lt 30 -and -not $ready; $i++) {
    Start-Sleep 2
    try { Invoke-RestMethod "http://127.0.0.1:$backendPort/api/health" -TimeoutSec 3 | Out-Null; $ready = $true } catch { }
}
if ($ready) { Write-Host 'The backend is back.' -ForegroundColor Green }
else { Write-Host 'The backend did not answer within 60 s: docker compose logs backend' -ForegroundColor Red }

if ($failed) { exit 1 }
Write-Host ''
Write-Host 'Done. Check everything with: .\scripts\demo-check.ps1'
