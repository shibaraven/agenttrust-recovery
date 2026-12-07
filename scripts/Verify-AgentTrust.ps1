#requires -Version 7.0
[CmdletBinding()]
param([ValidateSet('Https', 'Linux', 'All')][string]$Suite = 'All')
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $taskRoot
function Invoke-CheckedDocker {
    param([string[]]$DockerArgs, [string]$Log)
    if ($Log) {
        & docker @DockerArgs 2>&1 | Tee-Object -FilePath $Log | Out-Host
    } else {
        & docker @DockerArgs | Out-Host
    }
    if ($LASTEXITCODE -ne 0) { throw "Docker command failed with exit code $LASTEXITCODE." }
}
Invoke-CheckedDocker -DockerArgs @('info', '--format', '{{.ServerVersion}}')
$names = if ($Suite -eq 'All') { @('Https', 'Linux') } else { @($Suite) }
foreach ($name in $names) {
    $kind = if ($name -eq 'Https') { 'https' } else { 'linux-ci' }
    $project = 'agenttrust-' + $kind
    $compose = @('compose', '-p', $project, '-f', "deploy/agenttrust/$kind.compose.yaml")
    $evidenceDir = Join-Path $taskRoot "test-results/$kind"
    New-Item -ItemType Directory -Force -Path $evidenceDir | Out-Null
    $startedAt = [DateTimeOffset]::Now.ToString('o')
    $passed = $false
    # A failed setup must never leave an older HTTPS JUnit result looking current.
    if ($name -eq 'Https') {
        Remove-Item -LiteralPath (Join-Path $evidenceDir 'https-junit.xml') -ErrorAction SilentlyContinue
    }
    try {
        Invoke-CheckedDocker -DockerArgs ($compose + @('--profile', 'verify', 'build')) -Log (Join-Path $evidenceDir 'build.log')
        # Explicit services avoid starting the one-shot verifier with compose up.
        $services = if ($name -eq 'Https') { @('db', 'migrate', 'api', 'caddy') } else { @('db') }
        Invoke-CheckedDocker -DockerArgs ($compose + @('up', '-d', '--wait', '--wait-timeout', '120') + $services)
        Invoke-CheckedDocker -DockerArgs ($compose + @('run', '--rm', 'verify')) -Log (Join-Path $evidenceDir 'verification.log')
        if ($name -eq 'Https') {
            Invoke-CheckedDocker -DockerArgs ($compose + @('exec', '-T', 'caddy', 'caddy', 'version')) -Log (Join-Path $evidenceDir 'caddy-version.txt')
            Invoke-CheckedDocker -DockerArgs ($compose + @('exec', '-T', 'db', 'psql', '-U', 'postgres', '-Atc', 'SHOW server_version')) -Log (Join-Path $evidenceDir 'postgres-version.txt')
        }
        $passed = $true
    } finally {
        & docker @compose logs --no-color 2>&1 | Set-Content -Encoding utf8 (Join-Path $evidenceDir 'services.log')
        # Only these fixed disposable verification projects are removed.
        & docker @compose down --volumes | Out-Host
        @{
            suite = $name; passed = $passed; started_at = $startedAt
            finished_at = [DateTimeOffset]::Now.ToString('o')
            public_https = 'NOT_RUN'; real_llm = 'NOT_RUN'
        } | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $evidenceDir 'run.json')
    }
}
Write-Host "Verification passed. Evidence: $taskRoot/test-results/"
