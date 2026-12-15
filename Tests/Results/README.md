# Test results

`build.ps1` writes the local (no-tenant) evidence here:

| File | Content |
|---|---|
| `Local-Validation-Report.md` | Summary of every build/validation step (committed) |
| `json-validation.json` | Schema and configuration cross-checks |
| `flow-validation.json` | Flow static checks and expression tests |
| `app-validation.json` | Canvas app source checks |
| `powerfx-parse.json` | Power Fx parser results |
| `unit-tests.nunit.xml`, `unit-tests.summary.json` | Pester results |
| `psscriptanalyzer.json` | Script analysis findings |

Tenant runs add `provision-*`, `validation-*` (Markdown + JSON reports from the SharePoint
scripts) and `concurrency-*.csv/.md` (from `Invoke-CDPConcurrencyTest.ps1`). Record tenant
outcomes in [../Deployment-Test-Plan.md](../Deployment-Test-Plan.md#results-log).
