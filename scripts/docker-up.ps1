<#
.SYNOPSIS
    Build and start the production Docker Compose stack.
#>
[CmdletBinding()]
param([switch]$Build)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path ".env")) {
    throw "Missing .env. Copy .env.production.example to .env and edit the secrets first."
}
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker is not installed or not on PATH."
}

if ($Build) {
    docker compose build
}
docker compose up -d
docker compose ps
