[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$script:activeBackend = $null
$script:databyteKey = $env:DATABYTE_API_KEY
$script:question = "What is the capital city of France? Reply in one short sentence."
$script:repoRoot = Split-Path -Parent $PSScriptRoot

if ([string]::IsNullOrWhiteSpace($script:databyteKey)) {
    Write-Output "DATABYTE_API_KEY is not set in this terminal. Set it before running this script."
    exit 2
}

function Get-FreePort {
    $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, 0)
    $listener.Start()
    $port = ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port
    $listener.Stop()
    return $port
}

function Start-TestBackend {
    param(
        [Parameter(Mandatory = $true)]
        [bool]$IncludeDatabyteKey
    )

    $python = Get-Command python -ErrorAction Stop | Select-Object -First 1
    $backendPort = Get-FreePort
    do {
        $proxyPort = Get-FreePort
    } while ($proxyPort -eq $backendPort)
    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = $python.Source
    $startInfo.Arguments = "-m uvicorn backend.main:app --host 127.0.0.1 --port $backendPort --log-level info --no-access-log"
    $startInfo.WorkingDirectory = $script:repoRoot
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true

    $childEnv = $startInfo.EnvironmentVariables
    $childEnv["AI_PRIMARY_PROVIDER"] = "groq"
    $childEnv["AI_FALLBACK_ENABLED"] = "true"
    $childEnv["AI_DATABYTE_TRAFFIC_PERCENT"] = "0"
    $childEnv["PYTHONDONTWRITEBYTECODE"] = "1"
    $childEnv["GROQ_API_KEY"] = "network-outage-test-" + [Guid]::NewGuid().ToString("N")

    if ($IncludeDatabyteKey) {
        $childEnv["DATABYTE_API_KEY"] = $script:databyteKey
    }
    else {
        # An empty process value prevents python-dotenv from filling it from .env.
        $childEnv["DATABYTE_API_KEY"] = ""
    }

    # Route outbound HTTPS through an unused localhost port. Databyte is bypassed.
    $deadProxy = "http://127.0.0.1:$proxyPort"
    $noProxy = "127.0.0.1,localhost,ai.databyte.co.id,.databyte.co.id"
    $childEnv["HTTP_PROXY"] = $deadProxy
    $childEnv["HTTPS_PROXY"] = $deadProxy
    $childEnv["ALL_PROXY"] = $deadProxy
    $childEnv["http_proxy"] = $deadProxy
    $childEnv["https_proxy"] = $deadProxy
    $childEnv["all_proxy"] = $deadProxy
    $childEnv["NO_PROXY"] = $noProxy
    $childEnv["no_proxy"] = $noProxy

    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $startInfo
    [void]$process.Start()
    $script:activeBackend = [PSCustomObject]@{
        Process = $process
        StdoutTask = $null
        StderrTask = $null
        Port = $backendPort
    }
    $stdoutTask = $process.StandardOutput.ReadToEndAsync()
    $stderrTask = $process.StandardError.ReadToEndAsync()
    $script:activeBackend.StdoutTask = $stdoutTask
    $script:activeBackend.StderrTask = $stderrTask

    return $script:activeBackend
}

function Stop-TestBackend {
    if ($null -eq $script:activeBackend) {
        return [PSCustomObject]@{
            Logs = ""
            Stopped = $true
        }
    }

    $backend = $script:activeBackend
    $process = $backend.Process
    if (-not $process.HasExited) {
        Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
        [void]$process.WaitForExit(10000)
    }

    $stdout = ""
    $stderr = ""
    if ($null -ne $backend.StdoutTask) {
        $stdout = $backend.StdoutTask.GetAwaiter().GetResult()
    }
    if ($null -ne $backend.StderrTask) {
        $stderr = $backend.StderrTask.GetAwaiter().GetResult()
    }
    $stopped = $process.HasExited
    $script:activeBackend = $null
    $process.Dispose()
    return [PSCustomObject]@{
        Logs = $stdout + "`n" + $stderr
        Stopped = $stopped
    }
}

function Wait-TestBackend {
    param(
        [Parameter(Mandatory = $true)]
        $Backend
    )

    $uri = "http://127.0.0.1:$($Backend.Port)/docs"
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        if ($Backend.Process.HasExited) {
            throw "Backend startup failed."
        }
        try {
            $response = Invoke-WebRequest -Uri $uri -Method Get -UseBasicParsing -TimeoutSec 2
            if ([int]$response.StatusCode -eq 200) {
                return
            }
        }
        catch {
            # Keep polling until ready; suppress details so secrets cannot leak.
        }
        Start-Sleep -Milliseconds 500
    }
    throw "Backend readiness timed out."
}

function Send-TestChat {
    param(
        [Parameter(Mandatory = $true)]
        [int]$Port
    )

    $body = @{
        messages = @(
            @{
                role = "user"
                content = $script:question
            }
        )
        language = "en"
    } | ConvertTo-Json -Depth 5 -Compress

    try {
        $response = Invoke-WebRequest `
            -Uri "http://127.0.0.1:$Port/api/v1/chat" `
            -Method Post `
            -ContentType "application/json" `
            -Body $body `
            -UseBasicParsing `
            -TimeoutSec 180
        $status = [int]$response.StatusCode
        $content = [string]$response.Content
    }
    catch {
        $status = 0
        $content = ""
        $webResponse = $_.Exception.Response
        if ($null -ne $webResponse) {
            try {
                $status = [int]$webResponse.StatusCode
                if ($webResponse.PSObject.Methods.Name -contains "GetResponseStream") {
                    $stream = $webResponse.GetResponseStream()
                    if ($null -ne $stream) {
                        $reader = New-Object System.IO.StreamReader($stream)
                        $content = $reader.ReadToEnd()
                        $reader.Dispose()
                        $stream.Dispose()
                    }
                }
                elseif ($null -ne $webResponse.Content -and
                    $webResponse.Content.PSObject.Methods.Name -contains "ReadAsStringAsync") {
                    $content = $webResponse.Content.ReadAsStringAsync().GetAwaiter().GetResult()
                }
            }
            catch {
                $content = ""
            }
        }
        if (-not $content -and $_.ErrorDetails.Message) {
            $content = $_.ErrorDetails.Message
        }
    }

    $json = $null
    try {
        $json = $content | ConvertFrom-Json
    }
    catch {
        $json = $null
    }

    $reply = ""
    $detail = ""
    if ($null -ne $json -and $json.PSObject.Properties.Name -contains "reply") {
        $reply = [string]$json.reply
    }
    if ($null -ne $json -and $json.PSObject.Properties.Name -contains "detail") {
        $detail = [string]$json.detail
    }

    return [PSCustomObject]@{
        Status = $status
        Reply = $reply
        Detail = $detail
    }
}

function Get-SafeTelemetryLines {
    param(
        [Parameter(Mandatory = $true)]
        [string]$RawLogs
    )

    $pattern = "timestamp=\S+\s+provider=\S+\s+model=\S+\s+status=\S+\s+latency_ms=\S+\s+ttft_ms=\S+\s+fallback=(true|false)\s+token_usage=\S+"
    $lines = @()
    foreach ($line in ($RawLogs -split "`r?`n")) {
        $match = [System.Text.RegularExpressions.Regex]::Match($line, $pattern)
        if ($match.Success) {
            $lines += $match.Value
        }
    }
    return ,$lines
}

function Test-LogPrivacy {
    param(
        [Parameter(Mandatory = $true)]
        [string]$RawLogs
    )

    if ($RawLogs.IndexOf($script:question, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
        return $false
    }
    if ($script:databyteKey.Length -gt 0 -and
        $RawLogs.IndexOf($script:databyteKey, [System.StringComparison]::Ordinal) -ge 0) {
        return $false
    }
    return $true
}

function Invoke-FallbackTest {
    param(
        [Parameter(Mandatory = $true)]
        [bool]$IncludeDatabyteKey
    )

    $backend = Start-TestBackend -IncludeDatabyteKey $IncludeDatabyteKey
    $response = $null
    $logs = ""
    $stopped = $false
    try {
        Wait-TestBackend -Backend $backend
        $response = Send-TestChat -Port $backend.Port
    }
    finally {
        $stopResult = Stop-TestBackend
        $logs = $stopResult.Logs
        $stopped = $stopResult.Stopped
    }

    return [PSCustomObject]@{
        Response = $response
        Logs = $logs
        BackendStopped = $stopped
        LogPrivacyPassed = Test-LogPrivacy -RawLogs $logs
        Telemetry = @(Get-SafeTelemetryLines -RawLogs $logs)
    }
}

$script:failed = $false
try {
    Write-Output "Starting fallback test 1 (Databyte key available)..."
    $first = $null
    try {
        $first = Invoke-FallbackTest -IncludeDatabyteKey $true
    }
    catch {
        $script:failed = $true
        Write-Output "Test 1 failed before a chat result was available; details suppressed."
    }

    if ($null -ne $first) {
        $answer = $first.Response.Reply
        $answerContainsKey = $script:databyteKey.Length -gt 0 -and
            $answer.IndexOf($script:databyteKey, [System.StringComparison]::Ordinal) -ge 0
        $answerPrefix = if ($answerContainsKey) {
            "[suppressed: sensitive content detected]"
        }
        elseif ($answer.Length -gt 200) {
            $answer.Substring(0, 200)
        }
        else {
            $answer
        }
        $fallbackSucceeded = @(
            $first.Telemetry | Where-Object {
                $_ -match "provider=databyte" -and
                $_ -match "status=200" -and
                $_ -match "fallback=true"
            }
        ).Count -gt 0

        Write-Output "Test 1 HTTP status: $($first.Response.Status)"
        Write-Output "Test 1 answer returned: $([bool]$answer)"
        Write-Output "Test 1 answer (first 200 characters): $answerPrefix"
        Write-Output "Test 1 Databyte fallback success: $fallbackSucceeded"
        Write-Output "Test 1 backend stopped: $($first.BackendStopped)"
        Write-Output "Test 1 log privacy check: $($first.LogPrivacyPassed)"
        if ($first.LogPrivacyPassed) {
            Write-Output "Test 1 provider telemetry:"
            $first.Telemetry | ForEach-Object { Write-Output $_ }
        }
        else {
            Write-Output "Test 1 logs contained sensitive content; raw logs suppressed."
            $script:failed = $true
        }
        if ($first.Response.Status -ne 200 -or -not $answer -or $answerContainsKey -or
            -not $fallbackSucceeded -or -not $first.BackendStopped) {
            $script:failed = $true
        }
    }

    Write-Output "Starting fallback test 2 (Databyte key removed)..."
    $second = $null
    try {
        $second = Invoke-FallbackTest -IncludeDatabyteKey $false
    }
    catch {
        $script:failed = $true
        Write-Output "Test 2 failed before a chat result was available; details suppressed."
    }

    if ($null -ne $second) {
        $errorText = $second.Response.Detail
        $hasProviderName = $errorText -match "(?i)\b(groq|databyte)\b"
        $hasSecret = $script:databyteKey.Length -gt 0 -and
            $errorText.IndexOf($script:databyteKey, [System.StringComparison]::Ordinal) -ge 0
        $genericError = $second.Response.Status -eq 502 -and
            $errorText -eq "The assistant could not complete this request. Please try again." -and
            -not $hasProviderName -and -not $hasSecret

        Write-Output "Test 2 HTTP status: $($second.Response.Status)"
        Write-Output "Test 2 generic error returned: $genericError"
        Write-Output "Test 2 backend stopped: $($second.BackendStopped)"
        Write-Output "Test 2 log privacy check: $($second.LogPrivacyPassed)"
        if (-not $genericError -or -not $second.LogPrivacyPassed -or -not $second.BackendStopped) {
            $script:failed = $true
        }
    }
}
finally {
    if ($null -ne $script:activeBackend) {
        $null = Stop-TestBackend
    }
}

if ($script:failed) {
    Write-Output "Fallback test result: FAIL"
    exit 1
}

Write-Output "Fallback test result: PASS"
