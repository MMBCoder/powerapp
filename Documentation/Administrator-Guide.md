# Administrator and CDP team guide

## Daily work (CDP team)

Open the SharePoint list **CDP_Project_Intake** (site in *CDP SharePoint Site URL*).

| View | Shows |
|---|---|
| **All Requests** (default) | Every request, newest first: ticket, project, status, go-live, submitted, requester, processing state |
| **Open Requests** | Not Completed/Rejected, ordered by go-live date - your review queue |
| **Needs Attention** | Processing, notification or lockdown failures, and requests still Pending |
| **My Requests** | Requests you submitted yourself |

**Reviewing a request:** open it, read the description and attachments, then set **Status**:
`Submitted → Under Review → In Progress → Completed` or `Rejected`. The requester sees the new
status in the app straight away. Do not edit Ticket Number, Flow Processing Status, Flow Error,
Notification Status, Item Security Status, Processing Attempts or the "Notified On" dates - they
are maintained by the flows (they are hidden from the SharePoint forms for that reason).

Deleting requests is restricted to site owners; prefer **Rejected** to deletion so the ticket
history remains.

## Monitoring

| Signal | Where |
|---|---|
| Admin alert emails | *CDP Admin Alert Email* mailbox: one email per failed stage, with item link, run ID and diagnostic |
| Needs Attention view | items that need work |
| Flow run history | Power Automate → Solutions → CDP Project Intake → each flow → 28-day run history. Failed runs of *CDP - Process Project Request* / *Core* indicate items marked Failed |
| `Validation-Script.ps1 -IncludeDataChecks` | schema, permissions, automation account, ticket integrity (format, uniqueness, processed-without-ticket), unique-scope count. Run monthly and after any change |
| Retry flow summary | each *CDP - Retry Failed Processing* run's last action (`Compose_Run_Summary`) |
| End-to-end health check | Run **CDP - Run Smoke Test** after any change to connections, environment variables or permissions. It saves a test entry, checks the ticket, both emails and item security, emails a report, and removes the entry if all checks pass |

## Understanding `FlowError`
Newest first, one line per event: `yyyy-MM-dd HH:mm:ss UTC | STAGE | message`.

| Stage | Meaning |
|---|---|
| `FAILED` | Ticket stage failed (configuration, access, SharePoint). Item `Failed`, retried automatically |
| `WARNING` | `TICKET INTEGRITY` (a non-issued ticket value was replaced) or `IDENTITY` (requester email corrected to the real creator) - investigate repeated occurrences |
| `NOTIFICATION` | An email failed; ticket is fine; retried automatically |
| `ITEM SECURITY` | Lockdown failed; requester can still edit own item; retried automatically |

## Retrying processing
* **Automatic:** every 30 minutes, up to 5 attempts per item.
* **One item now:** Power Automate → *CDP - Process Request Core* → **Run** → `ItemId` = the
  item's ID (shown in the ID column / URL), `Mode` = `Manual`.
* **After 5 failed attempts** (you received "retries exhausted"): fix the cause (see
  Troubleshooting), set **Processing Attempts** to `0` on the item (edit via *Edit in grid view*
  or the item's details pane), and either wait for the next retry run or run the core flow for it.

A retry never changes an issued ticket and never resends an email that was already sent.

## Configuration changes
Solutions → CDP Project Intake → **Environment variables**: change the value, then turn the
affected flows **off and on**. Branding changes appear in the app the next time users start it.

| To change | Variable |
|---|---|
| CDP team mailbox | CDP Team Email |
| Support contact shown to employees | CDP Support Email |
| Failure alert mailbox | CDP Admin Alert Email |
| Ticket/email time zone | CDP Business Time Zone (Windows ID). Existing tickets are kept. Align the SharePoint site's regional settings |
| App name / colours / logo | CDP Header Title, CDP Brand Name, CDP Primary/Secondary Color, CDP Logo URL |
| Per-item lockdown | CDP Item Lockdown Enabled (`true` recommended) |

Validation rules in the app (lengths, attachments, past-date rule) are named formulas in
`App.Formulas` - change them in the development environment and redeploy.

## Access management
* Employees: add/remove members of the employee security group (app sharing) **and** the
  SharePoint group *CDP Intake Requesters* (data access) - usually the same Entra group added once.
* CDP team: *CDP Intake Reviewers*.
* Service account: *CDP Intake Automation* only.
Re-run `Set-CDPIntakePermissions.ps1` after site changes; it only fixes drift.

## Capacity housekeeping
Each processed request gets unique permissions. The validation script warns at 4,000 such items
(SharePoint limit 50,000 per list). Before that, move Completed/Rejected requests older than a
year to an archive list (keeping Ticket Number as data) so the active list stays small.

## Service account rotation
See [Connection-References.md](../Solution/Connection-References.md#rotating-the-account).
