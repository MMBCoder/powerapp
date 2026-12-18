# Start here: deploy CDP Project Intake into another Microsoft 365 tenant

This guide is for the person who sets up CDP Project Intake in a new tenant or Power Platform
environment, using only a web browser. You don't need PowerShell or an Entra app registration.
It takes about 1.5 to 2 hours, most of which is building the app in Power Apps Studio (step 6).

When you finish:

* every request submitted in the app is saved in **your** SharePoint site's `CDP_Project_Intake` list;
* each request gets a ticket number such as `CDP-261215104512-000001`;
* the **CDP Team Email** you choose receives an email for every new request, and the requester
  receives a confirmation.

Steps 3 and 5 run two built-in flows that set up and test SharePoint and email. Both flows report
exactly what they did, and they fail visibly if something isn't right.

## Before you start

| You need | Why, and how to check |
|---|---|
| A Power Platform environment **with Dataverse** | Solutions need Dataverse. In make.powerapps.com, pick the environment; if **Solutions** is in the left menu, the environment is ready. If it isn't, create a free *Developer* environment (Power Platform admin center → Environments → New) or ask your admin to add Dataverse. |
| A SharePoint site where you are an **owner** | The list goes here. A dedicated site is best: the setup removes the site's Members and Visitors groups from this list, so only the CDP groups can open it. In **Site settings → Regional settings**, set the time zone you want ticket numbers to use. |
| An account for the two connections | It must be an **owner of the site** (to create the list and its permissions) and have an **Exchange Online mailbox** (the emails are sent from it). Your own account is fine for a pilot; use a dedicated service account for production. |
| Three email addresses | **CDP Team Email** (receives every new request: use your own address if you want the email), **Support Email** (shown to employees) and **Admin Alert Email** (receives the setup report, the smoke test report and failure alerts; it can be the same as the team address). |
| The two inputs | `CDPProjectIntake_backend_unmanaged.zip` (the solution to import) and the `PowerApps/Paste` folder (the app to paste into Studio). Both are in the GitHub repository (`Deploy/` and `PowerApps/Paste/`; **Code → Download ZIP** gets everything) and in the deployment kit that `build.ps1` assembles. |
| Data policy (DLP) | Your tenant's data loss prevention (DLP) policy for this environment must allow **SharePoint** and **Office 365 Outlook** in the same group. It must also not block SharePoint's **Send an HTTP request to SharePoint** action. Ask your Power Platform admin if you aren't sure. |

## What you change for your system

Nothing in the code, the flows or the app source changes between systems, and you don't edit
any file in the repository. Every system-specific value is set in one of the places below,
during the steps that follow.

| What | Where you set it | Value for the new system | Needed |
|---|---|---|---|
| CDP SharePoint Site URL | Import wizard (step 2), or **Solutions → CDP Project Intake → Environment variables** | Your site, e.g. `https://yourtenant.sharepoint.com/sites/CDPIntake` | Yes |
| CDP SharePoint List Name | Same | `CDP_Project_Intake` (or pick the list) | Yes |
| CDP Team Email | Same | The mailbox that must get an email for every new request (your address) | Yes |
| CDP Support Email | Same | Contact shown to employees | Yes |
| CDP Admin Alert Email | Same | Gets the setup and smoke-test reports and failure alerts; can be the team address | Yes |
| *CDP Intake - SharePoint* connection | Import wizard, or **Solutions → … → Connection references** | A SharePoint connection signed in as a **site owner** | Yes |
| *CDP Intake - Office 365 Outlook* connection | Same | An Outlook connection of an account **with a mailbox**; emails are sent from it | Yes |
| CDP Business Time Zone | Environment variables | Windows time zone ID, e.g. `GMT Standard Time` (default `India Standard Time`) | If not India |
| SharePoint site time zone | Site → **Settings → Site information → View all site settings → Regional settings** | The same zone as CDP Business Time Zone | If not India |
| Branding: Brand Name, Header Title, Primary and Secondary Color, Logo URL | Environment variables | Your names; colours as `#RRGGBB`; logo as an https URL or `builtin` | Optional |
| CDP Item Lockdown Enabled | Environment variables | `true` (recommended) | Optional |
| Who can submit | SharePoint group **CDP Intake Requesters** (setup flow input, or the site's group page) | People, an Entra security group, or *Everyone except external users* | Yes |
| The CDP team | SharePoint group **CDP Intake Reviewers** | The team members | Yes |
| App data source and flow | Power Apps Studio (step 6) | `CDP_Project_Intake` through the two SharePoint environment variables; the flow *CDP Get App Configuration* | Yes |
| App sharing | Power Apps → the app → **Share** | Users or a security group, as *User* | Yes |
| Data policy (DLP) | Power Platform admin center (an admin does this) | SharePoint and Office 365 Outlook in the same group; SharePoint's *Send an HTTP request* action allowed | If your tenant restricts them |

**Don't change** the list title `CDP_Project_Intake`, the column names, or the names of the CDP
groups and permission levels. The app and the flows refer to them by name.

**Later changes:**

* After you change an environment variable, turn the flows that use it off and on again so they
  read the new value.
* To install a newer package, import it the same way. The package contains no variable values
  or connections, so the ones you set stay in place. The wizard shows the connection references
  again; confirm the same connections. Afterwards, check that the four production flows are
  still on, and run the smoke test again.

**PowerShell path only** ([Deployment-Guide.md](Deployment-Guide.md), Option B): also copy
`Configuration/Production.Template.json` to `Configuration/Production.json` and replace every
`<<…>>` placeholder. That covers the tenant domain, the PnP app client ID, the site URL, the
automation account, the group members, the environment URL, the variable values above and the
two connection IDs.

## Step 1. Create the empty list (30 seconds, recommended)

In the SharePoint site: **+ New → List → Blank list**, name it exactly **`CDP_Project_Intake`**, then
select **Create**. You don't need to add any columns.

This lets you pick the list in the import wizard. The setup flow in step 3 adds the columns,
views and permissions. If you skip this step, the setup flow creates the list itself.

## Step 2. Import the solution

1. Go to make.powerapps.com, select your environment, then **Solutions → Import solution → Browse**.
   Choose `CDPProjectIntake_backend_unmanaged.zip`, then select **Next**.
2. **Connections:** for **CDP Intake - SharePoint** and **CDP Intake - Office 365 Outlook**, select
   a connection that is signed in as the connection account. You can also create a new one with
   **+ New connection**.
3. **Environment variables:**

   | Variable | Value |
   |---|---|
   | CDP SharePoint Site URL | Your site, e.g. `https://yourtenant.sharepoint.com/sites/CDPIntake` |
   | CDP SharePoint List Name | Pick **CDP_Project_Intake**, or type `CDP_Project_Intake` |
   | CDP Team Email | The address that must receive an email for every new request |
   | CDP Support Email | Shown to employees in the app and in confirmation emails |
   | CDP Admin Alert Email | Receives reports and failure alerts |
   | CDP Business Time Zone | The Windows time zone ID that matches the site's regional setting, e.g. `India Standard Time`, `GMT Standard Time`, `Eastern Standard Time` |
   | Brand name, header title, colours, logo | Optional; the defaults show "CDP Project Intake" |

4. Select **Import** and wait for *Successfully imported*. All flows arrive turned off. That is
   intentional.

   Power Apps may instead say *imported with warnings*, and the downloadable log may show, once
   per flow, **0x80040216 – "Workflow state change was skipped … because no state change was
   requested"**. That is expected and is not an error: it only means the flows were left off. The
   import succeeded if the log's *Solution* sheet shows **Status: Processed** and **CDP Project
   Intake** appears in your Solutions list.

If you skipped a variable, set it now: **Solutions → CDP Project Intake → Environment variables**,
open the variable, then select **+ New value**.

## Step 3. Run "CDP - Setup SharePoint List"

1. **Solutions → CDP Project Intake → Cloud flows → CDP - Setup SharePoint List**, then select **Turn on**.
2. Select **Run**. Fill in the three inputs:
   * **Requester members** (optional): email addresses of the people who may submit requests,
     separated by `;`.
   * **CDP team members** (optional): email addresses of the CDP team.
   * **Apply security model**: **Yes**.
3. Select **Run flow**, then open the run. It takes 1 to 3 minutes.

**Success** means the run shows *Succeeded* and a report email reaches the Admin Alert Email. The
report lists every column, view, group and permission the flow created or found.

**Failure** means the run shows *Failed*. The report (the email, or *Compose_Report* in the run)
names each failed step and gives SharePoint's own error message. Fix the cause and run the flow
again. It only adds what is missing, so running it again is always safe.

Details: [Setup-And-Smoke-Test.md](../PowerAutomate/Setup-And-Smoke-Test.md).

## Step 4. Turn on the four production flows, in this order

1. **CDP - Process Request Core**
2. **CDP Get App Configuration**
3. **CDP - Process Project Request**. This flow watches the list, so it can only be turned on after step 3.
4. **CDP - Retry Failed Processing**

If a flow refuses to turn on, open **Solutions → CDP Project Intake → Connection references** and
check that both references show a connection with no warning.

## Step 5. Run "CDP - Run Smoke Test"

This step proves that an entry saved to the list is processed and emailed, before anyone uses the
app.

1. Turn on **CDP - Run Smoke Test** and select **Run** (leave *Keep the test item* empty).
2. Wait. It takes 3 to 10 minutes, because SharePoint triggers check for new items every 1 to 5
   minutes depending on your licence.

**Passed** means the run shows *Succeeded*, the report shows 7 green checks, and three emails arrive:

* at the **CDP Team Email**: *[CDP] New Project Request - CDP-… - [SMOKE TEST] …*. This is the
  email you will get for every request;
* at the connection account's mailbox: *Your CDP Project Request Has Been Submitted - CDP-…*;
* at the Admin Alert Email: the smoke test report.

The test entry is then moved to the site recycle bin.

**Failed** means each failed check explains what to look at, and the test entry stays in the list
so you can read its **Flow Error** column. See [Troubleshooting.md](Troubleshooting.md#setup-and-smoke-test).

## Step 6. Build the app in this environment

Follow [Build-In-Studio.md](../PowerApps/Build-In-Studio.md), using the files in `PowerApps/Paste`.
Build the app inside the **CDP Project Intake** solution in this environment. The parts that
matter for this tenant are:

* **Data → Add data → SharePoint**: on the **Advanced** tab, pick the environment variables
  *CDP SharePoint Site URL* and *CDP SharePoint List Name*. The data source must be named
  `CDP_Project_Intake`.
* **Power Automate pane → Add flow → CDP Get App Configuration**.

Building the app in the same environment as the list means its data source points at your site
from the start, so you don't need to rebind it later.

## Step 7. Give people access

People need both of these:

1. **The app**: open the app's **⋯ → Share** and add the users or an Entra security group as
   **User**. Don't share it with *Everyone*, and don't add guests.
2. **The list**: anyone who submits requests must be in **CDP Intake Requesters**. Add them with
   the setup flow's *Requester members* input, or in SharePoint under **Settings → Site
   permissions → Advanced permissions settings → CDP Intake Requesters → New → Add users**. You
   can add individual people or an Entra security group. If every employee may submit, you can
   add *Everyone except external users*. The CDP team goes in **CDP Intake Reviewers**.

Without the group membership, the app shows "you don't have access" and nothing can be saved.
Requesters only ever see their own requests.

## Step 8. Submit one real request from the app

Open the app and choose **New Request**. Fill in the form, add an attachment and select
**Submit**. Within a few minutes:

* the confirmation screen shows the ticket number;
* the CDP Team Email receives the notification and the requester receives the confirmation;
* the request is in the `CDP_Project_Intake` list (the **All Requests** view);
* *My Requests* in the app shows it.

## Final checklist

* [ ] The setup flow run *Succeeded* and its report has no Failed rows
* [ ] All four production flows are turned on
* [ ] The smoke test run *Succeeded*, and the team notification email arrived
* [ ] A request submitted from the app is in the list with a ticket, and both emails arrived
* [ ] A second requester (not in the CDP team) sees only their own requests

## If you want to use PowerShell instead

[Deployment-Guide.md](Deployment-Guide.md) (Option B) provisions the same list with
`SharePoint/Provision-CDPProjectIntake.ps1`. That path needs PowerShell 7.4 and a PnP Entra app
registration. Both paths build the same list: the field definitions are identical, and automated
tests check that.

## What has been verified, and what your tenant run proves

* Verified offline (`build.ps1`): all six flow definitions pass static checks; the setup and
  smoke-test flows' expressions are executed against test cases; the column definitions match
  the tested PowerShell module exactly; and the permission masks match Microsoft's values.
* Verified in a real Dataverse environment: this package, with all six flows, imported cleanly.
  Every stored flow definition matched the source, and the package uninstalled without leaving
  anything behind. The setup and smoke-test flows have not yet *run* against a live SharePoint
  site.
* Not yet done anywhere: assembling the app in Studio (step 6).

That is why steps 3, 5 and 8 exist. When all three pass in your tenant, you have verified the
deployment end to end.
