"""Static validation + expression tests for the generated CDP Project Intake cloud flows.

    python tools/validate_flows.py [--json Tests/Results/flow-validation.json]

Part 1 - static checks on Solution/src/Workflows/*.json (structure, references, limits, auth).
Part 2 - executes the SHIPPED expressions (extracted from the flow JSON, not re-typed) with
         tools/wdl.py against test vectors: ticket generation, ticket validity/idempotency,
         identity normalisation, HTML encoding, list addressing, configuration errors and
         retry candidate selection.
Exit code 0 when every check passes.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sp_schema  # noqa: E402
import wdl  # noqa: E402
from flows import ENV_VARS, FLOWS, MAX_ATTEMPTS, param_name  # noqa: E402

DEPLOY_FLOWS = {"CDP - Setup SharePoint List", "CDP - Run Smoke Test"}
# Property names that hold numbers in SharePoint / flow outputs. WDL's empty() fails on numbers.
NUMERIC_KEY = re.compile(r"(Id|ID|Count|Length|Attempts|statusCode|BaseTemplate|RoleTypeKind|Order|divisor|rowLimit)$")

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / "Solution" / "src" / "Workflows"
VECTORS = ROOT / "PowerAutomate" / "Expressions" / "ticket-test-vectors.json"

LIMITS = {"actions": 500, "nesting": 8, "expression_chars": 8192, "definition_bytes": 1_048_576}
CONNECTOR_API = {"shared_sharepointonline": "/providers/Microsoft.PowerApps/apis/shared_sharepointonline",
                 "shared_office365": "/providers/Microsoft.PowerApps/apis/shared_office365"}
REF_FUNCS = {"outputs", "body", "actions", "result"}


class Report:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def check(self, area: str, name: str, ok: bool, detail: str = "") -> bool:
        self.rows.append({"area": area, "check": name, "passed": bool(ok), "detail": detail})
        return ok

    @property
    def failed(self) -> list[dict]:
        return [r for r in self.rows if not r["passed"]]


# --------------------------------------------------------------------------- definition walking


def walk(actions: dict, container: str = "", loops: tuple = (), depth: int = 1):
    for name, act in actions.items():
        yield {"name": name, "action": act, "container": container, "loops": loops, "depth": depth}
        t = act.get("type")
        inner_loops = loops + (name,) if t in ("Foreach", "Until") else loops
        if "actions" in act:
            yield from walk(act["actions"], name, inner_loops, depth + 1)
        if t == "If":
            yield from walk(act.get("else", {}).get("actions", {}), name + ":else", inner_loops, depth + 1)


def strings(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("actions", "else"):
                continue
            yield from strings(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from strings(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        yield path, obj


def load_flows() -> dict[str, dict]:
    out = {}
    for f in FLOWS:
        p = WORKFLOWS / f"{f['file']}-{f['id'].upper()}.json"
        out[f["name"]] = {"meta": f, "path": p, "doc": json.loads(p.read_text(encoding="utf-8")), "bytes": p.stat().st_size}
    return out


# --------------------------------------------------------------------------- static checks


def static_checks(rep: Report, flows: dict[str, dict]) -> None:
    ids = {f["meta"]["id"].lower(): f for f in flows.values()}
    for fname, f in flows.items():
        doc = f["doc"]
        area = f"static:{fname}"
        props = doc.get("properties", {})
        d = props.get("definition", {})
        rep.check(area, "has definition, schema and one trigger",
                  bool(d.get("$schema", "").endswith("workflowdefinition.json#")) and len(d.get("triggers", {})) == 1 and isinstance(d.get("actions"), dict))
        trig_name, trig = next(iter(d.get("triggers", {}).items()))
        trig_kind = trig.get("kind")
        nodes = list(walk(d["actions"]))
        by_name: dict[str, dict] = {}
        dupes = []
        for n in nodes:
            if n["name"] in by_name:
                dupes.append(n["name"])
            by_name[n["name"]] = n
        rep.check(area, "action names unique", not dupes, ", ".join(dupes))
        rep.check(area, f"action count <= {LIMITS['actions']}", len(nodes) <= LIMITS["actions"], f"{len(nodes)} actions")
        deepest = max((n["depth"] for n in nodes), default=0)
        rep.check(area, f"nesting depth <= {LIMITS['nesting']}", deepest <= LIMITS["nesting"], f"depth {deepest}")
        rep.check(area, "definition size < 1 MB", f["bytes"] < LIMITS["definition_bytes"], f"{f['bytes']:,} bytes")

        # runAfter targets must be siblings in the same container
        siblings: dict[str, set] = {}
        for n in nodes:
            siblings.setdefault(n["container"], set()).add(n["name"])
        bad_ra = [f"{n['name']} -> {t}" for n in nodes for t in n["action"].get("runAfter", {}) if t not in siblings[n["container"]]]
        rep.check(area, "runAfter references siblings only", not bad_ra, "; ".join(bad_ra))

        # variables
        declared = {v["name"] for n in nodes if n["action"].get("type") == "InitializeVariable" for v in n["action"]["inputs"]["variables"]}
        nested_init = [n["name"] for n in nodes if n["action"].get("type") == "InitializeVariable" and n["container"]]
        rep.check(area, "variables initialised at top level", not nested_init, ", ".join(nested_init))
        self_ref = [n["name"] for n in nodes if n["action"].get("type") == "SetVariable"
                    and f"variables('{n['action']['inputs']['name']}')" in json.dumps(n["action"]["inputs"].get("value"))]
        rep.check(area, "Set variable never references itself", not self_ref, ", ".join(self_ref))
        term_in_loop = [n["name"] for n in nodes if n["action"].get("type") == "Terminate" and n["loops"]]
        rep.check(area, "Terminate not inside loops", not term_in_loop, ", ".join(term_in_loop))

        # connectors and authentication
        conn_refs = props.get("connectionReferences", {})
        auth_expected = json.dumps({"type": "Raw", "value": "@json(decodeBase64(triggerOutputs().headers['X-MS-APIM-Tokens']))['$ConnectionKey']"}) \
            if trig_kind == "Button" else json.dumps("@parameters('$authentication')")
        conn_problems = []
        for n in nodes + [{"name": trig_name, "action": trig, "container": "", "loops": ()}]:
            a = n["action"]
            if a.get("type") != "OpenApiConnection":
                continue
            host = a["inputs"]["host"]
            cn = host.get("connectionName")
            if cn not in conn_refs:
                conn_problems.append(f"{n['name']}: connection '{cn}' not in connectionReferences")
            elif CONNECTOR_API.get(conn_refs[cn]["api"]["name"]) != host.get("apiId"):
                conn_problems.append(f"{n['name']}: apiId mismatch")
            if json.dumps(a["inputs"].get("authentication")) != auth_expected and n["name"] != trig_name:
                conn_problems.append(f"{n['name']}: unexpected authentication for a {trig_kind or trig.get('type')} trigger")
        rep.check(area, "connector actions wired to connection references with correct auth", not conn_problems, "; ".join(conn_problems))
        for cn, ref in conn_refs.items():
            rep.check(area, f"connection reference {cn} is embedded and named with the cdp_ prefix",
                      ref.get("runtimeSource") == "embedded" and ref["connection"]["connectionReferenceLogicalName"].startswith("cdp_"))

        # environment-variable parameters
        params = d.get("parameters", {})
        env_problems = []
        for pname, pdef in params.items():
            if pname.startswith("$"):
                continue
            schema = pdef.get("metadata", {}).get("schemaName")
            if schema not in ENV_VARS or param_name(schema) != pname:
                env_problems.append(pname)
        rep.check(area, "parameters map to solution environment variables", not env_problems, ", ".join(env_problems))

        # responses / child-flow calls
        responses = [n["name"] for n in nodes if n["action"].get("type") == "Response"]
        if responses:
            rep.check(area, "Response actions only in Power Apps/manual-trigger flows", trig_kind in ("Button", "PowerApp", "PowerAppV2"), trig_kind or "")
        for n in nodes:
            if n["action"].get("type") == "Workflow":
                target = n["action"]["inputs"]["host"]["workflowReferenceName"]
                tf = ids.get(target)
                ok = tf is not None and next(iter(tf["doc"]["properties"]["definition"]["triggers"].values())).get("kind") == "Button" \
                    and any(x["action"].get("type") == "Response" for x in walk(tf["doc"]["properties"]["definition"]["actions"]))
                rep.check(area, f"{n['name']} calls a child flow in this solution that responds", ok, target)

        # expressions
        parse_errors, unknown_fn, ref_errors, long_expr, numeric_empty = [], set(), [], [], []
        all_items = [(n, p, s) for n in nodes for p, s in strings(n["action"])]
        all_items += [({"name": trig_name, "action": trig, "container": "", "loops": ()}, p, s) for p, s in strings(trig)]
        for n, path, s in all_items:
            if "{{" in s or "<!--" in s:
                ref_errors.append(f"{n['name']}{path}: leftover template placeholder or comment")
            for expr in wdl.expressions_in(s):
                if len(expr) > LIMITS["expression_chars"]:
                    long_expr.append(f"{n['name']}{path} ({len(expr)} chars)")
                try:
                    tree = wdl.parse(expr)
                except wdl.WdlSyntaxError as exc:
                    parse_errors.append(f"{n['name']}{path}: {exc}")
                    continue
                for call in wdl.walk_calls(tree):
                    fn = call.value
                    if fn not in wdl.KNOWN_FUNCTIONS:
                        unknown_fn.add(fn)
                    if fn == "empty" and call.args and call.args[0].kind == "index" and call.args[0].args[0].kind == "lit":
                        key = str(call.args[0].args[0].value)
                        if NUMERIC_KEY.search(key):
                            numeric_empty.append(f"{n['name']}: empty(...['{key}'])")
                    arg = call.args[0].value if call.args and call.args[0].kind == "lit" else None
                    if fn in REF_FUNCS:
                        tgt = by_name.get(arg)
                        if tgt is None:
                            ref_errors.append(f"{n['name']}: {fn}('{arg}') unknown action")
                        elif fn != "result" and tgt["loops"] and not set(tgt["loops"]).issubset(set(n["loops"]) | {n["name"]}):
                            ref_errors.append(f"{n['name']}: {fn}('{arg}') reaches into loop {tgt['loops'][-1]}")
                        if fn == "result" and tgt is not None and tgt["action"].get("type") not in ("Scope", "Foreach", "Until"):
                            ref_errors.append(f"{n['name']}: result('{arg}') must target a scope or loop")
                    elif fn == "variables" and arg not in declared:
                        ref_errors.append(f"{n['name']}: variables('{arg}') not initialised")
                    elif fn == "parameters" and arg not in params:
                        ref_errors.append(f"{n['name']}: parameters('{arg}') not defined")
                    elif fn == "items" and (arg not in n["loops"] + (n["name"],) or by_name.get(arg, {}).get("action", {}).get("type") != "Foreach"):
                        ref_errors.append(f"{n['name']}: items('{arg}') outside that Foreach")
                    elif fn == "item" and not (n["loops"] or n["action"].get("type") in ("Query", "Select", "Foreach")):
                        ref_errors.append(f"{n['name']}: item() outside a loop/Query/Select")
        rep.check(area, "every expression parses", not parse_errors, "; ".join(parse_errors[:5]))
        rep.check(area, "only documented WDL functions are used", not unknown_fn, ", ".join(sorted(unknown_fn)))
        rep.check(area, "all action/variable/parameter/loop references resolve", not ref_errors, "; ".join(ref_errors[:8]))
        rep.check(area, f"no expression exceeds {LIMITS['expression_chars']} characters", not long_expr, "; ".join(long_expr))
        rep.check(area, "empty() is never applied to a numeric field (it fails on integers; test for null instead)",
                  not numeric_empty, "; ".join(numeric_empty[:6]))

        if fname in DEPLOY_FLOWS:
            # A step that runs after another step FAILED could hide that failure. Inside the stages of
            # the deployment flows only HTTP results may be handled that way (their outcome is checked
            # and logged); anything else must fail its scope so the scope's catch logs a Failed row.
            hidden = []
            for n in nodes:
                if not n["container"]:
                    continue   # top-level stages are covered by the final stage-outcome check
                for pred, statuses in n["action"].get("runAfter", {}).items():
                    if "Failed" not in statuses:
                        continue
                    ptype = by_name[pred]["action"].get("type")
                    is_catch = n["action"].get("type") == "Scope" and n["name"].endswith("_Catch") and set(statuses) <= {"Failed", "TimedOut"}
                    if ptype not in ("OpenApiConnection", "Until") and not is_catch:
                        hidden.append(f"{n['name']} after {pred} ({ptype})")
            rep.check(area, "failures are handled only after HTTP actions, or by catch scopes", not hidden, "; ".join(hidden))
            stages = [x for x in nodes if not x["container"] and x["action"].get("type") == "If" and x["name"].startswith("Condition_")
                      and x["name"] not in ("Condition_Send_Report", "Condition_Any_Failed", "Condition_Stages_Failed")]
            outcome = json.dumps(by_name.get("Compose_Stage_Outcomes", {}).get("action", {}).get("inputs", ""))
            unchecked = [x["name"] for x in stages if f"actions('{x['name']}')" not in outcome]
            rep.check(area, "every top-level stage is in the final stage-outcome check", not unchecked, ", ".join(unchecked))
            unlogged = [n["name"] for n in nodes if n["action"].get("type") == "Scope" and n["name"].endswith("_Catch")
                        and not any(x["action"].get("type") == "AppendToArrayVariable" for x in walk(n["action"]["actions"]))]
            rep.check(area, "every catch scope logs a report row", not unlogged, ", ".join(unlogged))


# --------------------------------------------------------------------------- expression tests


def action(flow_doc: dict, name: str) -> dict:
    for n in walk(flow_doc["properties"]["definition"]["actions"]):
        if n["name"] == name:
            return n["action"]
    raise KeyError(name)


def run_compose(ev: wdl.Evaluator, flow_doc: dict, name: str):
    value = ev.eval_value(action(flow_doc, name)["inputs"])
    ev.ctx.outputs[name] = value
    return value


def core_context(core_doc: dict, overrides: dict | None = None) -> wdl.Evaluator:
    params = {}
    sample = {"cdp_SharePointSiteUrl": "https://contoso.sharepoint.com/sites/CDPIntake", "cdp_SharePointListName": "CDP_Project_Intake",
              "cdp_TeamEmail": "cdp-team@contoso.com", "cdp_BusinessTimeZone": "India Standard Time", "cdp_BrandName": "CDP",
              "cdp_HeaderTitle": "CDP Project Intake", "cdp_PrimaryColor": "#155EEF", "cdp_SupportEmail": "cdp-support@contoso.com",
              "cdp_AdminAlertEmail": "cdp-admins@contoso.com", "cdp_ItemLockdownEnabled": "true"}
    sample.update(overrides or {})
    for schema, val in sample.items():
        params[param_name(schema)] = val
    ctx = wdl.Context(parameters=params, variables={"varItemId": 125, "varFlowErrorLog": "", "varTicket": "", "varItemUrl": "",
                                                    "varRequesterUpn": "", "varFatal": "", "varNotifyErrors": ""})
    ev = wdl.Evaluator(ctx)
    run_compose(ev, core_doc, "Compose_Config")
    run_compose(ev, core_doc, "Compose_List_Api")
    return ev


TICKET_CHAIN = ["Compose_Padded_Id", "Compose_Expected_Ticket", "Compose_Existing_Ticket", "Compose_Ticket_Valid",
                "Compose_Decision", "Compose_Final_Ticket", "Compose_Requester_Upn"]


def process_item(core_doc: dict, item: dict, tz: str = "India Standard Time") -> dict:
    ev = core_context(core_doc, {"cdp_BusinessTimeZone": tz})
    ev.ctx.outputs["Http_Get_Item"] = {"body": item, "headers": {"ETag": '"3"'}, "statusCode": 200}
    out = {n: run_compose(ev, core_doc, n) for n in TICKET_CHAIN}
    ev.ctx.variables["varFlowErrorLog"] = item.get("FlowError") or ""
    for n in ("Compose_Integrity_Notes", "Compose_Update_Base", "Compose_Update_With_Status", "Compose_Integrity_Log", "Compose_Update_Body"):
        out[n] = run_compose(ev, core_doc, n)
    out["etag_header"] = ev.eval_value(action(core_doc, "Http_Merge_Item")["inputs"]["parameters"]["parameters/headers"]["IF-MATCH"])
    out["merge_body"] = json.loads(ev.eval_value(action(core_doc, "Http_Merge_Item")["inputs"]["parameters"]["parameters/body"]))
    return out


def base_item(**kw) -> dict:
    item = {"Id": 125, "Title": "Sales data mart", "Description": "Line 1", "TicketNumber": None, "Status": "Submitted",
            "FlowProcessingStatus": "Pending", "Created": "2026-12-13T06:24:30Z", "AuthorId": 12,
            "Author": {"Title": "Asha Rao", "EMail": "asha.rao@contoso.com", "Name": "i:0#.f|membership|asha.rao@contoso.com"},
            "RequesterEmail": "asha.rao@contoso.com", "ExpectedGoLiveDate": "2027-03-31T18:30:00Z", "ProcessingAttempts": 0, "FlowError": None}
    item.update(kw)
    return item


def expression_tests(rep: Report, flows: dict[str, dict]) -> None:
    core = flows["CDP - Process Request Core"]["doc"]
    area = "expressions"

    # 1. ticket vectors (same file as the PowerShell reference implementation)
    vectors = json.loads(VECTORS.read_text(encoding="utf-8-sig"))["vectors"]
    for v in vectors:
        out = process_item(core, base_item(Id=v["itemId"], Created=v["createdUtc"]), tz=v["timeZone"])
        rep.check(area, f"ticket vector {v['name']}", out["Compose_Final_Ticket"] == v["expected"] and out["Compose_Decision"] == "Issue",
                  f"got {out['Compose_Final_Ticket']} expected {v['expected']}")

    # 2. idempotency / integrity decisions
    cases = [
        ("blank ticket -> Issue", None, 125, "Issue", "CDP-261213115430-000125"),
        ("whitespace -> Issue", "   ", 125, "Issue", "CDP-261213115430-000125"),
        ("own ticket -> Preserve", "CDP-261213115430-000125", 125, "Preserve", "CDP-261213115430-000125"),
        ("ticket from another tz config -> Preserve", "CDP-261213012430-000125", 125, "Preserve", "CDP-261213012430-000125"),
        ("7-digit id own ticket -> Preserve", "CDP-261213115430-1234567", 1234567, "Preserve", "CDP-261213115430-1234567"),
        ("another item's ticket -> Replace", "CDP-261213115430-000126", 125, "Replace", "CDP-261213115430-000125"),
        ("truncated suffix -> Replace", "CDP-261213115430-234567", 1234567, "Replace", "CDP-261213115430-1234567"),
        ("non-digit timestamp -> Replace", "CDP-26121311543X-000125", 125, "Replace", "CDP-261213115430-000125"),
        ("lower-case prefix -> Replace", "cdp-261213115430-000125", 125, "Replace", "CDP-261213115430-000125"),
        ("free text -> Replace", "VIP-PRIORITY", 125, "Replace", "CDP-261213115430-000125"),
        ("short value -> Replace", "CDP-1", 125, "Replace", "CDP-261213115430-000125"),
    ]
    for label, existing, item_id, decision, final in cases:
        out = process_item(core, base_item(Id=item_id, TicketNumber=existing))
        ok = out["Compose_Decision"] == decision and out["Compose_Final_Ticket"] == final
        rep.check(area, f"decision: {label}", ok, f"decision={out['Compose_Decision']} final={out['Compose_Final_Ticket']}")

    # 3. update body semantics
    issue = process_item(core, base_item())
    mb = issue["merge_body"]
    rep.check(area, "first processing sets ticket, Processed, Submitted, server time and attempt 1",
              mb["TicketNumber"] == "CDP-261213115430-000125" and mb["FlowProcessingStatus"] == "Processed" and mb["Status"] == "Submitted"
              and mb["SubmissionDate"] == "2026-12-13T06:24:30Z" and mb["ProcessingAttempts"] == 1 and mb["RequestedById"] == 12 and "FlowError" not in mb,
              json.dumps(mb))
    rep.check(area, "update uses the ETag from the read (optimistic concurrency)", issue["etag_header"] == '"3"', issue["etag_header"])
    keep = process_item(core, base_item(TicketNumber="CDP-261213115430-000125", Status="In Progress", ProcessingAttempts=2))
    rep.check(area, "retry preserves ticket AND the CDP team's status", keep["merge_body"]["TicketNumber"] == "CDP-261213115430-000125"
              and "Status" not in keep["merge_body"] and keep["merge_body"]["ProcessingAttempts"] == 3, json.dumps(keep["merge_body"]))
    spoof = process_item(core, base_item(RequesterEmail="ceo@contoso.com"))
    rep.check(area, "spoofed RequesterEmail is replaced by the authenticated creator and logged",
              spoof["merge_body"]["RequesterEmail"] == "asha.rao@contoso.com" and "IDENTITY" in spoof["merge_body"].get("FlowError", ""),
              spoof["merge_body"].get("FlowError", ""))
    forged = process_item(core, base_item(TicketNumber="CDP-999999999999-000001"))
    rep.check(area, "forged ticket is replaced and logged as an integrity warning",
              forged["merge_body"]["TicketNumber"] == "CDP-261213115430-000125" and "TICKET INTEGRITY" in forged["merge_body"].get("FlowError", ""),
              forged["merge_body"].get("FlowError", ""))
    upn_case = process_item(core, base_item(RequesterEmail="Asha.Rao@Contoso.com"))
    rep.check(area, "requester email differing only in case is not flagged", "FlowError" not in upn_case["merge_body"], json.dumps(upn_case["merge_body"]))

    # 4. list addressing (title or GUID)
    for list_ref, expected in (
        ("CDP_Project_Intake", "_api/web/lists/GetByTitle('CDP_Project_Intake')"),
        ("3f2504e0-4f89-11d3-9a0c-0305e82c3301", "_api/web/lists(guid'3f2504e0-4f89-11d3-9a0c-0305e82c3301')"),
        ("O'Brien Intake", "_api/web/lists/GetByTitle('O%27%27Brien%20Intake')"),
    ):
        ev = core_context(core, {"cdp_SharePointListName": list_ref})
        got = ev.ctx.outputs["Compose_List_Api"]
        rep.check(area, f"list API path for {list_ref!r}", got == expected, got)

    # 5. configuration validation messages
    ev = core_context(core, {"cdp_SharePointSiteUrl": "", "cdp_TeamEmail": "not-an-email"})
    cond = ev.eval_value(action(core, "Condition_Config_Values")["expression"])
    msg = ev.eval_value(action(core, "Set_varFatal_Config")["inputs"]["value"])
    rep.check(area, "invalid configuration is detected with an actionable message",
              cond is False and "Site URL" in msg and "Team Email" in msg and "List Name" not in msg, msg)
    ev = core_context(core, {"cdp_BusinessTimeZone": "Mars Standard Time"})
    try:
        run_compose(ev, core, "Compose_Time_Zone_Probe")
        tz_ok = False
    except wdl.WdlEvalError:
        tz_ok = True
    rep.check(area, "invalid business time zone fails the probe (caught as configuration error)", tz_ok)

    # 6. email content safety and formatting
    ev = core_context(core)
    evil = '<script>alert("x")</script> & \'Bobby\''
    ev.ctx.variables.update({"varItem": base_item(Title=evil, Description="Objective\r\nScope <b>all</b>", ExpectedGoLiveDate=None),
                             "varTicket": "CDP-261213115430-000125", "varRequesterUpn": "asha.rao@contoso.com",
                             "varItemUrl": "https://contoso.sharepoint.com/sites/CDPIntake/Lists/CDP_Project_Intake/DispForm.aspx?ID=125"})
    ev.ctx.outputs["Http_Get_Attachments"] = {"body": {"value": [{"FileName": "BRD <v2>.docx"}, {"FileName": "data.xlsx"}]}}
    ev.ctx.outputs["Select_Attachment_Names"] = {"body": ["BRD <v2>.docx", "data.xlsx"]}
    ev.ctx.actions["Select_Attachment_Names"] = {"status": "Succeeded"}
    att = run_compose(ev, core, "Compose_Attachment_Summary")
    data = run_compose(ev, core, "Compose_Email_Data")
    rep.check(area, "requester text is HTML-encoded in emails", "<script>" not in data["projectNameHtml"]
              and data["projectNameHtml"] == "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &#39;Bobby&#39;", data["projectNameHtml"])
    rep.check(area, "description newlines become <br> after encoding", data["descriptionHtml"] == "Objective<br>Scope &lt;b&gt;all&lt;/b&gt;", data["descriptionHtml"])
    rep.check(area, "attachment names listed and encoded", att == "BRD &lt;v2&gt;.docx, data.xlsx", att)
    rep.check(area, "missing go-live date renders safely (no exception under eager evaluation)", data["goLive"] == "Not provided", data["goLive"])
    rep.check(area, "submission date shown in the business time zone", data["submitted"] == "13 Dec 2026, 11:54 (India Standard Time)", data["submitted"])
    ev.ctx.variables["varItem"] = base_item(ExpectedGoLiveDate="2027-03-31T18:30:00Z")
    data2 = run_compose(ev, core, "Compose_Email_Data")
    rep.check(area, "date-only go-live (site midnight IST stored as UTC) renders as the intended day", data2["goLive"] == "01 Apr 2027", data2["goLive"])
    subj = ev.eval_value(action(core, "Send_Team_Email")["inputs"]["parameters"]["emailMessage/Subject"])
    rep.check(area, "CDP team subject follows the specification", subj == "[CDP] New Project Request - CDP-261213115430-000125 - Sales data mart", subj)
    rsubj = ev.eval_value(action(core, "Send_Requester_Email")["inputs"]["parameters"]["emailMessage/Subject"])
    rep.check(area, "requester subject follows the specification", rsubj == "Your CDP Project Request Has Been Submitted - CDP-261213115430-000125", rsubj)
    to = ev.eval_value(action(core, "Send_Requester_Email")["inputs"]["parameters"]["emailMessage/To"])
    rep.check(area, "requester email goes to the authenticated creator", to == "asha.rao@contoso.com", to)
    body = ev.eval_value(action(core, "Send_Team_Email")["inputs"]["parameters"]["emailMessage/Body"])
    rep.check(area, "team email body renders with ticket, link and no raw placeholders",
              "CDP-261213115430-000125" in body and "DispForm.aspx?ID=125" in body and "{{" not in body and "@{" not in body)

    # 7. notification bookkeeping
    ev.ctx.variables.update({"varTeamSent": True, "varRequesterSent": False, "varTeamSentAt": "2026-12-13T06:30:00Z", "varRequesterSentAt": "",
                             "varNotifyErrors": "Requester email failed - Send_Requester_Email: mailbox unavailable. ", "varFlowErrorLog": "older entry"})
    for n in ("Compose_Notify_Base", "Compose_Notify_With_Team", "Compose_Notify_With_Requester", "Compose_Notify_Log", "Compose_Notify_Body"):
        run_compose(ev, core, n)
    nb = ev.ctx.outputs["Compose_Notify_Body"]
    rep.check(area, "partial email failure is recorded separately without touching the ticket",
              nb.get("NotificationStatus") == "Failed" and nb.get("TeamNotifiedOn") == "2026-12-13T06:30:00Z" and "RequesterNotifiedOn" not in nb
              and "TicketNumber" not in nb and nb["FlowError"].split("\n")[1] == "older entry", json.dumps(nb))

    # 8. retry candidate selection
    retry = flows["CDP - Retry Failed Processing"]["doc"]
    ev = wdl.Evaluator(wdl.Context(parameters={param_name("cdp_SharePointSiteUrl"): "https://contoso.sharepoint.com/sites/x",
                                               param_name("cdp_SharePointListName"): "CDP_Project_Intake"}))
    for q, rows in (("Http_Query_Failed", [{"Id": 1, "ProcessingAttempts": 1}, {"Id": 2, "ProcessingAttempts": MAX_ATTEMPTS}]),
                    ("Http_Query_Stale_Pending", [{"Id": 3, "ProcessingAttempts": None}]),
                    ("Http_Query_Notification_Failed", [{"Id": 1, "ProcessingAttempts": 1}, {"Id": 4, "ProcessingAttempts": 2}]),
                    ("Http_Query_Security_Failed", []), ("Http_Query_Security_Pending", [{"Id": 5, "ProcessingAttempts": 1}])):
        ev.ctx.outputs[q] = {"body": {"value": rows}}
    allc = run_compose(ev, retry, "Compose_All_Candidates")
    where = action(retry, "Filter_Below_Max_Attempts")["inputs"]["where"]
    kept = [r for r in allc if (setattr(ev.ctx, "item", r) or ev.eval_value(where))]
    ids = []
    for r in kept:
        ev.ctx.item = r
        ids.append(ev.eval_value(action(retry, "Select_Item_Ids")["inputs"]["select"]))
    ev.ctx.outputs["Select_Item_Ids"] = {"body": ids}
    uniq = run_compose(ev, retry, "Compose_Unique_Ids")
    rep.check(area, "retry selects each eligible item once and skips items at the attempt limit", uniq == [1, 3, 4, 5], str(uniq))
    uri = ev.eval_value(action(retry, "Http_Query_Stale_Pending")["inputs"]["parameters"]["parameters/uri"].replace(
        "@{outputs('Compose_List_Api')}", "_api/web/lists/GetByTitle('CDP_Project_Intake')").replace("@{outputs('Compose_Cutoff')}", "x"))
    rep.check(area, "retry OData filter is URL-encoded", "%20eq%20%27Pending%27" in uri and " " not in uri.split("$filter=")[1], uri)


# --------------------------------------------------------------------------- deployment flow tests


def run_query(ev: wdl.Evaluator, doc: dict, name: str) -> list:
    inputs = action(doc, name)["inputs"]
    out = []
    for it in ev.eval_value(inputs["from"]):
        ev.ctx.item = it
        if ev.eval_value(inputs["where"]):
            out.append(it)
    ev.ctx.outputs[name] = {"body": out}
    return out


def run_select(ev: wdl.Evaluator, doc: dict, name: str) -> list:
    inputs = action(doc, name)["inputs"]
    out = []
    for it in ev.eval_value(inputs["from"]):
        ev.ctx.item = it
        out.append(ev.eval_value(inputs["select"]))
    ev.ctx.outputs[name] = {"body": out}
    return out


def param(doc: dict, name: str, key: str):
    return action(doc, name)["inputs"]["parameters"][key]


SETUP_SAMPLE = {"cdp_SharePointSiteUrl": "https://fabrikam.sharepoint.com/sites/DPTIntake", "cdp_SharePointListName": "CDP_Project_Intake",
                "cdp_TeamEmail": "dpt-team@fabrikam.com", "cdp_AdminAlertEmail": "dpt-admins@fabrikam.com", "cdp_BrandName": "DPT",
                "cdp_HeaderTitle": "DPT Project Intake", "cdp_BusinessTimeZone": "India Standard Time", "cdp_ItemLockdownEnabled": "true"}


def deploy_context(doc: dict, overrides: dict | None = None, trigger_body: dict | None = None) -> wdl.Evaluator:
    declared = doc["properties"]["definition"]["parameters"]
    values = dict(SETUP_SAMPLE)
    values.update(overrides or {})
    params = {param_name(k): v for k, v in values.items() if param_name(k) in declared}
    ctx = wdl.Context(parameters=params, trigger={"body": trigger_body if trigger_body is not None else {}},
                      variables={"varLog": [], "varStop": False, "varListUrl": "", "varItemId": 0, "varItem": {}, "varPolls": 0})
    ev = wdl.Evaluator(ctx)
    run_compose(ev, doc, "Compose_Config")
    run_compose(ev, doc, "Compose_List_Api")
    return ev


def setup_tests(rep: Report, flows: dict[str, dict]) -> None:
    doc = flows["CDP - Setup SharePoint List"]["doc"]
    area = "setup flow"
    for name, ok_, detail in sp_schema.self_test():
        rep.check(area, name, ok_, detail)

    # configuration and list addressing
    ev = deploy_context(doc, {"cdp_SharePointListName": ""})
    c = ev.ctx.outputs["Compose_Config"]
    rep.check(area, "empty list variable falls back to the standard title (and is reported)",
              c["listRef"] == "CDP_Project_Intake" and c["listVariableSet"] is False
              and ev.ctx.outputs["Compose_List_Api"] == "_api/web/lists/GetByTitle('CDP_Project_Intake')", json.dumps(c))
    sec = [deploy_context(doc, trigger_body=tb).ctx.outputs["Compose_Config"]["applySecurity"] for tb in ({}, {"boolean": False}, {"boolean": True})]
    rep.check(area, "security model applies unless the run input says No", sec == [True, False, True], str(sec))
    for ref, expected in (("CDP_Project_Intake", "Title eq 'CDP_Project_Intake'"), ("O'Brien Intake", "Title eq 'O''Brien Intake'"),
                          ("3f2504e0-4f89-11d3-9a0c-0305e82c3301", "Id eq guid'3f2504e0-4f89-11d3-9a0c-0305e82c3301'")):
        ev = deploy_context(doc, {"cdp_SharePointListName": ref})
        run_compose(ev, doc, "Compose_List_Ref_Is_Id")
        got = run_compose(ev, doc, "Compose_List_Filter")
        uri = ev.eval_value(param(doc, "Http_Find_List", "parameters/uri"))
        rep.check(area, f"list lookup by $filter for {ref!r} (no reliance on not-found errors)",
                  got == expected and uri.endswith("$filter=" + wdl.urllib.parse.quote(expected, safe="")), f"{got} | {uri}")

    # connection-account rights (EffectiveBasePermissions.Low arrives as a string)
    full, edit, contribute = 4294967295, sp_schema.mask(sp_schema.ROLE_SETS["Contributor"] + ["ManageLists"])[1], sp_schema.PUBLISHED_MASKS["Contributor"][1]
    for label, low, security, want_ok, must_mention in (
            ("site owner (Full Control)", str(full), True, True, []),
            ("Edit, security model on", str(edit), True, False, ["Create Groups", "Manage Permissions"]),
            ("Edit, security model off", edit, False, True, []),
            ("Contribute", str(contribute), True, False, ["Manage Lists"])):
        ev = deploy_context(doc, trigger_body={"boolean": security})
        ev.ctx.outputs["Http_Get_Web"] = {"statusCode": 200, "body": {"Title": "DPT Intake", "EffectiveBasePermissions": {"High": "432", "Low": low}}}
        run_compose(ev, doc, "Compose_Rights")
        okay = ev.eval_value(action(doc, "Condition_Rights_Ok")["expression"])
        msg = ev.eval_value(action(doc, "Log_Site_Rights_Missing")["inputs"]["value"]["detail"])
        rep.check(area, f"rights pre-check: {label}", okay is want_ok and all(m in msg for m in must_mention)
                  and ("Manage Lists" in msg) == ("Manage Lists" in must_mention), f"ok={okay} {msg}")

    # columns: definitions, request body, reconcile decisions
    defs = action(doc, "Compose_Field_Definitions")["inputs"]
    rep.check(area, "shipped column definitions equal the schema (16 columns)", defs == sp_schema.field_definitions() and len(defs) == 16)
    bad_xml = []
    for d, f in zip(defs, sp_schema.SCHEMA["fields"]):
        if d["builtIn"]:
            continue
        try:
            el = ET.fromstring(d["xml"])
            if (el.get("Name"), el.get("StaticName"), el.get("Type"), el.get("DisplayName")) != (f["internalName"], f["internalName"], f["type"], f["displayName"]):
                bad_xml.append(d["name"])
        except ET.ParseError as exc:
            bad_xml.append(f"{d['name']}: {exc}")
    rep.check(area, "every column XML is well-formed with the schema's internal name, type and display name", not bad_xml, ", ".join(bad_xml))
    title = next(d for d in defs if d["name"] == "Title")
    rep.check(area, "built-in Title becomes 'Project Name', required, max 120",
              title["builtInUpdate"] == {"Title": "Project Name", "Required": True, "MaxLength": 120}, json.dumps(title.get("builtInUpdate")))
    ev_t = deploy_context(doc)
    ev_t.ctx.items["For_Each_Field"] = title
    title_log = ev_t.eval_value(action(doc, "Log_Builtin_Field_Updated")["inputs"]["value"]["detail"])
    rep.check(area, "regression: the Title rename report line works with the numeric maximum length",
              title_log == "Display name 'Project Name', maximum length 120.", title_log)
    ticket = next(d for d in defs if d["name"] == "TicketNumber")
    ev = deploy_context(doc)
    ev.ctx.items["For_Each_Field"] = ticket
    run_compose(ev, doc, "Compose_Create_Field_Body")
    body = json.loads(ev.eval_value(param(doc, "Http_Create_Field", "parameters/body")))
    rep.check(area, "create-column request carries the exact XML with AddFieldInternalNameHint (8)",
              body["parameters"]["SchemaXml"] == ticket["xml"] and body["parameters"]["Options"] == 8
              and body["parameters"]["__metadata"]["type"] == "SP.XmlSchemaFieldCreationInformation", json.dumps(body)[:200])
    uri = ev.eval_value(param(doc, "Http_Find_Field", "parameters/uri"))
    rep.check(area, "column lookup uses $filter on InternalName", uri.endswith("$filter=InternalName%20eq%20%27TicketNumber%27"), uri)
    expected_plain = ticket["xml"].replace(' Indexed="TRUE"', "").replace(' EnforceUniqueValues="TRUE"', "")
    retry = {}
    for label, first_status in (("first attempt failed", "Failed"), ("first attempt succeeded", "Succeeded")):
        ev.ctx.outputs["Compose_Field_Situation"] = "missing"
        ev.ctx.actions["Http_Create_Field"] = {"status": first_status}
        retry[label] = ev.eval_value(action(doc, "Condition_Field_Retry_Plain")["expression"])
    ev.ctx.items["For_Each_Field"] = next(d for d in defs if d["name"] == "Description")
    ev.ctx.actions["Http_Create_Field"] = {"status": "Failed"}
    retry["unindexed column failed"] = ev.eval_value(action(doc, "Condition_Field_Retry_Plain")["expression"])
    ev.ctx.items["For_Each_Field"] = ticket
    run_compose(ev, doc, "Compose_Create_Field_Plain_Body")
    plain_body = json.loads(ev.eval_value(param(doc, "Http_Create_Field_Plain", "parameters/body")))
    rep.check(area, "if SharePoint refuses a column with its index/uniqueness, it is created without them and they are applied next",
              ticket["xmlPlain"] == expected_plain and plain_body["parameters"]["SchemaXml"] == expected_plain
              and retry == {"first attempt failed": True, "first attempt succeeded": False, "unindexed column failed": False}
              and all(d["xmlPlain"] == "" for d in defs if not d["indexed"] and not d["unique"]), json.dumps(retry))
    state = {"Id": "4f1c0d1e-0000-4000-8000-000000000001", "InternalName": "TicketNumber", "TypeAsString": "Text", "Indexed": False, "EnforceUniqueValues": False}
    ev.ctx.outputs["Http_Get_Field_State"] = {"statusCode": 200, "body": {"value": [state]}}
    decisions = [ev.eval_value(action(doc, n)["expression"]) for n in ("Condition_Field_Usable", "Condition_Field_Needs_Index", "Condition_Field_Needs_Unique")]
    state.update(Indexed=True, EnforceUniqueValues=True)
    decisions_done = [ev.eval_value(action(doc, n)["expression"]) for n in ("Condition_Field_Needs_Index", "Condition_Field_Needs_Unique")]
    merge_uri = ev.eval_value(param(doc, "Http_Set_Field_Index", "parameters/uri"))
    rep.check(area, "index then uniqueness are applied only when missing, addressed by column ID",
              decisions == [True, True, True] and decisions_done == [False, False] and merge_uri.endswith("/fields(guid'4f1c0d1e-0000-4000-8000-000000000001')"),
              f"{decisions} {decisions_done} {merge_uri}")
    situations = {}
    for label, item_def, find in (
            ("missing custom column", ticket, {"statusCode": 200, "body": {"value": []}}),
            ("missing built-in column", title, {"statusCode": 200, "body": {"value": []}}),
            ("present, same type", ticket, {"statusCode": 200, "body": {"value": [dict(state, TypeAsString="Text")]}}),
            ("present, other type", ticket, {"statusCode": 200, "body": {"value": [dict(state, TypeAsString="Note")]}}),
            ("columns unreadable", ticket, {"statusCode": 403, "body": {"status": 403, "message": "Access denied."}})):
        ev.ctx.items["For_Each_Field"] = item_def
        ev.ctx.outputs["Http_Find_Field"] = find
        situations[label] = run_compose(ev, doc, "Compose_Field_Situation")
    rep.check(area, "each column situation is classified (create / report / conflict), nothing is retyped",
              situations == {"missing custom column": "missing", "missing built-in column": "builtin-missing", "present, same type": "present",
                             "present, other type": "type-conflict", "columns unreadable": "unreadable"}, json.dumps(situations))
    ev.ctx.items["For_Each_Field"] = ticket
    ev.ctx.outputs["Http_Get_Field_State"] = {"statusCode": 200, "body": {"value": [dict(state, TypeAsString="Note")]}}
    unreadable_msg = ev.eval_value(action(doc, "Log_Field_Unreadable")["inputs"]["value"]["detail"])
    rep.check(area, "a column of another type is never modified; SharePoint's error text reaches the report",
              ev.eval_value(action(doc, "Condition_Field_Usable")["expression"]) is False and unreadable_msg.endswith("Access denied."), unreadable_msg)

    # views
    ev = deploy_context(doc)
    view = sp_schema.view_definitions()[0]
    ev.ctx.items["For_Each_View"] = view
    vb = run_compose(ev, doc, "Compose_Create_View_Body")["parameters"]
    ev.ctx.outputs["Select_View_Titles"] = {"body": ["All Items", "All Requests"]}
    exists = ev.eval_value(action(doc, "Condition_View_Exists")["expression"])
    ev.ctx.items["For_Each_View"] = sp_schema.view_definitions()[1]
    missing = ev.eval_value(action(doc, "Condition_View_Exists")["expression"])
    rep.check(area, "views: existing ones are left alone, missing ones are created with the schema's columns/query/default",
              exists is True and missing is False and vb["ViewFields"]["results"] == view["fields"] and vb["Query"] == view["query"]
              and vb["SetAsDefaultView"] is True and vb["RowLimit"] == 50 and vb["__metadata"]["type"] == "SP.ViewCreationInformation", json.dumps(vb)[:200])

    # permission levels: create body and existing-level verification
    roles = sp_schema.role_definitions()
    automation = next(r for r in roles if r["name"] == "CDP Intake Automation")
    ev = deploy_context(doc)
    ev.ctx.items["For_Each_Role_Definition"] = automation
    rb = run_compose(ev, doc, "Compose_Create_Role_Body")
    rep.check(area, "create-permission-level request carries High/Low masks as strings",
              rb["BasePermissions"] == {"__metadata": {"type": "SP.BasePermissions"}, "High": "1073742256", "Low": "1044583271"} and rb["Name"] == "CDP Intake Automation",
              json.dumps(rb)[:200])
    results = {}
    for label, (hi, lo) in (("expected", ("1073742256", "1044583271")), ("contribute", tuple(str(x) for x in sp_schema.PUBLISHED_MASKS["Contributor"]))):
        ev.ctx.outputs["Http_Get_Role_Definitions"] = {"statusCode": 200, "body": {"value": [
            {"Id": 1073741826, "Name": "Read", "BasePermissions": {"High": "176", "Low": "138612833"}},
            {"Id": 1073741930, "Name": "CDP Intake Automation", "BasePermissions": {"High": hi, "Low": lo}}]}}
        run_query(ev, doc, "Filter_Existing_Role")
        run_compose(ev, doc, "Compose_Existing_Role_Masks")
        run_select(ev, doc, "Select_Role_Checks")
        run_query(ev, doc, "Filter_Role_Problems")
        results[label] = sorted(run_select(ev, doc, "Select_Role_Problem_Names"))
    rep.check(area, "an existing permission level is verified bit by bit (Contribute-like level flagged)",
              results["expected"] == [] and results["contribute"] == sorted(["CancelCheckout", "ManagePermissions", "EnumeratePermissions",
                                                                              "DeleteListItems", "DeleteVersions"]), json.dumps(results))

    # grants, revocation of site groups, members
    ev = deploy_context(doc)
    ev.ctx.items["For_Each_Group_Grant"] = next(g for g in sp_schema.group_definitions() if g["key"] == "reviewers")
    ev.ctx.outputs["Http_Find_Grant_Group"] = {"statusCode": 200, "body": {"value": [{"Id": 7, "Title": "CDP Intake Reviewers"}]}}
    ev.ctx.outputs["Http_Get_Role_Ids"] = {"statusCode": 200, "body": {"value": [{"Id": 1073741930, "Name": "CDP Intake Reviewer"}]}}
    run_query(ev, doc, "Filter_Grant_Role")
    grant = ev.eval_value(param(doc, "Http_Grant_Group_Role", "parameters/uri"))
    rep.check(area, "group grant targets the group's ID and its permission level's ID",
              ev.eval_value(action(doc, "Condition_Grant_Possible")["expression"]) is True
              and grant.endswith("/roleassignments/addroleassignment(principalid=7,roledefid=1073741930)"), grant)
    ev.ctx.outputs["Http_Get_Associated_Groups"] = {"statusCode": 200, "body": {"AssociatedMemberGroup": {"Id": 5, "Title": "DPT Members"},
                                                                                "AssociatedVisitorGroup": {"Id": 4, "Title": "DPT Visitors"}}}
    ev.ctx.outputs["Http_Get_List_Role_Assignments"] = {"statusCode": 200, "body": {"value": [
        {"PrincipalId": 3, "RoleDefinitionBindings": [{"Id": 1073741829, "Name": "Full Control", "RoleTypeKind": 5}]},
        {"PrincipalId": 5, "RoleDefinitionBindings": [{"Id": 1073741830, "Name": "Edit", "RoleTypeKind": 6},
                                                      {"Id": 1073741825, "Name": "Limited Access", "RoleTypeKind": 1}]}]}}
    removable = {}
    for key in ("Members", "Visitors"):
        run_query(ev, doc, f"Filter_{key}_Assignment")
        removable[key] = [b["Name"] for b in run_query(ev, doc, f"Filter_{key}_Removable")]
    rep.check(area, "site Members lose Edit on the list (Limited Access kept); owners untouched",
              removable == {"Members": ["Edit"], "Visitors": []}, json.dumps(removable))
    present = [ev.eval_value(action(doc, f"Condition_{k}_Group_Present")["expression"]) for k in ("Members", "Visitors")]
    ev.ctx.outputs["Http_Get_Associated_Groups"] = {"statusCode": 200, "body": {"AssociatedMemberGroup": None, "AssociatedVisitorGroup": None}}
    absent = [ev.eval_value(action(doc, f"Condition_{k}_Group_Present")["expression"]) for k in ("Members", "Visitors")]
    rep.check(area, "regression: group-present checks work on numeric group IDs (no empty() on integers)",
              present == [True, True] and absent == [False, False], f"{present} {absent}")
    ev = deploy_context(doc, trigger_body={"text": "asha@fabrikam.com; ravi@fabrikam.com,, cdp-leads@fabrikam.com ;", "text_1": ""})
    entries = [e.strip() for e in run_query(ev, doc, "Filter_Requester_Entries")]
    none = run_query(ev, doc, "Filter_Reviewer_Entries")
    ev.ctx.items["For_Each_Requester"] = " ravi@fabrikam.com"
    eb = run_compose(ev, doc, "Compose_Ensure_Requester_Body")
    rep.check(area, "member input accepts ; and , separators and ignores blanks",
              entries == ["asha@fabrikam.com", "ravi@fabrikam.com", "cdp-leads@fabrikam.com"] and none == [] and eb == {"logonName": "ravi@fabrikam.com"},
              f"{entries} {none} {eb}")

    # report, safety net and failure semantics
    ev = deploy_context(doc)
    ev.ctx.variables["varLog"] = [
        {"step": "List", "target": "CDP_Project_Intake", "status": "Created", "detail": "Created as a custom list."},
        {"step": "Column", "target": "TicketNumber", "status": "Failed", "detail": "Could not create the column: <script>alert(1)</script>"},
        {"step": "Configuration", "target": "CDP SharePoint List Name", "status": "Warning", "detail": "The variable is empty"}]
    for n in ("Filter_Failed_Steps", "Filter_Warning_Steps"):
        run_query(ev, doc, n)
    run_select(ev, doc, "Select_Failed_Names")
    rows = run_select(ev, doc, "Select_Report_Rows")
    rep_obj = run_compose(ev, doc, "Compose_Report")
    run_compose(ev, doc, "Compose_Report_Recipient")
    mail = ev.eval_value(param(doc, "Send_Report", "emailMessage/Body"))
    subject = ev.eval_value(param(doc, "Send_Report", "emailMessage/Subject"))
    term = ev.eval_value(action(doc, "Terminate_Failed")["inputs"]["runError"]["message"])
    rep.check(area, "report: a failed step makes the run FAIL, is named in the error and is HTML-encoded in the email",
              rep_obj["result"] == "FAILED" and ev.eval_value(action(doc, "Condition_Any_Failed")["expression"]) is True
              and "Column TicketNumber" in term and "&lt;script&gt;" in "".join(rows) and "<script>" not in mail
              and "{{" not in mail and "@{" not in mail and subject.startswith("[DPT Intake] SharePoint setup FAILED")
              and ev.ctx.outputs["Compose_Report_Recipient"] == "dpt-admins@fabrikam.com", f"{rep_obj['result']} | {subject} | {term}")
    ev = deploy_context(doc, {"cdp_AdminAlertEmail": ""})
    ev.ctx.variables["varLog"] = [{"step": "List", "target": "CDP_Project_Intake", "status": "Exists", "detail": "Found"}]
    for n in ("Filter_Failed_Steps", "Filter_Warning_Steps"):
        run_query(ev, doc, n)
    rep_ok = run_compose(ev, doc, "Compose_Report")
    rep.check(area, "report: a clean run PASSES and goes to the team mailbox when no admin mailbox is set",
              rep_ok["result"] == "PASSED" and ev.eval_value(action(doc, "Condition_Any_Failed")["expression"]) is False
              and run_compose(ev, doc, "Compose_Report_Recipient") == "dpt-team@fabrikam.com")
    ev.ctx.actions.update({"Condition_List_Stage": {"status": "Failed"}, "Condition_Field_Stage": {"status": "Succeeded"}})
    run_compose(ev, doc, "Compose_Stage_Outcomes")
    rep.check(area, "a stage that failed without logging is still reported (safety net)",
              run_query(ev, doc, "Filter_Failed_Stages") == ["Condition_List_Stage"])


def smoke_tests(rep: Report, flows: dict[str, dict]) -> None:
    doc = flows["CDP - Run Smoke Test"]["doc"]
    core = flows["CDP - Process Request Core"]["doc"]
    area = "smoke test flow"
    ev = deploy_context(doc)
    ev.ctx.outputs["Http_Get_Connection_User"] = {"statusCode": 200, "body": {"Id": 9, "Email": "", "Title": "Intake Service",
                                                                              "LoginName": "i:0#.f|membership|svc-intake@fabrikam.com"}}
    item = run_compose(ev, doc, "Compose_Test_Item")
    required = {f["internalName"] for f in sp_schema.SCHEMA["fields"] if f.get("required") and f.get("defaultValue") is None}
    rep.check(area, "the test entry supplies every required column that has no default",
              required <= set(item) and item["Title"].startswith("[SMOKE TEST] DPT Intake"), f"missing {sorted(required - set(item))}")
    rep.check(area, "test entry: requester falls back to the sign-in name when the account has no Email; go-live is a date",
              item["RequesterEmail"] == "svc-intake@fabrikam.com" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", item["ExpectedGoLiveDate"]) is not None,
              json.dumps(item)[:200])

    until_expr = action(doc, "Until_Processed")["expression"]
    states = {"pending": {"FlowProcessingStatus": "Pending"},
              "processed, emails pending": {"FlowProcessingStatus": "Processed", "NotificationStatus": "Pending", "ItemSecurityStatus": "Pending"},
              "processed, emails sent, lockdown pending": {"FlowProcessingStatus": "Processed", "NotificationStatus": "Sent", "ItemSecurityStatus": "Pending"},
              "complete": {"FlowProcessingStatus": "Processed", "NotificationStatus": "Sent", "ItemSecurityStatus": "Restricted"},
              "failed": {"FlowProcessingStatus": "Failed"}}
    got = {}
    for label, st in states.items():
        ev.ctx.variables["varItem"] = st
        got[label] = ev.eval_value(until_expr)
    rep.check(area, "waits until processing, both emails and item security have finished (or processing failed)",
              got == {"pending": False, "processed, emails pending": False, "processed, emails sent, lockdown pending": False,
                      "complete": True, "failed": True}, json.dumps(got))

    good = {"Id": 125, "TicketNumber": "CDP-261213115430-000125", "Created": "2026-12-13T06:24:30Z", "FlowProcessingStatus": "Processed",
            "NotificationStatus": "Sent", "TeamNotifiedOn": "2026-12-13T06:26:02Z", "RequesterNotifiedOn": "2026-12-13T06:26:05Z",
            "ItemSecurityStatus": "Restricted", "ProcessingAttempts": 1, "FlowError": None, "RequesterEmail": "svc-intake@fabrikam.com",
            "RequestedById": 9, "AuthorId": 9}

    def checks(item_state: dict, overrides: dict | None = None, polls: int = 8) -> dict:
        e = deploy_context(doc, overrides)
        e.ctx.outputs["Http_Get_Connection_User"] = {"statusCode": 200, "body": {"Email": "svc-intake@fabrikam.com"}}
        e.ctx.variables.update({"varItemId": 125, "varItem": item_state, "varPolls": polls})
        run_compose(e, doc, "Compose_Expected_Ticket")
        return {r["step"]: (r["status"], r["detail"]) for r in run_compose(e, doc, "Compose_Check_Results")}

    ok_run = checks(good)
    core_ticket = process_item(core, base_item(Id=125, Created=good["Created"]))["Compose_Final_Ticket"]
    rep.check(area, "a fully processed entry passes all 7 checks; the expected ticket equals the core flow's ticket",
              all(s == "Passed" for s, _ in ok_run.values()) and len(ok_run) == 7 and core_ticket == good["TicketNumber"],
              json.dumps({k: v[0] for k, v in ok_run.items()}))
    stuck = checks({"Id": 125, "FlowProcessingStatus": "Pending", "Created": good["Created"]}, polls=40)
    rep.check(area, "an entry never processed fails with guidance to turn the flows on",
              stuck["Request processed by the flows"][0] == "Failed" and "turned on" in stuck["Request processed by the flows"][1]
              and "20 minutes" in stuck["Request processed by the flows"][1] and stuck["Ticket number issued"][0] == "Failed",
              stuck["Request processed by the flows"][1])
    failed = checks(dict(good, FlowProcessingStatus="Failed", TicketNumber=None, NotificationStatus="Pending", TeamNotifiedOn=None,
                         RequesterNotifiedOn=None, ItemSecurityStatus="Pending", FlowError="2026-12-13 06:25:00 UTC | FAILED | Cannot read the CDP list"))
    rep.check(area, "a processing failure shows the Flow Error text",
              failed["Request processed by the flows"][0] == "Failed" and "Cannot read the CDP list" in failed["Request processed by the flows"][1]
              and failed["Email to the CDP team"][0] == "Failed")
    partial = checks(dict(good, NotificationStatus="Failed", RequesterNotifiedOn=None))
    rep.check(area, "a missing requester email is caught even when the team email was sent",
              partial["Email to the CDP team"][0] == "Passed" and partial["Confirmation email to the requester"][0] == "Failed"
              and partial["Notification status recorded"][0] == "Failed")
    forged = checks(dict(good, TicketNumber="cdp-261213115430-000125"))
    rep.check(area, "the ticket check is exact (case-sensitive)", forged["Ticket number issued"][0] == "Failed", forged["Ticket number issued"][1])
    unlocked = checks(dict(good, ItemSecurityStatus="Not Applicable"), {"cdp_ItemLockdownEnabled": "false"})
    locked_wrong = checks(dict(good, ItemSecurityStatus="Not Applicable"))
    rep.check(area, "item permissions are checked against the lockdown setting",
              unlocked["Item permissions"][0] == "Passed" and locked_wrong["Item permissions"][0] == "Failed")
    spoofed = checks(dict(good, RequestedById=None))
    rep.check(area, "the requester identity check fails when Requested By is not the creator",
              spoofed["Requester recorded from the signed-in identity"][0] == "Failed")

    ev = deploy_context(doc, {"cdp_SharePointListName": "", "cdp_TeamEmail": ""})
    cond = ev.eval_value(action(doc, "Condition_Config_Valid")["expression"])
    msg = ev.eval_value(action(doc, "Log_Config_Invalid")["inputs"]["value"]["detail"])
    rep.check(area, "missing configuration stops the test with the exact variables to set",
              cond is False and "List Name is empty" in msg and "Team Email is missing" in msg and "Site URL" not in msg, msg)
    removal = {}
    for label, keep, failures in (("all passed", None, []), ("keep requested", True, []), ("a check failed", None, [{"status": "Failed"}])):
        e = deploy_context(doc, trigger_body={} if keep is None else {"boolean": keep})
        e.ctx.outputs["Filter_Failed_Checks"] = {"body": failures}
        removal[label] = e.eval_value(action(doc, "Condition_Remove_Test_Item")["expression"])
    rep.check(area, "the test entry is removed only when every check passed and keeping was not requested",
              removal == {"all passed": True, "keep requested": False, "a check failed": False}, json.dumps(removal))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", help="write results JSON here")
    args = ap.parse_args()
    rep = Report()
    flows = load_flows()
    static_checks(rep, flows)
    for area, suite in (("expressions", expression_tests), ("setup flow", setup_tests), ("smoke test flow", smoke_tests)):
        try:
            suite(rep, flows)
        except Exception as exc:  # surface evaluator failures as a failed check, not a crash
            rep.check(area, "test harness", False, f"{type(exc).__name__}: {exc}")
    width = max(len(r["check"]) for r in rep.rows)
    for r in rep.rows:
        mark = "PASS" if r["passed"] else "FAIL"
        detail = "" if r["passed"] else f"  -> {r['detail'][:300]}"
        print(f"[{mark}] {r['area']:<46} {r['check']:<{width}}{detail}")
    passed = len(rep.rows) - len(rep.failed)
    print(f"\nFlow validation: {passed}/{len(rep.rows)} checks passed.")
    if args.json:
        p = Path(args.json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"suite": "Flow static validation + expression tests", "total": len(rep.rows), "passed": passed,
                                 "failed": len(rep.failed), "results": rep.rows}, indent=2), encoding="utf-8")
    return 0 if not rep.failed else 1


if __name__ == "__main__":
    sys.exit(main())
