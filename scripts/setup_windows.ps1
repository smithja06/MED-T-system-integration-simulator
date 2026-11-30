# MED-T System Integration Simulator - Windows setup (PowerShell 5.1+).
# Creates .venv, installs pinned Python deps, installs and builds the frontend.
# Usage (from the repository root):  powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 [-Dev] [-Python py]
param(
    [switch]$Dev,                 # also install test tooling (pytest, Playwright browser)
    [string]$Python = "python"    # e.g. "py -3.12"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Invoke-Step($label, [scriptblock]$block) {
    Write-Host "==> $label" -ForegroundColor Cyan
    & $block
    if ($LASTEXITCODE -ne 0) { throw "step failed: $label (exit $LASTEXITCODE)" }
}

if (-not (Test-Path ".venv")) {
    Invoke-Step "create .venv with $Python" { Invoke-Expression "$Python -m venv .venv" }
}
$py = Join-Path $root ".venv\Scripts\python.exe"
Invoke-Step "upgrade pip" { & $py -m pip install --upgrade pip --quiet }
$req = if ($Dev) { "requirements-dev.txt" } else { "requirements.txt" }
Invoke-Step "install $req" { & $py -m pip install -r $req --quiet }

if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "npm not found. Install Node.js 20+ (https://nodejs.org) and re-run."
}
Push-Location frontend
try {
    Invoke-Step "npm ci" { npm ci --no-audit --no-fund }
    Invoke-Step "build frontend" { npm run build }
    if ($Dev) { Invoke-Step "install Playwright Chromium" { npx playwright install chromium } }
} finally { Pop-Location }

Write-Host ""
Write-Host "Setup complete. Start the simulator with:" -ForegroundColor Green
Write-Host "  `$env:PYTHONPATH='backend'; .\.venv\Scripts\python.exe -m medt_sim"
Write-Host "then open http://127.0.0.1:8765"
