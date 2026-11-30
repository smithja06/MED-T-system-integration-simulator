# MED-T System Integration Simulator - Windows setup (PowerShell 5.1+).
# Creates .venv, installs pinned Python deps, installs and builds the frontend.
#
# Usage (from the repository root):
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 [-Dev]
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -Python "C:\Program Files\Python314\python.exe"
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -Python py -PythonArgs "-3.14"
#
# Validated toolchain (2026-11-29): Python 3.14.2, Node 24.13 / npm 11.21. Other versions are not validated.
# Hard floors from dependency metadata: Python >= 3.12 (numpy 2.5.5); Node ^22.13 || ^24 || >= 26 (vitest + jsdom).
# A C++ compiler (g++) is NOT needed for Phase 2.x; it becomes a prerequisite in Phase 3 (native firmware host).
param(
    [switch]$Dev,                     # also install test tooling (pytest, Playwright browser)
    [string]$Python = "python",       # interpreter executable or full path (spaces are fine)
    [string[]]$PythonArgs = @()       # extra launcher args, e.g. -PythonArgs "-3.14" with -Python py
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root

function Invoke-Checked([string]$Label, [string]$Exe, [string[]]$Arguments) {
    Write-Host "==> $Label" -ForegroundColor Cyan
    & $Exe @Arguments   # argument array: no string re-parsing, paths with spaces are safe
    if ($LASTEXITCODE -ne 0) { throw "step failed: $Label (exit $LASTEXITCODE)" }
}

# --- Python version check (no Invoke-Expression) -------------------------------------------
$verText = & $Python @PythonArgs -c "import sys; print('%d.%d.%d' % sys.version_info[:3])"
if ($LASTEXITCODE -ne 0) { throw "could not run Python: $Python $PythonArgs" }
$ver = [version]$verText.Trim()
if ($ver -lt [version]"3.12.0") { throw "Python $ver is too old: numpy 2.5.5 requires >= 3.12 (validated: 3.14.2)" }
if ($ver.Major -ne 3 -or $ver.Minor -ne 14) { Write-Warning "Python $ver has not been validated (validated: 3.14.2)" }

if (-not (Test-Path -LiteralPath ".venv")) {
    Invoke-Checked "create .venv with Python $ver" $Python ($PythonArgs + @("-m", "venv", ".venv"))
}
$py = Join-Path $root ".venv\Scripts\python.exe"
Invoke-Checked "upgrade pip" $py @("-m", "pip", "install", "--upgrade", "pip", "--quiet")
$req = if ($Dev) { "requirements-dev.txt" } else { "requirements.txt" }
Invoke-Checked "install $req" $py @("-m", "pip", "install", "-r", $req, "--quiet")

# --- Node -------------------------------------------------------------------------------
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "npm not found. Install Node.js 24 LTS (validated) from https://nodejs.org and re-run."
}
$nodeVer = [version]((& node --version).TrimStart("v"))
$nodeOk = ($nodeVer.Major -eq 22 -and $nodeVer -ge [version]"22.13.0") -or $nodeVer.Major -eq 24 -or $nodeVer.Major -ge 26
if (-not $nodeOk) { throw "Node $nodeVer is not supported by the locked frontend tooling (need ^22.13 || ^24 || >=26; validated 24.13)" }
if ($nodeVer.Major -ne 24) { Write-Warning "Node $nodeVer has not been validated (validated: 24.13)" }

Push-Location -LiteralPath (Join-Path $root "frontend")
try {
    Invoke-Checked "npm ci" "npm" @("ci", "--no-audit", "--no-fund")
    Invoke-Checked "build frontend" "npm" @("run", "build")
    if ($Dev) { Invoke-Checked "install Playwright Chromium" "npx" @("playwright", "install", "chromium") }
} finally { Pop-Location }

Write-Host ""
Write-Host "Setup complete. Start the simulator with:" -ForegroundColor Green
Write-Host "  powershell -ExecutionPolicy Bypass -File scripts\run_windows.ps1"
Write-Host "then open http://127.0.0.1:8765"
