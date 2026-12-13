[CmdletBinding()]
param(
    [ValidateSet('start', 'stop', 'status')]
    [string]$Action = 'start',
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$RemainingArgs
)

$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $PSScriptRoot
$orchestrator = Join-Path $PSScriptRoot 'local-start.py'

if (-not (Test-Path -LiteralPath $orchestrator -PathType Leaf)) {
    throw "Missing local-start.py at $orchestrator"
}

$pythonCommand = $env:XCLOSET_LOCAL_ORCHESTRATOR_PYTHON
$pythonArgs = @()
if ([string]::IsNullOrWhiteSpace($pythonCommand)) {
    $python = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $python) {
        $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
        if ($null -eq $pyLauncher) {
            throw 'Python is required to run the local delivery script. Install Python or set XCLOSET_LOCAL_ORCHESTRATOR_PYTHON.'
        }
        $pythonCommand = $pyLauncher.Source
        $pythonArgs = @('-3')
    } else {
        $pythonCommand = $python.Source
    }
}

& $pythonCommand @pythonArgs $orchestrator $Action @RemainingArgs
exit $LASTEXITCODE
