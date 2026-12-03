#requires -Version 5.1
<#
.SYNOPSIS
  Start the Groww / HDFC MF facts-only FAQ demo (API + UI).

.DESCRIPTION
  Resolves the local Python venv and Node runtime, validates ports, builds the
  Next.js UI, starts FastAPI and Next, waits for both, and opens the browser.
  Press Enter to stop both servers, or use -NoWait and stop-demo.ps1.

.EXAMPLE
  .\demo\start-demo.ps1
  .\demo\start-demo.ps1 -SkipBuild -NoBrowser
  .\demo\start-demo.ps1 -ApiPort 8010 -WebPort 3010 -NoWait
#>
[CmdletBinding()]
param(
    [int]$ApiPort = 8000,
    [int]$WebPort = 3000,
    [switch]$SkipBuild,
    [switch]$NoBrowser,
    [switch]$NoWait,
    [string]$NodePath = "",
    [string]$PythonPath = ""
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root "backend"
$Frontend = Join-Path $Root "frontend"
$Evidence = Join-Path $PSScriptRoot "evidence"
$ServersFile = Join-Path $Evidence "servers.json"
$ApiLog = Join-Path $Evidence "api.log"
$ApiErrLog = Join-Path $Evidence "api.err.log"
$WebLog = Join-Path $Evidence "web.log"
$WebErrLog = Join-Path $Evidence "web.err.log"
$BuildLog = Join-Path $Evidence "build.log"

New-Item -ItemType Directory -Path $Evidence -Force | Out-Null
$env:PYTHONIOENCODING = "utf-8"

function Resolve-NodeRuntime {
    if ($NodePath) {
        if (-not (Test-Path $NodePath)) {
            throw "Node executable not found at '$NodePath'."
        }
        return (Resolve-Path $NodePath).Path
    }

    $command = Get-Command node -CommandType Application -ErrorAction SilentlyContinue
    if ($command -and $command.Path) {
        return $command.Path
    }

    $candidates = @(
        (Join-Path $env:ProgramFiles "nodejs\node.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "nodejs\node.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\nodejs\node.exe"),
        (Join-Path $env:TEMP "opencode\node\node.exe")
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path $candidate)) {
            return (Resolve-Path $candidate).Path
        }
    }

    # This workspace may carry a portable Node under the temp directory.
    $portableRoot = Join-Path $env:TEMP "opencode\node"
    if (Test-Path $portableRoot) {
        $portable = Get-ChildItem -Path $portableRoot -Recurse -Filter "node.exe" -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($portable) {
            return $portable.FullName
        }
    }

    throw "Node.js was not found. Install Node 20+ or pass -NodePath."
}

function Resolve-PythonRuntime {
    if ($PythonPath) {
        if (-not (Test-Path $PythonPath)) {
            throw "Python executable not found at '$PythonPath'."
        }
        return (Resolve-Path $PythonPath).Path
    }

    $venvPython = Join-Path $Backend "venv\Scripts\python.exe"
    if (Test-Path $venvPython) {
        return $venvPython
    }

    $command = Get-Command python -CommandType Application -ErrorAction SilentlyContinue
    if ($command -and $command.Path) {
        return $command.Path
    }

    throw "Python was not found. Create backend\venv or pass -PythonPath."
}

function Test-PortInUse {
    param([int]$Port)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $client.Connect("127.0.0.1", $Port)
        return $client.Connected
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Wait-Url {
    param(
        [string]$Url,
        [int]$TimeoutSeconds,
        [string]$Label
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 500) {
                return $response
            }
        } catch {
            # Expected while the server is still warming up.
        }
        Start-Sleep -Milliseconds 500
    }
    throw "Timed out after $TimeoutSeconds s waiting for $Label ($Url). Check demo\evidence\*.log."
}

function Stop-ProcessTree {
    param($Process)
    if ($null -eq $Process) { return }
    try {
        if (-not $Process.HasExited) {
            & taskkill.exe /PID $Process.Id /T /F 2>$null | Out-Null
        }
    } catch {
        # Already gone.
    }
}

$node = Resolve-NodeRuntime
$python = Resolve-PythonRuntime
$nodeDir = Split-Path $node
$npm = Join-Path $nodeDir "npm.cmd"
if (-not (Test-Path $npm)) {
    $npmCommand = Get-Command npm.cmd -CommandType Application -ErrorAction SilentlyContinue
    if (-not $npmCommand) {
        throw "npm.cmd was not found next to '$node'. Install Node.js 20+."
    }
    $npm = $npmCommand.Path
}

# npm scripts and Next shell out to "node", so make the resolved runtime visible
# to every child process even when Node is not installed system-wide.
$oldPath = $env:Path
$pathParts = $env:Path -split ";"
if ($pathParts -notcontains $nodeDir) {
    $env:Path = "$nodeDir;$env:Path"
}

if (Test-PortInUse $ApiPort) {
    throw "Port $ApiPort is already in use. Stop the old demo (.\demo\stop-demo.ps1) or pass -ApiPort."
}
if (Test-PortInUse $WebPort) {
    throw "Port $WebPort is already in use. Stop the old demo (.\demo\stop-demo.ps1) or pass -WebPort."
}

$oldBackendUrl = $env:BACKEND_URL
$env:BACKEND_URL = "http://127.0.0.1:$ApiPort"

$apiProcess = $null
$webProcess = $null
$started = $false

try {
    Write-Host ""
    Write-Host "Groww / HDFC MF facts-only FAQ - demo" -ForegroundColor Green
    Write-Host "  python : $python"
    Write-Host "  node   : $node"
    Write-Host ""

    Write-Host "Starting API on http://127.0.0.1:$ApiPort ..." -NoNewline
    $apiProcess = Start-Process -FilePath $python `
        -ArgumentList @("-m", "uvicorn", "api.main:app", "--port", "$ApiPort", "--log-level", "warning") `
        -WorkingDirectory $Backend `
        -PassThru `
        -RedirectStandardOutput $ApiLog `
        -RedirectStandardError $ApiErrLog `
        -NoNewWindow
    $null = Wait-Url -Url "http://127.0.0.1:$ApiPort/api/health" -TimeoutSeconds 90 -Label "the API"
    Write-Host " ready." -ForegroundColor Green

    if (-not $SkipBuild) {
        Write-Host "Building the UI ..." -NoNewline
        # Native stderr is a terminating error under "Stop" in Windows
        # PowerShell 5.1; relax it so the exit code and log can be inspected.
        $buildErrorAction = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        Push-Location $Frontend
        try {
            $buildOutput = & $npm run build 2>&1 | Out-String
            $buildExit = $LASTEXITCODE
        } finally {
            Pop-Location
            $ErrorActionPreference = $buildErrorAction
        }
        $buildOutput | Set-Content -Path $BuildLog -Encoding UTF8
        if ($buildExit -ne 0) {
            Write-Host ""
            Write-Host $buildOutput
            throw "UI build failed (exit $buildExit). See demo\evidence\build.log."
        }
        Write-Host " done." -ForegroundColor Green
    } else {
        Write-Host "Skipping UI build (-SkipBuild)." -ForegroundColor DarkYellow
    }

    Write-Host "Starting UI on http://127.0.0.1:$WebPort ..." -NoNewline
    $webCommand = "`"$npm`" run start -- -p $WebPort"
    $webProcess = Start-Process -FilePath $env:ComSpec `
        -ArgumentList @("/d", "/c", $webCommand) `
        -WorkingDirectory $Frontend `
        -PassThru `
        -RedirectStandardOutput $WebLog `
        -RedirectStandardError $WebErrLog `
        -NoNewWindow
    $null = Wait-Url -Url "http://127.0.0.1:$WebPort" -TimeoutSeconds 60 -Label "the UI"
    Write-Host " ready." -ForegroundColor Green

    $started = $true
    $servers = [pscustomobject]@{
        api_pid   = $apiProcess.Id
        web_pid   = $webProcess.Id
        api_port  = $ApiPort
        web_port  = $WebPort
        started_at = (Get-Date).ToString("o")
    }
    $servers | ConvertTo-Json | Set-Content -Path $ServersFile -Encoding UTF8

    Write-Host ""
    Write-Host "Demo is live: http://127.0.0.1:$WebPort" -ForegroundColor Green
    Write-Host ""
    Write-Host "  1. Empty state, example chips, fixed facts-only disclaimer"
    Write-Host "  2. 'Expense ratio of HDFC Flexi Cap?'  -> 0.74% + citation"
    Write-Host "  3. 'ELSS lock-in?'                     -> 3 years + citation"
    Write-Host "  4. 'Should I buy HDFC Mid Cap?'        -> neutral refusal"
    Write-Host "  5. 'Should I buy HDFC Mid Cap? What is its exit load?'"
    Write-Host "                                         -> factual part only"
    Write-Host "  6. 'My PAN is ABCDE1234F'              -> blocked/redacted"
    Write-Host "  7. 'How to download capital gains statement?' -> safe not-found"
    Write-Host "  8. Second terminal: .\demo\verify-demo.ps1"
    Write-Host ""

    if (-not $NoBrowser) {
        Start-Process "http://127.0.0.1:$WebPort" | Out-Null
    }

    if ($NoWait) {
        Write-Host "Servers left running. Stop them with .\demo\stop-demo.ps1" -ForegroundColor Yellow
        return
    }

    Write-Host "Press Enter to stop the demo servers ..." -ForegroundColor DarkGray
    Read-Host | Out-Null
} finally {
    if (-not $NoWait -or -not $started) {
        Stop-ProcessTree $webProcess
        Stop-ProcessTree $apiProcess
        if (Test-Path $ServersFile) {
            Remove-Item $ServersFile -Force -ErrorAction SilentlyContinue
        }
        Write-Host "Demo servers stopped." -ForegroundColor DarkGray
    }
    if ($null -eq $oldBackendUrl) {
        Remove-Item Env:\BACKEND_URL -ErrorAction SilentlyContinue
    } else {
        $env:BACKEND_URL = $oldBackendUrl
    }
    if ($null -ne $oldPath) {
        $env:Path = $oldPath
    }
}
