<#
.SYNOPSIS
    Zero-token local wait helper for Herdr TUI (`herdr`) and Herdr Desktop (`hc`).

.DESCRIPTION
    Checks the recorded turn and complete, run-specific report. A timeout never resends work.
    PreviewLines is retained for compatibility. Raw terminal output is excluded.

.EXAMPLE
    .\wait-agent.ps1 -Agent claude-tester -ExpectedFile ".herdr-flow\task-1\test-report.md" -TimeoutMs 600000
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Agent,

    [string]$ExpectedFile = "",

    [ValidateSet("auto", "tui", "desktop")]
    [string]$Runtime = "auto",

    [int]$TimeoutMs = 600000,

    [int]$PollIntervalSec = 10,

    [string]$RunId,
    [int]$PreviewLines = 40
)

. "$PSScriptRoot/team-common.ps1"
if ($Runtime -eq "auto") {
    $Runtime = if ($env:HERDR_ENV -eq "1") { "tui" } else { "desktop" }
    if ($ExpectedFile) {
        $statePath = Join-Path (Split-Path -Parent ([IO.Path]::GetFullPath($ExpectedFile))) "state.json"
        if (Test-Path -LiteralPath $statePath) {
            $state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
            $Runtime = if ($state.runtime -eq "tui") { "tui" } else { "desktop" }
        }
    }
}
$PSBoundParameters["Runtime"] = $Runtime
Invoke-TeamCommand "wait" $PSBoundParameters
exit $LASTEXITCODE
