# Power Fx formula reference

The complete, authoritative formulas are in `PowerApps/Src/*.pa.yaml`. This page explains the
important ones. All formulas parse with Microsoft's Power Fx parser (`build.ps1` step 5) and all
names they reference are checked by `tools/validate_app.py` (step 4).

SharePoint columns are referenced by **display name** in formulas (Power Apps shows display
names): `'Project Name'` (Title), `'Project Description'` (Description), `'Requester Email'`,
`'Submission Date'`, `'Expected Go-Live Date'`, `'Ticket Number'`, `Status`,
`'Flow Processing Status'`. Data cards use **internal names** in `DataField`.

## App.Formulas (named formulas - change rules here)

| Name | Default | Meaning |
|---|---|---|
| `nfProjectNameMaxLength` | 120 | Max project-name length (SharePoint Title also capped at 120) |
| `nfDescriptionMinLength` / `nfDescriptionMaxLength` | 50 / 5000 | Description length rules |
| `nfMaxAttachments` / `nfMaxAttachmentSizeMB` | 10 / 10 | Attachments control limits (10 MB is the platform maximum) |
| `nfBlockPastGoLiveDates` | false | Set true only if a business rule forbids past go-live dates |
| `nfGoLiveFarFutureYears` | 5 | Soft warning beyond this horizon |
| `nfTicketPollSeconds` / `nfTicketPollMaxAttempts` | 10 / 36 | Confirmation screen waits up to 6 minutes |
| `nfDefaultBrand` | CDP defaults | Fallback branding when the config flow is unavailable |
| `nfStatusStyles` | 5 statuses | Badge fill/text colours and progress step per status |
| `nfColor*`, `nfRadius`, `nf*MaxWidth`, `nfFont` | design tokens | Visual system |

## App.OnStart (abridged)

```powerfx
Set(gblUser, {FullName: User().FullName, Email: Lower(User().Email), Image: User().Image, Initials: …});
Set(gblBrand, nfDefaultBrand);                                   // render branded immediately
IfError(
    With({cfg: CDPGetAppConfiguration.Run()},
        Set(gblBrand, {
            BrandName: Coalesce(Trim(cfg.brandname), nfDefaultBrand.BrandName),
            PrimaryHex: If(IsMatch(Trim(cfg.primarycolor), "#[0-9A-Fa-f]{6}"), Trim(cfg.primarycolor), nfDefaultBrand.PrimaryHex),
            LogoUrl: If(StartsWith(Trim(cfg.logourl), "https://"), Trim(cfg.logourl), "builtin"), … })),
    Trace("CDP Get App Configuration failed; default branding in use.", TraceSeverity.Warning, {Message: FirstError.Message})
);
Set(gblTheme, With({…hex → r,g,b…}, With({pl: <relative luminance>, …},
    { Primary: ColorValue(gblBrand.PrimaryHex), OnPrimary: If(pl > 0.179, nfColorText, Color.White), … })));
Set(gblAccessError, false);
IfError(CountRows(FirstN(CDP_Project_Intake, 1)), Set(gblAccessError, true));
```

## Validation (scrNewRequest)

```powerfx
// lblNewNameError.Text
With({v: Trim(txtNewProjectName.Text)},
    If(IsBlank(v), "Enter a project name.",
       Len(v) > nfProjectNameMaxLength, "Use " & nfProjectNameMaxLength & " characters or fewer.", ""))
// Visible: locShowErrors && !IsBlank(Self.Text)

// lblNewGoLiveError.Text - required, plus an OPTIONAL business rule
If(IsBlank(dteNewGoLive.SelectedDate), "Select the expected go-live date.",
   nfBlockPastGoLiveDates && dteNewGoLive.SelectedDate < Today(), "The go-live date can't be in the past.", "")
```
Errors appear after the first submit attempt (`locShowErrors`); the label text itself is the
validity state, so the submit button and summary reuse it.

## Submit (btnNewSubmit.OnSelect)

```powerfx
If(
    !locSubmitting,                                     // ignore repeated clicks
    UpdateContext({locShowErrors: true});
    If(
        Or(!IsBlank(lblNewNameError.Text), !IsBlank(lblNewDescError.Text), !IsBlank(lblNewGoLiveError.Text)),
        Notify("Please complete the highlighted fields before submitting.", NotificationType.Error, 6000);
        If(!IsBlank(lblNewNameError.Text), SetFocus(txtNewProjectName),
           !IsBlank(lblNewDescError.Text), SetFocus(txtNewDescription), SetFocus(dteNewGoLive)),
        UpdateContext({locSubmitting: true});
        SubmitForm(frmNewRequest)
    )
)
```

## New request form

`frmNewRequest`: `DataSource = CDP_Project_Intake`, `DefaultMode = FormMode.New`.

| Card (DataField) | Update | Required | Visible |
|---|---|---|---|
| `crdNewTitle` (`Title`) | `Trim(txtNewProjectName.Text)` | true | false |
| `crdNewDescription` (`Description`) | `Trim(txtNewDescription.Text)` | true | false |
| `crdNewGoLive` (`ExpectedGoLiveDate`) | `dteNewGoLive.SelectedDate` | true | false |
| `crdNewRequesterEmail` (`RequesterEmail`) | `gblUser.Email` | true | false |
| `crdNewSubmissionDate` (`SubmissionDate`) | `Now()` | true | false |
| `crdNewAttachments` (`{Attachments}`) | `attNewAttachments.Attachments` | false | true |

`attNewAttachments`: `Items = Parent.Default`, `IsInDataCard = true`,
`MaxAttachments = nfMaxAttachments`, `MaxAttachmentSize = nfMaxAttachmentSizeMB`.

```powerfx
// frmNewRequest.OnSuccess
Set(gblLastSubmission, {Id: Self.LastSubmit.ID, Title: Self.LastSubmit.'Project Name'});
UpdateContext({locSubmitting: false, locShowErrors: false});
Reset(txtNewProjectName); Reset(txtNewDescription); Reset(dteNewGoLive); ResetForm(Self);
Navigate(scrConfirmation, ScreenTransition.Fade)

// frmNewRequest.OnFailure - keep input, trace detail, friendly message
UpdateContext({locSubmitting: false});
Trace("CDP intake submission failed", TraceSeverity.Error, {Error: Self.Error, ErrorKind: Self.ErrorKind});
Notify("We couldn't submit your request. Your entries are still here - please try again. …", NotificationType.Error, 10000)
```

## Waiting for the ticket (tmrConfTicketPoll.OnTimerEnd)

```powerfx
Refresh(CDP_Project_Intake);
With({r: LookUp(CDP_Project_Intake, ID = gblLastSubmission.Id)},
    UpdateContext({locPolls: locPolls + 1});
    If(!IsBlank(r.'Ticket Number'),                UpdateContext({locTicket: r.'Ticket Number', locPolling: false}),
       r.'Flow Processing Status'.Value = "Failed", UpdateContext({locProcessingFailed: true, locPolling: false}),
       locPolls >= nfTicketPollMaxAttempts,         UpdateContext({locTimedOut: true, locPolling: false})))
```
The app displays only what the backend wrote; it never computes a ticket.

## My requests (galMyRequests.Items) and delegation

```powerfx
If(drpMyStatus.Selected.Value = "All statuses",
   SortByColumns(Filter(CDP_Project_Intake,
        'Requester Email' = gblUser.Email,
        StartsWith('Project Name', Trim(txtMySearch.Text)) || StartsWith('Ticket Number', Trim(txtMySearch.Text)),
        'Submission Date' >= Coalesce(dteMyFrom.SelectedDate, Date(1900, 1, 1)),
        'Submission Date' <  DateAdd(Coalesce(dteMyTo.SelectedDate, Date(2999, 12, 30)), 1, TimeUnit.Days)),
     "ID", If(locSortNewest, SortOrder.Descending, SortOrder.Ascending)),
   SortByColumns(Filter(CDP_Project_Intake, …same conditions…, Status.Value = drpMyStatus.Selected.Value), "ID", …))
```

| Construct | Delegable to SharePoint |
|---|---|
| `'Requester Email' = …` (text equality, indexed column) | Yes |
| `StartsWith(text column, …)` and `||` between them | Yes |
| `'Submission Date' >= / <` date comparisons | Yes |
| `Status.Value = …` (choice) | Yes |
| `SortByColumns(…, "ID", …)` | Yes (ID is always indexed) |

The status filter is applied by choosing between two fully delegable queries rather than by an
`(x = "All") || …` expression, which keeps the whole query delegable. Search is "starts with"
(SharePoint does not delegate "contains").

## Status badge

```powerfx
Fill:  Coalesce(LookUp(nfStatusStyles, Status = ThisItem.Status.Value).Fill,  nfColorSurfaceSubtle)
Color: Coalesce(LookUp(nfStatusStyles, Status = ThisItem.Status.Value).Color, nfColorTextSecondary)
```

## Error handling (App.OnError)

```powerfx
Trace("CDP Project Intake error", TraceSeverity.Error,
      {Message: FirstError.Message, Kind: FirstError.Kind, Source: FirstError.Source, Observed: FirstError.Observed});
Notify(Switch(FirstError.Kind,
    ErrorKind.Network,          "We can't reach the service right now. Check your connection and try again.",
    ErrorKind.ReadPermission,   "You don't have access to this information. Contact … if you think this is wrong.",
    ErrorKind.CreatePermission, "You don't have permission to submit requests. Contact ….",
    "Something went wrong. Please try again. If it continues, contact …."), NotificationType.Error)
```
