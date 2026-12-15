"""Validate SharePoint/List-Schema.json and Configuration/*.json against their JSON schemas and
cross-check them with the solution's environment variables and the generated flows.

    python tools/validate_json.py [--json Tests/Results/json-validation.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parents[1]


def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8-sig"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    args = ap.parse_args()
    rows = []

    def check(name, ok, detail=""):
        rows.append({"check": name, "passed": bool(ok), "detail": detail})

    ls_schema = load(ROOT / "SharePoint" / "List-Schema.schema.json")
    ls = load(ROOT / "SharePoint" / "List-Schema.json")
    errs = list(jsonschema.Draft7Validator(ls_schema).iter_errors(ls))
    check("List-Schema.json matches List-Schema.schema.json", not errs, "; ".join(e.message for e in errs[:5]))

    cfg_schema = load(ROOT / "Configuration" / "configuration.schema.json")
    for p in sorted((ROOT / "Configuration").glob("*.json")):
        if p.name == "configuration.schema.json":
            continue
        e = list(jsonschema.Draft7Validator(cfg_schema).iter_errors(load(p)))
        check(f"{p.name} matches configuration.schema.json", not e, "; ".join(x.message for x in e[:5]))

    env = load(ROOT / "Solution" / "Environment-Variables.json")["environmentVariables"]
    env_names = {e["schemaName"] for e in env}
    cfg_env = set(cfg_schema["properties"]["environmentVariables"]["required"])
    check("configuration schema covers every solution environment variable", env_names == cfg_env,
          f"missing={sorted(env_names - cfg_env)} extra={sorted(cfg_env - env_names)}")
    check("every environment variable uses the cdp_ publisher prefix", all(n.startswith("cdp_") for n in env_names))
    used = set()
    for wf in (ROOT / "Solution" / "src" / "Workflows").glob("*.json"):
        params = load(wf)["properties"]["definition"]["parameters"]
        used |= {v["metadata"]["schemaName"] for k, v in params.items() if not k.startswith("$")}
    check("every environment variable is used by at least one flow", env_names == used, f"unused={sorted(env_names - used)}")
    spec_required = {"cdp_SharePointSiteUrl", "cdp_SharePointListName", "cdp_TeamEmail", "cdp_BusinessTimeZone",
                     "cdp_BrandName", "cdp_PrimaryColor", "cdp_SecondaryColor", "cdp_SupportEmail"}
    check("the 8 environment variables named in the specification exist", spec_required <= env_names, f"missing={sorted(spec_required - env_names)}")

    fields = {f["internalName"]: f for f in ls["fields"]}
    spec = {"Title": "Text", "Description": "Note", "RequestedBy": "User", "RequesterEmail": "Text", "SubmissionDate": "DateTime",
            "ExpectedGoLiveDate": "DateTime", "TicketNumber": "Text", "Status": "Choice", "FlowProcessingStatus": "Choice", "FlowError": "Note"}
    wrong = [f"{k}:{fields.get(k, {}).get('type')}" for k, t in spec.items() if fields.get(k, {}).get("type") != t]
    check("the 10 specified columns exist with the specified types", not wrong, ", ".join(wrong))
    req_spec = {"Title": True, "Description": True, "RequestedBy": False, "RequesterEmail": True, "SubmissionDate": True,
                "ExpectedGoLiveDate": True, "TicketNumber": False, "Status": True, "FlowProcessingStatus": True, "FlowError": False}
    wrong_req = [k for k, r in req_spec.items() if fields[k]["required"] != r]
    check("required flags match the specification", not wrong_req, ", ".join(wrong_req))

    for r in rows:
        print(f"[{'PASS' if r['passed'] else 'FAIL'}] {r['check']}" + (f"  -> {r['detail']}" if not r["passed"] else ""))
    failed = [r for r in rows if not r["passed"]]
    print(f"\nJSON/config validation: {len(rows) - len(failed)}/{len(rows)} checks passed.")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps({"suite": "Schema and configuration validation", "total": len(rows),
                                               "passed": len(rows) - len(failed), "failed": len(failed), "results": rows}, indent=2), encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
