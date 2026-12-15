<#
.SYNOPSIS
    Shared, idempotent provisioning and validation logic for the CDP_Project_Intake SharePoint list.

.DESCRIPTION
    Used by Provision-CDPProjectIntake.ps1, Set-CDPIntakePermissions.ps1 and Validation-Script.ps1.

    Design rules
      * The desired state lives in List-Schema.json; nothing tenant-specific is hard-coded here.
      * Every Sync-* function compares desired with actual state and changes only what differs,
        so the scripts are safe to run any number of times.
      * Field state is read from SchemaXml (the canonical representation on every tenant) rather
        than from typed CSOM properties, which keeps drift detection identical everywhere.
      * Destructive changes are never made automatically: a column with the wrong type, or choice
        values that exist in SharePoint but not in the schema, are reported for manual review.
      * All SharePoint access goes through PnP.PowerShell cmdlets so the logic can be unit tested
        against an in-memory fake (Tests/Unit/Fakes/FakePnP.psm1).

    Requires PnP.PowerShell 2.x or 3.x (PowerShell 7.4+) when run against a tenant.
#>
#Requires -Version 7.2

Set-StrictMode -Version Latest

#region Connection ------------------------------------------------------------------------------

function Connect-CDPSharePoint {
    <#
    .SYNOPSIS
        Connects PnP.PowerShell to the target site using the tenant's own Entra app registration.
    .DESCRIPTION
        Since September 2024 PnP.PowerShell no longer ships a multi-tenant app, so every tenant
        registers its own (Register-PnPEntraIDAppForInteractiveLogin). Supports interactive,
        device-code and certificate (app-only) sign-in. No credentials are stored anywhere.
    #>
    [CmdletBinding(DefaultParameterSetName = 'Interactive')]
    param(
        [Parameter(Mandatory)] [string] $SiteUrl,
        [Parameter(Mandatory)] [string] $ClientId,
        [Parameter(ParameterSetName = 'DeviceLogin', Mandatory)] [switch] $DeviceLogin,
        [Parameter(ParameterSetName = 'Thumbprint', Mandatory)] [string] $Thumbprint,
        [Parameter(ParameterSetName = 'CertificateFile', Mandatory)] [string] $CertificatePath,
        [Parameter(ParameterSetName = 'CertificateFile')] [securestring] $CertificatePassword,
        [Parameter(ParameterSetName = 'DeviceLogin', Mandatory)]
        [Parameter(ParameterSetName = 'Thumbprint', Mandatory)]
        [Parameter(ParameterSetName = 'CertificateFile', Mandatory)]
        [string] $Tenant
    )
    if ($ClientId -match '^<<.+>>$' -or $ClientId -notmatch '^[0-9a-fA-F-]{36}$') {
        throw "A valid Entra app (client) ID is required for PnP.PowerShell. Register one with Register-PnPEntraIDAppForInteractiveLogin and set tenant.pnpClientId in the configuration file."
    }
    if (-not (Get-Command Connect-PnPOnline -ErrorAction SilentlyContinue)) {
        Import-Module PnP.PowerShell -MinimumVersion 2.0.0 -ErrorAction Stop
    }
    switch ($PSCmdlet.ParameterSetName) {
        'DeviceLogin' { Connect-PnPOnline -Url $SiteUrl -ClientId $ClientId -Tenant $Tenant -DeviceLogin -ErrorAction Stop }
        'Thumbprint' { Connect-PnPOnline -Url $SiteUrl -ClientId $ClientId -Tenant $Tenant -Thumbprint $Thumbprint -ErrorAction Stop }
        'CertificateFile' {
            $p = @{ Url = $SiteUrl; ClientId = $ClientId; Tenant = $Tenant; CertificatePath = $CertificatePath; ErrorAction = 'Stop' }
            if ($CertificatePassword) { $p.CertificatePassword = $CertificatePassword }
            Connect-PnPOnline @p
        }
        default { Connect-PnPOnline -Url $SiteUrl -ClientId $ClientId -Interactive -ErrorAction Stop }
    }
}

function Resolve-CDPConnectionParameters {
    <#
    .SYNOPSIS
        Merges explicit script parameters with Configuration/*.json values.
    #>
    [CmdletBinding()]
    [OutputType([hashtable])]
    param([AllowNull()] $Configuration, [hashtable] $BoundParameters)
    $sp = Get-CDPProp $Configuration 'sharePoint'
    $tenant = Get-CDPProp $Configuration 'tenant'
    $out = @{
        SiteUrl  = if ($BoundParameters.ContainsKey('SiteUrl')) { $BoundParameters.SiteUrl } else { Get-CDPProp $sp 'siteUrl' }
        ClientId = if ($BoundParameters.ContainsKey('ClientId')) { $BoundParameters.ClientId } else { Get-CDPProp $tenant 'pnpClientId' }
    }
    $tenantDomain = if ($BoundParameters.ContainsKey('Tenant')) { $BoundParameters.Tenant } else { Get-CDPProp $tenant 'tenantDomain' }
    foreach ($k in 'Thumbprint', 'CertificatePath', 'CertificatePassword') {
        if ($BoundParameters.ContainsKey($k)) { $out[$k] = $BoundParameters[$k] }
    }
    if ($BoundParameters.ContainsKey('DeviceLogin') -and $BoundParameters.DeviceLogin) { $out.DeviceLogin = $true }
    if ($out.ContainsKey('Thumbprint') -or $out.ContainsKey('CertificatePath') -or $out.ContainsKey('DeviceLogin')) { $out.Tenant = $tenantDomain }
    if (-not $out.SiteUrl) { throw 'SiteUrl is required (parameter or sharePoint.siteUrl in the configuration file).' }
    if (-not $out.ClientId) { throw 'ClientId is required (parameter or tenant.pnpClientId in the configuration file).' }
    return $out
}

#endregion

#region Results ---------------------------------------------------------------------------------

function New-CDPResult {
    <#
    .SYNOPSIS
        Creates one structured step result used by every Sync-*/Test-* function and the report.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)] [string] $Area,
        [Parameter(Mandatory)] [string] $Target,
        [Parameter(Mandatory)]
        [ValidateSet('Created', 'Updated', 'Unchanged', 'Skipped', 'Passed', 'Warning', 'Failed', 'WhatIf')]
        [string] $Status,
        [string] $Detail = ''
    )
    [pscustomobject]@{
        Area      = $Area
        Target    = $Target
        Status    = $Status
        Detail    = $Detail
        Timestamp = [DateTime]::UtcNow.ToString('o')
    }
}

function Get-CDPOverallStatus {
    <#
    .SYNOPSIS
        Returns 'Failed' when any result failed, otherwise 'Succeeded'.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory)] [AllowEmptyCollection()] [object[]] $Results)
    if (@($Results | Where-Object { $_.Status -eq 'Failed' }).Count -gt 0) { return 'Failed' }
    return 'Succeeded'
}

function Write-CDPReport {
    <#
    .SYNOPSIS
        Prints a deployment/validation report and optionally writes Markdown + JSON copies.
    #>
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingWriteHost', '', Justification = 'Interactive, colour-coded operator report.')]
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)] [AllowEmptyCollection()] [object[]] $Results,
        [Parameter(Mandatory)] [string] $Title,
        [string] $OutputPath,
        [hashtable] $Metadata = @{}
    )

    $overall = Get-CDPOverallStatus -Results $Results
    $colour = @{ Created = 'Green'; Updated = 'Cyan'; Unchanged = 'DarkGray'; Skipped = 'DarkYellow'; Passed = 'Green'; Warning = 'Yellow'; Failed = 'Red'; WhatIf = 'Magenta' }

    Write-Host ''
    Write-Host ('=' * 100)
    Write-Host " $Title"
    foreach ($key in ($Metadata.Keys | Sort-Object)) { Write-Host (" {0,-22}: {1}" -f $key, $Metadata[$key]) }
    Write-Host ('=' * 100)
    foreach ($r in $Results) {
        Write-Host ("[{0,-9}] " -f $r.Status) -ForegroundColor $colour[$r.Status] -NoNewline
        Write-Host ("{0,-14} {1,-34} {2}" -f $r.Area, $r.Target, $r.Detail)
    }
    $groups = $Results | Group-Object Status | Sort-Object Name | ForEach-Object { '{0}={1}' -f $_.Name, $_.Count }
    Write-Host ('-' * 100)
    Write-Host (" Summary : {0}" -f ($groups -join '  '))
    Write-Host (" RESULT  : {0}" -f $overall.ToUpperInvariant()) -ForegroundColor ($(if ($overall -eq 'Failed') { 'Red' } else { 'Green' }))
    Write-Host ('=' * 100)

    if ($OutputPath) {
        $dir = Split-Path -Parent $OutputPath
        if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        $md = New-Object System.Text.StringBuilder
        [void]$md.AppendLine("# $Title").AppendLine()
        foreach ($key in ($Metadata.Keys | Sort-Object)) { [void]$md.AppendLine("- **${key}:** $($Metadata[$key])") }
        [void]$md.AppendLine("- **Result:** $overall").AppendLine()
        [void]$md.AppendLine('| Status | Area | Target | Detail |').AppendLine('|---|---|---|---|')
        foreach ($r in $Results) {
            $detail = ($r.Detail -replace '\|', '\|' -replace "`r?`n", ' ')
            [void]$md.AppendLine("| $($r.Status) | $($r.Area) | $($r.Target) | $detail |")
        }
        $mdPath = [IO.Path]::ChangeExtension($OutputPath, '.md')
        $jsonPath = [IO.Path]::ChangeExtension($OutputPath, '.json')
        Set-Content -Path $mdPath -Value $md.ToString() -Encoding utf8
        [pscustomobject]@{ title = $Title; result = $overall; metadata = $Metadata; results = $Results } |
            ConvertTo-Json -Depth 6 | Set-Content -Path $jsonPath -Encoding utf8
    }
    return $overall
}

#endregion

#region Schema and configuration ----------------------------------------------------------------

function Get-CDPProp {
    <#
    .SYNOPSIS
        Strict-mode-safe property accessor for PSCustomObject/hashtable values.
    #>
    [CmdletBinding()]
    param([AllowNull()] $InputObject, [Parameter(Mandatory)] [string] $Name, $Default = $null)
    if ($null -eq $InputObject) { return $Default }
    if ($InputObject -is [System.Collections.IDictionary]) {
        if ($InputObject.Contains($Name)) { return $InputObject[$Name] }
        return $Default
    }
    $p = $InputObject.PSObject.Properties[$Name]
    if ($null -eq $p) { return $Default }
    return $p.Value
}

function Read-CDPListSchema {
    <#
    .SYNOPSIS
        Loads and sanity-checks List-Schema.json.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)] [string] $Path)

    if (-not (Test-Path -LiteralPath $Path)) { throw "List schema not found: $Path" }
    $schema = Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
    foreach ($required in 'list', 'fields', 'views', 'permissions') {
        if ($null -eq (Get-CDPProp $schema $required)) { throw "List schema '$Path' is missing '$required'." }
    }
    $names = @($schema.fields | ForEach-Object { $_.internalName })
    $dupes = $names | Group-Object | Where-Object Count -gt 1
    if ($dupes) { throw "Duplicate internal names in list schema: $($dupes.Name -join ', ')" }
    foreach ($f in $schema.fields) {
        if ((Get-CDPProp $f 'enforceUniqueValues' $false) -and -not (Get-CDPProp $f 'indexed' $false)) {
            throw "Field '$($f.internalName)' enforces unique values but is not indexed. SharePoint requires an index first."
        }
    }
    return $schema
}

function Read-CDPConfiguration {
    <#
    .SYNOPSIS
        Loads a Configuration/*.json file and rejects unreplaced template tokens.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)] [string] $Path, [switch] $AllowPlaceholders)

    if (-not (Test-Path -LiteralPath $Path)) { throw "Configuration file not found: $Path" }
    $raw = Get-Content -LiteralPath $Path -Raw
    if (-not $AllowPlaceholders -and $raw -match '<<[^>]+>>') {
        $tokens = ([regex]::Matches($raw, '<<[^>]+>>') | ForEach-Object Value | Select-Object -Unique) -join ', '
        throw "Configuration '$Path' still contains template placeholders: $tokens"
    }
    return ($raw | ConvertFrom-Json)
}

function Resolve-CDPPrincipalLoginName {
    <#
    .SYNOPSIS
        Converts a configuration principal into a SharePoint login name.
    .DESCRIPTION
        'EveryoneExceptExternalUsers' becomes the tenant-specific spo-grid-all-users claim.
        Claims (c:0..., i:0#...) are passed through. Anything else (UPN or group email) is passed
        to SharePoint's EnsureUser, which resolves users and mail-enabled groups.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory)] [string] $Principal, [string] $TenantId)

    if ($Principal -eq 'EveryoneExceptExternalUsers') {
        if (-not $TenantId) { $TenantId = Get-PnPTenantId }
        return "c:0-.f|rolemanager|spo-grid-all-users/$TenantId"
    }
    return $Principal
}

#endregion

#region Field XML -------------------------------------------------------------------------------

function ConvertTo-CDPBoolString {
    [CmdletBinding()]
    [OutputType([string])]
    param([bool] $Value)
    if ($Value) { 'TRUE' } else { 'FALSE' }
}

function ConvertTo-CDPFieldXml {
    <#
    .SYNOPSIS
        Builds the CAML field definition for one schema field.
    .NOTES
        PnP's list.CreateField(xml) passes AddFieldOptions.AddFieldInternalNameHint, so SharePoint
        honours the Name attribute and the internal name is identical in every tenant.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory)] $Field)

    $esc = { param($v) [System.Security.SecurityElement]::Escape([string]$v) }
    $type = $Field.type
    $attrs = [ordered]@{
        Type        = $type
        Name        = $Field.internalName
        StaticName  = $Field.internalName
        DisplayName = $Field.displayName
        Required    = ConvertTo-CDPBoolString ([bool]$Field.required)
    }
    $description = Get-CDPProp $Field 'description'
    if ($description) { $attrs.Description = $description }
    if (Get-CDPProp $Field 'indexed' $false) { $attrs.Indexed = 'TRUE' }
    if (Get-CDPProp $Field 'enforceUniqueValues' $false) { $attrs.EnforceUniqueValues = 'TRUE' }
    if ($null -ne (Get-CDPProp $Field 'showInNewForm')) { $attrs.ShowInNewForm = ConvertTo-CDPBoolString ([bool]$Field.showInNewForm) }
    if ($null -ne (Get-CDPProp $Field 'showInEditForm')) { $attrs.ShowInEditForm = ConvertTo-CDPBoolString ([bool]$Field.showInEditForm) }

    switch ($type) {
        'Text' { $attrs.MaxLength = [string](Get-CDPProp $Field 'maxLength' 255) }
        'Note' {
            $attrs.NumLines = [string](Get-CDPProp $Field 'numberOfLines' 6)
            $attrs.RichText = ConvertTo-CDPBoolString ([bool](Get-CDPProp $Field 'richText' $false))
            $attrs.AppendOnly = 'FALSE'
            $attrs.UnlimitedLengthInDocumentLibrary = 'FALSE'
        }
        'DateTime' {
            $attrs.Format = Get-CDPProp $Field 'dateFormat' 'DateTime'
            $attrs.FriendlyDisplayFormat = 'Disabled'
        }
        'Choice' {
            $attrs.Format = Get-CDPProp $Field 'format' 'Dropdown'
            $attrs.FillInChoice = 'FALSE'
        }
        'User' {
            $attrs.List = 'UserInfo'
            $attrs.ShowField = 'ImnName'
            $attrs.UserSelectionMode = Get-CDPProp $Field 'userSelectionMode' 'PeopleOnly'
            $attrs.UserSelectionScope = '0'
        }
        'Number' {
            $min = Get-CDPProp $Field 'minimumValue'
            if ($null -ne $min) { $attrs.Min = [string]$min }
            $dec = Get-CDPProp $Field 'decimals'
            if ($null -ne $dec) { $attrs.Decimals = [string]$dec }
        }
    }

    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('<Field')
    foreach ($k in $attrs.Keys) { [void]$sb.Append(" $k=`"$(& $esc $attrs[$k])`"") }
    [void]$sb.Append('>')
    $default = Get-CDPProp $Field 'defaultValue'
    if ($null -ne $default) { [void]$sb.Append("<Default>$(& $esc $default)</Default>") }
    if ($type -eq 'Choice') {
        [void]$sb.Append('<CHOICES>')
        foreach ($c in $Field.choices) { [void]$sb.Append("<CHOICE>$(& $esc $c)</CHOICE>") }
        [void]$sb.Append('</CHOICES>')
    }
    [void]$sb.Append('</Field>')
    return $sb.ToString()
}

function ConvertFrom-CDPFieldSchemaXml {
    <#
    .SYNOPSIS
        Normalises a SharePoint field SchemaXml into a comparable hashtable.
    #>
    [CmdletBinding()]
    [OutputType([hashtable])]
    param([Parameter(Mandatory)] [string] $SchemaXml)

    [xml]$doc = $SchemaXml
    $f = $doc.DocumentElement
    $attr = { param($n) if ($f.HasAttribute($n)) { $f.GetAttribute($n) } else { $null } }
    $bool = { param($n, $default) $v = & $attr $n; if ($null -eq $v) { $default } else { $v -eq 'TRUE' } }

    $choices = @()
    $choiceNodes = $f.SelectNodes('CHOICES/CHOICE')
    if ($choiceNodes) { $choices = @($choiceNodes | ForEach-Object { $_.InnerText }) }
    $defaultNode = $f.SelectSingleNode('Default')

    return @{
        InternalName        = & $attr 'Name'
        DisplayName         = & $attr 'DisplayName'
        Type                = & $attr 'Type'
        Required            = & $bool 'Required' $false
        Indexed             = & $bool 'Indexed' $false
        EnforceUniqueValues = & $bool 'EnforceUniqueValues' $false
        ShowInNewForm       = & $bool 'ShowInNewForm' $true
        ShowInEditForm      = & $bool 'ShowInEditForm' $true
        MaxLength           = & $attr 'MaxLength'
        NumLines            = & $attr 'NumLines'
        RichText            = & $bool 'RichText' $false
        Format              = & $attr 'Format'
        UserSelectionMode   = & $attr 'UserSelectionMode'
        Min                 = & $attr 'Min'
        Decimals            = & $attr 'Decimals'
        DefaultValue        = if ($defaultNode) { $defaultNode.InnerText } else { $null }
        Choices             = $choices
        Description         = & $attr 'Description'
    }
}

function Compare-CDPField {
    <#
    .SYNOPSIS
        Lists the differences between a desired schema field and the actual SchemaXml.
    .OUTPUTS
        Objects with Property, Expected, Actual, Remedy ('SetField', 'FormVisibility', 'AddChoices',
        'Manual') and SetValue (value to pass to Set-PnPField -Values when Remedy is SetField).
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)] $Desired, [Parameter(Mandatory)] [hashtable] $Actual)

    $diffs = New-Object System.Collections.Generic.List[object]
    $add = {
        param($prop, $exp, $act, $remedy, $setValue)
        $diffs.Add([pscustomobject]@{ Property = $prop; Expected = $exp; Actual = $act; Remedy = $remedy; SetValue = $setValue })
    }

    if ($Actual.Type -ne $Desired.type) {
        & $add 'Type' $Desired.type $Actual.Type 'Manual' $null
        return $diffs   # nothing else is meaningful when the type is wrong
    }
    if ($Actual.DisplayName -ne $Desired.displayName) { & $add 'DisplayName' $Desired.displayName $Actual.DisplayName 'SetField' @{ Title = $Desired.displayName } }
    if ($Actual.Required -ne [bool]$Desired.required) { & $add 'Required' ([bool]$Desired.required) $Actual.Required 'SetField' @{ Required = [bool]$Desired.required } }

    $wantIndexed = [bool](Get-CDPProp $Desired 'indexed' $false)
    if ($wantIndexed -and -not $Actual.Indexed) { & $add 'Indexed' $true $false 'SetField' @{ Indexed = $true } }
    $wantUnique = [bool](Get-CDPProp $Desired 'enforceUniqueValues' $false)
    if ($wantUnique -and -not $Actual.EnforceUniqueValues) { & $add 'EnforceUniqueValues' $true $false 'SetField' @{ EnforceUniqueValues = $true } }
    if (-not $wantUnique -and $Actual.EnforceUniqueValues) { & $add 'EnforceUniqueValues' $false $true 'Manual' $null }

    $wantNew = Get-CDPProp $Desired 'showInNewForm'
    if ($null -ne $wantNew -and $Actual.ShowInNewForm -ne [bool]$wantNew) { & $add 'ShowInNewForm' ([bool]$wantNew) $Actual.ShowInNewForm 'FormVisibility' $null }
    $wantEdit = Get-CDPProp $Desired 'showInEditForm'
    if ($null -ne $wantEdit -and $Actual.ShowInEditForm -ne [bool]$wantEdit) { & $add 'ShowInEditForm' ([bool]$wantEdit) $Actual.ShowInEditForm 'FormVisibility' $null }

    switch ($Desired.type) {
        'Text' {
            $want = [int](Get-CDPProp $Desired 'maxLength' 255)
            if ([int]($Actual.MaxLength ?? 255) -ne $want) { & $add 'MaxLength' $want $Actual.MaxLength 'SetField' @{ MaxLength = $want } }
        }
        'Note' {
            $want = [int](Get-CDPProp $Desired 'numberOfLines' 6)
            if ([int]($Actual.NumLines ?? 6) -ne $want) { & $add 'NumberOfLines' $want $Actual.NumLines 'SetField' @{ NumberOfLines = $want } }
            $wantRich = [bool](Get-CDPProp $Desired 'richText' $false)
            if ($Actual.RichText -ne $wantRich) { & $add 'RichText' $wantRich $Actual.RichText 'SetField' @{ RichText = $wantRich } }
        }
        'DateTime' {
            $want = Get-CDPProp $Desired 'dateFormat' 'DateTime'
            if (($Actual.Format ?? 'DateTime') -ne $want) { & $add 'DateFormat' $want $Actual.Format 'SetField' @{ DisplayFormat = $want } }
        }
        'Choice' {
            $missing = @($Desired.choices | Where-Object { $_ -notin $Actual.Choices })
            if ($missing.Count -gt 0) {
                $merged = [string[]]@(@($Actual.Choices) + $missing)
                & $add 'Choices' ($Desired.choices -join ';') ($Actual.Choices -join ';') 'AddChoices' @{ Choices = $merged }
            }
            $extra = @($Actual.Choices | Where-Object { $_ -notin $Desired.choices })
            if ($extra.Count -gt 0) { & $add 'ExtraChoices' '' ($extra -join ';') 'Manual' $null }
        }
        'User' {
            $want = Get-CDPProp $Desired 'userSelectionMode' 'PeopleOnly'
            if ($Actual.UserSelectionMode -and $Actual.UserSelectionMode -ne $want) { & $add 'UserSelectionMode' $want $Actual.UserSelectionMode 'Manual' $null }
        }
    }

    $wantDefault = Get-CDPProp $Desired 'defaultValue'
    if ($null -ne $wantDefault -and $Actual.DefaultValue -ne $wantDefault) { & $add 'DefaultValue' $wantDefault $Actual.DefaultValue 'SetField' @{ DefaultValue = [string]$wantDefault } }

    return $diffs
}

function Set-CDPFieldFormVisibility {
    <#
    .SYNOPSIS
        Applies ShowInNewForm/ShowInEditForm, which CSOM exposes as methods rather than properties.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param(
        [Parameter(Mandatory)] [string] $ListTitle,
        [Parameter(Mandatory)] [string] $InternalName,
        [Nullable[bool]] $ShowInNewForm,
        [Nullable[bool]] $ShowInEditForm
    )
    if (-not $PSCmdlet.ShouldProcess("$ListTitle/$InternalName", 'Set form visibility')) { return }
    $field = Get-PnPField -List $ListTitle -Identity $InternalName
    if ($null -ne $ShowInNewForm) { $field.SetShowInNewForm([bool]$ShowInNewForm) }
    if ($null -ne $ShowInEditForm) { $field.SetShowInEditForm([bool]$ShowInEditForm) }
    Invoke-PnPQuery
}

function ConvertTo-CDPSetFieldValues {
    <#
    .SYNOPSIS
        Converts schema-level values into the exact .NET types Set-PnPField -Values requires.
    .NOTES
        Set-PnPField assigns hashtable values by reflection onto field.TypedObject, so types must
        match the CSOM property: string[] for Choices and the DateTimeFieldFormatType enum for
        DisplayFormat.
    #>
    [CmdletBinding()]
    [OutputType([hashtable])]
    param([Parameter(Mandatory)] [hashtable] $Values)
    $out = @{}
    foreach ($k in $Values.Keys) {
        $v = $Values[$k]
        if ($k -eq 'DisplayFormat') {
            $enumType = 'Microsoft.SharePoint.Client.DateTimeFieldFormatType' -as [type]
            if ($enumType) { $v = [Enum]::Parse($enumType, [string]$v) }
        }
        elseif ($k -eq 'Choices') { $v = [string[]]$v }
        $out[$k] = $v
    }
    return $out
}

#endregion

#region List container --------------------------------------------------------------------------

function Get-CDPList {
    <#
    .SYNOPSIS
        Returns the list or $null without throwing when it does not exist.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)] [string] $Title)
    # Request every property the module reads: CSOM throws on access to a property that was not loaded.
    try { return Get-PnPList -Identity $Title -Includes HasUniqueRoleAssignments, ReadSecurity, WriteSecurity, EnableAttachments, EnableVersioning, MajorVersionLimit, EnableFolderCreation, Description, Id -ErrorAction Stop }
    catch { return $null }
}

function Sync-CDPListContainer {
    <#
    .SYNOPSIS
        Creates the list when missing and enforces attachments, versioning and folder settings.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param([Parameter(Mandatory)] $Schema)

    $results = New-Object System.Collections.Generic.List[object]
    $def = $Schema.list
    $list = Get-CDPList -Title $def.title

    if ($null -eq $list) {
        if ($PSCmdlet.ShouldProcess($def.title, 'Create list')) {
            New-PnPList -Title $def.title -Template GenericList -Url $def.url -EnableVersioning -ErrorAction Stop | Out-Null
            $results.Add((New-CDPResult -Area 'List' -Target $def.title -Status Created -Detail "Created at $($def.url)"))
            $list = Get-CDPList -Title $def.title
            if ($null -eq $list) { throw "List '$($def.title)' could not be read back after creation." }
        }
        else {
            $results.Add((New-CDPResult -Area 'List' -Target $def.title -Status WhatIf -Detail 'Would create list'))
            return $results
        }
    }
    else {
        $results.Add((New-CDPResult -Area 'List' -Target $def.title -Status Unchanged -Detail "Exists (Id $($list.Id))"))
    }

    $settings = [ordered]@{
        EnableAttachments    = [bool]$def.enableAttachments
        EnableVersioning     = [bool](Get-CDPProp $def 'enableVersioning' $true)
        EnableFolderCreation = [bool](Get-CDPProp $def 'enableFolderCreation' $false)
    }
    $changes = @{}
    foreach ($k in $settings.Keys) {
        if ([bool](Get-CDPProp $list $k) -ne $settings[$k]) { $changes[$k] = $settings[$k] }
    }
    $wantVersions = [int](Get-CDPProp $def 'majorVersionLimit' 0)
    if ($settings.EnableVersioning -and $wantVersions -gt 0 -and [int](Get-CDPProp $list 'MajorVersionLimit' 0) -ne $wantVersions) {
        $changes['MajorVersions'] = $wantVersions
    }
    $currentDescription = [string](Get-CDPProp $list 'Description' '')
    if ((Get-CDPProp $def 'description') -and $currentDescription -ne $def.description) { $changes['Description'] = $def.description }

    if ($changes.Count -eq 0) {
        $results.Add((New-CDPResult -Area 'List' -Target 'Settings' -Status Unchanged -Detail 'Attachments, versioning and folder settings already correct'))
    }
    elseif ($PSCmdlet.ShouldProcess($def.title, "Set $($changes.Keys -join ', ')")) {
        $params = @{ Identity = $def.title; ErrorAction = 'Stop' }
        foreach ($k in $changes.Keys) { $params[$k] = $changes[$k] }
        Set-PnPList @params | Out-Null
        $results.Add((New-CDPResult -Area 'List' -Target 'Settings' -Status Updated -Detail (($changes.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" }) -join '; ')))
    }
    else {
        $results.Add((New-CDPResult -Area 'List' -Target 'Settings' -Status WhatIf -Detail "Would set $($changes.Keys -join ', ')"))
    }
    return $results
}

#endregion

#region Fields ----------------------------------------------------------------------------------

function Get-CDPFieldMap {
    <#
    .SYNOPSIS
        Returns a hashtable of InternalName -> SchemaXml for every field on the list.
    #>
    [CmdletBinding()]
    [OutputType([hashtable])]
    param([Parameter(Mandatory)] [string] $ListTitle)
    $map = @{}
    foreach ($f in @(Get-PnPField -List $ListTitle -Includes SchemaXml -ErrorAction Stop)) {
        $xml = [string](Get-CDPProp $f 'SchemaXml' '')
        if (-not $xml) { $xml = [string](Get-PnPProperty -ClientObject $f -Property SchemaXml) }
        $map[[string]$f.InternalName] = $xml
    }
    return $map
}

function Sync-CDPListField {
    <#
    .SYNOPSIS
        Creates or reconciles a single field. Never deletes or retypes a field.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param(
        [Parameter(Mandatory)] [string] $ListTitle,
        [Parameter(Mandatory)] $Field,
        [Parameter(Mandatory)] [hashtable] $FieldMap
    )
    $name = $Field.internalName
    $created = $false

    if (-not $FieldMap.ContainsKey($name)) {
        if ((Get-CDPProp $Field 'builtIn' $false)) {
            return (New-CDPResult -Area 'Field' -Target $name -Status Failed -Detail 'Built-in field is missing from the list. Was the list created from the Custom List template?')
        }
        if (-not $PSCmdlet.ShouldProcess("$ListTitle/$name", 'Add field')) {
            return (New-CDPResult -Area 'Field' -Target $name -Status WhatIf -Detail "Would add $($Field.type) field")
        }
        Add-PnPFieldFromXml -List $ListTitle -FieldXml (ConvertTo-CDPFieldXml -Field $Field) -ErrorAction Stop | Out-Null
        $created = $true
        $refreshed = Get-PnPField -List $ListTitle -Identity $name -Includes SchemaXml -ErrorAction Stop
        $FieldMap[$name] = [string](Get-CDPProp $refreshed 'SchemaXml' '')
    }

    $actual = ConvertFrom-CDPFieldSchemaXml -SchemaXml $FieldMap[$name]
    if ($actual.InternalName -and $actual.InternalName -ne $name) {
        return (New-CDPResult -Area 'Field' -Target $name -Status Failed -Detail "Internal name resolved to '$($actual.InternalName)'. Remove the conflicting field manually.")
    }
    $diffs = @(Compare-CDPField -Desired $Field -Actual $actual)
    $manual = @($diffs | Where-Object Remedy -eq 'Manual')
    $fixable = @($diffs | Where-Object Remedy -ne 'Manual')

    if ($fixable.Count -gt 0) {
        if (-not $PSCmdlet.ShouldProcess("$ListTitle/$name", "Update $($fixable.Property -join ', ')")) {
            return (New-CDPResult -Area 'Field' -Target $name -Status WhatIf -Detail "Would update $($fixable.Property -join ', ')")
        }
        # Indexed must be applied before EnforceUniqueValues (SharePoint rejects the reverse order).
        $ordered = @($fixable | Sort-Object { switch ($_.Property) { 'Indexed' { 0 } 'EnforceUniqueValues' { 1 } default { 2 } } })
        foreach ($d in $ordered) {
            switch ($d.Remedy) {
                'FormVisibility' {
                    $p = @{ ListTitle = $ListTitle; InternalName = $name; Confirm = $false }
                    if ($d.Property -eq 'ShowInNewForm') { $p.ShowInNewForm = [bool]$d.Expected } else { $p.ShowInEditForm = [bool]$d.Expected }
                    Set-CDPFieldFormVisibility @p
                }
                default {
                    Set-PnPField -List $ListTitle -Identity $name -Values (ConvertTo-CDPSetFieldValues -Values $d.SetValue) -ErrorAction Stop | Out-Null
                }
            }
        }
    }

    $detailParts = @()
    if ($fixable.Count -gt 0) { $detailParts += "fixed: $($fixable.Property -join ', ')" }
    if ($manual.Count -gt 0) { $detailParts += 'MANUAL REVIEW: ' + (($manual | ForEach-Object { "$($_.Property) expected '$($_.Expected)' actual '$($_.Actual)'" }) -join '; ') }

    $status = if (@($manual | Where-Object Property -eq 'Type').Count -gt 0) { 'Failed' }
              elseif ($created) { 'Created' }
              elseif ($manual.Count -gt 0) { 'Warning' }
              elseif ($fixable.Count -gt 0) { 'Updated' }
              else { 'Unchanged' }
    $detail = if ($detailParts) { $detailParts -join ' | ' } elseif ($created) { "$($Field.type) '$($Field.displayName)'" } else { 'Matches schema' }
    return (New-CDPResult -Area 'Field' -Target $name -Status $status -Detail $detail)
}

function Sync-CDPListFields {
    <#
    .SYNOPSIS
        Reconciles every field in the schema.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param([Parameter(Mandatory)] $Schema)
    $listTitle = $Schema.list.title
    $map = Get-CDPFieldMap -ListTitle $listTitle
    $results = New-Object System.Collections.Generic.List[object]
    foreach ($field in $Schema.fields) {
        try { $results.Add((Sync-CDPListField -ListTitle $listTitle -Field $field -FieldMap $map -WhatIf:$WhatIfPreference)) }
        catch { $results.Add((New-CDPResult -Area 'Field' -Target $field.internalName -Status Failed -Detail $_.Exception.Message)) }
    }
    return $results
}

#endregion

#region Views -----------------------------------------------------------------------------------

function ConvertTo-CDPNormalizedCaml {
    [CmdletBinding()]
    [OutputType([string])]
    param([AllowNull()] [string] $Caml)
    if (-not $Caml) { return '' }
    return (($Caml -replace '\s+', '') -replace '"', "'").ToUpperInvariant()
}

function Sync-CDPListViews {
    <#
    .SYNOPSIS
        Creates or reconciles views and makes the schema's default view the list default.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param([Parameter(Mandatory)] $Schema)
    $listTitle = $Schema.list.title
    $results = New-Object System.Collections.Generic.List[object]
    $existing = @(Get-PnPView -List $listTitle -Includes ViewFields, ViewQuery, RowLimit, DefaultView -ErrorAction Stop)

    foreach ($v in $Schema.views) {
        try {
            $current = $existing | Where-Object { $_.Title -eq $v.title } | Select-Object -First 1
            $rowLimit = [int](Get-CDPProp $v 'rowLimit' 30)
            $wantDefault = [bool](Get-CDPProp $v 'setAsDefault' $false)
            if ($null -eq $current) {
                if ($PSCmdlet.ShouldProcess("$listTitle/$($v.title)", 'Add view')) {
                    $addViewParams = @{ List = $listTitle; Title = $v.title; Fields = [string[]]$v.fields; Query = $v.query; RowLimit = $rowLimit; ErrorAction = 'Stop' }
                    if (Get-CDPProp $v 'paged' $true) { $addViewParams.Paged = $true }
                    if ($wantDefault) { $addViewParams.SetAsDefault = $true }
                    Add-PnPView @addViewParams | Out-Null
                    $results.Add((New-CDPResult -Area 'View' -Target $v.title -Status Created -Detail "$($v.fields.Count) columns$(if ($wantDefault) { ', default view' })"))
                }
                else { $results.Add((New-CDPResult -Area 'View' -Target $v.title -Status WhatIf -Detail 'Would add view')) }
                continue
            }

            $currentFields = @(Get-CDPProp $current 'ViewFields' @())
            $fieldsDiffer = (($currentFields -join '|') -ne ($v.fields -join '|'))
            $queryDiffers = (ConvertTo-CDPNormalizedCaml (Get-CDPProp $current 'ViewQuery' '')) -ne (ConvertTo-CDPNormalizedCaml $v.query)
            $rowDiffers = [int](Get-CDPProp $current 'RowLimit' 0) -ne $rowLimit
            $defaultDiffers = $wantDefault -and -not [bool](Get-CDPProp $current 'DefaultView' $false)

            $what = @()
            if ($fieldsDiffer) { $what += 'columns' }
            if ($queryDiffers) { $what += 'query' }
            if ($rowDiffers) { $what += 'row limit' }
            if ($defaultDiffers) { $what += 'default' }
            if ($what.Count -eq 0) {
                $results.Add((New-CDPResult -Area 'View' -Target $v.title -Status Unchanged -Detail 'Matches schema'))
                continue
            }
            if (-not $PSCmdlet.ShouldProcess("$listTitle/$($v.title)", "Update $($what -join ', ')")) {
                $results.Add((New-CDPResult -Area 'View' -Target $v.title -Status WhatIf -Detail "Would update $($what -join ', ')"))
                continue
            }
            $values = @{}
            if ($queryDiffers) { $values.ViewQuery = $v.query }
            if ($rowDiffers) { $values.RowLimit = [uint32]$rowLimit }
            if ($defaultDiffers) { $values.DefaultView = $true }
            $setViewParams = @{ List = $listTitle; Identity = $current.Title; ErrorAction = 'Stop' }
            if ($values.Count -gt 0) { $setViewParams.Values = $values }
            if ($fieldsDiffer) { $setViewParams.Fields = [string[]]$v.fields }
            Set-PnPView @setViewParams | Out-Null
            $results.Add((New-CDPResult -Area 'View' -Target $v.title -Status Updated -Detail "Updated $($what -join ', ')"))
        }
        catch { $results.Add((New-CDPResult -Area 'View' -Target $v.title -Status Failed -Detail $_.Exception.Message)) }
    }
    return $results
}

#endregion

#region Permissions -----------------------------------------------------------------------------

function Get-CDPRoleDefinitionPermissionNames {
    <#
    .SYNOPSIS
        Returns the PermissionKind names granted by a role definition.
    #>
    [CmdletBinding()]
    [OutputType([string[]])]
    param([Parameter(Mandatory)] $RoleDefinition)
    $bp = Get-CDPProp $RoleDefinition 'BasePermissions'
    if ($null -eq $bp) { return @() }
    # Fake objects expose names directly; check the property itself (an empty array would unroll to $null).
    if ($bp.PSObject.Properties['PermissionNames']) { return [string[]]@($bp.PermissionNames) }
    $kindType = 'Microsoft.SharePoint.Client.PermissionKind' -as [type]
    if ($null -eq $kindType) { return @() }
    return [string[]]@([Enum]::GetNames($kindType) | Where-Object {
            $_ -notin 'EmptyMask', 'FullMask' -and $bp.Has([Enum]::Parse($kindType, $_))
        })
}

function Sync-CDPRoleDefinitions {
    <#
    .SYNOPSIS
        Creates the custom permission levels by cloning a built-in role found by role TYPE,
        so it works on sites in any language ('Contribute' is localised; RoleTypeKind is not).
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param([Parameter(Mandatory)] $Schema)
    $results = New-Object System.Collections.Generic.List[object]
    $all = @(Get-PnPRoleDefinition -ErrorAction Stop)
    foreach ($rd in $Schema.permissions.roleDefinitions) {
        try {
            $existing = $all | Where-Object { $_.Name -eq $rd.name } | Select-Object -First 1
            if ($null -eq $existing) {
                $base = $all | Where-Object { [string]$_.RoleTypeKind -eq $rd.cloneRoleType } | Select-Object -First 1
                if ($null -eq $base) { throw "No built-in role of type '$($rd.cloneRoleType)' found to clone." }
                if ($PSCmdlet.ShouldProcess($rd.name, "Create permission level from $($base.Name)")) {
                    $p = @{ RoleName = $rd.name; Clone = $base; ErrorAction = 'Stop' }
                    if (@($rd.include).Count -gt 0) { $p.Include = [string[]]$rd.include }
                    if (@($rd.exclude).Count -gt 0) { $p.Exclude = [string[]]$rd.exclude }
                    if (Get-CDPProp $rd 'description') { $p.Description = $rd.description }
                    Add-PnPRoleDefinition @p | Out-Null
                    $results.Add((New-CDPResult -Area 'Role' -Target $rd.name -Status Created -Detail "Clone of $($base.Name) +[$(@($rd.include) -join ',')] -[$(@($rd.exclude) -join ',')]"))
                }
                else { $results.Add((New-CDPResult -Area 'Role' -Target $rd.name -Status WhatIf -Detail 'Would create permission level')) }
                continue
            }
            $granted = Get-CDPRoleDefinitionPermissionNames -RoleDefinition $existing
            $missing = @($rd.include | Where-Object { $_ -notin $granted })
            $unwanted = @($rd.exclude | Where-Object { $_ -in $granted })
            if ($missing.Count -eq 0 -and $unwanted.Count -eq 0) {
                $results.Add((New-CDPResult -Area 'Role' -Target $rd.name -Status Unchanged -Detail 'Permission level exists with required rights'))
            }
            else {
                $results.Add((New-CDPResult -Area 'Role' -Target $rd.name -Status Failed -Detail "Existing permission level differs. Missing: [$($missing -join ',')] Unwanted: [$($unwanted -join ',')]. Edit it in Site permissions > Permission Levels."))
            }
        }
        catch { $results.Add((New-CDPResult -Area 'Role' -Target $rd.name -Status Failed -Detail $_.Exception.Message)) }
    }
    return $results
}

function Get-CDPGroupTitle {
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory)] $Schema, $Configuration, [Parameter(Mandatory)] [string] $Key)
    $def = $Schema.permissions.groups | Where-Object key -eq $Key | Select-Object -First 1
    $cfgGroups = Get-CDPProp (Get-CDPProp $Configuration 'sharePoint') 'groups'
    $cfg = Get-CDPProp $cfgGroups $Key
    $title = Get-CDPProp $cfg 'title'
    if ($title) { return [string]$title }
    return [string]$def.defaultTitle
}

function Sync-CDPGroups {
    <#
    .SYNOPSIS
        Ensures the three SharePoint groups exist and contain the configured members.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param([Parameter(Mandatory)] $Schema, [Parameter(Mandatory)] $Configuration, [string] $TenantId)
    $results = New-Object System.Collections.Generic.List[object]
    foreach ($g in $Schema.permissions.groups) {
        $title = Get-CDPGroupTitle -Schema $Schema -Configuration $Configuration -Key $g.key
        try {
            $group = $null
            try { $group = Get-PnPGroup -Identity $title -ErrorAction Stop } catch { $group = $null }
            if ($null -eq $group) {
                if ($PSCmdlet.ShouldProcess($title, 'Create SharePoint group')) {
                    $p = @{ Title = $title; ErrorAction = 'Stop' }
                    if (Get-CDPProp $g 'description') { $p.Description = $g.description }
                    $group = New-PnPGroup @p
                    $results.Add((New-CDPResult -Area 'Group' -Target $title -Status Created -Detail $g.description))
                }
                else { $results.Add((New-CDPResult -Area 'Group' -Target $title -Status WhatIf -Detail 'Would create group')); continue }
            }
            else { $results.Add((New-CDPResult -Area 'Group' -Target $title -Status Unchanged -Detail 'Exists')) }

            $cfg = Get-CDPProp (Get-CDPProp (Get-CDPProp $Configuration 'sharePoint') 'groups') $g.key
            $members = @(Get-CDPProp $cfg 'members' @())
            if ($members.Count -eq 0) { continue }
            $current = @(Get-PnPGroupMember -Group $title -ErrorAction Stop)
            foreach ($m in $members) {
                $login = Resolve-CDPPrincipalLoginName -Principal $m -TenantId $TenantId
                $present = $current | Where-Object {
                    ([string](Get-CDPProp $_ 'LoginName' '')).ToLowerInvariant().EndsWith(('|' + $login).ToLowerInvariant()) -or
                    ([string](Get-CDPProp $_ 'LoginName' '')) -ieq $login -or
                    ([string](Get-CDPProp $_ 'Email' '')) -ieq $m
                }
                if ($present) { $results.Add((New-CDPResult -Area 'GroupMember' -Target "$title" -Status Unchanged -Detail "$m already a member")); continue }
                if ($PSCmdlet.ShouldProcess($title, "Add member $m")) {
                    Add-PnPGroupMember -Group $title -LoginName $login -ErrorAction Stop
                    $results.Add((New-CDPResult -Area 'GroupMember' -Target "$title" -Status Created -Detail "Added $m"))
                }
                else { $results.Add((New-CDPResult -Area 'GroupMember' -Target "$title" -Status WhatIf -Detail "Would add $m")) }
            }
        }
        catch { $results.Add((New-CDPResult -Area 'Group' -Target $title -Status Failed -Detail $_.Exception.Message)) }
    }
    return $results
}

function Get-CDPListRoleNamesForPrincipal {
    <#
    .SYNOPSIS
        Returns the role names a principal holds directly on the list.
    #>
    [CmdletBinding()]
    [OutputType([string[]])]
    param([Parameter(Mandatory)] [string] $ListTitle, [Parameter(Mandatory)] [int] $PrincipalId)
    try { return [string[]]@(Get-PnPListPermissions -Identity $ListTitle -PrincipalId $PrincipalId -ErrorAction Stop | ForEach-Object { $_.Name }) }
    catch { return @() }
}

function Sync-CDPListPermissions {
    <#
    .SYNOPSIS
        Applies the least-privilege permission model to the list.
    .DESCRIPTION
        1. Break inheritance on the list (copying current assignments so owners keep access).
        2. Grant each CDP group its permission level on the list.
        3. Revoke the site's associated Members/Visitors groups from the list (Edit includes
           Manage Lists, which would let members switch item-level security off).
        4. Enforce item-level security: requesters read and edit only items they created.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param([Parameter(Mandatory)] $Schema, [Parameter(Mandatory)] $Configuration)
    $results = New-Object System.Collections.Generic.List[object]
    $listTitle = $Schema.list.title
    $perm = $Schema.permissions
    $list = Get-CDPList -Title $listTitle
    if ($null -eq $list) {
        $results.Add((New-CDPResult -Area 'Permission' -Target $listTitle -Status Failed -Detail 'List not found. Run Provision-CDPProjectIntake.ps1 first.'))
        return $results
    }

    # 1. Inheritance
    if ([bool](Get-CDPProp $perm 'breakListInheritance' $true)) {
        if ([bool](Get-CDPProp $list 'HasUniqueRoleAssignments' $false)) {
            $results.Add((New-CDPResult -Area 'Permission' -Target 'Inheritance' -Status Unchanged -Detail 'List already has unique permissions'))
        }
        elseif ($PSCmdlet.ShouldProcess($listTitle, 'Break permission inheritance (copy existing assignments)')) {
            $breakParams = @{ Identity = $listTitle; BreakRoleInheritance = $true; ErrorAction = 'Stop' }
            if ([bool](Get-CDPProp $perm 'copyRoleAssignmentsWhenBreaking' $true)) { $breakParams.CopyRoleAssignments = $true }
            Set-PnPList @breakParams | Out-Null
            $results.Add((New-CDPResult -Area 'Permission' -Target 'Inheritance' -Status Updated -Detail 'Broke inheritance; copied existing assignments'))
        }
        else { $results.Add((New-CDPResult -Area 'Permission' -Target 'Inheritance' -Status WhatIf -Detail 'Would break inheritance')) }
    }

    # 2. Group grants
    foreach ($g in $perm.groups) {
        $title = Get-CDPGroupTitle -Schema $Schema -Configuration $Configuration -Key $g.key
        try {
            $group = Get-PnPGroup -Identity $title -ErrorAction Stop
            $roles = Get-CDPListRoleNamesForPrincipal -ListTitle $listTitle -PrincipalId ([int]$group.Id)
            if ($g.role -in $roles) {
                $results.Add((New-CDPResult -Area 'Permission' -Target $title -Status Unchanged -Detail "Has '$($g.role)'"))
            }
            elseif ($PSCmdlet.ShouldProcess($listTitle, "Grant '$($g.role)' to $title")) {
                Set-PnPListPermission -Identity $listTitle -Group $title -AddRole $g.role -ErrorAction Stop
                $results.Add((New-CDPResult -Area 'Permission' -Target $title -Status Updated -Detail "Granted '$($g.role)'"))
            }
            else { $results.Add((New-CDPResult -Area 'Permission' -Target $title -Status WhatIf -Detail "Would grant '$($g.role)'")) }
        }
        catch { $results.Add((New-CDPResult -Area 'Permission' -Target $title -Status Failed -Detail $_.Exception.Message)) }
    }

    # 3. Revoke broad inherited site groups
    $revocations = @()
    if ([bool](Get-CDPProp $perm 'revokeAssociatedMemberGroup' $true)) { $revocations += 'AssociatedMemberGroup' }
    if ([bool](Get-CDPProp $perm 'revokeAssociatedVisitorGroup' $true)) { $revocations += 'AssociatedVisitorGroup' }
    foreach ($which in $revocations) {
        try {
            $groupQuery = @{ ErrorAction = 'Stop' }; $groupQuery[$which] = $true
            $siteGroup = Get-PnPGroup @groupQuery
            if ($null -eq $siteGroup) { continue }
            $roles = @(Get-CDPListRoleNamesForPrincipal -ListTitle $listTitle -PrincipalId ([int]$siteGroup.Id) | Where-Object { $_ -ne 'Limited Access' })
            if ($roles.Count -eq 0) {
                $results.Add((New-CDPResult -Area 'Permission' -Target $siteGroup.Title -Status Unchanged -Detail 'No direct access to the list'))
                continue
            }
            foreach ($role in $roles) {
                if ($PSCmdlet.ShouldProcess($listTitle, "Remove '$role' from $($siteGroup.Title)")) {
                    Set-PnPListPermission -Identity $listTitle -Group $siteGroup.Title -RemoveRole $role -ErrorAction Stop
                    $results.Add((New-CDPResult -Area 'Permission' -Target $siteGroup.Title -Status Updated -Detail "Removed '$role' from the list (least privilege)"))
                }
                else { $results.Add((New-CDPResult -Area 'Permission' -Target $siteGroup.Title -Status WhatIf -Detail "Would remove '$role'")) }
            }
        }
        catch { $results.Add((New-CDPResult -Area 'Permission' -Target $which -Status Warning -Detail $_.Exception.Message)) }
    }

    # 4. Item-level security
    $ils = $Schema.list.itemLevelSecurity
    $wantRead = @{ AllUsersReadAccess = 1; AllUsersReadAccessOnItemsTheyCreate = 2 }[$ils.readSecurity]
    $wantWrite = @{ WriteAllItems = 1; WriteOnlyMyItems = 2; WriteNoItems = 4 }[$ils.writeSecurity]
    $list = Get-CDPList -Title $listTitle
    $haveRead = [int](Get-CDPProp $list 'ReadSecurity' 1)
    $haveWrite = [int](Get-CDPProp $list 'WriteSecurity' 1)
    if ($haveRead -eq $wantRead -and $haveWrite -eq $wantWrite) {
        $results.Add((New-CDPResult -Area 'Permission' -Target 'Item-level security' -Status Unchanged -Detail "Read=$($ils.readSecurity); Write=$($ils.writeSecurity)"))
    }
    elseif ($PSCmdlet.ShouldProcess($listTitle, 'Set item-level security')) {
        Set-PnPList -Identity $listTitle -ReadSecurity $ils.readSecurity -WriteSecurity $ils.writeSecurity -ErrorAction Stop | Out-Null
        $results.Add((New-CDPResult -Area 'Permission' -Target 'Item-level security' -Status Updated -Detail "Read=$($ils.readSecurity); Write=$($ils.writeSecurity)"))
    }
    else { $results.Add((New-CDPResult -Area 'Permission' -Target 'Item-level security' -Status WhatIf -Detail 'Would set item-level security')) }

    return $results
}

#endregion

#region Validation (read-only) ------------------------------------------------------------------

function Test-CDPListContainer {
    [CmdletBinding()]
    param([Parameter(Mandatory)] $Schema)
    $results = New-Object System.Collections.Generic.List[object]
    $def = $Schema.list
    $list = Get-CDPList -Title $def.title
    if ($null -eq $list) {
        $results.Add((New-CDPResult -Area 'List' -Target $def.title -Status Failed -Detail 'List does not exist'))
        return $results
    }
    $results.Add((New-CDPResult -Area 'List' -Target $def.title -Status Passed -Detail "Exists (Id $($list.Id))"))
    $checks = @(
        @{ Name = 'EnableAttachments'; Want = [bool]$def.enableAttachments },
        @{ Name = 'EnableVersioning'; Want = [bool](Get-CDPProp $def 'enableVersioning' $true) },
        @{ Name = 'EnableFolderCreation'; Want = [bool](Get-CDPProp $def 'enableFolderCreation' $false) }
    )
    foreach ($c in $checks) {
        $have = [bool](Get-CDPProp $list $c.Name)
        $status = if ($have -eq $c.Want) { 'Passed' } else { 'Failed' }
        $results.Add((New-CDPResult -Area 'List' -Target $c.Name -Status $status -Detail "expected $($c.Want), actual $have"))
    }
    return $results
}

function Test-CDPListFields {
    [CmdletBinding()]
    param([Parameter(Mandatory)] $Schema)
    $results = New-Object System.Collections.Generic.List[object]
    $map = Get-CDPFieldMap -ListTitle $Schema.list.title
    foreach ($f in $Schema.fields) {
        if (-not $map.ContainsKey($f.internalName)) {
            $results.Add((New-CDPResult -Area 'Field' -Target $f.internalName -Status Failed -Detail 'Missing'))
            continue
        }
        $diffs = @(Compare-CDPField -Desired $f -Actual (ConvertFrom-CDPFieldSchemaXml -SchemaXml $map[$f.internalName]))
        if ($diffs.Count -eq 0) {
            $results.Add((New-CDPResult -Area 'Field' -Target $f.internalName -Status Passed -Detail "$($f.type) '$($f.displayName)'"))
        }
        else {
            $onlyExtraChoices = @($diffs | Where-Object Property -ne 'ExtraChoices').Count -eq 0
            $status = if ($onlyExtraChoices) { 'Warning' } else { 'Failed' }
            $results.Add((New-CDPResult -Area 'Field' -Target $f.internalName -Status $status -Detail (($diffs | ForEach-Object { "$($_.Property): expected '$($_.Expected)' actual '$($_.Actual)'" }) -join '; ')))
        }
    }
    return $results
}

function Test-CDPListViews {
    [CmdletBinding()]
    param([Parameter(Mandatory)] $Schema)
    $results = New-Object System.Collections.Generic.List[object]
    $views = @(Get-PnPView -List $Schema.list.title -Includes DefaultView -ErrorAction Stop)
    foreach ($v in $Schema.views) {
        $current = $views | Where-Object Title -eq $v.title | Select-Object -First 1
        if ($null -eq $current) { $results.Add((New-CDPResult -Area 'View' -Target $v.title -Status Failed -Detail 'Missing')); continue }
        if ([bool](Get-CDPProp $v 'setAsDefault' $false) -and -not [bool](Get-CDPProp $current 'DefaultView' $false)) {
            $results.Add((New-CDPResult -Area 'View' -Target $v.title -Status Failed -Detail 'Exists but is not the default view'))
            continue
        }
        $results.Add((New-CDPResult -Area 'View' -Target $v.title -Status Passed -Detail $(if ([bool](Get-CDPProp $current 'DefaultView' $false)) { 'Exists (default view)' } else { 'Exists' })))
    }
    return $results
}

function Test-CDPListPermissions {
    <#
    .SYNOPSIS
        Read-only verification of the permission model.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)] $Schema, [Parameter(Mandatory)] $Configuration)
    $results = New-Object System.Collections.Generic.List[object]
    $listTitle = $Schema.list.title
    $list = Get-CDPList -Title $listTitle
    if ($null -eq $list) { $results.Add((New-CDPResult -Area 'Permission' -Target $listTitle -Status Failed -Detail 'List does not exist')); return $results }

    $unique = [bool](Get-CDPProp $list 'HasUniqueRoleAssignments' $false)
    $results.Add((New-CDPResult -Area 'Permission' -Target 'Inheritance' -Status $(if ($unique) { 'Passed' } else { 'Failed' }) -Detail $(if ($unique) { 'List has unique permissions' } else { 'List still inherits site permissions' })))

    $ils = $Schema.list.itemLevelSecurity
    $wantRead = @{ AllUsersReadAccess = 1; AllUsersReadAccessOnItemsTheyCreate = 2 }[$ils.readSecurity]
    $wantWrite = @{ WriteAllItems = 1; WriteOnlyMyItems = 2; WriteNoItems = 4 }[$ils.writeSecurity]
    $okIls = ([int](Get-CDPProp $list 'ReadSecurity' 1) -eq $wantRead) -and ([int](Get-CDPProp $list 'WriteSecurity' 1) -eq $wantWrite)
    $results.Add((New-CDPResult -Area 'Permission' -Target 'Item-level security' -Status $(if ($okIls) { 'Passed' } else { 'Failed' }) -Detail "ReadSecurity=$(Get-CDPProp $list 'ReadSecurity') (want $wantRead); WriteSecurity=$(Get-CDPProp $list 'WriteSecurity') (want $wantWrite)"))

    $roles = @(Get-PnPRoleDefinition -ErrorAction Stop)
    foreach ($rd in $Schema.permissions.roleDefinitions) {
        $r = $roles | Where-Object Name -eq $rd.name | Select-Object -First 1
        if ($null -eq $r) { $results.Add((New-CDPResult -Area 'Role' -Target $rd.name -Status Failed -Detail 'Permission level missing')); continue }
        $granted = Get-CDPRoleDefinitionPermissionNames -RoleDefinition $r
        $missing = @($rd.include | Where-Object { $_ -notin $granted })
        $unwanted = @($rd.exclude | Where-Object { $_ -in $granted })
        $ok = ($missing.Count -eq 0 -and $unwanted.Count -eq 0)
        $results.Add((New-CDPResult -Area 'Role' -Target $rd.name -Status $(if ($ok) { 'Passed' } else { 'Failed' }) -Detail $(if ($ok) { 'Required rights present' } else { "Missing [$($missing -join ',')] Unwanted [$($unwanted -join ',')]" })))
    }

    $readerId = [int]$Schema.permissions.itemLockdown.requesterRoleDefinitionId
    $reader = $roles | Where-Object { [int]$_.Id -eq $readerId } | Select-Object -First 1
    $readerOk = ($null -ne $reader) -and ([string]$reader.RoleTypeKind -eq 'Reader')
    $results.Add((New-CDPResult -Area 'Role' -Target "Role id $readerId" -Status $(if ($readerOk) { 'Passed' } else { 'Failed' }) -Detail $(if ($readerOk) { "Built-in Read role ('$($reader.Name)') used by the item lockdown step" } else { 'Built-in Read role id not found; item lockdown would fail' })))

    foreach ($g in $Schema.permissions.groups) {
        $title = Get-CDPGroupTitle -Schema $Schema -Configuration $Configuration -Key $g.key
        try {
            $group = Get-PnPGroup -Identity $title -ErrorAction Stop
            $have = Get-CDPListRoleNamesForPrincipal -ListTitle $listTitle -PrincipalId ([int]$group.Id)
            $ok = $g.role -in $have
            $results.Add((New-CDPResult -Area 'Permission' -Target $title -Status $(if ($ok) { 'Passed' } else { 'Failed' }) -Detail "List roles: [$($have -join ', ')]; expected '$($g.role)'"))
        }
        catch { $results.Add((New-CDPResult -Area 'Permission' -Target $title -Status Failed -Detail "Group missing: $($_.Exception.Message)")) }
    }

    foreach ($which in 'AssociatedMemberGroup', 'AssociatedVisitorGroup') {
        try {
            $p = @{ ErrorAction = 'Stop' }; $p[$which] = $true
            $sg = Get-PnPGroup @p
            if ($null -eq $sg) { continue }
            $have = @(Get-CDPListRoleNamesForPrincipal -ListTitle $listTitle -PrincipalId ([int]$sg.Id) | Where-Object { $_ -ne 'Limited Access' })
            $status = if ($have.Count -eq 0) { 'Passed' } else { 'Warning' }
            $results.Add((New-CDPResult -Area 'Permission' -Target $sg.Title -Status $status -Detail $(if ($have.Count -eq 0) { 'No direct list access' } else { "Still has [$($have -join ', ')] on the list" })))
        }
        catch { Write-Verbose "Could not inspect $which : $($_.Exception.Message)" }
    }
    return $results
}

function Test-CDPAutomationAccount {
    <#
    .SYNOPSIS
        Confirms the flow connection account can see every item and manage item permissions.
    .NOTES
        Without CancelCheckout (Override List Behaviors) the SharePoint trigger only sees items
        the service account created itself - it silently never fires for employees' requests.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)] $Schema, [Parameter(Mandatory)] [string] $AccountLogin)
    $results = New-Object System.Collections.Generic.List[object]
    try {
        $names = @(Get-CDPUserEffectivePermissionNames -ListTitle $Schema.list.title -LoginName $AccountLogin)
        foreach ($need in 'ViewListItems', 'EditListItems', 'CancelCheckout', 'ManagePermissions', 'EnumeratePermissions') {
            $ok = $need -in $names
            $results.Add((New-CDPResult -Area 'Automation' -Target $need -Status $(if ($ok) { 'Passed' } else { 'Failed' }) -Detail "$AccountLogin $(if ($ok) { 'has' } else { 'LACKS' }) $need on the list"))
        }
    }
    catch { $results.Add((New-CDPResult -Area 'Automation' -Target $AccountLogin -Status Warning -Detail "Could not evaluate effective permissions: $($_.Exception.Message)")) }
    return $results
}

function Get-CDPUserEffectivePermissionNames {
    <#
    .SYNOPSIS
        Effective list permissions for a login (CSOM List.GetUserEffectivePermissions).
    #>
    [CmdletBinding()]
    [OutputType([string[]])]
    param([Parameter(Mandatory)] [string] $ListTitle, [Parameter(Mandatory)] [string] $LoginName)
    $user = Get-PnPUser -Identity $LoginName -ErrorAction SilentlyContinue
    $login = if ($user) { $user.LoginName } elseif ($LoginName -like '*|*') { $LoginName } else { "i:0#.f|membership|$LoginName" }
    $list = Get-PnPList -Identity $ListTitle -ErrorAction Stop
    $perm = $list.GetUserEffectivePermissions($login)
    Invoke-PnPQuery
    $value = $perm.Value
    # FakePnP exposes names directly. Test for the PROPERTY, not its value: an empty array returned
    # through the pipeline unrolls to $null and would wrongly fall through to the CSOM branch.
    if ($null -ne $value -and $value.PSObject.Properties['PermissionNames']) { return [string[]]@($value.PermissionNames) }
    $kindType = 'Microsoft.SharePoint.Client.PermissionKind' -as [type]
    return [string[]]@([Enum]::GetNames($kindType) | Where-Object { $_ -notin 'EmptyMask', 'FullMask' -and $value.Has([Enum]::Parse($kindType, $_)) })
}

function Test-CDPSiteTimeZone {
    <#
    .SYNOPSIS
        Compares the site's regional time zone with the configured business time zone.
    .NOTES
        Date-only columns are stored as midnight in the SITE time zone. If the site and the
        CDP Business Time Zone differ, go-live dates can appear one day off in emails.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)] [string] $BusinessTimeZone)
    try { $tz = [TimeZoneInfo]::FindSystemTimeZoneById($BusinessTimeZone) }
    catch { return (New-CDPResult -Area 'TimeZone' -Target $BusinessTimeZone -Status Failed -Detail 'Not a valid Windows time zone ID (also invalid for Power Automate convertTimeZone)') }

    $web = Get-PnPWeb -Includes RegionalSettings.TimeZone -ErrorAction Stop
    $siteTz = $web.RegionalSettings.TimeZone
    $siteBias = [int]$siteTz.Information.Bias                 # minutes; UTC = local + bias
    $businessBias = - [int]$tz.BaseUtcOffset.TotalMinutes
    if ($siteBias -eq $businessBias) {
        return (New-CDPResult -Area 'TimeZone' -Target 'Site vs business' -Status Passed -Detail "Site '$($siteTz.Description)' matches '$BusinessTimeZone' (UTC offset $($tz.BaseUtcOffset))")
    }
    return (New-CDPResult -Area 'TimeZone' -Target 'Site vs business' -Status Warning -Detail "Site '$($siteTz.Description)' (bias $siteBias) differs from '$BusinessTimeZone' (bias $businessBias). Align the site regional settings to avoid date-only shifts.")
}

function Test-CDPTicketIntegrity {
    <#
    .SYNOPSIS
        Audits issued tickets: format, item-ID suffix, uniqueness, and processed items without tickets.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)] $Schema, [int] $PageSize = 2000)
    $results = New-Object System.Collections.Generic.List[object]
    $items = @(Get-PnPListItem -List $Schema.list.title -Fields 'ID', 'TicketNumber', 'FlowProcessingStatus' -PageSize $PageSize -ErrorAction Stop)
    $bad = @(); $missing = @(); $seen = @{}; $dupes = @()
    foreach ($it in $items) {
        $id = [int]$it.Id
        $ticket = [string]$it['TicketNumber']
        $state = $it['FlowProcessingStatus']
        if ($state -isnot [string] -and $null -ne $state) { $state = [string](Get-CDPProp $state 'Value' $state) }
        if ([string]::IsNullOrWhiteSpace($ticket)) {
            if ($state -eq 'Processed') { $missing += $id }
            continue
        }
        if (-not (Test-CDPTicketNumberForItem -TicketNumber $ticket -ItemId $id)) { $bad += "$id=$ticket" }
        if ($seen.ContainsKey($ticket)) { $dupes += $ticket } else { $seen[$ticket] = $id }
    }
    $results.Add((New-CDPResult -Area 'Tickets' -Target 'Format and suffix' -Status $(if ($bad.Count -eq 0) { 'Passed' } else { 'Failed' }) -Detail $(if ($bad.Count -eq 0) { "$($seen.Count) tickets well-formed" } else { "Invalid: $($bad -join ', ')" })))
    $results.Add((New-CDPResult -Area 'Tickets' -Target 'Uniqueness' -Status $(if ($dupes.Count -eq 0) { 'Passed' } else { 'Failed' }) -Detail $(if ($dupes.Count -eq 0) { 'No duplicate tickets' } else { "Duplicates: $($dupes -join ', ')" })))
    $results.Add((New-CDPResult -Area 'Tickets' -Target 'Processed without ticket' -Status $(if ($missing.Count -eq 0) { 'Passed' } else { 'Failed' }) -Detail $(if ($missing.Count -eq 0) { 'None' } else { "Item IDs: $($missing -join ', ')" })))
    return $results
}

function Test-CDPUniqueScopes {
    <#
    .SYNOPSIS
        Counts items with unique permissions (created by the item lockdown step).
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)] $Schema)
    $listTitle = $Schema.list.title
    $count = 0
    $url = "/_api/web/lists/GetByTitle('$($listTitle -replace "'", "''")')/items?`$select=Id,HasUniqueRoleAssignments&`$top=5000"
    while ($url) {
        $page = Invoke-PnPSPRestMethod -Method Get -Url $url -ErrorAction Stop
        foreach ($row in @(Get-CDPProp $page 'value' @())) { if ([bool](Get-CDPProp $row 'HasUniqueRoleAssignments' $false)) { $count++ } }
        $url = Get-CDPProp $page 'odata.nextLink'
    }
    $warn = [int](Get-CDPProp $Schema.permissions 'uniqueScopeWarningThreshold' 4000)
    $fail = [int](Get-CDPProp $Schema.permissions 'uniqueScopeFailureThreshold' 45000)
    $status = if ($count -ge $fail) { 'Failed' } elseif ($count -ge $warn) { 'Warning' } else { 'Passed' }
    return (New-CDPResult -Area 'Permission' -Target 'Unique scopes' -Status $status -Detail "$count items with unique permissions (warn at $warn; SharePoint limit 50,000 per list). Archive old requests before the threshold.")
}

#endregion

#region Ticket number reference implementation --------------------------------------------------

function ConvertTo-CDPTicketNumber {
    <#
    .SYNOPSIS
        Reference implementation of the ticket algorithm used by the CDP - Process Request Core flow.
    .DESCRIPTION
        CDP-<yyMMddHHmmss of Created in the business time zone>-<item ID, minimum 6 digits>.
        Uniqueness comes from the SharePoint item ID (assigned atomically per list); the timestamp
        is informational. Mirrors the flow expression:
          concat('CDP-', convertTimeZone(Created,'UTC',tz,'yyMMddHHmmss'), '-', formatNumber(ID,'000000'))
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory)] [DateTime] $CreatedUtc,
        [Parameter(Mandatory)] [ValidateRange(1, [int]::MaxValue)] [int] $ItemId,
        [string] $TimeZoneId = 'India Standard Time'
    )
    $utc = [DateTime]::SpecifyKind($CreatedUtc.ToUniversalTime(), [DateTimeKind]::Utc)
    $local = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId($utc, $TimeZoneId)
    $stamp = $local.ToString('yyMMddHHmmss', [Globalization.CultureInfo]::InvariantCulture)
    return ('CDP-{0}-{1}' -f $stamp, $ItemId.ToString('000000', [Globalization.CultureInfo]::InvariantCulture))
}

function Test-CDPTicketNumberForItem {
    <#
    .SYNOPSIS
        True when a stored ticket is well-formed AND belongs to the given item ID.
    .DESCRIPTION
        Mirrors the flow's preservation rule: an existing ticket is kept only if it starts with
        'CDP-', has 12 timestamp digits, and ends with '-' + the item's padded ID. Any value that
        fails this test was never issued by the backend for this item.
    #>
    [CmdletBinding()]
    [OutputType([bool])]
    param([AllowEmptyString()] [string] $TicketNumber, [Parameter(Mandatory)] [int] $ItemId)
    if ([string]::IsNullOrWhiteSpace($TicketNumber)) { return $false }
    $suffix = $ItemId.ToString('000000', [Globalization.CultureInfo]::InvariantCulture)
    return [bool]($TicketNumber -cmatch ('^CDP-\d{12}-' + [regex]::Escape($suffix) + '$'))
}

function Get-CDPTicketDecision {
    <#
    .SYNOPSIS
        Idempotency decision used on every (re)processing run: Issue, Preserve or Replace.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [AllowEmptyString()] [AllowNull()] [string] $ExistingTicket,
        [Parameter(Mandatory)] [int] $ItemId,
        [Parameter(Mandatory)] [DateTime] $CreatedUtc,
        [string] $TimeZoneId = 'India Standard Time'
    )
    $expected = ConvertTo-CDPTicketNumber -CreatedUtc $CreatedUtc -ItemId $ItemId -TimeZoneId $TimeZoneId
    $existing = if ($null -eq $ExistingTicket) { '' } else { $ExistingTicket.Trim() }
    if ($existing -eq '') { return [pscustomobject]@{ Decision = 'Issue'; Ticket = $expected } }
    if (Test-CDPTicketNumberForItem -TicketNumber $existing -ItemId $ItemId) { return [pscustomobject]@{ Decision = 'Preserve'; Ticket = $existing } }
    return [pscustomobject]@{ Decision = 'Replace'; Ticket = $expected }
}

#endregion

Export-ModuleMember -Function @(
    'Connect-CDPSharePoint', 'Resolve-CDPConnectionParameters',
    'New-CDPResult', 'Get-CDPOverallStatus', 'Write-CDPReport', 'Get-CDPProp',
    'Read-CDPListSchema', 'Read-CDPConfiguration', 'Resolve-CDPPrincipalLoginName',
    'ConvertTo-CDPFieldXml', 'ConvertFrom-CDPFieldSchemaXml', 'Compare-CDPField', 'ConvertTo-CDPSetFieldValues',
    'Set-CDPFieldFormVisibility', 'Get-CDPList', 'Get-CDPFieldMap',
    'Sync-CDPListContainer', 'Sync-CDPListField', 'Sync-CDPListFields', 'Sync-CDPListViews',
    'Sync-CDPRoleDefinitions', 'Sync-CDPGroups', 'Sync-CDPListPermissions',
    'Get-CDPRoleDefinitionPermissionNames', 'Get-CDPListRoleNamesForPrincipal', 'Get-CDPGroupTitle',
    'Test-CDPListContainer', 'Test-CDPListFields', 'Test-CDPListViews', 'Test-CDPListPermissions',
    'Test-CDPAutomationAccount', 'Get-CDPUserEffectivePermissionNames', 'Test-CDPSiteTimeZone',
    'Test-CDPTicketIntegrity', 'Test-CDPUniqueScopes',
    'ConvertTo-CDPTicketNumber', 'Test-CDPTicketNumberForItem', 'Get-CDPTicketDecision'
)
