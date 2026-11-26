<#
.SYNOPSIS
    Run the pytest suite.
#>
[CmdletBinding()]
param(
    [string]$Filter = "",
    [switch]$Verbose
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) { throw "Run .\scripts\setup-dev.ps1 first." }

$arguments = @("-m", "pytest", "tests")
if ($Filter) { $arguments += @("-k", $Filter) }
if ($Verbose) { $arguments += "-vv" } else { $arguments += "-q" }

& $venvPython @arguments
exit $LASTEXITCODE
