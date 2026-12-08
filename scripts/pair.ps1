[CmdletBinding()]
param()
. (Join-Path $PSScriptRoot 'common.ps1')

function Get-EffectiveAuthMode {
    if ($env:OMNI_AUTH_MODE) { return $env:OMNI_AUTH_MODE.Trim().ToLowerInvariant() }
    foreach ($candidate in @((Join-Path $script:OmniRuntime 'deployment.env'), (Join-Path $script:OmniRoot '.env'))) {
        if (Test-Path -LiteralPath $candidate) {
            $line = @(Get-Content -LiteralPath $candidate | Where-Object { $_ -match '^\s*OMNI_AUTH_MODE\s*=' } | Select-Object -Last 1)
            if ($line.Count -eq 1) {
                return $line[0].Split('=', 2)[1].Trim().Trim('"').Trim("'").ToLowerInvariant()
            }
        }
    }
    return 'local_auto'
}

try {
    if ((Get-EffectiveAuthMode) -ne 'pairing') {
        Write-Host '当前已启用本机默认自动绑定（OMNI_AUTH_MODE=local_auto），无需配对码，直接在浏览器打开 http://127.0.0.1:8787 即可使用。'
        exit 0
    }
    Assert-OmniDocker
    Write-Host 'Creating a one-time local pairing code. Enter it in the browser; do not share it or include it in diagnostics.'
    Invoke-OmniCompose -Arguments @('exec', '-T', 'api', 'omniharness', 'auth-code')
} catch {
    Write-Error $_.Exception.Message -ErrorAction Continue
    exit 1
}
