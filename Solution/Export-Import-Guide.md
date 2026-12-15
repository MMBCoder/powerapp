# Export / import guide

Tooling: Power Platform CLI (`pac`). Authenticate per environment:
`pac auth create --environment https://<org>.crm.dynamics.com/` (interactive or service principal).

## A. Build the backend package from source (any machine)

```powershell
pwsh ./build.ps1                       # validates everything and packs:
# build/CDPProjectIntake_backend_unmanaged.zip   (flows + environment variables + connection references)
```
This ZIP is the **starting point for the development environment only**. It contains no app and
is not a release.

## B. Development environment (first time)

```powershell
pac solution import --path ./build/CDPProjectIntake_backend_unmanaged.zip --environment <dev-url>
pwsh ./Solution/tools/New-CDPDeploymentSettings.ps1 -ConfigPath ./Configuration/Development.json
```
Then in make.powerapps.com → Solutions → CDP Project Intake:
1. Environment variables: enter the values (or re-import with `--settings-file build/deploymentSettings.Development.json`).
2. Connection references: bind both.
3. Turn on *CDP - Process Request Core*, then the other three flows.
4. Build the canvas app: [PowerApps/Build-In-Studio.md](../PowerApps/Build-In-Studio.md).

## C. Export a release (from development)

```powershell
pac solution online-version --solution-name CDPProjectIntake --solution-version 1.0.0.1 --environment <dev-url>
pac solution export --name CDPProjectIntake --path ./build/CDPProjectIntake_1_0_0_1.zip         --managed false --environment <dev-url>
pac solution export --name CDPProjectIntake --path ./build/CDPProjectIntake_1_0_0_1_managed.zip --managed true  --environment <dev-url>
pac solution unpack --zipfile ./build/CDPProjectIntake_1_0_0_1.zip --folder ./Solution/src --packagetype Unmanaged --allowDelete
pac solution check  --path ./build/CDPProjectIntake_1_0_0_1_managed.zip --outputDirectory ./Tests/Results/checker
```
Commit the unpacked source. Move the ZIPs to `Releases/` only after the deployment tests pass.

## D. Import into a target tenant (test or production)

Prerequisites in the target tenant: Dataverse environment, service account + connections,
`Configuration/<env>.json` filled in, and the SharePoint list provisioned. You can provision the
list with the scripts before the import, or with the in-solution flow *CDP - Setup SharePoint List*
right after it (Deployment guide step 3, Option A).

```powershell
pwsh ./Solution/tools/New-CDPDeploymentSettings.ps1 -ConfigPath ./Configuration/Test.json
pac solution import --path ./Releases/CDPProjectIntake_1_0_0_1_managed.zip `
    --settings-file ./build/deploymentSettings.Test.json --environment <test-url> --publish-changes
```
Without connection IDs in the settings file, bind the references in the portal after import.
Then follow steps 6-13 of the [Deployment guide](../Documentation/Deployment-Guide.md): validate the
app's data source, turn flows on, publish/share the app, then run *CDP - Run Smoke Test* and the
manual smoke tests.

## E. Upgrade

Import the higher-version managed ZIP the same way (pac performs an upgrade). Environment
variable values and connections are kept. Turn flows off/on if any variable value changed.

## F. Remove

Delete the managed solution (removes app, flows, variables, references). The SharePoint list and
its data are **not** affected - delete or archive them separately if required.
