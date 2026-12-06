# Start the simulator (backend + built UI) on http://127.0.0.1:<Port> (loopback only).
# -DevOrigin http://127.0.0.1:5173  additionally allows the Vite dev server origin (frontend development).
# -HardwareConfig examples\hardware\02_legacy16_led_virtual.json  activates a saved hardware configuration at start.
# -AllowContainerLaunch  lets the Performance lab start constrained runs (ADR-0017; Docker optional for local runs).
# Ctrl+C stops the server cleanly (sessions, experiments, native host and physical transport are shut down).
param([int]$Port = 8765, [string[]]$DevOrigin = @(), [string]$HardwareConfig = "", [switch]$AllowContainerLaunch)
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = Join-Path $root "backend"
$cliArgs = @("-m", "medt_sim", "--port", "$Port")
foreach ($o in $DevOrigin) { $cliArgs += @("--dev-origin", $o) }
if ($HardwareConfig) { $cliArgs += @("--hardware-config", $HardwareConfig) }
if ($AllowContainerLaunch) { $cliArgs += @("--allow-container-launch") }
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $py)) { throw ".venv is missing: run scripts\setup_windows.ps1 first" }
& $py @cliArgs
