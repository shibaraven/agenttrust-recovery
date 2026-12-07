#requires -Version 7.0
[CmdletBinding()]
param([switch]$Json)
$ErrorActionPreference = 'Stop'
$checks = foreach ($target in @(
    @{ name = 'primary'; url = 'http://127.0.0.1:8700/health/ready' },
    @{ name = 'site'; url = 'http://127.0.0.1:8700/agents/agent-manifest.json' },
    @{ name = 'peer'; url = 'http://localhost:8701/agent-manifest.json' }
)) {
    try {
        $body = Invoke-RestMethod -Uri $target.url -TimeoutSec 5
        $ok = if ($target.name -eq 'primary') {
            $body.status -eq 'ready' -and $body.db -eq 'primary' -and $body.bundle_compatible
        } elseif ($target.name -eq 'site') {
            'agenttrust_recovery' -in $body.networks.name -and $body.actions.registryVersion -eq 'agenttrust-actions-1.2.0'
        } else { 'consumables_directory' -in $body.networks.name }
        [pscustomobject]@{ name = $target.name; url = $target.url; healthy = [bool]$ok; error = $null }
    } catch {
        [pscustomobject]@{ name = $target.name; url = $target.url; healthy = $false; error = $_.Exception.Message }
    }
}
$result = [pscustomobject]@{
    checked_at = [DateTimeOffset]::Now.ToString('o')
    healthy = @($checks | Where-Object { -not $_.healthy }).Count -eq 0
    checks = @($checks)
}
if ($Json) { $result | ConvertTo-Json -Depth 5 } else { $result }
