# One headless night run of the Astra desk in Codex (PowerShell 5.1 or later).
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

$Date = Get-Date -Format 'yyyy-MM-dd'
$Out = "out/astra/$Date"
New-Item -ItemType Directory -Force -Path $Out | Out-Null

$CodexArgs = @('exec', '-m', 'gpt-6.3-astra', '-s', 'workspace-write', '-c', 'sandbox_workspace_write.network_access=true', '--skip-git-repo-check', '-C', $Root, '-o', "$Out/last_message.md")
if ($Effort -eq 'persistent') {
    Write-Host 'Persistent mode must be on in Codex settings (no effort override is passed).'
} else {
    $CodexArgs += @('-c', "model_reasoning_effort=$Effort")
}
$CodexArgs += '-'

Write-Host "Astra night run $Date, effort $Effort. Output in $Out/"
$Prompt = "Today's date: $Date`n`n" + [System.IO.File]::ReadAllText((Join-Path $Root 'astra/night.md'))
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$Prompt | & codex @CodexArgs
exit $LASTEXITCODE
