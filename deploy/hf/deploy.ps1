# Deploy the Groww/HDFC facts-only FAQ to a permanent public URL.
#
# Creates (or updates) a free Hugging Face Docker Space and uploads a staged
# copy of this repository. Requires a Hugging Face account and a WRITE token:
#   https://huggingface.co/settings/tokens
#
# Usage (from the project root):
#   .\deploy\hf\deploy.ps1
#   .\deploy\hf\deploy.ps1 -Token "hf_xxx"
#
# If -Token is omitted, the script uses the token saved by
# `huggingface-cli login`. If -GroqKey is omitted, it reads GROQ_API_KEY from
# backend\.env, so the live LLM works without pasting the key here.
#
# Optional:
#   -Space "groww-mf-faq"   Space name (default)
#   -GroqModel "qwen/qwen3.8-27b"

param(
    [string]$Token = "",
    [string]$Space = "groww-mf-faq",
    [string]$GroqKey = "",
    [string]$GroqModel = "",
    [switch]$DryRun,
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
)

$ErrorActionPreference = "Stop"

$python = Join-Path $RepoRoot "backend\venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Python venv not found at $python. Run the backend setup first."
}

if (-not $DryRun -and [string]::IsNullOrWhiteSpace($Token)) {
    Write-Host "No -Token given; using the token saved by huggingface-cli login ..."
    $Token = (& $python -c "from huggingface_hub import get_token; print(get_token() or '')" 2>$null)
    $Token = ($Token | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($Token)) {
        throw "Not logged in. Run backend\venv\Scripts\huggingface-cli.exe login, or pass -Token."
    }
}

if ([string]::IsNullOrWhiteSpace($GroqKey)) {
    $envFile = Join-Path $RepoRoot "backend\.env"
    if (Test-Path $envFile) {
        $line = Get-Content $envFile | Where-Object { $_ -match '^\s*GROQ_API_KEY\s*=' } | Select-Object -First 1
        if ($line) {
            $GroqKey = ($line -split '=', 2)[1].Trim().Trim('"').Trim("'")
        }
    }
}
if ([string]::IsNullOrWhiteSpace($GroqModel)) {
    $GroqModel = "qwen/qwen3.8-27b"
    $envFile = Join-Path $RepoRoot "backend\.env"
    if (Test-Path $envFile) {
        $line = Get-Content $envFile | Where-Object { $_ -match '^\s*GROQ_MODEL\s*=' } | Select-Object -First 1
        if ($line) {
            $model = ($line -split '=', 2)[1].Trim().Trim('"').Trim("'")
            if (-not [string]::IsNullOrWhiteSpace($model)) { $GroqModel = $model }
        }
    }
}
if ([string]::IsNullOrWhiteSpace($GroqKey)) {
    Write-Host "Warning: no Groq key found; the Space will use extractive fallback answers."
}

$apiBase = "https://huggingface.co/api"

if ($DryRun) {
    $user = "dryrun"
    Write-Host "Dry run: skipping token check, Space creation, and upload."
} else {
    $headers = @{ Authorization = "Bearer $Token" }

    Write-Host "Checking Hugging Face account ..."
    $me = Invoke-RestMethod "$apiBase/whoami-v2" -Headers $headers -TimeoutSec 30
    $user = $me.name
    if ([string]::IsNullOrWhiteSpace($user)) {
        throw "Could not resolve the Hugging Face username for this token."
    }

    Write-Host "Creating Space if needed ..."
    $createBody = @{
        type    = "space"
        name    = $Space
        sdk     = "docker"
        private = $false
    } | ConvertTo-Json
    try {
        Invoke-RestMethod "$apiBase/repos/create" -Method Post -Headers $headers `
            -ContentType "application/json" -Body $createBody -TimeoutSec 30 | Out-Null
        Write-Host "created: $repoId"
    } catch {
        Write-Host "already exists or create skipped: $($_.Exception.Message)"
    }
}

$repoId = "$user/$Space"
Write-Host "account: $user"
Write-Host "space:   $repoId"

$staging = Join-Path $env:TEMP "groww-hf-space"
if (Test-Path $staging) { Remove-Item $staging -Recurse -Force }
New-Item -ItemType Directory -Path $staging | Out-Null
New-Item -ItemType Directory -Path (Join-Path $staging "deploy\hf") -Force | Out-Null

Write-Host "Staging files ..."
$ErrorActionPreference = "Continue"
robocopy "$RepoRoot\backend" "$staging\backend" /E `
    /XD venv __pycache__ data .pytest_cache `
    /XF .env .env.bak *.pyc | Out-Null
robocopy "$RepoRoot\frontend" "$staging\frontend" /E `
    /XD node_modules .next screenshots verification `
    /XF .env.local | Out-Null
$ErrorActionPreference = "Stop"

Copy-Item "$RepoRoot\Dockerfile" (Join-Path $staging "Dockerfile") -Force
Copy-Item "$RepoRoot\.dockerignore" (Join-Path $staging ".dockerignore") -Force
Copy-Item "$RepoRoot\deploy\hf\start.sh" (Join-Path $staging "deploy\hf\start.sh") -Force
Copy-Item "$RepoRoot\deploy\hf\README.md" (Join-Path $staging "README.md") -Force

# The five Groww pages are snapshotted into the image so the build never
# depends on live network fetches. They are gitignored locally but the Space
# repo gets its own copy.
$rawSrc = Join-Path $RepoRoot "backend\data\raw"
$rawDst = Join-Path $staging "backend\data\raw"
if (-not (Test-Path $rawSrc)) {
    throw "Missing backend\data\raw. Run 'python -m ingest.refresh --force' in backend first."
}
New-Item -ItemType Directory -Path $rawDst -Force | Out-Null
Copy-Item (Join-Path $rawSrc "*.html") $rawDst -Force
$rawCount = (Get-ChildItem $rawDst -Filter *.html).Count
if ($rawCount -ne 5) {
    throw "Expected 5 cached Groww pages, found $rawCount."
}
Write-Host "snapshot: 5 cached pages"

if (-not $DryRun) {
    $env:HF_TOKEN = $Token
    $env:HF_REPO_ID = $repoId
    $env:HF_STAGING = $staging
    $env:HF_GROQ_KEY = $GroqKey
    $env:HF_GROQ_MODEL = $GroqModel
    $env:HF_RATE = "60"
    $env:HF_ADMIN = [guid]::NewGuid().ToString("N")

    Write-Host "Uploading and configuring secrets ..."
    & $python (Join-Path $PSScriptRoot "upload.py")
    if ($LASTEXITCODE -ne 0) { throw "Upload failed (exit $LASTEXITCODE)." }
} else {
    Write-Host "Dry run complete. Staged at: $staging"
    exit 0
}

$slug = $repoId.Replace("/", "-").Replace("_", "-").ToLower()
Write-Host ""
Write-Host "Space: https://huggingface.co/spaces/$repoId"
Write-Host "URL:   https://$slug.hf.space"
Write-Host "The first build takes several minutes; watch the Space page for status."
