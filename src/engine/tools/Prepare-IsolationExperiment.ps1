<# PLAN ONLY. Deliberately contains no account, ACL, VM, or security mutations. #>
param(
    [Parameter(Mandatory=$true)][string]$RunnerIdentity,
    [Parameter(Mandatory=$true)][string]$AllowedWorkspace,
    [Parameter(Mandatory=$true)][string[]]$ProtectedPaths,
    [Parameter(Mandatory=$true)][string]$OutputPath
)
$ErrorActionPreference = 'Stop'
$plan = [ordered]@{
    schema='agenthub.isolation-plan/1'; status='AWAITING_SYSTEM_CHANGE_AUTHORIZATION'
    plan_only=$true; runner_identity=$RunnerIdentity
    allowed_workspace=[IO.Path]::GetFullPath($AllowedWorkspace)
    protected_paths=@($ProtectedPaths | ForEach-Object { [IO.Path]::GetFullPath($_) })
    administrator_steps=@(
        'Obtain explicit authorization for creating a dedicated standard test account or using an existing VM.'
        'Record owner, inherited ACLs, and explicit DACLs for each exact target; preserve an ACL backup outside runner access.'
        'Prepare synthetic copies of Leader DB, authority records and original evidence as protected sentinels.'
        'Grant the dedicated runner access only to its synthetic workspace; keep protected sentinels inaccessible.'
        'Review final resolved absolute paths and inherited rights before applying ACL changes.'
        'Under the approved runner identity invoke Test-OSIsolation.ps1 against every protected sentinel and an allowed workspace.'
        'Have Leader verify sentinel SHA-256 before and after; retain positive and negative control evidence.'
        'Restore ACL backups, verify restoration, remove only the dedicated test account and test workspace, and record rollback.'
    )
    vm_alternative=@(
        'Use an explicitly approved existing guest; do not change or power-cycle an unrelated VM.'
        'Disable shared folders, host mounts, clipboard, drag/drop and unneeded passthrough; record configuration.'
        'Use synthetic guest workspace, minimal network access and a verified snapshot/rollback point.'
        'Do not count missing host paths as access denial; prove a reachable protected target is denied while allowed control succeeds.'
    )
    excluded_claims=@('Working directory separation is not OS isolation','WSL with Windows interop is not a host ACL boundary')
    acceptance='All protected targets must return actual UnauthorizedAccess under the runner identity, and the allowed control must pass.'
    account_or_acl_changes=0
}
$plan | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $OutputPath -Encoding utf8
$plan | ConvertTo-Json -Depth 8
