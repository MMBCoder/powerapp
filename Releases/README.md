# Releases

This folder holds **only** artifacts produced by Power Platform tooling and validated in a real
environment:

| File | Produced by | Added when |
|---|---|---|
| `CDPProjectIntake_<version>_managed.zip` | `pac solution export --managed true` from the development environment | Deployment tests pass in two tenants |
| `CDPProjectIntake_<version>.zip` (unmanaged) | `pac solution export --managed false` | same |
| `CDPProjectIntake.msapp` (optional) | `pac canvas download` / Studio *Download a copy* | same |

Nothing here is hand-assembled, renamed or zipped manually. The backend package that
`build.ps1` packs from source (`build/CDPProjectIntake_backend_unmanaged.zip`) is a development
input, not a release, and is never copied here.

Current status: see [Release-Manifest.md](Release-Manifest.md).
