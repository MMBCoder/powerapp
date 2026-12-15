"""flowkit - helpers for generating Power Automate (Workflow Definition Language) flow definitions.

The CDP Project Intake flows are generated from Python (tools/flows.py) instead of being edited
as raw JSON. This keeps retry policies, authentication, connection references and environment
variable parameters identical across every action, and lets tools/validate_flows.py test the
exact expressions that ship.

Conventions
    E(expr)   -> "@expr"      whole-value expression (keeps the JSON type of the result)
    I(expr)   -> "@{expr}"    string interpolation (always produces a string)
    lit(text) -> "'text'"     WDL string literal with single quotes doubled
"""
from __future__ import annotations

import uuid
from typing import Any

# Stable namespace so operationMetadataId values never change between builds.
OPERATION_NAMESPACE = uuid.UUID("CB636727-1EDF-4EA2-A3E7-C1D03EDE8C61")

SP_API_ID = "/providers/Microsoft.PowerApps/apis/shared_sharepointonline"
O365_API_ID = "/providers/Microsoft.PowerApps/apis/shared_office365"
SP_CONNECTION = "shared_sharepointonline"
O365_CONNECTION = "shared_office365"

# Standard flows (SharePoint/Recurrence/PowerApp triggers) use the flow's own connections.
AUTH_STANDARD = "@parameters('$authentication')"
# A manually-triggered (child) flow receives its connection tokens from the caller; this is the
# exact form Power Automate exports for "Run a child flow" targets (see microsoft/coe-starter-kit).
AUTH_CHILD = {
    "type": "Raw",
    "value": "@json(decodeBase64(triggerOutputs().headers['X-MS-APIM-Tokens']))['$ConnectionKey']",
}

RETRY_POLICY = {"type": "exponential", "count": 4, "interval": "PT10S", "minimumInterval": "PT5S", "maximumInterval": "PT1H"}

SP_JSON_HEADERS = {
    "Accept": "application/json;odata=nometadata",
    "Content-Type": "application/json;odata=nometadata",
}
# Creating lists, columns, views, permission levels, groups and group members: Microsoft's REST
# documentation gives these request bodies in the verbose format (with __metadata type names).
SP_VERBOSE_BODY_HEADERS = {
    "Accept": "application/json;odata=nometadata",
    "Content-Type": "application/json;odata=verbose",
}

LF = "decodeUriComponent('%0A')"
CRLF = "decodeUriComponent('%0D%0A')"
CR = "decodeUriComponent('%0D')"


def E(expr: str) -> str:
    return "@" + expr


def I(expr: str) -> str:  # noqa: E743 - short helper name mirrors WDL "@{...}"
    return "@{" + expr + "}"


def lit(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def html_encode(expr: str) -> str:
    """WDL expression that HTML-encodes a (possibly null) string value."""
    inner = f"coalesce({expr}, '')"
    for raw, enc in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ('"', "&quot;"), ("'", "&#39;")):
        inner = f"replace({inner}, {lit(raw)}, {lit(enc)})"
    return inner


def nl2br(expr: str) -> str:
    return f"replace(replace({expr}, {CRLF}, '<br>'), {LF}, '<br>')"


def single_line(expr: str) -> str:
    return f"replace(replace(coalesce({expr}, ''), {CR}, ' '), {LF}, ' ')"


def digits_only(expr: str) -> str:
    """True when expr (a string) contains only the characters 0-9 (and is not empty-checked)."""
    inner = expr
    for d in "0123456789":
        inner = f"replace({inner}, '{d}', '')"
    return f"equals(length({inner}), 0)"


def truncate(expr: str, max_len: int) -> str:
    return f"substring({expr}, 0, min({max_len}, length({expr})))"


def ra(*pairs: tuple[str, list[str]] | str) -> dict:
    """runAfter helper: ra('A') -> {'A': ['Succeeded']}; ra(('A', ['Failed', 'TimedOut']))."""
    out: dict[str, list[str]] = {}
    for p in pairs:
        if isinstance(p, str):
            out[p] = ["Succeeded"]
        else:
            out[p[0]] = list(p[1])
    return out


ANY = ["Succeeded", "Failed", "Skipped", "TimedOut"]
FAILED = ["Failed", "TimedOut"]


class Seq:
    """Ordered container of actions that chains runAfter to the previous action by default."""

    def __init__(self, flow_name: str):
        self.flow_name = flow_name
        self.actions: dict[str, Any] = {}
        self.last: str | None = None

    def add(self, name: str, action: dict, after: dict | None = None) -> str:
        if name in self.actions:
            raise ValueError(f"duplicate action name {name}")
        if after is None:
            action["runAfter"] = {self.last: ["Succeeded"]} if self.last else {}
        else:
            action["runAfter"] = after
        action.setdefault("metadata", {})["operationMetadataId"] = str(uuid.uuid5(OPERATION_NAMESPACE, f"{self.flow_name}/{name}"))
        self.actions[name] = action
        self.last = name
        return name

    def sub(self, label: str) -> "Seq":
        return Seq(f"{self.flow_name}/{label}")


# ---------------------------------------------------------------------------- action builders


def compose(value: Any) -> dict:
    return {"type": "Compose", "inputs": value}


def init_var(name: str, vtype: str, value: Any) -> dict:
    return {"type": "InitializeVariable", "inputs": {"variables": [{"name": name, "type": vtype, "value": value}]}}


def set_var(name: str, value: Any) -> dict:
    return {"type": "SetVariable", "inputs": {"name": name, "value": value}}


def increment_var(name: str, value: int = 1) -> dict:
    return {"type": "IncrementVariable", "inputs": {"name": name, "value": value}}


def append_string(name: str, value: str) -> dict:
    return {"type": "AppendToStringVariable", "inputs": {"name": name, "value": value}}


def append_array(name: str, value: Any) -> dict:
    return {"type": "AppendToArrayVariable", "inputs": {"name": name, "value": value}}


def scope(seq: Seq) -> dict:
    return {"type": "Scope", "actions": seq.actions}


def condition(expression: str, if_true: Seq | None, if_false: Seq | None = None) -> dict:
    act: dict[str, Any] = {"type": "If", "expression": expression, "actions": if_true.actions if if_true else {}}
    act["else"] = {"actions": if_false.actions if if_false else {}}
    return act


def until(expression: str, body: Seq, count: int, timeout: str) -> dict:
    return {"type": "Until", "expression": expression, "limit": {"count": count, "timeout": timeout}, "actions": body.actions}


def foreach(items: str, body: Seq, concurrency: int | None = 1) -> dict:
    act: dict[str, Any] = {"type": "Foreach", "foreach": items, "actions": body.actions}
    if concurrency:
        act["runtimeConfiguration"] = {"concurrency": {"repetitions": concurrency}}
    return act


def query(from_expr: str, where: str) -> dict:
    return {"type": "Query", "inputs": {"from": from_expr, "where": where}}


def select(from_expr: str, select_expr: Any) -> dict:
    return {"type": "Select", "inputs": {"from": from_expr, "select": select_expr}}


def delay(seconds: int) -> dict:
    return {"type": "Wait", "inputs": {"interval": {"count": seconds, "unit": "Second"}}}


def wait_until(timestamp: str) -> dict:
    return {"type": "Wait", "inputs": {"until": {"timestamp": timestamp}}}


def terminate(status: str, code: str | None = None, message: str | None = None) -> dict:
    inputs: dict[str, Any] = {"runStatus": status}
    if status == "Failed":
        inputs["runError"] = {"code": code or "Failed", "message": message or ""}
    return {"type": "Terminate", "inputs": inputs}


def workflow_call(workflow_id: str, body: dict) -> dict:
    return {"type": "Workflow", "inputs": {"host": {"workflowReferenceName": workflow_id.lower()}, "body": body}}


def respond_powerapp(body: dict) -> dict:
    props = {k: {"title": k, "type": "string", "x-ms-dynamically-added": True} for k in body}
    return {
        "type": "Response",
        "kind": "PowerApp",
        "inputs": {"statusCode": 200, "body": body, "schema": {"type": "object", "properties": props}},
    }


def sp_http(site: str, method: str, uri: str, auth: Any, headers: dict | None = None, body: Any = None) -> dict:
    """SharePoint 'Send an HTTP request to SharePoint' (operation HttpRequest)."""
    params: dict[str, Any] = {
        "dataset": site,
        "parameters/method": method,
        "parameters/uri": uri,
        "parameters/headers": headers or dict(SP_JSON_HEADERS),
    }
    if body is not None:
        params["parameters/body"] = body
    return {
        "type": "OpenApiConnection",
        "inputs": {
            "host": {"connectionName": SP_CONNECTION, "operationId": "HttpRequest", "apiId": SP_API_ID},
            "parameters": params,
            "authentication": auth,
            "retryPolicy": dict(RETRY_POLICY),
        },
    }


def sp_post_verbose(site: str, uri: str, body_expr: str, auth: Any) -> dict:
    """POST whose JSON body uses the verbose format ({"__metadata": {"type": ...}, ...})."""
    return sp_http(site, "POST", uri, auth, headers=dict(SP_VERBOSE_BODY_HEADERS), body=body_expr)


def sp_merge(site: str, item_uri: str, body_expr: str, auth: Any, etag: str = "*") -> dict:
    headers = dict(SP_JSON_HEADERS)
    headers["IF-MATCH"] = etag
    headers["X-HTTP-Method"] = "MERGE"
    return sp_http(site, "POST", item_uri, auth, headers=headers, body=body_expr)


def send_email(to: str, subject: str, html_body: str, auth: Any, importance: str = "Normal") -> dict:
    """Office 365 Outlook 'Send an email (V2)' (operation SendEmailV2)."""
    return {
        "type": "OpenApiConnection",
        "inputs": {
            "host": {"connectionName": O365_CONNECTION, "operationId": "SendEmailV2", "apiId": O365_API_ID},
            "parameters": {
                "emailMessage/To": to,
                "emailMessage/Subject": subject,
                "emailMessage/Body": html_body,
                "emailMessage/Importance": importance,
            },
            "authentication": auth,
            "retryPolicy": dict(RETRY_POLICY),
        },
    }


def definition(parameters: dict, triggers: dict, actions: dict) -> dict:
    return {
        "$schema": "https://schema.management.azure.com/providers/Microsoft.Logic/schemas/2016-06-01/workflowdefinition.json#",
        "contentVersion": "1.0.0.0",
        "parameters": parameters,
        "triggers": triggers,
        "actions": actions,
    }


def clientdata(connection_references: dict, definition_obj: dict) -> dict:
    return {
        "properties": {
            "connectionReferences": connection_references,
            "definition": definition_obj,
            "templateName": None,
        },
        "schemaVersion": "1.0.0.0",
    }
