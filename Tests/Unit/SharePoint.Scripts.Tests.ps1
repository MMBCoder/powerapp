#Requires -Version 7.2
<#
    End-to-end tests of the three operator scripts (Provision, Set-Permissions, Validation) running
    against the in-memory FakePnP site with -SkipConnect. Verifies exit codes, the "safe to run
    multiple times" contract at script level, -WhatIf, and that validation fails on drift.
#>

BeforeAll {
    $script:Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
    Import-Module (Join-Path $PSScriptRoot 'Fakes\FakePnP.psm1') -Force -Global
    $script:Provision = Join-Path $Root 'SharePoint\Provision-CDPProjectIntake.ps1'
    $script:Permissions = Join-Path $Root 'SharePoint\Set-CDPIntakePermissions.ps1'
    $script:Validation = Join-Path $Root 'SharePoint\Validation-Script.ps1'
    # A filled-in copy of the Development config (the committed one carries a client-id placeholder).
    $cfg = Get-Content (Join-Path $Root 'Configuration\Development.json') -Raw | ConvertFrom-Json
    $cfg.tenant.pnpClientId = '11111111-2222-3333-4444-555555555555'
    $script:ConfigPath = Join-Path ([IO.Path]::GetTempPath()) "cdp-dev-config-$([guid]::NewGuid()).json"
    $cfg | ConvertTo-Json -Depth 10 | Set-Content $ConfigPath
    $script:ReportBase = Join-Path ([IO.Path]::GetTempPath()) "cdp-report-$([guid]::NewGuid())"
}

AfterAll {
    Remove-Item $ConfigPath -ErrorAction SilentlyContinue
    Get-ChildItem ([IO.Path]::GetTempPath()) -Filter 'cdp-report-*' | Remove-Item -ErrorAction SilentlyContinue
}

Describe 'Provision-CDPProjectIntake.ps1' {
    BeforeAll { Initialize-FakePnP }
    It 'provisions an empty site and exits 0' {
        $r = & $Provision -ConfigPath $ConfigPath -SkipConnect -IncludePermissions -PassThru -ReportPath $ReportBase 6>$null
        $LASTEXITCODE | Should -Be 0
        ($r | Where-Object Status -eq 'Failed') | Should -BeNullOrEmpty
        ($r | Where-Object { $_.Area -like 'Verify:*' }).Count | Should -BeGreaterThan 15
    }
    It 'writes Markdown and JSON copies of the report' {
        Test-Path "$ReportBase.md" | Should -BeTrue
        (Get-Content "$ReportBase.json" -Raw | ConvertFrom-Json).result | Should -Be 'Succeeded'
    }
    It 'is safe to run again: second run makes no writes and exits 0' {
        Clear-FakePnPCallLog
        $r = & $Provision -ConfigPath $ConfigPath -SkipConnect -IncludePermissions -PassThru 6>$null
        $LASTEXITCODE | Should -Be 0
        Get-FakePnPCallLog | Should -BeNullOrEmpty
        ($r | Where-Object { $_.Area -notlike 'Verify:*' -and $_.Status -notin 'Unchanged' }) | Should -BeNullOrEmpty
    }
    It 'makes no changes with -WhatIf on a fresh site' {
        Initialize-FakePnP
        & $Provision -ConfigPath $ConfigPath -SkipConnect -WhatIf 6>$null | Out-Null
        Get-FakePnPCallLog | Should -BeNullOrEmpty
        (Get-FakePnPState).Lists.Count | Should -Be 0
    }
}

Describe 'Set-CDPIntakePermissions.ps1' {
    It 'applies the permission model after provisioning and exits 0' {
        Initialize-FakePnP
        & $Provision -ConfigPath $ConfigPath -SkipConnect 6>$null | Out-Null
        $r = & $Permissions -ConfigPath $ConfigPath -SkipConnect -PassThru 6>$null
        $LASTEXITCODE | Should -Be 0
        ($r | Where-Object Status -eq 'Failed') | Should -BeNullOrEmpty
        (Get-FakePnPState).Lists['CDP_Project_Intake'].ReadSecurity | Should -Be 2
    }
    It 'fails cleanly when the list has not been provisioned' {
        Initialize-FakePnP
        $r = & $Permissions -ConfigPath $ConfigPath -SkipConnect -PassThru 6>$null
        $LASTEXITCODE | Should -Be 1
        ($r | Where-Object Status -eq 'Failed') | Should -Not -BeNullOrEmpty
    }
}

Describe 'Validation-Script.ps1' {
    It 'passes on a correctly provisioned site (exit 0)' {
        Initialize-FakePnP
        & $Provision -ConfigPath $ConfigPath -SkipConnect -IncludePermissions 6>$null | Out-Null
        $r = & $Validation -ConfigPath $ConfigPath -SkipConnect -IncludeDataChecks -PassThru 6>$null
        $LASTEXITCODE | Should -Be 0
        ($r | Where-Object Status -eq 'Failed') | Should -BeNullOrEmpty
    }
    It 'confirms the automation account can see all items and manage item permissions' {
        $r = & $Validation -ConfigPath $ConfigPath -SkipConnect -PassThru 6>$null
        $auto = @($r | Where-Object Area -eq 'Automation')
        $auto.Count | Should -Be 5
        ($auto | Where-Object Status -ne 'Passed') | Should -BeNullOrEmpty
    }
    It 'detects an automation account that lacks Override List Behaviors' {
        $g = (Get-FakePnPState).Groups['CDP Intake Automation']
        $g.Members.Clear()
        $r = & $Validation -ConfigPath $ConfigPath -SkipConnect -PassThru 6>$null
        $LASTEXITCODE | Should -Be 1
        ($r | Where-Object { $_.Area -eq 'Automation' -and $_.Target -eq 'CancelCheckout' }).Status | Should -Be 'Failed'
        Add-PnPGroupMember -Group 'CDP Intake Automation' -LoginName 'svc-cdpintake-dev@contoso.com'
    }
    It 'fails (exit 1) when someone switches item-level security off' {
        (Get-FakePnPState).Lists['CDP_Project_Intake'].ReadSecurity = 1
        $r = & $Validation -ConfigPath $ConfigPath -SkipConnect -PassThru 6>$null
        $LASTEXITCODE | Should -Be 1
        ($r | Where-Object { $_.Target -eq 'Item-level security' }).Status | Should -Be 'Failed'
    }
    It 'never writes to SharePoint' {
        Clear-FakePnPCallLog
        & $Validation -ConfigPath $ConfigPath -SkipConnect -IncludeDataChecks 6>$null | Out-Null
        Get-FakePnPCallLog | Should -BeNullOrEmpty
    }
}
