# Start the simulator (backend + built UI) on http://127.0.0.1:8765
param([int]$Port = 8765)
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = Join-Path $root "backend"
& (Join-Path $root ".venv\Scripts\python.exe") -m medt_sim --port $Port
