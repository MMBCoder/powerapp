<#
.SYNOPSIS
    In-memory fake of the PnP.PowerShell cmdlets used by SharePoint/CDPIntake.SharePoint.psm1.

.DESCRIPTION
    Lets the provisioning/permission/validation logic run end-to-end without a tenant so the
    unit tests can prove idempotency (a second run performs no writes), drift repair, ordering
    rules and failure handling. It simulates the SharePoint behaviours the module depends on:

      * fields keyed by internal name with SchemaXml as the source of truth
        (Add-PnPFieldFromXml honours Name=, mirroring AddFieldInternalNameHint)
      * EnforceUniqueValues is rejected unless the field is already indexed
      * Set-PnPField -Values requires string[] for Choices (reflection-assignment semantics)
      * BreakRoleInheritance with CopyRoleAssignments copies site assignments to the list
      * permission levels cloned from a base role by object, with Include/Exclude
      * role names can be localised (Initialize-FakePnP -Language de) to prove role-TYPE lookup

    Parameter names match PnP.PowerShell 3.5.0 (verified separately by PnPUsage.Tests.ps1).
    Every write cmdlet is recorded in the call log returned by Get-FakePnPCallLog.
#>
Set-StrictMode -Version Latest

$script:State = $null
$script:Calls = $null

$script:ContributorPermissions = @(
    'ViewListItems', 'AddListItems', 'EditListItems', 'DeleteListItems', 'OpenItems', 'ViewVersions', 'DeleteVersions',
    'ManagePersonalViews', 'ViewFormPages', 'Open', 'ViewPages', 'BrowseDirectories', 'BrowseUserInfo',
    'AddDelPrivateWebParts', 'UpdatePersonalWebParts', 'UseClientIntegration', 'UseRemoteAPIs', 'CreateAlerts', 'EditMyUserInfo'
)

function Initialize-FakePnP {
    [CmdletBinding()]
    param([ValidateSet('en', 'de')] [string] $Language = 'en', [int] $SiteTimeZoneBias = -330)
    $names = if ($Language -eq 'de') {
        @{ Administrator = 'Vollzugriff'; WebDesigner = 'Entwerfen'; Editor = 'Bearbeiten'; Contributor = 'Mitwirken'; Reader = 'Lesen'; Guest = 'Beschränkter Zugriff' }
    }
    else {
        @{ Administrator = 'Full Control'; WebDesigner = 'Design'; Editor = 'Edit'; Contributor = 'Contribute'; Reader = 'Read'; Guest = 'Limited Access' }
    }
    $all = @('ViewListItems', 'AddListItems', 'EditListItems', 'DeleteListItems', 'ApproveItems', 'OpenItems', 'ViewVersions', 'DeleteVersions', 'CancelCheckout', 'ManagePersonalViews', 'ManageLists', 'ViewFormPages', 'Open', 'ViewPages', 'AddAndCustomizePages', 'BrowseDirectories', 'BrowseUserInfo', 'ManagePermissions', 'EnumeratePermissions', 'ManageWeb', 'UseClientIntegration', 'UseRemoteAPIs', 'CreateAlerts', 'EditMyUserInfo', 'CreateGroups', 'AddDelPrivateWebParts', 'UpdatePersonalWebParts')
    $roles = New-Object System.Collections.Generic.List[object]
    $roles.Add((New-FakeRole -Id 1073741829 -Name $names.Administrator -Type 'Administrator' -Permissions $all))
    $roles.Add((New-FakeRole -Id 1073741828 -Name $names.WebDesigner -Type 'WebDesigner' -Permissions ($script:ContributorPermissions + 'ManageLists', 'ApproveItems', 'CancelCheckout', 'AddAndCustomizePages')))
    $roles.Add((New-FakeRole -Id 1073741830 -Name $names.Editor -Type 'Editor' -Permissions ($script:ContributorPermissions + 'ManageLists')))
    $roles.Add((New-FakeRole -Id 1073741827 -Name $names.Contributor -Type 'Contributor' -Permissions $script:ContributorPermissions))
    $roles.Add((New-FakeRole -Id 1073741826 -Name $names.Reader -Type 'Reader' -Permissions @('ViewListItems', 'OpenItems', 'ViewVersions', 'ViewFormPages', 'Open', 'ViewPages', 'BrowseUserInfo', 'UseClientIntegration', 'UseRemoteAPIs', 'CreateAlerts')))
    $roles.Add((New-FakeRole -Id 1073741825 -Name $names.Guest -Type 'Guest' -Permissions @('Open', 'BrowseUserInfo')))

    $script:State = @{
        Lists          = @{}
        Roles          = $roles
        Groups         = [ordered]@{
            'CDP Site Owners'   = [pscustomobject]@{ Id = 3; Title = 'CDP Site Owners'; Members = (New-Object System.Collections.Generic.List[object]) }
            'CDP Site Members'  = [pscustomobject]@{ Id = 5; Title = 'CDP Site Members'; Members = (New-Object System.Collections.Generic.List[object]) }
            'CDP Site Visitors' = [pscustomobject]@{ Id = 4; Title = 'CDP Site Visitors'; Members = (New-Object System.Collections.Generic.List[object]) }
        }
        SiteAssignments = @{ 3 = @($names.Administrator); 5 = @($names.Editor); 4 = @($names.Reader) }
        NextGroupId    = 10
        NextListNumber = 1
        TenantId       = '72f988bf-0000-4000-8000-00000000cd01'
        SiteTimeZone   = [pscustomobject]@{ Description = '(UTC+05:30) Chennai, Kolkata, Mumbai, New Delhi'; Information = [pscustomobject]@{ Bias = $SiteTimeZoneBias } }
        Items          = @{}
    }
    $script:Calls = New-Object System.Collections.Generic.List[object]
}

function New-FakeRole([int] $Id, [string] $Name, [string] $Type, [string[]] $Permissions) {
    [pscustomobject]@{
        Id              = $Id
        Name            = $Name
        RoleTypeKind    = $Type
        Description     = ''
        BasePermissions = [pscustomobject]@{ PermissionNames = [string[]]($Permissions | Select-Object -Unique) }
    }
}

function Add-FakeCall([string] $Name, [hashtable] $Params) { $script:Calls.Add([pscustomobject]@{ Name = $Name; Params = $Params }) }
function Get-FakePnPCallLog { $script:Calls.ToArray() }
function Clear-FakePnPCallLog { $script:Calls.Clear() }
function Get-FakePnPState { $script:State }

function Get-FakeList([string] $Identity) {
    $l = $script:State.Lists[$Identity]
    if ($null -eq $l) { throw "List '$Identity' does not exist at site with URL 'https://fake.sharepoint.com/sites/cdp'." }
    return $l
}

function New-FakeFieldObject($List, [string] $InternalName) {
    $xml = $List.Fields[$InternalName]
    [xml]$doc = $xml
    $obj = [pscustomobject]@{
        InternalName = $InternalName
        Title        = $doc.DocumentElement.GetAttribute('DisplayName')
        TypeAsString = $doc.DocumentElement.GetAttribute('Type')
        SchemaXml    = $xml
        ListTitle    = $List.Title
    }
    # CSOM exposes form visibility as methods (Field.SetShowInNewForm/SetShowInEditForm).
    $obj | Add-Member -MemberType ScriptMethod -Name SetShowInNewForm -Value ([scriptblock]::Create("param([bool]`$v) Set-FakeFieldAttribute -ListTitle `$this.ListTitle -InternalName `$this.InternalName -Attribute 'ShowInNewForm' -Value `$v"))
    $obj | Add-Member -MemberType ScriptMethod -Name SetShowInEditForm -Value ([scriptblock]::Create("param([bool]`$v) Set-FakeFieldAttribute -ListTitle `$this.ListTitle -InternalName `$this.InternalName -Attribute 'ShowInEditForm' -Value `$v"))
    return $obj
}

function Set-FakeFieldAttribute([string] $ListTitle, [string] $InternalName, [string] $Attribute, [bool] $Value) {
    Add-FakeCall 'Field.SetShowInForm' @{ List = $ListTitle; Field = $InternalName; Attribute = $Attribute; Value = $Value }
    $l = $script:State.Lists[$ListTitle]
    [xml]$d = $l.Fields[$InternalName]
    $d.DocumentElement.SetAttribute($Attribute, $(if ($Value) { 'TRUE' } else { 'FALSE' }))
    $l.Fields[$InternalName] = $d.OuterXml
}

#region Lists

function Get-PnPList {
    [CmdletBinding()]
    param([Parameter(Position = 0)] $Identity, [string[]] $Includes, $Connection)
    $l = Get-FakeList -Identity ([string]$Identity)
    $obj = [pscustomobject]@{
        Id                       = $l.Id
        Title                    = $l.Title
        Description              = $l.Description
        EnableAttachments        = $l.EnableAttachments
        EnableVersioning         = $l.EnableVersioning
        MajorVersionLimit        = $l.MajorVersionLimit
        EnableFolderCreation     = $l.EnableFolderCreation
        HasUniqueRoleAssignments = $l.HasUniqueRoleAssignments
        ReadSecurity             = $l.ReadSecurity
        WriteSecurity            = $l.WriteSecurity
    }
    # CSOM List.GetUserEffectivePermissions(login) -> ClientResult<BasePermissions>
    $obj | Add-Member -MemberType ScriptMethod -Name GetUserEffectivePermissions -Value ([scriptblock]::Create("param([string]`$login) Get-FakeEffectivePermission -ListTitle `$this.Title -LoginName `$login"))
    return $obj
}

function Get-FakeEffectivePermission([string] $ListTitle, [string] $LoginName) {
    $l = Get-FakeList -Identity $ListTitle
    $source = if ($l.HasUniqueRoleAssignments) { $l.Assignments } else { $script:State.SiteAssignments }
    $names = New-Object System.Collections.Generic.HashSet[string]
    foreach ($g in $script:State.Groups.Values) {
        $isMember = @($g.Members | Where-Object { $_.LoginName -ieq $LoginName -or $_.LoginName -ieq "i:0#.f|membership|$LoginName" }).Count -gt 0
        if (-not $isMember -or -not $source.ContainsKey($g.Id)) { continue }
        foreach ($roleName in $source[$g.Id]) {
            $role = $script:State.Roles | Where-Object Name -eq $roleName | Select-Object -First 1
            foreach ($p in $role.BasePermissions.PermissionNames) { [void]$names.Add($p) }
        }
    }
    [pscustomobject]@{ Value = [pscustomobject]@{ PermissionNames = [string[]]@($names) } }
}

function Get-PnPUser {
    [CmdletBinding()]
    param([Parameter(Position = 0)] $Identity, $Connection)
    $login = [string]$Identity
    if ($login -notlike '*|*') { $login = "i:0#.f|membership|$login" }
    [pscustomobject]@{ LoginName = $login; Email = ([string]$Identity) }
}

function New-PnPList {
    [CmdletBinding()]
    param([Parameter(Mandatory)] [string] $Title, [Parameter(Mandatory)] $Template, [string] $Url, [switch] $EnableVersioning, [switch] $Hidden, [switch] $EnableContentTypes, [switch] $OnQuickLaunch, $Connection)
    Add-FakeCall 'New-PnPList' $PSBoundParameters
    if ($script:State.Lists.ContainsKey($Title)) { throw "A list, survey, discussion board, or document library with the specified title already exists in this Web site." }
    $id = [guid]::new("00000000-0000-0000-0000-{0:D12}" -f $script:State.NextListNumber++)
    $fields = [ordered]@{
        ID          = '<Field Type="Counter" Name="ID" DisplayName="ID" ReadOnly="TRUE" />'
        Title       = '<Field Type="Text" Name="Title" DisplayName="Title" Required="TRUE" MaxLength="255" />'
        Attachments = '<Field Type="Attachments" Name="Attachments" DisplayName="Attachments" />'
        Created     = '<Field Type="DateTime" Name="Created" DisplayName="Created" Format="DateTime" ReadOnly="TRUE" />'
        Author      = '<Field Type="User" Name="Author" DisplayName="Created By" ReadOnly="TRUE" />'
        Modified    = '<Field Type="DateTime" Name="Modified" DisplayName="Modified" Format="DateTime" ReadOnly="TRUE" />'
        Editor      = '<Field Type="User" Name="Editor" DisplayName="Modified By" ReadOnly="TRUE" />'
    }
    $script:State.Lists[$Title] = [pscustomobject]@{
        Id = $id; Title = $Title; Url = $Url; Description = ''
        EnableAttachments = $true; EnableVersioning = [bool]$EnableVersioning; MajorVersionLimit = 50; EnableFolderCreation = $true
        HasUniqueRoleAssignments = $false; ReadSecurity = 1; WriteSecurity = 1
        Fields = $fields
        Views = (New-Object System.Collections.Generic.List[object])
        Assignments = @{}
    }
    $script:State.Lists[$Title].Views.Add([pscustomobject]@{ Title = 'All Items'; ViewFields = @('LinkTitle'); ViewQuery = ''; RowLimit = 30; DefaultView = $true })
    return (Get-PnPList -Identity $Title)
}

function Set-PnPList {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)] $Identity,
        [Nullable[bool]] $EnableAttachments, [Nullable[bool]] $EnableVersioning, [Nullable[bool]] $EnableFolderCreation,
        [Nullable[uint32]] $MajorVersions, [string] $Description,
        [switch] $BreakRoleInheritance, [switch] $CopyRoleAssignments, [switch] $ClearSubscopes,
        [ValidateSet('AllUsersReadAccess', 'AllUsersReadAccessOnItemsTheyCreate')] [string] $ReadSecurity,
        [ValidateSet('WriteAllItems', 'WriteOnlyMyItems', 'WriteNoItems')] [string] $WriteSecurity,
        $Connection
    )
    Add-FakeCall 'Set-PnPList' $PSBoundParameters
    $l = Get-FakeList -Identity ([string]$Identity)
    if ($PSBoundParameters.ContainsKey('EnableAttachments')) { $l.EnableAttachments = [bool]$EnableAttachments }
    if ($PSBoundParameters.ContainsKey('EnableVersioning')) { $l.EnableVersioning = [bool]$EnableVersioning }
    if ($PSBoundParameters.ContainsKey('EnableFolderCreation')) { $l.EnableFolderCreation = [bool]$EnableFolderCreation }
    if ($PSBoundParameters.ContainsKey('MajorVersions')) { $l.MajorVersionLimit = [int]$MajorVersions }
    if ($PSBoundParameters.ContainsKey('Description')) { $l.Description = $Description }
    if ($BreakRoleInheritance) {
        if ($l.HasUniqueRoleAssignments) { throw 'List already has unique role assignments (fake guard: the module should not break twice).' }
        $l.HasUniqueRoleAssignments = $true
        if ($CopyRoleAssignments) { foreach ($k in $script:State.SiteAssignments.Keys) { $l.Assignments[$k] = @($script:State.SiteAssignments[$k]) } }
    }
    if ($ReadSecurity) { $l.ReadSecurity = @{ AllUsersReadAccess = 1; AllUsersReadAccessOnItemsTheyCreate = 2 }[$ReadSecurity] }
    if ($WriteSecurity) { $l.WriteSecurity = @{ WriteAllItems = 1; WriteOnlyMyItems = 2; WriteNoItems = 4 }[$WriteSecurity] }
}

#endregion

#region Fields

function Get-PnPField {
    [CmdletBinding()]
    param([Parameter(Position = 0)] $Identity, $List, $Group, [switch] $InSiteHierarchy, [string[]] $Includes, $Connection)
    $l = Get-FakeList -Identity ([string]$List)
    if ($PSBoundParameters.ContainsKey('Identity')) {
        $name = [string]$Identity
        if (-not $l.Fields.Contains($name)) { throw "Field '$name' does not exist." }
        return (New-FakeFieldObject -List $l -InternalName $name)
    }
    foreach ($k in @($l.Fields.Keys)) { New-FakeFieldObject -List $l -InternalName $k }
}

function Get-PnPProperty {
    [CmdletBinding()]
    param([Parameter(Mandatory)] $ClientObject, [Parameter(Mandatory)] [string[]] $Property, $Connection)
    foreach ($p in $Property) { $ClientObject.$p }
}

function Add-PnPFieldFromXml {
    [CmdletBinding()]
    param([Parameter(Mandatory, Position = 0)] [string] $FieldXml, $List, $Connection)
    Add-FakeCall 'Add-PnPFieldFromXml' $PSBoundParameters
    $l = Get-FakeList -Identity ([string]$List)
    [xml]$doc = $FieldXml
    $name = $doc.DocumentElement.GetAttribute('Name')
    if (-not $name) { throw 'Field XML has no Name attribute.' }
    if ($l.Fields.Contains($name)) { throw "A duplicate field name `"$name`" was found." }
    if ($doc.DocumentElement.GetAttribute('EnforceUniqueValues') -eq 'TRUE' -and $doc.DocumentElement.GetAttribute('Indexed') -ne 'TRUE') {
        throw 'The field must be indexed to enforce unique values.'
    }
    $l.Fields[$name] = $doc.OuterXml
    return (New-FakeFieldObject -List $l -InternalName $name)
}

function Set-PnPField {
    [CmdletBinding()]
    param([Parameter(Position = 0)] $Identity, $List, [hashtable] $Values, [switch] $UpdateExistingLists, $Connection)
    Add-FakeCall 'Set-PnPField' $PSBoundParameters
    $l = Get-FakeList -Identity ([string]$List)
    $name = [string]$Identity
    if (-not $l.Fields.Contains($name)) { throw "Field '$name' does not exist." }
    [xml]$doc = $l.Fields[$name]
    $e = $doc.DocumentElement
    $bool = { param($v) if ([bool]$v) { 'TRUE' } else { 'FALSE' } }
    foreach ($k in $Values.Keys) {
        $v = $Values[$k]
        switch ($k) {
            'Title' { $e.SetAttribute('DisplayName', [string]$v) }
            'Description' { $e.SetAttribute('Description', [string]$v) }
            'Required' { $e.SetAttribute('Required', (& $bool $v)) }
            'Indexed' { $e.SetAttribute('Indexed', (& $bool $v)) }
            'EnforceUniqueValues' {
                if ([bool]$v -and $e.GetAttribute('Indexed') -ne 'TRUE') { throw 'The field must be indexed to enforce unique values.' }
                $e.SetAttribute('EnforceUniqueValues', (& $bool $v))
            }
            'MaxLength' { $e.SetAttribute('MaxLength', [string][int]$v) }
            'NumberOfLines' { $e.SetAttribute('NumLines', [string][int]$v) }
            'RichText' { $e.SetAttribute('RichText', (& $bool $v)) }
            'DisplayFormat' { $e.SetAttribute('Format', [string]$v) }
            'DefaultValue' {
                $node = $e.SelectSingleNode('Default')
                if (-not $node) { $node = $doc.CreateElement('Default'); [void]$e.PrependChild($node) }
                $node.InnerText = [string]$v
            }
            'Choices' {
                if ($v -isnot [string[]]) { throw "Object of type '$($v.GetType().FullName)' cannot be converted to type 'System.String[]'." }
                $choices = $e.SelectSingleNode('CHOICES')
                if ($choices) { [void]$e.RemoveChild($choices) }
                $choices = $doc.CreateElement('CHOICES')
                foreach ($c in $v) { $n = $doc.CreateElement('CHOICE'); $n.InnerText = $c; [void]$choices.AppendChild($n) }
                [void]$e.AppendChild($choices)
            }
            default { throw "Property '$k' not found on the typed field object (fake)." }
        }
    }
    $l.Fields[$name] = $doc.OuterXml
}

function Invoke-PnPQuery { [CmdletBinding()] param([int] $RetryCount, [int] $RetryWait, $Connection) }

#endregion

#region Views

function Get-PnPView {
    [CmdletBinding()]
    param([Parameter(Mandatory)] $List, [Parameter(Position = 0)] $Identity, [string[]] $Includes, $Connection)
    $l = Get-FakeList -Identity ([string]$List)
    if ($PSBoundParameters.ContainsKey('Identity')) { return ($l.Views | Where-Object Title -eq ([string]$Identity) | Select-Object -First 1) }
    foreach ($v in $l.Views) { [pscustomobject]@{ Title = $v.Title; ViewFields = @($v.ViewFields); ViewQuery = $v.ViewQuery; RowLimit = $v.RowLimit; DefaultView = $v.DefaultView } }
}

function Add-PnPView {
    [CmdletBinding()]
    param([Parameter(Mandatory)] $List, [Parameter(Mandatory)] [string] $Title, [string] $Query, [Parameter(Mandatory)] [string[]] $Fields, $ViewType, [uint32] $RowLimit = 30, [switch] $Personal, [switch] $SetAsDefault, [switch] $Paged, [string] $Aggregations, $Connection)
    Add-FakeCall 'Add-PnPView' $PSBoundParameters
    $l = Get-FakeList -Identity ([string]$List)
    if ($l.Views | Where-Object Title -eq $Title) { throw "A view named '$Title' already exists." }
    if ($SetAsDefault) { foreach ($v in $l.Views) { $v.DefaultView = $false } }
    $l.Views.Add([pscustomobject]@{ Title = $Title; ViewFields = @($Fields); ViewQuery = $Query; RowLimit = [int]$RowLimit; DefaultView = [bool]$SetAsDefault })
}

function Set-PnPView {
    [CmdletBinding()]
    param($List, [Parameter(Mandatory)] $Identity, [hashtable] $Values, [string[]] $Fields, [string] $Aggregations, $Connection)
    Add-FakeCall 'Set-PnPView' $PSBoundParameters
    $l = Get-FakeList -Identity ([string]$List)
    $v = $l.Views | Where-Object Title -eq ([string]$Identity) | Select-Object -First 1
    if ($null -eq $v) { throw "View '$Identity' not found." }
    if ($Fields) { $v.ViewFields = @($Fields) }
    if ($Values) {
        foreach ($k in $Values.Keys) {
            switch ($k) {
                'ViewQuery' { $v.ViewQuery = [string]$Values[$k] }
                'RowLimit' { if ($Values[$k] -isnot [uint32]) { throw 'RowLimit must be UInt32.' }; $v.RowLimit = [int]$Values[$k] }
                'DefaultView' { if ([bool]$Values[$k]) { foreach ($o in $l.Views) { $o.DefaultView = $false } }; $v.DefaultView = [bool]$Values[$k] }
                default { throw "Property '$k' not found on View (fake)." }
            }
        }
    }
}

#endregion

#region Roles, groups, permissions

function Get-PnPRoleDefinition {
    [CmdletBinding()]
    param([Parameter(Position = 0)] $Identity, $Connection)
    if ($PSBoundParameters.ContainsKey('Identity')) { return ($script:State.Roles | Where-Object Name -eq ([string]$Identity) | Select-Object -First 1) }
    $script:State.Roles.ToArray()
}

function Add-PnPRoleDefinition {
    [CmdletBinding()]
    param([Parameter(Mandatory)] [string] $RoleName, $Clone, [string[]] $Include, [string[]] $Exclude, [string] $Description, $Connection)
    Add-FakeCall 'Add-PnPRoleDefinition' $PSBoundParameters
    if ($script:State.Roles | Where-Object Name -eq $RoleName) { throw "A permission level named '$RoleName' already exists." }
    $base = if ($Clone -is [string]) { $script:State.Roles | Where-Object Name -eq $Clone | Select-Object -First 1 } else { $Clone }
    if ($null -eq $base) { throw "Role '$Clone' not found." }
    $perms = @($base.BasePermissions.PermissionNames) + @($Include) | Where-Object { $_ -and $_ -notin @($Exclude) } | Select-Object -Unique
    $id = 1073742000 + $script:State.Roles.Count
    $script:State.Roles.Add((New-FakeRole -Id $id -Name $RoleName -Type 'None' -Permissions $perms))
}

function Get-PnPGroup {
    [CmdletBinding()]
    param([Parameter(Position = 0)] $Identity, [switch] $AssociatedMemberGroup, [switch] $AssociatedVisitorGroup, [switch] $AssociatedOwnerGroup, $Connection)
    if ($AssociatedMemberGroup) { return $script:State.Groups['CDP Site Members'] }
    if ($AssociatedVisitorGroup) { return $script:State.Groups['CDP Site Visitors'] }
    if ($AssociatedOwnerGroup) { return $script:State.Groups['CDP Site Owners'] }
    $g = $script:State.Groups[[string]$Identity]
    if ($null -eq $g) { throw 'Group cannot be found.' }
    return $g
}

function New-PnPGroup {
    [CmdletBinding()]
    param([Parameter(Mandatory)] [string] $Title, [string] $Description, $Connection)
    Add-FakeCall 'New-PnPGroup' $PSBoundParameters
    if ($script:State.Groups.Contains($Title)) { throw 'The specified name is already in use.' }
    $g = [pscustomobject]@{ Id = $script:State.NextGroupId++; Title = $Title; Members = (New-Object System.Collections.Generic.List[object]) }
    $script:State.Groups[$Title] = $g
    return $g
}

function Get-PnPGroupMember {
    [CmdletBinding()]
    param([Parameter(Mandatory)] $Group, $User, $Connection)
    $g = $script:State.Groups[[string]$Group]
    if ($null -eq $g) { throw 'Group cannot be found.' }
    $g.Members.ToArray()
}

function Add-PnPGroupMember {
    [CmdletBinding()]
    param([Parameter(Mandatory)] $Group, [string] $LoginName, [string] $EmailAddress, $Connection)
    Add-FakeCall 'Add-PnPGroupMember' $PSBoundParameters
    $g = $script:State.Groups[[string]$Group]
    if ($null -eq $g) { throw 'Group cannot be found.' }
    $claims = if ($LoginName -like '*|*') { $LoginName } else { "i:0#.f|membership|$LoginName" }
    $g.Members.Add([pscustomobject]@{ LoginName = $claims; Email = $(if ($LoginName -like '*@*' -and $LoginName -notlike '*|*') { $LoginName } else { '' }) })
}

function Get-PnPListPermissions {
    [CmdletBinding()]
    param([Parameter(Mandatory)] $Identity, [Parameter(Mandatory)] [int] $PrincipalId, $Connection)
    $l = Get-FakeList -Identity ([string]$Identity)
    $source = if ($l.HasUniqueRoleAssignments) { $l.Assignments } else { $script:State.SiteAssignments }
    if (-not $source.ContainsKey($PrincipalId)) { return }
    foreach ($n in $source[$PrincipalId]) { $script:State.Roles | Where-Object Name -eq $n | Select-Object -First 1 }
}

function Set-PnPListPermission {
    [CmdletBinding()]
    param([Parameter(Mandatory)] $Identity, $Group, $User, [string] $AddRole, [string] $RemoveRole, $Connection)
    Add-FakeCall 'Set-PnPListPermission' $PSBoundParameters
    $l = Get-FakeList -Identity ([string]$Identity)
    if (-not $l.HasUniqueRoleAssignments) { throw 'Fake guard: list permissions changed before inheritance was broken.' }
    $g = $script:State.Groups[[string]$Group]
    if ($null -eq $g) { throw 'Group cannot be found.' }
    $current = @(); if ($l.Assignments.ContainsKey($g.Id)) { $current = @($l.Assignments[$g.Id]) }
    if ($AddRole) {
        if (-not ($script:State.Roles | Where-Object Name -eq $AddRole)) { throw "Role '$AddRole' not found." }
        $current = @($current + $AddRole | Select-Object -Unique)
    }
    if ($RemoveRole) { $current = @($current | Where-Object { $_ -ne $RemoveRole }) }
    if ($current.Count -eq 0) { $l.Assignments.Remove($g.Id) } else { $l.Assignments[$g.Id] = $current }
}

function Get-PnPTenantId { [CmdletBinding()] param($Connection) $script:State.TenantId }

function Get-PnPWeb {
    [CmdletBinding()]
    param([Parameter(Position = 0)] $Identity, [string[]] $Includes, $Connection)
    [pscustomobject]@{ Title = 'CDP'; RegionalSettings = [pscustomobject]@{ TimeZone = $script:State.SiteTimeZone } }
}

#endregion

#region Items (for ticket-integrity tests)

function Add-FakeListItem([string] $List, [int] $Id, [string] $TicketNumber, [string] $FlowProcessingStatus = 'Processed', [bool] $Unique = $false) {
    if (-not $script:State.Items.ContainsKey($List)) { $script:State.Items[$List] = New-Object System.Collections.Generic.List[object] }
    $script:State.Items[$List].Add([pscustomobject]@{ Id = $Id; TicketNumber = $TicketNumber; FlowProcessingStatus = $FlowProcessingStatus; HasUniqueRoleAssignments = $Unique })
}

function Get-PnPListItem {
    [CmdletBinding()]
    param([Parameter(Mandatory)] $List, [string[]] $Fields, [int] $PageSize, $Connection)
    $rows = @(); if ($script:State.Items.ContainsKey([string]$List)) { $rows = $script:State.Items[[string]$List] }
    # A hashtable supports both $item.Id and $item['TicketNumber'], like a CSOM ListItem.
    foreach ($r in $rows) { @{ Id = $r.Id; TicketNumber = $r.TicketNumber; FlowProcessingStatus = $r.FlowProcessingStatus } }
}

function Invoke-PnPSPRestMethod {
    [CmdletBinding()]
    param($Method = 'Get', [Parameter(Mandatory)] [string] $Url, $Content, [string] $ContentType, [string] $Accept, [switch] $Raw, $Connection)
    if ($Url -match "GetByTitle\('([^']+)'\)/items") {
        $list = $Matches[1]
        $rows = @(); if ($script:State.Items.ContainsKey($list)) { $rows = $script:State.Items[$list] }
        return [pscustomobject]@{ value = @($rows | ForEach-Object { [pscustomobject]@{ Id = $_.Id; HasUniqueRoleAssignments = $_.HasUniqueRoleAssignments } }) }
    }
    throw "Fake Invoke-PnPSPRestMethod: unsupported URL $Url"
}

#endregion

Export-ModuleMember -Function @(
    'Initialize-FakePnP', 'Get-FakePnPCallLog', 'Clear-FakePnPCallLog', 'Get-FakePnPState', 'Add-FakeListItem',
    'Get-PnPList', 'New-PnPList', 'Set-PnPList',
    'Get-PnPField', 'Get-PnPProperty', 'Add-PnPFieldFromXml', 'Set-PnPField', 'Invoke-PnPQuery', 'Set-FakeFieldAttribute',
    'Get-PnPView', 'Add-PnPView', 'Set-PnPView',
    'Get-PnPRoleDefinition', 'Add-PnPRoleDefinition', 'Get-PnPGroup', 'New-PnPGroup', 'Get-PnPGroupMember', 'Add-PnPGroupMember',
    'Get-PnPListPermissions', 'Set-PnPListPermission', 'Get-PnPTenantId', 'Get-PnPWeb', 'Get-PnPUser', 'Get-FakeEffectivePermission',
    'Get-PnPListItem', 'Invoke-PnPSPRestMethod'
)
