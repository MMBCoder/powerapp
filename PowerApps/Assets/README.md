# Assets

| File | Use |
|---|---|
| `cdp-logo.svg` | Reference logo. Identical to what the app renders when `CDP Logo URL` = `builtin`: a rounded square in the primary colour with the first three letters of `CDP Brand Name`. |

The app generates its built-in logo at run time (`gblTheme.LogoImage`), so it follows each
tenant's brand name and primary colour without any file. Nothing in this folder is embedded in
the app.

## Using a tenant logo

1. Upload a square PNG or SVG (at least 96 × 96 px) to a library every employee can read, e.g.
   the CDP site's *Site Assets*.
2. Copy its absolute `https://` URL.
3. Set the environment variable **CDP Logo URL** to that URL (Power Apps → Solutions → Default
   solution / your solution → Environment variables), then turn *CDP Get App Configuration* off
   and on.

Any value that is not an `https://` URL falls back to the built-in logo.
