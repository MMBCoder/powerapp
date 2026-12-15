"""Generate the unpacked (SolutionPackager) source of the CDP Project Intake solution.

    python tools/build_solution.py            # regenerate Solution/src
    python tools/build_solution.py --check    # fail if Solution/src is out of date (CI)

Inputs   Solution/Environment-Variables.json, PowerAutomate/Notification-Templates/*.html,
         SharePoint/List-Schema.json, tools/reference/sharepoint-permission-kinds.json,
         tools/flows.py, tools/flows_deploy.py, tools/sp_schema.py
Output   Solution/src/{Other,Workflows,environmentvariabledefinitions}  (pack with pac solution pack)
         Once Solution/src/CanvasApps exists (pac solution unpack of an export), Other/*.xml belong to
         pac and only Workflows/ and environmentvariabledefinitions/ are regenerated.

The canvas app is NOT generated here: a canvas app binary can only be produced by Power Apps
Studio. It is added to the solution in the development environment (see
PowerApps/Build-In-Studio.md) and then flows back into source control via pac solution unpack.
"""
from __future__ import annotations

import argparse
import filecmp
import json
import shutil
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

sys.path.insert(0, str(Path(__file__).resolve().parent))
from flows import CR_OUTLOOK, CR_SHAREPOINT, ENV_VARS, FLOWS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "Solution" / "src"

SOLUTION_UNIQUE_NAME = "CDPProjectIntake"
SOLUTION_DISPLAY_NAME = "CDP Project Intake"
SOLUTION_VERSION = "1.0.0.0"
SOLUTION_DESCRIPTION = "CDP Project Intake: request intake app, ticket generation and notifications. Multi-tenant: all tenant values are environment variables and connection references."
PUBLISHER = {
    "unique": "cdpdelivery",
    "display": "CDP Delivery",
    "description": "Publisher for CDP (Central Data Platform) delivery solutions.",
    "prefix": "cdp",
    "option_prefix": 18265,
}
TYPE_CODES = {"String": 100000000, "Number": 100000001, "Boolean": 100000002, "JSON": 100000003, "DataSource": 100000004, "Secret": 100000005}
CONNECTORS = {"shared_sharepointonline": "/providers/Microsoft.PowerApps/apis/shared_sharepointonline",
              "shared_office365": "/providers/Microsoft.PowerApps/apis/shared_office365"}
CONNECTION_REFERENCES = [
    {"logicalName": CR_SHAREPOINT, "displayName": "CDP Intake - SharePoint", "connector": "shared_sharepointonline",
     "description": "SharePoint Online connection used by the CDP Project Intake flows and app. Owned by the CDP Intake automation account."},
    {"logicalName": CR_OUTLOOK, "displayName": "CDP Intake - Office 365 Outlook", "connector": "shared_office365",
     "description": "Office 365 Outlook connection that sends CDP Project Intake notifications."},
]
INTRODUCED_VERSION = "1.0.0.0"


def _address(n: int) -> str:
    fields = ["City", "County", "Country", "Fax", "FreightTermsCode", "ImportSequenceNumber", "Latitude", "Line1", "Line2", "Line3",
              "Longitude", "Name", "PostalCode", "PostOfficeBox", "PrimaryContactName"]
    tail = ["StateOrProvince", "Telephone1", "Telephone2", "Telephone3", "TimeZoneRuleVersionNumber", "UPSZone", "UTCOffset", "UTCConversionTimeZoneCode"]
    lines = [f"        <Address>", f"          <AddressNumber>{n}</AddressNumber>", "          <AddressTypeCode>1</AddressTypeCode>"]
    lines += [f'          <{f} xsi:nil="true"></{f}>' for f in fields]
    lines.append("          <ShippingMethodCode>1</ShippingMethodCode>")
    lines += [f'          <{f} xsi:nil="true"></{f}>' for f in tail]
    lines.append("        </Address>")
    return "\n".join(lines)


def solution_xml() -> str:
    roots = "\n".join(f'      <RootComponent type="29" id="{{{f["id"].lower()}}}" behavior="0" />' for f in sorted(FLOWS, key=lambda f: f["id"].lower()))
    return f"""<?xml version="1.0" encoding="utf-8"?>
<ImportExportXml version="9.2.25123.166" SolutionPackageVersion="9.2" languagecode="1033" generatedBy="CrmLive" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <SolutionManifest>
    <UniqueName>{SOLUTION_UNIQUE_NAME}</UniqueName>
    <LocalizedNames>
      <LocalizedName description={quoteattr(SOLUTION_DISPLAY_NAME)} languagecode="1033" />
    </LocalizedNames>
    <Descriptions>
      <Description description={quoteattr(SOLUTION_DESCRIPTION)} languagecode="1033" />
    </Descriptions>
    <Version>{SOLUTION_VERSION}</Version>
    <Managed>2</Managed>
    <Publisher>
      <UniqueName>{PUBLISHER["unique"]}</UniqueName>
      <LocalizedNames>
        <LocalizedName description={quoteattr(PUBLISHER["display"])} languagecode="1033" />
      </LocalizedNames>
      <Descriptions>
        <Description description={quoteattr(PUBLISHER["description"])} languagecode="1033" />
      </Descriptions>
      <EMailAddress xsi:nil="true"></EMailAddress>
      <SupportingWebsiteUrl xsi:nil="true"></SupportingWebsiteUrl>
      <CustomizationPrefix>{PUBLISHER["prefix"]}</CustomizationPrefix>
      <CustomizationOptionValuePrefix>{PUBLISHER["option_prefix"]}</CustomizationOptionValuePrefix>
      <Addresses>
{_address(1)}
{_address(2)}
      </Addresses>
    </Publisher>
    <RootComponents>
{roots}
    </RootComponents>
    <MissingDependencies />
  </SolutionManifest>
</ImportExportXml>
"""


def customizations_xml() -> str:
    refs = []
    for cr in CONNECTION_REFERENCES:
        refs.append(f"""    <connectionreference connectionreferencelogicalname="{cr['logicalName']}">
      <connectionreferencedisplayname>{escape(cr['displayName'])}</connectionreferencedisplayname>
      <connectorid>{CONNECTORS[cr['connector']]}</connectorid>
      <description>{escape(cr['description'])}</description>
      <iscustomizable>1</iscustomizable>
      <promptingbehavior>0</promptingbehavior>
      <statecode>0</statecode>
      <statuscode>1</statuscode>
    </connectionreference>""")
    joined = "\n".join(refs)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<ImportExportXml xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <Entities />
  <Roles />
  <Workflows />
  <FieldSecurityProfiles />
  <Templates />
  <EntityMaps />
  <EntityRelationships />
  <OrganizationSettings />
  <optionsets />
  <CustomControls />
  <SolutionPluginAssemblies />
  <EntityDataProviders />
  <connectionreferences>
{joined}
  </connectionreferences>
  <Languages>
    <Language>1033</Language>
  </Languages>
</ImportExportXml>
"""


def env_var_xml(ev: dict) -> str:
    lines = [f'<environmentvariabledefinition schemaname="{ev["schemaName"]}">']
    if ev["type"] == "DataSource":
        lines.append(f"  <apiid>{CONNECTORS[ev['connector']].lower()}</apiid>")
    if ev.get("defaultValue") not in (None, ""):
        lines.append(f"  <defaultvalue>{escape(str(ev['defaultValue']))}</defaultvalue>")
    lines.append(f"  <description default={quoteattr(ev['description'])}>")
    lines.append(f"    <label description={quoteattr(ev['description'])} languagecode=\"1033\" />")
    lines.append("  </description>")
    lines.append(f"  <displayname default={quoteattr(ev['displayName'])}>")
    lines.append(f"    <label description={quoteattr(ev['displayName'])} languagecode=\"1033\" />")
    lines.append("  </displayname>")
    lines.append(f"  <introducedversion>{INTRODUCED_VERSION}</introducedversion>")
    lines.append("  <iscustomizable>1</iscustomizable>")
    lines.append("  <isrequired>0</isrequired>")
    if ev["type"] == "DataSource":
        lines.append(f"  <parameterkey>{ev['parameterKey']}</parameterkey>")
        if ev.get("parent"):
            lines.append("  <parentdefinitionid>")
            lines.append(f"    <schemaname>{ev['parent']}</schemaname>")
            lines.append("  </parentdefinitionid>")
    lines.append("  <secretstore>0</secretstore>")
    lines.append(f"  <type>{TYPE_CODES[ev['type']]}</type>")
    lines.append("</environmentvariabledefinition>")
    return "\n".join(lines) + "\n"


def workflow_data_xml(flow: dict, json_name: str) -> str:
    return f"""<?xml version="1.0" encoding="utf-8"?>
<Workflow WorkflowId="{{{flow['id'].lower()}}}" Name={quoteattr(flow['name'])} xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <JsonFileName>/Workflows/{json_name}</JsonFileName>
  <Type>1</Type>
  <Subprocess>0</Subprocess>
  <Category>5</Category>
  <Mode>0</Mode>
  <Scope>4</Scope>
  <OnDemand>0</OnDemand>
  <TriggerOnCreate>0</TriggerOnCreate>
  <TriggerOnDelete>0</TriggerOnDelete>
  <AsyncAutodelete>0</AsyncAutodelete>
  <SyncWorkflowLogOnFailure>0</SyncWorkflowLogOnFailure>
  <StateCode>0</StateCode>
  <StatusCode>1</StatusCode>
  <RunAs>1</RunAs>
  <IsTransacted>1</IsTransacted>
  <IntroducedVersion>{INTRODUCED_VERSION}</IntroducedVersion>
  <IsCustomizable>1</IsCustomizable>
  <IsCustomProcessingStepAllowedForOtherPublishers>1</IsCustomProcessingStepAllowedForOtherPublishers>
  <PrimaryEntity>none</PrimaryEntity>
  <LocalizedNames>
    <LocalizedName languagecode="1033" description={quoteattr(flow['name'])} />
  </LocalizedNames>
  <Descriptions>
    <Description languagecode="1033" description={quoteattr(flow['description'])} />
  </Descriptions>
</Workflow>
"""


OWNED_DIRS = ("Workflows", "environmentvariabledefinitions")
OWNED_FILES = ("Other/Solution.xml", "Other/Customizations.xml")


def app_unpacked(folder: Path) -> bool:
    """True after `pac solution unpack` of an exported solution brought the canvas app into source.

    From then on Other/Solution.xml and Other/Customizations.xml belong to pac (they list the app),
    so this tool regenerates only the flows and environment variables and leaves everything else.
    """
    return (folder / "CanvasApps").is_dir()


def generate(target: Path, include_other: bool = True) -> list[Path]:
    written: list[Path] = []

    def write(rel: str, text: str) -> None:
        p = target / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\r\n")
        written.append(p)

    if include_other:
        write("Other/Solution.xml", solution_xml())
        write("Other/Customizations.xml", customizations_xml())
    # No Other/Relationships.xml: the solution has no Dataverse relationships, and SolutionPackager's
    # own unpack omits the file in that case. Keeping the source identical to canonical unpack output
    # means a later `pac solution unpack` of the exported solution produces a clean diff.
    for ev in ENV_VARS.values():
        write(f"environmentvariabledefinitions/{ev['schemaName']}/environmentvariabledefinition.xml", env_var_xml(ev))
    for flow in FLOWS:
        json_name = f"{flow['file']}-{flow['id'].upper()}.json"
        write(f"Workflows/{json_name}", json.dumps(flow["build"](), indent=2, ensure_ascii=False) + "\n")
        write(f"Workflows/{json_name}.data.xml", workflow_data_xml(flow, json_name))
    return written


def _owned(rel: Path, include_other: bool) -> bool:
    return rel.parts[0] in OWNED_DIRS or (include_other and rel.as_posix() in OWNED_FILES)


def _tree_equal(a: Path, b: Path, include_other: bool = True) -> list[str]:
    diffs = []
    files_a = {p.relative_to(a) for p in a.rglob("*") if p.is_file()}
    files_b = {p.relative_to(b) for p in b.rglob("*") if p.is_file() and _owned(p.relative_to(b), include_other)} if b.exists() else set()
    for rel in sorted(files_a | files_b):
        if rel not in files_a or rel not in files_b or not filecmp.cmp(a / rel, b / rel, shallow=False):
            diffs.append(str(rel))
    return diffs


def _missing_root_components() -> list[str]:
    """Flows that pac's Solution.xml does not list (added after the last export)."""
    text = (SRC / "Other" / "Solution.xml").read_text(encoding="utf-8").lower()
    return [f["name"] for f in FLOWS if f'id="{{{f["id"].lower()}}}"' not in text]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="verify Solution/src is up to date without writing")
    args = ap.parse_args()
    include_other = not app_unpacked(SRC)
    if args.check:
        with tempfile.TemporaryDirectory() as tmp:
            generate(Path(tmp), include_other)
            diffs = _tree_equal(Path(tmp), SRC, include_other)
        if diffs:
            print("Solution/src is out of date; run python tools/build_solution.py. Differences:\n  " + "\n  ".join(diffs))
            return 1
        print("Solution/src is up to date.")
        return 0
    if include_other:
        if SRC.exists():
            shutil.rmtree(SRC)
    else:
        # The canvas app has been exported and unpacked: keep pac's files, replace only ours.
        for d in OWNED_DIRS:
            if (SRC / d).exists():
                shutil.rmtree(SRC / d)
    written = generate(SRC, include_other)
    flows = sum(1 for p in written if p.suffix == ".json")
    evs = sum(1 for p in written if p.name == "environmentvariabledefinition.xml")
    print(f"Generated {len(written)} files in {SRC.relative_to(ROOT)}: {flows} flows, {evs} environment variables, {len(CONNECTION_REFERENCES)} connection references.")
    if not include_other:
        print("Solution/src/CanvasApps exists, so Other/Solution.xml and Other/Customizations.xml were left as pac unpacked them.")
        missing = _missing_root_components()
        if missing:
            print("ERROR: these flows are not in Other/Solution.xml (they were added after the last export): " + ", ".join(missing)
                  + ". Import the backend into the development environment, add them to the solution, export and unpack again.")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
