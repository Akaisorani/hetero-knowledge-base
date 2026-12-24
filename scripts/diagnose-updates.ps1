# Windows PowerShell 5.1 / PowerShell 7. Checks only; no install or system changes.
param(
    [string]$Proxy,
    [string]$KbLink
)

$ErrorActionPreference = 'Stop'
$curl = Join-Path $env:SystemRoot 'System32\curl.exe'
$report = Join-Path (Get-Location) ("hkb-update-{0}.txt" -f (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))

function Write-UpdateResult([string]$Line) {
    $entry = [DateTime]::UtcNow.ToString('HH:mm:ss.fff') + 'Z ' + $Line
    Add-Content -LiteralPath $report -Value $entry -Encoding UTF8
    Write-Host $entry
}

$settings = Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
$route = 'direct'
$selected = $null
if ($Proxy) {
    $route = 'explicit'
    $selected = $Proxy
} elseif ($env:HTTPS_PROXY) {
    $route = 'https_proxy'
    $selected = $env:HTTPS_PROXY
} elseif ($env:HTTP_PROXY) {
    $route = 'http_proxy'
    $selected = $env:HTTP_PROXY
} elseif ($env:ALL_PROXY) {
    $route = 'all_proxy'
    $selected = $env:ALL_PROXY
} elseif ($settings.ProxyEnable -and $settings.ProxyServer) {
    $selected = $settings.ProxyServer
    if ($selected -match '=') {
        if ($selected -notmatch '(?:^|;)\s*https=([^;]+)') {
            throw 'No Windows HTTPS proxy entry. Specify -Proxy http://host:port for this check.'
        }
        $selected = $Matches[1].Trim()
    }
    $route = 'windows'
}
if ($selected) {
    if ($selected -notmatch '://') { $selected = 'http://' + $selected }
    if ($selected -notmatch '^http://(?:[a-zA-Z0-9._-]+|\[[a-fA-F0-9:]+\])(?::[0-9]{1,5})?/?$') {
        throw 'Use an HTTP proxy without credentials, e.g. -Proxy http://host:8080.'
    }
}
if ($KbLink) { $KbLink = (Resolve-Path -LiteralPath $KbLink).Path }

# Override the proxy only in the child. Let kb-link choose its own route unless explicitly set.
function Invoke-UpdateProbe([string]$Exe, [string]$Arguments, [int]$Seconds, [string]$CurlProxy) {
    $process = New-Object System.Diagnostics.Process
    $start = $process.StartInfo
    $start.FileName = $Exe
    $start.Arguments = $Arguments
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    if ($Proxy -or $CurlProxy) {
        $start.EnvironmentVariables['HTTPS_PROXY'] = $selected
    }
    try {
        [void]$process.Start()
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (!$process.WaitForExit($Seconds * 1000)) {
            $process.Kill()
            return @{Code='deadline'; Out=''; Err=''}
        }
        return @{Code=$process.ExitCode; Out=$stdout.Result; Err=$stderr.Result}
    } finally {
        $process.Dispose()
    }
}

function Test-UpdateEndpoint([string]$Name, [string]$Url, [switch]$Tls13) {
    $flags = ''
    if ($Tls13) { $flags = '--tlsv1.3 --tls-max 1.3' }
    # No curlrc, no redirects, no insecure flags. GitHub normally returns a 302.
    $format = 'connect=%{http_connect},http=%{http_code},tcp=%{time_connect},tls=%{time_appconnect},total=%{time_total}'
    $via = $selected
    if ($route -eq 'windows') {
        foreach ($exception in ($settings.ProxyOverride -split ';')) {
            if (([uri]$Url).Host -like $exception.Trim()) { $via = $null }
        }
    }
    $result = Invoke-UpdateProbe $curl "-q -sS --connect-timeout 9 --max-time 14 $flags -o NUL -w $format $Url" 18 $via
    $timing = $result.Out -replace '[^a-z0-9=.,]', ''
    $errors = [regex]::Matches($result.Err, '\b(?:(?:SEC|CERT|CRYPT|TRUST)_E_[A-Z_]+|0x[0-9a-fA-F]{8})\b')
    $reason = switch -Regex ($result.Err) {
        'failed to receive handshake' { 'no-handshake'; break }
        'Connection was reset' { 'reset'; break }
        'Could not resolve proxy' { 'proxy-DNS'; break }
        'timed out|timeout' { 'timeout'; break }
        'not supported' { 'unsupported'; break }
    }
    Write-UpdateResult ("curl {0} exit={1} {2} {3} {4}" -f $Name, $result.Code, $timing, $reason, ($errors.Value -join ' '))
}

$version = (& $curl -q --version | Select-Object -First 1) -split ' '
Write-UpdateResult ("date={0} Windows={1} PowerShell={2} curl={3} Schannel={4}" -f
    [DateTime]::UtcNow.ToString('yyyy-MM-dd'), [Environment]::OSVersion.Version, $PSVersionTable.PSVersion,
    $version[1], ($version -contains 'Schannel'))
Write-UpdateResult ("route={0} manual={1} no_proxy_set={2} windows_exceptions_set={3} pac_set={4}" -f
    $route, [bool]$settings.ProxyEnable, [bool]$env:NO_PROXY, [bool]$settings.ProxyOverride, [bool]$settings.AutoConfigURL)
$hkb = 'https://hkb.akaisora.tech/desktop/updates.json'
$github = 'https://github.com/Akaisorani/hetero-knowledge-base/releases/latest/download/updates.json'
Test-UpdateEndpoint 'baidu' 'https://www.baidu.com/'
Test-UpdateEndpoint 'github' $github
Test-UpdateEndpoint 'github-tls13' $github -Tls13
Test-UpdateEndpoint 'sas207' $hkb
Test-UpdateEndpoint 'sas207-tls13' $hkb -Tls13

if ($KbLink) {
    foreach ($source in 'sas207','github') {
        $result = Invoke-UpdateProbe $KbLink "update --check --verbose --source $source --json" 60
        Write-UpdateResult "kb-link $source exit=$($result.Code)"
        foreach ($line in ($result.Err -split '\r?\n')) {
            if ($line -cmatch '^HKB update (sas207|github) manifest [A-Za-z0-9_ ./=:-]{1,180}$') {
                Write-UpdateResult $line
            }
        }
    }
} else {
    Write-UpdateResult 'kb-link skipped. Use -KbLink with the patched executable for pinned TLS and signed manifest checks.'
}
Write-Host "Report: $report"
