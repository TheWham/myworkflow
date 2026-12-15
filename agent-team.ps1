<#
.SYNOPSIS
    Short entry point (`agent-team`) for launching and inspecting the 4-agent Herdr team.

.DESCRIPTION
    - agent-team -Help    : Show the Chinese command reference without starting a team.
    - `agent-team`        : Launches the 4-agent team in Herdr Desktop (`start-desktop-team.ps1`).
    - `agent-team -Tui`   : Launches the 4-agent team in Herdr TUI (`start-herdr-team.ps1`).
    - `agent-team -List`  : Displays clean tables of all running Herdr TUI workspaces/panes and Herdr Desktop terminals.
    - `agent-team -Monitor` : Shows one snapshot. Add -Watch for continuous updates.
#>
[CmdletBinding(PositionalBinding = $false)]
param(
    [Alias("h")]
    [switch]$Help,
    [switch]$Skills,
    [switch]$CheckSkills,
    [switch]$Installed,
    [switch]$Context,
    [switch]$Compact,
    [switch]$Handoff,
    [switch]$EnableAutoCompact,
    [switch]$DisableAutoCompact,
    [switch]$CompactionHistory,
    [switch]$Tickets,
    [switch]$Diagrams,
    [switch]$Open,
    [ValidateSet("GRILL","TO_SPEC","TICKETS")]
    [string]$CompleteStage,
    [string]$DiagramTypes,
    [string]$RelatedTaskId,
    [switch]$Tui,
    [switch]$List,
    [string]$TaskId,
    [string]$ProjectPath,
    [string]$NamePrefix,
    [string]$WorktreeBranch,
    [string]$BaseRef,
    [string]$Label,
    [string]$SpaceId,
    [string]$HydrogenModel,
    [string]$NeonModel,
    [int]$ReadyWaitSeconds,
    [int]$StartTimeoutMs,
    [switch]$SkipKickoff,
    [switch]$NoMonitor,
    [switch]$Monitor,
    [switch]$Watch,
    [string]$Agent,
    [switch]$Once,
    [switch]$Usage,
    [switch]$RefreshQuota,
    [switch]$Workflow,
    [switch]$Health,
    [switch]$History,
    [switch]$Incidents,
    [switch]$Report,
    [switch]$StopMonitor,
    [switch]$StartMonitor,
    [switch]$EnableRecovery,
    [ValidateSet("Auto","Direct","Explore","Debug","Fast","Standard","Full")]
    [string]$Route,
    [switch]$HighRisk,
    [switch]$CrossModule,
    [switch]$ExploreOnly,
    [switch]$Uncertain,
    [switch]$Small,
    [switch]$Verifiable,
    [switch]$Independent,
    [switch]$Approve,
    [switch]$NextSlice,
    [string]$Abandon,
    [ValidateSet("approve","rollback")]
    [string]$Policy,
    [string]$Proposal,
    [string[]]$Check,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ForwardArgs
)

if ($Help) {
    Get-Content -LiteralPath "$PSScriptRoot/agent-team-help.txt" -Encoding UTF8
    return
}

if ($Watch -and (-not $Monitor -or $Once)) { throw "Use -Watch with -Monitor and without -Once" }
if (($CheckSkills -or $Installed) -and -not $Skills) { throw "Specify -Skills" }
if ($Open -and -not $Diagrams) { throw "Specify -Diagrams" }
if ($DiagramTypes -and $CompleteStage -ne "TO_SPEC") { throw "Specify -CompleteStage TO_SPEC" }

. "$PSScriptRoot/team-common.ps1"
if ($Skills -or $Context -or $Compact -or $Handoff -or $EnableAutoCompact -or $DisableAutoCompact -or
    $CompactionHistory -or $Tickets -or $Diagrams -or $CompleteStage -or $Monitor -or $Usage -or $Workflow -or $Health -or $History -or $Incidents -or $Report -or
    $StopMonitor -or $StartMonitor -or $RefreshQuota -or $EnableRecovery -or $Route -or $Approve -or $NextSlice -or
    $Abandon -or $Policy -or $Check) {
    if ($StartMonitor) {
        $task = Invoke-TeamCommand "locate" $PSBoundParameters
        if ($LASTEXITCODE) { throw $task }
        Start-TeamMonitor $task
        return
    }
    Invoke-TeamCommand "panel" $PSBoundParameters
    exit $LASTEXITCODE
}

if ($List) {
    # 1. Herdr TUI (herdr.exe)
    if (Get-Command herdr -ErrorAction SilentlyContinue) {
        Write-Host "=== Herdr TUI Workspaces ===" -ForegroundColor Cyan
        try {
            $wsJson = (& herdr workspace list 2>$null | Out-String).Trim()
            if ($wsJson) {
                $workspaces = ($wsJson | ConvertFrom-Json).result.workspaces
                $workspaces | Format-Table workspace_id, label, agent_status, pane_count, tab_count, focused -AutoSize
            }
        } catch {
            Write-Host "(Herdr TUI server not running or unavailable)" -ForegroundColor DarkGray
        }

        Write-Host "=== Herdr TUI Panes (All Live Panes) ===" -ForegroundColor Cyan
        try {
            $paneJson = (& herdr pane list 2>$null | Out-String).Trim()
            $agentJson = (& herdr agent list 2>$null | Out-String).Trim()
            $agentNameByPane = @{}
            if ($agentJson) {
                $agents = ($agentJson | ConvertFrom-Json).result.agents
                foreach ($a in $agents) {
                    if ($a.pane_id -and $a.name) {
                        $agentNameByPane[$a.pane_id] = $a.name
                    }
                }
            }
            if ($paneJson) {
                $panes = ($paneJson | ConvertFrom-Json).result.panes
                $rows = foreach ($p in $panes) {
                    $title = if ($p.terminal_title_stripped) { $p.terminal_title_stripped } else { "" }
                    if ($title.Length -gt 32) { $title = $title.Substring(0, 29) + "..." }
                    [PSCustomObject]@{
                        pane_id = $p.pane_id
                        ws      = $p.workspace_id
                        name    = if ($agentNameByPane.ContainsKey($p.pane_id)) { $agentNameByPane[$p.pane_id] } else { "-" }
                        agent   = if ($p.agent) { $p.agent } else { "shell" }
                        status  = $p.agent_status
                        title   = $title
                        cwd     = $p.cwd
                    }
                }
                $rows | Format-Table -AutoSize
            }
        } catch {
            Write-Host "(Could not list Herdr TUI panes)" -ForegroundColor DarkGray
        }
    }

    # 2. Herdr Desktop (hc.exe)
    if (Get-Command hc -ErrorAction SilentlyContinue) {
        Write-Host "=== Herdr Desktop Terminals (hc ls) ===" -ForegroundColor Cyan
        & hc ls --table
    }

    Write-Host "`nQuick cleanup:" -ForegroundColor Yellow
    Write-Host "  TUI close pane      : herdr pane close <pane_id>"
    Write-Host "  TUI close workspace : herdr workspace close <workspace_id>"
    Write-Host "  Desktop kill agent  : hc kill <name_or_id>"
    exit 0
}

$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$targetScript = if ($Tui) {
    Join-Path $scriptRoot "start-herdr-team.ps1"
} else {
    Join-Path $scriptRoot "start-desktop-team.ps1"
}

$PSBoundParameters.Remove("Tui") | Out-Null
$PSBoundParameters.Remove("List") | Out-Null
$PSBoundParameters.Remove("ForwardArgs") | Out-Null
# Splatting an unset ForwardArgs binds an empty positional ProjectPath.
if ($ForwardArgs) {
    & $targetScript @PSBoundParameters @ForwardArgs
} else {
    & $targetScript @PSBoundParameters
}
