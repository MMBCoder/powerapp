# Deploy: the solution package to import

This folder holds the one file another system needs that it can't easily produce itself. Building
it requires the Power Platform CLI toolchain, so it's committed here.

| | |
|---|---|
| File | `CDPProjectIntake_backend_unmanaged.zip` |
| What it is | The CDP Project Intake **backend** solution, packed by Microsoft SolutionPackager (`pac solution pack`), **unmanaged**: 6 cloud flows, 12 environment variables, 2 connection references. It contains **no canvas app**: you build the app from [`PowerApps/Paste`](../PowerApps/Paste) (guide step 6). |
| Built | 2026-12-18 by `build.ps1 -UpdateDeployFolder`, after build steps 1-12 passed |
| SHA-256 | `73628161020C3C14EBAD6F59364106EC82D697FD5593D8C2F6F1F51658F7F201` |
| Version | **1.0.0.1.** It fixes five `empty()` calls on numbers in the setup and smoke-test flows, which made 1.0.0.0's smoke test crash after a successful processing run. Import it over 1.0.0.0 the same way; the values you entered are kept. |
| Validation | Version 1.0.0.1 passed every local build step (flow checks, unit tests, SolutionPackager pack/unpack round trip). Version 1.0.0.0 was also imported into a real Dataverse environment as a managed package, with every stored flow definition matching the source ([Tenant-Import-Validation.md](../Tests/Results/Tenant-Import-Validation.md), run 2). It was then imported into a real tenant, where its smoke test found the bug fixed here. |
| Not a release | No `.msapp` and no managed release exist yet: see [Releases/Release-Manifest.md](../Releases/Release-Manifest.md). |

**How to use it:** [Documentation/New-Tenant-Quick-Start.md](../Documentation/New-Tenant-Quick-Start.md),
step 2 (make.powerapps.com → Solutions → Import solution).

**Why unmanaged:** in the new system you build the app *inside* this solution, which needs an
unmanaged solution. For a governed rollout to several environments, build the app once in a
development environment and move managed exports instead
([Deployment-Guide.md](../Documentation/Deployment-Guide.md)).

**Refreshing it after a source change:** `pwsh ./build.ps1 -UpdateDeployFolder` copies the freshly
validated zip here and updates the hash above. It does nothing if any build step fails.
