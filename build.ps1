<#
.SYNOPSIS
    One-command local build and validation for CDP Project Intake (no tenant required).

.DESCRIPTION
    Steps (each recorded in Tests/Results/Local-Validation-Report.md):
       1  Regenerate solution source           python tools/build_solution.py
       2  Schema / configuration checks         python tools/validate_json.py
       3  Flow static checks + expression tests python tools/validate_flows.py
       4  Canvas app source checks              python tools/validate_app.py
       5  Power Fx syntax (Microsoft parser)    tools/Test-PowerFxFormulas.ps1
       6  Studio paste artifacts                python tools/build_app_paste.py
       7  PowerShell unit tests (Pester)        Tests/Run-UnitTests.ps1
       8  PSScriptAnalyzer                      all *.ps1 / *.psm1
       9  Pack solution (SolutionPackager)      pac solution pack
      10  Settings discovery from the zip       pac solution create-settings
      11  Pack/unpack round trip                pac solution unpack + compare
      12  Deployment settings (Dev, Test)       Solution/tools/New-CDPDeploymentSettings.ps1
      13  Deployment kit                        build/CDP-Intake-Deployment-Kit(.zip): backend zip,
                                                app paste files, START-HERE.md and reference docs.
                                                Assembled only when every earlier step passed.

    Prerequisites: PowerShell 7.4+, Python 3.10+ (pip install -r tools/requirements.txt),
    Power Platform CLI (pac), Pester 5.5+ and PSScriptAnalyzer. Pass -PacPath / -ModulePath when
    they are not on PATH / PSModulePath.

.EXAMPLE
    pwsh ./build.ps1
.EXAMPLE
    pwsh ./build.ps1 -PacPath C:\tools\pac\tools\pac.exe -ModulePath C:\tools\modules -PythonPath C:\tools\pylib
.EXAMPLE
    pwsh ./build.ps1 -UpdateDeployFolder
    Also refreshes Deploy/CDPProjectIntake_backend_unmanaged.zip (committed to git, so another
    system can import it without this toolchain) and the SHA-256 in Deploy/README.md. Use it only
    when the solution source changed: every pack produces new zip bytes (timestamps).
#>
#Requires -Version 7.2
[CmdletBinding()]
param(
    [string] $PacPath,
    [string] $ModulePath,
    [string] $PythonPath,
    [string] $Python = 'python',
    [switch] $SkipPack,
    # Also copy the validated backend zip to Deploy/ (tracked in git) and record its hash there.
    [switch] $UpdateDeployFolder
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$results = Join-Path $root 'Tests/Results'
$build = Join-Path $root 'build'
New-Item -ItemType Directory -Force -Path $results, $build | Out-Null
if ($ModulePath) { $env:PSModulePath = "$ModulePath$([IO.Path]::PathSeparator)$env:PSModulePath" }
if ($PythonPath) { $env:PYTHONPATH = $PythonPath }
if (-not $PacPath) { $cmd = Get-Command pac -ErrorAction SilentlyContinue; if ($cmd) { $PacPath = $cmd.Source } }
$pacTools = if ($PacPath) { Split-Path -Parent $PacPath } else { $null }

$steps = New-Object System.Collections.Generic.List[object]
function Invoke-Step([string] $Name, [scriptblock] $Action) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    Write-Host "`n=== $Name ===" -ForegroundColor Cyan
    $status = 'Passed'; $detail = ''
    try {
        $global:LASTEXITCODE = 0
        $out = & $Action 2>&1
        $out | ForEach-Object { Write-Host $_ }
        if ($LASTEXITCODE -ne 0) { $status = 'Failed'; $detail = "exit code $LASTEXITCODE" }
        $last = @($out | Where-Object { $_ -match '\d+/\d+ checks passed|Tests Passed|parsed \d+ formulas|RESULT|Packed|Generated|Wrote|findings|Round trip' } | Select-Object -Last 1)
        if ($last) { $detail = ($detail + ' ' + [string]$last[0]).Trim() }
    }
    catch { $status = 'Failed'; $detail = $_.Exception.Message }
    # The report is committed: keep it free of this machine's absolute paths (they contain the user name).
    $detail = $detail.Replace("$root$([IO.Path]::DirectorySeparatorChar)", '').Replace($root, '.')
    $steps.Add([pscustomobject]@{ Step = $Name; Status = $status; Seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1); Detail = $detail })
}
function Skip-Step([string] $Name, [string] $Why) {
    $steps.Add([pscustomobject]@{ Step = $Name; Status = 'Skipped'; Seconds = 0; Detail = $Why })
}

Invoke-Step '1 Regenerate solution source' { & $Python (Join-Path $root 'tools/build_solution.py') }
Invoke-Step '2 Schema and configuration checks' { & $Python (Join-Path $root 'tools/validate_json.py') --json (Join-Path $results 'json-validation.json') }
Invoke-Step '3 Flow static checks and expression tests' { & $Python (Join-Path $root 'tools/validate_flows.py') --json (Join-Path $results 'flow-validation.json') }
Invoke-Step '4 Canvas app source checks' { & $Python (Join-Path $root 'tools/validate_app.py') --json (Join-Path $results 'app-validation.json') --export-formulas (Join-Path $build 'app-formulas.json') }
if ($pacTools) {
    Invoke-Step '5 Power Fx syntax (Microsoft.PowerFx.Core)' { & (Join-Path $root 'tools/Test-PowerFxFormulas.ps1') -FormulasPath (Join-Path $build 'app-formulas.json') -PacToolsPath $pacTools -ResultPath (Join-Path $results 'powerfx-parse.json') }
}
else { Skip-Step '5 Power Fx syntax (Microsoft.PowerFx.Core)' 'pac not found (pass -PacPath)' }
Invoke-Step '6 Studio paste artifacts' { & $Python (Join-Path $root 'tools/build_app_paste.py') }
Invoke-Step '7 PowerShell unit tests (Pester)' {
    & (Join-Path $root 'Tests/Run-UnitTests.ps1') -Verbosity Normal
    $code = $LASTEXITCODE
    $sum = Get-Content (Join-Path $results 'unit-tests.summary.json') -Raw | ConvertFrom-Json
    "Tests Passed: $($sum.passed)/$($sum.total) (Pester $($sum.pester), failed $($sum.failed))"
    $global:LASTEXITCODE = $code
}
Invoke-Step '8 PSScriptAnalyzer' {
    Import-Module PSScriptAnalyzer
    $files = Get-ChildItem $root -Recurse -Include *.ps1, *.psm1 -File | Where-Object { $_.FullName -notmatch '[\\/](build|Tests[\\/]Results)[\\/]' }
    $exclude = @('PSAvoidUsingWriteHost', 'PSUseShouldProcessForStateChangingFunctions', 'PSUseSingularNouns', 'PSReviewUnusedParameter', 'PSUseBOMForUnicodeEncodedFile')
    $issues = @($files | ForEach-Object { Invoke-ScriptAnalyzer -Path $_.FullName -Severity Error, Warning -ExcludeRule $exclude })
    $issues | Select-Object ScriptName, Line, RuleName, Severity, Message | ConvertTo-Json -Depth 3 | Set-Content (Join-Path $results 'psscriptanalyzer.json')
    "PSScriptAnalyzer: $($files.Count) files, $($issues.Count) findings (Error/Warning)"
    $issues | Format-Table ScriptName, Line, RuleName, Message -AutoSize -Wrap | Out-String -Width 220
    if (@($issues | Where-Object Severity -eq 'Error').Count -gt 0) { $global:LASTEXITCODE = 1 }
}
if ($PacPath -and -not $SkipPack) {
    $zip = Join-Path $build 'CDPProjectIntake_backend_unmanaged.zip'
    Invoke-Step '9 Pack solution (SolutionPackager)' { & $PacPath solution pack --zipfile $zip --folder (Join-Path $root 'Solution/src') --packagetype Unmanaged }
    Invoke-Step '10 Settings discovery from packed zip' {
        $out = Join-Path $build 'deploymentSettings.discovered.json'
        if (Test-Path $out) { Remove-Item $out -Force }
        & $PacPath solution create-settings --solution-zip $zip --settings-file $out | Out-Null
        $s = Get-Content $out -Raw | ConvertFrom-Json
        "Wrote discovered settings: $(@($s.EnvironmentVariables).Count) environment variables, $(@($s.ConnectionReferences).Count) connection references"
        if (@($s.EnvironmentVariables).Count -ne 12 -or @($s.ConnectionReferences).Count -ne 2) { $global:LASTEXITCODE = 1 }
    }
    Invoke-Step '11 Pack/unpack round trip' {
        $tmp = Join-Path $build 'roundtrip'
        if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
        & $PacPath solution unpack --zipfile $zip --folder $tmp --packagetype Unmanaged | Out-Null
        $src = Join-Path $root 'Solution/src'
        $missing = @(Get-ChildItem $src -Recurse -File | Where-Object { -not (Test-Path (Join-Path $tmp $_.FullName.Substring($src.Length + 1))) } | ForEach-Object { $_.FullName.Substring($src.Length + 1) })
        $flowDiff = @(Get-ChildItem (Join-Path $src 'Workflows') -Filter *.json | Where-Object {
                (Get-Content $_.FullName -Raw | ConvertFrom-Json | ConvertTo-Json -Depth 100 -Compress) -ne
                (Get-Content (Join-Path $tmp "Workflows/$($_.Name)") -Raw | ConvertFrom-Json | ConvertTo-Json -Depth 100 -Compress) })
        "Round trip: $(@(Get-ChildItem $tmp -Recurse -File).Count) files unpacked; missing=$($missing.Count); flow definitions changed=$($flowDiff.Count)"
        $missing | ForEach-Object { "  missing: $_" }
        if ($missing.Count -gt 0 -or $flowDiff.Count -gt 0) { $global:LASTEXITCODE = 1 }
    }
}
else { Skip-Step '9-11 Solution packaging' $(if ($SkipPack) { '-SkipPack' } else { 'pac not found (pass -PacPath)' }) }
Invoke-Step '12 Deployment settings (Development, Test)' {
    foreach ($c in 'Development', 'Test') { & (Join-Path $root 'Solution/tools/New-CDPDeploymentSettings.ps1') -ConfigPath (Join-Path $root "Configuration/$c.json") 3>$null }
}
$solutionZip = Join-Path $build 'CDPProjectIntake_backend_unmanaged.zip'
if ($PacPath -and -not $SkipPack) {
    Invoke-Step '13 Deployment kit (browser-only deployment)' {
        $earlier = @($steps | Where-Object Status -eq 'Failed')
        if ($earlier.Count) { throw "Not assembled: $($earlier.Count) earlier step(s) failed. A kit is only built from a fully validated build." }
        $kit = Join-Path $build 'CDP-Intake-Deployment-Kit'
        if (Test-Path $kit) { Remove-Item $kit -Recurse -Force }
        New-Item -ItemType Directory -Force -Path $kit | Out-Null
        Copy-Item $solutionZip $kit
        # Reference docs keep their repository layout so the links between them still work.
        $docs = @(Get-ChildItem (Join-Path $root 'Documentation') -Filter *.md | ForEach-Object { "Documentation/$($_.Name)" }) +
                'PowerAutomate/Setup-And-Smoke-Test.md', 'PowerApps/Build-In-Studio.md', 'PowerApps/PowerFx-Formulas.md',
                'PowerApps/Data-Source-Configuration.md', 'PowerApps/Screen-Design.md', 'SharePoint/Permissions-Setup.md'
        foreach ($d in $docs) {
            $dest = Join-Path $kit $d
            New-Item -ItemType Directory -Force -Path (Split-Path $dest) | Out-Null
            Copy-Item (Join-Path $root $d) $dest
        }
        Copy-Item (Join-Path $root 'PowerApps/Paste') (Join-Path $kit 'PowerApps/Paste') -Recurse
        Copy-Item (Join-Path $root 'PowerApps/Assets') (Join-Path $kit 'PowerApps/Assets') -Recurse
        # START-HERE.md is the quick start, with its links rewritten for the kit's root folder.
        $qs = Get-Content (Join-Path $root 'Documentation/New-Tenant-Quick-Start.md') -Raw
        $qs = $qs -replace '\]\(\.\./', ']('
        $qs = $qs -replace '\]\((?!https?:|#|PowerApps/|PowerAutomate/|SharePoint/|Documentation/)([^)]+\.md)', '](Documentation/$1'
        Set-Content -Path (Join-Path $kit 'START-HERE.md') -Value $qs -Encoding utf8
        $hash = (Get-FileHash (Join-Path $kit (Split-Path $solutionZip -Leaf)) -Algorithm SHA256).Hash
        $flowCount = @(Get-ChildItem (Join-Path $root 'Solution/src/Workflows') -Filter *.json).Count
        @(
            '# CDP Project Intake - deployment kit'
            ''
            "Assembled by ``build.ps1`` on $((Get-Date).ToString('yyyy-MM-dd HH:mm')) after build steps 1-12 passed. This is a"
            'convenience bundle for deploying into a new tenant from the browser. It is **not a release**: no'
            'managed solution and no `.msapp` exist yet (see Releases/Release-Manifest.md in the repository).'
            ''
            '| Item | What it is |'
            '|---|---|'
            "| ``START-HERE.md`` | The step-by-step guide. Start here. |"
            "| ``$(Split-Path $solutionZip -Leaf)`` | Backend solution packed by Microsoft SolutionPackager (``pac solution pack``): $flowCount cloud flows, 12 environment variables, 2 connection references, no canvas app. SHA-256 ``$hash`` |"
            '| `PowerApps/Paste/` | Paste-ready canvas app source for Power Apps Studio (guide step 6) |'
            '| `PowerApps/Assets/` | Built-in logo |'
            '| `Documentation/`, `PowerAutomate/`, `PowerApps/*.md`, `SharePoint/` | Reference documentation |'
        ) | Set-Content -Path (Join-Path $kit 'KIT-CONTENTS.md') -Encoding utf8
        $kitZip = "$kit.zip"
        if (Test-Path $kitZip) { Remove-Item $kitZip -Force }
        Compress-Archive -Path (Join-Path $kit '*') -DestinationPath $kitZip
        "Wrote deployment kit: $(@(Get-ChildItem $kit -Recurse -File).Count) files in build/CDP-Intake-Deployment-Kit and build/CDP-Intake-Deployment-Kit.zip (backend zip SHA-256 $hash)"
        if ($UpdateDeployFolder) {
            $deploy = Join-Path $root 'Deploy'
            Copy-Item $solutionZip (Join-Path $deploy (Split-Path $solutionZip -Leaf)) -Force
            $readme = Join-Path $deploy 'README.md'
            $text = Get-Content $readme -Raw
            $text = $text -replace '(?m)^\| SHA-256 \|.*$', "| SHA-256 | ``$hash`` |"
            $text = $text -replace '(?m)^\| Built \|.*$', "| Built | $((Get-Date).ToString('yyyy-MM-dd')) by ``build.ps1 -UpdateDeployFolder``, after build steps 1-12 passed |"
            Set-Content -Path $readme -Value $text.TrimEnd() -Encoding utf8
            "Wrote Deploy/$(Split-Path $solutionZip -Leaf) and its SHA-256 in Deploy/README.md ($hash)"
        }
    }
}
else { Skip-Step '13 Deployment kit (browser-only deployment)' 'needs the packed solution (pac)' }

# ---- report ----------------------------------------------------------------------------------
$failed = @($steps | Where-Object Status -eq 'Failed')
$md = New-Object System.Text.StringBuilder
[void]$md.AppendLine('# Local validation report').AppendLine()
[void]$md.AppendLine("Generated by ``build.ps1`` on $((Get-Date).ToString('yyyy-MM-dd HH:mm')) (local time). These checks run without a Microsoft tenant; see Tests/Deployment-Test-Plan.md for the tenant-side tests that remain.").AppendLine()
[void]$md.AppendLine("**Result: $(if ($failed.Count) { "FAILED ($($failed.Count) step(s))" } else { 'ALL STEPS PASSED' })**").AppendLine()
[void]$md.AppendLine('| Step | Status | Seconds | Detail |').AppendLine('|---|---|---|---|')
foreach ($s in $steps) { [void]$md.AppendLine("| $($s.Step) | $($s.Status) | $($s.Seconds) | $(($s.Detail -replace '\|', '/') -replace "`r?`n", ' ') |") }
[void]$md.AppendLine().AppendLine('Toolchain: ' + "PowerShell $($PSVersionTable.PSVersion); " + $(if ($PacPath) { (& $PacPath help 2>$null | Select-String 'Version:' | Select-Object -First 1).ToString().Trim() } else { 'pac: n/a' }) + "; $(& $Python --version 2>&1)")
[void]$md.AppendLine().AppendLine('Detailed results: `json-validation.json`, `flow-validation.json`, `app-validation.json`, `powerfx-parse.json`, `unit-tests.nunit.xml`, `unit-tests.summary.json`, `psscriptanalyzer.json`.')
Set-Content -Path (Join-Path $results 'Local-Validation-Report.md') -Value $md.ToString() -Encoding utf8
Write-Host ''
$steps | Format-Table Step, Status, Seconds, Detail -AutoSize -Wrap | Out-String -Width 200 | Write-Host
if ($failed.Count) { Write-Host "BUILD FAILED" -ForegroundColor Red; exit 1 }
Write-Host "BUILD PASSED" -ForegroundColor Green
exit 0
