<#
.SYNOPSIS
    Read-only validation of a CDP Project Intake SharePoint deployment. Makes no changes.

.DESCRIPTION
    Checks, against List-Schema.json and the configuration file:
      * list exists; attachments/versioning/folder settings
      * every column: internal name, type, required, index, uniqueness, choices, defaults,
        form visibility
      * views exist and "All Requests" is the default
      * permission model: unique list permissions, item-level security, permission levels,
        group grants, associated Members/Visitors revoked, built-in Read role id for lockdown
      * flow automation account can see all items and manage item permissions
      * site regional time zone matches the CDP Business Time Zone
      * (with -IncludeDataChecks) ticket integrity: format, item-ID suffix, uniqueness,
        processed items without a ticket; unique-permission scope count

    Exit code 0 = all checks passed (warnings allowed); 1 = at least one failure.

.EXAMPLE
    ./Validation-Script.ps1 -ConfigPath ../Configuration/Development.json -IncludeDataChecks -ReportPath ../Tests/Results/validation-dev
#>
#Requires -Version 7.2
[CmdletBinding()]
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
    [switch] $IncludeDataChecks,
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

function Invoke-Check([scriptblock] $Block, [string] $Area) {
    try { foreach ($r in (& $Block)) { $results.Add($r) } }
    catch { $results.Add((New-CDPResult -Area $Area -Target 'check' -Status Failed -Detail $_.Exception.Message)) }
}

try {
    if (-not $SkipConnect) {
        $conn = Resolve-CDPConnectionParameters -Configuration $config -BoundParameters $PSBoundParameters
        Connect-CDPSharePoint @conn
        $results.Add((New-CDPResult -Area 'Connect' -Target $conn.SiteUrl -Status Passed -Detail 'Connected'))
    }
    Invoke-Check { Test-CDPListContainer -Schema $schema } 'List'
    if ($null -ne (Get-CDPList -Title $schema.list.title)) {
        Invoke-Check { Test-CDPListFields -Schema $schema } 'Field'
        Invoke-Check { Test-CDPListViews -Schema $schema } 'View'
        Invoke-Check { Test-CDPListPermissions -Schema $schema -Configuration $config } 'Permission'
        if ($config.sharePoint.automationAccount) {
            Invoke-Check { Test-CDPAutomationAccount -Schema $schema -AccountLogin $config.sharePoint.automationAccount } 'Automation'
        }
        Invoke-Check { Test-CDPSiteTimeZone -BusinessTimeZone $config.environmentVariables.cdp_BusinessTimeZone } 'TimeZone'
        if ($IncludeDataChecks) {
            Invoke-Check { Test-CDPTicketIntegrity -Schema $schema } 'Tickets'
            Invoke-Check { Test-CDPUniqueScopes -Schema $schema } 'Permission'
        }
    }
}
catch {
    $results.Add((New-CDPResult -Area 'Fatal' -Target $target -Status Failed -Detail $_.Exception.Message))
}

$meta = [ordered]@{
    'Site'        = $target
    'List'        = $schema.list.title
    'Environment' = $config.environment
    'Data checks' = $(if ($IncludeDataChecks) { 'included' } else { 'skipped (use -IncludeDataChecks)' })
}
$overall = Write-CDPReport -Results $results -Title 'CDP Project Intake - deployment validation' -OutputPath $ReportPath -Metadata $meta
if ($PassThru) { $results }
if ($overall -eq 'Failed') { exit 1 }
exit 0
