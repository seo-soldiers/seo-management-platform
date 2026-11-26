<#
.SYNOPSIS
    Run the development server with auto-reload.
#>
[CmdletBinding()]
param(
    [int]$Port = 8000,
    [string]$HostAddress = "127.0.0.1",
    [switch]$NoReload
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    throw "Run .\scripts\setup-dev.ps1 first."
}
if (-not (Test-Path ".env")) {
    throw "Missing .env. Run .\scripts\setup-dev.ps1 or copy .env.example."
}

New-Item -ItemType Directory -Force -Path "data\uploads", "data\exports" | Out-Null

$arguments = @(
    "-m", "uvicorn", "app.main:app",
    "--host", $HostAddress,
    "--port", "$Port"
)
if (-not $NoReload) { $arguments += "--reload" }

Write-Host "Starting Backlinks Checker at http://${HostAddress}:$Port" -ForegroundColor Green
& $venvPython @arguments
