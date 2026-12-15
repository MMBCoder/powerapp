# Permissions setup - CDP_Project_Intake

SharePoint permissions are the **security boundary** of CDP Project Intake. The Power Apps gallery
filter (`'Requester Email' = User().Email`) is a convenience only: a user who opens the list in
SharePoint, calls the REST API or builds their own app sees exactly what SharePoint allows - so
SharePoint must allow the right things.

Applied by [Set-CDPIntakePermissions.ps1](Set-CDPIntakePermissions.ps1) (or
`Provision-CDPProjectIntake.ps1 -IncludePermissions`), verified by
[Validation-Script.ps1](Validation-Script.ps1). Both are idempotent and support `-WhatIf`.
Without PowerShell, the in-solution flow **CDP - Setup SharePoint List** (*Apply security model =
Yes*) applies the same model: the same permission levels, groups, grants, Members/Visitors
removal and item-level security
([Setup-And-Smoke-Test.md](../PowerAutomate/Setup-And-Smoke-Test.md)). It adds group members from
its run inputs. Add *Everyone except external users* or Entra groups in the site's group page.

## 1. Roles

| Role | Who | Can | Cannot |
|---|---|---|---|
| **Requester** | Internal employees (SharePoint group *CDP Intake Requesters*; members from configuration, e.g. an *All Employees* security group or *Everyone except external users*) | Submit requests and attachments; read their **own** requests, tickets and statuses | See other employees' requests or attachments; change a processed request's ticket, status or processing fields; delete requests; change list settings |
| **CDP team** | *CDP Intake Reviewers* | Read and update **every** request (status, review), open all attachments | Delete requests; change list settings or permissions |
| **Automation** | *CDP Intake Automation* - only the account that owns the flow connections | Read/update every request; restrict a processed item's permissions | Delete requests |
| **Administrators** | Site Owners (Full Control, inherited copy) | Everything, incl. deleting and changing permissions | - |

External guests are not included in any group (internal-only release).

## 2. Permission levels created

All three are **clones of the built-in Contribute level, located by role type** (not by name),
so the script also works on sites whose permission levels are localised (e.g. *Mitwirken*).

| Permission level | Added rights | Removed rights | Used by |
|---|---|---|---|
| CDP Intake Submitter | - | DeleteListItems, DeleteVersions, ManagePersonalViews | Requesters |
| CDP Intake Reviewer | **CancelCheckout** (UI name *Override List Behaviors*) | DeleteListItems, DeleteVersions | CDP team |
| CDP Intake Automation | **CancelCheckout**, **ManagePermissions**, **EnumeratePermissions** | DeleteListItems, DeleteVersions | Flow connection account |

*Override List Behaviors* is the right that bypasses the list's item-level security ("Users with
the Cancel Checkout permission can read and edit all items"). It is what lets the CDP team and the
flow see every request while requesters see only their own. If the permission level already
exists but lacks a right, the script reports **Failed** rather than trusting it.

## 3. List configuration

| Setting | Value | Why |
|---|---|---|
| Permission inheritance | Broken, current assignments **copied** | Owners keep Full Control; list access is managed separately from the site |
| Site *Members* group on the list | **Removed** | Members usually hold *Edit*, which includes *Manage Lists* - enough to switch item-level security off |
| Site *Visitors* group on the list | **Removed** | No business need for read access |
| Read access (item-level) | **Read items that were created by the user** (`ReadSecurity = 2`) | Requesters see only their own requests |
| Create and edit access (item-level) | **Create items and edit items that were created by the user** (`WriteSecurity = 2`) | Required so Power Apps can add attachments to the new item (adding an attachment is an edit of the item) |
| Group grants | Requesters → Submitter, Reviewers → Reviewer, Automation → Automation | Least privilege per role |

Review the `-WhatIf` output before running for real: removing the Members group is intentional
but visible to site owners.

## 4. Why list settings alone are not enough - per-item lockdown

With `WriteSecurity = 2` a requester can still edit **their own** item through SharePoint or the
REST API, including `TicketNumber`, `Status` and `FlowProcessingStatus`. SharePoint has no
column-level permissions, so the solution enforces "cannot change ticket or status" in two layers:

1. **Integrity checks in the backend** (always on). On every run the core flow:
   * keeps an existing ticket only if it is well-formed **and ends with the item's own ID** -
     anything else was never issued by the backend and is replaced (logged as `TICKET INTEGRITY`);
   * overwrites `RequesterEmail` / `RequestedBy` with the server-stamped *Created By* identity
     (logged as `IDENTITY`), so nobody can submit "as" someone else or redirect the confirmation;
   * forces `Status = Submitted` when it issues a ticket.
2. **Per-item lockdown** (`CDP Item Lockdown Enabled` = `true`, the default). After processing,
   the core flow waits until at least 2 minutes after creation (so attachment uploads have
   finished), then:
   1. breaks inheritance on the item, copying the list's assignments;
   2. removes every *CDP Intake Submitter* binding from the item;
   3. grants the item's author the built-in **Read** level (role definition id `1073741826`,
      the same in every site; verified by the validation script);
   4. sets `ItemSecurityStatus = Restricted`.

   Result: the requester can still open the request and its attachments, but can no longer edit
   it; the CDP team, automation account and owners keep their access through the copied
   assignments. A failure is recorded as `ItemSecurityStatus = Failed`, alerted, and retried.

**Window of exposure:** between creation and lockdown (normally under ~5 minutes) the requester
can edit their own item. Layer 1 neutralises the meaningful tampering in that window (ticket,
identity, status). Description/title edits in that window are the requester's own content.

### Unique permission scopes

Lockdown creates one unique permission scope per request. SharePoint's limit is 50,000 per list;
Microsoft's general recommendation is to stay below 5,000. `Validation-Script.ps1
-IncludeDataChecks` counts them (warning at 4,000). For an intake list this is years of volume;
before the threshold, archive completed requests to a yearly archive list. Set
`CDP Item Lockdown Enabled = false` only if your security policy accepts layer 1 alone.

## 5. Attachments

Attachments live in the list's hidden `Attachments/<item id>/` folder and are authorised through
their item. After lockdown only the item's assignments apply (requester Read, CDP team,
automation, owners). The security test plan includes a direct-URL test for another user's
attachment both **before** and **after** lockdown (test SEC-07) - run it in every tenant.

## 6. Flow connection account (important)

Use a dedicated, licensed service account (e.g. `svc-cdpintake@contoso.com`) that is a member of
**CDP Intake Automation** and owns both connection references.

* Without *Override List Behaviors* the SharePoint trigger sees only items the service account
  created itself - **the flow silently never fires for employees' requests**.
* Without *Manage Permissions* lockdown fails (`ItemSecurityStatus = Failed`).

`Validation-Script.ps1` evaluates the account's effective permissions on the list and fails if
any of ViewListItems, EditListItems, CancelCheckout, ManagePermissions, EnumeratePermissions is
missing. Alternative (simpler, broader): make the account a Site Owner.

## 7. The app itself

* Share the canvas app with an Entra **security group** of internal employees (not "Everyone").
  Users who are not shared on the app cannot open it.
* Being able to open the app does not grant data access: the SharePoint groups above do.
* No custom authentication exists; identity is Microsoft Entra ID throughout.

## 8. Verify

```powershell
./Validation-Script.ps1 -ConfigPath ../Configuration/Test.json -IncludeDataChecks -ReportPath ../Tests/Results/validation-test
```

Then run the manual cases in [../Tests/Security-Test-Plan.md](../Tests/Security-Test-Plan.md).
