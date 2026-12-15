#Requires -Version 7.2
<#
    Tests for the ticket-number reference implementation (ConvertTo-CDPTicketNumber,
    Test-CDPTicketNumberForItem, Get-CDPTicketDecision). The flow expressions implement the same
    algorithm; tools/validate_flows.py evaluates those expressions against the same vectors
    (PowerAutomate/Expressions/ticket-test-vectors.json) so the two cannot drift apart.
#>

BeforeAll {
    $script:Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
    Import-Module (Join-Path $Root 'SharePoint\CDPIntake.SharePoint.psm1') -Force -Global
    $script:Vectors = Get-Content (Join-Path $Root 'PowerAutomate\Expressions\ticket-test-vectors.json') -Raw | ConvertFrom-Json
    function script:Utc([string] $s) { [DateTime]::Parse($s, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal) }
}

Describe 'Ticket format' {
    It 'matches the specification example CDP-261213115430-000125' {
        ConvertTo-CDPTicketNumber -CreatedUtc (Utc '2026-12-13T06:24:30Z') -ItemId 125 -TimeZoneId 'India Standard Time' | Should -BeExactly 'CDP-261213115430-000125'
    }
    It 'gives a second item created in the same second a different ticket' {
        ConvertTo-CDPTicketNumber -CreatedUtc (Utc '2026-12-13T06:24:30Z') -ItemId 126 -TimeZoneId 'India Standard Time' | Should -BeExactly 'CDP-261213115430-000126'
    }
    It 'pads to a MINIMUM of six digits and never truncates larger IDs (<id>)' -ForEach @(
        @{ id = 1; suffix = '000001' }, @{ id = 999999; suffix = '999999' }, @{ id = 1000000; suffix = '1000000' }, @{ id = 123456789; suffix = '123456789' }
    ) {
        $t = ConvertTo-CDPTicketNumber -CreatedUtc (Utc '2026-12-13T06:24:30Z') -ItemId $id
        $t | Should -BeExactly "CDP-261213115430-$suffix"
        $t.Length | Should -Be (17 + $suffix.Length)
    }
    It 'computes vector <name>' -ForEach @(
        (Get-Content (Join-Path $PSScriptRoot '..\..\PowerAutomate\Expressions\ticket-test-vectors.json') -Raw | ConvertFrom-Json).vectors |
            ForEach-Object { @{ name = $_.name; created = $_.createdUtc; id = $_.itemId; tz = $_.timeZone; expected = $_.expected } }
    ) {
        ConvertTo-CDPTicketNumber -CreatedUtc (Utc $created) -ItemId $id -TimeZoneId $tz | Should -BeExactly $expected
    }
    It 'uses the configured time zone, not the machine time zone' {
        $a = ConvertTo-CDPTicketNumber -CreatedUtc (Utc '2026-07-01T12:00:00Z') -ItemId 7 -TimeZoneId 'Eastern Standard Time'
        $b = ConvertTo-CDPTicketNumber -CreatedUtc (Utc '2026-07-01T12:00:00Z') -ItemId 7 -TimeZoneId 'India Standard Time'
        $a | Should -BeExactly 'CDP-260701080000-000007'   # EDT, UTC-4 (daylight saving)
        $b | Should -BeExactly 'CDP-260701173000-000007'   # IST, UTC+5:30
    }
    It 'throws for an invalid time zone ID (the flow treats this as a configuration error)' {
        { ConvertTo-CDPTicketNumber -CreatedUtc (Utc '2026-07-01T12:00:00Z') -ItemId 7 -TimeZoneId 'Not A Zone' } | Should -Throw
    }
}

Describe 'Concurrency guarantee (simulation)' {
    It 'assigns <count> distinct tickets to requests created in the SAME second, regardless of processing order and retries' -ForEach @(
        @{ count = 2 }, @{ count = 10 }, @{ count = 20 }, @{ count = 1000 }
    ) {
        $created = Utc '2026-12-13T06:24:30Z'
        # SharePoint assigns IDs atomically on insert; model the list's ID counter.
        $ids = 1..$count | ForEach-Object { 500 + $_ }
        # Flow runs execute in arbitrary order and some are retried (idempotent recomputation).
        $order = $ids | Get-Random -Count $ids.Count
        $tickets = @{}
        foreach ($id in $order) { $tickets[$id] = ConvertTo-CDPTicketNumber -CreatedUtc $created -ItemId $id }
        foreach ($id in ($ids | Get-Random -Count ([Math]::Min(5, $ids.Count)))) {
            $retry = Get-CDPTicketDecision -ExistingTicket $tickets[$id] -ItemId $id -CreatedUtc $created
            $retry.Decision | Should -Be 'Preserve'
            $retry.Ticket | Should -BeExactly $tickets[$id]
        }
        @($tickets.Values | Select-Object -Unique).Count | Should -Be $count
        @($tickets.Values | ForEach-Object { $_.Substring(4, 12) } | Select-Object -Unique) | Should -Be @('261213115430')
    }
}

Describe 'Ticket validity rule (Test-CDPTicketNumberForItem)' {
    It '<case>' -ForEach @(
        @{ case = 'accepts the item''s own ticket'; ticket = 'CDP-261213115430-000125'; id = 125; expected = $true }
        @{ case = 'accepts a ticket issued under a different time-zone configuration'; ticket = 'CDP-261213012430-000125'; id = 125; expected = $true }
        @{ case = 'accepts a 7-digit suffix for ID 1234567'; ticket = 'CDP-261213115430-1234567'; id = 1234567; expected = $true }
        @{ case = 'rejects another item''s ticket'; ticket = 'CDP-261213115430-000126'; id = 125; expected = $false }
        @{ case = 'rejects a truncated suffix'; ticket = 'CDP-261213115430-234567'; id = 1234567; expected = $false }
        @{ case = 'rejects non-digits in the timestamp'; ticket = 'CDP-26121311543X-000125'; id = 125; expected = $false }
        @{ case = 'rejects a short timestamp'; ticket = 'CDP-2612131154-000125'; id = 125; expected = $false }
        @{ case = 'rejects the wrong prefix'; ticket = 'CDQ-261213115430-000125'; id = 125; expected = $false }
        @{ case = 'rejects a lower-case prefix'; ticket = 'cdp-261213115430-000125'; id = 125; expected = $false }
        @{ case = 'rejects trailing text'; ticket = 'CDP-261213115430-000125X'; id = 125; expected = $false }
        @{ case = 'rejects blank'; ticket = ''; id = 125; expected = $false }
    ) {
        Test-CDPTicketNumberForItem -TicketNumber $ticket -ItemId $id | Should -Be $expected
    }
}

Describe 'Idempotent decision (Get-CDPTicketDecision)' {
    BeforeAll { $script:Created = Utc '2026-12-13T06:24:30Z' }
    It 'issues a ticket when none exists' {
        $d = Get-CDPTicketDecision -ExistingTicket '' -ItemId 125 -CreatedUtc $Created
        $d.Decision | Should -Be 'Issue'; $d.Ticket | Should -BeExactly 'CDP-261213115430-000125'
    }
    It 'treats whitespace as no ticket' {
        (Get-CDPTicketDecision -ExistingTicket '   ' -ItemId 125 -CreatedUtc $Created).Decision | Should -Be 'Issue'
    }
    It 'preserves an issued ticket on retry, even if the business time zone was changed afterwards' {
        $d = Get-CDPTicketDecision -ExistingTicket 'CDP-261213115430-000125' -ItemId 125 -CreatedUtc $Created -TimeZoneId 'GMT Standard Time'
        $d.Decision | Should -Be 'Preserve'; $d.Ticket | Should -BeExactly 'CDP-261213115430-000125'
    }
    It 'replaces a value that the backend never issued for this item (requester-supplied or copied)' {
        $d = Get-CDPTicketDecision -ExistingTicket 'CDP-261213115430-000999' -ItemId 125 -CreatedUtc $Created
        $d.Decision | Should -Be 'Replace'; $d.Ticket | Should -BeExactly 'CDP-261213115430-000125'
        (Get-CDPTicketDecision -ExistingTicket 'VIP-PRIORITY' -ItemId 125 -CreatedUtc $Created).Decision | Should -Be 'Replace'
    }
}
