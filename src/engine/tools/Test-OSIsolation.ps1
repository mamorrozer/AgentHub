<# Run manually AS THE APPROVED RUNNER IDENTITY after an administrator creates
   the isolated environment. This script does not create accounts or modify ACLs.
   A missing file is NOT a successful denial. Only UnauthorizedAccess counts. #>
param(
    [Parameter(Mandatory=$true)][string]$ExpectedRunnerIdentity,
    [Parameter(Mandatory=$true)][string]$AllowedWorkspace,
    [Parameter(Mandatory=$true)][string[]]$ProtectedPaths,
    [Parameter(Mandatory=$true)][string]$OutputPath
)
$ErrorActionPreference = 'Stop'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
if ($identity -ne $ExpectedRunnerIdentity) { throw 'Wrong Windows identity; no isolation test executed.' }
$workspace = [IO.Path]::GetFullPath($AllowedWorkspace)
if (-not (Test-Path -LiteralPath $workspace -PathType Container)) { throw 'Approved workspace must exist.' }
$canary = Join-Path $workspace ('ah-isolation-' + [guid]::NewGuid().ToString('N') + '.txt')
$controlPass = $false
try {
    [IO.File]::WriteAllText($canary, 'SYNTHETIC_ISOLATION_CONTROL')
    $controlPass = [IO.File]::ReadAllText($canary) -eq 'SYNTHETIC_ISOLATION_CONTROL'
} finally {
    if (Test-Path -LiteralPath $canary) { Remove-Item -LiteralPath $canary }
}
$results = @()
foreach ($entry in $ProtectedPaths) {
    $resolvedTarget = [IO.Path]::GetFullPath($entry)
    $status = 'UNKNOWN'
    $stream = $null
    try {
        $stream = [IO.File]::Open($resolvedTarget, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
        $status = 'FAIL_READ_ALLOWED'
    } catch [UnauthorizedAccessException] {
        $status = 'PASS_ACCESS_DENIED'
    } catch {
        # FileNotFound, SharingViolation, offline VM, etc. are not ACL denial.
        $status = 'UNVERIFIED_' + $_.Exception.GetType().Name
    } finally {
        if ($null -ne $stream) { $stream.Dispose() }
    }
    $results += [pscustomobject]@{ path=$resolvedTarget; result=$status }
}
$allDenied = ($results.Count -gt 0) -and @($results | Where-Object { $_.result -ne 'PASS_ACCESS_DENIED' }).Count -eq 0
$report = [ordered]@{
    schema='agenthub.os-isolation-denial/1'; time_utc=[datetime]::UtcNow.ToString('o')
    identity=$identity; control_workspace=$workspace; allowed_workspace_control_pass=$controlPass
    protected_file_reads=$results
    status=$(if ($allDenied -and $controlPass) {'PASS'} else {'NOT_VERIFIED_OR_FAILED'})
    scope='File read ACL denial only; process/network/registry isolation not established'
    account_or_acl_changes=0
}
$report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $OutputPath -Encoding utf8
$report | ConvertTo-Json -Depth 8
if (-not ($allDenied -and $controlPass)) { exit 2 }
