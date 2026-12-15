# CDP Project Intake

**Submit your project request to the CDP team.**

An enterprise, multi-tenant Microsoft Power Platform solution that lets internal employees submit
project requests to the CDP (Central Data Platform) team. Every request is stored in SharePoint,
receives a backend-generated, collision-free ticket number (`CDP-YYMMDDHHMMSS-000125`), notifies
the CDP team and the requester by email, and can be tracked by the requester.

```
Employee ──► Power Apps canvas app ──► SharePoint list CDP_Project_Intake (system of record)
                                             │  (item created; SharePoint assigns the item ID)
                                             ▼
                              CDP - Process Project Request (SharePoint trigger)
                                             │  Run a child flow
                                             ▼
                              CDP - Process Request Core  ◄── CDP - Retry Failed Processing (every 30 min)
                               ├─ ticket = CDP-<Created in business TZ>-<item ID ≥6 digits>  (idempotent, ETag-guarded)
                               ├─ email CDP team  +  email requester (authenticated creator)
                               ├─ restrict the item: requester keeps Read only
                               └─ diagnostics in FlowError, admin alert on failure
```

## Run it in another system

All you need is a web browser: no PowerShell, no Entra app registration. Get the files with
**Code → Download ZIP** (or `git clone`); you need three things from it:

| What | Where in this repository |
|---|---|
| The solution package to import | [`Deploy/CDPProjectIntake_backend_unmanaged.zip`](Deploy/) |
| The app, as files you paste into Power Apps Studio | [`PowerApps/Paste/`](PowerApps/Paste/) |
| The full step-by-step guide | [`Documentation/New-Tenant-Quick-Start.md`](Documentation/New-Tenant-Quick-Start.md) |

1. **Prepare.** You need a Power Platform environment with Dataverse and a SharePoint site you own.
   You also need an account that owns the site and has a mailbox, plus the email addresses to
   notify. See [what you change for your system](Documentation/New-Tenant-Quick-Start.md#what-you-change-for-your-system).
2. **Create a blank list** named `CDP_Project_Intake` in the site (optional, recommended).
3. **Import** the package: make.powerapps.com → **Solutions → Import solution**. Pick the two
   connections and fill in the environment variables: site URL, list name, and the team, support
   and admin emails. Put your own address in **CDP Team Email** to get an email for every new
   request.
4. **Run *CDP - Setup SharePoint List*** (Turn on → Run, *Apply security model* = Yes). It builds
   the list, its columns, views and permissions, and emails you a report.
5. **Turn on, in this order:** *CDP - Process Request Core*, *CDP Get App Configuration*,
   *CDP - Process Project Request*, *CDP - Retry Failed Processing*.
6. **Run *CDP - Run Smoke Test*.** It saves a test entry and checks the ticket, both emails and
   the permissions. When it passes, you will have received a *[CDP] New Project Request* email.
7. **Build the app** in Power Apps Studio from `PowerApps/Paste`
   ([Build-In-Studio.md](PowerApps/Build-In-Studio.md)). Share it, and add the people who will
   submit to the SharePoint group *CDP Intake Requesters*.
8. **Submit one request from the app.** It appears in the list with a ticket number, and the
   emails arrive.

If a step fails, its report names the step and shows SharePoint's own error:
[Troubleshooting.md](Documentation/Troubleshooting.md#setup-and-smoke-test).

## Status (read this first)

| Area | State | Evidence |
|---|---|---|
| SharePoint list, permissions, validation scripts (PnP.PowerShell) | **Built and unit-tested offline** | Pester tests incl. idempotency, drift repair, permission model; every PnP cmdlet/parameter checked against PnP.PowerShell 3.5.0 |
| In-solution SharePoint setup + smoke-test flows (browser-only deployment, no app registration) | **Built; statically validated; shipped expressions executed; column XML proven identical to the PowerShell module; imported into real Dataverse with definitions intact. Not yet run against a live site** | `tools/validate_flows.py`, `Tests/Unit/SetupFlow.Tests.ps1`; [Setup-And-Smoke-Test.md](PowerAutomate/Setup-And-Smoke-Test.md) |
| Cloud flows (6) as solution source | **Built; statically validated; key expressions executed** | `tools/validate_flows.py`: references, limits, auth, failure handling, plus the shipped ticket/encoding/retry/setup/smoke-test expressions evaluated against test cases |
| Solution package (backend: 6 flows + 12 environment variables + 2 connection references) | **Packed with Microsoft SolutionPackager and imported successfully into a real Dataverse environment** (managed import, every component verified, all six stored flow definitions identical to source, then cleanly uninstalled; done for the 4-flow and the 6-flow version) | [`Deploy/CDPProjectIntake_backend_unmanaged.zip`](Deploy/) (import package, not a release); [Tenant-Import-Validation.md](Tests/Results/Tenant-Import-Validation.md) |
| Canvas app (5 screens, 193 controls) | **Source built and validated** (Microsoft pa.yaml schema, control templates, Power Fx parser). **Not yet assembled in Power Apps Studio** | `PowerApps/Src`, paste-ready files in `PowerApps/Paste` |
| `.msapp`, managed/unmanaged release ZIPs | **Not produced** - require Power Apps Studio and a Dataverse environment | see `Releases/Release-Manifest.md` |
| Tenant tests (functional, concurrency, security, 2-tenant) | **Planned and scripted, not executed** (they need a provisioned list, bound connections and the app) | `Tests/*.md`, `Tests/Invoke-CDPConcurrencyTest.ps1` |

Overall: **development-ready, not yet test- or production-ready.** See
[Releases/Release-Manifest.md](Releases/Release-Manifest.md) for the exact path to a release.

## Repository map

| Folder | Contents |
|---|---|
| [SharePoint/](SharePoint/) | `List-Schema.json` (single source of truth), idempotent `Provision-CDPProjectIntake.ps1`, `Set-CDPIntakePermissions.ps1`, read-only `Validation-Script.ps1`, shared module, [Permissions-Setup.md](SharePoint/Permissions-Setup.md) |
| [PowerAutomate/](PowerAutomate/) | Flow design docs, [setup and smoke-test flows](PowerAutomate/Setup-And-Smoke-Test.md), [ticket generation](PowerAutomate/Expressions/Ticket-Generation.md), HTML [notification templates](PowerAutomate/Notification-Templates/) |
| [PowerApps/](PowerApps/) | Canvas app source `Src/*.pa.yaml`, generated `Paste/` files, [Build-In-Studio.md](PowerApps/Build-In-Studio.md), architecture/screens/formulas docs |
| [Solution/](Solution/) | Unpacked solution source `src/`, `Environment-Variables.json`, deployment-settings generator, architecture and import/export guides |
| [Configuration/](Configuration/) | Per-tenant configuration (Development = Tenant A, Test = Tenant B, Production template) + JSON schema. No secrets. |
| [Tests/](Tests/) | Unit tests (Pester), test plans, functional test cases, tenant concurrency test script, `Results/` |
| [Documentation/](Documentation/) | [New-tenant quick start](Documentation/New-Tenant-Quick-Start.md), deployment, administrator, employee and troubleshooting guides |
| [tools/](tools/) | Generators and validators (solution builder, flow definitions incl. `flows_deploy.py`, `sp_schema.py`, flow/app validators, Power Fx parse check) |
| [Deploy/](Deploy/) | The validated backend solution package to import into another system (not a release) |
| [Releases/](Releases/) | Release manifest. Binaries are added only after they are produced and validated with Power Platform tooling. |

## Quick start

**Validate everything locally (no tenant needed)**

```powershell
pip install -r tools/requirements.txt
Install-Module PnP.PowerShell, Pester, PSScriptAnalyzer -Scope CurrentUser   # PowerShell 7.4+
dotnet tool install --global Microsoft.PowerApps.CLI.Tool                    # or the pac MSI
pwsh ./build.ps1
```

`build.ps1` regenerates the solution source, runs every validator and test, packs the backend
solution with SolutionPackager and writes [Tests/Results/Local-Validation-Report.md](Tests/Results/Local-Validation-Report.md).
It also assembles `build/CDP-Intake-Deployment-Kit.zip` (package, app paste files, guides). After
you change the solution source, `pwsh ./build.ps1 -UpdateDeployFolder` refreshes the committed
package in [`Deploy/`](Deploy/).

**Deploy from the browser:** see [Run it in another system](#run-it-in-another-system) above.

**Full ALM path (scripted SharePoint provisioning, pac import, managed releases):** follow
[Documentation/Deployment-Guide.md](Documentation/Deployment-Guide.md).

## Key design decisions

* **Ticket uniqueness comes from the SharePoint item ID**, assigned atomically per list; the
  timestamp is informational. No counters, no randomness, no dependency on run order. The core
  flow is idempotent and preserves an issued ticket on every retry. Details:
  [Ticket-Generation.md](PowerAutomate/Expressions/Ticket-Generation.md).
* **SharePoint permissions are the security boundary**: item-level security plus a per-item
  lockdown after processing; the app's gallery filter is only a convenience.
  [Permissions-Setup.md](SharePoint/Permissions-Setup.md).
* **The backend never trusts client identity**: the requester is the server-stamped *Created By*.
* **One processing implementation** (child flow) for first run and retries.
* **No premium connectors**: SharePoint + Office 365 Outlook only; app branding is read from
  environment variables through a Power Apps-triggered flow.
* **Everything tenant-specific is configuration**: 12 environment variables, 2 connection
  references, `Configuration/<env>.json`. No URLs, mailboxes or credentials in code.
* **Deployable from the browser**: the solution carries its own SharePoint setup and smoke-test
  flows, so a new tenant needs no PowerShell and no Entra app registration. Both provisioning
  paths read the same `List-Schema.json`, and tests prove they create the same columns.
