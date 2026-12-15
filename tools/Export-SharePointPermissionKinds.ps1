<#
.SYNOPSIS
    Exports Microsoft.SharePoint.Client.PermissionKind (name -> bit number) from the SharePoint
    client assembly shipped with PnP.PowerShell into tools/reference/sharepoint-permission-kinds.json.

.DESCRIPTION
    The "CDP - Setup SharePoint List" flow creates the custom permission levels through SharePoint
    REST, which needs BasePermissions High/Low masks. tools/sp_schema.py computes those masks from
    this file, and Tests/Unit/SetupFlow.Tests.ps1 recomputes them independently from the same
    Microsoft-sourced values. Re-run only when upgrading PnP.PowerShell.

.EXAMPLE
    pwsh ./tools/Export-SharePointPermissionKinds.ps1
#>
#Requires -Version 7.2
[CmdletBinding()]
param(
    [string] $OutputPath = (Join-Path $PSScriptRoot 'reference/sharepoint-permission-kinds.json')
)
$ErrorActionPreference = 'Stop'
$env:PNPPOWERSHELL_UPDATECHECK = 'Off'
Import-Module PnP.PowerShell
$module = Get-Module PnP.PowerShell
$type = [Microsoft.SharePoint.Client.PermissionKind]
$kinds = [ordered]@{}
foreach ($name in [Enum]::GetNames($type)) { $kinds[$name] = [int][Enum]::Parse($type, $name) }
$doc = [ordered]@{
    description = 'Microsoft.SharePoint.Client.PermissionKind: permission name -> bit number. The mask of bit n is 2^(n-1); bits 1-32 form BasePermissions.Low and bits 33-64 form BasePermissions.High. EmptyMask and FullMask are markers, not bits.'
    source      = "$($type.Assembly.GetName().Name) $($type.Assembly.GetName().Version) (PnP.PowerShell $($module.Version))"
    exported    = (Get-Date).ToString('yyyy-MM-dd')
    kinds       = $kinds
}
$json = $doc | ConvertTo-Json -Depth 4
[IO.File]::WriteAllText($OutputPath, $json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
"Wrote $($kinds.Count) permission kinds to $OutputPath from $($doc.source)"
