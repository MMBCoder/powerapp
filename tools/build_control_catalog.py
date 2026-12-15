"""Build tools/reference/control-catalog.json - the property allowlist for every control type the
canvas app source uses - from control templates embedded in Microsoft-authored .msapp files.

    python tools/build_control_catalog.py --tooling-repo <path to microsoft/PowerApps-Tooling checkout>
                                          --almapp-msapr <unpacked AlmTestApp .msapr>

Why: Power Apps Studio silently ignores or rejects unknown property names when YAML is pasted.
tools/validate_app.py checks every property in PowerApps/Src/*.pa.yaml against the template
definitions Microsoft ships inside real apps (Templates.json 'UsedTemplates'), so an invented or
misspelled property fails the build instead of the first Studio session.

The output is committed; re-run only to refresh it from newer sample apps.
"""
from __future__ import annotations

import argparse
import json
import re
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tools" / "reference" / "control-catalog.json"

# YAML control type id  ->  (template name, version, sample app that carries that template)
CONTROLS = {
    "GroupContainer@1.4.0": ("groupContainer", "1.4.0", "AlmTestApp-asManyEntitiesAsPossible"),
    "Gallery@2.15.0": ("gallery", "2.15.0", "AlmTestApp-asManyEntitiesAsPossible"),
    "Rectangle@2.3.0": ("rectangle", "2.3.0", "AlmTestApp-asManyEntitiesAsPossible"),
    "Image@2.2.3": ("image", "2.2.3", "AlmTestApp-asManyEntitiesAsPossible"),
    "Classic/Icon@2.5.0": ("icon", "2.5.0", "AlmTestApp-asManyEntitiesAsPossible"),
    "Label@2.5.1": ("label", "2.5.1", "AlmTestApp-asManyEntitiesAsPossible"),
    "Form@2.4.0": ("form", "2.4.0", "SharepointAppWithHostControls"),
    "TypedDataCard@1.0.5": ("typedDataCard", "1.0.5", "SharepointAppWithHostControls"),
    "Attachments@2.3.0": ("attachments", "2.3.0", "SharepointAppWithHostControls"),
    "Classic/TextInput@2.3.2": ("text", "2.3.2", "SharepointAppWithHostControls"),
    "Classic/Button@2.2.0": ("button", "2.2.0", "AnimationControlIdIsGuid"),
    "Timer@2.1.0": ("timer", "2.1.0", "AnimationControlIdIsGuid"),
    "Classic/DatePicker@2.4.0": ("datepicker", "2.4.0", "ComponentTest"),
    "Classic/DropDown@2.2.4": ("dropdown", "2.2.4", "ComponentTest"),
}

# Properties injected by an AutoLayout parent container (not declared by the child's template).
AUTO_LAYOUT_CHILD = ["AlignInContainer", "FillPortions", "LayoutMinHeight", "LayoutMaxHeight", "LayoutMinWidth", "LayoutMaxWidth"]

# Screen and App properties are host-defined (no template in UsedTemplates); curated from
# Studio-generated YAML and the documented App object.
SCREEN_PROPERTIES = ["Fill", "OnVisible", "OnHidden", "LoadingSpinner", "LoadingSpinnerColor", "BackgroundImage", "ImagePosition", "ContentLanguage"]
APP_PROPERTIES = ["Formulas", "OnStart", "OnError", "StartScreen", "Theme", "MinScreenHeight", "MinScreenWidth", "SizeBreakpoints",
                  "BackEnabled", "ConfirmExit", "ConfirmExitMessage"]

# Icon enum values observed in Microsoft-authored apps (the enum is runtime-defined, not in the template).
ICONS = ["Add", "AddDocument", "ArrowDown", "ArrowLeft", "ArrowRight", "ArrowUp", "BackArrow", "Bell", "CalendarBlank", "Camera", "Cancel",
         "CancelBadge", "Check", "ChevronDown", "ChevronLeft", "ChevronRight", "Copy", "Devices", "DocumentWithContent", "Draw", "Edit",
         "ExpandView", "Filter", "HalfFilledCircle", "Hamburger", "Home", "Information", "ListScrollWatchlist", "Lock", "Mail", "More", "Note",
         "People", "Person", "Reload", "Save", "Search", "Settings", "Sort", "TrendingHashtag", "Warning", "Waypoint"]

PROP_RE = re.compile(r'<(?:appMagic:includeProperty|property)\s+name="([^"]+)"')

# Data cards are host-defined (never listed in UsedTemplates); their allowlist is the union of
# properties that Microsoft-authored apps actually set on typedDataCard controls.
OBSERVED_ONLY = {"TypedDataCard@1.0.5": "typedDataCard"}


def observed_properties(msapps: list[Path], template_name: str) -> list[str]:
    found: set[str] = set()

    def visit(node: dict) -> None:
        if (node.get("Template") or {}).get("Name") == template_name:
            for rule in node.get("Rules", []):
                found.add(rule["Property"])
        for child in node.get("Children") or []:
            visit(child)

    for p in msapps:
        try:
            with zipfile.ZipFile(p) as z:
                for name in z.namelist():
                    if name.replace("\\", "/").startswith("Controls/") and name.endswith(".json"):
                        visit(json.loads(z.read(name).decode("utf-8-sig")).get("TopParent", {}))
        except (zipfile.BadZipFile, KeyError, json.JSONDecodeError):
            continue
    return sorted(found)


def templates_from_msapp(path: Path) -> dict[tuple[str, str], str]:
    out = {}
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            norm = name.replace("\\", "/")
            if norm.endswith("References/Templates.json") or norm == "Templates.json":
                data = json.loads(z.read(name).decode("utf-8-sig"))
                for t in data.get("UsedTemplates", []):
                    out[(t["Name"], t["Version"])] = t["Template"]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tooling-repo", required=True, type=Path)
    ap.add_argument("--almapp-msapr", required=True, type=Path)
    args = ap.parse_args()

    sources: dict[str, Path] = {}
    for p in args.tooling_repo.rglob("*.msapp"):
        if p.is_file():
            sources.setdefault(p.stem, p)
    sources["AlmTestApp-asManyEntitiesAsPossible"] = args.almapp_msapr

    cache: dict[str, dict] = {}
    catalog = {}
    for control_id, (tname, version, app) in CONTROLS.items():
        if control_id in OBSERVED_ONLY:
            props = observed_properties(list(sources.values()), OBSERVED_ONLY[control_id])
            if not props:
                raise SystemExit(f"no observed properties for {control_id}")
            catalog[control_id] = {"template": tname, "version": version,
                                   "source": "union of properties set on typedDataCard controls in microsoft/PowerApps-Tooling test apps",
                                   "properties": props}
            continue
        if app not in cache:
            cache[app] = templates_from_msapp(sources[app])
        xml = cache[app].get((tname, version))
        if xml is None:
            raise SystemExit(f"template {tname}@{version} not found in {app}")
        props = sorted(set(PROP_RE.findall(xml)))
        catalog[control_id] = {"template": tname, "version": version, "source": f"{app}.msapp (microsoft/PowerApps-Tooling test data)",
                               "properties": props}
    doc = {
        "description": "Control property allowlist for PowerApps/Src validation. Generated by tools/build_control_catalog.py from control templates inside Microsoft-authored .msapp files.",
        "generatedOn": date.today().isoformat(),
        "autoLayoutChildProperties": AUTO_LAYOUT_CHILD,
        "screenProperties": SCREEN_PROPERTIES,
        "appProperties": APP_PROPERTIES,
        "icons": ICONS,
        "controls": catalog,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUT.relative_to(ROOT)}: {len(catalog)} control types, {sum(len(c['properties']) for c in catalog.values())} properties.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
