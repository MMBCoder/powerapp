<#
.SYNOPSIS
    Idempotently provisions the CDP_Project_Intake SharePoint list in any Microsoft 365 tenant.

.DESCRIPTION
    Implements the provisioning contract of the CDP Project Intake solution:
      1. Connect to the target SharePoint site (tenant's own Entra app registration).
      2. Create the list if it does not exist (Custom List template, URL Lists/CDP_Project_Intake).
      3. Enable native attachments, versioning; disable folders.
      4. Create missing columns with fixed internal names (from List-Schema.json).
      5. Configure choice values (adds missing values; never deletes existing ones).
      6. Set defaults.
      7. Configure TicketNumber as indexed + unique (index first, then uniqueness).
      8. Create/refresh the views and set "All Requests" as the default view.
      9. Validate the resulting schema (read-only checks).
     10. Print a success/failure report (and optionally write Markdown + JSON copies).

    Safe to run repeatedly: every step compares desired and actual state and only changes what
    differs. Destructive drift (wrong column type, unexpected extra choices) is reported, never
    "fixed" automatically, because the list is the system of record.

    Use -IncludePermissions to also apply the permission model (same as Set-CDPIntakePermissions.ps1).

.PARAMETER ConfigPath
    Configuration/<Environment>.json. Supplies siteUrl, pnpClientId and group settings.

.PARAMETER SiteUrl
    Overrides sharePoint.siteUrl from the configuration file.

.PARAMETER ClientId
    Overrides tenant.pnpClientId. Application (client) ID of the tenant's PnP Entra app.

.PARAMETER SkipConnect
    Use the current PnP connection (for pipelines that connect beforehand, and for unit tests).

.EXAMPLE
    ./Provision-CDPProjectIntake.ps1 -ConfigPath ../Configuration/Development.json -WhatIf

.EXAMPLE
    ./Provision-CDPProjectIntake.ps1 -ConfigPath ../Configuration/Development.json -IncludePermissions -ReportPath ../Tests/Results/provision-dev

.EXAMPLE
    ./Provision-CDPProjectIntake.ps1 -SiteUrl https://fabrikam.sharepoint.com/sites/Intake -ClientId 11111111-2222-3333-4444-555555555555 -Tenant fabrikam.onmicrosoft.com -Thumbprint ABCDEF...

.NOTES
    Requires PowerShell 7.4+ and PnP.PowerShell 2.x/3.x. The signed-in account needs Site Owner
    (Full Control) on the target site to create lists, permission levels and groups.
#>
#Requires -Version 7.2
[CmdletBinding(SupportsShouldProcess)]
param(
    [string] $ConfigPath,
    [string] $SiteUrl,
    [string] $ClientId,
    [string] $Tenant,
    [string] $Thumbprint,
    [string] $CertificatePath,
    [securestring] $CertificatePassword,
    [switch] $DeviceLogin,
    [string] $SchemaPath = (Join-Path $PSScriptRoot 'List-Schema.json'),
    [switch] $IncludePermissions,
    [switch] $SkipConnect,
    [string] $ReportPath,
    [switch] $PassThru
)

$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'CDPIntake.SharePoint.psm1') -Force

$results = New-Object System.Collections.Generic.List[object]
$started = Get-Date
$schema = Read-CDPListSchema -Path $SchemaPath
$config = if ($ConfigPath) { Read-CDPConfiguration -Path $ConfigPath } else { $null }
$target = if ($SiteUrl) { $SiteUrl } else { Get-CDPProp (Get-CDPProp $config 'sharePoint') 'siteUrl' '(current connection)' }

try {
    if (-not $SkipConnect) {
        $conn = Resolve-CDPConnectionParameters -Configuration $config -BoundParameters $PSBoundParameters
        Connect-CDPSharePoint @conn
        $results.Add((New-CDPResult -Area 'Connect' -Target $conn.SiteUrl -Status Passed -Detail 'Connected'))
    }

    foreach ($r in (Sync-CDPListContainer -Schema $schema -WhatIf:$WhatIfPreference)) { $results.Add($r) }
    $listExists = $null -ne (Get-CDPList -Title $schema.list.title)

    if ($listExists) {
        foreach ($r in (Sync-CDPListFields -Schema $schema -WhatIf:$WhatIfPreference)) { $results.Add($r) }
        foreach ($r in (Sync-CDPListViews -Schema $schema -WhatIf:$WhatIfPreference)) { $results.Add($r) }

        if ($IncludePermissions) {
            if ($null -eq $config) { throw '-IncludePermissions requires -ConfigPath (group names and members come from the configuration).' }
            $tenantId = $null
            foreach ($r in (Sync-CDPRoleDefinitions -Schema $schema -WhatIf:$WhatIfPreference)) { $results.Add($r) }
            foreach ($r in (Sync-CDPGroups -Schema $schema -Configuration $config -TenantId $tenantId -WhatIf:$WhatIfPreference)) { $results.Add($r) }
            foreach ($r in (Sync-CDPListPermissions -Schema $schema -Configuration $config -WhatIf:$WhatIfPreference)) { $results.Add($r) }
        }

        if (-not $WhatIfPreference) {
            # Step 9: validate what is now in SharePoint, independently of what the sync reported.
            foreach ($r in (Test-CDPListContainer -Schema $schema)) { $r.Area = "Verify:$($r.Area)"; $results.Add($r) }
            foreach ($r in (Test-CDPListFields -Schema $schema)) { $r.Area = "Verify:$($r.Area)"; $results.Add($r) }
            foreach ($r in (Test-CDPListViews -Schema $schema)) { $r.Area = "Verify:$($r.Area)"; $results.Add($r) }
        }
    }
    elseif (-not $WhatIfPreference) {
        $results.Add((New-CDPResult -Area 'List' -Target $schema.list.title -Status Failed -Detail 'List not available after provisioning'))
    }
}
catch {
    $results.Add((New-CDPResult -Area 'Fatal' -Target $target -Status Failed -Detail $_.Exception.Message))
}

$listId = ''
try { $l = Get-CDPList -Title $schema.list.title; if ($l) { $listId = [string]$l.Id } } catch { Write-Verbose $_.Exception.Message }

$meta = [ordered]@{
    'Site'        = $target
    'List'        = $schema.list.title
    'List ID'     = $(if ($listId) { $listId } else { 'n/a' })
    'Schema'      = "v$($schema.schemaVersion) ($(Split-Path -Leaf $SchemaPath))"
    'Permissions' = $(if ($IncludePermissions) { 'applied' } else { 'not requested (run Set-CDPIntakePermissions.ps1)' })
    'Mode'        = $(if ($WhatIfPreference) { 'WhatIf (no changes made)' } else { 'Apply' })
    'Duration'    = ('{0:n1}s' -f ((Get-Date) - $started).TotalSeconds)
}
$overall = Write-CDPReport -Results $results -Title 'CDP Project Intake - SharePoint provisioning' -OutputPath $ReportPath -Metadata $meta

if ($overall -eq 'Succeeded' -and $listId) {
    Write-Information -InformationAction Continue -MessageData @"

Next steps
  * Environment variable 'CDP SharePoint Site URL'  = $target
  * Environment variable 'CDP SharePoint List Name' = $listId   (list ID; the list title also works)
  * Run Set-CDPIntakePermissions.ps1 (if not run with -IncludePermissions), then Validation-Script.ps1.
"@
}

if ($PassThru) { $results }
if ($overall -eq 'Failed') { exit 1 }
exit 0
