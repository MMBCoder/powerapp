# Canvas app architecture - CDP Project Intake

## Overview

| Item | Value |
|---|---|
| App type | Power Apps canvas app, tablet format, responsive (Scale to fit off) |
| Source | `PowerApps/Src/*.pa.yaml` (Power Apps YAML v3.0), validated by `build.ps1` |
| Screens | 5: Home, New Request, Submission Confirmation, My Requests, Request Details |
| Size | 193 controls, 1,916 formulas, 31 named formulas |
| Data | SharePoint list `CDP_Project_Intake` (via environment variables) |
| Logic | Power Automate flow `CDP Get App Configuration` (branding) |
| Connectors | SharePoint, plus the flow (standard licensing - no premium connectors) |
| Identity | Microsoft Entra ID via `User()`; no custom authentication |

## Screen flow

```
scrHome ──New Project Request──► scrNewRequest ──Submit (SubmitForm)──► scrConfirmation
   │                                  ▲                                     │   │
   │                                  └────────── Submit another ───────────┘   │
   └──My Submitted Requests──► scrMyRequests ◄──────── View My Requests ────────┘
                                   │   ▲
                         select ───┘   └─── back
                                   ▼
                            scrRequestDetails
```

## Layers

| Layer | Where | Notes |
|---|---|---|
| Design tokens & rules | `App.Formulas` (named formulas `nf*`) | Colours, radius, widths, validation limits, polling, status styles. One place to change a rule. |
| Runtime branding | `App.OnStart` → `gblBrand`, `gblTheme` | Defaults first, then environment variables via the flow; derived colours, accessible text colours, SVG logo and spinner |
| Identity | `gblUser` | Display only; the backend uses SharePoint's *Created By* |
| Screen state | context variables (`loc*`) | e.g. `locSubmitting`, `locShowErrors`, `locTicket`, `locSortNewest` |
| Navigation state | `gblLastSubmission`, `gblSelectedRequestId`, `gblSelectedRequest` | Typed initial values set in OnStart |
| Data | SharePoint list | Form submit (create + attachments), delegable queries, ID lookups |

## Branding pipeline (multi-tenant)

```
Environment variables (per environment)          App
 CDP Brand Name / Header Title / Primary Color ─► CDP Get App Configuration (Power Apps V2 trigger)
 Secondary Color / Support Email / Logo URL         └► App.OnStart: validate (hex colours, https logo)
                                                         └► gblBrand ─► gblTheme
                                                               Primary, PrimaryHover/Pressed/Soft,
                                                               OnPrimary (black/white by WCAG luminance),
                                                               Secondary, OnSecondary, LogoImage, SpinnerImage
```

Any failure keeps `nfDefaultBrand` (the app never blocks on branding). Text colour on a brand
colour is chosen from the colour's relative luminance, so a tenant can pick any colour without
breaking contrast. Logo: `builtin` renders an SVG monogram of the brand name in the primary
colour; an https URL uses the tenant's own image.

## Submission design

* Visible inputs (`txtNewProjectName`, `txtNewDescription`, `dteNewGoLive`) are standalone
  controls laid out in responsive containers.
* `frmNewRequest` (Edit form, `FormMode.New`) carries the data to SharePoint: hidden typed data
  cards whose `Update` read the inputs (title and description trimmed), plus `RequesterEmail`
  (`User().Email`) and `SubmissionDate` (`Now()`, normalised to server time by the backend), and
  the visible **native Attachments card** - the supported way to upload list attachments.
* `SubmitForm` creates the item and uploads attachments as one operation; `OnSuccess` captures
  `LastSubmit.ID`, resets the inputs and navigates; `OnFailure` keeps the user's input, traces the
  technical error and shows a friendly message.
* Double submission is prevented twice: the button is disabled while `locSubmitting`, and
  `OnSelect` ignores clicks while it is true. An overlay with a spinner blocks the screen.
* **The app never creates a ticket.** The confirmation screen polls the new item by ID
  (`nfTicketPollSeconds`, up to `nfTicketPollMaxAttempts`) and shows the backend's ticket, a
  "taking longer" message, or a processing-problem message.

## Security model in the app

* Data access is enforced by SharePoint (item-level security + per-item lockdown). The My
  Requests filter is a convenience: a requester's queries return only their own items anyway.
* Requester identity fields are not editable; they come from `User()` and are re-derived from
  *Created By* by the backend.
* `App.OnError` shows friendly messages by error kind and sends technical detail to
  `Trace()` (Monitor / Application Insights) - no stack traces to requesters.
* Access check at start-up: if the list cannot be read, the home screen explains how to get
  access and disables the request buttons.

## Responsive design

* `SizeBreakpoints = [600, 900, 1200]`; layouts switch on `App.ActiveScreen.Size`
  (Small = phone, Medium = small tablet, Large/ExtraLarge = desktop).
* Every screen is a vertical auto-layout container: fixed header (64 px) + scrolling body; content
  is centred with a maximum width (`nfContentMaxWidth` 1040, `nfFormMaxWidth` 880).
* On small screens action rows stack vertically, cards become full width, filters wrap, and
  secondary header elements hide.
* Works in browsers, the Power Apps mobile app and Teams (add via *Add to Teams* on the app).

## Accessibility

* Every icon, image and input has an `AccessibleLabel`; headings use `Role = Heading*`.
* Error and status messages use `Live = Assertive / Polite` so screen readers announce them.
* Validation errors are shown inline, summarised above the actions, and focus moves to the first
  invalid field.
* Visible focus borders on all interactive controls; colours meet WCAG AA (status badge pairs
  and default brand colours were chosen for ≥ 4.5:1).
* Decorative badge buttons have `TabIndex = -1`.

## Naming conventions

| Kind | Prefix | Example |
|---|---|---|
| Screen | `scr` | `scrNewRequest` |
| Container | `con` | `conNewActions` |
| Label / Button / Icon / Image | `lbl` / `btn` / `ico` / `img` | `lblNewNameError` |
| Text input / Date picker / Dropdown | `txt` / `dte` / `drp` | `dteNewGoLive` |
| Gallery / Form / Card / Attachments / Timer / Rectangle | `gal` / `frm` / `crd` / `att` / `tmr` / `rct` | `crdNewAttachments` |
| Named formula / global / context variable | `nf` / `gbl` / `loc` | `nfStatusStyles`, `gblTheme`, `locTicket` |

Control names include the screen (`Home`, `New`, `Conf`, `My`, `Det`) because Power Apps
requires names to be unique across the whole app. `tools/validate_app.py` enforces all of this.

## Known constraints

* SharePoint attachments through the Attachments control: maximum **10 MB per file**
  (`nfMaxAttachmentSizeMB`, platform limit) and `nfMaxAttachments` files (default 10). Blocked
  file types follow the tenant's SharePoint settings.
* The ticket appears after the flow runs (polling trigger: typically 1-5 minutes).
* Offline use is not supported.
