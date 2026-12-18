# Interactive Astra desk in Codex (PowerShell 5.1 or later).
# $env:ASTRA_EFFORT = low | medium | high | xhigh (default) | max | persistent
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location $Root

if (-not (Get-Command codex -ErrorAction SilentlyContinue)) {
    Write-Host 'codex is not installed. Install it with one of:'
    Write-Host '  npm install -g @openai/codex'
    Write-Host '  brew install --cask codex'
    exit 1
}

$Effort = $env:ASTRA_EFFORT
if (-not $Effort) { $Effort = 'xhigh' }
if (@('low', 'medium', 'high', 'xhigh', 'max', 'persistent') -notcontains $Effort) {
    Write-Host "ASTRA_EFFORT must be low, medium, high, xhigh, max or persistent (got '$Effort')."
    exit 1
}

$CodexArgs = @('-m', 'gpt-6.3-astra', '-s', 'workspace-write', '-c', 'sandbox_workspace_write.network_access=true', '-C', $Root)
if ($Effort -eq 'persistent') {
    Write-Host 'Persistent mode must be on in Codex settings (no effort override is passed).'
} else {
    $CodexArgs += @('-c', "model_reasoning_effort=$Effort")
}

& codex @CodexArgs @args
exit $LASTEXITCODE
