# Building the canvas app in Power Apps Studio (one-time)

A canvas app binary (`.msapp`) can only be produced by Power Apps Studio. This repository contains
the app as validated **source** (`PowerApps/Src/*.pa.yaml`, Microsoft's Power Apps YAML v3.0
format) plus generated **paste files** (`PowerApps/Paste/`). This guide turns them into the real
app inside the solution. Do it once: in the development environment, from which every other
environment receives the app through the exported solution. If you are deploying to a single
tenant, you can instead do it directly in that tenant's environment.

> Status: the source passes Microsoft's pa.yaml schema, a property check against Microsoft's
> control templates and Microsoft's Power Fx parser (`build.ps1`, steps 4-5). The first real
> pastes into Studio (2026-12-18, scrHome and scrNewRequest) rejected three properties that
> Microsoft's templates list but Studio's YAML paste refuses:
>
> * the galleries' `Layout` (in YAML a gallery's direction comes from its Variant);
> * the label `IsErrorMessage`;
> * the date picker `SelectedDateFill`.
>
> They also rejected the form value `Layout: vertical` (Studio wants `Vertical`) and the old
> data-card variant names such as `textualEditCard`. Current Studio uses:
>
> * `ClassicTextualEdit` and `ClassicDateEdit` for the cards, and `Variant: Classic` for the
>   form. These are taken from a real Studio export.
> * `ClassicAttachmentsEdit` for the attachments card. This one is inferred from the same naming
>   rule and is still unconfirmed.
>
> All of these are fixed, and `tools/validate_app.py` now enforces them. A complete paste of all
> five screens has not been confirmed yet. If Studio rejects `ClassicAttachmentsEdit`, rebuild
> only the attachments part as described in "Fallback for the New Request form" below.

## Prerequisites

1. Backend solution imported **as unmanaged** (`build/CDPProjectIntake_backend_unmanaged.zip` - see
   [Export-Import-Guide](../Solution/Export-Import-Guide.md)), environment variables set, both
   connection references bound.
2. SharePoint list provisioned: run the in-solution flow **CDP - Setup SharePoint List**, or use
   `Provision-CDPProjectIntake.ps1`.
3. The four production flows turned on (core flow first) and **CDP - Run Smoke Test** passed.
4. You are a maker in the environment and have *CDP Intake Reviewers* or owner access to the list.

For a single target tenant, build the app directly in that tenant's environment
([New-Tenant-Quick-Start.md](../Documentation/New-Tenant-Quick-Start.md) step 6). The data
source then points at that tenant's list from the start. For several tenants, build it once in a
development environment and move it with exported solutions (section 6).

## 1. Create the app inside the solution

1. make.powerapps.com → development environment → **Solutions** → **CDP Project Intake**.
2. **New → App → Canvas app**. Name `CDP Project Intake`, format **Tablet** → Create.
3. **Settings → Display**: *Scale to fit* **Off**, *Lock aspect ratio* **Off**, *Lock orientation*
   Off. (Responsive layout depends on this.)
4. **Settings → General**: *Data row limit* **2000**.
5. Save once (Ctrl+S) so the app exists in the solution.

## 2. Add the data source and the flow

1. **Data → Add data → SharePoint**. Choose the connection that belongs to the
   *CDP Intake - SharePoint* connection reference.
2. Open the **Advanced** tab and pick the environment variables **CDP SharePoint Site URL** and
   **CDP SharePoint List Name**, then select the list. This binds the app to the environment
   variables - the key to multi-tenant portability.
3. Confirm the data source is named exactly **`CDP_Project_Intake`** (rename it if Studio added a
   suffix).
4. **Power Automate pane → Add flow → CDP Get App Configuration**. It appears as
   `CDPGetAppConfiguration`. If Studio names it differently, change the single reference in
   `App.OnStart`.

## 3. App object

Select **App** in the Tree view and paste, property by property, from `PowerApps/Paste/`:

| Property | File |
|---|---|
| Formulas | `App.Formulas.txt` |
| OnStart | `App.OnStart.txt` |
| OnError | `App.OnError.txt` |
| StartScreen, MinScreenHeight, MinScreenWidth, SizeBreakpoints, BackEnabled | `App.Properties.txt` |

Then **… on App → Run OnStart**.

## 4. Screens

For each screen, **in this order** (`01` … `05`):

1. **New screen → Blank**. Rename it exactly as the file says (`scrHome`, `scrNewRequest`,
   `scrConfirmation`, `scrMyRequests`, `scrRequestDetails`).
2. Set the screen properties from `NN-<screen>.screen-properties.txt`.
3. Open `NN-<screen>.controls.pa.yaml` in a text editor, select all, copy.
4. In Studio select the screen in the Tree view and **paste** (Ctrl+V, or right-click → Paste).
   Studio recognises Power Apps YAML on the clipboard and creates the controls with their names
   and formulas.
5. Read Studio's messages by their type:
   * **`warning PA2105 … GroupContainer@1.4.0 … older than the current version`**: harmless. Studio
     uses its current version and pastes anyway. To avoid these warnings, paste
     `NN-<screen>.controls.unversioned.pa.yaml` instead (identical, without `@x.y.z`).
   * **`error …`**: the paste is refused. Note the line number and the message, and report it,
     because the source needs a fix.

Delete the default `Screen1` and make sure `scrHome` is first in the Tree view.

### Fallback for the New Request form
If the Form control or its data cards do not paste:
1. Insert **Edit form** named `frmNewRequest` into `conNewAttachField` (after `lblNewAttachHelp`),
   DataSource `CDP_Project_Intake`, DefaultMode `FormMode.New`.
2. Fields: **Attachments, Project Name, Project Description, Expected Go-Live Date, Requester
   Email, Submission Date**. Rename the cards `crdNewAttachments`, `crdNewTitle`,
   `crdNewDescription`, `crdNewGoLive`, `crdNewRequesterEmail`, `crdNewSubmissionDate` and the
   attachments control `attNewAttachments`.
3. Unlock the cards and apply the property formulas listed for each card in
   [PowerFx-Formulas.md](PowerFx-Formulas.md#new-request-form) (Update, Required, Visible, …).

## 5. Check and publish

1. **App checker** (stethoscope icon): expect no formula errors. Delegation warnings are not
   expected; the gallery query is fully delegable for SharePoint.
2. Play-test: submit a request with two attachments; confirm the confirmation screen shows the
   ticket within a few minutes and both emails arrive; open *My Requests* and the details screen.
3. **Save → Publish**.

## 6. Export and capture the release

```powershell
pac solution export --name CDPProjectIntake --path ./build/CDPProjectIntake_1_0_0_0.zip --managed false
pac solution export --name CDPProjectIntake --path ./build/CDPProjectIntake_1_0_0_0_managed.zip --managed true
pac solution unpack --zipfile ./build/CDPProjectIntake_1_0_0_0.zip --folder ./Solution/src --packagetype Unmanaged --allowDelete
```

The unpack brings `CanvasApps/` (the app and its data-source bindings) into source control.
`python tools/build_solution.py` regenerates only flows, environment variables and connection
references; after the first export keep the `CanvasApps` folder it does not manage.

To compare the app with its source: `pac canvas unpack --msapp <CanvasApps>/…msapp --sources ./build/app --layout SourceCode`
and diff `./build/app/Src` with `PowerApps/Src`.

Copy the two ZIPs to `Releases/` only after the deployment tests pass, and update
`Releases/Release-Manifest.md`.
