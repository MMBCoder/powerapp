# Connection references

| Logical name | Display name | Connector | Used by |
|---|---|---|---|
| `cdp_CDPIntakeSharePoint` | CDP Intake - SharePoint | SharePoint (`shared_sharepointonline`) | All flows except *CDP Get App Configuration*; the canvas app's data source |
| `cdp_CDPIntakeOutlook` | CDP Intake - Office 365 Outlook | Office 365 Outlook (`shared_office365`) | *CDP - Process Request Core* (notifications, admin alerts); *CDP - Setup SharePoint List* and *CDP - Run Smoke Test* (reports) |

Flows reference them as `"runtimeSource": "embedded"`, so the flows always run with the
connections bound to these references - never with the person who triggered them.

## Who owns the connections

Create both connections as a **dedicated service account** of the target tenant (for example
`svc-cdpintake@contoso.com`), not a personal account:

* SharePoint: the account must be a member of the **CDP Intake Automation** SharePoint group
  (Override List Behaviors + Manage Permissions on the list). Without it the trigger never sees
  employees' requests. See [Permissions-Setup.md](../SharePoint/Permissions-Setup.md#6-flow-connection-account-important).
  *CDP - Setup SharePoint List* adds the account to that group itself, but it needs the account
  to be a **site owner** while it builds the list and its permissions.
* Outlook: emails are sent **from this mailbox**. Use a shared mailbox-capable licensed account
  with a recognisable display name (e.g. "CDP Project Intake").
* Licence: Microsoft 365 licence with Power Automate (standard connectors only).

## Binding during import

* **Import wizard:** the wizard lists both references; pick or create a connection for each.
* **pac / pipelines:** create the connections first (make.powerapps.com → Connections → New, as
  the service account), copy each connection's ID (from its URL), put them in
  `Configuration/<env>.json → connectionReferences`, then generate the settings file with
  `Solution/tools/New-CDPDeploymentSettings.ps1`.

Connection IDs identify a connection; they are not secrets. **No credentials are stored in this
repository, the solution, the flows or the app.**

## Rotating the account

1. Create new connections as the new account; add it to *CDP Intake Automation*.
2. Solutions → CDP Project Intake → Connection references → edit each reference → select the new
   connection.
3. Turn the four production flows off and on. Run **CDP - Run Smoke Test**.
