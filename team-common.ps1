function Initialize-TeamMonitor {
    param([string]$TaskDir, [bool]$NoMonitor, [string]$RelatedTaskId)
    if (Test-Path -LiteralPath (Join-Path $TaskDir "state.json")) {
        throw "Task already exists. Use a fresh -TaskId to isolate session metrics and rounds."
    }
    & python "$PSScriptRoot/team.py" init $TaskDir $NoMonitor $RelatedTaskId
    if ($LASTEXITCODE) { throw "Cannot initialize local team monitor" }
}

function Start-TeamMonitor {
    param([string]$TaskDir)
    $arguments = @("`"$PSScriptRoot/team.py`"", "watch", "`"$TaskDir`"")
    Start-Process -FilePath (Get-Command python -CommandType Application | Select-Object -First 1).Source -ArgumentList $arguments -WindowStyle Hidden
}

function Invoke-TeamCommand {
    param([string]$Action, [hashtable]$Options)
    $payload = $Options | ConvertTo-Json -Compress
    $OutputEncoding = [System.Text.Encoding]::UTF8
    $payload | & python "$PSScriptRoot/team.py" $Action
}
