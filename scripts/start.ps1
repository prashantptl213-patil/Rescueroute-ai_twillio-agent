<#
.SYNOPSIS
  Starts RescueRoute AI locally with Docker: PostgreSQL, Redis, the FastAPI backend and the Next.js frontend.

.DESCRIPTION
  1. Creates .env from .env.example if it does not exist.
  2. Fills DASHBOARD_TOKEN and CALLER_KEY_SECRET with random values when they are blank
     (written to .env only; never printed).
  3. Builds and starts the containers and waits until all four are healthy.

.EXAMPLE
  ./scripts/start.ps1          # start (or rebuild after a change)
  ./scripts/start.ps1 -Stop    # stop everything (data is kept)
  ./scripts/start.ps1 -Logs    # follow backend logs
#>
param([switch]$Stop, [switch]$Logs)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Write-Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  throw "Docker is not installed. Install Docker Desktop: https://www.docker.com/products/docker-desktop/"
}
docker info *> $null
if ($LASTEXITCODE -ne 0) { throw "Docker is not running. Start Docker Desktop and try again." }

if ($Stop) { docker compose down; exit $LASTEXITCODE }
if ($Logs) { docker compose logs -f backend; exit $LASTEXITCODE }

if (-not (Test-Path .env)) {
  Copy-Item .env.example .env
  Write-Step "Created .env from .env.example"
}

# Fill blank local secrets. Values go to .env only and are never printed.
$lines = [System.IO.File]::ReadAllLines((Join-Path $root ".env"))
$changed = $false
function New-Secret { $bytes = New-Object byte[] 32; [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes); ([Convert]::ToBase64String($bytes)).TrimEnd("=").Replace("+", "-").Replace("/", "_") }
foreach ($key in @("DASHBOARD_TOKEN", "CALLER_KEY_SECRET")) {
  for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match "^$key=\s*$") { $lines[$i] = "$key=$(New-Secret)"; $changed = $true; Write-Step "Generated $key (stored in .env)" }
  }
}
if ($changed) { [System.IO.File]::WriteAllLines((Join-Path $root ".env"), $lines, (New-Object System.Text.UTF8Encoding $false)) }

$hasKey = $lines | Where-Object { $_ -match "^GOOGLE_API_KEY=\S+" }
if (-not $hasKey) {
  Write-Host "WARNING: GOOGLE_API_KEY is empty in .env. The app starts, but the agent cannot talk until you add a key" -ForegroundColor Yellow
  Write-Host "         from https://aistudio.google.com/apikey and run this script again." -ForegroundColor Yellow
}

Write-Step "Building and starting containers (the first build takes a few minutes)"
docker compose up -d --build
if ($LASTEXITCODE -ne 0) { throw "docker compose failed; see the output above." }

Write-Step "Waiting for services to become healthy"
$deadline = (Get-Date).AddMinutes(5)
do {
  Start-Sleep -Seconds 3
  $health = docker compose ps --format "{{.Service}}={{.Health}}"
  $notReady = $health | Where-Object { $_ -notmatch "=healthy$" }
} while ($notReady -and (Get-Date) -lt $deadline)
if ($notReady) { docker compose ps; throw "Not healthy after 5 minutes: $($notReady -join ', '). Check: docker compose logs backend" }

Write-Host ""
Write-Host "RescueRoute AI is running." -ForegroundColor Green
Write-Host "  Website + browser call : http://localhost:3000"
Write-Host "  Operations dashboard   : http://localhost:3000/dashboard  (sign in with DASHBOARD_TOKEN from .env)"
Write-Host "  API reference          : http://localhost:8000/docs"
Write-Host "  Stop                   : ./scripts/start.ps1 -Stop"
