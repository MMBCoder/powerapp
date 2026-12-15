# Screen design

Visual language: page `#F8FAFC`, white cards with `#E4E7EC` borders, 8-12 px radius, light
shadow, Segoe UI, dark header band in the **secondary** colour (`#101828` default), actions in the
**primary** colour (`#155EEF` default). All colours come from `nfColor*` tokens or `gblTheme`.

Common header (every screen): back chevron (not on Home) · logo (40 px, rounded) · app title
(`CDP Header Title`) · on Home, the subtitle and the user's name with an initials avatar.

## 1. Home - `scrHome`

```
┌────────────────────────────────────────────────────────────────────────┐
│ [CDP] CDP Project Intake                              Asha Rao  (AR)   │
│       Submit your project request to the CDP team.                    │
├────────────────────────────────────────────────────────────────────────┤
│  ┌──────────────────────────────────────────────────────────────────┐  │
│  │ Welcome to CDP Project Intake                                    │  │
│  │ Use this application to submit new project requests …            │  │
│  │ [ + New Project Request ]  [ My Submitted Requests ]             │  │
│  └──────────────────────────────────────────────────────────────────┘  │
│  ┌──────────── SIGNED IN AS ─────────┐ ┌──────── HOW IT WORKS ───────┐  │
│  │ (photo) Asha Rao                  │ │ (1) Describe your project   │  │
│  │         asha.rao@contoso.com      │ │ (2) Get your ticket         │  │
│  │ Your identity is attached …       │ │ (3) CDP review   (4) Track  │  │
│  └───────────────────────────────────┘ └─────────────────────────────┘  │
│                     Need help? Contact cdp-support@…                   │
└────────────────────────────────────────────────────────────────────────┘
```
* Welcome text is the specification's message, with the tenant's brand name.
* Profile shows `User().Image` over an initials circle (falls back to initials when no photo).
* **Access banner** (red) replaces nothing but appears on top when the list cannot be read; the
  two buttons are then disabled.
* Small screens: buttons stack full width; profile and steps cards stack.

## 2. New Project Request - `scrNewRequest`

```
New project request
Fields marked * are required. …
Project name *                                   ┌────────────────────────────┐
[ e.g. Customer 360 data product            ]    │ Validation appears inline  │
Enter a project name.                    0/120   │ after the first submit try │
Project description *                            └────────────────────────────┘
Describe the objective, the business problem, …
[ Objective:                                  ]
[ Business problem: …                         ]
Describe the project.                   0/5000
Expected go-live date *
[ Select a date        📅 ]
This date is in the past. Please confirm it's correct.   (warning, non-blocking)
Supporting documents (optional)
Up to 10 files, 10 MB each. You can remove a file before you submit.
[ ┄┄┄┄┄┄┄┄┄┄ Attach files / drop here ┄┄┄┄┄┄┄┄┄ ]  file list with remove (x)
(👤) Requested by Asha Rao · asha.rao@contoso.com
     Taken from your Microsoft 365 sign-in; it can't be changed here.
⚠ Please complete the highlighted fields before submitting.      (when invalid)
                                   [ Cancel ]  [ Submit Project Request ]
```

| Field | Rules |
|---|---|
| Project name | Required after trimming; `MaxLength` 120 (also enforced by SharePoint) |
| Description | Required; 50-5,000 characters after trimming; multi-line with the five prompts as hint text |
| Go-live date | Required. Past dates and dates > 5 years out show a **warning only** - no business rule rejects them (`nfBlockPastGoLiveDates = false`; set true if such a rule is approved). Locale-aware short date format. |
| Attachments | Native SharePoint Attachments control inside `frmNewRequest`; up to 10 files, 10 MB each; filenames listed; removable before submit; upload errors shown on the file and in the card error label |

Submitting: button disabled + overlay ("Submitting your request…", spinner), inputs disabled,
then the confirmation screen. On failure: inputs kept, friendly error notification.

## 3. Submission Confirmation - `scrConfirmation`

```
                  ( ✓ )
   Your request has been submitted
        Customer 360 data product
 ┌───────────────────────────────────────────┐
 │ (spinner)  YOUR TICKET NUMBER             │
 │            Generating...                  │   → CDP-261213115430-000125  [Copy]
 └───────────────────────────────────────────┘
 Your request is saved. We're generating your unique ticket number - this usually takes a minute or two.
 Reference ID 125 (quote this to support only if you have no ticket number)
 [ View My Requests ]  [ Submit another ]  [ Back to Home ]
```
States: **generating** (spinner) → **ready** (ticket, copy button, "also emailed") or
**taking longer** (after ~6 min: "you'll receive it by email") or **problem** (backend marked
the item Failed: amber icon, "saved, will be retried, you'll receive it by email").

## 4. My Submitted Requests - `scrMyRequests`

```
My submitted requests                                           [ + New request ]
┌ Project name or ticket starts with ┐ ┌ Status ──────┐ ┌ From ─┐ ┌ To ───┐ [Newest first] Clear
3 requests
┌───────────────────────────────────────────────────────────────────────────┐
│ Customer 360 data product                              [ Under Review ] > │
│ CDP-261213115430-000125                                                   │
│ Submitted 13/12/2026 · Go-live 01/04/2027                                 │
└───────────────────────────────────────────────────────────────────────────┘
```
* Default: the user's own requests, newest first (sort toggle: newest/oldest).
* Filters: name/ticket prefix, status, submission date range; **Clear** resets them.
* Status badge colours: Submitted blue, Under Review amber, In Progress purple, Completed green,
  Rejected red (`nfStatusStyles`).
* Empty states: "You haven't submitted any requests yet" + *Submit a request*, or "No requests
  match your filters" + *Clear filters*.

## 5. Request Details - `scrRequestDetails`

```
Customer 360 data product
CDP-261213115430-000125  [Copy]                                  [ In Progress ]
━━━━━━━━━━━━━━  ━━━━━━━━━━━━━━  ━━━━━━━━━━━━━━  ──────────────
Submitted       Under review    In progress     Completed
┌─────────────────────────────────────────────────────────────────────────┐
│ Submitted 13 December 2026 11:54   Expected go-live 1 April 2027        │
│ Requested by Asha Rao   Requester email asha.rao@…   Reference ID 125    │
└─────────────────────────────────────────────────────────────────────────┘
PROJECT DESCRIPTION   …full text…
SUPPORTING DOCUMENTS (2)   📄 BRD v2.docx   📄 data.xlsx   (open in browser)
Submitted requests can't be edited here. To change something, contact … and quote CDP-….
```
* Re-reads the record on every visit. The last progress step shows **Rejected** in red when the
  request was rejected.
* If the record cannot be read: "This request could not be found, or you don't have access to it."
