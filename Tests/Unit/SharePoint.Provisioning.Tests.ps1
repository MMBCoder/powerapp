#Requires -Version 7.2
<#
    Unit tests for SharePoint/CDPIntake.SharePoint.psm1 against the in-memory FakePnP module.
    Proves: first-run provisioning, idempotency (second run = zero writes), drift repair and its
    ordering rules, non-destructive handling of conflicts, and the permission model.
#>

BeforeAll {
    $script:Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
    Import-Module (Join-Path $PSScriptRoot 'Fakes\FakePnP.psm1') -Force -Global
    Import-Module (Join-Path $Root 'SharePoint\CDPIntake.SharePoint.psm1') -Force -Global
    $script:Schema = Read-CDPListSchema -Path (Join-Path $Root 'SharePoint\List-Schema.json')
    $script:Config = Read-CDPConfiguration -Path (Join-Path $Root 'Configuration\Development.json') -AllowPlaceholders
    $script:ListTitle = $Schema.list.title

    function script:Invoke-Provisioning {
        $r = @()
        $r += Sync-CDPListContainer -Schema $Schema -Confirm:$false
        $r += Sync-CDPListFields -Schema $Schema -Confirm:$false
        $r += Sync-CDPListViews -Schema $Schema -Confirm:$false
        return $r
    }
    function script:Invoke-Permissions {
        $r = @()
        $r += Sync-CDPRoleDefinitions -Schema $Schema -Confirm:$false
        $r += Sync-CDPGroups -Schema $Schema -Configuration $Config -Confirm:$false
        $r += Sync-CDPListPermissions -Schema $Schema -Configuration $Config -Confirm:$false
        return $r
    }
    function script:Get-FieldXml([string] $Name) { (Get-FakePnPState).Lists[$ListTitle].Fields[$Name] }
    function script:Set-FieldXml([string] $Name, [string] $Xml) { (Get-FakePnPState).Lists[$ListTitle].Fields[$Name] = $Xml }
}

Describe 'List schema file' {
    It 'loads, has unique internal names and the 10 mandated columns' {
        $names = $Schema.fields.internalName
        $names | Should -Contain 'Title'
        foreach ($n in 'Description', 'RequestedBy', 'RequesterEmail', 'SubmissionDate', 'ExpectedGoLiveDate', 'TicketNumber', 'Status', 'FlowProcessingStatus', 'FlowError') {
            $names | Should -Contain $n
        }
        ($names | Group-Object | Where-Object Count -gt 1) | Should -BeNullOrEmpty
    }
    It 'defines TicketNumber as optional, indexed and unique' {
        $t = $Schema.fields | Where-Object internalName -eq 'TicketNumber'
        $t.required | Should -BeFalse
        $t.indexed | Should -BeTrue
        $t.enforceUniqueValues | Should -BeTrue
    }
    It 'defines the mandated choice values and defaults' {
        $s = $Schema.fields | Where-Object internalName -eq 'Status'
        $s.choices | Should -Be @('Submitted', 'Under Review', 'In Progress', 'Completed', 'Rejected')
        $s.defaultValue | Should -Be 'Submitted'
        $f = $Schema.fields | Where-Object internalName -eq 'FlowProcessingStatus'
        $f.choices | Should -Be @('Pending', 'Processed', 'Failed')
        $f.defaultValue | Should -Be 'Pending'
    }
    It 'rejects a schema that enforces uniqueness without an index' {
        $bad = Get-Content (Join-Path $Root 'SharePoint\List-Schema.json') -Raw | ConvertFrom-Json
        ($bad.fields | Where-Object internalName -eq 'TicketNumber').indexed = $false
        $tmp = New-TemporaryFile
        try {
            $bad | ConvertTo-Json -Depth 10 | Set-Content $tmp
            { Read-CDPListSchema -Path $tmp } | Should -Throw '*not indexed*'
        }
        finally { Remove-Item $tmp -Force }
    }
}

Describe 'ConvertTo-CDPFieldXml' {
    It 'produces well-formed CAML with the fixed internal name for <internalName>' -ForEach @(
        (Get-Content (Join-Path $PSScriptRoot '..\..\SharePoint\List-Schema.json') -Raw | ConvertFrom-Json).fields |
            Where-Object { -not ($_.PSObject.Properties['builtIn'] -and $_.builtIn) } |
            ForEach-Object { @{ internalName = $_.internalName; field = $_ } }
    ) {
        [xml]$doc = ConvertTo-CDPFieldXml -Field $field
        $doc.DocumentElement.GetAttribute('Name') | Should -Be $internalName
        $doc.DocumentElement.GetAttribute('StaticName') | Should -Be $internalName
        $doc.DocumentElement.GetAttribute('DisplayName') | Should -Be $field.displayName
        $doc.DocumentElement.GetAttribute('Required') | Should -Be $(if ($field.required) { 'TRUE' } else { 'FALSE' })
    }
    It 'emits Indexed and EnforceUniqueValues for TicketNumber and hides it from forms' {
        [xml]$doc = ConvertTo-CDPFieldXml -Field ($Schema.fields | Where-Object internalName -eq 'TicketNumber')
        $e = $doc.DocumentElement
        $e.GetAttribute('Indexed') | Should -Be 'TRUE'
        $e.GetAttribute('EnforceUniqueValues') | Should -Be 'TRUE'
        $e.GetAttribute('ShowInNewForm') | Should -Be 'FALSE'
        $e.GetAttribute('ShowInEditForm') | Should -Be 'FALSE'
    }
    It 'uses Format=DateOnly for the go-live date and emits CHOICES with a default for Status' {
        ([xml](ConvertTo-CDPFieldXml -Field ($Schema.fields | Where-Object internalName -eq 'ExpectedGoLiveDate'))).DocumentElement.GetAttribute('Format') | Should -Be 'DateOnly'
        [xml]$s = ConvertTo-CDPFieldXml -Field ($Schema.fields | Where-Object internalName -eq 'Status')
        @($s.DocumentElement.SelectNodes('CHOICES/CHOICE') | ForEach-Object InnerText) | Should -Be @('Submitted', 'Under Review', 'In Progress', 'Completed', 'Rejected')
        $s.DocumentElement.SelectSingleNode('Default').InnerText | Should -Be 'Submitted'
    }
    It 'escapes XML-significant characters in descriptions' {
        $f = [pscustomobject]@{ internalName = 'X1'; displayName = 'A & B <c>'; type = 'Text'; required = $false; description = 'Say "hi" & <bye>' }
        { [xml](ConvertTo-CDPFieldXml -Field $f) } | Should -Not -Throw
        ([xml](ConvertTo-CDPFieldXml -Field $f)).DocumentElement.GetAttribute('DisplayName') | Should -Be 'A & B <c>'
    }
}

Describe 'Provisioning on an empty site' {
    BeforeAll {
        Initialize-FakePnP
        $script:First = Invoke-Provisioning
    }
    It 'creates the list and reports no failures' {
        ($First | Where-Object Status -eq 'Failed') | Should -BeNullOrEmpty
        ($First | Where-Object { $_.Area -eq 'List' -and $_.Target -eq $ListTitle }).Status | Should -Be 'Created'
    }
    It 'enables attachments and versioning and disables folders' {
        $l = (Get-FakePnPState).Lists[$ListTitle]
        $l.EnableAttachments | Should -BeTrue
        $l.EnableVersioning | Should -BeTrue
        $l.MajorVersionLimit | Should -Be 100
        $l.EnableFolderCreation | Should -BeFalse
    }
    It 'creates every custom field with its exact internal name' {
        $fields = (Get-FakePnPState).Lists[$ListTitle].Fields
        foreach ($f in $Schema.fields) { $fields.Contains($f.internalName) | Should -BeTrue -Because $f.internalName }
    }
    It 'renames the built-in Title column and caps its length' {
        $t = ConvertFrom-CDPFieldSchemaXml -SchemaXml (Get-FieldXml 'Title')
        $t.DisplayName | Should -Be 'Project Name'
        $t.MaxLength | Should -Be '120'
        $t.Required | Should -BeTrue
    }
    It 'makes TicketNumber indexed and unique' {
        $t = ConvertFrom-CDPFieldSchemaXml -SchemaXml (Get-FieldXml 'TicketNumber')
        $t.Indexed | Should -BeTrue
        $t.EnforceUniqueValues | Should -BeTrue
        $t.Required | Should -BeFalse
    }
    It 'creates the four views with All Requests as the default' {
        $views = (Get-FakePnPState).Lists[$ListTitle].Views
        foreach ($v in 'All Requests', 'Open Requests', 'Needs Attention', 'My Requests') { ($views | Where-Object Title -eq $v) | Should -Not -BeNullOrEmpty }
        ($views | Where-Object DefaultView).Title | Should -Be 'All Requests'
    }
    It 'passes the read-only validation immediately afterwards' {
        $v = @(Test-CDPListContainer -Schema $Schema) + @(Test-CDPListFields -Schema $Schema) + @(Test-CDPListViews -Schema $Schema)
        ($v | Where-Object Status -ne 'Passed') | Should -BeNullOrEmpty
    }
}

Describe 'Idempotency' {
    BeforeAll {
        Initialize-FakePnP
        Invoke-Provisioning | Out-Null
        Clear-FakePnPCallLog
        $script:Second = Invoke-Provisioning
        $script:Writes = Get-FakePnPCallLog
    }
    It 'performs zero write operations on the second run' {
        $Writes | Should -BeNullOrEmpty
    }
    It 'reports every item as Unchanged on the second run' {
        ($Second | Where-Object Status -ne 'Unchanged') | Should -BeNullOrEmpty
    }
    It 'stays idempotent on a third run' {
        Clear-FakePnPCallLog
        Invoke-Provisioning | Out-Null
        Get-FakePnPCallLog | Should -BeNullOrEmpty
    }
}

Describe 'Drift repair' {
    BeforeAll {
        Initialize-FakePnP
        Invoke-Provisioning | Out-Null
        # Simulate manual edits in the SharePoint UI.
        Set-FieldXml 'TicketNumber' '<Field Type="Text" Name="TicketNumber" StaticName="TicketNumber" DisplayName="Ticket Number" Required="FALSE" MaxLength="50" ShowInNewForm="TRUE" ShowInEditForm="FALSE" />'
        Set-FieldXml 'Status' '<Field Type="Choice" Name="Status" StaticName="Status" DisplayName="Status" Required="TRUE" Indexed="TRUE" Format="Dropdown"><Default>Submitted</Default><CHOICES><CHOICE>Submitted</CHOICE><CHOICE>Completed</CHOICE></CHOICES></Field>'
        $l = (Get-FakePnPState).Lists[$ListTitle]
        [xml]$t = $l.Fields['Title']; $t.DocumentElement.SetAttribute('DisplayName', 'Title'); $l.Fields['Title'] = $t.OuterXml
        $l.EnableAttachments = $false
        Clear-FakePnPCallLog
        $script:Repair = Invoke-Provisioning
        $script:Calls = Get-FakePnPCallLog
    }
    It 're-enables attachments' {
        (Get-FakePnPState).Lists[$ListTitle].EnableAttachments | Should -BeTrue
    }
    It 'applies Indexed before EnforceUniqueValues (SharePoint rejects the reverse order)' {
        $ticketCalls = @($Calls | Where-Object { $_.Name -eq 'Set-PnPField' -and $_.Params.Identity -eq 'TicketNumber' })
        $ticketCalls.Count | Should -BeGreaterOrEqual 2
        $ticketCalls[0].Params.Values.Keys | Should -Contain 'Indexed'
        $ticketCalls[1].Params.Values.Keys | Should -Contain 'EnforceUniqueValues'
        (ConvertFrom-CDPFieldSchemaXml -SchemaXml (Get-FieldXml 'TicketNumber')).EnforceUniqueValues | Should -BeTrue
    }
    It 'hides TicketNumber from the SharePoint new form again' {
        (ConvertFrom-CDPFieldSchemaXml -SchemaXml (Get-FieldXml 'TicketNumber')).ShowInNewForm | Should -BeFalse
    }
    It 'adds the missing choices without removing any' {
        $c = (ConvertFrom-CDPFieldSchemaXml -SchemaXml (Get-FieldXml 'Status')).Choices
        foreach ($v in 'Submitted', 'Under Review', 'In Progress', 'Completed', 'Rejected') { $c | Should -Contain $v }
    }
    It 'restores the Project Name display name' {
        (ConvertFrom-CDPFieldSchemaXml -SchemaXml (Get-FieldXml 'Title')).DisplayName | Should -Be 'Project Name'
    }
    It 'converges: the next run makes no writes' {
        Clear-FakePnPCallLog
        Invoke-Provisioning | Out-Null
        Get-FakePnPCallLog | Should -BeNullOrEmpty
    }
}

Describe 'Non-destructive conflict handling' {
    It 'fails (and does not retype) a column that exists with the wrong type' {
        Initialize-FakePnP
        New-PnPList -Title $ListTitle -Template GenericList -Url $Schema.list.url -EnableVersioning | Out-Null
        Add-PnPFieldFromXml -List $ListTitle -FieldXml '<Field Type="Note" Name="TicketNumber" StaticName="TicketNumber" DisplayName="Ticket Number" />' | Out-Null
        Clear-FakePnPCallLog
        $r = Sync-CDPListFields -Schema $Schema -Confirm:$false
        $t = $r | Where-Object Target -eq 'TicketNumber'
        $t.Status | Should -Be 'Failed'
        $t.Detail | Should -Match 'MANUAL REVIEW'
        @(Get-FakePnPCallLog | Where-Object { $_.Params.ContainsKey('Identity') -and $_.Params.Identity -eq 'TicketNumber' }) | Should -BeNullOrEmpty
        (Get-CDPOverallStatus -Results $r) | Should -Be 'Failed'
    }
    It 'warns about, but keeps, choice values that are not in the schema' {
        Initialize-FakePnP
        Invoke-Provisioning | Out-Null
        Set-FieldXml 'Status' ((Get-FieldXml 'Status') -replace '</CHOICES>', '<CHOICE>On Hold</CHOICE></CHOICES>')
        $r = Sync-CDPListFields -Schema $Schema -Confirm:$false
        ($r | Where-Object Target -eq 'Status').Status | Should -Be 'Warning'
        (ConvertFrom-CDPFieldSchemaXml -SchemaXml (Get-FieldXml 'Status')).Choices | Should -Contain 'On Hold'
    }
    It 'passes Choices to Set-PnPField as string[] (reflection assignment would reject object[])' {
        $v = ConvertTo-CDPSetFieldValues -Values @{ Choices = @('a', 'b') }
        $v.Choices.GetType().FullName | Should -Be 'System.String[]'
    }
}

Describe 'WhatIf' {
    It 'makes no changes when -WhatIf is used' {
        Initialize-FakePnP
        Clear-FakePnPCallLog
        $r = Sync-CDPListContainer -Schema $Schema -WhatIf
        ($r | Select-Object -First 1).Status | Should -Be 'WhatIf'
        Get-FakePnPCallLog | Should -BeNullOrEmpty
        (Get-FakePnPState).Lists.Count | Should -Be 0
    }
}

Describe 'Permission model' {
    BeforeAll {
        Initialize-FakePnP
        Invoke-Provisioning | Out-Null
        $script:PermResults = Invoke-Permissions
        $script:State = Get-FakePnPState
        $script:List = $State.Lists[$ListTitle]
    }
    It 'reports no failures' {
        ($PermResults | Where-Object Status -eq 'Failed') | Should -BeNullOrEmpty
    }
    It 'creates the three permission levels with least-privilege rights' {
        $sub = $State.Roles | Where-Object Name -eq 'CDP Intake Submitter'
        $rev = $State.Roles | Where-Object Name -eq 'CDP Intake Reviewer'
        $aut = $State.Roles | Where-Object Name -eq 'CDP Intake Automation'
        $sub.BasePermissions.PermissionNames | Should -Contain 'AddListItems'
        $sub.BasePermissions.PermissionNames | Should -Contain 'EditListItems'
        $sub.BasePermissions.PermissionNames | Should -Not -Contain 'DeleteListItems'
        $sub.BasePermissions.PermissionNames | Should -Not -Contain 'CancelCheckout'
        $rev.BasePermissions.PermissionNames | Should -Contain 'CancelCheckout'
        $rev.BasePermissions.PermissionNames | Should -Not -Contain 'DeleteListItems'
        foreach ($p in 'CancelCheckout', 'ManagePermissions', 'EnumeratePermissions') { $aut.BasePermissions.PermissionNames | Should -Contain $p }
    }
    It 'breaks list inheritance and enforces item-level security (read/edit own items)' {
        $List.HasUniqueRoleAssignments | Should -BeTrue
        $List.ReadSecurity | Should -Be 2
        $List.WriteSecurity | Should -Be 2
    }
    It 'grants each CDP group its level and revokes the site Members/Visitors groups' {
        $g = $State.Groups
        $List.Assignments[$g['CDP Intake Requesters'].Id] | Should -Be @('CDP Intake Submitter')
        $List.Assignments[$g['CDP Intake Reviewers'].Id] | Should -Be @('CDP Intake Reviewer')
        $List.Assignments[$g['CDP Intake Automation'].Id] | Should -Be @('CDP Intake Automation')
        $List.Assignments.ContainsKey($g['CDP Site Members'].Id) | Should -BeFalse
        $List.Assignments.ContainsKey($g['CDP Site Visitors'].Id) | Should -BeFalse
        $List.Assignments[$g['CDP Site Owners'].Id] | Should -Contain 'Full Control'
    }
    It 'resolves EveryoneExceptExternalUsers to the tenant spo-grid-all-users claim' {
        $members = $State.Groups['CDP Intake Requesters'].Members.LoginName
        $members | Should -Contain "c:0-.f|rolemanager|spo-grid-all-users/$($State.TenantId)"
    }
    It 'is idempotent: a second run makes no writes' {
        Clear-FakePnPCallLog
        Invoke-Permissions | Out-Null
        Get-FakePnPCallLog | Should -BeNullOrEmpty
    }
    It 'passes the read-only permission validation' {
        $v = Test-CDPListPermissions -Schema $Schema -Configuration $Config
        ($v | Where-Object Status -eq 'Failed') | Should -BeNullOrEmpty
    }
}

Describe 'Permission model on a non-English site' {
    It 'clones permission levels by role TYPE when built-in names are localised (German)' {
        Initialize-FakePnP -Language de
        Invoke-Provisioning | Out-Null
        $r = Sync-CDPRoleDefinitions -Schema $Schema -Confirm:$false
        ($r | Where-Object Status -eq 'Failed') | Should -BeNullOrEmpty
        $created = (Get-FakePnPCallLog | Where-Object Name -eq 'Add-PnPRoleDefinition')
        @($created).Count | Should -Be 3
        ($created | Select-Object -First 1).Params.Clone.Name | Should -Be 'Mitwirken'
    }
}

Describe 'Existing permission level that drifted' {
    It 'reports Failed instead of silently trusting it' {
        Initialize-FakePnP
        Add-PnPRoleDefinition -RoleName 'CDP Intake Reviewer' -Clone 'Contribute' | Out-Null   # lacks CancelCheckout
        $r = Sync-CDPRoleDefinitions -Schema $Schema -Confirm:$false
        $rev = $r | Where-Object Target -eq 'CDP Intake Reviewer'
        $rev.Status | Should -Be 'Failed'
        $rev.Detail | Should -Match 'CancelCheckout'
    }
}

Describe 'Validation helpers' {
    BeforeAll { Initialize-FakePnP; Invoke-Provisioning | Out-Null }
    It 'flags a missing column' {
        (Get-FakePnPState).Lists[$ListTitle].Fields.Remove('FlowError')
        $r = Test-CDPListFields -Schema $Schema
        ($r | Where-Object Target -eq 'FlowError').Status | Should -Be 'Failed'
    }
    It 'accepts a site in the same time zone as the business time zone' {
        (Test-CDPSiteTimeZone -BusinessTimeZone 'India Standard Time').Status | Should -Be 'Passed'
    }
    It 'warns when the site time zone differs' {
        (Test-CDPSiteTimeZone -BusinessTimeZone 'GMT Standard Time').Status | Should -Be 'Warning'
    }
    It 'fails an invalid Windows time zone ID' {
        (Test-CDPSiteTimeZone -BusinessTimeZone 'Mars Standard Time').Status | Should -Be 'Failed'
    }
    It 'audits ticket integrity: duplicates, foreign suffixes and processed items without a ticket' {
        Add-FakeListItem -List $ListTitle -Id 1 -TicketNumber 'CDP-261213115430-000001'
        Add-FakeListItem -List $ListTitle -Id 2 -TicketNumber 'CDP-261213115430-000001'     # another item's ticket
        Add-FakeListItem -List $ListTitle -Id 3 -TicketNumber ''                              # processed, no ticket
        Add-FakeListItem -List $ListTitle -Id 4 -TicketNumber '' -FlowProcessingStatus 'Pending'
        $r = Test-CDPTicketIntegrity -Schema $Schema
        ($r | Where-Object Target -eq 'Format and suffix').Status | Should -Be 'Failed'
        ($r | Where-Object Target -eq 'Uniqueness').Status | Should -Be 'Failed'
        ($r | Where-Object Target -eq 'Processed without ticket').Detail | Should -Match '\b3\b'
    }
    It 'counts unique-permission scopes against the thresholds' {
        (Test-CDPUniqueScopes -Schema $Schema).Status | Should -Be 'Passed'
    }
}
