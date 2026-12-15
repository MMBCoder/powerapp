# Security test plan

Accounts needed in each test tenant: **RequesterA**, **RequesterB** (members of CDP Intake
Requesters only), **Reviewer** (CDP Intake Reviewers), **Outsider** (internal user not shared on
the app and not in any CDP group), **Guest** (B2B guest), the **service account**, a **site owner**.

Tools: the app, the SharePoint list UI, and REST calls with each user's own session (browser
`_api` URLs or `Invoke-PnPSPRestMethod` connected as that user).

## Automated / offline checks (executed)

| ID | Check | Result |
|---|---|---|
| SEC-A1 | Permission model applied idempotently: inheritance broken once, levels/grants correct, Members/Visitors revoked, ReadSecurity=2/WriteSecurity=2 (Pester against FakePnP) | **Passed** |
| SEC-A2 | Requester level lacks Delete and Override List Behaviors; Reviewer has Override, no Delete; Automation has Override + Manage/Enumerate Permissions | **Passed** |
| SEC-A3 | Levels cloned by role type (works on localised sites) | **Passed** |
| SEC-A4 | Validation fails when item-level security is switched off, or the automation account lacks Override List Behaviors | **Passed** |
| SEC-A5 | Spoofed `RequesterEmail` is replaced by the authenticated creator and logged; confirmation goes to the creator (shipped expressions) | **Passed** |
| SEC-A6 | Pre-filled/forged `TicketNumber` is replaced and logged (shipped expressions) | **Passed** |
| SEC-A7 | Requester text is HTML-encoded in emails (script/HTML injection) | **Passed** |
| SEC-A8 | No secrets/credentials in configuration files | **Passed** |

## Tenant tests (to execute)

| ID | Test | Steps | Expected |
|---|---|---|---|
| SEC-01 | Requester can submit | RequesterA submits via the app | Item created, processed, emails received |
| SEC-02 | Requester sees own requests | RequesterA: app *My Requests*; list UI; `_api/web/lists/GetByTitle('CDP_Project_Intake')/items` | Only RequesterA's items, everywhere |
| SEC-03 | Requester cannot see another's request | RequesterB: list UI; REST `items(<A's ID>)`; app details via a crafted ID | Not visible; REST returns 404/empty; app shows "could not be found" |
| SEC-04 | Requester cannot edit the ticket after processing | RequesterA: REST MERGE `TicketNumber` on own processed item | 403 Access denied (item locked to Read) |
| SEC-05 | Requester cannot change status/processing fields | Same as SEC-04 for `Status`, `FlowProcessingStatus` | 403 |
| SEC-06 | Requester cannot delete | RequesterA: delete own item in list UI / REST | Denied |
| SEC-07 | Attachments follow the item | RequesterB opens the direct URL of an attachment on RequesterA's item, **before** lockdown (within 2 min of creation) and **after** | Denied in both cases; record the before-lockdown result explicitly |
| SEC-08 | CDP team access | Reviewer: views all items, opens all attachments, changes Status | Allowed; delete denied |
| SEC-09 | Unauthorised users cannot use the app | Outsider opens the app link | Power Apps: no access to the app |
| SEC-10 | Shared but not a requester | Add Outsider to the app share group only | Access banner; no data; no raw errors |
| SEC-11 | Guests excluded | Guest opens app/list | No access |
| SEC-12 | Spoofed requester (live) | RequesterA creates an item via REST with `RequesterEmail = RequesterB` | Backend corrects it to RequesterA; RequesterB receives nothing; `IDENTITY` logged |
| SEC-13 | Forged ticket (live) | RequesterA creates an item via REST with a ticket value | Replaced by the real ticket; `TICKET INTEGRITY` logged |
| SEC-14 | Window before lockdown | RequesterA edits Status on own item within 1 min of creation | Edit may succeed (documented window); after processing Status is reset to Submitted and the item is locked |
| SEC-15 | Site Members cannot alter the list | Site member (not in CDP groups) opens list settings | No access to the list |
| SEC-16 | Automation account permissions | `Validation-Script.ps1` | All five effective-permission checks pass |
| SEC-17 | Lockdown disabled mode | Set *CDP Item Lockdown Enabled = false* in Test only | `ItemSecurityStatus = Not Applicable`; SEC-04/05 now succeed for own items (documented trade-off) - restore `true` |

Any failure in SEC-01…SEC-13, SEC-15, SEC-16 blocks release.
