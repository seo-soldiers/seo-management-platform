<#
.SYNOPSIS
    Create the local virtual environment, install dependencies and configure .env.

.EXAMPLE
    .\scripts\setup-dev.ps1
    .\scripts\setup-dev.ps1 -Password "a-long-administrator-password"
#>
[CmdletBinding()]
param(
    [string]$Python = "python",
    [string]$Password,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path ".venv")) {
    Write-Host "Creating virtual environment..."
    & $Python -m venv .venv
}

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    throw "Virtual environment Python not found at $venvPython"
}

Write-Host "Installing dependencies..."
& $venvPython -m pip install --upgrade pip
& $venvPython -m pip install -r requirements-dev.txt

if (-not (Test-Path ".env") -or $Force) {
    Copy-Item ".env.example" ".env" -Force
    Write-Host "Created .env from .env.example"
}

if (-not $Password) {
    $secure = Read-Host "Choose the first administrator password (12+ characters)" -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        $Password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}
if ([string]::IsNullOrWhiteSpace($Password)) {
    throw "A password is required."
}

Write-Host "Generating SECRET_KEY and Argon2id password hash..."
$secret = (& $venvPython -m app.cli generate-secret).Trim()
$hash = (& $venvPython -m app.cli hash-password --password $Password).Trim()
if ($LASTEXITCODE -ne 0 -or -not $hash.StartsWith('$argon2id$')) {
    throw "Could not generate the password hash."
}

$lines = Get-Content ".env"
$lines = $lines | ForEach-Object {
    if ($_ -match '^SECRET_KEY=') { "SECRET_KEY=$secret" }
    elseif ($_ -match '^APP_LOGIN_PASSWORD_HASH=') { "APP_LOGIN_PASSWORD_HASH=$hash" }
    elseif ($_ -match '^APP_LOGIN_USERNAME=') { "APP_LOGIN_USERNAME=team" }
    else { $_ }
}
Set-Content -Path ".env" -Value $lines -Encoding utf8

New-Item -ItemType Directory -Force -Path "data\uploads", "data\exports" | Out-Null

Write-Host "Applying database migrations..."
& $venvPython -m alembic upgrade head

Write-Host ""
Write-Host "Setup complete." -ForegroundColor Green
Write-Host "  Username: team"
Write-Host "  Start:    .\scripts\run-dev.ps1"
Write-Host "  Open:     http://127.0.0.1:8000"
