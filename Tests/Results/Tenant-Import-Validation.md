# Tenant import validation - backend solution

| Field | Value |
|---|---|
| Date | 2026-12-15 |
| Environment | An organisational Microsoft 365 tenant's **Default** Power Platform environment (Dataverse), used with the owner's approval for a non-persistent test |
| Tooling | Power Platform CLI 2.17.1 (`pac solution pack/import/delete`, `pac env fetch`) |
| Package | `Solution/src` packed by SolutionPackager as **managed**, disposable (`…_VALIDATION_ONLY.zip`, not retained, not a release) |
| Scope | Backend only: 4 cloud flows, 12 environment variables, 2 connection references. No SharePoint list, no connections, no flow activation, no data, no emails. |

## Procedure and results

| # | Step | Result |
|---|---|---|
| 1 | Pre-check (read-only FetchXML, with positive controls): publisher `cdpdelivery` / prefix `cdp`, any `cdp_*` environment variable or connection reference, any of the four workflow IDs | **None present** - no possibility of overwriting other components |
| 2 | `pac solution import` (async) | **Succeeded** in 1 min 56 s. Flows arrived off, as designed |
| 3 | Solution record | `CDPProjectIntake` 1.0.0.0, **managed** |
| 4 | Publisher | `cdpdelivery`, prefix `cdp`, option value prefix 18265 |
| 5 | Cloud flows | 4 × *Modern Flow*, state *Draft* (off), managed: CDP - Process Project Request, CDP - Process Request Core, CDP - Retry Failed Processing, CDP Get App Configuration |
| 6 | Environment variables | 12 definitions; types 10 × String, 2 × Data Source; defaults stored (India Standard Time, CDP, CDP Project Intake, #155EEF, #101828, builtin, true) |
| 7 | Connection references | `cdp_CDPIntakeSharePoint` → shared_sharepointonline, `cdp_CDPIntakeOutlook` → shared_office365; unbound |
| 8 | Stored flow definitions read back from Dataverse (`workflow.clientdata`) and compared with `Solution/src/Workflows/*.json` | **Identical for all four flows**; connection-reference mappings intact |
| 9 | `pac solution delete` | **Succeeded** (2 min 39 s) |
| 10 | Post-check | Solution list back to its original entries; no workflows, environment variables, connection references or publisher left behind |

## What this proves - and what it does not

**Proves:** the generated solution source is accepted by Dataverse as a managed solution; every
component type, schema name, data-source environment variable (keys and parent) and connection
reference is created as designed; the four flow definitions are stored unaltered; the package
installs and uninstalls cleanly.

**Does not prove:** flow activation (requires bound connections), runtime behaviour (trigger,
ticket generation, emails, lockdown), the canvas app, or multi-tenant deployment. Those remain
in [Deployment-Test-Plan.md](../Deployment-Test-Plan.md), [Concurrency-Test-Plan.md](../Concurrency-Test-Plan.md)
and [Security-Test-Plan.md](../Security-Test-Plan.md).

---

# Run 2 - six flows (setup and smoke-test flows added)

| Field | Value |
|---|---|
| Date | 2026-12-15 (same day, separate approval by the environment's owner) |
| Environment | The same organisational **Default** environment, non-persistent test |
| Tooling | Power Platform CLI 2.17.1 (`pac solution pack/import/delete`, `pac env fetch`) |
| Package | `Solution/src` (6 flows) packed by SolutionPackager as **managed**, disposable (`CDPProjectIntake_6flows_managed_VALIDATION_ONLY.zip`, 73,602 bytes, not retained, not a release) |
| Scope | Backend only: 6 cloud flows, 12 environment variables, 2 connection references. No connections, no SharePoint, no flow activation, no data, no emails |

| # | Step | Result |
|---|---|---|
| 1 | Pre-check, read-only FetchXML: publisher `cdpdelivery` or prefix `cdp`, solution `CDPProjectIntake`, `cdp_*` environment variables and connection references, the six workflow IDs. Positive controls: publisher *MicrosoftCorporation*, solution *Default*, the environment's 5 existing (Microsoft) environment variables | **None present**; controls returned rows |
| 2 | `pac solution import --async` | **Succeeded** in 2 min 0 s. Flows arrived off |
| 3 | Solution record | `CDPProjectIntake` 1.0.0.0, **managed** |
| 4 | Publisher | `cdpdelivery`, prefix `cdp`, option value prefix 18265 |
| 5 | Cloud flows | **6** × *Modern Flow*, *Draft* (off), managed: CDP - Process Project Request, CDP - Process Request Core, CDP - Retry Failed Processing, CDP Get App Configuration, **CDP - Setup SharePoint List**, **CDP - Run Smoke Test** |
| 6 | Environment variables | 12 definitions; 10 × String, 2 × Data Source; defaults stored (India Standard Time, CDP, CDP Project Intake, #155EEF, #101828, builtin, true) |
| 7 | Connection references | `cdp_CDPIntakeSharePoint` → shared_sharepointonline, `cdp_CDPIntakeOutlook` → shared_office365; unbound |
| 8 | Stored flow definitions (`workflow.clientdata`, read back with `pac env fetch`) compared as JSON with `Solution/src/Workflows/*.json` | **Identical for all six flows**, with one normalisation: Dataverse omits the null-valued `properties.templateName` that the source carries (seen for every flow; absent and null are equivalent). The comparison removed only that property, and only after asserting that its value was null. Every other property, action and expression matched exactly |
| 9 | `pac solution delete` | **Succeeded** (54 s) |
| 10 | Post-check (same queries as step 1) | No publisher, solution, environment variables, connection references or workflows left behind. The workflow and connection-reference queries had returned 6 and 2 rows while installed, which proves they work |

**Adds to run 1:** the two deployment flows (manual triggers with yes/no and text inputs,
array-variable logging, verbose SharePoint request bodies, the report email) are accepted by
Dataverse and stored unaltered, and the 6-flow package installs and uninstalls cleanly.

**Still not proven:** running the flows. The setup flow has not yet run against a live
SharePoint site, and the smoke test, the app and the multi-tenant tests have not been run.
A tenant with bound connections is needed for those
([Deployment-Test-Plan.md](../Deployment-Test-Plan.md) DEP-B1…B6).
