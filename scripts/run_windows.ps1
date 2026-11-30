# Start the simulator (backend + built UI) on http://127.0.0.1:<Port> (loopback only).
# -DevOrigin http://127.0.0.1:5173  additionally allows the Vite dev server origin (frontend development).
param([int]$Port = 8765, [string[]]$DevOrigin = @())
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = Join-Path $root "backend"
$cliArgs = @("-m", "medt_sim", "--port", "$Port")
foreach ($o in $DevOrigin) { $cliArgs += @("--dev-origin", $o) }
& (Join-Path $root ".venv\Scripts\python.exe") @cliArgs
