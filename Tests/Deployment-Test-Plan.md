# Deployment and multi-tenant test plan

Run in **two independent tenants** (e.g. Tenant A = Development/Contoso, Tenant B =
Test/Fabrikam - see `Configuration/`), each with its own Dataverse environment, SharePoint site,
mailboxes, service account and branding.

## Offline packaging checks (executed by build.ps1)

| ID | Check | Result |
|---|---|---|
| DEP-A1 | Solution source packs with SolutionPackager (`pac solution pack`) | **Passed** |
| DEP-A2 | `pac solution create-settings` discovers 12 environment variables (types, data-source keys, parent) and 2 connection references | **Passed** |
| DEP-A3 | Pack → unpack round trip reproduces every source file; flow definitions identical | **Passed** |
| DEP-A4 | No tenant-specific URL, mailbox or credential in the solution source | **Passed** (flows reference only environment variables; values ship empty) |
| DEP-A5 | Deployment settings generated from Configuration/*.json; production template refused while placeholders remain | **Passed** |
| DEP-A6 | Managed import of the backend solution into a real Dataverse environment; components verified; stored flow definitions identical to source; clean uninstall | **Passed** for the 4-flow version (run 1) and the 6-flow version (run 2) - [Results/Tenant-Import-Validation.md](Results/Tenant-Import-Validation.md) |
| DEP-A7 | Setup and smoke-test flows: static rules (every failure handled after HTTP actions only or logged by a catch; every stage in the final outcome check), shipped expressions executed, column XML identical to the PowerShell module, permission masks vs Microsoft's PermissionKind | **Passed** (`tools/validate_flows.py`, `Tests/Unit/SetupFlow.Tests.ps1`) |

## Browser-only deployment (no PowerShell) - per tenant

Procedure: [Documentation/New-Tenant-Quick-Start.md](../Documentation/New-Tenant-Quick-Start.md).

| ID | Step | Expected |
|---|---|---|
| DEP-B1 | Import `CDPProjectIntake_backend_unmanaged.zip` in the portal; bind both connections; set the variables | Import succeeds; 6 flows (off), 12 variables, 2 references |
| DEP-B2 | Run *CDP - Setup SharePoint List* (Apply security model = Yes) on a site where the list does not exist | Run Succeeded; report shows the list, 16 columns, 4 views, 3 permission levels, 3 groups Created; grants, Members/Visitors removal and item-level security Updated |
| DEP-B3 | Run it again | Run Succeeded; every row Exists or Updated; nothing duplicated |
| DEP-B4 | Run it with a connection account that is only a site member | Run Failed at *Site access* with the missing rights named; nothing changed |
| DEP-B5 | Turn on the four production flows; run *CDP - Run Smoke Test* | Run Succeeded; 7 checks Passed; team notification and requester confirmation received; test entry in the recycle bin |
| DEP-B6 | Turn *CDP - Process Project Request* off; run the smoke test | Run Failed after ~20 min: "Still Pending … turned on"; entry kept for diagnosis |

## Per-tenant deployment tests

| ID | Step | Expected |
|---|---|---|
| DEP-01 | `Provision-CDPProjectIntake.ps1 -WhatIf`, then for real | Report "Succeeded"; list ID printed |
| DEP-02 | Run provisioning again | Every line "Unchanged"; no changes made |
| DEP-03 | `Set-CDPIntakePermissions.ps1` (WhatIf, then real), run twice | Succeeded; second run unchanged |
| DEP-04 | `Validation-Script.ps1 -IncludeDataChecks` | Exit code 0; time-zone check Passed |
| DEP-05 | Import managed solution with the tenant's settings file | Import succeeds; 6 flows, 12 variables, 2 references present |
| DEP-06 | Bind connection references (service account) | Both references bound |
| DEP-07 | Turn the four production flows on (core first) | All four on, no activation errors |
| DEP-08 | Open the app in edit mode; check the data source | Points at this tenant's site/list; rebind if not (Data-Source-Configuration.md) |
| DEP-09 | Play: submit a request | Lands in this tenant's list only |
| DEP-10 | Ticket, both emails, My Requests | As FT-15…FT-19, with this tenant's mailboxes and branding |
| DEP-11 | Share the app with the employee security group; publish | Employees can open it; Outsider cannot |
| DEP-12 | Concurrency CT-01…CT-03 | Pass |
| DEP-13 | Security SEC-01…SEC-16 | Pass |
| DEP-14 | Retry: CT-06, CT-07 | Pass |
| DEP-15 | Teams: add the app to Teams and submit | Works |

## Multi-tenant checks (both tenants deployed)

| ID | Check | Expected |
|---|---|---|
| MT-01 | Different SharePoint URLs | Each app writes only to its own tenant's list |
| MT-02 | Different notification mailboxes | Each tenant's CDP team receives only its own requests |
| MT-03 | Different administrator connections | Each tenant's flows run as its own service account |
| MT-04 | Branding | Tenant A shows CDP/#155EEF; Tenant B shows its own name/colour (e.g. DPT/#0E7C66); text stays readable |
| MT-05 | No development references | Search the exported managed solution and the app's data sources for the development tenant's domain - no matches |
| MT-06 | No cross-tenant data | Requests submitted in A are absent from B and vice versa |
| MT-07 | Independent ticket generation | Both tenants issue tickets; each list's tickets are unique; different business time zones produce timestamps in their own zone |

## Results log

| Date | Tenant / environment | Tests | Result | Evidence | Tester |
|---|---|---|---|---|---|
| 2026-12-15 | Local workstation (no tenant) | build.ps1 steps 1-12, DEP-A1…A5, SEC-A1…A8, CT-OFF-1…4 | **Passed** | `Tests/Results/Local-Validation-Report.md` | automated |
| 2026-12-15 | Organisational tenant, Default environment (non-persistent) | DEP-A6 backend managed import + verification + uninstall | **Passed** | `Tests/Results/Tenant-Import-Validation.md` | automated (pac) |
| 2026-12-15 | Local workstation (no tenant) | DEP-A7 setup/smoke-test flow validation and parity | **Passed** | `flow-validation.json`, `unit-tests.nunit.xml` | automated |
| 2026-12-15 | Organisational tenant, Default environment (non-persistent) | DEP-A6 run 2: 6-flow managed import + verification + uninstall | **Passed** | `Tests/Results/Tenant-Import-Validation.md` (run 2) | automated (pac) |
| 2026-12-18 | First target tenant (browser-only path) | DEP-B1 import of 1.0.0.0 | **Passed** ("imported with warnings": the expected `0x80040216` state-change-skipped lines) | import log | tenant admin |
| 2026-12-18 | First target tenant | DEP-B5 smoke test of 1.0.0.0 | **Failed:** the test crashed in its own checks after the entry had been processed. Cause: WDL `empty()` on integers (`RequestedById`; the setup flow's group IDs and Title length were affected the same way). Fixed in 1.0.0.1, with a stricter evaluator and a static check added to `validate_flows.py`. Re-test pending | smoke-test report | tenant admin |
| | Tenant A | DEP-01…15 or DEP-B1…B6, MT-* | Not executed | | |
| | Tenant B | DEP-01…15 or DEP-B1…B6, MT-* | Not executed | | |
