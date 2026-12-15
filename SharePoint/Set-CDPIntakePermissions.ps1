<#
.SYNOPSIS
    Applies the least-privilege permission model to the CDP_Project_Intake list (idempotent).

.DESCRIPTION
    SharePoint permissions are the real security boundary of the solution; the Power Apps gallery
    filter is only a convenience. This script:

      1. Creates three custom permission levels (cloned from the built-in Contribute role by role
         TYPE, so it works on non-English sites):
           CDP Intake Submitter  - requesters: add + edit own items, no delete
           CDP Intake Reviewer   - CDP team: + Override List Behaviors (see all items), no delete
           CDP Intake Automation - flow account: + Override List Behaviors, Manage/Enumerate Permissions
      2. Creates the SharePoint groups CDP Intake Requesters / Reviewers / Automation and adds the
         members listed in the configuration file.
      3. Breaks permission inheritance on the list (copying current assignments so owners keep
         Full Control) and grants each group its level.
      4. Removes the site's associated Members/Visitors groups from the list.
      5. Sets item-level security: requesters read and edit only items they created.
      6. Verifies the result (read-only) and prints a report.

    The CDP - Process Request Core flow then restricts each processed item so the requester keeps
    Read access only (cannot change the ticket, status or processing fields).

.EXAMPLE
    ./Set-CDPIntakePermissions.ps1 -ConfigPath ../Configuration/Development.json -WhatIf

.EXAMPLE
    ./Set-CDPIntakePermissions.ps1 -ConfigPath ../Configuration/Test.json -ReportPath ../Tests/Results/permissions-test

.NOTES
    Requires Site Owner (Full Control). Review the -WhatIf output first: step 4 removes the site's
    Members group from this list by design.
#>
#Requires -Version 7.2
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)] [string] $ConfigPath,
    [string] $SiteUrl,
    [string] $ClientId,
    [string] $Tenant,
    [string] $Thumbprint,
    [string] $CertificatePath,
    [securestring] $CertificatePassword,
    [switch] $DeviceLogin,
    [string] $SchemaPath = (Join-Path $PSScriptRoot 'List-Schema.json'),
    [switch] $SkipConnect,
    [string] $ReportPath,
    [switch] $PassThru
)

$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'CDPIntake.SharePoint.psm1') -Force

$results = New-Object System.Collections.Generic.List[object]
$schema = Read-CDPListSchema -Path $SchemaPath
$config = Read-CDPConfiguration -Path $ConfigPath
$target = if ($SiteUrl) { $SiteUrl } else { $config.sharePoint.siteUrl }

try {
    if (-not $SkipConnect) {
        $conn = Resolve-CDPConnectionParameters -Configuration $config -BoundParameters $PSBoundParameters
        Connect-CDPSharePoint @conn
        $results.Add((New-CDPResult -Area 'Connect' -Target $conn.SiteUrl -Status Passed -Detail 'Connected'))
    }
    foreach ($r in (Sync-CDPRoleDefinitions -Schema $schema -WhatIf:$WhatIfPreference)) { $results.Add($r) }
    foreach ($r in (Sync-CDPGroups -Schema $schema -Configuration $config -WhatIf:$WhatIfPreference)) { $results.Add($r) }
    foreach ($r in (Sync-CDPListPermissions -Schema $schema -Configuration $config -WhatIf:$WhatIfPreference)) { $results.Add($r) }
    if (-not $WhatIfPreference) {
        foreach ($r in (Test-CDPListPermissions -Schema $schema -Configuration $config)) { $r.Area = "Verify:$($r.Area)"; $results.Add($r) }
    }
}
catch {
    $results.Add((New-CDPResult -Area 'Fatal' -Target $target -Status Failed -Detail $_.Exception.Message))
}

$meta = [ordered]@{
    'Site' = $target
    'List' = $schema.list.title
    'Mode' = $(if ($WhatIfPreference) { 'WhatIf (no changes made)' } else { 'Apply' })
}
$overall = Write-CDPReport -Results $results -Title 'CDP Project Intake - SharePoint permissions' -OutputPath $ReportPath -Metadata $meta
if ($PassThru) { $results }
if ($overall -eq 'Failed') { exit 1 }
exit 0
