#requires -Version 5.1
<#
.SYNOPSIS
  Stop the servers started by start-demo.ps1 -NoWait.

.DESCRIPTION
  Reads demo\evidence\servers.json, stops the process trees, frees the ports,
  and removes the state file. Safe to run when nothing is running.

.EXAMPLE
  .\demo\stop-demo.ps1
#>
[CmdletBinding()]
param(
    [int]$ApiPort = 0,
    [int]$WebPort = 0
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$Evidence = Join-Path $PSScriptRoot "evidence"
$ServersFile = Join-Path $Evidence "servers.json"

function Stop-Tree {
    param([int]$ProcessId, [string]$Label)
    try {
        $process = Get-Process -Id $ProcessId -ErrorAction Stop
        & taskkill.exe /PID $ProcessId /T /F 2>$null | Out-Null
        Write-Host "stopped $Label (pid $ProcessId)." -ForegroundColor DarkGray
    } catch {
        Write-Host "$Label (pid $ProcessId) was not running." -ForegroundColor DarkGray
    }
}

function Stop-Port {
    param([int]$Port)
    $connections = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if (-not $connections) {
        return
    }
    $ids = $connections.OwningProcess | Sort-Object -Unique
    foreach ($id in $ids) {
        Stop-Tree -ProcessId $id -Label "listener on :$Port"
    }
}

if (Test-Path $ServersFile) {
    try {
        $servers = Get-Content $ServersFile -Raw | ConvertFrom-Json
    } catch {
        $servers = $null
    }
    if ($servers) {
        if ($servers.web_pid) { Stop-Tree -ProcessId ([int]$servers.web_pid) -Label "web" }
        if ($servers.api_pid) { Stop-Tree -ProcessId ([int]$servers.api_pid) -Label "api" }
        if (-not $ApiPort -and $servers.api_port) { $ApiPort = [int]$servers.api_port }
        if (-not $WebPort -and $servers.web_port) { $WebPort = [int]$servers.web_port }
    }
    Remove-Item $ServersFile -Force -ErrorAction SilentlyContinue
} else {
    Write-Host "No demo/evidence/servers.json; falling back to default ports." -ForegroundColor DarkYellow
}

if (-not $ApiPort) { $ApiPort = 8000 }
if (-not $WebPort) { $WebPort = 3000 }
Stop-Port -Port $ApiPort
Stop-Port -Port $WebPort

Write-Host "Demo ports are clear." -ForegroundColor Green
