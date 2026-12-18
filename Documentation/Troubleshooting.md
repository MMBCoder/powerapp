# Troubleshooting

Start with: the item's **Flow Error** column, the **Needs Attention** view, the admin alert email
(it contains the flow run ID), and `SharePoint/Validation-Script.ps1 -IncludeDataChecks`. In a new
tenant, start with the reports of **CDP - Setup SharePoint List** and **CDP - Run Smoke Test**.

## Setup and smoke test

Both flows email a table (to the Admin Alert Email, else the Team Email) and show it in
`Compose_Report` in the run. Every failed row carries SharePoint's own error text.

| Report row / symptom | Likely cause | Fix |
|---|---|---|
| Import says "imported with warnings"; the log shows `0x80040216` "Workflow state change was skipped … because no state change was requested" for each flow | Expected: the flows are shipped turned off, so the importer has nothing to switch on | Nothing to fix. Confirm that *CDP Project Intake* is in the Solutions list, then continue with the setup flow |
| Flow will not turn on: connection or "invalid connection reference" | Connection reference not bound, or the connection needs re-sign-in | Solutions → CDP Project Intake → Connection references → open each → select a working connection |
| Run fails immediately: action blocked by policy / DLP | The environment's data policy separates SharePoint and Outlook, or blocks *Send an HTTP request to SharePoint* | Ask the Power Platform admin to allow both connectors in the same group and that action for this environment |
| *Site access* Failed: "missing these rights … Manage Lists / Create Groups / Manage Permissions" | The SharePoint connection's account is not a site owner | Add the account to the site's Owners, or rebind *CDP Intake - SharePoint* to a site owner's connection; run again |
| *Site access* Failed: "Cannot open the site" | Wrong *CDP SharePoint Site URL* (typo, `/SitePages/...` suffix), or no access | Use the site's root URL (`https://tenant.sharepoint.com/sites/Name`); run again |
| *Configuration* Warning: list variable empty | *CDP SharePoint List Name* not set | Set it to `CDP_Project_Intake` (the other flows need it) |
| *List* Failed: "not a custom list" | A document library or other list type already uses the name | Use another site or rename the existing object |
| *List* Failed: "holds a list ID that does not exist" | The variable contains a GUID from another site | Set it to `CDP_Project_Intake`; run again |
| *Column* Failed: "exists with type …" | Someone created a column with that internal name and another type | Rename or remove that column (after saving its data), run again |
| *Permission level* Failed: "already exists with different rights" | A level named *CDP Intake …* was edited | Restore the rights listed in [Permissions-Setup.md](../SharePoint/Permissions-Setup.md), or delete the level so the flow recreates it |
| *Permission level* / *Group* Failed: "customize permission levels … inherited" | The site is a subsite that inherits permission levels | Use a site collection (any modern team or communication site), or break permission-level inheritance on the subsite |
| *Group member* Failed for an address | Address unknown to SharePoint, or an external/guest account | Check the spelling; guests are intentionally not supported |
| Smoke test: "Still Pending after about 20 minutes" | *CDP - Process Project Request* or *CDP - Process Request Core* is off, or its trigger cannot see the item | Turn both on (core first); open their run history. If there are no runs at all, check that the connection account is in *CDP Intake Automation* (setup step 7) |
| Smoke test: processing Failed | Read the Flow Error text in the check's detail (configuration, list access, time zone) | Fix the cause, then run the smoke test again |
| Smoke test: team or requester email not sent | Outlook connection broken, or the connection account has no mailbox/licence | Repair the Outlook connection reference; use an account with an Exchange Online mailbox |
| Smoke test: item permissions Failed | The connection account lacks *Manage Permissions* on the list | Run the setup flow again (it adds the account to *CDP Intake Automation*) |
| Smoke test: "Could not remove the test entry" (warning) | The connection account cannot delete items (by design the Automation level has no delete right) | Delete the `[SMOKE TEST]` item by hand |

## Requests and tickets

| Symptom | Likely cause | Fix |
|---|---|---|
| No ticket for any new request; flows show no runs | Flows off; or the service account lacks *Override List Behaviors*, so the trigger cannot see employees' items | Turn flows on (core first). Run `Validation-Script.ps1`: the Automation checks must pass; add the account to *CDP Intake Automation* |
| No ticket; item `Failed`, `CONFIGURATION ERROR` | Missing/invalid site URL, list, team email, or invalid time zone ID | Correct the environment variable; flows off/on; retry (Administrator guide) |
| `Cannot read the CDP list` | Wrong list value, list renamed/deleted, or connection account lost access | Check *CDP SharePoint List Name* (list ID preferred); restore group membership |
| `SharePoint update failed: … unique` | A value already used was written to Ticket Number (e.g. after a migration) | Inspect both items; the uniqueness constraint protected you. Clear the wrong value and retry |
| `Ticket could not be saved after repeated … (412)` | The item was being edited continuously | Retry later (automatic) |
| Ticket timestamp an hour off | Business time zone set to a zone without the expected daylight saving, or a fixed-offset zone | Use the correct Windows ID (e.g. *GMT Standard Time* for UK with BST). Existing tickets are kept |
| `TICKET INTEGRITY` warnings | Someone typed/copied a value into Ticket Number | Expected protection; investigate if frequent |
| `IDENTITY` warnings | An item was created with someone else's email (API/script) | Expected protection; investigate the creator |
| Retries exhausted alert | 5 failed attempts | Fix the cause, set Processing Attempts to 0, retry |

## Email

| Symptom | Likely cause | Fix |
|---|---|---|
| Ticket issued, `NotificationStatus = Failed` | Outlook connection broken/expired, mailbox unlicensed, recipient invalid | Repair the connection (Connection references), check the service account mailbox; the retry flow resends only missing emails |
| CDP team gets nothing, requester does | *CDP Team Email* wrong or the DL blocks external senders | Correct the variable; allow the service account to send to the DL |
| Requester got the email at an unexpected address | Expected: it goes to the account that created the item (*Created By*) | - |
| Emails look unstyled | Mail client strips styles | Content remains readable; templates use inline styles for Outlook |

## App

| Symptom | Likely cause | Fix |
|---|---|---|
| Red "you don't have access" banner | User not in *CDP Intake Requesters* | Add the user/group; restart the app |
| User cannot open the app | App not shared with the user's group | Share the app with the employee security group |
| Data source errors after import / app shows dev data | Data source still bound to the development site | Rebind as in Data-Source-Configuration.md, publish |
| Default branding instead of tenant branding | *CDP Get App Configuration* off, or invalid colour/logo values | Turn the flow on; colours must be `#RRGGBB`, logo an https URL or `builtin` |
| "Ticket being generated…" for a long time | Trigger latency (1-5 min) or processing failure | Check the item's Flow Processing Status; see Requests and tickets above |
| Attachment rejected | Larger than 10 MB, or file type blocked by SharePoint | Compress/split; check the tenant's blocked file types |
| Go-live date shows one day off in SharePoint or email | Site regional time zone differs from *CDP Business Time Zone* | Align the site's regional settings (Validation-Script reports a warning) |
| My Requests shows nothing for a user who submitted | `Requester Email` differs from the user's sign-in (UPN changed) | The backend stores the sign-in name; for renamed accounts update the column on old items |

## Permissions and lockdown

| Symptom | Likely cause | Fix |
|---|---|---|
| `ItemSecurityStatus = Failed` | Service account lacks *Manage Permissions*; or the *Read* role ID is unavailable | Run `Set-CDPIntakePermissions.ps1`; check the Role id 1073741826 line in the validation report |
| Requesters can see others' requests | Item-level security switched off, or users got a broader role | Run `Validation-Script.ps1` (fails on this) and `Set-CDPIntakePermissions.ps1` |
| Validation warns about unique scopes | Many processed items (each is restricted) | Archive old Completed/Rejected requests |

## Scripts

| Symptom | Fix |
|---|---|
| `A valid Entra app (client) ID is required` | Register your PnP app (`Register-PnPEntraIDAppForInteractiveLogin`) and set `tenant.pnpClientId`. If an app registration is not possible in this tenant, use the **CDP - Setup SharePoint List** flow instead ([New-Tenant-Quick-Start.md](New-Tenant-Quick-Start.md)) |
| `Configuration … still contains template placeholders` | Replace every `<<…>>` in the configuration file |
| `Existing permission level differs` | Someone edited a CDP Intake permission level; restore the rights listed in Permissions-Setup.md |
| `Type expected … MANUAL REVIEW` | A column with that internal name exists with another type. Do not delete data blindly; migrate it, then rerun |
