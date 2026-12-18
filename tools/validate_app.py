"""Validate the canvas app source (PowerApps/Src/*.pa.yaml) without Power Apps Studio.

    python tools/validate_app.py [--json Tests/Results/app-validation.json] [--export-formulas build/app-formulas.json]

Checks
  1. YAML is well formed and has no duplicate keys (Studio rejects duplicates).
  2. The merged document validates against Microsoft's published pa.yaml v3.0 JSON schema.
  3. Control names are unique app-wide; control types and variants are known.
  4. Every property exists for its control type, per tools/reference/control-catalog.json (built
     from control templates inside Microsoft-authored apps), including the layout properties an
     AutoLayout container adds to its children.
  5. Formula references resolve: controls, screens, named formulas (nf*), global variables (gbl*,
     must be Set somewhere), context variables (loc*, must be UpdateContext'ed on the same
     screen), Icon.* names, and SharePoint column display names (from SharePoint/List-Schema.json).
  6. Data-card DataField values are real internal names of the list.
  7. Every property value is a formula ('=...').
--export-formulas writes every formula for tools/Test-PowerFxFormulas.ps1, which parses them
with Microsoft's own Power Fx parser (Microsoft.PowerFx.Core, shipped with pac).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "PowerApps" / "Src"
CATALOG = json.loads((ROOT / "tools" / "reference" / "control-catalog.json").read_text(encoding="utf-8"))
LIST_SCHEMA = json.loads((ROOT / "SharePoint" / "List-Schema.json").read_text(encoding="utf-8"))
SCHEMA_FILE = ROOT / "tools" / "reference" / "pa.schema.v3.yaml"

KNOWN_VARIANTS = {
    "GroupContainer@1.4.0": {"AutoLayout", "ManualLayout"},
    # Current Studio YAML names (PA2109 "Unknown variant 'textualEditCard'" on a real paste,
    # 2026-12-18). ClassicTextualEdit/ClassicDateEdit and the form's "Classic" are taken from a
    # real Studio export; ClassicAttachmentsEdit was inferred and then accepted by a real paste.
    "TypedDataCard@1.0.5": {"ClassicTextualEdit", "ClassicDateEdit", "ClassicAttachmentsEdit"},
    "Form@2.4.0": {"Classic"},
    "Gallery@2.15.0": {"BrowseLayout_Vertical_TwoTextOneImageVariant_ver5.0", "BrowseLayout_Vertical_OneTextVariant_ver5.0"},
}
# Properties that exist in Microsoft's control templates (the catalog) but that Power Apps Studio
# rejects when Power Apps YAML is pasted ("error PA2108 : Unknown property ..."). Evidence: real
# Studio pastes on 2026-12-18 (scrHome, scrNewRequest). In YAML a gallery's direction comes from
# its Variant.
STUDIO_REJECTED_PROPERTIES = {
    "Gallery@2.15.0": {"Layout"},
    "Label@2.5.1": {"IsErrorMessage"},
    "Classic/DatePicker@2.4.0": {"SelectedDateFill"},
    "Attachments@2.3.0": {"IsInDataCard"},
}
# Control-level `Layout` key: forms only, and Studio wants the capitalised value
# ("error PA1012 : Invalid value for Layout." for `vertical`; Studio's own export writes `Vertical`).
FORM_LAYOUT_VALUES = {"Vertical", "Horizontal"}
CONTROL_PREFIXES = ("lbl", "btn", "txt", "dte", "drp", "gal", "frm", "crd", "att", "tmr", "img", "ico", "con", "rct")
SP_BUILTIN_DISPLAY = {"ID", "Created", "Modified", "Created By", "Modified By", "Attachments", "Title"}
EXTERNAL_NAMES = {"CDP_Project_Intake": "SharePoint list data source", "CDPGetAppConfiguration": "Power Automate flow (CDP Get App Configuration)"}
BEHAVIOR_PROPS_PREFIX = "On"


class UniqueKeyLoader(yaml.SafeLoader):
    pass


def _construct_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
        seen.add(key)
    return loader.construct_mapping(node, deep)


UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


class Report:
    def __init__(self):
        self.rows = []

    def add(self, check, ok, detail=""):
        self.rows.append({"check": check, "passed": bool(ok), "detail": detail})
        return ok


def load_sources() -> tuple[dict, list[str]]:
    merged: dict = {}
    problems = []
    for f in sorted(SRC.glob("*.pa.yaml")):
        try:
            data = yaml.load(f.read_text(encoding="utf-8"), Loader=UniqueKeyLoader) or {}
        except yaml.YAMLError as exc:
            problems.append(f"{f.name}: {exc}")
            continue
        for key, value in data.items():
            if key == "Screens":
                for sname, sdef in value.items():
                    if sname in merged.setdefault("Screens", {}):
                        problems.append(f"{f.name}: screen {sname} defined twice")
                    merged["Screens"][sname] = sdef
            elif key in merged:
                problems.append(f"{f.name}: top-level {key} defined in more than one file")
            else:
                merged[key] = value
    return merged, problems


def walk(children, screen, parent=None, parent_type=None, parent_variant=None):
    for entry in children or []:
        (name, ctrl), = entry.items()
        yield {"name": name, "ctrl": ctrl, "screen": screen, "parent": parent, "parent_type": parent_type, "parent_variant": parent_variant}
        yield from walk(ctrl.get("Children"), screen, name, ctrl.get("Control"), ctrl.get("Variant"))


def strip_strings(formula: str) -> str:
    return re.sub(r'"(?:[^"]|"")*"', '""', formula)


def named_formula_names(formulas: str) -> set[str]:
    text = strip_strings(formulas.lstrip("="))
    text = re.sub(r"//[^\n]*", "", text)
    return set(re.findall(r"(?:^|;)\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(?!=)", text))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    ap.add_argument("--export-formulas")
    args = ap.parse_args()
    rep = Report()

    doc, load_problems = load_sources()
    rep.add("YAML well formed, no duplicate keys", not load_problems, "; ".join(load_problems))
    if load_problems:
        return finish(rep, args)

    schema = yaml.safe_load(SCHEMA_FILE.read_text(encoding="utf-8"))
    errors = sorted(jsonschema.Draft7Validator(schema).iter_errors(doc), key=lambda e: list(e.path))
    rep.add("validates against Microsoft pa.yaml v3.0 schema", not errors,
            "; ".join(f"{'/'.join(map(str, e.path))}: {e.message[:160]}" for e in errors[:5]))

    screens = doc.get("Screens", {})
    app_props = doc.get("App", {}).get("Properties", {})
    nodes = [n for s, sdef in screens.items() for n in walk(sdef.get("Children"), s)]
    names = [n["name"] for n in nodes]
    dupes = sorted({x for x in names if names.count(x) > 1} | (set(names) & set(screens)))
    rep.add("control names unique app-wide (and distinct from screen names)", not dupes, ", ".join(dupes))
    bad_prefix = [n["name"] for n in nodes if not n["name"].startswith(CONTROL_PREFIXES)]
    rep.add("control naming convention (type prefix)", not bad_prefix, ", ".join(bad_prefix))
    bad_screen = [s for s in screens if not re.fullmatch(r"scr[A-Z][A-Za-z]+", s)]
    rep.add("screen naming convention (scr prefix)", not bad_screen, ", ".join(bad_screen))

    # control types, variants, properties
    unknown_types, bad_variants, bad_props, non_formula = [], [], [], []
    for n in nodes:
        ctype, ctrl = n["ctrl"].get("Control"), n["ctrl"]
        cat = CATALOG["controls"].get(ctype)
        if cat is None:
            unknown_types.append(f"{n['name']}: {ctype}")
            continue
        if ctype in KNOWN_VARIANTS and ctrl.get("Variant") not in KNOWN_VARIANTS[ctype]:
            bad_variants.append(f"{n['name']}: {ctrl.get('Variant')}")
        if "Layout" in ctrl and (not ctype.startswith("Form@") or ctrl["Layout"] not in FORM_LAYOUT_VALUES):
            bad_variants.append(f"{n['name']}: Layout '{ctrl['Layout']}' (forms only; Vertical or Horizontal)")
        allowed = set(cat["properties"]) - STUDIO_REJECTED_PROPERTIES.get(ctype, set())
        if n["parent_type"] == "GroupContainer@1.4.0" and n["parent_variant"] == "AutoLayout":
            allowed |= set(CATALOG["autoLayoutChildProperties"])
        for prop, val in (ctrl.get("Properties") or {}).items():
            if prop not in allowed:
                bad_props.append(f"{n['name']}.{prop} ({ctype})")
            if not (isinstance(val, str) and val.startswith("=")):
                non_formula.append(f"{n['name']}.{prop}")
    for s, sdef in screens.items():
        for prop, val in (sdef.get("Properties") or {}).items():
            if prop not in CATALOG["screenProperties"]:
                bad_props.append(f"{s}.{prop} (screen)")
            if not (isinstance(val, str) and val.startswith("=")):
                non_formula.append(f"{s}.{prop}")
    for prop, val in app_props.items():
        if prop not in CATALOG["appProperties"]:
            bad_props.append(f"App.{prop}")
        if not (isinstance(val, str) and val.startswith("=")):
            non_formula.append(f"App.{prop}")
    rep.add("control types exist in the catalog", not unknown_types, "; ".join(unknown_types))
    rep.add("control variants are known", not bad_variants, "; ".join(bad_variants))
    rep.add("every property exists for its control type", not bad_props, "; ".join(bad_props[:12]))
    rep.add("every property value is a formula", not non_formula, "; ".join(non_formula[:12]))

    # formula references
    nf_names = named_formula_names(app_props.get("Formulas", ""))
    formulas = []  # (location, property, text, screen)
    for n in nodes:
        for prop, val in (n["ctrl"].get("Properties") or {}).items():
            formulas.append((n["name"], prop, val, n["screen"]))
    for s, sdef in screens.items():
        for prop, val in (sdef.get("Properties") or {}).items():
            formulas.append((s, prop, val, s))
    for prop, val in app_props.items():
        formulas.append(("App", prop, val, None))

    all_text = "\n".join(strip_strings(f[2]) for f in formulas)
    globals_set = set(re.findall(r"\bSet\(\s*(gbl[A-Za-z0-9]+)", all_text))
    loc_by_screen: dict[str, set] = {}
    for loc, prop, text, screen in formulas:
        for block in re.findall(r"UpdateContext\(\s*\{([^}]*)\}", strip_strings(text)):
            loc_by_screen.setdefault(screen, set()).update(re.findall(r"(loc[A-Za-z0-9]+)\s*:", block))
    control_names, screen_names = set(names), set(screens)
    display_names = {f["displayName"] for f in LIST_SCHEMA["fields"]} | SP_BUILTIN_DISPLAY
    icons = set(CATALOG["icons"])

    ref_problems = []
    for loc, prop, text, screen in formulas:
        body = strip_strings(text)
        body = re.sub(r"//[^\n]*", "", body)
        quoted_fields = re.findall(r"\.\s*'([^']+)'", body)
        idents = set(re.findall(r"(?<![.'\w])([A-Za-z_][A-Za-z0-9_]*)\b", re.sub(r"'[^']*'", "", body)))
        for ident in idents:
            if ident.startswith(CONTROL_PREFIXES) and re.fullmatch(r"(%s)[A-Z]\w*" % "|".join(CONTROL_PREFIXES), ident) and ident not in control_names:
                ref_problems.append(f"{loc}.{prop}: unknown control {ident}")
            elif re.fullmatch(r"scr[A-Z]\w*", ident) and ident not in screen_names:
                ref_problems.append(f"{loc}.{prop}: unknown screen {ident}")
            elif re.fullmatch(r"nf[A-Z]\w*", ident) and ident not in nf_names:
                ref_problems.append(f"{loc}.{prop}: unknown named formula {ident}")
            elif re.fullmatch(r"gbl[A-Z]\w*", ident) and ident not in globals_set:
                ref_problems.append(f"{loc}.{prop}: global {ident} is never Set")
            elif re.fullmatch(r"loc[A-Z]\w*", ident) and ident not in loc_by_screen.get(screen, set()):
                ref_problems.append(f"{loc}.{prop}: context variable {ident} is not set on {screen}")
        for icon in re.findall(r"\bIcon\.([A-Za-z0-9]+)", body):
            if icon not in icons:
                ref_problems.append(f"{loc}.{prop}: Icon.{icon} not in the verified icon set")
        for qf in quoted_fields:
            if re.search(r"Font\.\s*'" + re.escape(qf) + "'", body):
                continue
            if qf not in display_names:
                ref_problems.append(f"{loc}.{prop}: column display name '{qf}' not in List-Schema.json")
    rep.add("formula references resolve (controls, screens, nf*, gbl*, loc*, icons, columns)", not ref_problems, "; ".join(ref_problems[:12]))

    internal = {f["internalName"] for f in LIST_SCHEMA["fields"]} | {"{Attachments}"}
    bad_fields = []
    for n in nodes:
        if n["ctrl"].get("Control", "").startswith("TypedDataCard"):
            df = (n["ctrl"].get("Properties") or {}).get("DataField", "")
            m = re.fullmatch(r'="([^"]+)"', df)
            if not m or m.group(1) not in internal:
                bad_fields.append(f"{n['name']}: {df}")
    rep.add("data card DataField values are list internal names", not bad_fields, "; ".join(bad_fields))

    order = doc.get("EditorState", {}).get("ScreensOrder", [])
    rep.add("EditorState lists every screen exactly once", sorted(order) == sorted(screens) and len(order) == len(set(order)), str(order))
    rep.add("StartScreen points to a real screen", app_props.get("StartScreen", "").lstrip("=") in screens, app_props.get("StartScreen", ""))

    used_external = sorted(n for n in EXTERNAL_NAMES if re.search(r"\b" + n + r"\b", all_text))
    rep.add("external dependencies identified (add in Studio)", True, "; ".join(f"{n} = {EXTERNAL_NAMES[n]}" for n in used_external))

    stats = {"screens": len(screens), "controls": len(nodes), "formulas": len(formulas), "namedFormulas": len(nf_names)}
    rep.add("app size", True, json.dumps(stats))

    if args.export_formulas:
        out = [{"location": loc, "property": prop, "screen": screen, "formula": text[1:] if text.startswith("=") else text,
                "kind": "namedFormulas" if (loc == "App" and prop == "Formulas") else ("behavior" if prop.startswith(BEHAVIOR_PROPS_PREFIX) else "data")}
               for loc, prop, text, screen in formulas]
        p = Path(args.export_formulas)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return finish(rep, args, stats)


def finish(rep: Report, args, stats=None) -> int:
    for r in rep.rows:
        print(f"[{'PASS' if r['passed'] else 'FAIL'}] {r['check']}" + ("" if r["passed"] and not r["detail"] else f"  -> {r['detail'][:400]}"))
    failed = [r for r in rep.rows if not r["passed"]]
    print(f"\nApp validation: {len(rep.rows) - len(failed)}/{len(rep.rows)} checks passed.")
    if args.json:
        p = Path(args.json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"suite": "Canvas app source validation", "stats": stats, "total": len(rep.rows),
                                 "passed": len(rep.rows) - len(failed), "failed": len(failed), "results": rep.rows}, indent=2), encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
