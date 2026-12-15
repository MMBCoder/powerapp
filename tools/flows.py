"""Cloud flow definitions for the CDP Project Intake solution.

Flows
    CDP - Process Project Request   SharePoint "When an item is created" -> runs the core flow.
    CDP - Process Request Core      Child flow (manual trigger, ItemId). ALL processing logic:
                                    ticket generation (idempotent, ETag-guarded), identity
                                    normalisation, notifications, item lockdown, diagnostics.
    CDP - Retry Failed Processing   Recurrence (30 min) -> re-runs the core flow for failed,
                                    stale-pending, notification-failed and lockdown-failed items.
    CDP Get App Configuration       Power Apps (V2) trigger -> returns branding env vars to the app.
    CDP - Setup SharePoint List     Manual. Builds the list, columns, views and permission model on
                                    the target site through the SharePoint connection (no PowerShell,
                                    no app registration). Defined in tools/flows_deploy.py.
    CDP - Run Smoke Test            Manual. Saves a test entry and verifies ticket, emails and item
                                    security end to end. Defined in tools/flows_deploy.py.

Why a child flow: the ticket logic must be identical for first processing and for every retry.
One implementation that both triggers call guarantees a retry can never produce a different
ticket than first processing would have.

Expression safety rules (enforced by tools/validate_flows.py, whose evaluator is deliberately
EAGER for if/and/or):
  * no expression relies on short-circuit evaluation (substring on padded input, convertTimeZone
    on a coalesced date, join/first on coalesced arrays);
  * no action outside an Until/Foreach references an action inside it - values that must leave a
    loop are copied into variables;
  * catch scopes read failures through result('<scope>') instead of a specific inner action,
    because that action may have been skipped.
"""
from __future__ import annotations

import json
from pathlib import Path

from flowkit import (
    ANY, AUTH_CHILD, AUTH_STANDARD, FAILED, LF, O365_CONNECTION, SP_API_ID, SP_CONNECTION, Seq,
    append_string, clientdata, compose, condition, definition, delay, digits_only, E, foreach, html_encode, I,
    increment_var, init_var, lit, nl2br, query, ra, respond_powerapp, scope, select, send_email, set_var,
    single_line, sp_http, sp_merge, terminate, truncate, until, wait_until, workflow_call,
)

ROOT = Path(__file__).resolve().parents[1]

WF_PROCESS = "4FCCC545-E46C-4E32-B011-46099D6F0DB1"
WF_CORE = "02D1E4CB-8A3D-4D93-8235-539F59FE6D10"
WF_RETRY = "1D2FF211-E12D-44AC-9EA5-337AD364E969"
WF_CONFIG = "A14710CC-FA80-42E3-A141-53D3F9C0FDA8"
WF_SETUP = "BDD86AF8-17B0-447C-8A35-7F056A0177A5"
WF_SMOKE = "798E97B7-B630-47B8-AC18-02EAAA9300C2"

CR_SHAREPOINT = "cdp_CDPIntakeSharePoint"
CR_OUTLOOK = "cdp_CDPIntakeOutlook"

MAX_ATTEMPTS = 5
UPLOAD_SETTLE_MINUTES = 2
RETRY_STALE_MINUTES = 20
RETRY_BATCH = 50
READER_ROLE_DEFINITION_ID = 1073741826
FLOW_ERROR_MAX = 10000

_schema = json.loads((ROOT / "SharePoint" / "List-Schema.json").read_text(encoding="utf-8"))
SUBMITTER_ROLE = _schema["permissions"]["itemLockdown"]["submitterRoleName"]
_env = json.loads((ROOT / "Solution" / "Environment-Variables.json").read_text(encoding="utf-8"))
ENV_VARS = {ev["schemaName"]: ev for ev in _env["environmentVariables"]}
TEMPLATES = ROOT / "PowerAutomate" / "Notification-Templates"

# ------------------------------------------------------------------------------- shared pieces


def param_name(schema: str) -> str:
    ev = ENV_VARS[schema]
    return f"{ev['displayName']} ({ev['schemaName']})"


def P(schema: str) -> str:
    return f"parameters({lit(param_name(schema))})"


def env_parameters(*schemas: str) -> dict:
    params: dict = {
        "$connections": {"defaultValue": {}, "type": "Object"},
        "$authentication": {"defaultValue": {}, "type": "SecureObject"},
    }
    for s in schemas:
        ev = ENV_VARS[s]
        params[param_name(s)] = {"defaultValue": ev.get("defaultValue") or "", "type": "String", "metadata": {"schemaName": s}}
    return params


def connection_references(*which: str) -> dict:
    refs = {}
    if "sp" in which:
        refs[SP_CONNECTION] = {"runtimeSource": "embedded", "connection": {"connectionReferenceLogicalName": CR_SHAREPOINT}, "api": {"name": SP_CONNECTION}}
    if "o365" in which:
        refs[O365_CONNECTION] = {"runtimeSource": "embedded", "connection": {"connectionReferenceLogicalName": CR_OUTLOOK}, "api": {"name": O365_CONNECTION}}
    return refs


def is_guid(ref: str) -> str:
    """True when ref looks like a list ID (what the import wizard's list picker stores)."""
    return f"and(equals(length({ref}), 36), equals(length(split({ref}, '-')), 5))"


def list_api(list_ref: str) -> str:
    """REST base path for the list; accepts a list GUID (import-wizard picker) or a list title."""
    by_id = f"concat('_api/web/lists(guid''', {list_ref}, ''')')"
    by_title = f"concat('_api/web/lists/GetByTitle(''', encodeUriComponent(replace({list_ref}, '''', '''''')), ''')')"
    return f"if({is_guid(list_ref)}, {by_id}, {by_title})"


def sp_error(action_name: str) -> str:
    """SharePoint's error text from a failed 'Send an HTTP request to SharePoint' action.

    The connector usually returns {"status", "message", "source", "errors"}; raw SharePoint errors
    are {"odata.error": {"message": {"value"}}}. Falls back to the HTTP status code.
    """
    b = f"body({lit(action_name)})"
    return (f"coalesce({b}?['odata.error']?['message']?['value'], {b}?['message'], {b}?['error']?['message'], "
            f"concat('HTTP ', string(outputs({lit(action_name)})?['statusCode'])))")


def render_template(file_name: str, mapping: dict[str, str]) -> str:
    """Replace {{Placeholder}} with WDL interpolations and strip the leading HTML comment."""
    raw = (TEMPLATES / file_name).read_text(encoding="utf-8")
    if raw.lstrip().startswith("<!--"):
        raw = raw[raw.index("-->") + 3:].lstrip()
    unused = [k for k in mapping if "{{" + k + "}}" not in raw]
    if unused:
        raise ValueError(f"{file_name}: mapping keys not used by the template {unused}")
    out = raw
    for key, expr in mapping.items():
        out = out.replace("{{" + key + "}}", I(expr))
    if "{{" in out:
        missing = sorted({seg.split("}}")[0] for seg in out.split("{{")[1:]})
        raise ValueError(f"{file_name}: unmapped placeholders {missing}")
    return out


def failure_message(filter_action: str) -> str:
    """Readable message from the first failed action found by a result() filter."""
    first = f"first(coalesce(body({lit(filter_action)}), createArray()))"
    return (
        f"concat(coalesce({first}?['name'], 'unknown step'), ': ', coalesce("
        f"{first}?['outputs']?['body']?['odata.error']?['message']?['value'], "
        f"{first}?['outputs']?['body']?['message'], "
        f"{first}?['outputs']?['body']?['error']?['message'], "
        f"{first}?['error']?['message'], 'see the flow run history'))"
    )


# ------------------------------------------------------------------------------- core flow

C = "outputs('Compose_Config')"
ITEM = "variables('varItem')"
GET_ITEM = "body('Http_Get_Item')"
ID = "variables('varItemId')"
SITE = E(f"{C}?['siteUrl']")
LIST_API = "outputs('Compose_List_Api')"


def cfg(key: str) -> str:
    return f"{C}?[{lit(key)}]"


def _item_uri(suffix: str = "") -> str:
    return I(LIST_API) + "/items(" + I(ID) + ")" + suffix


def _log_entry(stage: str, message_expr: str) -> str:
    """New FlowError content: '<utc> UTC | STAGE | message' + newline + previous log, capped."""
    candidate = f"concat(utcNow('yyyy-MM-dd HH:mm:ss'), ' UTC | ', {lit(stage)}, ' | ', {message_expr}, {LF}, variables('varFlowErrorLog'))"
    return truncate(candidate, FLOW_ERROR_MAX)


def _admin_alert(seq: Seq, name: str, stage: str, guidance_expr: str, error_expr: str, after: dict, when: str | None = None) -> None:
    """Email the admin mailbox when configured (and when the optional extra condition holds)."""
    body = render_template("Admin-Failure-Alert.html", {
        "HeaderTitle": html_encode(cfg("headerTitle")),
        "Stage": lit(stage),
        "Guidance": guidance_expr,
        "ItemId": f"string({ID})",
        "TicketNumber": "if(empty(variables('varTicket')), '(not issued)', variables('varTicket'))",
        "Attempts": f"string(add(coalesce({ITEM}?['ProcessingAttempts'], 0), 1))",
        "RunId": "workflow()?['run']?['name']",
        "OccurredAt": "utcNow('yyyy-MM-dd HH:mm:ss')",
        "ErrorMessage": html_encode(error_expr),
        "ItemUrl": f"if(empty(variables('varItemUrl')), {cfg('siteUrl')}, variables('varItemUrl'))",
    })
    yes = seq.sub(name)
    subject = "[" + I(cfg("brandName")) + " Intake] " + stage + " failed - item " + I(f"string({ID})")
    yes.add(f"Send_{name}", send_email(I(cfg("adminEmail")), subject, body, AUTH_CHILD, importance="High"))
    gate = f"contains({cfg('adminEmail')}, '@')"
    if when:
        gate = f"and({when}, {gate})"
    seq.add(name, condition(E(gate), yes), after=after)


def _one(parent: Seq, name: str, action: dict) -> Seq:
    sub = parent.sub(name)
    sub.add(name, action)
    return sub


def build_core_flow() -> dict:
    s = Seq("core")
    for name, vtype, value in (
        ("varItemId", "integer", E("int(triggerBody()?['number'])")),
        ("varMode", "string", I("coalesce(triggerBody()?['text'], 'Manual')")),
        ("varFatal", "string", ""),
        ("varPersisted", "boolean", False),
        ("varStop", "boolean", False),
        ("varAttempt", "integer", 0),
        ("varTicket", "string", ""),
        ("varDecision", "string", ""),
        ("varItem", "object", {}),
        ("varRequesterUpn", "string", ""),
        ("varItemUrl", "string", ""),
        ("varFlowErrorLog", "string", ""),
        ("varNotifyErrors", "string", ""),
        ("varTeamSent", "boolean", False),
        ("varRequesterSent", "boolean", False),
        ("varTeamSentAt", "string", ""),
        ("varRequesterSentAt", "string", ""),
    ):
        s.add(f"Initialize_{name}", init_var(name, vtype, value))

    s.add("Compose_Config", compose({
        "siteUrl": I(f"trim(coalesce({P('cdp_SharePointSiteUrl')}, ''))"),
        "listRef": I(f"trim(coalesce({P('cdp_SharePointListName')}, ''))"),
        "teamEmail": I(f"trim(coalesce({P('cdp_TeamEmail')}, ''))"),
        "timeZone": I(f"trim(coalesce({P('cdp_BusinessTimeZone')}, 'India Standard Time'))"),
        "brandName": I(f"trim(coalesce({P('cdp_BrandName')}, 'CDP'))"),
        "headerTitle": I(f"trim(coalesce({P('cdp_HeaderTitle')}, 'CDP Project Intake'))"),
        "primaryColor": I(f"trim(coalesce({P('cdp_PrimaryColor')}, '#155EEF'))"),
        "supportEmail": I(f"trim(coalesce({P('cdp_SupportEmail')}, ''))"),
        "adminEmail": I(f"trim(coalesce({P('cdp_AdminAlertEmail')}, ''))"),
        "lockdown": E(f"equals(toLower(trim(coalesce({P('cdp_ItemLockdownEnabled')}, 'true'))), 'true')"),
        "maxAttempts": MAX_ATTEMPTS,
    }))
    s.add("Compose_List_Api", compose(I(list_api(cfg("listRef")))))

    # ---- 1. configuration validation --------------------------------------------------------
    v = s.sub("validate")
    bad = v.sub("bad")
    bad.add("Set_varFatal_Config", set_var("varFatal", I(
        "concat('CONFIGURATION ERROR: ', "
        f"if(startsWith(toLower({cfg('siteUrl')}), 'https://'), '', 'CDP SharePoint Site URL is missing or not https. '), "
        f"if(empty({cfg('listRef')}), 'CDP SharePoint List Name is missing. ', ''), "
        f"if(contains({cfg('teamEmail')}, '@'), '', 'CDP Team Email is missing or invalid. '))")))
    v.add("Condition_Config_Values", condition(
        E(f"and(startsWith(toLower({cfg('siteUrl')}), 'https://'), not(empty({cfg('listRef')})), contains({cfg('teamEmail')}, '@'))"), None, bad))
    v.add("Compose_Time_Zone_Probe", compose(I(f"convertTimeZone(utcNow(), 'UTC', {cfg('timeZone')}, 'yyMMddHHmmss')")))
    s.add("Scope_Validate_Configuration", scope(v))
    vc = s.sub("validatecatch")
    vc.add("Set_varFatal_Time_Zone", set_var("varFatal", I(
        f"concat('CONFIGURATION ERROR: CDP Business Time Zone ''', {cfg('timeZone')}, ''' is not a valid Windows time zone ID (example: India Standard Time).')")))
    s.add("Scope_Validate_Configuration_Catch", scope(vc), after=ra(("Scope_Validate_Configuration", FAILED)))

    # ---- 2. ticket stage ----------------------------------------------------------------------
    t = s.sub("ticket")
    go = t.sub("go")
    go.add("Http_Get_List", sp_http(SITE, "GET", I(LIST_API) + "?$select=Id,Title,RootFolder/ServerRelativeUrl&$expand=RootFolder", AUTH_CHILD))
    go.add("Set_varItemUrl", set_var("varItemUrl", I(
        f"concat(uriScheme({cfg('siteUrl')}), '://', uriHost({cfg('siteUrl')}), body('Http_Get_List')?['RootFolder']?['ServerRelativeUrl'], '/DispForm.aspx?ID=', string({ID}))")))
    nolist = go.sub("nolist")
    nolist.add("Set_varFatal_List", set_var("varFatal", I(
        "concat('Cannot read the CDP list (check CDP SharePoint Site URL / List Name and the connection account''s access): ', "
        + sp_error("Http_Get_List") + ")")))
    go.add("Scope_List_Unavailable", scope(nolist), after=ra(("Http_Get_List", FAILED)))

    loop = go.sub("loop")
    loop.add("Increment_varAttempt", increment_var("varAttempt"))
    loop.add("Http_Get_Item", sp_http(SITE, "GET", _item_uri(
        "?$select=Id,Title,Description,TicketNumber,Status,FlowProcessingStatus,Created,AuthorId,Author/Title,Author/EMail,Author/Name,"
        "RequesterEmail,ExpectedGoLiveDate,NotificationStatus,TeamNotifiedOn,RequesterNotifiedOn,ItemSecurityStatus,ProcessingAttempts,FlowError"
        "&$expand=Author"), AUTH_CHILD))
    loop.add("Set_varItem", set_var("varItem", E(GET_ITEM)))
    loop.add("Set_varFlowErrorLog", set_var("varFlowErrorLog", I(f"coalesce({GET_ITEM}?['FlowError'], '')")))
    loop.add("Compose_Padded_Id", compose(I(f"formatNumber({GET_ITEM}?['Id'], '000000')")))
    loop.add("Compose_Expected_Ticket", compose(I(
        f"concat('CDP-', convertTimeZone({GET_ITEM}?['Created'], 'UTC', {cfg('timeZone')}, 'yyMMddHHmmss'), '-', outputs('Compose_Padded_Id'))")))
    loop.add("Compose_Existing_Ticket", compose(I(f"trim(coalesce({GET_ITEM}?['TicketNumber'], ''))")))
    existing, padded = "outputs('Compose_Existing_Ticket')", "outputs('Compose_Padded_Id')"
    # Prefix check compares base64 encodings: startsWith()/equals() on strings are case-insensitive
    # in WDL, but base64 of 'cdp-' differs from base64 of 'CDP-' by more than letter case, so this is
    # an exact (case-sensitive) comparison - matching the PowerShell reference implementation.
    loop.add("Compose_Ticket_Valid", compose(E(
        f"and(equals(base64(substring(concat({existing}, '0000'), 0, 4)), base64('CDP-')), endsWith({existing}, concat('-', {padded})), "
        f"equals(length({existing}), add(17, length({padded}))), "
        + digits_only(f"substring(concat({existing}, '0000000000000000'), 4, 12)") + ")")))
    loop.add("Compose_Decision", compose(I(
        f"if(empty({existing}), 'Issue', if(outputs('Compose_Ticket_Valid'), 'Preserve', 'Replace'))")))
    loop.add("Compose_Final_Ticket", compose(I(
        f"if(equals(outputs('Compose_Decision'), 'Preserve'), {existing}, outputs('Compose_Expected_Ticket'))")))
    loop.add("Compose_Requester_Upn", compose(I(f"toLower(last(split(coalesce({GET_ITEM}?['Author']?['Name'], ''), '|')))")))
    upn = "outputs('Compose_Requester_Upn')"
    loop.add("Set_varRequesterUpn", set_var("varRequesterUpn", I(upn)))
    loop.add("Compose_Integrity_Notes", compose(I(
        "concat("
        f"if(equals(outputs('Compose_Decision'), 'Replace'), concat('TICKET INTEGRITY: replaced value ''', {existing}, ''' that was not issued by the backend for this item. '), ''), "
        f"if(and(not(empty({upn})), not(equals(toLower(trim(coalesce({GET_ITEM}?['RequesterEmail'], ''))), {upn}))), "
        f"concat('IDENTITY: RequesterEmail ''', coalesce({GET_ITEM}?['RequesterEmail'], ''), ''' replaced with the authenticated creator ''', {upn}, '''. '), ''))")))
    loop.add("Compose_Update_Base", compose({
        "TicketNumber": E("outputs('Compose_Final_Ticket')"),
        "FlowProcessingStatus": "Processed",
        "SubmissionDate": E(f"{GET_ITEM}?['Created']"),
        "RequesterEmail": I(f"if(empty({upn}), coalesce({GET_ITEM}?['RequesterEmail'], ''), {upn})"),
        "RequestedById": E(f"{GET_ITEM}?['AuthorId']"),
        "ProcessingAttempts": E(f"add(coalesce({GET_ITEM}?['ProcessingAttempts'], 0), 1)"),
        "LastProcessedOn": E("utcNow()"),
    }))
    loop.add("Compose_Update_With_Status", compose(E(
        "if(equals(outputs('Compose_Decision'), 'Preserve'), outputs('Compose_Update_Base'), "
        "setProperty(outputs('Compose_Update_Base'), 'Status', 'Submitted'))")))
    loop.add("Compose_Integrity_Log", compose(I(_log_entry("WARNING", "outputs('Compose_Integrity_Notes')"))))
    loop.add("Compose_Update_Body", compose(E(
        "if(empty(outputs('Compose_Integrity_Notes')), outputs('Compose_Update_With_Status'), "
        "setProperty(outputs('Compose_Update_With_Status'), 'FlowError', outputs('Compose_Integrity_Log')))")))
    loop.add("Http_Merge_Item", sp_merge(SITE, _item_uri(), E("string(outputs('Compose_Update_Body'))"), AUTH_CHILD,
                                         etag=I("coalesce(outputs('Http_Get_Item')?['headers']?['ETag'], '*')")))
    ok = loop.sub("mergeok")
    ok.add("Set_varPersisted", set_var("varPersisted", True))
    ok.add("Set_varTicket", set_var("varTicket", I("outputs('Compose_Final_Ticket')")))
    ok.add("Set_varDecision", set_var("varDecision", I("outputs('Compose_Decision')")))
    ok.add("Condition_Integrity_Logged", condition(E("not(empty(outputs('Compose_Integrity_Notes')))"),
                                                   _one(ok, "Set_varFlowErrorLog_Integrity", set_var("varFlowErrorLog", I("outputs('Compose_Integrity_Log')")))))
    notok = loop.sub("mergenotok")
    conflict = notok.sub("conflict")
    conflict.add("Delay_Before_Retry", delay(3))
    fatal = notok.sub("fatal")
    fatal.add("Set_varFatal_Update", set_var("varFatal", I("concat('SharePoint update failed: ', " + sp_error("Http_Merge_Item") + ")")))
    fatal.add("Set_varStop_Update", set_var("varStop", True))
    notok.add("Condition_Is_Conflict", condition(E("equals(outputs('Http_Merge_Item')?['statusCode'], 412)"), conflict, fatal))
    loop.add("Condition_Merge_Succeeded", condition(
        E("or(equals(outputs('Http_Merge_Item')?['statusCode'], 204), equals(outputs('Http_Merge_Item')?['statusCode'], 200))"), ok, notok),
        after=ra(("Http_Merge_Item", ANY)))
    getfail = loop.sub("getfail")
    getfail.add("Set_varFatal_Get", set_var("varFatal", I(f"concat('Could not read item ', string({ID}), ': ', " + sp_error("Http_Get_Item") + ")")))
    getfail.add("Set_varStop_Get", set_var("varStop", True))
    loop.add("Scope_Get_Item_Failed", scope(getfail), after=ra(("Http_Get_Item", FAILED)))

    go.add("Until_Ticket_Persisted", until(E("or(variables('varPersisted'), variables('varStop'))"), loop, count=4, timeout="PT10M"),
           after=ra("Set_varItemUrl"))
    go.add("Condition_Attempts_Exhausted", condition(
        E("and(not(variables('varPersisted')), empty(variables('varFatal')))"),
        _one(go, "Set_varFatal_Conflicts", set_var("varFatal", "Ticket could not be saved after repeated SharePoint update conflicts (HTTP 412)."))))
    t.add("Condition_Configuration_Ok", condition(E("empty(variables('varFatal'))"), go))
    s.add("Scope_Ticket", scope(t), after=ra(("Scope_Validate_Configuration_Catch", ["Succeeded", "Skipped"])))
    tc = s.sub("ticketcatch")
    # Set variable may not reference its own variable, so build the message in a Compose first.
    tc.add("Compose_Unexpected_Message", compose(I(
        "concat('Unexpected failure in the ticket stage', if(empty(variables('varFatal')), '', concat(': ', variables('varFatal'))), "
        "'. See flow run ', workflow()?['run']?['name'], '.')")))
    tc.add("Set_varFatal_Unexpected", set_var("varFatal", I("outputs('Compose_Unexpected_Message')")))
    tc.add("Set_varPersisted_False", set_var("varPersisted", False))
    s.add("Scope_Ticket_Catch", scope(tc), after=ra(("Scope_Ticket", FAILED)))

    # ---- 3a. success: respond early, then notify and lock down ---------------------------------
    win = s.sub("win")
    win.add("Respond_Processed", respond_powerapp({
        "status": "Processed", "ticketnumber": I("variables('varTicket')"), "decision": I("variables('varDecision')"),
        "message": "Ticket issued and saved."}))
    win.add("Set_varTeamSent", set_var("varTeamSent", E(f"not(empty({ITEM}?['TeamNotifiedOn']))")))
    win.add("Set_varRequesterSent", set_var("varRequesterSent", E(f"not(empty({ITEM}?['RequesterNotifiedOn']))")))
    _notifications(win)
    _item_security(win)

    # ---- 3b. failure: preserve the request, record diagnostics, alert, fail the run -------------
    lose = s.sub("lose")
    lose.add("Compose_Failure_Log", compose(I(_log_entry("FAILED", "variables('varFatal')"))))
    lose.add("Compose_Failure_Body", compose({
        "FlowProcessingStatus": "Failed",
        "FlowError": E("outputs('Compose_Failure_Log')"),
        "ProcessingAttempts": E(f"add(coalesce({ITEM}?['ProcessingAttempts'], 0), 1)"),
        "LastProcessedOn": E("utcNow()"),
    }))
    lose.add("Http_Mark_Failed", sp_merge(SITE, _item_uri(), E("string(outputs('Compose_Failure_Body'))"), AUTH_CHILD))
    _admin_alert(lose, "Alert_Ticket_Failure", "Ticket generation",
                 f"if(greaterOrEquals(add(coalesce({ITEM}?['ProcessingAttempts'], 0), 1), {MAX_ATTEMPTS}), "
                 "'Automatic retries are exhausted. Manual intervention is required.', "
                 "'The request is saved but has no ticket yet. It will be retried automatically.')",
                 "variables('varFatal')", after=ra(("Http_Mark_Failed", ANY)))
    lose.add("Respond_Failed", respond_powerapp({"status": "Failed", "ticketnumber": "", "decision": "", "message": I("variables('varFatal')")}),
             after=ra(("Alert_Ticket_Failure", ANY)))
    lose.add("Terminate_Failed", terminate("Failed", "CDPProcessingFailed", I("variables('varFatal')")))

    s.add("Condition_Ticket_Persisted", condition(E("variables('varPersisted')"), win, lose),
          after=ra(("Scope_Ticket_Catch", ["Succeeded", "Skipped"])))

    trigger = {"manual": {"type": "Request", "kind": "Button", "inputs": {"schema": {
        "type": "object",
        "properties": {
            "number": {"title": "ItemId", "type": "number", "x-ms-dynamically-added": True,
                       "description": "ID of the CDP_Project_Intake item to process", "x-ms-content-hint": "NUMBER"},
            "text": {"title": "Mode", "type": "string", "x-ms-dynamically-added": True,
                     "description": "Initial, Retry or Manual (informational)", "x-ms-content-hint": "TEXT"},
        },
        "required": ["number"],
    }}}}
    params = env_parameters("cdp_SharePointSiteUrl", "cdp_SharePointListName", "cdp_TeamEmail", "cdp_BusinessTimeZone",
                            "cdp_BrandName", "cdp_HeaderTitle", "cdp_PrimaryColor", "cdp_SupportEmail",
                            "cdp_AdminAlertEmail", "cdp_ItemLockdownEnabled")
    return clientdata(connection_references("sp", "o365"), definition(params, trigger, s.actions))


def _notifications(win: Seq) -> None:
    tz = cfg("timeZone")
    win.add("Http_Get_Attachments", sp_http(SITE, "GET", _item_uri("/AttachmentFiles?$select=FileName"), AUTH_CHILD))
    win.add("Select_Attachment_Names", select(E("coalesce(body('Http_Get_Attachments')?['value'], createArray())"), E("item()?['FileName']")))
    win.add("Compose_Attachment_Summary", compose(I(
        "if(equals(actions('Select_Attachment_Names')?['status'], 'Succeeded'), "
        "if(empty(body('Select_Attachment_Names')), 'None', "
        + html_encode("join(coalesce(body('Select_Attachment_Names'), createArray()), ', ')")
        + "), 'See the SharePoint item')")), after=ra(("Select_Attachment_Names", ANY)))
    win.add("Compose_Email_Data", compose({
        "brand": I(html_encode(cfg("brandName"))),
        "headerTitle": I(html_encode(cfg("headerTitle"))),
        "primaryColor": I(cfg("primaryColor")),
        "ticket": I("variables('varTicket')"),
        "projectNameHtml": I(html_encode(f"{ITEM}?['Title']")),
        "projectNamePlain": I(single_line(f"{ITEM}?['Title']")),
        "descriptionHtml": I(nl2br(html_encode(f"{ITEM}?['Description']"))),
        "requesterNameHtml": I(html_encode(f"coalesce({ITEM}?['Author']?['Title'], variables('varRequesterUpn'))")),
        "requesterEmailHtml": I(html_encode(f"coalesce({ITEM}?['Author']?['EMail'], variables('varRequesterUpn'))")),
        "requesterRecipient": I(f"coalesce({ITEM}?['Author']?['EMail'], variables('varRequesterUpn'))"),
        "submitted": I(f"concat(convertTimeZone(coalesce({ITEM}?['Created'], utcNow()), 'UTC', {tz}, 'dd MMM yyyy, HH:mm'), ' (', {tz}, ')')"),
        "goLive": I(f"if(empty({ITEM}?['ExpectedGoLiveDate']), 'Not provided', "
                    f"convertTimeZone(coalesce({ITEM}?['ExpectedGoLiveDate'], '1900-01-01T00:00:00Z'), 'UTC', {tz}, 'dd MMM yyyy'))"),
        "itemUrl": I("variables('varItemUrl')"),
        "siteUrl": I(cfg("siteUrl")),
        "supportEmailHtml": I(html_encode(cfg("supportEmail"))),
    }), after=ra(("Compose_Attachment_Summary", ANY)))
    d = "outputs('Compose_Email_Data')"

    def dk(key: str) -> str:
        return f"{d}?[{lit(key)}]"

    team_html = render_template("CDP-Team-Notification.html", {
        "BrandName": dk("brand"), "HeaderTitle": dk("headerTitle"), "PrimaryColor": dk("primaryColor"),
        "TicketNumber": dk("ticket"), "ProjectName": dk("projectNameHtml"), "ProjectDescription": dk("descriptionHtml"),
        "RequesterName": dk("requesterNameHtml"), "RequesterEmail": dk("requesterEmailHtml"),
        "SubmissionDate": dk("submitted"), "GoLiveDate": dk("goLive"), "Attachments": "outputs('Compose_Attachment_Summary')",
        "ItemUrl": dk("itemUrl"), "SiteUrl": dk("siteUrl"),
    })
    requester_html = render_template("Requester-Confirmation.html", {
        "BrandName": dk("brand"), "HeaderTitle": dk("headerTitle"), "PrimaryColor": dk("primaryColor"),
        "RequesterName": dk("requesterNameHtml"), "TicketNumber": dk("ticket"), "ProjectName": dk("projectNameHtml"),
        "GoLiveDate": dk("goLive"), "SubmissionDate": dk("submitted"), "ItemUrl": dk("itemUrl"), "SupportEmail": dk("supportEmailHtml"),
    })

    # CDP team notification (skipped when an earlier run already sent it)
    team = win.sub("team")
    team_yes = team.sub("teamyes")
    team_yes.add("Send_Team_Email", send_email(
        I(cfg("teamEmail")),
        "[" + I(cfg("brandName")) + "] New Project Request - " + I(dk("ticket")) + " - " + I(dk("projectNamePlain")),
        team_html, AUTH_CHILD))
    team_yes.add("Set_varTeamSent_True", set_var("varTeamSent", True))
    team_yes.add("Set_varTeamSentAt", set_var("varTeamSentAt", I("utcNow()")))
    team.add("Condition_Team_Email_Needed", condition(E("not(variables('varTeamSent'))"), team_yes))
    win.add("Scope_Team_Email", scope(team), after=ra(("Compose_Email_Data", ["Succeeded"])))
    team_catch = win.sub("teamcatch")
    team_catch.add("Filter_Team_Email_Failures", query(E("result('Scope_Team_Email')"), E("equals(item()?['status'], 'Failed')")))
    team_catch.add("Append_Team_Email_Error", append_string("varNotifyErrors", I(f"concat('CDP team email failed - ', {failure_message('Filter_Team_Email_Failures')}, '. ')")))
    win.add("Scope_Team_Email_Catch", scope(team_catch), after=ra(("Scope_Team_Email", FAILED)))

    # Requester confirmation - always to the authenticated creator, never to a client-typed address
    req = win.sub("req")
    req_yes = req.sub("reqyes")
    req_yes.add("Send_Requester_Email", send_email(
        I(dk("requesterRecipient")),
        "Your " + I(cfg("brandName")) + " Project Request Has Been Submitted - " + I(dk("ticket")),
        requester_html, AUTH_CHILD))
    req_yes.add("Set_varRequesterSent_True", set_var("varRequesterSent", True))
    req_yes.add("Set_varRequesterSentAt", set_var("varRequesterSentAt", I("utcNow()")))
    req.add("Condition_Requester_Email_Needed", condition(E(f"and(not(variables('varRequesterSent')), contains({dk('requesterRecipient')}, '@'))"), req_yes))
    win.add("Scope_Requester_Email", scope(req), after=ra(("Scope_Team_Email_Catch", ["Succeeded", "Skipped"])))
    req_catch = win.sub("reqcatch")
    req_catch.add("Filter_Requester_Email_Failures", query(E("result('Scope_Requester_Email')"), E("equals(item()?['status'], 'Failed')")))
    req_catch.add("Append_Requester_Email_Error", append_string("varNotifyErrors", I(f"concat('Requester email failed - ', {failure_message('Filter_Requester_Email_Failures')}, '. ')")))
    win.add("Scope_Requester_Email_Catch", scope(req_catch), after=ra(("Scope_Requester_Email", FAILED)))

    # Record the outcome in one update (timestamps for what THIS run sent + overall status)
    win.add("Compose_Notify_Base", compose({"NotificationStatus": I("if(and(variables('varTeamSent'), variables('varRequesterSent')), 'Sent', 'Failed')")}),
            after=ra(("Scope_Requester_Email_Catch", ["Succeeded", "Skipped"])))
    win.add("Compose_Notify_With_Team", compose(E(
        "if(empty(variables('varTeamSentAt')), outputs('Compose_Notify_Base'), setProperty(outputs('Compose_Notify_Base'), 'TeamNotifiedOn', variables('varTeamSentAt')))")))
    win.add("Compose_Notify_With_Requester", compose(E(
        "if(empty(variables('varRequesterSentAt')), outputs('Compose_Notify_With_Team'), setProperty(outputs('Compose_Notify_With_Team'), 'RequesterNotifiedOn', variables('varRequesterSentAt')))")))
    win.add("Compose_Notify_Log", compose(I(_log_entry("NOTIFICATION", "variables('varNotifyErrors')"))))
    win.add("Compose_Notify_Body", compose(E(
        "if(empty(variables('varNotifyErrors')), outputs('Compose_Notify_With_Requester'), setProperty(outputs('Compose_Notify_With_Requester'), 'FlowError', outputs('Compose_Notify_Log')))")))
    win.add("Http_Record_Notifications", sp_merge(SITE, _item_uri(), E("string(outputs('Compose_Notify_Body'))"), AUTH_CHILD))
    win.add("Condition_Notify_Logged", condition(E("not(empty(variables('varNotifyErrors')))"),
                                                 _one(win, "Set_varFlowErrorLog_Notify", set_var("varFlowErrorLog", I("outputs('Compose_Notify_Log')")))),
            after=ra(("Http_Record_Notifications", ["Succeeded"])))
    _admin_alert(win, "Alert_Notification_Failure", "Email notification",
                 "'The ticket is issued and saved. Only the email failed; the retry flow resends just the missing email(s).'",
                 "variables('varNotifyErrors')", after=ra(("Condition_Notify_Logged", ANY)),
                 when="not(empty(variables('varNotifyErrors')))")


def _item_security(win: Seq) -> None:
    """Restrict the processed item: its requester keeps Read only (cannot edit ticket/status)."""
    sec = win.sub("sec")
    sec.add("Wait_For_Attachment_Uploads", wait_until(I(f"addMinutes(coalesce({ITEM}?['Created'], utcNow()), {UPLOAD_SETTLE_MINUTES})")))
    sec.add("Http_Get_Item_Security", sp_http(SITE, "GET", _item_uri("?$select=Id,HasUniqueRoleAssignments"), AUTH_CHILD))
    brk = sec.sub("break")
    brk.add("Http_Break_Inheritance", sp_http(SITE, "POST", _item_uri("/breakroleinheritance(copyRoleAssignments=true,clearSubscopes=true)"), AUTH_CHILD))
    sec.add("Condition_Break_Needed", condition(E("not(equals(body('Http_Get_Item_Security')?['HasUniqueRoleAssignments'], true))"), brk))
    sec.add("Http_Get_Role_Assignments", sp_http(SITE, "GET", _item_uri(
        "/roleassignments?$select=PrincipalId,RoleDefinitionBindings/Id,RoleDefinitionBindings/Name&$expand=RoleDefinitionBindings"), AUTH_CHILD))
    each = sec.sub("each")
    each.add("Filter_Submitter_Bindings", query(E("coalesce(items('For_Each_Role_Assignment')?['RoleDefinitionBindings'], createArray())"),
                                                E(f"equals(item()?['Name'], {lit(SUBMITTER_ROLE)})")))
    inner = each.sub("inner")
    inner.add("Http_Remove_Submitter_Binding", sp_http(SITE, "POST", _item_uri(
        "/roleassignments/removeroleassignment(principalid=" + I("items('For_Each_Role_Assignment')?['PrincipalId']")
        + ",roledefid=" + I("items('For_Each_Submitter_Binding')?['Id']") + ")"), AUTH_CHILD))
    each.add("For_Each_Submitter_Binding", foreach(E("body('Filter_Submitter_Bindings')"), inner))
    sec.add("For_Each_Role_Assignment", foreach(E("coalesce(body('Http_Get_Role_Assignments')?['value'], createArray())"), each))
    sec.add("Http_Grant_Requester_Read", sp_http(SITE, "POST", _item_uri(
        "/roleassignments/addroleassignment(principalid=" + I(f"{ITEM}?['AuthorId']") + f",roledefid={READER_ROLE_DEFINITION_ID})"), AUTH_CHILD))
    sec.add("Http_Mark_Restricted", sp_merge(SITE, _item_uri(), '{"ItemSecurityStatus":"Restricted"}', AUTH_CHILD))

    sc = win.sub("seccatch")
    sc.add("Filter_Security_Failures", query(E("result('Scope_Item_Security')"), E("equals(item()?['status'], 'Failed')")))
    sc.add("Compose_Security_Log", compose(I(_log_entry(
        "ITEM SECURITY", f"concat('Item lockdown failed; the requester can still edit their own item. ', {failure_message('Filter_Security_Failures')})"))))
    sc.add("Compose_Security_Failed_Body", compose({"ItemSecurityStatus": "Failed", "FlowError": E("outputs('Compose_Security_Log')")}))
    sc.add("Http_Mark_Security_Failed", sp_merge(SITE, _item_uri(), E("string(outputs('Compose_Security_Failed_Body'))"), AUTH_CHILD))
    _admin_alert(sc, "Alert_Security_Failure", "Item lockdown",
                 "'The ticket and emails are fine. The item could not be restricted, so its requester can still edit it. The retry flow will try again.'",
                 "outputs('Compose_Security_Log')", after=ra(("Http_Mark_Security_Failed", ANY)))

    lock = win.sub("lock")
    lock.add("Scope_Item_Security", scope(sec))
    lock.add("Scope_Item_Security_Catch", scope(sc), after=ra(("Scope_Item_Security", FAILED)))
    na = win.sub("na")
    na_yes = na.sub("nayes")
    na_yes.add("Http_Mark_Not_Applicable", sp_merge(SITE, _item_uri(), '{"ItemSecurityStatus":"Not Applicable"}', AUTH_CHILD))
    na.add("Condition_Mark_Not_Applicable", condition(
        E(f"and(not({cfg('lockdown')}), not(equals({ITEM}?['ItemSecurityStatus'], 'Not Applicable')))"), na_yes))
    win.add("Condition_Item_Lockdown", condition(
        E(f"and({cfg('lockdown')}, not(equals({ITEM}?['ItemSecurityStatus'], 'Restricted')))"), lock, na),
        after=ra(("Alert_Notification_Failure", ANY)))


# ------------------------------------------------------------------------------- parent flow


def build_process_flow() -> dict:
    s = Seq("process")
    site = E(f"trim(coalesce({P('cdp_SharePointSiteUrl')}, ''))")
    list_ref = f"trim(coalesce({P('cdp_SharePointListName')}, ''))"
    item_uri = I(list_api(list_ref)) + "/items(" + I("triggerOutputs()?['body/ID']") + ")"
    s.add("Run_Core_Processing", workflow_call(WF_CORE, {"number": E("triggerOutputs()?['body/ID']"), "text": "Initial"}))
    fail = s.sub("fail")
    fail.add("Http_Get_Failed_Item", sp_http(site, "GET", item_uri + "?$select=Id,FlowError", AUTH_STANDARD))
    fail.add("Compose_Core_Failure_Body", compose({
        "FlowProcessingStatus": "Failed",
        "FlowError": I(truncate(
            "concat(utcNow('yyyy-MM-dd HH:mm:ss'), ' UTC | FAILED | The core processing flow (CDP - Process Request Core) failed or is turned off (run ', "
            f"workflow()?['run']?['name'], '). CDP - Retry Failed Processing will retry automatically.', {LF}, "
            "coalesce(body('Http_Get_Failed_Item')?['FlowError'], ''))", FLOW_ERROR_MAX)),
    }), after=ra(("Http_Get_Failed_Item", ANY)))
    fail.add("Http_Mark_Core_Failure", sp_merge(site, item_uri, E("string(outputs('Compose_Core_Failure_Body'))"), AUTH_STANDARD))
    fail.add("Terminate_Core_Failure", terminate("Failed", "CoreFlowFailed",
                                                 "The core processing flow did not complete. The item was marked Failed for automatic retry."),
             after=ra(("Http_Mark_Core_Failure", ANY)))
    s.add("Scope_Core_Failure", scope(fail), after=ra(("Run_Core_Processing", FAILED)))

    trigger = {"When_an_item_is_created": {
        "type": "OpenApiConnection",
        "recurrence": {"interval": 1, "frequency": "Minute"},
        "splitOn": "@triggerOutputs()?['body/value']",
        "inputs": {
            "host": {"connectionName": SP_CONNECTION, "operationId": "GetOnNewItems", "apiId": SP_API_ID},
            "parameters": {"dataset": E(P("cdp_SharePointSiteUrl")), "table": E(P("cdp_SharePointListName"))},
            "authentication": AUTH_STANDARD,
        },
        "metadata": {"operationMetadataId": "6f0d2a4e-6f43-4b7a-9a43-0f1d5b8c2c11"},
    }}
    return clientdata(connection_references("sp"), definition(env_parameters("cdp_SharePointSiteUrl", "cdp_SharePointListName"), trigger, s.actions))


# ------------------------------------------------------------------------------- retry flow


def build_retry_flow() -> dict:
    s = Seq("retry")
    site = E(f"trim(coalesce({P('cdp_SharePointSiteUrl')}, ''))")
    list_ref = f"trim(coalesce({P('cdp_SharePointListName')}, ''))"
    s.add("Compose_List_Api", compose(I(list_api(list_ref))))
    s.add("Compose_Cutoff", compose(I(f"formatDateTime(addMinutes(utcNow(), -{RETRY_STALE_MINUTES}), 'yyyy-MM-ddTHH:mm:ssZ')")))
    cutoff = "outputs('Compose_Cutoff')"
    queries = (
        ("Http_Query_Failed", lit("FlowProcessingStatus eq 'Failed'")),
        ("Http_Query_Stale_Pending", f"concat('FlowProcessingStatus eq ''Pending'' and Created lt datetime''', {cutoff}, '''')"),
        ("Http_Query_Notification_Failed", lit("NotificationStatus eq 'Failed'")),
        ("Http_Query_Security_Failed", lit("ItemSecurityStatus eq 'Failed'")),
        ("Http_Query_Security_Pending", f"concat('ItemSecurityStatus eq ''Pending'' and FlowProcessingStatus eq ''Processed'' and Created lt datetime''', {cutoff}, '''')"),
    )
    for name, odata in queries:
        uri = I("outputs('Compose_List_Api')") + f"/items?$select=Id,ProcessingAttempts&$top={RETRY_BATCH}&$orderby=Id&$filter=" + I(f"encodeUriComponent({odata})")
        s.add(name, sp_http(site, "GET", uri, AUTH_STANDARD))
    s.add("Compose_All_Candidates", compose(E(
        "union(" + ", ".join(f"coalesce(body({lit(n)})?['value'], createArray())" for n, _ in queries) + ")")))
    s.add("Filter_Below_Max_Attempts", query(E("outputs('Compose_All_Candidates')"), E(f"less(coalesce(item()?['ProcessingAttempts'], 0), {MAX_ATTEMPTS})")))
    s.add("Select_Item_Ids", select(E("body('Filter_Below_Max_Attempts')"), E("item()?['Id']")))
    s.add("Compose_Unique_Ids", compose(E("union(body('Select_Item_Ids'), createArray())")))
    each = s.sub("each")
    each.add("Run_Core_Processing_Retry", workflow_call(WF_CORE, {"number": E("items('For_Each_Candidate')"), "text": "Retry"}))
    s.add("For_Each_Candidate", foreach(E("outputs('Compose_Unique_Ids')"), each, concurrency=1))
    s.add("Compose_Run_Summary", compose({
        **{n.replace("Http_Query_", "").lower(): E(f"length(coalesce(body({lit(n)})?['value'], createArray()))") for n, _ in queries},
        "retried": E("length(outputs('Compose_Unique_Ids'))"),
        "skippedAtMaxAttempts": E("sub(length(outputs('Compose_All_Candidates')), length(body('Filter_Below_Max_Attempts')))"),
    }), after=ra(("For_Each_Candidate", ANY)))

    trigger = {"Recurrence": {
        "type": "Recurrence",
        "recurrence": {"frequency": "Minute", "interval": 30},
        "runtimeConfiguration": {"concurrency": {"runs": 1}},
        "metadata": {"operationMetadataId": "0c2b8f4e-1f2a-4d0e-9d3a-7b1e6a9c5d21"},
    }}
    return clientdata(connection_references("sp"), definition(env_parameters("cdp_SharePointSiteUrl", "cdp_SharePointListName"), trigger, s.actions))


# ------------------------------------------------------------------------------- app config flow


def build_config_flow() -> dict:
    s = Seq("config")
    s.add("Respond_to_PowerApp", respond_powerapp({
        "brandname": I(P("cdp_BrandName")),
        "headertitle": I(P("cdp_HeaderTitle")),
        "primarycolor": I(P("cdp_PrimaryColor")),
        "secondarycolor": I(P("cdp_SecondaryColor")),
        "supportemail": I(P("cdp_SupportEmail")),
        "logourl": I(P("cdp_LogoUrl")),
    }))
    trigger = {"manual": {"type": "Request", "kind": "PowerAppV2", "inputs": {"schema": {"type": "object", "properties": {}, "required": []}}}}
    params = env_parameters("cdp_BrandName", "cdp_HeaderTitle", "cdp_PrimaryColor", "cdp_SecondaryColor", "cdp_SupportEmail", "cdp_LogoUrl")
    return clientdata({}, definition(params, trigger, s.actions))


# ------------------------------------------------------------------------------- deployment flows


def build_setup_flow() -> dict:
    from flows_deploy import setup_flow  # local import: flows_deploy uses the helpers defined above
    return setup_flow()


def build_smoke_test_flow() -> dict:
    from flows_deploy import smoke_test_flow
    return smoke_test_flow()


FLOWS = [
    {"id": WF_CORE, "name": "CDP - Process Request Core", "file": "CDPProcessRequestCore", "build": build_core_flow,
     "description": "Idempotent processing of one request: ticket, identity check, notifications, item lockdown, diagnostics."},
    {"id": WF_PROCESS, "name": "CDP - Process Project Request", "file": "CDPProcessProjectRequest", "build": build_process_flow,
     "description": "Triggered when a request is created; runs CDP - Process Request Core."},
    {"id": WF_RETRY, "name": "CDP - Retry Failed Processing", "file": "CDPRetryFailedProcessing", "build": build_retry_flow,
     "description": "Every 30 minutes re-runs the core flow for failed or stalled requests (max 5 attempts)."},
    {"id": WF_CONFIG, "name": "CDP Get App Configuration", "file": "CDPGetAppConfiguration", "build": build_config_flow,
     "description": "Returns branding environment variables to the canvas app."},
    {"id": WF_SETUP, "name": "CDP - Setup SharePoint List", "file": "CDPSetupSharePointList", "build": build_setup_flow,
     "description": "Run once per site: creates or completes the CDP_Project_Intake list, columns, views and permission model through the SharePoint connection, then emails a report."},
    {"id": WF_SMOKE, "name": "CDP - Run Smoke Test", "file": "CDPRunSmokeTest", "build": build_smoke_test_flow,
     "description": "End-to-end check: saves a test entry to the list, waits for the ticket, both emails and item security, then reports and removes the entry."},
]
