# Flow 1 - CDP - Process Project Request (+ CDP - Process Request Core)

Source of truth: [tools/flows.py](../tools/flows.py) generates
`Solution/src/Workflows/CDPProcessProjectRequest-*.json` and `CDPProcessRequestCore-*.json`.
Do not edit the JSON by hand; change `flows.py` and run `python tools/build_solution.py`.

## Why two flows

| Flow | Trigger | Responsibility |
|---|---|---|
| **CDP - Process Project Request** | SharePoint *When an item is created* on `CDP_Project_Intake` | Calls the core flow with the new item's ID. If the core flow fails or is off, marks the item `Failed` (so the retry flow picks it up) and fails the run (visible in monitoring). |
| **CDP - Process Request Core** | *Manually trigger a flow* (child flow), input `ItemId` (+ `Mode`) | All processing for one item. Also called by *CDP - Retry Failed Processing*, and can be run by an admin from the portal for a single item. |

A retry must never produce a different ticket than first processing. Keeping the logic in one
child flow that both triggers call is how that is guaranteed - there is no second copy of the
ticket expression to drift.

## Configuration it reads (environment variables)

`CDP SharePoint Site URL`, `CDP SharePoint List Name`, `CDP Team Email`, `CDP Business Time Zone`,
`CDP Brand Name`, `CDP Header Title`, `CDP Primary Color`, `CDP Support Email`,
`CDP Admin Alert Email`, `CDP Item Lockdown Enabled`. Connection references:
`cdp_CDPIntakeSharePoint`, `cdp_CDPIntakeOutlook` (embedded; owned by the automation account).

## Core flow, step by step

### Step 1 - variables and configuration
Initialises the run variables, composes `Compose_Config` from the environment variables and
`Compose_List_Api` - the REST path to the list, `lists(guid'…')` when the variable holds a list ID
(what the import wizard's picker stores) or `lists/GetByTitle('…')` when it holds the title.

**Configuration validation** (`Scope_Validate_Configuration`): the site URL must be `https://…`,
the list reference non-empty and the team email contain `@`; the time zone is probed with
`convertTimeZone()`. Any problem becomes a readable `CONFIGURATION ERROR: …`, the item is marked
`Failed` and the admin mailbox is alerted. Requests are never lost to a misconfiguration.

### Steps 2-4 - ticket (Scope_Ticket, Do-until max 4 attempts)
1. `Http_Get_List` - reads the list root folder (for item links) and proves access.
2. `Http_Get_Item` - **fresh read** of the item with its `ETag` (the trigger payload may be stale).
3. Expected ticket:
   ```
   concat('CDP-',
          convertTimeZone(<Created>, 'UTC', <CDP Business Time Zone>, 'yyMMddHHmmss'),
          '-',
          formatNumber(<ID>, '000000'))
   ```
4. Idempotency decision on the stored `TicketNumber`:
   * **blank → Issue** the expected ticket;
   * **valid for this item → Preserve** it (exactly `CDP-` + 12 digits + `-` + this item's padded ID)
     - even if the business time zone was changed after it was issued;
   * **anything else → Replace** it (it was never issued by the backend) and log `TICKET INTEGRITY`.
5. Identity: requester = server-stamped *Created By* (claims → UPN). `RequesterEmail` and
   `RequestedBy` are set from it; a mismatch is corrected and logged as `IDENTITY`.
6. `Http_Merge_Item` - **one** MERGE with `IF-MATCH: <ETag>` setting `TicketNumber`,
   `FlowProcessingStatus = Processed`, `SubmissionDate = Created` (server time), `RequesterEmail`,
   `RequestedById`, `ProcessingAttempts + 1`, `LastProcessedOn`, and `Status = Submitted` only
   when a ticket is issued (a retry never resets the CDP team's status).
7. HTTP 412 (someone changed the item between read and write) → wait 3 s and retry from the read.
   Any other error stops the loop with a diagnostic.

The run then **responds to the caller immediately** (`Respond_Processed`), so the parent flow and
the retry flow are not held up by email and lockdown.

### Steps 5-6 - notifications (each in its own Try/Catch)
* Attachment names are listed (HTML-encoded) for the CDP team email.
* **CDP team email** to `CDP Team Email` - subject
  `[<Brand>] New Project Request - <Ticket> - <Project name>` (default brand `CDP`).
* **Requester confirmation** to the **authenticated creator's mailbox** - subject
  `Your <Brand> Project Request Has Been Submitted - <Ticket>`.
* Each email is sent only if its `…NotifiedOn` timestamp is blank, so retries resend only what
  is missing. All requester-typed text is HTML-encoded (no HTML/script injection into email).
* One MERGE records `NotificationStatus` (`Sent`/`Failed`), the timestamps, and any error in
  `FlowError`. **A failed email never touches the ticket or `FlowProcessingStatus`.**

### Item lockdown
When `CDP Item Lockdown Enabled = true`: wait until Created + 2 min, break inheritance (copy),
remove *CDP Intake Submitter* bindings, grant the author **Read**, set
`ItemSecurityStatus = Restricted`. Details and rationale:
[SharePoint/Permissions-Setup.md](../SharePoint/Permissions-Setup.md#4-why-list-settings-alone-are-not-enough---per-item-lockdown).

### Step 7 - error handling
| Stage | Failure handling |
|---|---|
| Configuration | `CONFIGURATION ERROR` message; item `Failed`; admin alert; run Failed |
| Ticket | item `FlowProcessingStatus = Failed` (via `IF-MATCH: *`), `FlowError` entry, `ProcessingAttempts + 1`, admin alert ("will retry" or "retries exhausted"), response `Failed`, run Failed |
| Notifications | `NotificationStatus = Failed`, error logged, admin alert; ticket untouched |
| Lockdown | `ItemSecurityStatus = Failed`, error logged, admin alert; ticket and emails untouched |

`FlowError` is a newest-first log (`yyyy-MM-dd HH:mm:ss UTC | STAGE | message`), capped at
10,000 characters. It is administrative only; requesters never see it.

**Retry policies:** every SharePoint and Outlook action uses exponential retry (4 attempts,
10 s base, 5 s-1 h), covering throttling (429) and transient 5xx errors. 4xx errors are handled
by the logic above, not retried blindly.

## Failure scenarios

| # | Scenario | Result for the requester | Recovery |
|---|---|---|---|
| F1 | Flow off / core flow off when the request is created | Request saved, no ticket yet | Retry flow processes `Pending` items older than 20 min |
| F2 | SharePoint throttling / transient 5xx | None (retried automatically) | Built-in retry policy |
| F3 | Item edited between read and write (412) | None | Re-read and retry, up to 4 attempts |
| F4 | Two runs process the same item at once | Same ticket (deterministic); one MERGE wins, the other re-reads and preserves | ETag + idempotency |
| F5 | Invalid time zone / missing site URL or team email | Ticket delayed; app shows "being generated" then "taking longer" | Fix the environment variable, flows off/on, retry |
| F6 | Automation account lost access | Ticket delayed | Restore group membership; retry |
| F7 | Team email fails (mailbox, connection) | Ticket issued and shown | Retry flow resends only the team email |
| F8 | Requester email fails | Ticket issued and shown in app | Retry flow resends only the requester email |
| F9 | Lockdown fails | Requester can still edit own item; integrity checks still apply | Retry flow re-attempts lockdown |
| F10 | Requester pre-fills or edits `TicketNumber` | Backend replaces it with the real ticket | Logged `TICKET INTEGRITY` |
| F11 | Request created via API with someone else's email | Confirmation goes to the real creator; email corrected | Logged `IDENTITY` |
| F12 | 5 failed attempts | "Retries exhausted" admin alert | Fix cause, reset `ProcessingAttempts` to 0 (see Administrator guide) |
| F13 | Item deleted before processing | Nothing to process | Run fails with "Could not read item"; no data affected |

## Limits and timing
* SharePoint *When an item is created* is a polling trigger. Typical latency is 1-5 minutes
  depending on the licence's minimum polling interval; the app's confirmation screen waits up to
  6 minutes (`nfTicketPollMaxAttempts × nfTicketPollSeconds`) and then tells the user the ticket
  will arrive by email.
* Changing an environment variable requires turning the flows **off and on** so the trigger
  re-registers with the new site/list.
