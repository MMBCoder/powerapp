<#
.SYNOPSIS
    Runs the offline unit-test suite (Pester 5.5+) and writes NUnit XML + a summary JSON.

.EXAMPLE
    pwsh ./Tests/Run-UnitTests.ps1
.EXAMPLE
    pwsh ./Tests/Run-UnitTests.ps1 -ModulePath C:\Tools\Modules -Verbosity Detailed
#>
#Requires -Version 7.2
[CmdletBinding()]
param(
    [string] $ModulePath,
    [ValidateSet('None', 'Normal', 'Detailed', 'Diagnostic')] [string] $Verbosity = 'Normal',
    [string] $ResultsDirectory = (Join-Path $PSScriptRoot 'Results')
)
$ErrorActionPreference = 'Stop'
if ($ModulePath) { $env:PSModulePath = "$ModulePath$([IO.Path]::PathSeparator)$env:PSModulePath" }
Import-Module Pester -MinimumVersion 5.5.0

if (-not (Test-Path $ResultsDirectory)) { New-Item -ItemType Directory -Path $ResultsDirectory -Force | Out-Null }
$cfg = New-PesterConfiguration
$cfg.Run.Path = Join-Path $PSScriptRoot 'Unit'
$cfg.Run.PassThru = $true
$cfg.Output.Verbosity = $Verbosity
$cfg.TestResult.Enabled = $true
$cfg.TestResult.OutputFormat = 'NUnitXml'
$cfg.TestResult.OutputPath = Join-Path $ResultsDirectory 'unit-tests.nunit.xml'

$result = Invoke-Pester -Configuration $cfg
[ordered]@{
    suite      = 'PowerShell unit tests (Pester)'
    pester     = (Get-Module Pester).Version.ToString()
    powershell = $PSVersionTable.PSVersion.ToString()
    total      = $result.TotalCount
    passed     = $result.PassedCount
    failed     = $result.FailedCount
    skipped    = $result.SkippedCount
    failures   = @($result.Failed | ForEach-Object { '{0} :: {1}' -f ($_.Path -join ' > '), ($_.ErrorRecord | Select-Object -First 1).Exception.Message })
} | ConvertTo-Json -Depth 4 | Set-Content (Join-Path $ResultsDirectory 'unit-tests.summary.json') -Encoding utf8
if ($result.FailedCount -gt 0) { exit 1 }
