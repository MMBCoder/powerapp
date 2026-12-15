# Deployment guide - deploying CDP Project Intake into a Microsoft 365 tenant

Audience: the target tenant's Power Platform / SharePoint administrator. Time: about 1-2 hours
the first time. Every tenant gets its own list, data, connections, mailboxes and branding;
nothing is shared between tenants.

> **Browser only, no PowerShell?** Follow [New-Tenant-Quick-Start.md](New-Tenant-Quick-Start.md).
> It uses the solution's own *CDP - Setup SharePoint List* and *CDP - Run Smoke Test* flows and
> needs no Entra app registration. This guide covers the full ALM path, including the scripted
> option.

## 0. Prepare

| You need | Notes |
|---|---|
| Power Platform environment **with Dataverse** | Solutions, environment variables and connection references require Dataverse. A dedicated environment is recommended (not the Default environment). |
| SharePoint site for the list | Its owner account runs the scripts. Set the site's regional time zone to the CDP business time zone. |
| Service account | Licensed for Microsoft 365 / Power Automate with a mailbox (it sends the emails). |
| Entra security groups | Employees allowed to use the app; the CDP team. |
| Workstation (Option B, and `pac`-based import) | PowerShell 7.4+, `Install-Module PnP.PowerShell -Scope CurrentUser`, Power Platform CLI (`pac`). |
| PnP Entra app registration (Option B only) | Since Sept 2024 PnP.PowerShell needs your own app: `Register-PnPEntraIDAppForInteractiveLogin -ApplicationName "CDP Intake PnP" -Tenant <tenant>.onmicrosoft.com -Interactive` (needs an admin to consent). Note its client ID. Option A needs none of this. |
| Configuration file | Copy `Configuration/Production.Template.json` to `Configuration/<Env>.json` and fill every `<<…>>`. |
| Release | `Releases/CDPProjectIntake_<version>_managed.zip` (see Releases/Release-Manifest.md) |

## The 13 steps

### 1. Create/select the target Power Platform environment
Power Platform admin center → Environments → New (type Production or Sandbox, **Add a Dataverse
data store = Yes**). Note the environment URL; put it in `powerPlatform.environmentUrl`.

### 2. Ensure Dataverse is available
The environment must show a Dataverse URL (`https://<org>.crm.dynamics.com`). Check that the
environment's **DLP policy** allows SharePoint and Office 365 Outlook in the same data group
(both are normally *Business*).

### 3. Provision the SharePoint list
There are two ways to do this. Both build the same list: the field XML is identical, views,
groups, permission levels and item-level security are the same, and
`Tests/Unit/SetupFlow.Tests.ps1` checks this.

**Option A - the in-solution flow (no PowerShell, no app registration).** It runs after the import
(step 4). Optionally create a blank list named `CDP_Project_Intake` in the site now, so you can
pick it in the import wizard. Then, before step 10, turn on and run **CDP - Setup SharePoint List**
with *Apply security model = Yes*, as in [New-Tenant-Quick-Start.md](New-Tenant-Quick-Start.md)
step 3. The run fails, with a per-step report, if anything could not be done. The flow's
connection account must be a site owner. The flow adds that account to *CDP Intake Automation*.

**Option B - PowerShell (PnP.PowerShell):**
```powershell
cd SharePoint
./Provision-CDPProjectIntake.ps1 -ConfigPath ../Configuration/<Env>.json -WhatIf          # preview
./Provision-CDPProjectIntake.ps1 -ConfigPath ../Configuration/<Env>.json -IncludePermissions -ReportPath ../Tests/Results/provision-<env>
./Validation-Script.ps1        -ConfigPath ../Configuration/<Env>.json -ReportPath ../Tests/Results/validation-<env>
```
Copy the printed **List ID** into `sharePoint.listId` in the configuration file. The scripts are
safe to run again at any time. Review [Permissions-Setup.md](../SharePoint/Permissions-Setup.md)
before applying permissions (the site Members group is removed from the list by design).

### 4. Import the managed solution
Create the two connections first (make.powerapps.com → Connections → *SharePoint* and
*Office 365 Outlook*, signed in as the **service account**), put their IDs in
`connectionReferences`, then:
```powershell
pwsh ./Solution/tools/New-CDPDeploymentSettings.ps1 -ConfigPath ./Configuration/<Env>.json
pac auth create --environment <environment-url>
pac solution import --path ./Releases/CDPProjectIntake_<version>_managed.zip --settings-file ./build/deploymentSettings.<Env>.json --publish-changes
```
(Or import in the portal: Solutions → Import → choose the ZIP; the wizard asks for connections
and environment variable values.)

### 5. Configure environment variables
If not supplied by the settings file: Solutions → CDP Project Intake → Environment variables.
Required: *CDP SharePoint Site URL*, *CDP SharePoint List Name* (list ID), *CDP Team Email*,
*CDP Support Email*, *CDP Admin Alert Email*. Review the branding and time-zone values.

### 6. Configure the SharePoint connection reference
*CDP Intake - SharePoint* → the service account's SharePoint connection. Confirm the service
account is in **CDP Intake Automation** (step 3 does this from the configuration file).

### 7. Configure the Office 365 Outlook connection reference
*CDP Intake - Office 365 Outlook* → the service account's Outlook connection.

### 8. Rebind and validate the canvas app data source
Open the app in Studio (Solutions → CDP Project Intake → app → Edit). In **Data**, the
SharePoint source must point at this tenant's site and list. If it still references the
development tenant, remove and re-add it through the environment variables, named
`CDP_Project_Intake` - [Data-Source-Configuration.md](../PowerApps/Data-Source-Configuration.md).
Environment variables do not guarantee this on every import; always check.

### 9. Validate the flow trigger site/list
Open *CDP - Process Project Request* → the trigger shows the environment variables. Confirm
their current values are this tenant's site and list.

### 10. Activate the cloud flows
With Option A, run **CDP - Setup SharePoint List** first: the next flows need the list.
Turn on, in this order: **CDP - Process Request Core**, CDP Get App Configuration,
CDP - Process Project Request, CDP - Retry Failed Processing. (After changing any environment
variable later, turn flows off and on so triggers pick up the new values.) *CDP - Setup
SharePoint List* and *CDP - Run Smoke Test* are run by hand. Turn them off again after use if
you prefer.

### 11. Publish the application
Open the app → Publish (if you changed the data source in step 8).

### 12. Share with the internal employee security group
App → Share → add the **employee security group** as *User* (not co-owner). Do not share with
Everyone, and do not include guests. Add the CDP team group as well. Optionally add to Teams
(app details → *Add to Teams*).

### 13. Smoke tests
0. Run **CDP - Run Smoke Test**. It saves a test entry, waits for it to be processed, and checks
   the ticket, both emails, the notification status, the item permissions and the requester
   identity. It then emails a report and fails the run if any check failed. Details:
   [Setup-And-Smoke-Test.md](../PowerAutomate/Setup-And-Smoke-Test.md).
1. As an employee: submit a request with one attachment → confirmation shows a ticket within a
   few minutes → both emails arrive.
2. As the CDP team: the request is visible in **All Requests**; change Status to *Under Review*;
   the employee sees it in the app.
3. As another employee: the first employee's request is not visible.
4. (Option B workstations) `./SharePoint/Validation-Script.ps1 -ConfigPath ../Configuration/<Env>.json -IncludeDataChecks` → exit 0.
5. Optional: `./Tests/Invoke-CDPConcurrencyTest.ps1 -ConfigPath ./Configuration/<Env>.json -Count 10 -Cleanup`.

Full test plans: [Deployment-Test-Plan.md](../Tests/Deployment-Test-Plan.md),
[Security-Test-Plan.md](../Tests/Security-Test-Plan.md).

## Rollback
Delete the managed solution (removes app and flows; the list and its data remain). Re-import the
previous version if needed.
