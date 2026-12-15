<#
.SYNOPSIS
    Tenant-side concurrency acceptance test: submits N requests at the same moment and proves every
    one receives its own, correct, unique ticket number from the deployed flows.

.DESCRIPTION
    Requires a deployed environment (list provisioned, flows ON). Two submission modes:
      Parallel (default)  N simultaneous REST POSTs from N PowerShell runspaces sharing one access
                          token - genuinely concurrent HTTP requests, most land in the same second.
      Batch               one SharePoint $batch request (PnP batch) - items created back-to-back,
                          typically all within the same second.
    It then waits for "CDP - Process Project Request" to process every item and verifies:
      * every item received a ticket and FlowProcessingStatus = Processed
      * no ticket is shared by two items (within the run AND across the whole list)
      * every ticket ends with its own item ID (minimum 6 digits, never truncated)
      * every ticket equals the deterministic recomputation from Created + ID + business time zone
      * how many items shared a creation second (evidence the same-second case was exercised)
    Results are written to Tests/Results/concurrency-<run>.csv and .md. Exit code 0 = pass.

    Test items are tagged '[CONCURRENCY-TEST <run>]' in the title. Use -Cleanup to send them to the
    recycle bin afterwards (asks for confirmation; -Confirm:$false to skip).

.EXAMPLE
    ./Invoke-CDPConcurrencyTest.ps1 -ConfigPath ../Configuration/Test.json -Count 2
    ./Invoke-CDPConcurrencyTest.ps1 -ConfigPath ../Configuration/Test.json -Count 10
    ./Invoke-CDPConcurrencyTest.ps1 -ConfigPath ../Configuration/Test.json -Count 20 -Mode Batch -Cleanup
#>
#Requires -Version 7.2
[CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'High')]
param(
    [Parameter(Mandatory)] [string] $ConfigPath,
    [ValidateRange(1, 200)] [int] $Count = 10,
    [ValidateSet('Parallel', 'Batch')] [string] $Mode = 'Parallel',
    [ValidateRange(1, 50)] [int] $ThrottleLimit = 20,
    [ValidateRange(1, 120)] [int] $WaitMinutes = 15,
    [string] $ClientId,
    [string] $Tenant,
    [string] $Thumbprint,
    [string] $CertificatePath,
    [securestring] $CertificatePassword,
    [switch] $DeviceLogin,
    [switch] $SkipConnect,
    [switch] $Cleanup,
    [string] $ResultDirectory = (Join-Path $PSScriptRoot 'Results')
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot '..\SharePoint\CDPIntake.SharePoint.psm1') -Force
$schema = Read-CDPListSchema -Path (Join-Path $PSScriptRoot '..\SharePoint\List-Schema.json')
$config = Read-CDPConfiguration -Path $ConfigPath
$listTitle = $schema.list.title
$tz = $config.environmentVariables.cdp_BusinessTimeZone
$run = (Get-Date).ToUniversalTime().ToString('yyyyMMddHHmmss') + '-' + (Get-Random -Maximum 9999).ToString('0000')
$tag = "[CONCURRENCY-TEST $run]"

if (-not $SkipConnect) {
    $conn = Resolve-CDPConnectionParameters -Configuration $config -BoundParameters $PSBoundParameters
    Connect-CDPSharePoint @conn
}
$web = Get-PnPWeb
$me = (Get-PnPProperty -ClientObject $web -Property CurrentUser)
$myEmail = ([string]$me.Email).ToLowerInvariant()
Write-Host "Run $run - submitting $Count request(s) to $listTitle in $Mode mode as $myEmail" -ForegroundColor Cyan

# ---- 1. submit ----------------------------------------------------------------------------------
$payloads = 1..$Count | ForEach-Object {
    @{
        Title              = "$tag #$_"
        Description        = "Automated concurrency acceptance test $run, request $_ of $Count. Safe to delete."
        ExpectedGoLiveDate = (Get-Date).AddDays(60).ToString('yyyy-MM-dd')
        RequesterEmail     = $myEmail
        SubmissionDate     = (Get-Date).ToUniversalTime().ToString('o')
    }
}
$started = [DateTime]::UtcNow
if ($Mode -eq 'Parallel') {
    $token = Get-PnPAccessToken -ResourceTypeName SharePoint
    $endpoint = "$($web.Url.TrimEnd('/'))/_api/web/lists/GetByTitle('$($listTitle -replace "'", "''")')/items"
    $created = $payloads | ForEach-Object -ThrottleLimit $ThrottleLimit -Parallel {
        $headers = @{ Authorization = "Bearer $using:token"; Accept = 'application/json;odata=nometadata' }
        $body = $_ | ConvertTo-Json -Compress
        $r = Invoke-RestMethod -Method Post -Uri $using:endpoint -Headers $headers -ContentType 'application/json;odata=nometadata' -Body $body
        [pscustomobject]@{ Id = [int]$r.Id; Title = $r.Title }
    }
}
else {
    $batch = New-PnPBatch
    foreach ($p in $payloads) { Add-PnPListItem -List $listTitle -Values $p -Batch $batch }
    Invoke-PnPBatch -Batch $batch
    $created = Get-PnPListItem -List $listTitle -Query "<View><Query><Where><BeginsWith><FieldRef Name='Title'/><Value Type='Text'>$tag</Value></BeginsWith></Where></Query></View>" |
        ForEach-Object { [pscustomobject]@{ Id = [int]$_.Id; Title = [string]$_['Title'] } }
}
$ids = @($created | Sort-Object Id | ForEach-Object Id)
Write-Host ("Created {0} item(s) in {1:n1}s: IDs {2}" -f $ids.Count, ([DateTime]::UtcNow - $started).TotalSeconds, ($ids -join ', '))
if ($ids.Count -ne $Count) { throw "Expected $Count created items but found $($ids.Count)." }

# ---- 2. wait for the flows ----------------------------------------------------------------------
$deadline = (Get-Date).AddMinutes($WaitMinutes)
do {
    Start-Sleep -Seconds 20
    $rows = foreach ($id in $ids) {
        $it = Get-PnPListItem -List $listTitle -Id $id -Fields 'ID', 'Created', 'TicketNumber', 'FlowProcessingStatus'
        [pscustomobject]@{
            Id         = [int]$it.Id
            CreatedUtc = ([DateTime]$it['Created']).ToUniversalTime()
            Ticket     = [string]$it['TicketNumber']
            State      = [string]$it['FlowProcessingStatus']
        }
    }
    $pending = @($rows | Where-Object { -not $_.Ticket -and $_.State -ne 'Failed' })
    Write-Host ("{0:HH:mm:ss} processed {1}/{2}" -f (Get-Date), ($rows.Count - $pending.Count), $rows.Count)
} while ($pending.Count -gt 0 -and (Get-Date) -lt $deadline)

# ---- 3. verify ------------------------------------------------------------------------------------
$checks = New-Object System.Collections.Generic.List[object]
function Add-Check([string] $Name, [bool] $Ok, [string] $Detail) { $checks.Add([pscustomobject]@{ Check = $Name; Result = $(if ($Ok) { 'PASS' } else { 'FAIL' }); Detail = $Detail }) }

foreach ($r in $rows) {
    $r | Add-Member -NotePropertyName Expected -NotePropertyValue (ConvertTo-CDPTicketNumber -CreatedUtc $r.CreatedUtc -ItemId $r.Id -TimeZoneId $tz)
    $r | Add-Member -NotePropertyName Valid -NotePropertyValue (Test-CDPTicketNumberForItem -TicketNumber $r.Ticket -ItemId $r.Id)
}
$withTicket = @($rows | Where-Object Ticket)
Add-Check 'Every request received a ticket' ($withTicket.Count -eq $rows.Count) "$($withTicket.Count)/$($rows.Count)"
Add-Check 'Every request is Processed' (@($rows | Where-Object State -ne 'Processed').Count -eq 0) (($rows | Group-Object State | ForEach-Object { "$($_.Name)=$($_.Count)" }) -join ' ')
$dupes = @($withTicket | Group-Object Ticket | Where-Object Count -gt 1)
Add-Check 'No ticket shared within the run' ($dupes.Count -eq 0) $(if ($dupes) { ($dupes.Name -join ', ') } else { "$($withTicket.Count) distinct" })
Add-Check 'Every ticket ends with its own item ID (not truncated)' (@($withTicket | Where-Object { -not $_.Valid }).Count -eq 0) ''
$mismatch = @($withTicket | Where-Object { $_.Ticket -cne $_.Expected })
Add-Check "Ticket = deterministic recomputation ($tz)" ($mismatch.Count -eq 0) (($mismatch | ForEach-Object { "$($_.Id): $($_.Ticket) vs $($_.Expected)" }) -join '; ')
$listDupes = @()
foreach ($t in $withTicket.Ticket) {
    $n = @(Get-PnPListItem -List $listTitle -Query "<View><Query><Where><Eq><FieldRef Name='TicketNumber'/><Value Type='Text'>$t</Value></Eq></Where></Query></View>").Count
    if ($n -gt 1) { $listDupes += $t }
}
Add-Check 'No ticket shared with any other item in the list' ($listDupes.Count -eq 0) ($listDupes -join ', ')
$seconds = @($rows | Group-Object { $_.CreatedUtc.ToString('yyyyMMddHHmmss') })
$shared = @($seconds | Where-Object Count -gt 1)
Add-Check 'Same-second creation exercised (informational)' $true ("{0} items across {1} distinct creation second(s); {2} second(s) shared by several items; largest same-second group = {3}" -f $rows.Count, $seconds.Count, $shared.Count, (($seconds | Measure-Object Count -Maximum).Maximum))

# ---- 4. report ------------------------------------------------------------------------------------
New-Item -ItemType Directory -Force -Path $ResultDirectory | Out-Null
$csv = Join-Path $ResultDirectory "concurrency-$run.csv"
$rows | Select-Object Id, CreatedUtc, Ticket, Expected, Valid, State | Export-Csv -Path $csv -NoTypeInformation
$overall = if (@($checks | Where-Object Result -eq 'FAIL').Count -eq 0) { 'PASSED' } else { 'FAILED' }
$md = @("# Concurrency test $run", '', "- Site: $($web.Url)", "- Mode: $Mode, requests: $Count, business time zone: $tz", "- Result: **$overall**", '',
    '| Check | Result | Detail |', '|---|---|---|') + ($checks | ForEach-Object { "| $($_.Check) | $($_.Result) | $($_.Detail -replace '\|', '/') |" }) +
    @('', '| Item ID | Created (UTC) | Ticket | Expected | State |', '|---|---|---|---|---|') +
    ($rows | Sort-Object Id | ForEach-Object { "| $($_.Id) | $($_.CreatedUtc.ToString('yyyy-MM-dd HH:mm:ss')) | $($_.Ticket) | $($_.Expected) | $($_.State) |" })
Set-Content -Path (Join-Path $ResultDirectory "concurrency-$run.md") -Value $md -Encoding utf8
$checks | Format-Table -AutoSize -Wrap | Out-String -Width 200 | Write-Host
Write-Host "RESULT: $overall  (details: $csv)" -ForegroundColor $(if ($overall -eq 'PASSED') { 'Green' } else { 'Red' })

if ($Cleanup -and $PSCmdlet.ShouldProcess("$($ids.Count) test items tagged $tag", 'Move to recycle bin')) {
    foreach ($id in $ids) { Remove-PnPListItem -List $listTitle -Identity $id -Recycle -Force | Out-Null }
    Write-Host "Moved $($ids.Count) test item(s) to the recycle bin."
}
if ($overall -ne 'PASSED') { exit 1 }
exit 0
