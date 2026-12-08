# Phase 0 smoke test (Windows PowerShell). Run from the repository root after:
#   docker compose up -d --build
param(
    [string]$Backend = "http://localhost:8000",
    [string]$Frontend = "http://localhost:3000"
)
$ErrorActionPreference = "Stop"
$failed = 0

function Test-Step([string]$Name, [scriptblock]$Check) {
    try {
        & $Check
        Write-Host "PASS  $Name" -ForegroundColor Green
    } catch {
        Write-Host "FAIL  $Name - $($_.Exception.Message)" -ForegroundColor Red
        $script:failed++
    }
}

Test-Step "backend /health returns ok" {
    $r = Invoke-RestMethod "$Backend/health" -TimeoutSec 5
    if ($r.status -ne "ok") { throw "status=$($r.status)" }
}
Test-Step "backend /health/ready: postgres and redis up" {
    $r = Invoke-RestMethod "$Backend/health/ready" -TimeoutSec 10
    if ($r.checks.postgres.status -ne "up") { throw "postgres=$($r.checks.postgres.status)" }
    if ($r.checks.redis.status -ne "up") { throw "redis=$($r.checks.redis.status)" }
}
Test-Step "environment validates" {
    Push-Location backend
    try {
        $python = if (Test-Path .venv\Scripts\python.exe) { ".venv\Scripts\python.exe" } else { "python" }
        & $python -m scripts.check_env | Out-Host
        if ($LASTEXITCODE -ne 0) { throw "check_env exit code $LASTEXITCODE" }
    } finally { Pop-Location }
}
Test-Step "frontend responds" {
    $r = Invoke-WebRequest "$Frontend/" -TimeoutSec 10 -UseBasicParsing
    if ($r.StatusCode -ne 200) { throw "HTTP $($r.StatusCode)" }
}
Test-Step "docker services healthy" {
    $unhealthy = docker compose ps --format "{{.Service}} {{.Status}}" | Where-Object { $_ -notmatch "\(healthy\)" }
    if ($unhealthy) { throw "not healthy: $unhealthy" }
}

if ($failed -gt 0) { Write-Host "$failed check(s) failed" -ForegroundColor Red; exit 1 }
Write-Host "All Phase 0 checks passed" -ForegroundColor Green
