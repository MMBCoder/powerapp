"""Deployment flows: "CDP - Setup SharePoint List" and "CDP - Run Smoke Test".

Why they exist
    The scripted SharePoint provisioning (PnP.PowerShell) needs an Entra app registration with admin
    consent since September 2024, which is often unavailable in another organisation's tenant. These
    two flows ship inside the solution and use only its own SharePoint and Office 365 Outlook
    connections, so a site owner can build and verify a new environment from the browser.

CDP - Setup SharePoint List (manual, idempotent)
    Same definitions as the PowerShell module - tools/sp_schema.py reads SharePoint/List-Schema.json:
    list and settings, every column (field XML identical to ConvertTo-CDPFieldXml), views, the three
    permission levels (masks from Microsoft's PermissionKind bits), the three groups, unique list
    permissions with the groups granted and the site's Members/Visitors removed, item-level security
    and optional group members. It creates what is missing and never deletes or retypes anything.

CDP - Run Smoke Test (manual)
    Saves a test entry through SharePoint REST as the connection account, waits for the production
    flows to process it and checks ticket, both emails, notification status, item security and the
    recorded requester identity. Removes the entry when every check passed.

Robustness rules (checked by tools/validate_flows.py where they are mechanical)
    * "Does it exist?" is answered by a collection query with $filter (an empty result), never by
      interpreting a not-found error code.
    * Only HTTP actions are followed by "run after any outcome" handlers; their result is checked
      and logged explicitly. Every stage runs in a guarded scope whose catch logs a Failed row, and a
      final check logs any stage that still ended Failed. Each step appends a row to varLog; the run
      emails the table and fails (Terminate) when any row is Failed - a broken deployment is never
      reported as success.
"""
from __future__ import annotations

from urllib.parse import quote

import flows as F
import sp_schema
from flowkit import (
    ANY, AUTH_CHILD, FAILED, Seq, append_array, compose, condition, delay, E, foreach, html_encode, I, increment_var,
    init_var, lit, query, ra, scope, select, send_email, set_var, sp_http, sp_merge, sp_post_verbose, terminate,
    truncate, until,
)

A = AUTH_CHILD                      # both flows have manual (Button) triggers
SITE = F.SITE                       # @outputs('Compose_Config')?['siteUrl']
LIST_API = F.LIST_API               # outputs('Compose_List_Api')
cfg = F.cfg
STANDARD_TITLE = sp_schema.STANDARD_LIST_TITLE
SMOKE_POLL_SECONDS = 30
SMOKE_MAX_POLLS = 40                # 20 minutes: trigger polling (1-5 min) + 2-minute attachment settle + processing
AFTER_CATCH = ["Succeeded", "Skipped"]


# ------------------------------------------------------------------------------ helpers


def ok(action: str) -> str:
    a = lit(action)
    return (f"or(equals(outputs({a})?['statusCode'], 200), equals(outputs({a})?['statusCode'], 201), "
            f"equals(outputs({a})?['statusCode'], 204))")


def status_200(action: str) -> str:
    return f"equals(outputs({lit(action)})?['statusCode'], 200)"


def has_value(expr: str) -> str:
    """True when expr is not null. Use this, not empty(), for numbers (IDs, lengths): WDL's empty()
    accepts only strings, arrays and objects and FAILS on an integer."""
    return f"not(equals({expr}, null))"


def log(seq: Seq, name: str, step: str, target: str, status: str, detail: str, after: dict | None = None) -> str:
    """Append one report row. target/detail are JSON string values (plain text or @{...} templates)."""
    return seq.add(name, append_array("varLog", {"step": step, "target": target, "status": status, "detail": detail}), after=after)


def guarded(parent: Seq, name: str, body: Seq, step: str, target: str, after: dict | None = None, stop: bool = False,
            status: str = "Failed") -> str:
    """Scope_<name> + Scope_<name>_Catch that logs the first failed action. Returns the catch's name."""
    parent.add(f"Scope_{name}", scope(body), after=after)
    catch = parent.sub(f"{name}/catch")
    catch.add(f"Filter_{name}_Failures", query(E(f"result('Scope_{name}')"), E("equals(item()?['status'], 'Failed')")))
    log(catch, f"Log_{name}_Unexpected", step, target, status, I(
        "concat('Unexpected failure - ', " + F.failure_message(f"Filter_{name}_Failures") + ", '. See this run''s history for details.')"))
    if stop:
        catch.add(f"Set_varStop_{name}", set_var("varStop", True))
    return parent.add(f"Scope_{name}_Catch", scope(catch), after=ra((f"Scope_{name}", FAILED)))


def odata_eq(prop: str, value_expr: str) -> str:
    """URL-encoded OData filter  <prop> eq '<value>'  (quotes doubled) for a WDL string expression."""
    return f"encodeUriComponent(concat('{prop} eq ''', replace({value_expr}, '''', ''''''), ''''))"


def odata_name(text: str) -> str:
    """URL-encoded OData string-literal content for a static name (getbyname('...'))."""
    return quote(text.replace("'", "''"), safe="")


def text_input(title: str, description: str) -> dict:
    return {"title": title, "type": "string", "x-ms-dynamically-added": True, "description": description, "x-ms-content-hint": "TEXT"}


def bool_input(title: str, description: str) -> dict:
    return {"title": title, "type": "boolean", "x-ms-dynamically-added": True, "description": description, "x-ms-content-hint": "BOOLEAN"}


def button_trigger(properties: dict) -> dict:
    return {"manual": {"type": "Request", "kind": "Button",
                       "inputs": {"schema": {"type": "object", "properties": properties, "required": []}}}}


def _stop(seq: Seq, name: str) -> None:
    seq.add(name, set_var("varStop", True))


def _row_expr() -> str:
    td = "padding:8px;border-bottom:1px solid #EAECF0;vertical-align:top;"
    status = "item()?['status']"
    color = (f"if(equals({status}, 'Failed'), '#B42318', if(equals({status}, 'Warning'), '#B54708', "
             f"if(or(equals({status}, 'Skipped'), equals({status}, 'Info')), '#475467', '#067647')))")
    parts = [lit(f'<tr><td style="{td}padding-left:0;">'), html_encode("item()?['step']"),
             lit(f'</td><td style="{td}">'), html_encode("item()?['target']"),
             lit(f'</td><td style="{td}font-weight:600;color:'), color, lit(';">'), html_encode(status),
             lit(f'</td><td style="{td}padding-right:0;color:#344054;">'), html_encode("item()?['detail']"),
             lit("</td></tr>")]
    return "concat(" + ", ".join(parts) + ")"


def _safety_net(s: Seq, stages: list[str]) -> None:
    """Log a Failed row for any top-level stage that ended Failed without logging why."""
    s.add("Compose_Stage_Outcomes", compose(E("createArray(" + ", ".join(
        f"if(equals(actions({lit(n)})?['status'], 'Failed'), {lit(n)}, '')" for n in stages) + ")")), after=ra((stages[-1], ANY)))
    s.add("Filter_Failed_Stages", query(E("outputs('Compose_Stage_Outcomes')"), E("not(empty(item()))")))
    net = s.sub("net")
    log(net, "Log_Failed_Stages", "Flow run", I("join(body('Filter_Failed_Stages'), ', ')"), "Failed",
        "This part of the run failed unexpectedly. Open this run in the flow's run history to see the failing action.")
    s.add("Condition_Stages_Failed", condition(E("not(empty(body('Filter_Failed_Stages')))"), net))


def _report(s: Seq, noun: str, label: str, title_ok: str, title_fail: str, next_ok: str, next_fail: str) -> None:
    """Summarise varLog, email it (admin mailbox, else team mailbox) and fail the run on any Failed row."""
    s.add("Filter_Failed_Steps", query(E("variables('varLog')"), E("equals(item()?['status'], 'Failed')")), after=ra(("Condition_Stages_Failed", ANY)))
    s.add("Filter_Warning_Steps", query(E("variables('varLog')"), E("equals(item()?['status'], 'Warning')")))
    s.add("Select_Failed_Names", select(E("body('Filter_Failed_Steps')"), E("concat(item()?['step'], ' ', item()?['target'])")))
    s.add("Select_Report_Rows", select(E("variables('varLog')"), E(_row_expr())))
    failed = "not(empty(body('Filter_Failed_Steps')))"
    warned = "not(empty(body('Filter_Warning_Steps')))"
    s.add("Compose_Report", compose({
        "result": I(f"if({failed}, 'FAILED', if({warned}, 'PASSED WITH WARNINGS', 'PASSED'))"),
        "failed": E("length(body('Filter_Failed_Steps'))"),
        "warnings": E("length(body('Filter_Warning_Steps'))"),
        "site": I(cfg("siteUrl")),
        noun: E("variables('varLog')"),
    }))
    html = F.render_template("Deployment-Check-Report.html", {
        "BannerColor": f"if({failed}, '#B42318', if({warned}, '#B54708', '#067647'))",
        "HeaderTitle": html_encode(cfg("headerTitle")),
        "ReportTitle": f"if({failed}, {lit(title_fail)}, {lit(title_ok)})",
        "Summary": (f"concat(string(length(variables('varLog'))), ' {noun}: ', string(length(body('Filter_Failed_Steps'))), ' failed, ', "
                    "string(length(body('Filter_Warning_Steps'))), ' warning(s).')"),
        "SiteUrl": html_encode(cfg("siteUrl")),
        "Rows": "join(body('Select_Report_Rows'), '')",
        "NextSteps": f"if({failed}, {lit(next_fail)}, {lit(next_ok)})",
        "RunId": "workflow()?['run']?['name']",
        "OccurredAt": "utcNow('yyyy-MM-dd HH:mm:ss')",
    })
    s.add("Compose_Report_Recipient", compose(I(f"if(contains({cfg('adminEmail')}, '@'), {cfg('adminEmail')}, {cfg('teamEmail')})")))
    mail = s.sub("mail")
    subject = ("[" + I(cfg("brandName")) + " Intake] " + label + " "
               + I(f"if({failed}, 'FAILED', if({warned}, 'passed with warnings', 'passed'))") + " - " + I(cfg("siteUrl")))
    mail.add("Send_Report", send_email(I("outputs('Compose_Report_Recipient')"), subject, html, A, importance="High"))
    s.add("Condition_Send_Report", condition(E("contains(outputs('Compose_Report_Recipient'), '@')"), mail))
    stop = s.sub("stop")
    stop.add("Terminate_Failed", terminate("Failed", label.replace(" ", "") + "Failed", I(
        "concat(string(length(body('Filter_Failed_Steps'))), ' step(s) failed: ', join(body('Select_Failed_Names'), '; '), "
        "'. See Compose_Report in this run or the emailed report.')")))
    s.add("Condition_Any_Failed", condition(E(failed), stop), after=ra(("Condition_Send_Report", ANY)))


# ------------------------------------------------------------------------------ setup flow


SETUP_STAGES = ["Condition_Site_Configured", "Condition_List_Variable_Empty", "Condition_List_Stage", "Condition_Field_Stage",
                "Condition_View_Stage", "Condition_Security_Stage"]


def setup_flow() -> dict:
    s = Seq("setup")
    for name, vtype, value in (("varLog", "array", []), ("varStop", "boolean", False), ("varListUrl", "string", "")):
        s.add(f"Initialize_{name}", init_var(name, vtype, value))
    list_param = f"trim(coalesce({F.P('cdp_SharePointListName')}, ''))"
    s.add("Compose_Config", compose({
        "siteUrl": I(f"trim(coalesce({F.P('cdp_SharePointSiteUrl')}, ''))"),
        "listRef": I(f"if(empty({list_param}), {lit(STANDARD_TITLE)}, {list_param})"),
        "listVariableSet": E(f"not(empty({list_param}))"),
        "teamEmail": I(f"trim(coalesce({F.P('cdp_TeamEmail')}, ''))"),
        "adminEmail": I(f"trim(coalesce({F.P('cdp_AdminAlertEmail')}, ''))"),
        "brandName": I(f"trim(coalesce({F.P('cdp_BrandName')}, 'CDP'))"),
        "headerTitle": I(f"trim(coalesce({F.P('cdp_HeaderTitle')}, 'CDP Project Intake'))"),
        "applySecurity": E("not(equals(triggerBody()?['boolean'], false))"),
        "requesters": I("trim(coalesce(triggerBody()?['text'], ''))"),
        "reviewers": I("trim(coalesce(triggerBody()?['text_1'], ''))"),
    }))
    s.add("Compose_List_Api", compose(I(F.list_api(cfg("listRef")))))
    s.add("Compose_List_Ref_Is_Id", compose(E(F.is_guid(cfg("listRef")))))
    s.add("Compose_List_Settings", compose(sp_schema.list_settings()))
    s.add("Compose_Item_Level_Security", compose(sp_schema.item_security()))
    s.add("Compose_Field_Definitions", compose(sp_schema.field_definitions()))
    s.add("Compose_View_Definitions", compose(sp_schema.view_definitions()))
    s.add("Compose_Role_Definitions", compose(sp_schema.role_definitions()))
    s.add("Compose_Group_Definitions", compose(sp_schema.group_definitions()))

    _setup_preflight(s)
    _setup_list(s)
    _setup_fields(s)
    _setup_views(s)
    _setup_security(s)
    _safety_net(s, SETUP_STAGES)
    _report(s, "steps", "SharePoint setup", "SharePoint setup completed", "SharePoint setup FAILED",
            "Next: turn on CDP - Process Request Core, CDP Get App Configuration, CDP - Process Project Request and "
            "CDP - Retry Failed Processing (in that order), then run CDP - Run Smoke Test.",
            "Fix the failed steps above, then run CDP - Setup SharePoint List again. It only adds what is missing, so "
            "running it again is safe.")

    trigger = button_trigger({
        "text": text_input("Requester members", "Optional. Email addresses of people (or mail-enabled security groups) who may "
                                                "submit requests, separated by ; or ,. Added to CDP Intake Requesters."),
        "text_1": text_input("CDP team members", "Optional. Email addresses of the CDP team, separated by ; or ,. "
                                                 "Added to CDP Intake Reviewers (they see and manage every request)."),
        "boolean": bool_input("Apply security model", "Yes (recommended) = unique list permissions, CDP groups and permission "
                                                      "levels, item-level security. No = create the list only."),
    })
    params = F.env_parameters("cdp_SharePointSiteUrl", "cdp_SharePointListName", "cdp_TeamEmail", "cdp_AdminAlertEmail",
                              "cdp_BrandName", "cdp_HeaderTitle")
    return F.clientdata(F.connection_references("sp", "o365"), F.definition(params, trigger, s.actions))


def _setup_preflight(s: Seq) -> None:
    low = "int(string(coalesce(body('Http_Get_Web')?['EffectiveBasePermissions']?['Low'], '0')))"

    def has_right(name: str) -> str:
        word, divisor = sp_schema.bit_location(name)
        assert word == "Low", name
        return f"equals(mod(div({low}, {divisor}), 2), 1)"

    pre = Seq("setup/pre")
    pre.add("Http_Get_Web", sp_http(SITE, "GET", "_api/web?$select=Title,Url,EffectiveBasePermissions", A))
    web_ok = pre.sub("webok")
    web_ok.add("Compose_Rights", compose({"manageLists": E(has_right("ManageLists")), "createGroups": E(has_right("CreateGroups")),
                                          "managePermissions": E(has_right("ManagePermissions"))}))
    R = "outputs('Compose_Rights')"
    security = cfg("applySecurity")
    rights_ok = web_ok.sub("rightsok")
    rights_ok.add("Http_Get_Current_User", sp_http(SITE, "GET", "_api/web/currentuser?$select=Id,LoginName,Email,Title", A))
    log(rights_ok, "Log_Site_Access", "Site access", I("coalesce(body('Http_Get_Web')?['Title'], '')"), "Passed", I(
        "concat('Connected as ', coalesce(body('Http_Get_Current_User')?['Email'], body('Http_Get_Current_User')?['Title'], "
        f"'the connection account'), if({security}, ', which can manage lists, groups and permissions here.', ', which can manage lists here.'))"))
    rights_bad = web_ok.sub("rightsbad")
    log(rights_bad, "Log_Site_Rights_Missing", "Site access", I(cfg("siteUrl")), "Failed", I(
        "concat('The SharePoint connection account is missing these rights on the site: ', "
        f"if({R}?['manageLists'], '', 'Manage Lists; '), "
        f"if(and({security}, not({R}?['createGroups'])), 'Create Groups; ', ''), "
        f"if(and({security}, not({R}?['managePermissions'])), 'Manage Permissions; ', ''), "
        "'Make that account an owner of the site (Settings > Site permissions), or bind the CDP Intake - SharePoint connection "
        "reference to a site owner''s connection, then run this flow again.')"))
    _stop(rights_bad, "Set_varStop_Rights")
    web_ok.add("Condition_Rights_Ok", condition(E(
        f"and({R}?['manageLists'], or(not({security}), and({R}?['createGroups'], {R}?['managePermissions'])))"), rights_ok, rights_bad))
    web_bad = pre.sub("webbad")
    log(web_bad, "Log_Site_Unreachable", "Site access", I(cfg("siteUrl")), "Failed", I(
        "concat('Cannot open the site with the SharePoint connection: ', " + F.sp_error("Http_Get_Web") +
        ", '. Check CDP SharePoint Site URL and that the connection account can open the site.')"))
    _stop(web_bad, "Set_varStop_Site_Unreachable")
    pre.add("Condition_Web_Ok", condition(E(status_200("Http_Get_Web")), web_ok, web_bad), after=ra(("Http_Get_Web", ANY)))
    site = s.sub("site")
    guarded(site, "Preflight", pre, "Site access", I(cfg("siteUrl")), stop=True)
    nosite = s.sub("nosite")
    log(nosite, "Log_Site_Missing", "Configuration", "CDP SharePoint Site URL", "Failed",
        "The environment variable is empty or does not start with https://. Set it in Solutions > CDP Project Intake > "
        "Environment variables, then run this flow again.")
    _stop(nosite, "Set_varStop_Config")
    s.add("Condition_Site_Configured", condition(E(f"startsWith(toLower({cfg('siteUrl')}), 'https://')"), site, nosite))

    listvar = s.sub("listvar")
    log(listvar, "Log_List_Variable_Empty", "Configuration", "CDP SharePoint List Name", "Warning",
        f"The variable is empty, so this run used the standard list title {STANDARD_TITLE}. Set CDP SharePoint List Name to "
        f"{STANDARD_TITLE} (or pick the list) before turning on the other flows - they need it.")
    s.add("Condition_List_Variable_Empty", condition(E(f"not({cfg('listVariableSet')})"), listvar), after=ra(("Condition_Site_Configured", ANY)))


def _setup_list(s: Seq) -> None:
    ref = cfg("listRef")
    target = I(ref)
    L = Seq("setup/list")
    L.add("Compose_List_Filter", compose(I(
        f"if(outputs('Compose_List_Ref_Is_Id'), concat('Id eq guid''', {ref}, ''''), "
        f"concat('Title eq ''', replace({ref}, '''', ''''''), ''''))")))
    L.add("Http_Find_List", sp_http(SITE, "GET", "_api/web/lists?$select=Id,Title,BaseTemplate&$filter="
                                    + I("encodeUriComponent(outputs('Compose_List_Filter'))"), A))
    FOUND = "first(coalesce(body('Http_Find_List')?['value'], createArray()))"

    found = L.sub("found")
    custom = found.sub("custom")
    log(custom, "Log_List_Exists", "List", target, "Exists", I(f"concat('Found (list ID ', coalesce({FOUND}?['Id'], ''), ').')"))
    notcustom = found.sub("notcustom")
    log(notcustom, "Log_List_Wrong_Template", "List", target, "Failed", I(
        f"concat('A list with this name exists but is not a custom list (template ', string({FOUND}?['BaseTemplate']), '). "
        "Use a list created as Blank list / Custom List, or a different list name.')"))
    _stop(notcustom, "Set_varStop_List_Template")
    found.add("Condition_List_Is_Custom", condition(E(f"equals({FOUND}?['BaseTemplate'], 100)"), custom, notcustom))

    create = L.sub("create")
    create.add("Compose_Create_List_Body", compose({"__metadata": {"type": "SP.List"}, "Title": target, "BaseTemplate": 100,
                                                    "Description": sp_schema.list_settings()["Description"]}))
    create.add("Http_Create_List", sp_post_verbose(SITE, "_api/web/lists", E("string(outputs('Compose_Create_List_Body'))"), A))
    made = create.sub("made")
    log(made, "Log_List_Created", "List", target, "Created", "Created as a custom list.")
    notmade = create.sub("notmade")
    log(notmade, "Log_List_Create_Failed", "List", target, "Failed", I("concat('Could not create the list: ', " + F.sp_error("Http_Create_List") + ")"))
    _stop(notmade, "Set_varStop_List_Create")
    create.add("Condition_List_Created", condition(E(ok("Http_Create_List")), made, notmade), after=ra(("Http_Create_List", ANY)))
    byid = L.sub("byid")
    log(byid, "Log_List_Id_Not_Found", "List", target, "Failed",
        f"CDP SharePoint List Name holds a list ID that does not exist on this site. Set it to the list title {STANDARD_TITLE} "
        "(this flow then creates the list) or pick an existing list, then run this flow again.")
    _stop(byid, "Set_varStop_List_Id")
    missing = L.sub("missing")
    missing.add("Condition_Can_Create_List", condition(E("not(outputs('Compose_List_Ref_Is_Id'))"), create, byid))

    readable = L.sub("readable")
    readable.add("Condition_List_Found", condition(E("not(empty(coalesce(body('Http_Find_List')?['value'], createArray())))"), found, missing))
    unreadable = L.sub("unreadable")
    log(unreadable, "Log_List_Unreadable", "List", target, "Failed", I("concat('Cannot read the site''s lists: ', " + F.sp_error("Http_Find_List") + ")"))
    _stop(unreadable, "Set_varStop_List_Read")
    L.add("Condition_Lists_Readable", condition(E(status_200("Http_Find_List")), readable, unreadable), after=ra(("Http_Find_List", ANY)))

    settings = sp_schema.list_settings()
    settings_text = ("Attachments " + ("on" if settings["EnableAttachments"] else "off")
                     + "; versioning " + (f"on ({settings['MajorVersionLimit']} versions)" if settings.get("MajorVersionLimit") else
                                          ("on" if settings["EnableVersioning"] else "off"))
                     + "; folders " + ("on" if settings["EnableFolderCreation"] else "off") + "; description set.")
    ready = L.sub("ready")
    ready.add("Http_Set_List_Settings", sp_merge(SITE, I(LIST_API), E("string(outputs('Compose_List_Settings'))"), A))
    set_ok = ready.sub("settingsok")
    log(set_ok, "Log_List_Settings", "List settings", target, "Updated", settings_text)
    set_bad = ready.sub("settingsbad")
    log(set_bad, "Log_List_Settings_Failed", "List settings", target, "Warning", I(
        "concat('Could not apply the list settings: ', " + F.sp_error("Http_Set_List_Settings")
        + ", '. Set them by hand: " + settings_text + "')"))
    ready.add("Condition_List_Settings_Ok", condition(E(ok("Http_Set_List_Settings")), set_ok, set_bad), after=ra(("Http_Set_List_Settings", ANY)))
    ready.add("Http_Read_List", sp_http(SITE, "GET", I(LIST_API) + "?$select=Id,Title,RootFolder/ServerRelativeUrl&$expand=RootFolder", A))
    ready.add("Set_varListUrl", set_var("varListUrl", I(
        f"concat(uriScheme({cfg('siteUrl')}), '://', uriHost({cfg('siteUrl')}), coalesce(body('Http_Read_List')?['RootFolder']?['ServerRelativeUrl'], ''))")))
    title_warn = ready.sub("titlewarn")
    log(title_warn, "Log_List_Title_Not_Standard", "List", I("coalesce(body('Http_Read_List')?['Title'], '')"), "Warning",
        f"The canvas app expects its SharePoint data source to be named {STANDARD_TITLE}. With a different list title, use the "
        "standard title or rename the data source in Power Apps Studio.")
    ready.add("Condition_List_Title_Standard", condition(E(
        f"not(equals(base64(coalesce(body('Http_Read_List')?['Title'], '')), base64({lit(STANDARD_TITLE)})))"), title_warn))
    L.add("Condition_List_Ready", condition(E("not(variables('varStop'))"), ready))

    stage = s.sub("liststage")
    guarded(stage, "List", L, "List", target, stop=True)
    s.add("Condition_List_Stage", condition(E("not(variables('varStop'))"), stage), after=ra(("Condition_List_Variable_Empty", ANY)))


def _setup_fields(s: Seq) -> None:
    FI = "items('For_Each_Field')"
    name = f"{FI}?['name']"
    by_name = I(LIST_API) + "/fields?$select=Id,InternalName,TypeAsString,Indexed,EnforceUniqueValues&$filter=" + I(odata_eq("InternalName", name))
    fe = Seq("setup/field")
    fe.add("Http_Find_Field", sp_http(SITE, "GET", by_name, A))
    FOUND = "first(coalesce(body('Http_Find_Field')?['value'], createArray()))"
    # One value describes the column's situation; flat conditions act on it (keeps nesting shallow).
    fe.add("Compose_Field_Situation", compose(I(
        f"if(not({status_200('Http_Find_Field')}), 'unreadable', "
        f"if(empty(coalesce(body('Http_Find_Field')?['value'], createArray())), if(equals({FI}?['builtIn'], true), 'builtin-missing', 'missing'), "
        f"if(equals({FOUND}?['TypeAsString'], {FI}?['type']), 'present', 'type-conflict')))")), after=ra(("Http_Find_Field", ANY)))
    SIT = "outputs('Compose_Field_Situation')"

    create = fe.sub("create")
    create.add("Compose_Create_Field_Body", compose({"parameters": {
        "__metadata": {"type": "SP.XmlSchemaFieldCreationInformation"},
        "SchemaXml": E(f"{FI}?['xml']"),
        "Options": sp_schema.ADD_FIELD_INTERNAL_NAME_HINT}}))
    create.add("Http_Create_Field", sp_post_verbose(SITE, I(LIST_API) + "/fields/createfieldasxml", E("string(outputs('Compose_Create_Field_Body'))"), A))
    made = create.sub("made")
    log(made, "Log_Field_Created", "Column", I(name), "Created", I(f"concat({FI}?['type'], ' column ''', {FI}?['displayName'], '''.')"))
    notmade = create.sub("notmade")
    final = notmade.sub("final")
    log(final, "Log_Field_Create_Failed", "Column", I(name), "Failed", I("concat('Could not create the column: ', " + F.sp_error("Http_Create_Field") + ")"))
    notmade.add("Condition_Field_No_Fallback", condition(E(f"empty({FI}?['xmlPlain'])"), final))
    create.add("Condition_Field_Created", condition(E(ok("Http_Create_Field")), made, notmade), after=ra(("Http_Create_Field", ANY)))
    fe.add("Condition_Field_Missing", condition(E(f"equals({SIT}, 'missing')"), create))

    # Fallback: create the column without index/uniqueness; the reconcile step below adds them.
    plain = fe.sub("plain")
    plain.add("Compose_Create_Field_Plain_Body", compose({"parameters": {
        "__metadata": {"type": "SP.XmlSchemaFieldCreationInformation"},
        "SchemaXml": E(f"{FI}?['xmlPlain']"),
        "Options": sp_schema.ADD_FIELD_INTERNAL_NAME_HINT}}))
    plain.add("Http_Create_Field_Plain", sp_post_verbose(SITE, I(LIST_API) + "/fields/createfieldasxml",
                                                         E("string(outputs('Compose_Create_Field_Plain_Body'))"), A))
    pmade = plain.sub("made")
    log(pmade, "Log_Field_Created_Plain", "Column", I(name), "Created", I(
        f"concat({FI}?['type'], ' column ''', {FI}?['displayName'], ''' (created first, index and uniqueness applied next; the combined request was refused: ', "
        + F.sp_error("Http_Create_Field") + ", ').')"))
    pnotmade = plain.sub("notmade")
    log(pnotmade, "Log_Field_Create_Plain_Failed", "Column", I(name), "Failed", I(
        "concat('Could not create the column: ', " + F.sp_error("Http_Create_Field_Plain") + ", ' (first attempt: ', " + F.sp_error("Http_Create_Field") + ", ').')"))
    plain.add("Condition_Field_Created_Plain", condition(E(ok("Http_Create_Field_Plain")), pmade, pnotmade), after=ra(("Http_Create_Field_Plain", ANY)))
    fe.add("Condition_Field_Retry_Plain", condition(E(
        f"and(equals({SIT}, 'missing'), equals(actions('Http_Create_Field')?['status'], 'Failed'), not(empty({FI}?['xmlPlain'])))"), plain))
    for key, situation, status, detail in (
            ("Present", "present", "Exists", I(f"concat(coalesce({FOUND}?['TypeAsString'], ''), ' column, already present.')")),
            ("Type_Conflict", "type-conflict", "Failed", I(
                f"concat('A column with this internal name exists with type ', coalesce({FOUND}?['TypeAsString'], ''), ' (expected ', {FI}?['type'], '). "
                "Rename or remove that column, then run this flow again.')")),
            ("Builtin_Missing", "builtin-missing", "Failed", "This built-in column is missing, so the list was not created as a custom list."),
            ("Unreadable", "unreadable", "Failed", I("concat('Could not read the list''s columns: ', " + F.sp_error("Http_Find_Field") + ")"))):
        branch = fe.sub(key.lower())
        log(branch, f"Log_Field_{key}", "Column", I(name), status, detail)
        fe.add(f"Condition_Field_{key}", condition(E(f"equals({SIT}, {lit(situation)})"), branch))

    # Reconcile what matters for integrity and performance (index, uniqueness) and the built-in Title
    # column's display name/length, on the column as it exists now (created or pre-existing).
    fe.add("Http_Get_Field_State", sp_http(SITE, "GET", by_name, A))
    STATE = "first(coalesce(body('Http_Get_Field_State')?['value'], createArray()))"
    by_id = I(LIST_API) + "/fields(guid'" + I(f"{STATE}?['Id']") + "')"
    usable = fe.sub("usable")
    bi = usable.sub("builtin")
    bi.add("Http_Update_Builtin_Field", sp_merge(SITE, by_id, E(f"string({FI}?['builtInUpdate'])"), A))
    bi_ok = bi.sub("builtinok")
    max_length = f"{FI}?['builtInUpdate']?['MaxLength']"
    log(bi_ok, "Log_Builtin_Field_Updated", "Column", I(name), "Updated", I(
        f"concat('Display name ''', {FI}?['displayName'], '''', if({has_value(max_length)}, "
        f"concat(', maximum length ', string({max_length})), ''), '.')"))
    bi_bad = bi.sub("builtinbad")
    log(bi_bad, "Log_Builtin_Field_Failed", "Column", I(name), "Warning", I(
        "concat('Could not rename the built-in column: ', " + F.sp_error("Http_Update_Builtin_Field")
        + f", '. Rename it to ''', {FI}?['displayName'], ''' in List settings.')"))
    bi.add("Condition_Builtin_Field_Updated", condition(E(ok("Http_Update_Builtin_Field")), bi_ok, bi_bad), after=ra(("Http_Update_Builtin_Field", ANY)))
    usable.add("Condition_Builtin_Field", condition(E(f"equals({FI}?['builtIn'], true)"), bi))
    for key, prop, label, wanted in (("Index", "Indexed", "indexed", "indexed"), ("Unique", "EnforceUniqueValues", "enforces unique values", "unique")):
        b = usable.sub(key.lower())
        b.add(f"Http_Set_Field_{key}", sp_merge(SITE, by_id, '{"' + prop + '":true}', A))
        b_ok = b.sub(key.lower() + "ok")
        log(b_ok, f"Log_Field_{key}_Set", "Column", I(name), "Updated", f"Now {label}.")
        b_bad = b.sub(key.lower() + "bad")
        log(b_bad, f"Log_Field_{key}_Failed", "Column", I(name), "Failed", I(
            f"concat('Could not set {prop}: ', " + F.sp_error(f"Http_Set_Field_{key}") + ")"))
        b.add(f"Condition_Field_{key}_Set", condition(E(ok(f"Http_Set_Field_{key}")), b_ok, b_bad), after=ra((f"Http_Set_Field_{key}", ANY)))
        usable.add(f"Condition_Field_Needs_{key}", condition(E(
            f"and(equals({FI}?[{lit(wanted)}], true), not(equals({STATE}?[{lit(prop)}], true)))"), b))
    fe.add("Condition_Field_Usable", condition(E(
        f"and({status_200('Http_Get_Field_State')}, equals({STATE}?['TypeAsString'], {FI}?['type']))"), usable),
        after=ra(("Http_Get_Field_State", ANY)))

    body = Seq("setup/fields")
    body.add("For_Each_Field", foreach(E("outputs('Compose_Field_Definitions')"), fe))
    stage = s.sub("fieldstage")
    guarded(stage, "Fields", body, "Column", "All columns")
    s.add("Condition_Field_Stage", condition(E("not(variables('varStop'))"), stage), after=ra(("Condition_List_Stage", ANY)))


def _setup_views(s: Seq) -> None:
    VI = "items('For_Each_View')"
    ve = Seq("setup/view")
    exists = ve.sub("exists")
    log(exists, "Log_View_Exists", "View", I(f"{VI}?['title']"), "Exists", "Already present (not modified).")
    create = ve.sub("create")
    create.add("Compose_Create_View_Body", compose({"parameters": {
        "__metadata": {"type": "SP.ViewCreationInformation"},
        "Title": E(f"{VI}?['title']"),
        "ViewFields": {"__metadata": {"type": "Collection(Edm.String)"}, "results": E(f"{VI}?['fields']")},
        "Query": E(f"{VI}?['query']"),
        "RowLimit": E(f"{VI}?['rowLimit']"),
        "Paged": E(f"{VI}?['paged']"),
        "PersonalView": False,
        "SetAsDefaultView": E(f"{VI}?['setAsDefault']"),
        "ViewTypeKind": 1}}))
    create.add("Http_Create_View", sp_post_verbose(SITE, I(LIST_API) + "/views/add", E("string(outputs('Compose_Create_View_Body'))"), A))
    made = create.sub("made")
    log(made, "Log_View_Created", "View", I(f"{VI}?['title']"), "Created", I(
        f"concat(string(length({VI}?['fields'])), ' columns', if(equals({VI}?['setAsDefault'], true), ', default view', ''), '.')"))
    notmade = create.sub("notmade")
    log(notmade, "Log_View_Create_Failed", "View", I(f"{VI}?['title']"), "Failed", I("concat('Could not create the view: ', " + F.sp_error("Http_Create_View") + ")"))
    create.add("Condition_View_Created", condition(E(ok("Http_Create_View")), made, notmade), after=ra(("Http_Create_View", ANY)))
    ve.add("Condition_View_Exists", condition(E(f"contains(body('Select_View_Titles'), {VI}?['title'])"), exists, create))

    vs = Seq("setup/views")
    vs.add("Http_Get_Views", sp_http(SITE, "GET", I(LIST_API) + "/views?$select=Title", A))
    readable = vs.sub("readable")
    readable.add("Select_View_Titles", select(E("coalesce(body('Http_Get_Views')?['value'], createArray())"), E("item()?['Title']")))
    readable.add("For_Each_View", foreach(E("outputs('Compose_View_Definitions')"), ve))
    unreadable = vs.sub("unreadable")
    log(unreadable, "Log_Views_Unreadable", "View", "All views", "Failed", I("concat('Could not read the list''s views: ', " + F.sp_error("Http_Get_Views") + ")"))
    vs.add("Condition_Views_Readable", condition(E(status_200("Http_Get_Views")), readable, unreadable), after=ra(("Http_Get_Views", ANY)))
    stage = s.sub("viewstage")
    guarded(stage, "Views", vs, "View", "All views")
    s.add("Condition_View_Stage", condition(E("not(variables('varStop'))"), stage), after=ra(("Condition_Field_Stage", ANY)))


def _setup_security(s: Seq) -> None:
    sec = s.sub("security")
    groups = {g["key"]: g for g in sp_schema.group_definitions()}

    # -- 1. permission levels --------------------------------------------------------------------
    RI = "items('For_Each_Role_Definition')"
    re_ = Seq("setup/role")
    re_.add("Filter_Existing_Role", query(E("coalesce(body('Http_Get_Role_Definitions')?['value'], createArray())"),
                                          E(f"equals(item()?['Name'], {RI}?['name'])")))
    create = re_.sub("create")
    create.add("Compose_Create_Role_Body", compose({
        "__metadata": {"type": "SP.RoleDefinition"}, "Name": E(f"{RI}?['name']"), "Description": E(f"{RI}?['description']"),
        "Order": E(f"{RI}?['order']"),
        "BasePermissions": {"__metadata": {"type": "SP.BasePermissions"}, "High": E(f"{RI}?['high']"), "Low": E(f"{RI}?['low']")}}))
    create.add("Http_Create_Role", sp_post_verbose(SITE, "_api/web/roledefinitions", E("string(outputs('Compose_Create_Role_Body'))"), A))
    made = create.sub("made")
    log(made, "Log_Role_Created", "Permission level", I(f"{RI}?['name']"), "Created", I(f"concat('Rights: ', join({RI}?['permissions'], ', '), '.')"))
    notmade = create.sub("notmade")
    log(notmade, "Log_Role_Create_Failed", "Permission level", I(f"{RI}?['name']"), "Failed", I(
        "concat('Could not create the permission level: ', " + F.sp_error("Http_Create_Role") + ")"))
    create.add("Condition_Role_Created", condition(E(ok("Http_Create_Role")), made, notmade), after=ra(("Http_Create_Role", ANY)))
    check = re_.sub("check")
    existing = "first(body('Filter_Existing_Role'))"
    check.add("Compose_Existing_Role_Masks", compose({
        "high": E(f"int(string(coalesce({existing}?['BasePermissions']?['High'], '0')))"),
        "low": E(f"int(string(coalesce({existing}?['BasePermissions']?['Low'], '0')))")}))
    M = "outputs('Compose_Existing_Role_Masks')"
    check.add("Select_Role_Checks", select(E(f"{RI}?['checks']"), {
        "permission": E("item()?['permission']"),
        "ok": E(f"equals(equals(mod(div(if(equals(item()?['word'], 'High'), {M}?['high'], {M}?['low']), item()?['divisor']), 2), 1), item()?['required'])")}))
    check.add("Filter_Role_Problems", query(E("body('Select_Role_Checks')"), E("not(equals(item()?['ok'], true))")))
    check.add("Select_Role_Problem_Names", select(E("body('Filter_Role_Problems')"), E("item()?['permission']")))
    good = check.sub("good")
    log(good, "Log_Role_Exists", "Permission level", I(f"{RI}?['name']"), "Exists", "Present with the required rights (not modified).")
    bad = check.sub("bad")
    log(bad, "Log_Role_Differs", "Permission level", I(f"{RI}?['name']"), "Failed", I(
        "concat('A permission level with this name already exists with different rights (check: ', join(body('Select_Role_Problem_Names'), ', '), "
        "'). Correct it in Site settings > Site permissions > Permission Levels, or delete it so this flow recreates it, then run this flow again.')"))
    check.add("Condition_Role_Rights_Ok", condition(E("empty(body('Filter_Role_Problems'))"), good, bad))
    re_.add("Condition_Role_Missing", condition(E("empty(body('Filter_Existing_Role'))"), create, check))

    roles = Seq("setup/roles")
    roles.add("Http_Get_Role_Definitions", sp_http(SITE, "GET", "_api/web/roledefinitions?$select=Id,Name,BasePermissions", A))
    roles_ok = roles.sub("ok")
    roles_ok.add("For_Each_Role_Definition", foreach(E("outputs('Compose_Role_Definitions')"), re_))
    roles_bad = roles.sub("bad")
    log(roles_bad, "Log_Roles_Unreadable", "Permission level", "All", "Failed", I(
        "concat('Could not read the site''s permission levels: ', " + F.sp_error("Http_Get_Role_Definitions") + ")"))
    roles.add("Condition_Roles_Readable", condition(E(status_200("Http_Get_Role_Definitions")), roles_ok, roles_bad),
              after=ra(("Http_Get_Role_Definitions", ANY)))
    last = guarded(sec, "Permission_Levels", roles, "Permission level", "All")

    # -- 2. groups ---------------------------------------------------------------------------------
    GI = "items('For_Each_Group')"
    ge = Seq("setup/group")
    ge.add("Http_Find_Group", sp_http(SITE, "GET", "_api/web/sitegroups?$select=Id,Title&$filter=" + I(odata_eq("Title", f"{GI}?['title']")), A))
    gcreate = ge.sub("create")
    gcreate.add("Compose_Create_Group_Body", compose({"__metadata": {"type": "SP.Group"}, "Title": E(f"{GI}?['title']"),
                                                      "Description": E(f"{GI}?['description']")}))
    gcreate.add("Http_Create_Group", sp_post_verbose(SITE, "_api/web/sitegroups", E("string(outputs('Compose_Create_Group_Body'))"), A))
    gmade = gcreate.sub("made")
    log(gmade, "Log_Group_Created", "Group", I(f"{GI}?['title']"), "Created", I(f"{GI}?['description']"))
    gnotmade = gcreate.sub("notmade")
    log(gnotmade, "Log_Group_Create_Failed", "Group", I(f"{GI}?['title']"), "Failed", I("concat('Could not create the group: ', " + F.sp_error("Http_Create_Group") + ")"))
    gcreate.add("Condition_Group_Created", condition(E(ok("Http_Create_Group")), gmade, gnotmade), after=ra(("Http_Create_Group", ANY)))
    gexists = ge.sub("exists")
    log(gexists, "Log_Group_Exists", "Group", I(f"{GI}?['title']"), "Exists", "Already present.")
    greadable = ge.sub("readable")
    greadable.add("Condition_Group_Missing", condition(E("empty(coalesce(body('Http_Find_Group')?['value'], createArray()))"), gcreate, gexists))
    gunreadable = ge.sub("unreadable")
    log(gunreadable, "Log_Group_Unreadable", "Group", I(f"{GI}?['title']"), "Failed", I("concat('Could not read the site''s groups: ', " + F.sp_error("Http_Find_Group") + ")"))
    ge.add("Condition_Groups_Readable", condition(E(status_200("Http_Find_Group")), greadable, gunreadable), after=ra(("Http_Find_Group", ANY)))
    g = Seq("setup/groups")
    g.add("For_Each_Group", foreach(E("outputs('Compose_Group_Definitions')"), ge))
    last = guarded(sec, "Groups", g, "Group", "All", after=ra((last, AFTER_CATCH)))

    # -- 3. unique list permissions + grants --------------------------------------------------------
    p = Seq("setup/perm")
    p.add("Http_Get_List_Inheritance", sp_http(SITE, "GET", I(LIST_API) + "?$select=HasUniqueRoleAssignments", A))
    brk = p.sub("break")
    brk.add("Http_Break_List_Inheritance", sp_http(SITE, "POST", I(LIST_API) + "/breakroleinheritance(copyRoleAssignments=true,clearSubscopes=false)", A))
    log(brk, "Log_Inheritance_Broken", "List permissions", "Inheritance", "Updated",
        "The list now has its own permissions (existing site assignments were copied, so owners keep access).")
    unique = p.sub("unique")
    log(unique, "Log_Inheritance_Already_Unique", "List permissions", "Inheritance", "Exists", "The list already has its own permissions.")
    p.add("Condition_List_Inherits", condition(E("not(equals(body('Http_Get_List_Inheritance')?['HasUniqueRoleAssignments'], true))"), brk, unique))
    p.add("Http_Get_Role_Ids", sp_http(SITE, "GET", "_api/web/roledefinitions?$select=Id,Name", A))
    GG = "items('For_Each_Group_Grant')"
    gg = Seq("setup/grant")
    gg.add("Http_Find_Grant_Group", sp_http(SITE, "GET", "_api/web/sitegroups?$select=Id,Title&$filter=" + I(odata_eq("Title", f"{GG}?['title']")), A))
    gg.add("Filter_Grant_Role", query(E("coalesce(body('Http_Get_Role_Ids')?['value'], createArray())"), E(f"equals(item()?['Name'], {GG}?['role'])")),
           after=ra(("Http_Find_Grant_Group", ANY)))
    gid = "first(coalesce(body('Http_Find_Grant_Group')?['value'], createArray()))?['Id']"
    rid = "first(body('Filter_Grant_Role'))?['Id']"
    can = gg.sub("can")
    can.add("Http_Grant_Group_Role", sp_http(SITE, "POST", I(LIST_API) + "/roleassignments/addroleassignment(principalid=" + I(gid)
                                             + ",roledefid=" + I(rid) + ")", A))
    granted = can.sub("granted")
    log(granted, "Log_Grant_Done", "List permissions", I(f"{GG}?['title']"), "Updated", I(f"concat('Has ''', {GG}?['role'], ''' on the list.')"))
    notgranted = can.sub("notgranted")
    log(notgranted, "Log_Grant_Failed", "List permissions", I(f"{GG}?['title']"), "Failed", I(
        f"concat('Could not grant ''', {GG}?['role'], ''': ', " + F.sp_error("Http_Grant_Group_Role") + ")"))
    can.add("Condition_Grant_Done", condition(E(ok("Http_Grant_Group_Role")), granted, notgranted), after=ra(("Http_Grant_Group_Role", ANY)))
    cannot = gg.sub("cannot")
    log(cannot, "Log_Grant_Impossible", "List permissions", I(f"{GG}?['title']"), "Failed", I(
        f"concat('Cannot grant ''', {GG}?['role'], ''': the group or the permission level is missing (see the rows above).')"))
    gg.add("Condition_Grant_Possible", condition(E(f"and({has_value(gid)}, {has_value(rid)})"), can, cannot))
    p.add("For_Each_Group_Grant", foreach(E("outputs('Compose_Group_Definitions')"), gg), after=ra(("Http_Get_Role_Ids", ANY)))
    last = guarded(sec, "List_Permissions", p, "List permissions", "Grants", after=ra((last, AFTER_CATCH)))

    automation = groups["automation"]["title"]
    am = Seq("setup/automation")
    am.add("Compose_Add_Automation_Body", compose({"__metadata": {"type": "SP.User"}, "LoginName": I("coalesce(body('Http_Get_Current_User')?['LoginName'], '')")}))
    am.add("Http_Add_Automation_Member", sp_post_verbose(SITE, f"_api/web/sitegroups/getbyname('{odata_name(automation)}')/users",
                                                         E("string(outputs('Compose_Add_Automation_Body'))"), A))
    added = am.sub("ok")
    log(added, "Log_Automation_Member", "Group member", automation, "Updated", I(
        "concat('The flows'' connection account (', coalesce(body('Http_Get_Current_User')?['Email'], body('Http_Get_Current_User')?['Title'], ''), ') is a member.')"))
    notadded = am.sub("bad")
    log(notadded, "Log_Automation_Member_Failed", "Group member", automation, "Failed", I(
        "concat('Could not add the flows'' connection account: ', " + F.sp_error("Http_Add_Automation_Member") + ")"))
    am.add("Condition_Automation_Member_Added", condition(E(ok("Http_Add_Automation_Member")), added, notadded),
           after=ra(("Http_Add_Automation_Member", ANY)))
    last = guarded(sec, "Automation_Member", am, "Group member", automation, after=ra((last, AFTER_CATCH)))

    # -- 4. remove the site's broad groups from the list (least privilege) --------------------------
    rv = Seq("setup/revoke")
    rv.add("Http_Get_Associated_Groups", sp_http(SITE, "GET", "_api/web?$select=AssociatedMemberGroup/Id,AssociatedMemberGroup/Title,"
                                                 "AssociatedVisitorGroup/Id,AssociatedVisitorGroup/Title&$expand=AssociatedMemberGroup,AssociatedVisitorGroup", A))
    rv.add("Http_Get_List_Role_Assignments", sp_http(SITE, "GET", I(LIST_API) + "/roleassignments?$select=PrincipalId,RoleDefinitionBindings/Id,"
                                                     "RoleDefinitionBindings/Name,RoleDefinitionBindings/RoleTypeKind&$expand=RoleDefinitionBindings", A))
    previous = "Http_Get_List_Role_Assignments"
    for key, prop in (("Members", "AssociatedMemberGroup"), ("Visitors", "AssociatedVisitorGroup")):
        gid_k = f"body('Http_Get_Associated_Groups')?[{lit(prop)}]?['Id']"
        gtitle = f"coalesce(body('Http_Get_Associated_Groups')?[{lit(prop)}]?['Title'], {lit(key)})"
        present = rv.sub(key.lower())
        present.add(f"Filter_{key}_Assignment", query(E("coalesce(body('Http_Get_List_Role_Assignments')?['value'], createArray())"),
                                                      E(f"equals(item()?['PrincipalId'], {gid_k})")))
        present.add(f"Filter_{key}_Removable", query(E(f"coalesce(first(body('Filter_{key}_Assignment'))?['RoleDefinitionBindings'], createArray())"),
                                                     E("not(equals(item()?['RoleTypeKind'], 1))")))
        present.add(f"Select_{key}_Removable_Names", select(E(f"body('Filter_{key}_Removable')"), E("item()?['Name']")))
        remove = present.sub("remove")
        BI = f"items('For_Each_{key}_Binding')"
        each = remove.sub("each")
        each.add(f"Http_Remove_{key}_Binding", sp_http(SITE, "POST", I(LIST_API) + "/roleassignments/removeroleassignment(principalid="
                                                       + I(gid_k) + ",roledefid=" + I(f"{BI}?['Id']") + ")", A))
        remove.add(f"For_Each_{key}_Binding", foreach(E(f"body('Filter_{key}_Removable')"), each))
        log(remove, f"Log_{key}_Removed", "List permissions", I(gtitle), "Updated", I(
            f"concat('Removed ', join(body('Select_{key}_Removable_Names'), ', '), ' from the list. Site {key.lower()} now need a CDP group to use it.')"))
        none = present.sub("none")
        log(none, f"Log_{key}_No_Access", "List permissions", I(gtitle), "Exists", "No access to the list.")
        present.add(f"Condition_{key}_Have_Access", condition(E(f"not(empty(body('Filter_{key}_Removable')))"), remove, none))
        absent = rv.sub(key.lower() + "absent")
        log(absent, f"Log_{key}_Absent", "List permissions", f"Site {key.lower()} group", "Skipped", f"The site has no associated {key.lower()} group.")
        # Succeeded only: an unexpected failure must stop the scope so its catch reports it.
        rv.add(f"Condition_{key}_Group_Present", condition(E(has_value(gid_k)), present, absent), after=ra(previous))
        previous = f"Condition_{key}_Group_Present"
    last = guarded(sec, "Remove_Site_Groups", rv, "List permissions", "Site Members/Visitors", after=ra((last, AFTER_CATCH)), status="Warning")

    # -- 5. item-level security ---------------------------------------------------------------------
    ils = sp_schema.item_security()
    il = Seq("setup/ils")
    il.add("Http_Set_Item_Level_Security", sp_merge(SITE, I(LIST_API), E("string(outputs('Compose_Item_Level_Security'))"), A))
    ils_ok = il.sub("ok")
    log(ils_ok, "Log_Item_Level_Security", "List permissions", "Item-level security", "Updated",
        f"Requesters read and edit only the items they created (ReadSecurity={ils['ReadSecurity']}, WriteSecurity={ils['WriteSecurity']}). "
        "The CDP team and the flows see every item.")
    ils_bad = il.sub("bad")
    log(ils_bad, "Log_Item_Level_Security_Failed", "List permissions", "Item-level security", "Failed", I(
        "concat('Could not set item-level security: ', " + F.sp_error("Http_Set_Item_Level_Security")
        + ", '. Set it in List settings > Advanced settings: Read access = Read items that were created by the user; "
        "Create and Edit access = Create items and edit items that were created by the user.')"))
    il.add("Condition_Item_Level_Security_Set", condition(E(ok("Http_Set_Item_Level_Security")), ils_ok, ils_bad),
           after=ra(("Http_Set_Item_Level_Security", ANY)))
    last = guarded(sec, "Item_Level_Security", il, "List permissions", "Item-level security", after=ra((last, AFTER_CATCH)))

    # -- 6. members from the run inputs --------------------------------------------------------------
    for key, cfg_key, gkey in (("Requester", "requesters", "requesters"), ("Reviewer", "reviewers", "reviewers")):
        gtitle = groups[gkey]["title"]
        MI = f"items('For_Each_{key}')"
        mb = Seq(f"setup/{key.lower()}s")
        mb.add(f"Filter_{key}_Entries", query(E(f"split(replace({cfg(cfg_key)}, ',', ';'), ';')"), E("not(empty(trim(item())))")))
        body = mb.sub("each")
        tr = body.sub("try")
        tr.add(f"Compose_Ensure_{key}_Body", compose({"logonName": I(f"trim({MI})")}))
        tr.add(f"Http_Ensure_{key}", sp_post_verbose(SITE, "_api/web/ensureuser", E(f"string(outputs('Compose_Ensure_{key}_Body'))"), A))
        tr.add(f"Compose_Add_{key}_Body", compose({"__metadata": {"type": "SP.User"}, "LoginName": I(f"coalesce(body('Http_Ensure_{key}')?['LoginName'], '')")}))
        tr.add(f"Http_Add_{key}", sp_post_verbose(SITE, f"_api/web/sitegroups/getbyname('{odata_name(gtitle)}')/users",
                                                  E(f"string(outputs('Compose_Add_{key}_Body'))"), A))
        log(tr, f"Log_{key}_Added", "Group member", I(f"trim({MI})"), "Updated", f"Member of {gtitle}.")
        body.add(f"Scope_Add_{key}", scope(tr))
        ca = body.sub("catch")
        ca.add(f"Filter_{key}_Failures", query(E(f"result('Scope_Add_{key}')"), E("equals(item()?['status'], 'Failed')")))
        log(ca, f"Log_{key}_Failed", "Group member", I(f"trim({MI})"), "Failed", I(
            f"concat('Could not add to {gtitle}: ', " + F.failure_message(f"Filter_{key}_Failures")
            + ", '. Check the address, or add the person in Site settings > People and groups.')"))
        body.add(f"Scope_Add_{key}_Catch", scope(ca), after=ra((f"Scope_Add_{key}", FAILED)))
        mb.add(f"For_Each_{key}", foreach(E(f"body('Filter_{key}_Entries')"), body))
        last = guarded(sec, f"{key}_Members", mb, "Group member", gtitle, after=ra((last, AFTER_CATCH)))

    off = s.sub("securityoff")
    log(off, "Log_Security_Skipped", "List permissions", "Security model", "Warning",
        "Not applied (Apply security model = No). The list inherits the site's permissions, so every site member can read and "
        "change every request. Run this flow again with Apply security model = Yes before real use.")
    s.add("Condition_Security_Stage", condition(E(f"and(not(variables('varStop')), {cfg('applySecurity')})"), sec, off),
          after=ra(("Condition_View_Stage", ANY)))


# ------------------------------------------------------------------------------ smoke test flow


SMOKE_STAGES = ["Condition_Config_Valid", "Condition_Can_Save", "Condition_Entry_Saved"]


def smoke_test_flow() -> dict:
    s = Seq("smoke")
    for name, vtype, value in (("varLog", "array", []), ("varStop", "boolean", False), ("varItemId", "integer", 0),
                               ("varItem", "object", {}), ("varPolls", "integer", 0), ("varListUrl", "string", "")):
        s.add(f"Initialize_{name}", init_var(name, vtype, value))
    s.add("Compose_Config", compose({
        "siteUrl": I(f"trim(coalesce({F.P('cdp_SharePointSiteUrl')}, ''))"),
        "listRef": I(f"trim(coalesce({F.P('cdp_SharePointListName')}, ''))"),
        "teamEmail": I(f"trim(coalesce({F.P('cdp_TeamEmail')}, ''))"),
        "adminEmail": I(f"trim(coalesce({F.P('cdp_AdminAlertEmail')}, ''))"),
        "timeZone": I(f"trim(coalesce({F.P('cdp_BusinessTimeZone')}, 'India Standard Time'))"),
        "brandName": I(f"trim(coalesce({F.P('cdp_BrandName')}, 'CDP'))"),
        "headerTitle": I(f"trim(coalesce({F.P('cdp_HeaderTitle')}, 'CDP Project Intake'))"),
        "lockdown": E(f"equals(toLower(trim(coalesce({F.P('cdp_ItemLockdownEnabled')}, 'true'))), 'true')"),
        "keepItem": E("equals(triggerBody()?['boolean'], true)"),
    }))
    s.add("Compose_List_Api", compose(I(F.list_api(cfg("listRef")))))

    # -- configuration ---------------------------------------------------------------------------------
    bad = s.sub("badconfig")
    log(bad, "Log_Config_Invalid", "Configuration", "Environment variables", "Failed", I(
        "concat("
        f"if(startsWith(toLower({cfg('siteUrl')}), 'https://'), '', 'CDP SharePoint Site URL is missing or not https. '), "
        f"if(empty({cfg('listRef')}), 'CDP SharePoint List Name is empty (set it to {STANDARD_TITLE}). ', ''), "
        f"if(contains({cfg('teamEmail')}, '@'), '', 'CDP Team Email is missing. '), "
        "'Set the values in Solutions > CDP Project Intake > Environment variables, turn the flows off and on, then run this test again.')"))
    _stop(bad, "Set_varStop_Config")
    s.add("Condition_Config_Valid", condition(E(
        f"and(startsWith(toLower({cfg('siteUrl')}), 'https://'), not(empty({cfg('listRef')})), contains({cfg('teamEmail')}, '@'))"), None, bad))

    # -- 1. save a test entry in the list the app writes to --------------------------------------------
    c = Seq("smoke/create")
    c.add("Http_Get_Connection_User", sp_http(SITE, "GET", "_api/web/currentuser?$select=Id,Email,LoginName,Title", A))
    me = "body('Http_Get_Connection_User')"
    c.add("Http_Get_Test_List", sp_http(SITE, "GET", I(LIST_API) + "?$select=Title,RootFolder/ServerRelativeUrl&$expand=RootFolder", A))
    c.add("Set_varListUrl", set_var("varListUrl", I(
        f"concat(uriScheme({cfg('siteUrl')}), '://', uriHost({cfg('siteUrl')}), coalesce(body('Http_Get_Test_List')?['RootFolder']?['ServerRelativeUrl'], ''))")))
    c.add("Compose_Test_Item", compose({
        "Title": I(f"concat('[SMOKE TEST] ', {cfg('brandName')}, ' Intake ', utcNow('yyyy-MM-dd HH:mm'), ' UTC')"),
        "Description": "Automated end-to-end test entry created by the CDP - Run Smoke Test flow. It checks that entries are saved to "
                       "this list, receive a ticket number and trigger both emails. It is removed automatically when every check passes.",
        "RequesterEmail": I(f"if(empty(coalesce({me}?['Email'], '')), last(split(coalesce({me}?['LoginName'], ''), '|')), {me}?['Email'])"),
        "SubmissionDate": I("utcNow()"),
        "ExpectedGoLiveDate": I("formatDateTime(addDays(utcNow(), 30), 'yyyy-MM-dd')"),
    }))
    c.add("Http_Create_Test_Item", sp_http(SITE, "POST", I(LIST_API) + "/items", A, body=E("string(outputs('Compose_Test_Item'))")))
    c.add("Set_varItemId", set_var("varItemId", E("int(body('Http_Create_Test_Item')?['Id'])")))
    log(c, "Log_Test_Item_Saved", "Entry saved to the SharePoint list", I("concat('Item ', string(variables('varItemId')))"), "Passed", I(
        f"concat('Saved by ', coalesce({me}?['Email'], {me}?['Title'], 'the connection account'), ' in ', variables('varListUrl'), '.')"))
    gate = s.sub("gate")
    gate.add("Scope_Save_Test_Entry", scope(c))
    cc = gate.sub("catch")
    cc.add("Filter_Create_Failures", query(E("result('Scope_Save_Test_Entry')"), E("equals(item()?['status'], 'Failed')")))
    log(cc, "Log_Test_Item_Failed", "Entry saved to the SharePoint list", I(cfg("listRef")), "Failed", I(
        "concat('Could not save a test entry: ', " + F.failure_message("Filter_Create_Failures")
        + ", '. Run CDP - Setup SharePoint List first, and check CDP SharePoint Site URL / List Name and the connection account''s access.')"))
    _stop(cc, "Set_varStop_Create")
    gate.add("Scope_Save_Test_Entry_Catch", scope(cc), after=ra(("Scope_Save_Test_Entry", FAILED)))
    s.add("Condition_Can_Save", condition(E("not(variables('varStop'))"), gate), after=ra(("Condition_Config_Valid", ANY)))

    # -- 2. wait for the production flows ----------------------------------------------------------------
    V = "variables('varItem')"
    fps = f"coalesce({V}?['FlowProcessingStatus'], 'Pending')"
    done = (f"or(equals({fps}, 'Failed'), and(equals({fps}, 'Processed'), "
            f"not(equals(coalesce({V}?['NotificationStatus'], 'Pending'), 'Pending')), "
            f"not(equals(coalesce({V}?['ItemSecurityStatus'], 'Pending'), 'Pending'))))")
    w = Seq("smoke/wait")
    loop = w.sub("poll")
    loop.add("Delay_Between_Checks", delay(SMOKE_POLL_SECONDS))
    loop.add("Increment_varPolls", increment_var("varPolls"))
    loop.add("Http_Get_Test_Item", sp_http(SITE, "GET", I(LIST_API) + "/items(" + I("variables('varItemId')") + ")?$select=Id,Title,TicketNumber,Created,"
                                           "FlowProcessingStatus,NotificationStatus,TeamNotifiedOn,RequesterNotifiedOn,ItemSecurityStatus,"
                                           "ProcessingAttempts,FlowError,RequesterEmail,RequestedById,AuthorId", A))
    upd = loop.sub("read")
    upd.add("Set_varItem", set_var("varItem", E("body('Http_Get_Test_Item')")))
    loop.add("Condition_Test_Item_Read", condition(E(status_200("Http_Get_Test_Item")), upd), after=ra(("Http_Get_Test_Item", ANY)))
    w.add("Until_Processed", until(E(done), loop, count=SMOKE_MAX_POLLS, timeout="PT30M"))

    # -- 3. checks ---------------------------------------------------------------------------------------
    minutes = f"string(div(add(mul(variables('varPolls'), {SMOKE_POLL_SECONDS}), 59), 60))"
    ticket = f"trim(coalesce({V}?['TicketNumber'], ''))"
    flow_error = truncate(f"coalesce({V}?['FlowError'], '')", 600)
    # Runs after the loop whatever its outcome: a loop that never saw the item processed still
    # produces checks, and those checks fail - so nothing is hidden.
    w.add("Compose_Expected_Ticket", compose(I(
        f"concat('CDP-', convertTimeZone(coalesce({V}?['Created'], '2000-01-01T00:00:00Z'), 'UTC', {cfg('timeZone')}, 'yyMMddHHmmss'), "
        "'-', formatNumber(variables('varItemId'), '000000'))")), after=ra(("Until_Processed", ANY)))
    expected = "outputs('Compose_Expected_Ticket')"
    sent_to_me = f"coalesce(body('Http_Get_Connection_User')?['Email'], {V}?['RequesterEmail'], 'the connection account')"
    requested_by = f"{V}?['RequestedById']"           # an integer: never pass it to empty()
    requester_ok = f"and({has_value(requested_by)}, equals({requested_by}, {V}?['AuthorId']))"
    checks = [
        ("Request processed by the flows", f"equals({fps}, 'Processed')",
         f"if(equals({fps}, 'Processed'), concat('FlowProcessingStatus = Processed after about ', {minutes}, ' minute(s).'), "
         f"if(equals({fps}, 'Failed'), concat('FlowProcessingStatus = Failed. Flow Error: ', {flow_error}), "
         f"concat('Still ', {fps}, ' after about ', {minutes}, ' minutes. Check that CDP - Process Request Core and "
         "CDP - Process Project Request are turned on, then look at their run history.')))"),
        ("Ticket number issued", f"equals(base64({ticket}), base64({expected}))",
         f"if(empty({ticket}), 'No ticket number was saved.', if(equals(base64({ticket}), base64({expected})), concat('Ticket ', {ticket}, '.'), "
         f"concat('Ticket ', {ticket}, ' does not match the expected ', {expected}, '.')))"),
        ("Email to the CDP team", f"not(empty({V}?['TeamNotifiedOn']))",
         f"if(empty({V}?['TeamNotifiedOn']), concat('Not sent. ', {flow_error}), concat('Sent to ', {cfg('teamEmail')}, ' at ', "
         f"string({V}?['TeamNotifiedOn']), ' (UTC). Look for [', {cfg('brandName')}, '] New Project Request in that inbox.'))"),
        ("Confirmation email to the requester", f"not(empty({V}?['RequesterNotifiedOn']))",
         f"if(empty({V}?['RequesterNotifiedOn']), concat('Not sent. ', {flow_error}), concat('Sent to ', {sent_to_me}, ' at ', "
         f"string({V}?['RequesterNotifiedOn']), ' (UTC).'))"),
        ("Notification status recorded", f"equals({V}?['NotificationStatus'], 'Sent')",
         f"concat('NotificationStatus = ', coalesce({V}?['NotificationStatus'], 'Pending'), '.')"),
        ("Item permissions", f"if({cfg('lockdown')}, equals({V}?['ItemSecurityStatus'], 'Restricted'), equals({V}?['ItemSecurityStatus'], 'Not Applicable'))",
         f"concat('ItemSecurityStatus = ', coalesce({V}?['ItemSecurityStatus'], 'Pending'), if({cfg('lockdown')}, "
         "' (expected Restricted: the requester keeps Read access only).', ' (expected Not Applicable: item lockdown is turned off).'))"),
        ("Requester recorded from the signed-in identity", requester_ok,
         f"if({requester_ok}, 'Requested By = the account that created the entry.', 'Requested By was not set to the creator.')"),
    ]
    w.add("Compose_Check_Results", compose([
        {"step": label, "target": I("concat('Item ', string(variables('varItemId')))"), "status": I(f"if({cond}, 'Passed', 'Failed')"),
         "detail": I(detail)} for label, cond, detail in checks]))
    rec = w.sub("record")
    rec.add("Append_Check_Result", append_array("varLog", E("items('For_Each_Check_Result')")))
    w.add("For_Each_Check_Result", foreach(E("outputs('Compose_Check_Results')"), rec))

    # -- 4. remove the entry when everything passed (kept for diagnosis otherwise) -------------------------
    w.add("Filter_Failed_Checks", query(E("outputs('Compose_Check_Results')"), E("equals(item()?['status'], 'Failed')")))
    rm = w.sub("remove")
    rm.add("Http_Recycle_Test_Item", sp_http(SITE, "POST", I(LIST_API) + "/items(" + I("variables('varItemId')") + ")/recycle()", A))
    rm_ok = rm.sub("removed")
    log(rm_ok, "Log_Test_Item_Removed", "Clean-up", I("concat('Item ', string(variables('varItemId')))"), "Info",
        "Test entry moved to the site recycle bin. Its ticket number is not reused.")
    rm_bad = rm.sub("notremoved")
    log(rm_bad, "Log_Test_Item_Not_Removed", "Clean-up", I("concat('Item ', string(variables('varItemId')))"), "Warning", I(
        "concat('Could not remove the test entry (deleting needs owner rights): ', " + F.sp_error("Http_Recycle_Test_Item")
        + ", '. Delete it from the list by hand.')"))
    rm.add("Condition_Test_Item_Removed", condition(E(ok("Http_Recycle_Test_Item")), rm_ok, rm_bad), after=ra(("Http_Recycle_Test_Item", ANY)))
    keep = w.sub("keep")
    log(keep, "Log_Test_Item_Kept", "Clean-up", I("concat('Item ', string(variables('varItemId')))"), "Info", I(
        "if(empty(body('Filter_Failed_Checks')), 'Test entry kept, as requested (Keep the test item = Yes).', "
        "'Test entry kept for diagnosis: open it in the list and read its Flow Error column.')"))
    w.add("Condition_Remove_Test_Item", condition(E(f"and(not({cfg('keepItem')}), empty(body('Filter_Failed_Checks')))"), rm, keep))
    stage = s.sub("waitstage")
    guarded(stage, "Wait_And_Check", w, "Smoke test", I("concat('Item ', string(variables('varItemId')))"))
    s.add("Condition_Entry_Saved", condition(E("not(variables('varStop'))"), stage), after=ra(("Condition_Can_Save", ANY)))

    _safety_net(s, SMOKE_STAGES)
    _report(s, "checks", "Smoke test", "Smoke test passed: entries are saved, processed and emailed", "Smoke test FAILED",
            "The backend works end to end. Next: build or open the app, share it with the people who will use it, and submit one "
            "request from the app.",
            "Read the failed checks above. Most failures are a flow that is turned off, a connection that needs to be fixed, or a "
            "missing setup step - see Documentation/Troubleshooting.md.")

    trigger = button_trigger({
        "boolean": bool_input("Keep the test item", "Optional. Yes = keep the test entry in the list after a successful test "
                                                    "(it is always kept when a check fails)."),
    })
    params = F.env_parameters("cdp_SharePointSiteUrl", "cdp_SharePointListName", "cdp_TeamEmail", "cdp_AdminAlertEmail",
                              "cdp_BusinessTimeZone", "cdp_BrandName", "cdp_HeaderTitle", "cdp_ItemLockdownEnabled")
    return F.clientdata(F.connection_references("sp", "o365"), F.definition(params, trigger, s.actions))
