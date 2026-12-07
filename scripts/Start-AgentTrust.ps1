#requires -Version 7.0
[CmdletBinding()]
param([switch]$OpenBrowser)
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $taskRoot
try {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'Docker Desktop is required.' }
    & docker info --format '{{.ServerVersion}}' | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'Start Docker Desktop, then run this command again.' }
    & docker compose -p agenttrust-dev -f deploy/agenttrust/dev.compose.yaml up -d --build --wait --wait-timeout 120
    if ($LASTEXITCODE -ne 0) { throw 'Startup failed. Inspect: docker compose -p agenttrust-dev -f deploy/agenttrust/dev.compose.yaml logs' }
    $status = & (Join-Path $PSScriptRoot 'Get-AgentTrustStatus.ps1')
    $status | Format-List | Out-Host
    if (-not $status.healthy) { throw 'Services started, but the readiness checks failed.' }
    Write-Host 'AgentTrust: http://127.0.0.1:8700/'
    Write-Host 'Directory:  http://localhost:8701/'
    Write-Host 'Demo data survives Stop-AgentTrust.ps1. No AI key is needed for the workbench buttons.'
    if ($OpenBrowser) { Start-Process 'http://127.0.0.1:8700/' }
} finally {
    Pop-Location
}
