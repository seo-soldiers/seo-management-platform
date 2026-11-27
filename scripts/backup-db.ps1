<#
.SYNOPSIS
    Back up the PostgreSQL database from the running Compose stack.
#>
[CmdletBinding()]
param(
    [string]$OutputDirectory = "backups"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path ".env")) { throw "Missing .env." }
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$target = Join-Path (Resolve-Path $OutputDirectory) "backlinks-$stamp.sql.gz"

# Write inside the container, then copy the bytes out, avoiding PowerShell
# text-encoding of a binary stream.
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" | gzip > /tmp/backlinks-backup.sql.gz'
docker compose cp "db:/tmp/backlinks-backup.sql.gz" $target
docker compose exec -T db rm -f /tmp/backlinks-backup.sql.gz

Write-Host "Backup written to $target" -ForegroundColor Green
Write-Host "Restore: docker compose exec -T db sh -c 'gunzip -c -' < backup.sql.gz | psql ..."
