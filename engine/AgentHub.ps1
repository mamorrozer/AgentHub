[CmdletBinding(PositionalBinding = $false)]
param(
    [string]$PythonPath,
    [Parameter(Position = 0, ValueFromRemainingArguments = $true)]
    [string[]]$AgentHubArgs
)
$ErrorActionPreference = 'Stop'
if (-not $PythonPath) {
    if ($env:AGENTHUB_PYTHON) { $PythonPath = $env:AGENTHUB_PYTHON }
    elseif (Get-Command python -ErrorAction SilentlyContinue) { $PythonPath = (Get-Command python).Source }
    else { throw 'Python 3.10+ is required. Pass -PythonPath or set AGENTHUB_PYTHON.' }
}
& $PythonPath (Join-Path $PSScriptRoot 'agenthub.py') @AgentHubArgs
exit $LASTEXITCODE
