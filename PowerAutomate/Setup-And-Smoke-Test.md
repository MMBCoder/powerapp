# Setup and smoke-test flows

Two manually-run flows ship in the solution so that a new tenant can be set up and verified with no
PowerShell and no Entra app registration. Both use only the solution's two connection references.
Both write one report row per step, email the table, and **fail the run when any step failed**,
so a broken deployment never looks successful.

Source: `tools/flows_deploy.py` (generated into `Solution/src/Workflows`). The definitions of the
list come from `SharePoint/List-Schema.json` through `tools/sp_schema.py`, the same file the
PowerShell scripts read.

## CDP - Setup SharePoint List

| | |
|---|---|
| Trigger | Manual. Inputs: *Requester members* (text), *CDP team members* (text), *Apply security model* (yes/no; empty = yes) |
| Runs as | The **CDP Intake - SharePoint** connection (must be a site owner) and **CDP Intake - Office 365 Outlook** for the report |
| Reads | `CDP SharePoint Site URL`, `CDP SharePoint List Name` (empty = `CDP_Project_Intake`), team/admin email, brand |
| Safe to re-run | Yes. It creates what is missing and never deletes, renames or retypes data |

### What it does, in order

| Stage | REST calls (Send an HTTP request to SharePoint) | Notes |
|---|---|---|
| 1. Pre-check | `GET _api/web?$select=EffectiveBasePermissions`, `GET _api/web/currentuser` | Stops with a clear message unless the account has *Manage Lists* (and, for the security model, *Create Groups* + *Manage Permissions*), i.e. is a site owner |
| 2. List | `GET _api/web/lists?$filter=Title eq '…'` (or `Id eq guid'…'`); `POST _api/web/lists` (BaseTemplate 100); `MERGE` list settings | An existing list must be a custom list. A list **ID** in the variable that does not exist is reported, not guessed |
| 3. Columns | per column: `GET …/fields?$filter=InternalName eq '…'`; `POST …/fields/createfieldasxml` (`Options: 8` = AddFieldInternalNameHint); `MERGE …/fields(guid'…')` for `Indexed` then `EnforceUniqueValues`; built-in *Title* renamed to *Project Name*, max 120 | Field XML is **byte-identical** to `ConvertTo-CDPFieldXml` (Pester test). If SharePoint refuses to create a column together with its index/uniqueness, the flow creates it without them and applies `Indexed`, then `EnforceUniqueValues`. A column with the right internal name but another type is reported as a conflict and left alone |
| 4. Views | `GET …/views`; `POST …/views/add` for each missing view | Existing views are not modified |
| 5. Permission levels | `GET _api/web/roledefinitions`; `POST _api/web/roledefinitions` with `BasePermissions` High/Low | Masks = Contribute ± the schema rights, from Microsoft's `PermissionKind` bits (`tools/reference/sharepoint-permission-kinds.json`). An existing level is checked right by right |
| 6. Groups | `GET _api/web/sitegroups?$filter=Title eq '…'`; `POST _api/web/sitegroups` | CDP Intake Requesters / Reviewers / Automation |
| 7. List permissions | `POST …/breakroleinheritance(copyRoleAssignments=true,clearSubscopes=false)` (only when still inheriting); `POST …/roleassignments/addroleassignment(...)` per group; connection account added to *CDP Intake Automation* | Copying keeps owners' access; `clearSubscopes=false` keeps per-item restrictions already applied |
| 8. Site groups | `GET _api/web?$expand=AssociatedMemberGroup,AssociatedVisitorGroup`; `GET …/roleassignments`; `POST …/removeroleassignment(...)` | Removes the site Members/Visitors groups' direct rights on this list (Limited Access is kept). Reported as a warning if it cannot |
| 9. Item-level security | `MERGE` list `{"ReadSecurity":2,"WriteSecurity":2}` | Requesters read and edit only their own items |
| 10. Members | `POST _api/web/ensureuser`; `POST _api/web/sitegroups/getbyname('…')/users` | From the two text inputs (`;` or `,` separated) |
| Report | Office 365 Outlook *Send an email (V2)* to the admin mailbox (else the team mailbox) | Same table in `Compose_Report` in the run |

"Does it exist?" is always answered with a `$filter` query (empty result = missing), never by
interpreting a not-found error. Request bodies that create things use the verbose JSON format
from Microsoft's REST documentation (`__metadata` type names); updates use the same `MERGE`
pattern as the processing flows.

### What it does not do

* It does not repair drift in an **existing** column's or view's other settings (display name,
  required, choices, view columns). `SharePoint/Validation-Script.ps1` detects such drift.
* It does not add *Everyone except external users* (that needs the tenant ID); add it in the
  site's group page if every employee may submit.
* It does not create the SharePoint site, connections, or the canvas app.

## CDP - Run Smoke Test

| | |
|---|---|
| Trigger | Manual. Input: *Keep the test item* (yes/no; empty = no) |
| Runs as | Both connection references |
| Duration | 3-10 minutes typical; gives up after 20 minutes of polling |

1. Checks the configuration (site URL, list, team email).
2. Saves a `[SMOKE TEST]` entry with `POST …/items` as the connection account - the same list the
   app writes to, with every required column filled.
3. Polls the entry every 30 seconds until it is processed (or failed): `FlowProcessingStatus`,
   `NotificationStatus` and `ItemSecurityStatus` all final.
4. Checks, each reported Passed/Failed with details:

   | Check | Passes when |
   |---|---|
   | Request processed by the flows | `FlowProcessingStatus = Processed` |
   | Ticket number issued | `TicketNumber` equals `CDP-<Created in the business time zone>-<ID, 6+ digits>` exactly (same formula as the core flow) |
   | Email to the CDP team | `TeamNotifiedOn` is set |
   | Confirmation email to the requester | `RequesterNotifiedOn` is set |
   | Notification status recorded | `NotificationStatus = Sent` |
   | Item permissions | `Restricted` (or `Not Applicable` when *CDP Item Lockdown Enabled* is `false`) |
   | Requester recorded from the signed-in identity | `RequestedBy` = the entry's creator |

5. Moves the entry to the site recycle bin when every check passed (unless *Keep the test item*);
   keeps it for diagnosis otherwise. Recycling needs delete rights, which site owners have; if the
   account cannot, the report says so (warning) and you delete it by hand.
6. Emails the report and fails the run if any check failed.

The test proves the backend path: list write → trigger → ticket → both emails → item security.
It does not exercise the canvas app (step 8 of the quick start does).

## Evidence

| Check | Where |
|---|---|
| Static validation of both flows (references, auth, limits, nesting, every failure handled or logged) | `tools/validate_flows.py` (build step 3) |
| Shipped expressions executed: list lookup filters, rights pre-check (owner/Edit/Contribute), column situations, request bodies, permission-level verification, grants, Members/Visitors removal, member parsing, report encoding and failure semantics, smoke-test checks for good, stuck, failed and partial runs | `tools/validate_flows.py` |
| Column XML identical to `ConvertTo-CDPFieldXml`; views, groups, item-level security identical to the module; masks recomputed independently; `PermissionKind` values match the SharePoint client assembly; the setup flow deletes nothing | `Tests/Unit/SetupFlow.Tests.ps1` (build step 7) |
| Accepted by Dataverse: imported as part of the managed solution; stored definitions identical to source; clean uninstall | [Tenant-Import-Validation.md](../Tests/Results/Tenant-Import-Validation.md) run 2 |
| Run against a live SharePoint site | **Not yet.** First tenant run: [Deployment-Test-Plan.md](../Tests/Deployment-Test-Plan.md) DEP-B1…B6 |
