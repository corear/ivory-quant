# Install the requirements and make the skill links Codex reads (PowerShell 5.1 or later).
# Usage: astra\setup.ps1 [-Api]     (-Api also installs the openai package for astra/agent.py)
param([switch]$Api)
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location $Root

$Py = Get-Command python -ErrorAction SilentlyContinue
if (-not $Py) { Write-Host 'python was not found on PATH.'; exit 1 }

$Req = @('-r', 'strategies/requirements.txt', '-r', 'bots/requirements.txt')
if ($Api) { $Req += @('-r', 'astra/requirements.txt') }
& python -m pip install @Req
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$SkillsDir = Join-Path $Root '.agents/skills'
New-Item -ItemType Directory -Force -Path $SkillsDir | Out-Null
$Links = @(
    @{ Name = 'desks';      Target = 'skills' },
    @{ Name = 'strategies'; Target = 'strategies' },
    @{ Name = 'bots';       Target = 'bots' }
)
foreach ($L in $Links) {
    $Path = Join-Path $SkillsDir $L.Name
    $Target = Join-Path $Root $L.Target
    $Item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if ($Item) {
        if ($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            Write-Host "link ok: .agents/skills/$($L.Name)"
            continue
        }
        if ($Item.PSIsContainer) {
            Write-Host ".agents/skills/$($L.Name) is a real folder, not a link. Move it away and run this again."
            exit 1
        }
        Remove-Item -LiteralPath $Path -Force
    }
    New-Item -ItemType Junction -Path $Path -Target $Target | Out-Null
    Write-Host "link made: .agents/skills/$($L.Name) -> $Target"
}

if (Get-Command codex -ErrorAction SilentlyContinue) {
    Write-Host 'codex found.'
} else {
    Write-Host 'codex is not on PATH. Install it with one of:'
    Write-Host '  npm install -g @openai/codex'
    Write-Host '  brew install --cask codex'
}
