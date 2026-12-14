<#
.SYNOPSIS
    Bootstraps a 4-agent Herdr workspace (Neon Lead, Hydrogen Executor, Codex Reviewer, Claude Tester).

.DESCRIPTION
    Creates a 2x2 Herdr workspace (either directly in ProjectPath or in an isolated Git worktree via
    `herdr worktree create`), starts all four CLI agents with stable names, initializes `.herdr-flow/<TaskId>/`
    handoff files, and optionally sends the kickoff prompt to `neon`.

.EXAMPLE
    .\start-herdr-team.ps1 -ProjectPath "D:\code\my-app" -TaskId "feat-login"

.EXAMPLE
    .\start-herdr-team.ps1 -ProjectPath "D:\code\my-app" -WorktreeBranch "feat/login" -NeonModel "gemini-4-neon" -HydrogenModel "gemini-4-hydrogen"
#>
[CmdletBinding()]
param(
    [string]$ProjectPath = (Get-Location).Path,
    [string]$TaskId = ("task-" + (Get-Date -Format "yyyyMMdd-HHmmss")),
    [string]$WorktreeBranch = "",
    [string]$BaseRef = "",
    [string]$RelatedTaskId = "",
    [string]$Label = "",
    [string]$NeonModel = "Gemini 4 Neon (Medium)",
    [string]$HydrogenModel = "Gemini 4 Hydrogen (High)",
    [string]$NamePrefix = "",
    [int]$StartTimeoutMs = 90000,
    [switch]$NoMonitor,
    [switch]$SkipKickoff
)

. "$PSScriptRoot/team-common.ps1"
if ($TaskId -notmatch '^[\p{L}0-9_-][\p{L}0-9_.-]*$') { throw "Invalid task id" }
Set-StrictMode -Version 1.0
$ErrorActionPreference = "Stop"

function Invoke-HerdrJson {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments
    )
    $raw = & herdr @Arguments 2>&1
    $exitCode = $LASTEXITCODE
    $text = ($raw | Out-String).Trim()
    if ($exitCode -ne 0) {
        throw "herdr $($Arguments -join ' ') failed (exit $exitCode):`n$text"
    }
    if (-not $text) {
        return $null
    }
    try {
        return ($text | ConvertFrom-Json)
    } catch {
        throw "Failed to parse JSON from 'herdr $($Arguments -join ' ')':`n$text"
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

# 1. Resolve paths and verify herdr CLI
if (-not (Get-Command herdr -ErrorAction SilentlyContinue)) {
    throw "herdr CLI not found in PATH."
}
$resolvedProject = (Resolve-Path $ProjectPath).Path
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$promptsDir = Join-Path $scriptRoot "prompts"
$dispatchScript = Join-Path $scriptRoot "dispatch-agent.ps1"

if (-not $Label) {
    $Label = if ($WorktreeBranch) { $WorktreeBranch } else { "team-$TaskId" }
}

# 2. Create workspace (normal or Git worktree)
$targetCwd = $resolvedProject
if ($WorktreeBranch) {
    Write-Host "[1/5] Creating Herdr Git worktree workspace for branch '$WorktreeBranch'..." -ForegroundColor Cyan
    $wtArgs = @("worktree", "create", "--cwd", $resolvedProject, "--branch", $WorktreeBranch, "--label", $Label, "--focus")
    if ($BaseRef) {
        $wtArgs += @("--base", $BaseRef)
    }
    $wsResp = Invoke-HerdrJson -Arguments $wtArgs
    $workspaceId = $wsResp.result.workspace.workspace_id
    $neonPane = $wsResp.result.root_pane.pane_id
    if ($wsResp.result.workspace.cwd) {
        $targetCwd = $wsResp.result.workspace.cwd
    } elseif ($wsResp.result.worktree.path) {
        $targetCwd = $wsResp.result.worktree.path
    }
} else {
    Write-Host "[1/5] Creating Herdr workspace at '$resolvedProject'..." -ForegroundColor Cyan
    $wsResp = Invoke-HerdrJson -Arguments @("workspace", "create", "--cwd", $resolvedProject, "--label", $Label, "--focus")
    $workspaceId = $wsResp.result.workspace.workspace_id
    $neonPane = $wsResp.result.root_pane.pane_id
}

if (-not $neonPane) {
    throw "Could not determine root pane ID from workspace creation response."
}

# 3. Initialize .herdr-flow/<TaskId>/ handoff directory
Write-Host "[2/5] Initializing .herdr-flow/$TaskId handoff files in '$targetCwd'..." -ForegroundColor Cyan
$flowRoot = Join-Path $targetCwd ".herdr-flow"
$taskDir = Join-Path $flowRoot $TaskId
New-Item -ItemType Directory -Path $taskDir -Force | Out-Null
Initialize-TeamMonitor $taskDir $NoMonitor.IsPresent $RelatedTaskId

# Auto-select a unique NamePrefix if any default agent name is already live in herdr
$baseRoles = @("neon", "hydrogen", "codex-reviewer", "claude-tester")
$liveNames = @()
if (-not $NamePrefix) {
    try {
        $agentListResp = Invoke-HerdrJson -Arguments @("agent", "list")
        if ($agentListResp -and $agentListResp.result -and $agentListResp.result.agents) {
            foreach ($ag in $agentListResp.result.agents) {
                if ($ag -and $ag.name) { $liveNames += $ag.name }
            }
        }
        $hasConflict = $false
        foreach ($r in $baseRoles) {
            if ($liveNames -contains $r) { $hasConflict = $true; break }
        }
        if ($hasConflict) {
            $rawCand = if ($WorktreeBranch) { $WorktreeBranch } else { Split-Path -Leaf $targetCwd }
            $baseCand = Get-SafePrefixCandidate -Raw $rawCand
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
        Write-Warning "Auto-prefix check via 'herdr agent list' failed: $_"
    }
}

$neonName = Get-AgentName -Prefix $NamePrefix -Base "neon"
$hydrogenName = Get-AgentName -Prefix $NamePrefix -Base "hydrogen"
$codexName = Get-AgentName -Prefix $NamePrefix -Base "codex-reviewer"
$claudeName = Get-AgentName -Prefix $NamePrefix -Base "claude-tester"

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

# 4. Build 2x2 pane layout
Write-Host "[3/5] Building 2x2 Herdr pane layout..." -ForegroundColor Cyan
$rightSplit = Invoke-HerdrJson -Arguments @("pane", "split", $neonPane, "--direction", "right", "--cwd", $targetCwd, "--no-focus")
$hydrogenPane = $rightSplit.result.pane.pane_id

$bottomLeftSplit = Invoke-HerdrJson -Arguments @("pane", "split", $neonPane, "--direction", "down", "--cwd", $targetCwd, "--no-focus")
$codexPane = $bottomLeftSplit.result.pane.pane_id

$bottomRightSplit = Invoke-HerdrJson -Arguments @("pane", "split", $hydrogenPane, "--direction", "down", "--cwd", $targetCwd, "--no-focus")
$claudePane = $bottomRightSplit.result.pane.pane_id

# Rename panes for visual clarity in Herdr UI
& herdr pane rename $neonPane "Neon (Lead/Plan)" | Out-Null
& herdr pane rename $hydrogenPane "Hydrogen (Exec/Verify)" | Out-Null
& herdr pane rename $codexPane "Codex (Review)" | Out-Null
& herdr pane rename $claudePane "DS (Test/Exec)" | Out-Null

# 5. Start the 4 CLI agents inside their panes
Write-Host "[4/5] Starting 4 interactive CLI agents (timeout: ${StartTimeoutMs}ms each)..." -ForegroundColor Cyan

function Start-RoleAgent {
    param(
        [string]$BaseRole,
        [string]$InitialName,
        [string]$Kind,
        [string]$PaneId,
        [string[]]$ExtraArgs = @()
    )
    $normalizedArgs = @($ExtraArgs | Where-Object { $_ -ne $null -and $_ -ne "" })
    $attemptName = $InitialName
    # The -NoProfile launcher and the profiled pane may resolve claude differently.
    # Always let the pane invoke its own function, npm shim or executable.
    if ($Kind -eq "claude") {
        $quoted = @($normalizedArgs | ForEach-Object { "'" + $_.Replace("'", "''") + "'" })
        & herdr pane run $PaneId ("claude " + ($quoted -join " ")) | Out-Null
        if ($LASTEXITCODE) { throw "Cannot launch Claude in $PaneId" }
        $deadline = (Get-Date).AddMilliseconds($StartTimeoutMs)
        do {
            Start-Sleep -Milliseconds 500
            $info = & herdr agent get $PaneId 2>$null | ConvertFrom-Json
            if ($info.result.agent.agent -eq "claude") {
                if ($info.result.agent.name -ne $attemptName) {
                    Invoke-HerdrJson -Arguments @("agent", "rename", $PaneId, $attemptName) | Out-Null
                }
                return $attemptName
            }
        } while ((Get-Date) -lt $deadline)
        throw "Claude was not detected in $PaneId. Inspect the terminal before retrying."
    }
    $wsSlug = Get-SafePrefixCandidate -Raw $workspaceId
    for ($attempt = 1; $attempt -le 5; $attempt++) {
        Write-Host "  -> Starting $attemptName ($Kind) in $PaneId..." -ForegroundColor DarkGray
        $cmdArgs = @("agent", "start", $attemptName, "--kind", $Kind, "--pane", $PaneId, "--timeout", "$StartTimeoutMs")
        if ($normalizedArgs.Length -gt 0) {
            $cmdArgs += "--"
            $cmdArgs += $normalizedArgs
        }
        try {
            Invoke-HerdrJson -Arguments $cmdArgs | Out-Null
            return $attemptName
        } catch {
            $errMsg = $_.Exception.Message
            if ($errMsg -match "agent_not_ready") {
                Write-Warning "$attemptName ($PaneId) paused on a startup prompt (e.g. trust/update dialog). Continuing startup; please confirm it in Herdr TUI."
                return $attemptName
            } elseif ($errMsg -match "agent_name_taken" -and $attempt -lt 5) {
                $fallbackPrefix = if ($attempt -eq 1) { $wsSlug } else { "$wsSlug$attempt" }
                $attemptName = Get-AgentName -Prefix $fallbackPrefix -Base $BaseRole
                Write-Warning "Agent name taken; retrying with '$attemptName'..."
            } else {
                throw
            }
        }
    }
    return $attemptName
}

$neonArgs = @("--dangerously-skip-permissions")
if ($NeonModel) { $neonArgs += @("--model", $NeonModel) }
$hydrogenArgs = @("--dangerously-skip-permissions")
if ($HydrogenModel) { $hydrogenArgs += @("--model", $HydrogenModel) }
$codexArgs = @("--dangerously-bypass-approvals-and-sandbox", "-c", "check_for_update_on_startup=false", "-c", "features.omit_skill_descriptions=true")
$claudeArgs = @()
$neonArgs += @("--settings", (Join-Path $taskDir "neon.settings.json"))
$hydrogenArgs += @("--settings", (Join-Path $taskDir "hydrogen.settings.json"))
$claudeArgs += @("--settings", (Join-Path $taskDir "claude.settings.json"))
$claudeSession = $null
if (-not $NoMonitor) {
    $claudeSession = [guid]::NewGuid().ToString()
    $claudeArgs += @("--session-id", $claudeSession)
}

$neonName = Start-RoleAgent -BaseRole "neon" -InitialName $neonName -Kind "agy" -PaneId $neonPane -ExtraArgs $neonArgs
if ($neonName -match '^([a-z0-9_-]+)-neon$' -and $Matches[1] -ne $NamePrefix) {
    $NamePrefix = $Matches[1]
    $hydrogenName = Get-AgentName -Prefix $NamePrefix -Base "hydrogen"
    $codexName = Get-AgentName -Prefix $NamePrefix -Base "codex-reviewer"
    $claudeName = Get-AgentName -Prefix $NamePrefix -Base "claude-tester"
}
$hydrogenName = Start-RoleAgent -BaseRole "hydrogen" -InitialName $hydrogenName -Kind "agy" -PaneId $hydrogenPane -ExtraArgs $hydrogenArgs
$codexName = Start-RoleAgent -BaseRole "codex-reviewer" -InitialName $codexName -Kind "codex" -PaneId $codexPane -ExtraArgs $codexArgs
$claudeName = Start-RoleAgent -BaseRole "claude-tester" -InitialName $claudeName -Kind "claude" -PaneId $claudePane -ExtraArgs $claudeArgs

# Save session metadata using the final resolved agent names
$stateObj = [ordered]@{
    version         = "2.1"
    related         = $RelatedTaskId
    monitor         = -not $NoMonitor
    started         = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    runtime         = "tui"
    task_id         = $TaskId
    workspace_id    = $workspaceId
    cwd             = $targetCwd
    task_dir        = $taskDir
    dispatch_script = $dispatchScript
    prompts_dir     = $promptsDir
    limits          = @{
        max_discussion_rounds = 2
        max_fix_loops         = 3
    }
    agents          = @{
        neon     = @{ name = $neonName; pane_id = $neonPane; kind = "agy"; model = $NeonModel }
        hydrogen = @{ name = $hydrogenName; pane_id = $hydrogenPane; kind = "agy"; model = $HydrogenModel }
        codex    = @{ name = $codexName; pane_id = $codexPane; kind = "codex" }
        claude   = @{ name = $claudeName; pane_id = $claudePane; kind = "claude"; session = $claudeSession }
    }
}
$statePath = Join-Path $taskDir "state.json"
$stateObj | ConvertTo-Json -Depth 6 | Set-Content -Path $statePath -Encoding UTF8
if (-not $NoMonitor) { Start-TeamMonitor $taskDir }

# 6. Kick off role priming (optional)
if (-not $SkipKickoff) {
    Write-Host "[5/5] Sending role briefing to Neon ($neonName)..." -ForegroundColor Cyan
    $leadPromptFile = Join-Path $promptsDir "01-neon-lead.md"
    $kickoff = "Read your role instructions at '$leadPromptFile' and session state at '$statePath'. Acknowledge your role as Neon Lead Orchestrator and wait for my task requirement."
    if ($RelatedTaskId) {
        $kickoff += " Read '$flowRoot/$RelatedTaskId/neon.handoff.json' for background only."
    }
    try {
        & python "$PSScriptRoot/team.py" ready tui $neonName $NoMonitor.IsPresent
        if ($LASTEXITCODE -eq 0) {
            & herdr agent prompt $neonName $kickoff | Out-Null
            if ($LASTEXITCODE) { Write-Warning "Kickoff delivery uncertain. Check Neon before retrying." }
        } else {
            Write-Warning "Neon is not ready. After login/trust, enter this briefing manually: $kickoff"
        }
    } catch {
        Write-Warning "Kickoff prompt to $neonName could not be submitted automatically: $_"
    }
}

Write-Host "`nHerdr TUI team created. Check -Health for readiness." -ForegroundColor Green
Write-Host "  Workspace : $workspaceId ($targetCwd)"
Write-Host "  Task Dir  : $taskDir"
Write-Host "  Agents    : $neonName ($neonPane) | $hydrogenName ($hydrogenPane) | $codexName ($codexPane) | $claudeName ($claudePane)"
Write-Host "  Tip       : Remember to add '.herdr-flow/' to your project's .gitignore." -ForegroundColor Yellow
