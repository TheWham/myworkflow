<#
.SYNOPSIS
    Bootstraps a 4-agent team inside Herdr Desktop (herdr-core) using `hc.exe`.

.DESCRIPTION
    Starts neon (agy), hydrogen (agy), codex-reviewer (codex), and claude-tester (claude)
    as named background terminals in Herdr Desktop so they appear directly in the Desktop
    Agents sidebar alongside Files & Changes. Initializes `.herdr-flow/<TaskId>/` and sends
    the kickoff briefing to `neon`.

.EXAMPLE
    .\start-desktop-team.ps1 -ProjectPath "D:\my-dsh" -TaskId "feat-demo"

.EXAMPLE
    .\start-desktop-team.ps1 -ProjectPath "D:\my-dsh" -WorktreeBranch "feat/demo" -BaseRef "master"
#>
[CmdletBinding()]
param(
    [string]$ProjectPath = (Get-Location).Path,
    [string]$TaskId = ("task-" + (Get-Date -Format "yyyyMMdd-HHmmss")),
    [string]$WorktreeBranch = "",
    [string]$BaseRef = "",
    [string]$RelatedTaskId = "",
    [string]$NeonModel = "Gemini 4 Neon (Medium)",
    [string]$HydrogenModel = "Gemini 4 Hydrogen (High)",
    [string]$NamePrefix = "",
    [string]$SpaceId = "",
    [int]$ReadyWaitSeconds = 30,
    [switch]$NoMonitor,
    [switch]$SkipKickoff
)

. "$PSScriptRoot/team-common.ps1"
if ($TaskId -notmatch '^[\p{L}0-9_-][\p{L}0-9_.-]*$') { throw "Invalid task id" }
Set-StrictMode -Version 1.0
$ErrorActionPreference = "Stop"

function Invoke-HcJson {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments
    )
    $raw = & hc @Arguments 2>&1
    $exitCode = $LASTEXITCODE
    $text = ($raw | Out-String).Trim()
    if ($exitCode -ne 0) {
        throw "hc $($Arguments -join ' ') failed (exit $exitCode):`n$text"
    }
    if (-not $text) {
        return $null
    }
    try {
        return ($text | ConvertFrom-Json)
    } catch {
        return $text
    }
}

function Get-AgentName {
    param([string]$Prefix, [string]$Base)
    if ($Prefix) {
        $clean = ($Prefix.ToLower() -replace '[^a-z0-9_-]', '')
        if ($clean -and $clean -match '^[a-z]') {
            $maxPrefixLen = [Math]::Max(1, 32 - $Base.Length - 1)
            if ($clean.Length -gt $maxPrefixLen) {
                $clean = $clean.Substring(0, $maxPrefixLen).TrimEnd('-', '_')
            }
            return "$clean-$Base"
        }
    }
    return $Base
}

function Get-SafePrefixCandidate {
    param([string]$Raw)
    if (-not $Raw) { return "wt" }
    $clean = ($Raw.ToLower() -replace '[^a-z0-9_-]+', '-').Trim('-', '_')
    if (-not $clean) { $clean = "wt" }
    if ($clean -notmatch '^[a-z]') { $clean = "w-$clean" }
    if ($clean.Length -gt 14) { $clean = $clean.Substring(0, 14).TrimEnd('-', '_') }
    return $clean
}

if (-not (Get-Command hc -ErrorAction SilentlyContinue)) {
    throw "hc.exe not found in PATH. Make sure Herdr Desktop (herdr-core) is installed."
}

$resolvedProject = (Resolve-Path $ProjectPath).Path
$projectLeaf = Split-Path -Leaf $resolvedProject
$targetCwd = $resolvedProject

# Optional: create or reuse a Git worktree when -WorktreeBranch is specified
if ($WorktreeBranch) {
    $branchSlug = ($WorktreeBranch -replace '[\\/:*?"<>|\s]+', '-')
    $wtBaseDir = Join-Path (Join-Path $env:USERPROFILE ".herdr\worktrees") $projectLeaf
    $wtPath = Join-Path $wtBaseDir $branchSlug
    if (-not (Test-Path $wtPath)) {
        New-Item -ItemType Directory -Path $wtBaseDir -Force | Out-Null
        Write-Host "[0/3] Creating Git worktree for branch '$WorktreeBranch' at '$wtPath'..." -ForegroundColor Cyan
        & git -C $resolvedProject show-ref --verify --quiet "refs/heads/$WorktreeBranch" 2>$null
        if ($LASTEXITCODE -eq 0) {
            & git -C $resolvedProject worktree add $wtPath $WorktreeBranch
        } else {
            if ($BaseRef) {
                & git -C $resolvedProject worktree add -b $WorktreeBranch $wtPath $BaseRef
            } else {
                & git -C $resolvedProject worktree add -b $WorktreeBranch $wtPath
            }
        }
        if ($LASTEXITCODE -ne 0) {
            throw "git worktree add failed for branch '$WorktreeBranch'."
        }
    } else {
        Write-Host "[0/3] Reusing existing Git worktree at '$wtPath'..." -ForegroundColor Cyan
    }
    $targetCwd = $wtPath
}

# Detect current Git branch name for display labels
$branchName = ""
try {
    $gitBranch = (& git -C $targetCwd rev-parse --abbrev-ref HEAD 2>$null | Out-String).Trim()
    if ($LASTEXITCODE -eq 0 -and $gitBranch) {
        $branchName = $gitBranch
    }
} catch {
    $branchName = ""
}

$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$promptsDir = Join-Path $scriptRoot "prompts"
$dispatchScript = Join-Path $scriptRoot "dispatch-desktop-agent.ps1"

# Auto-select a unique NamePrefix if any default agent name is already live in herdr-core
$baseRoles = @("neon", "hydrogen", "codex-reviewer", "claude-tester")
if (-not $NamePrefix) {
    try {
        $liveNames = @()
        $rawLs = & hc ls --json 2>$null
        $joinedLs = ($rawLs | Out-String).Trim()
        $lsItems = @()
        if ($joinedLs) {
            try {
                $pLs = $joinedLs | ConvertFrom-Json
                $lsItems = if ($pLs.terminals) { @($pLs.terminals) } else { @($pLs) }
            } catch {
                foreach ($l in ($rawLs | Where-Object { $_ -and $_.Trim() -ne "" })) {
                    try { $lsItems += ($l | ConvertFrom-Json) } catch {}
                }
            }
        }
        foreach ($it in $lsItems) {
            if ($it -and $it.name) { $liveNames += $it.name }
        }
        $hasConflict = $false
        foreach ($r in $baseRoles) {
            if ($liveNames -contains $r) { $hasConflict = $true; break }
        }
        if ($hasConflict) {
            $baseCand = Get-SafePrefixCandidate -Raw $(if ($branchName -and $branchName -ne "HEAD") { $branchName } else { Split-Path -Leaf $targetCwd })
            $cand = $baseCand
            $idx = 2
            while ($true) {
                $candConflict = $false
                foreach ($r in $baseRoles) {
                    if ($liveNames -contains (Get-AgentName -Prefix $cand -Base $r)) { $candConflict = $true; break }
                }
                if (-not $candConflict) { break }
                $cand = "$baseCand$idx"
                $idx++
            }
            $NamePrefix = $cand
            Write-Host "[auto] Existing team agents detected; using NamePrefix '$NamePrefix'." -ForegroundColor Yellow
        }
    } catch {
        Write-Warning "Auto-prefix check via 'hc ls' failed: $_"
    }
}

$neonName = Get-AgentName -Prefix $NamePrefix -Base "neon"
$hydrogenName = Get-AgentName -Prefix $NamePrefix -Base "hydrogen"
$codexName = Get-AgentName -Prefix $NamePrefix -Base "codex-reviewer"
$claudeName = Get-AgentName -Prefix $NamePrefix -Base "claude-tester"

# 1. Initialize .herdr-flow/<TaskId>/ handoff files
Write-Host "[1/3] Initializing .herdr-flow/$TaskId handoff files in '$targetCwd'..." -ForegroundColor Cyan
$flowRoot = Join-Path $targetCwd ".herdr-flow"
$taskDir = Join-Path $flowRoot $TaskId
New-Item -ItemType Directory -Path $taskDir -Force | Out-Null
Initialize-TeamMonitor $taskDir $NoMonitor.IsPresent $RelatedTaskId

$templates = @{
    "plan.md"              = "# Implementation Plan ($TaskId)`n`nStatus: DRAFT`n"
    "exec-summary.md"      = "# Execution Summary ($TaskId)`n`nStatus: PENDING`n"
    "review.md"            = "# Code Review ($TaskId)`n`nSTATUS: PENDING`n"
    "review-discussion.md" = "# Neon <-> Codex Review Discussion ($TaskId)`n`nRound: 0 / 2`n"
    "test-report.md"       = "# Test Report ($TaskId)`n`nSTATUS: PENDING`n"
}
foreach ($kv in $templates.GetEnumerator()) {
    $filePath = Join-Path $taskDir $kv.Key
    if (-not (Test-Path $filePath)) {
        Set-Content -Path $filePath -Value $kv.Value -Encoding UTF8
    }
}

# Auto-detect Herdr Desktop space ID from existing live terminals if not provided
if (-not $SpaceId) {
    try {
        $rawLines = & hc ls --json 2>$null
        $items = @()
        $joined = ($rawLines | Out-String).Trim()
        if ($joined) {
            try {
                $parsedLs = $joined | ConvertFrom-Json
                if ($parsedLs.terminals) {
                    $items = @($parsedLs.terminals)
                } else {
                    $items = @($parsedLs)
                }
            } catch {
                # Fallback for NDJSON (one JSON object per line)
                foreach ($line in ($rawLines | Where-Object { $_ -and $_.Trim() -ne "" })) {
                    try { $items += ($line | ConvertFrom-Json) } catch {}
                }
            }
        }
        foreach ($item in $items) {
            if ($item -and $item.labels -and $item.labels.'herdr.space') {
                $SpaceId = $item.labels.'herdr.space'
                if ($item.labels.where -and $item.labels.where -like "*$projectLeaf*") {
                    break
                }
            }
        }
    } catch {
        # Ignore auto-detect failure
    }
}

# 2. Start 4 named agents in Herdr Desktop (herdr-core)
Write-Host "[2/3] Starting 4 named agents in Herdr Desktop (hc run --bg)..." -ForegroundColor Cyan

function Start-DesktopAgent {
    param(
        [string]$AgentName,
        [string]$RoleLabel,
        [string[]]$CommandArgv
    )
    Write-Host "  -> Starting $AgentName ($RoleLabel)..." -ForegroundColor DarkGray
    $whereLabel = if ($branchName) { "$projectLeaf ($branchName) / $AgentName" } else { "$projectLeaf / $AgentName" }
    $argsList = @(
        "run", "--bg", "--no-parent", "--outlive-parent", "--json",
        "--name", $AgentName,
        "--cwd", $targetCwd,
        "--label", "team=$TaskId",
        "--label", "role=$RoleLabel",
        "--label", "where=$whereLabel"
    )
    if ($branchName) {
        $argsList += @("--label", "branch=$branchName")
    }
    if ($SpaceId) {
        $argsList += @("--label", "herdr.space=$SpaceId")
    }
    $argsList += "--"
    $argsList += $CommandArgv
    return Invoke-HcJson -Arguments $argsList
}

$neonCmd = @("agy", "--dangerously-skip-permissions")
if ($NeonModel) { $neonCmd += @("--model", $NeonModel) }

$hydrogenCmd = @("agy", "--dangerously-skip-permissions")
if ($HydrogenModel) { $hydrogenCmd += @("--model", $HydrogenModel) }

$codexCmd = @("codex", "--dangerously-bypass-approvals-and-sandbox", "-c", "check_for_update_on_startup=false", "-c", "features.omit_skill_descriptions=true")
$claudeCmd = @("claude")
$neonCmd += @("--settings", (Join-Path $taskDir "neon.settings.json"))
$hydrogenCmd += @("--settings", (Join-Path $taskDir "hydrogen.settings.json"))
$claudeCmd += @("--settings", (Join-Path $taskDir "claude.settings.json"))
$claudeSession = $null
if (-not $NoMonitor) {
    $claudeSession = [guid]::NewGuid().ToString()
    $claudeCmd += @("--session-id", $claudeSession)
}

$neonRes = Start-DesktopAgent -AgentName $neonName -RoleLabel "lead-plan" -CommandArgv $neonCmd
$hydrogenRes = Start-DesktopAgent -AgentName $hydrogenName -RoleLabel "exec" -CommandArgv $hydrogenCmd
$codexRes = Start-DesktopAgent -AgentName $codexName -RoleLabel "review" -CommandArgv $codexCmd
$claudeRes = Start-DesktopAgent -AgentName $claudeName -RoleLabel "test" -CommandArgv $claudeCmd

# The agent-team.cmd entry point also runs under Windows PowerShell 5.1.
function Get-TerminalId {
    param([object]$Terminal)
    if ($null -ne $Terminal.address) { return $Terminal.address }
    return $Terminal.id
}

# Save session metadata
$stateObj = [ordered]@{
    version         = "2.1"
    related         = $RelatedTaskId
    monitor         = -not $NoMonitor
    started         = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    runtime         = "herdr-desktop-hc"
    task_id         = $TaskId
    branch          = $branchName
    cwd             = $targetCwd
    task_dir        = $taskDir
    dispatch_script = $dispatchScript
    prompts_dir     = $promptsDir
    limits          = @{
        max_discussion_rounds = 2
        max_fix_loops         = 3
    }
    agents          = @{
        neon     = @{ name = $neonName; kind = "agy"; model = $NeonModel; id = Get-TerminalId $neonRes }
        hydrogen = @{ name = $hydrogenName; kind = "agy"; model = $HydrogenModel; id = Get-TerminalId $hydrogenRes }
        codex    = @{ name = $codexName; kind = "codex"; id = Get-TerminalId $codexRes }
        claude   = @{ name = $claudeName; kind = "claude"; session = $claudeSession; id = Get-TerminalId $claudeRes }
    }
}
$statePath = Join-Path $taskDir "state.json"
$stateObj | ConvertTo-Json -Depth 6 | Set-Content -Path $statePath -Encoding UTF8
if (-not $NoMonitor) { Start-TeamMonitor $taskDir }

# 3. Wait briefly for neon to initialize, then send kickoff briefing
if (-not $SkipKickoff) {
    Write-Host "[3/3] Waiting for Neon ($neonName) to become ready and sending role briefing..." -ForegroundColor Cyan
    try {
        & hc wait $neonName --timeout $ReadyWaitSeconds --json 2>&1 | Out-Null
    } catch {
        # Best effort wait; proceed to send kickoff
    }
    $leadPromptFile = Join-Path $promptsDir "01-neon-lead.md"
    $kickoff = "Read your role instructions at '$leadPromptFile' and session state at '$statePath'. Acknowledge your role as Neon Lead Orchestrator and wait for my task requirement."
    if ($RelatedTaskId) {
        $kickoff += " Read '$flowRoot/$RelatedTaskId/neon.handoff.json' for background only."
    }
    try {
        & python "$PSScriptRoot/team.py" ready desktop $neonName
        if ($LASTEXITCODE -eq 0) {
            & hc send $neonName $kickoff --json 2>&1 | Out-Null
            if ($LASTEXITCODE) { Write-Warning "Kickoff delivery uncertain. Check Neon before retrying." }
        } else {
            Write-Warning "Neon is not ready. After login/trust, enter this briefing manually: $kickoff"
        }
    } catch {
        Write-Warning "Kickoff prompt to $neonName could not be submitted automatically: $_"
    }
}

Write-Host "`nHerdr Desktop team created. Check -Health for readiness." -ForegroundColor Green
Write-Host "  Project  : $targetCwd$(if ($branchName) { " [$branchName]" })"
Write-Host "  Task Dir : $taskDir"
Write-Host "  Agents   : $neonName | $hydrogenName | $codexName | $claudeName"
Write-Host "  Tip      : Check the Agents sidebar in Herdr Desktop, and add '.herdr-flow/' to .gitignore." -ForegroundColor Yellow
