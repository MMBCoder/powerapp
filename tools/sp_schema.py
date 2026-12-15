"""sp_schema - SharePoint definitions for the in-solution "CDP - Setup SharePoint List" flow.

The PowerShell provisioning module (SharePoint/CDPIntake.SharePoint.psm1) and the setup flow must
build the same list. Both read SharePoint/List-Schema.json; this module ports the pieces the flow
needs and keeps them testable:

    field_xml(field)        byte-identical port of ConvertTo-CDPFieldXml
                            (Tests/Unit/SetupFlow.Tests.ps1 compares the flow's XML with the module's)
    role_definitions()      BasePermissions High/Low for the custom permission levels, computed from
                            Microsoft's PermissionKind bit numbers (tools/reference/sharepoint-permission-kinds.json,
                            exported from the SharePoint client assembly) and the built-in Read/Contribute
                            permission sets; validated against SharePoint's published masks
    view_definitions(), group_definitions(), item_security()
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "SharePoint" / "List-Schema.json").read_text(encoding="utf-8"))
PERMISSION_KINDS: dict[str, int] = json.loads(
    (ROOT / "tools" / "reference" / "sharepoint-permission-kinds.json").read_text(encoding="utf-8"))["kinds"]

STANDARD_LIST_TITLE = SCHEMA["list"]["title"]

# Built-in permission levels by role type (Microsoft: "User permissions and permission levels").
# Reader = Read; Contributor = Contribute. Role types are language-neutral, as in the PowerShell
# module, which clones the built-in role found by RoleTypeKind.
ROLE_SETS: dict[str, list[str]] = {
    "Reader": ["ViewListItems", "OpenItems", "ViewVersions", "ViewFormPages", "Open", "ViewPages", "CreateSSCSite",
               "BrowseUserInfo", "UseClientIntegration", "UseRemoteAPIs", "CreateAlerts"],
}
ROLE_SETS["Contributor"] = ROLE_SETS["Reader"] + [
    "AddListItems", "EditListItems", "DeleteListItems", "DeleteVersions", "ManagePersonalViews", "BrowseDirectories",
    "AddDelPrivateWebParts", "UpdatePersonalWebParts", "EditMyUserInfo"]

# Masks SharePoint itself reports for the built-in levels (GET _api/web/roledefinitions).
PUBLISHED_MASKS = {"Reader": (176, 138612833), "Contributor": (432, 1011028719)}

# Rights the setup flow's connection account needs on the site (checked before any change).
SETUP_RIGHTS = {"list": ["ManageLists"], "security": ["CreateGroups", "ManagePermissions"]}

READ_SECURITY = {"AllUsersReadAccess": 1, "AllUsersReadAccessOnItemsTheyCreate": 2}
WRITE_SECURITY = {"WriteAllItems": 1, "WriteOnlyMyItems": 2, "WriteNoItems": 4}

# AddFieldOptions.AddFieldInternalNameHint: SharePoint keeps the Name attribute as the internal
# name. The same option PnP's Add-PnPFieldFromXml passes, so both paths create identical columns.
ADD_FIELD_INTERNAL_NAME_HINT = 8


# ------------------------------------------------------------------------------ permissions


def bit(name: str) -> int:
    n = PERMISSION_KINDS[name]
    if not 1 <= n <= 64:
        raise ValueError(f"{name} ({n}) is not a single permission bit")
    return n


def bit_location(name: str) -> tuple[str, int]:
    """('Low' or 'High', divisor) such that the bit is set when mod(div(word, divisor), 2) == 1."""
    n = bit(name)
    return ("Low", 1 << (n - 1)) if n <= 32 else ("High", 1 << (n - 33))


def mask(names) -> tuple[int, int]:
    high = low = 0
    for name in set(names):
        word, value = bit_location(name)
        if word == "Low":
            low |= value
        else:
            high |= value
    return high, low


def has(high: int, low: int, name: str) -> bool:
    word, value = bit_location(name)
    return bool((low if word == "Low" else high) & value)


def role_definitions() -> list[dict]:
    out = []
    for order, rd in enumerate(SCHEMA["permissions"]["roleDefinitions"]):
        names = (set(ROLE_SETS[rd["cloneRoleType"]]) | set(rd.get("include", []))) - set(rd.get("exclude", []))
        high, low = mask(names)
        checks = [{"permission": p, "word": bit_location(p)[0], "divisor": bit_location(p)[1], "required": True} for p in rd.get("include", [])]
        checks += [{"permission": p, "word": bit_location(p)[0], "divisor": bit_location(p)[1], "required": False} for p in rd.get("exclude", [])]
        out.append({"name": rd["name"], "description": rd.get("description", ""), "order": 200 + order,
                    "high": str(high), "low": str(low), "checks": checks, "permissions": sorted(names)})
    return out


# ------------------------------------------------------------------------------ fields


def _bool(value) -> str:
    return "TRUE" if value else "FALSE"


def _escape(value) -> str:
    """[System.Security.SecurityElement]::Escape."""
    s = value if isinstance(value, str) else str(value)
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&apos;")


def _text(value) -> str:
    """PowerShell [string] conversion for the scalar types found in List-Schema.json."""
    if isinstance(value, bool):
        return "True" if value else "False"
    return str(value)


def field_xml(field: dict) -> str:
    """CAML field definition - same attribute order and escaping as ConvertTo-CDPFieldXml."""
    ftype = field["type"]
    attrs: list[tuple[str, str]] = [
        ("Type", ftype), ("Name", field["internalName"]), ("StaticName", field["internalName"]),
        ("DisplayName", field["displayName"]), ("Required", _bool(field.get("required")))]
    if field.get("description"):
        attrs.append(("Description", field["description"]))
    if field.get("indexed", False):
        attrs.append(("Indexed", "TRUE"))
    if field.get("enforceUniqueValues", False):
        attrs.append(("EnforceUniqueValues", "TRUE"))
    if field.get("showInNewForm") is not None:
        attrs.append(("ShowInNewForm", _bool(field["showInNewForm"])))
    if field.get("showInEditForm") is not None:
        attrs.append(("ShowInEditForm", _bool(field["showInEditForm"])))
    if ftype == "Text":
        attrs.append(("MaxLength", _text(field.get("maxLength", 255))))
    elif ftype == "Note":
        attrs += [("NumLines", _text(field.get("numberOfLines", 6))), ("RichText", _bool(field.get("richText", False))),
                  ("AppendOnly", "FALSE"), ("UnlimitedLengthInDocumentLibrary", "FALSE")]
    elif ftype == "DateTime":
        attrs += [("Format", field.get("dateFormat", "DateTime")), ("FriendlyDisplayFormat", "Disabled")]
    elif ftype == "Choice":
        attrs += [("Format", field.get("format", "Dropdown")), ("FillInChoice", "FALSE")]
    elif ftype == "User":
        attrs += [("List", "UserInfo"), ("ShowField", "ImnName"), ("UserSelectionMode", field.get("userSelectionMode", "PeopleOnly")),
                  ("UserSelectionScope", "0")]
    elif ftype == "Number":
        if field.get("minimumValue") is not None:
            attrs.append(("Min", _text(field["minimumValue"])))
        if field.get("decimals") is not None:
            attrs.append(("Decimals", _text(field["decimals"])))
    xml = "<Field" + "".join(f' {k}="{_escape(v)}"' for k, v in attrs) + ">"
    if field.get("defaultValue") is not None:
        xml += f"<Default>{_escape(field['defaultValue'])}</Default>"
    if ftype == "Choice":
        xml += "<CHOICES>" + "".join(f"<CHOICE>{_escape(c)}</CHOICE>" for c in field["choices"]) + "</CHOICES>"
    return xml + "</Field>"


def field_definitions() -> list[dict]:
    out = []
    for f in SCHEMA["fields"]:
        builtin = bool(f.get("builtIn", False))
        entry = {"name": f["internalName"], "type": f["type"], "displayName": f["displayName"], "builtIn": builtin,
                 "indexed": bool(f.get("indexed", False)), "unique": bool(f.get("enforceUniqueValues", False)),
                 "xml": "" if builtin else field_xml(f)}
        # Fallback used only if SharePoint rejects creating the column together with its index or
        # uniqueness: the same XML without those two attributes; the flow then applies Indexed and
        # EnforceUniqueValues separately, in that order.
        plain = {k: v for k, v in f.items() if k not in ("indexed", "enforceUniqueValues")}
        entry["xmlPlain"] = "" if builtin or plain == f else field_xml(plain)
        if builtin:
            # Built-in columns already exist; the flow only renames them and sets their length.
            update = {"Title": f["displayName"], "Required": bool(f.get("required", False))}
            if f["type"] == "Text" and f.get("maxLength") is not None:
                update["MaxLength"] = int(f["maxLength"])
            entry["builtInUpdate"] = update
        out.append(entry)
    return out


# ------------------------------------------------------------------------------ views, groups, list


def view_definitions() -> list[dict]:
    return [{"title": v["title"], "fields": list(v["fields"]), "query": v["query"], "rowLimit": int(v.get("rowLimit", 30)),
             "paged": bool(v.get("paged", True)), "setAsDefault": bool(v.get("setAsDefault", False))} for v in SCHEMA["views"]]


def group_definitions() -> list[dict]:
    return [{"key": g["key"], "title": g["defaultTitle"], "description": g.get("description", ""), "role": g["role"]}
            for g in SCHEMA["permissions"]["groups"]]


def item_security() -> dict:
    ils = SCHEMA["list"]["itemLevelSecurity"]
    return {"ReadSecurity": READ_SECURITY[ils["readSecurity"]], "WriteSecurity": WRITE_SECURITY[ils["writeSecurity"]]}


def list_settings() -> dict:
    lst = SCHEMA["list"]
    out = {"EnableAttachments": bool(lst["enableAttachments"]), "EnableVersioning": bool(lst.get("enableVersioning", True)),
           "EnableFolderCreation": bool(lst.get("enableFolderCreation", False)), "Description": lst.get("description", "")}
    if out["EnableVersioning"] and int(lst.get("majorVersionLimit", 0)) > 0:
        out["MajorVersionLimit"] = int(lst["majorVersionLimit"])
    return out


def self_test() -> list[tuple[str, bool, str]]:
    """Checks used by tools/validate_flows.py."""
    results = []
    for role, expected in PUBLISHED_MASKS.items():
        got = mask(ROLE_SETS[role])
        results.append((f"computed {role} mask equals SharePoint's published value {expected}", got == expected, str(got)))
    by_name = {r["name"]: r for r in role_definitions()}
    for rd in SCHEMA["permissions"]["roleDefinitions"]:
        r = by_name[rd["name"]]
        hi, lo = int(r["high"]), int(r["low"])
        ok = all(has(hi, lo, p) for p in rd.get("include", [])) and not any(has(hi, lo, p) for p in rd.get("exclude", []))
        ok = ok and has(hi, lo, "AddListItems") and has(hi, lo, "EditListItems") and has(hi, lo, "ViewListItems")
        ok = ok and not has(hi, lo, "ManageLists") and not has(hi, lo, "ManageWeb") and not has(hi, lo, "DeleteListItems")
        results.append((f"permission level '{rd['name']}' = {rd['cloneRoleType']} +{rd.get('include', [])} -{rd.get('exclude', [])}, "
                        "no delete/manage-list/manage-site rights", ok, f"High {hi} Low {lo}"))
    return results
