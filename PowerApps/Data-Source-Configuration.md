# Data source configuration

## Data sources used by the app

| Name in the app | Type | Bound through | Purpose |
|---|---|---|---|
| `CDP_Project_Intake` | SharePoint list | Environment variables **CDP SharePoint Site URL** + **CDP SharePoint List Name** (data-source type), connection reference **CDP Intake - SharePoint** | Create requests (form + attachments), read own requests |
| `CDPGetAppConfiguration` | Power Automate flow (Power Apps V2 trigger) | Solution flow **CDP Get App Configuration** | Branding values from environment variables |

No premium connectors are used, so the app runs under standard Microsoft 365 licensing (the
solution itself still needs a Dataverse-enabled environment).

## Columns the app uses

| Display name (formulas) | Internal name (`DataField`, flows, REST) | Type | App usage |
|---|---|---|---|
| Project Name | `Title` | Text (120) | written by form; shown everywhere |
| Project Description | `Description` | Multi-line plain text | written by form; details screen |
| Expected Go-Live Date | `ExpectedGoLiveDate` | Date only | written by form; list/details |
| Requester Email | `RequesterEmail` | Text | written by form (`User().Email`); My Requests filter |
| Submission Date | `SubmissionDate` | Date & time | written by form (`Now()`, normalised by backend); filters |
| Ticket Number | `TicketNumber` | Text (unique) | read only (written by backend) |
| Status | `Status` | Choice | read only (CDP team maintains it) |
| Flow Processing Status | `FlowProcessingStatus` | Choice | read on the confirmation screen |
| Created By | `Author` | Person | details screen |
| Attachments | `Attachments` | Attachments | form card; details screen |

Never rename display names in SharePoint after the app is built - formulas reference them. The
provisioning script and the *CDP - Setup SharePoint List* flow set them identically in every
tenant.

## Why environment variables for the data source

A canvas app normally stores the SharePoint site and list it was built against. Binding the data
source to **data-source environment variables** (Add data → SharePoint → **Advanced** tab) makes
the site and list part of each environment's configuration instead of the app. The flows use the
same two variables, so the app and the flows can never point at different lists.

* *CDP SharePoint Site URL* (`dataset`) - the site URL.
* *CDP SharePoint List Name* (`table`, child of the site variable) - the import wizard's picker
  stores the **list ID (GUID)**; a list title also works for the flows. The provisioning script
  prints the list ID for the deployment settings file.

## After importing into another tenant - validate, and rebind if needed

Environment variables solve most of the portability problem, but do not assume they solve all of
it. After every import into a new tenant:

1. Open the app in Studio (edit), **Data** pane: the data source must show the target tenant's
   site. Play the app and confirm *My Requests* loads and a test submission lands in the target
   list.
2. If the data source still shows the development site, errors, or the app was imported before
   the variables had values: **remove** `CDP_Project_Intake` from the app and **add it again**
   exactly as in [Build-In-Studio.md](Build-In-Studio.md) step 2 (Advanced → environment
   variables). The name must again be `CDP_Project_Intake`; formulas then resolve unchanged.
   Save and publish. In a managed environment, do this in the development environment and
   re-deploy, or (if your governance allows) as an unmanaged layer in the target.
3. Re-test (Deployment test DEP-08/DEP-09).

## Delegation and limits

* The My Requests query is fully delegable (see [PowerFx-Formulas.md](PowerFx-Formulas.md)).
* Point lookups use `ID = …`, always delegable.
* Data row limit 2000 (Settings → General) only affects non-delegable operations, of which the
  app has none on the list.
* List view threshold: the columns used in filters (`RequesterEmail`, `Status`,
  `FlowProcessingStatus`, `NotificationStatus`, `ItemSecurityStatus`, `TicketNumber`) are indexed
  by the provisioning script, so queries stay below the 5,000-item threshold at scale.
