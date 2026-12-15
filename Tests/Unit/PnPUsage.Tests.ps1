#Requires -Version 7.2
<#
    Static contract test: every PnP.PowerShell cmdlet and parameter used by the SharePoint scripts
    must exist in the real module. The metadata snapshot (Fixtures/PnP.PowerShell.cmdlets.json) is
    produced from the installed module by Tests/tools/Export-PnPCmdletMetadata.ps1, so this test
    runs without PnP installed and without a tenant. Splatted hashtables are resolved by reading
    the literal keys assigned to the splat variable in the same script block.
#>

BeforeDiscovery {
    $root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
    $script:ScriptFiles = @(
        Get-ChildItem (Join-Path $root 'SharePoint') -Filter *.ps*1 -File
        Get-ChildItem (Join-Path $root 'Tests') -Filter 'Invoke-CDP*.ps1' -File -ErrorAction SilentlyContinue
    ) | ForEach-Object { @{ Name = $_.Name; Path = $_.FullName } }
}

BeforeAll {
    $script:Meta = Get-Content (Join-Path $PSScriptRoot 'Fixtures\PnP.PowerShell.cmdlets.json') -Raw | ConvertFrom-Json -AsHashtable
    $script:Common = [System.Management.Automation.PSCmdlet]::CommonParameters + [System.Management.Automation.PSCmdlet]::OptionalCommonParameters

    function script:Get-SplatKeys([System.Management.Automation.Language.Ast] $Scope, [string] $VariableName, [int] $BeforeOffset) {
        $keys = New-Object System.Collections.Generic.HashSet[string] ([StringComparer]::OrdinalIgnoreCase)
        $isVar = { param($n) $n -is [System.Management.Automation.Language.VariableExpressionAst] -and $n.VariablePath.UserPath -eq $VariableName }
        $assignments = @($Scope.FindAll({ param($n) $n -is [System.Management.Automation.Language.AssignmentStatementAst] }, $true) |
                Where-Object { $_.Extent.StartOffset -lt $BeforeOffset } | Sort-Object { $_.Extent.StartOffset })
        # Nearest `$var = @{ ... }` before the command, then any `$var.Key =` / `$var['Key'] =` after it.
        $base = $assignments | Where-Object { (& $isVar $_.Left) -and $_.Right.Find({ param($n) $n -is [System.Management.Automation.Language.HashtableAst] }, $true) } | Select-Object -Last 1
        if ($null -eq $base) { return $keys }
        foreach ($kv in $base.Right.Find({ param($n) $n -is [System.Management.Automation.Language.HashtableAst] }, $true).KeyValuePairs) {
            [void]$keys.Add($kv.Item1.Extent.Text.Trim("'`""))
        }
        foreach ($a in ($assignments | Where-Object { $_.Extent.StartOffset -gt $base.Extent.StartOffset })) {
            $left = $a.Left
            # $p.Key = value
            if ($left -is [System.Management.Automation.Language.MemberExpressionAst] -and
                $left.Expression -is [System.Management.Automation.Language.VariableExpressionAst] -and
                $left.Expression.VariablePath.UserPath -eq $VariableName) {
                [void]$keys.Add($left.Member.Extent.Text.Trim("'`""))
            }
            # $p['Key'] = value  (literal keys only; dynamic keys are listed in DynamicSplatKeys)
            if ($left -is [System.Management.Automation.Language.IndexExpressionAst] -and
                $left.Target -is [System.Management.Automation.Language.VariableExpressionAst] -and
                $left.Target.VariablePath.UserPath -eq $VariableName -and
                $left.Index -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
                [void]$keys.Add($left.Index.Value)
            }
        }
        return $keys
    }

    # Splat keys built from variables at runtime; each is a real parameter of the target cmdlet.
    $script:DynamicSplatKeys = @{
        'Set-PnPList' = @('EnableAttachments', 'EnableVersioning', 'EnableFolderCreation', 'MajorVersions', 'Description')
        'Get-PnPGroup' = @('AssociatedMemberGroup', 'AssociatedVisitorGroup')
    }
}

Describe 'PnP.PowerShell contract (<Name>)' -ForEach $ScriptFiles {
    BeforeAll {
        $tokens = $null; $errors = $null
        $script:Ast = [System.Management.Automation.Language.Parser]::ParseFile($Path, [ref]$tokens, [ref]$errors)
        $script:ParseErrors = $errors
        $script:Commands = @($Ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.CommandAst] }, $true) |
                Where-Object { $_.GetCommandName() -match '^[A-Za-z]+-PnP' })
    }

    It 'parses without syntax errors' {
        $ParseErrors | Should -BeNullOrEmpty
    }

    It 'uses only cmdlets that exist in PnP.PowerShell' {
        $unknown = $Commands | ForEach-Object GetCommandName | Where-Object { -not $Meta.cmdlets.ContainsKey($_) } | Select-Object -Unique
        $unknown | Should -BeNullOrEmpty
    }

    It 'passes only parameters that exist on each cmdlet' {
        $problems = New-Object System.Collections.Generic.List[string]
        foreach ($cmd in $Commands) {
            $name = $cmd.GetCommandName()
            if (-not $Meta.cmdlets.ContainsKey($name)) { continue }
            $known = $Meta.cmdlets[$name].parameters
            $aliases = @($known.Values | ForEach-Object { $_.aliases }) | Where-Object { $_ }
            $used = New-Object System.Collections.Generic.List[string]
            foreach ($el in $cmd.CommandElements) {
                if ($el -is [System.Management.Automation.Language.CommandParameterAst]) { $used.Add($el.ParameterName) }
                if ($el -is [System.Management.Automation.Language.VariableExpressionAst] -and $el.Splatted) {
                    $scope = $cmd.Parent
                    while ($scope -and $scope -isnot [System.Management.Automation.Language.ScriptBlockAst]) { $scope = $scope.Parent }
                    foreach ($k in (Get-SplatKeys -Scope $scope -VariableName $el.VariablePath.UserPath -BeforeOffset $cmd.Extent.StartOffset)) { $used.Add($k) }
                    if ($DynamicSplatKeys.ContainsKey($name)) { foreach ($k in $DynamicSplatKeys[$name]) { $used.Add($k) } }
                }
            }
            foreach ($p in $used) {
                if ($p -in $Common) { continue }
                $match = @($known.Keys | Where-Object { $_ -ieq $p -or $_ -like "$p*" })
                if ($match.Count -eq 0 -and $p -notin $aliases) { $problems.Add("$name -$p (line $($cmd.Extent.StartLineNumber))") }
            }
        }
        $problems | Should -BeNullOrEmpty
    }
}

Describe 'Dynamic splat key list stays honest' {
    It 'lists only real parameters of <_>' -ForEach @('Set-PnPList', 'Get-PnPGroup') {
        foreach ($k in $DynamicSplatKeys[$_]) { $Meta.cmdlets[$_].parameters.ContainsKey($k) | Should -BeTrue -Because "$_ -$k" }
    }
}
