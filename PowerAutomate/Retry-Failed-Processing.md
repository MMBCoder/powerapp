# Flow 2 - CDP - Retry Failed Processing

Source of truth: [tools/flows.py](../tools/flows.py) (`build_retry_flow`) → generated
`Solution/src/Workflows/CDPRetryFailedProcessing-*.json`.

## Purpose
Recover automatically from every failure mode of *CDP - Process Request Core* without ever
issuing a second, different ticket. The retry flow contains **no processing logic of its own**:
it only finds items that need work and calls the core flow for each, so retries are exactly as
idempotent as first processing.

## Trigger
Recurrence every **30 minutes**, trigger concurrency **1** (runs never overlap). It can also be
started manually from the flow's page ("Run") after fixing a configuration problem.

## Candidate selection
Five REST queries (filters on indexed choice columns, `$top=50` each, ordered by ID):

| Query | Filter | Covers |
|---|---|---|
| Failed | `FlowProcessingStatus eq 'Failed'` | ticket stage failures, config errors, core flow crashed |
| Stale pending | `FlowProcessingStatus eq 'Pending' and Created lt <now − 20 min>` | trigger missed, flows were off |
| Notification failed | `NotificationStatus eq 'Failed'` | team and/or requester email failed |
| Lockdown failed | `ItemSecurityStatus eq 'Failed'` | item permissions not restricted |
| Lockdown pending | `ItemSecurityStatus eq 'Pending' and FlowProcessingStatus eq 'Processed' and Created lt <now − 20 min>` | lockdown never ran |

The results are merged with `union()` (each item once) and filtered to
`ProcessingAttempts < 5`. Each remaining ID is passed, **sequentially**, to the core flow with
`Mode = Retry`. `Compose_Run_Summary` records how many items each query found, how many were
retried and how many were skipped at the attempt limit.

## What a retry does (per item)
| Item state | Core flow behaviour |
|---|---|
| No ticket | issues the ticket (same deterministic value first processing would have produced) |
| Valid ticket present | **preserves it**; never regenerates |
| Team email already sent (`TeamNotifiedOn` set) | does not resend it |
| Requester email already sent | does not resend it |
| Lockdown already `Restricted` | skips lockdown |
| Every run | `ProcessingAttempts + 1`, `LastProcessedOn` updated |

## Attempt limit
After 5 attempts an item is no longer retried automatically and the admin mailbox receives a
"Manual intervention required" alert. See *Retrying one request* in the
[Administrator guide](../Documentation/Administrator-Guide.md).

## Manual retry options
1. **One item now:** open *CDP - Process Request Core* → **Run** → `ItemId` = the SharePoint ID.
2. **Several items:** fix the cause, then in the list set `ProcessingAttempts` to `0` on the items
   (and `FlowProcessingStatus = Failed` if they are stuck `Pending`); the next retry run picks
   them up. Use the **Needs Attention** view to find them.

## Duplicate-email risk (documented, low)
An email is recorded as sent in the same update that records the notification status. If that
single update fails after a successful send, the next retry can resend that one email. The
retry flow only selects items older than 20 minutes and never overlaps itself, so two
simultaneous sends from first processing and a retry are not expected.

## Why there is no separate notification-retry flow (Flow 3)
The core flow already retries notifications independently of the ticket (per recipient,
timestamp-gated), and the retry flow selects `NotificationStatus = Failed`. A third flow would
duplicate logic without adding reliability.
