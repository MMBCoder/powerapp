<#
.SYNOPSIS
    Snapshots PnP.PowerShell cmdlet/parameter metadata to a JSON fixture used by the unit tests.

.DESCRIPTION
    Tests/Unit/PnPUsage.Tests.ps1 checks every PnP cmdlet and parameter the SharePoint scripts use
    against this snapshot, so a typo or a parameter removed in a new PnP release is caught on any
    machine without connecting to a tenant. Re-run after upgrading PnP.PowerShell.

.EXAMPLE
    pwsh ./Tests/tools/Export-PnPCmdletMetadata.ps1 -ModulePath C:\Modules
#>
#Requires -Version 7.2
[CmdletBinding()]
param(
    [string] $ModulePath,
    [string] $OutputPath = (Join-Path $PSScriptRoot '..\Unit\Fixtures\PnP.PowerShell.cmdlets.json')
)
$ErrorActionPreference = 'Stop'
if ($ModulePath) { $env:PSModulePath = "$ModulePath$([IO.Path]::PathSeparator)$env:PSModulePath" }
$env:PNPPOWERSHELL_UPDATECHECK = 'Off'
$env:PNPPOWERSHELL_DISABLETELEMETRY = 'true'
Import-Module PnP.PowerShell
$module = Get-Module PnP.PowerShell
$common = [System.Management.Automation.PSCmdlet]::CommonParameters + [System.Management.Automation.PSCmdlet]::OptionalCommonParameters

$cmdlets = [ordered]@{}
# NOTE: enumerate with GetEnumerator(). Dot-notation on a dictionary prefers a KEY over the .NET
# property, so `$c.Parameters.Values` returns only the -Values parameter on cmdlets such as
# Set-PnPField, Set-PnPView and Add-PnPListItem (this exact bug produced an incomplete snapshot).
foreach ($c in ($module.ExportedCommands.GetEnumerator() | ForEach-Object Value | Sort-Object Name)) {
    $params = [ordered]@{}
    foreach ($p in ($c.Parameters.GetEnumerator() | ForEach-Object Value | Sort-Object Name)) {
        if ($p.Name -in $common) { continue }
        $params[$p.Name] = [ordered]@{
            type    = $p.ParameterType.FullName
            aliases = @($p.Aliases)
            sets    = @($p.ParameterSets.Keys | Sort-Object)
        }
    }
    $cmdlets[$c.Name] = [ordered]@{ parameters = $params }
}
$doc = [ordered]@{
    module      = 'PnP.PowerShell'
    version     = $module.Version.ToString()
    generatedOn = (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd')
    powershell  = $PSVersionTable.PSVersion.ToString()
    cmdletCount = $cmdlets.Count
    cmdlets     = $cmdlets
}
$dir = Split-Path -Parent $OutputPath
if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
$doc | ConvertTo-Json -Depth 8 -Compress | Set-Content -Path $OutputPath -Encoding utf8
"Wrote $($cmdlets.Count) cmdlets from PnP.PowerShell $($module.Version) to $OutputPath"
