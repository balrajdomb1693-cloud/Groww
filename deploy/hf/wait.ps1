# Wait for a Hugging Face Space build to finish, then check the public app.
#
# Usage (from the project root):
#   .\deploy\hf\wait.ps1
#   .\deploy\hf\wait.ps1 -Token "hf_xxx" -Space "groww-mf-faq" -TimeoutMin 30

param(
    [string]$Token = "",
    [string]$Space = "groww-mf-faq",
    [int]$TimeoutMin = 30,
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
)

$ErrorActionPreference = "Stop"

$python = Join-Path $RepoRoot "backend\venv\Scripts\python.exe"
if ([string]::IsNullOrWhiteSpace($Token)) {
    $Token = (& $python -c "from huggingface_hub import get_token; print(get_token() or '')" 2>$null)
    $Token = ($Token | Out-String).Trim()
}
if ([string]::IsNullOrWhiteSpace($Token)) {
    throw "No token. Run huggingface-cli login first, or pass -Token."
}

$headers = @{ Authorization = "Bearer $Token" }
$me = Invoke-RestMethod "https://huggingface.co/api/whoami-v2" -Headers $headers -TimeoutSec 30
$repoId = "$($me.name)/$Space"
$slug = $repoId.Replace("/", "-").Replace("_", "-").ToLower()
$publicUrl = "https://$slug.hf.space"

Write-Host "space:  $repoId"
Write-Host "public: $publicUrl"
Write-Host "waiting up to $TimeoutMin min for the build ..."

$deadline = (Get-Date).AddMinutes($TimeoutMin)
$stage = "unknown"
while ((Get-Date) -lt $deadline) {
    try {
        $info = Invoke-RestMethod "https://huggingface.co/api/spaces/$repoId" -Headers $headers -TimeoutSec 30
        $stage = $info.runtime.stage
        Write-Host ("[{0:HH:mm:ss}] stage: {1}" -f (Get-Date), $stage)
        if ($stage -eq "RUNNING") { break }
        if ($stage -in @("BUILD_ERROR", "CONFIG_ERROR", "STOPPED", "PAUSED")) {
            throw "Space stopped with stage $stage. Open https://huggingface.co/spaces/$repoId for logs."
        }
    } catch {
        Write-Host ("[{0:HH:mm:ss}] status check failed: {1}" -f (Get-Date), $_.Exception.Message)
    }
    Start-Sleep -Seconds 20
}

if ($stage -ne "RUNNING") {
    throw "Timed out after $TimeoutMin min (last stage: $stage)."
}

Write-Host "Build is running. Checking the public API ..."
for ($i = 1; $i -le 30; $i++) {
    try {
        $health = Invoke-RestMethod "$publicUrl/api/health" -TimeoutSec 60
        Write-Host "health: $($health | ConvertTo-Json -Compress)"
        if ($health.status -eq "ok") {
            Write-Host ""
            Write-Host "LIVE: $publicUrl"
            exit 0
        }
    } catch {
        Write-Host "  health attempt $i failed: $($_.Exception.Message)"
    }
    Start-Sleep -Seconds 10
}

throw "Container is running but /api/health did not become ready. Check the Space logs."
