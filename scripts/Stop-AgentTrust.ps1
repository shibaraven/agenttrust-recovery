#requires -Version 7.0
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $taskRoot
try {
    # Intentionally keep the named devdata volume and all saved sandbox operations.
    & docker compose -p agenttrust-dev -f deploy/agenttrust/dev.compose.yaml down
    if ($LASTEXITCODE -ne 0) { throw 'AgentTrust did not stop cleanly.' }
    Write-Host 'AgentTrust stopped. Saved sandbox data is preserved.'
} finally {
    Pop-Location
}
