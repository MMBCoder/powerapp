# Ticket number generation

## Format

```
CDP-YYMMDDHHMMSS-NNNNNN
│   │            └─ SharePoint item ID, zero-padded to a MINIMUM of 6 digits (never truncated)
│   └─ SharePoint "Created" timestamp converted to the CDP Business Time Zone
└─ fixed prefix
```

Example: item **125** created **2026-12-13 06:24:30 UTC**, business time zone *India Standard
Time* (UTC+05:30) → 11:54:30 IST → **`CDP-261213115430-000125`**.
Item **126** created in the same second → **`CDP-261213115430-000126`**.
Item **1234567** → `…-1234567` (7 digits; never cut to 6).

## The expressions (as shipped in *CDP - Process Request Core*)

```text
Compose_Padded_Id        formatNumber(body('Http_Get_Item')?['Id'], '000000')

Compose_Expected_Ticket  concat('CDP-',
                                convertTimeZone(body('Http_Get_Item')?['Created'], 'UTC',
                                                outputs('Compose_Config')?['timeZone'], 'yyMMddHHmmss'),
                                '-', outputs('Compose_Padded_Id'))

Compose_Ticket_Valid     and(equals(base64(substring(concat(existing, '0000'), 0, 4)), base64('CDP-')),
                             endsWith(existing, concat('-', padded)),
                             equals(length(existing), add(17, length(padded))),
                             <12 characters after 'CDP-' are digits>)

Compose_Decision         if(empty(existing), 'Issue', if(valid, 'Preserve', 'Replace'))
```

* `formatNumber(n, '000000')` uses zero placeholders, which set a **minimum** width: larger
  numbers keep all their digits.
* `convertTimeZone` takes **Windows time zone IDs** (`India Standard Time`, `GMT Standard Time`,
  `Eastern Standard Time`, …) and applies daylight-saving rules for the instant converted.
* The prefix check compares base64 encodings because `startsWith()`/`equals()` are
  case-insensitive in WDL; this keeps `cdp-…` from passing as a valid ticket.
* No expression relies on short-circuit evaluation (inputs are padded before `substring`).

## Why it is collision-free

| Requirement | How it is met |
|---|---|
| Unique under simultaneous submissions | The suffix is the **SharePoint item ID**, assigned atomically by SharePoint when the item is inserted. Two items in one list can never share an ID, so they can never share a ticket - regardless of timestamps. |
| Not dependent on timestamps | The timestamp is informational; items created in the same second differ by ID. |
| Not dependent on flow execution order | The ticket is a pure function of the item's own `Created` and `ID`; any run order, any number of parallel runs, gives the same result. |
| No random numbers, no counters | None are used. There is no shared state between runs. |
| Never truncated | Minimum-width padding; IDs above 999999 keep all digits (test vectors `seven-digit-id`, `1234567`). |
| Defence in depth | `TicketNumber` is indexed with **Enforce unique values**; SharePoint rejects any duplicate write. |

## Idempotency rules

* Blank `TicketNumber` → issue the ticket.
* `TicketNumber` already valid **for this item** → keep it, even if the business time zone has
  since been changed (a different timestamp portion is still a legitimately issued ticket).
* Any other value → it was not issued by the backend (typed by a user, copied from another item,
  malformed). It is replaced and the replacement is logged in `FlowError` as `TICKET INTEGRITY`.
  Every backend-issued ticket passes the validity rule, so a real ticket is never replaced.
* The write is a single MERGE guarded by the item's ETag; a concurrent change makes the write fail
  with 412 and the run re-reads and re-decides.
* Retries (scheduled or manual) call the same core flow, so they follow the same rules.

## Concurrency walk-through

| Time (UTC) | Event |
|---|---|
| 06:24:30.120 | Employee A submits → SharePoint creates item **125** |
| 06:24:30.480 | Employee B submits → item **126** |
| 06:24:30.910 | Employee C submits → item **127** |
| 06:25:41 | Trigger fires; runs for 127, 125, 126 start in parallel, in any order |
| | Run 127: `CDP-261213115430-000127`; run 125: `…-000125`; run 126: `…-000126` |
| 06:31 | A transient failure made run 126 fail before writing; the retry flow re-runs 126 and computes the **same** `…-000126` |

## Guarantee and its limits

**Guaranteed:** within one `CDP_Project_Intake` list, no two items receive the same ticket.

**Not guaranteed (and not required):**
* uniqueness across tenants or across independently created lists - every list numbers its own
  items from 1, so `…-000125` can exist in Tenant A and Tenant B (different timestamps make an
  identical full string very unlikely but not impossible);
* uniqueness across a deleted-and-recreated list - IDs restart at 1. Do not delete the
  production list; archive instead;
* migrated items: if requests are copied into a new list, they get new IDs. Keep their original
  `TicketNumber` values (the column is copied as data); new tickets in the new list could in
  theory coincide with a migrated value, in which case *Enforce unique values* rejects the write
  and the run is retried/alerted rather than creating a duplicate.

**Clock:** the timestamp comes from SharePoint's `Created` (server time, UTC), never from the
client device. Configure the SharePoint site's regional time zone to match the business time
zone (checked by `Validation-Script.ps1`) so dates in emails and SharePoint views agree.

## How this was tested

* `PowerAutomate/Expressions/ticket-test-vectors.json` - 14 vectors computed with .NET
  `TimeZoneInfo` (the engine behind `convertTimeZone`): IST, the specification example, IDs
  1 / 999999 / 1000000, year rollover caused by the time zone, US/UK/Sydney daylight saving,
  spring-forward hour, UTC, Nepal (+05:45).
* `Tests/Unit/TicketNumber.Tests.ps1` - PowerShell reference implementation against the vectors,
  minimum-width padding, a 1,000-request same-second simulation with random processing order and
  retries, and the validity/decision matrix.
* `tools/validate_flows.py` - evaluates the **expressions extracted from the shipped flow JSON**
  against the same vectors and the decision matrix (11 cases), with an evaluator that runs
  `if/and/or` eagerly to prove no expression depends on short-circuiting.
* Tenant test (pending): `Tests/Invoke-CDPConcurrencyTest.ps1` with 2, 10 and 20 simultaneous
  submissions - see [Tests/Concurrency-Test-Plan.md](../../Tests/Concurrency-Test-Plan.md).
