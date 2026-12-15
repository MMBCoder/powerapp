# Concurrency test plan

**Acceptance criterion:** every successfully created request has its own ticket number, and no
ticket number is assigned to more than one SharePoint item.

## Offline evidence (already executed - local build)

| ID | Test | Result |
|---|---|---|
| CT-OFF-1 | 2, 10, 20 and 1,000 requests created in the **same second**, processed in random order with retries (`TicketNumber.Tests.ps1`) | **Passed** - all distinct; retries preserved the issued ticket |
| CT-OFF-2 | Shipped flow expressions evaluated for 14 time-zone vectors and 11 idempotency decisions (`validate_flows.py`) | **Passed** |
| CT-OFF-3 | Retry of an item that already has a valid ticket keeps it, and keeps the CDP team's status | **Passed** |
| CT-OFF-4 | Update guarded by ETag (`IF-MATCH`), conflict path retries | **Passed** (structure and expression verified; tenant behaviour in CT-08) |

These prove the algorithm and the shipped expressions. They do not prove platform behaviour,
which the tenant tests below do.

## Tenant tests (to execute in Test and in a second tenant)

Tool: [Invoke-CDPConcurrencyTest.ps1](Invoke-CDPConcurrencyTest.ps1) (PowerShell 7 + PnP.PowerShell).
It tags its items `[CONCURRENCY-TEST <run>]`, waits for the flows, verifies and writes
`Results/concurrency-<run>.csv/.md`. Use `-Cleanup` to recycle the test items afterwards.

| ID | Scenario | Command / procedure | Pass criteria |
|---|---|---|---|
| CT-01 | Two requests in the same second | `-Count 2 -Mode Parallel` (repeat until the report shows a shared creation second) | 2 distinct tickets; both Processed; both equal the recomputation |
| CT-02 | Ten concurrent submissions | `-Count 10 -Mode Parallel` | 10 distinct tickets; ≥1 shared creation second |
| CT-03 | Twenty concurrent submissions | `-Count 20 -Mode Parallel` and `-Count 20 -Mode Batch` | 20 distinct tickets in each run |
| CT-04 | Repeated submissions from the same user | all runs submit as one account | distinct tickets per item; no item processed twice with different tickets |
| CT-05 | Uniqueness across the whole list | built into every run (CAML query per ticket) | no ticket appears on two items |
| CT-06 | Flow retry after failure | Turn **off** *CDP - Process Request Core*; submit 3 requests; confirm items `Failed` (parent marks them); turn it on; run *CDP - Retry Failed Processing* | each item gets exactly one ticket; `ProcessingAttempts` = 2; `FlowError` history kept |
| CT-07 | Ticket generation after an email failure | Edit the Outlook connection reference to a connection whose account has no mailbox (or remove its licence in a test tenant); submit; then restore and run the retry flow | ticket issued immediately; `NotificationStatus = Failed`; after retry `Sent`, emails received once, ticket unchanged |
| CT-08 | Concurrent writers on one item | Submit; while the trigger run is in progress, run *CDP - Process Request Core* manually for the same ID | one ticket value; one run shows a 412 retry or a Preserve decision in its history |
| CT-09 | Tampered ticket before processing | Create an item via REST with `TicketNumber = CDP-000000000000-000001` | backend replaces it with the correct ticket; `TICKET INTEGRITY` in `FlowError` |
| CT-10 | Time-zone change after issue | Change *CDP Business Time Zone*; flows off/on; retry an already-processed item | existing ticket preserved; new requests use the new time zone |

## Recording results

Copy each `Results/concurrency-*.md` summary into
[Deployment-Test-Plan.md → Results log](Deployment-Test-Plan.md#results-log) with the tenant and date.
A single failed check blocks release.
