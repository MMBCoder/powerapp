#Requires -Version 7.2
<#
    Configuration contract: every Configuration/*.json validates against configuration.schema.json,
    uses real Windows time zone IDs, contains no secrets, and Development/Test describe two
    genuinely different tenants (portability).
#>

BeforeDiscovery {
    $root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
    $script:ConfigFiles = Get-ChildItem (Join-Path $root 'Configuration') -Filter *.json -File |
        Where-Object Name -ne 'configuration.schema.json' |
        ForEach-Object { @{ Name = $_.Name; Path = $_.FullName } }
}

BeforeAll {
    $script:Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
    Import-Module (Join-Path $Root 'SharePoint\CDPIntake.SharePoint.psm1') -Force -Global
    $script:SchemaFile = Join-Path $Root 'Configuration\configuration.schema.json'
}

Describe 'Configuration file <Name>' -ForEach $ConfigFiles {
    BeforeAll { $script:Cfg = Get-Content $Path -Raw | ConvertFrom-Json }

    It 'validates against configuration.schema.json' {
        Test-Json -Path $Path -SchemaFile $SchemaFile -ErrorAction SilentlyContinue | Should -BeTrue
    }
    It 'uses a valid Windows time zone ID' {
        { [TimeZoneInfo]::FindSystemTimeZoneById($Cfg.environmentVariables.cdp_BusinessTimeZone) } | Should -Not -Throw
    }
    It 'contains no secrets or credentials' {
        $raw = Get-Content $Path -Raw
        $raw | Should -Not -Match '(?i)"(password|passwd|secret|clientsecret|client_secret|apikey|api_key|token)"\s*:'
        $raw | Should -Not -Match '-----BEGIN'
    }
    It 'keeps the SharePoint site URL consistent between scripts and environment variables' {
        $Cfg.environmentVariables.cdp_SharePointSiteUrl | Should -Be $Cfg.sharePoint.siteUrl
    }
}

Describe 'Placeholder protection' {
    It 'refuses to run scripts against an unfilled production template' {
        { Read-CDPConfiguration -Path (Join-Path $Root 'Configuration\Production.Template.json') } | Should -Throw '*placeholders*'
    }
    It 'allows structural inspection with -AllowPlaceholders' {
        (Read-CDPConfiguration -Path (Join-Path $Root 'Configuration\Production.Template.json') -AllowPlaceholders).environment | Should -Be 'Production'
    }
}

Describe 'Multi-tenant portability of the sample configurations' {
    BeforeAll {
        $script:Dev = Get-Content (Join-Path $Root 'Configuration\Development.json') -Raw | ConvertFrom-Json
        $script:Tst = Get-Content (Join-Path $Root 'Configuration\Test.json') -Raw | ConvertFrom-Json
    }
    It 'targets different tenants, sites, mailboxes, time zones and branding' {
        $Dev.tenant.tenantDomain | Should -Not -Be $Tst.tenant.tenantDomain
        $Dev.sharePoint.siteUrl | Should -Not -Be $Tst.sharePoint.siteUrl
        $Dev.environmentVariables.cdp_TeamEmail | Should -Not -Be $Tst.environmentVariables.cdp_TeamEmail
        $Dev.environmentVariables.cdp_BusinessTimeZone | Should -Not -Be $Tst.environmentVariables.cdp_BusinessTimeZone
        $Dev.environmentVariables.cdp_PrimaryColor | Should -Not -Be $Tst.environmentVariables.cdp_PrimaryColor
    }
    It 'uses the same list internal name everywhere (schema portability)' {
        $Dev.sharePoint.listTitle | Should -Be 'CDP_Project_Intake'
        $Tst.sharePoint.listTitle | Should -Be 'CDP_Project_Intake'
    }
}
