<#
.SYNOPSIS
    Start an RQ worker (production mode or local Redis testing).
#>
[CmdletBinding()]
param(
    [string]$Queue = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) { throw "Run .\scripts\setup-dev.ps1 first." }

$settingsJson = & $venvPython -c "import json; from app.config import get_settings; s=get_settings(); print(json.dumps({'redis': s.redis_url, 'queue': s.queue_name, 'mode': s.job_mode}))"
$settings = $settingsJson | ConvertFrom-Json

if ($settings.mode -ne "rq") {
    Write-Warning "JOB_MODE is '$($settings.mode)'. Set JOB_MODE=rq and a REDIS_URL to use this worker."
}
if (-not $settings.redis) {
    throw "REDIS_URL is not configured in .env."
}

$queueName = if ($Queue) { $Queue } else { $settings.queue }
$rqExe = Join-Path $root ".venv\Scripts\rq.exe"
if (-not (Test-Path $rqExe)) { throw "rq executable not found. Reinstall requirements." }

Write-Host "Starting RQ worker on queue '$queueName'..." -ForegroundColor Green
& $rqExe worker --url $settings.redis $queueName
