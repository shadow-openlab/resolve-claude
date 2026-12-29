# Installs the bridge into Resolve's Scripts\Utility folder and creates a local .venv with the 'mcp' package.
# Run:  powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$dest = Join-Path $env:APPDATA "Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility"
New-Item -ItemType Directory -Force $dest | Out-Null
Copy-Item (Join-Path $root "bridge\resolve_bridge.py") (Join-Path $dest "resolve_bridge.py") -Force
Copy-Item (Join-Path $root "bridge\resolve_bridge_stop.py") (Join-Path $dest "resolve_bridge_stop.py") -Force
Write-Host "Bridge copied to $dest"

$venv = Join-Path $root ".venv"
if (-not (Test-Path $venv)) { python -m venv $venv }
& (Join-Path $venv "Scripts\python.exe") -m pip install --quiet "mcp<2"
Write-Host "Done. Register with Claude Code:"
Write-Host "  claude mcp add resolve-claude -- `"$venv\Scripts\python.exe`" `"$root\server\mcp_server.py`""
