<#
.SYNOPSIS
    Creates a pac deployment settings file (environment variable values + connection references)
    for one target tenant/environment from Configuration/<Environment>.json.

.DESCRIPTION
    The output is the exact format produced by `pac solution create-settings` and consumed by
    `pac solution import --settings-file` (and by Azure DevOps / GitHub Power Platform Build Tools).
    It carries tenant-specific VALUES only - the solution itself contains none - and never
    contains credentials: connection IDs identify connections that a tenant administrator created.

    cdp_SharePointListName receives sharePoint.listId when it is set (recommended; printed by
    Provision-CDPProjectIntake.ps1), otherwise the list title.

.EXAMPLE
    ./New-CDPDeploymentSettings.ps1 -ConfigPath ../../Configuration/Test.json
    pac solution import --path CDPProjectIntake_managed.zip --settings-file ../../build/deploymentSettings.Test.json --activate-plugins

.NOTES
    Compatible with Windows PowerShell 5.1 and PowerShell 7.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $ConfigPath,
    [string] $EnvironmentVariablesPath = (Join-Path $PSScriptRoot '..\Environment-Variables.json'),
    [string] $OutputPath,
    [switch] $AllowPlaceholders
)
$ErrorActionPreference = 'Stop'

$config = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
# Only the sections that end up in the settings file must be free of template placeholders.
# Check raw values (ConvertTo-Json in Windows PowerShell escapes '<' as <, hiding tokens).
$usedValues = @($config.environmentVariables.PSObject.Properties | ForEach-Object { [string]$_.Value })
$usedValues += @($config.connectionReferences.PSObject.Properties | ForEach-Object { [string]$_.Value })
$usedValues += [string]$config.sharePoint.listId
$used = $usedValues -join "`n"
if (-not $AllowPlaceholders -and $used -match '<<[^>]+>>') {
    $tokens = ([regex]::Matches($used, '<<[^>]+>>') | ForEach-Object { $_.Value } | Select-Object -Unique) -join ', '
    throw "Configuration '$ConfigPath' still contains placeholders: $tokens"
}
$definitions = (Get-Content -LiteralPath $EnvironmentVariablesPath -Raw | ConvertFrom-Json).environmentVariables

$values = @{}
foreach ($p in $config.environmentVariables.PSObject.Properties) { $values[$p.Name] = [string]$p.Value }
$listId = [string]$config.sharePoint.listId
if ($listId) { $values['cdp_SharePointListName'] = $listId }

$missing = @()
$envVars = @()
foreach ($d in $definitions) {
    $v = ''
    if ($values.ContainsKey($d.schemaName)) { $v = $values[$d.schemaName] }
    if ([string]::IsNullOrWhiteSpace($v)) {
        if ($d.requiredForDeployment) { $missing += $d.schemaName }
        elseif ($null -ne $d.defaultValue) { $v = [string]$d.defaultValue }
    }
    $envVars += [ordered]@{ SchemaName = $d.schemaName; Value = $v }
}
if ($missing.Count -gt 0) { throw "Required environment variable values missing in ${ConfigPath}: $($missing -join ', ')" }

$tz = $values['cdp_BusinessTimeZone']
try { [void][TimeZoneInfo]::FindSystemTimeZoneById($tz) } catch { throw "cdp_BusinessTimeZone '$tz' is not a valid Windows time zone ID." }

$connectors = @{
    cdp_CDPIntakeSharePoint = '/providers/Microsoft.PowerApps/apis/shared_sharepointonline'
    cdp_CDPIntakeOutlook    = '/providers/Microsoft.PowerApps/apis/shared_office365'
}
$connRefs = @()
foreach ($name in ($connectors.Keys | Sort-Object)) {
    $id = ''
    $prop = $config.connectionReferences.PSObject.Properties[$name]
    if ($prop) { $id = [string]$prop.Value }
    $connRefs += [ordered]@{ LogicalName = $name; ConnectionId = $id; ConnectorId = $connectors[$name] }
}

if (-not $OutputPath) {
    $OutputPath = Join-Path (Join-Path $PSScriptRoot '..\..\build') ("deploymentSettings.{0}.json" -f $config.environment)
}
$OutputPath = [IO.Path]::GetFullPath($OutputPath)
$dir = Split-Path -Parent $OutputPath
if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
$doc = [ordered]@{ EnvironmentVariables = $envVars; ConnectionReferences = $connRefs }
$json = $doc | ConvertTo-Json -Depth 5
[IO.File]::WriteAllText([IO.Path]::GetFullPath($OutputPath), $json, (New-Object System.Text.UTF8Encoding($false)))

$unbound = @($connRefs | Where-Object { -not $_.ConnectionId } | ForEach-Object { $_.LogicalName })
Write-Output ("Wrote {0} ({1} environment variables, {2} connection references)" -f $OutputPath, $envVars.Count, $connRefs.Count)
if ($unbound.Count -gt 0) {
    Write-Warning ("Connection references without a ConnectionId: {0}. Bind them in the import wizard, or create the connections first and put their IDs in connectionReferences." -f ($unbound -join ', '))
}
