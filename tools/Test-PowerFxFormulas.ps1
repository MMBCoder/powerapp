<#
.SYNOPSIS
    Parses every formula in the canvas app source with Microsoft's Power Fx parser.

.DESCRIPTION
    Uses Microsoft.PowerFx.Core.dll, which ships inside the Power Platform CLI (pac). Formulas are
    exported by tools/validate_app.py --export-formulas.
      * App.Formulas      -> parsed as a named-formula script (DefinitionsCheckResult)
      * On* properties    -> parsed as behaviour formulas (';' chaining allowed)
      * all other props   -> parsed as data formulas (chaining NOT allowed, so a stray ';' fails)
    This is a syntax check. Binding (types, delegation, data-source columns) happens in Power Apps
    Studio; tools/validate_app.py covers name references and column display names separately.

.EXAMPLE
    pwsh ./tools/Test-PowerFxFormulas.ps1 -FormulasPath ./build/app-formulas.json -PacToolsPath "$env:LOCALAPPDATA\Microsoft\PowerAppsCLI\...\tools"
#>
#Requires -Version 7.2
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $FormulasPath,
    [string] $PacToolsPath,
    [string] $ResultPath
)
$ErrorActionPreference = 'Stop'

if (-not $PacToolsPath) {
    $pac = Get-Command pac -ErrorAction SilentlyContinue
    if (-not $pac) { throw 'Power Fx parser not found. Install the Power Platform CLI (pac) or pass -PacToolsPath <folder containing Microsoft.PowerFx.Core.dll>.' }
    $PacToolsPath = Split-Path -Parent $pac.Source
    if (-not (Test-Path (Join-Path $PacToolsPath 'Microsoft.PowerFx.Core.dll'))) { $PacToolsPath = Join-Path $PacToolsPath 'tools' }
}
$dll = Join-Path $PacToolsPath 'Microsoft.PowerFx.Core.dll'
if (-not (Test-Path $dll)) { throw "Microsoft.PowerFx.Core.dll not found in $PacToolsPath" }
Add-Type -Path $dll
$version = ([AppDomain]::CurrentDomain.GetAssemblies() | Where-Object { $_.GetName().Name -eq 'Microsoft.PowerFx.Core' }).GetName().Version

$engine = [Microsoft.PowerFx.Engine]::new([Microsoft.PowerFx.PowerFxConfig]::new())
$culture = [Globalization.CultureInfo]::GetCultureInfo('en-US')
$behaviorOptions = [Microsoft.PowerFx.ParserOptions]::new(); $behaviorOptions.AllowsSideEffects = $true; $behaviorOptions.Culture = $culture
$dataOptions = [Microsoft.PowerFx.ParserOptions]::new(); $dataOptions.AllowsSideEffects = $false; $dataOptions.Culture = $culture
# Canvas apps declare named formulas as  Name = Formula;  (other Power Fx hosts use ':='). The
# canvas host enables this through the internal ParserOptions.AllowEqualOnlyNamedFormulas flag, so
# the check mirrors it. Named formulas may not have side effects.
$namedOptions = [Microsoft.PowerFx.ParserOptions]::new(); $namedOptions.AllowsSideEffects = $false; $namedOptions.Culture = $culture
$equalFlag = [Microsoft.PowerFx.ParserOptions].GetProperty('AllowEqualOnlyNamedFormulas', [Reflection.BindingFlags]'NonPublic,Public,Instance')
if ($equalFlag) { $equalFlag.SetValue($namedOptions, $true) }
else { Write-Warning 'This Power Fx version has no AllowEqualOnlyNamedFormulas flag; named-formula parse results may report the canvas "=" syntax as an error.' }

$formulas = Get-Content -LiteralPath $FormulasPath -Raw | ConvertFrom-Json
$failures = New-Object System.Collections.Generic.List[object]
$counts = @{ namedFormulas = 0; behavior = 0; data = 0 }
foreach ($f in $formulas) {
    $counts[$f.kind]++
    $messages = @()
    if ($f.kind -eq 'namedFormulas') {
        $check = [Microsoft.PowerFx.DefinitionsCheckResult]::new()
        [void]$check.SetText($f.formula, $namedOptions)
        $messages = @($check.ApplyParseErrors() | ForEach-Object { $_.Message })
    }
    else {
        $opts = if ($f.kind -eq 'behavior') { $behaviorOptions } else { $dataOptions }
        $r = $engine.Parse($f.formula, $opts)
        if (-not $r.IsSuccess) { $messages = @($r.Errors | ForEach-Object { "$($_.Message) [$($_.Span.Min)-$($_.Span.Lim)]" }) }
    }
    if ($messages.Count -gt 0) {
        $failures.Add([pscustomobject]@{ Location = "$($f.location).$($f.property)"; Kind = $f.kind; Errors = ($messages | Select-Object -Unique) -join ' | ' })
    }
}

$total = @($formulas).Count
"Power Fx parser {0}: parsed {1} formulas (named-formula scripts {2}, behaviour {3}, data {4})" -f $version, $total, $counts.namedFormulas, $counts.behavior, $counts.data
if ($failures.Count -eq 0) { "RESULT: all formulas parse without errors." }
else {
    "RESULT: $($failures.Count) formula(s) failed to parse:"
    $failures | Format-Table -AutoSize -Wrap | Out-String -Width 220
}
if ($ResultPath) {
    [ordered]@{ suite = 'Power Fx syntax (Microsoft.PowerFx.Core)'; parserVersion = "$version"; total = $total; passed = $total - $failures.Count
        failed = $failures.Count; counts = $counts; failures = $failures } | ConvertTo-Json -Depth 5 | Set-Content -Path $ResultPath -Encoding utf8
}
if ($failures.Count -gt 0) { exit 1 }
exit 0
