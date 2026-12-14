<#
.SYNOPSIS
    Dispatches a prompt to a named Herdr agent and waits cleanly for completion.

.DESCRIPTION
    Checks the recorded turn and complete, run-specific report. A timeout never resends work.
    PreviewLines is retained for compatibility. Raw terminal output is excluded.

.EXAMPLE
    .\dispatch-agent.ps1 -Agent hydrogen -Prompt "Read .herdr-flow/task-1/plan.md and implement it." -ExpectedFile ".herdr-flow\task-1\exec-summary.md"
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Agent,

    [Parameter(Mandatory = $true)]
    [string]$Prompt,

    [string]$ExpectedFile = "",

    [int]$TimeoutMs = 600000,

    [ValidateSet("SPEC","DESIGN","CALIBRATE","RED","GREEN","LIGHT","VERIFY","REVIEW","DISCUSS","DEBUG","LOG","ADVISOR")]
    [string]$Stage,
    [string]$TicketId,
    [switch]$Parallel,
    [switch]$Fix,
    [string]$Incident,
    [int]$PreviewLines = 40
)

. "$PSScriptRoot/team-common.ps1"
$PSBoundParameters["Runtime"] = "tui"
Invoke-TeamCommand "dispatch" $PSBoundParameters
exit $LASTEXITCODE
