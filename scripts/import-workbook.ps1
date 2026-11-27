<#
.SYNOPSIS
    Import an XLSX/CSV workbook from the command line.

.EXAMPLE
    .\scripts\import-workbook.ps1 -Path "October Backlinks.xlsx" -DryRun
    .\scripts\import-workbook.ps1 -Path "October Backlinks.xlsx"
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Path,
    [int]$PlacementsPerTarget = 3,
    [ValidateSet("flag", "skip", "update")][string]$DuplicateMode = "flag",
    [switch]$DryRun,
    [switch]$AllowReimport,
    [switch]$NoPlacements
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) { throw "Run .\scripts\setup-dev.ps1 first." }
if (-not (Test-Path $Path)) { throw "Workbook not found: $Path" }

$arguments = @(
    "-m", "app.cli", "import-workbook", $Path,
    "--placements-per-target", "$PlacementsPerTarget",
    "--duplicate-mode", $DuplicateMode
)
if ($DryRun) { $arguments += "--dry-run" }
if ($AllowReimport) { $arguments += "--allow-reimport" }
if ($NoPlacements) { $arguments += "--no-placements" }

& $venvPython @arguments
exit $LASTEXITCODE
