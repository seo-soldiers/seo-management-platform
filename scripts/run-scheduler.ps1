<#
.SYNOPSIS
    Run the scan scheduler. Use -Once to perform a single due-scan pass.
#>
[CmdletBinding()]
param([switch]$Once)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) { throw "Run .\scripts\setup-dev.ps1 first." }

$arguments = @("-m", "app.cli", "scheduler")
if ($Once) { $arguments += "--once" }

& $venvPython @arguments
