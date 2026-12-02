# Administrator Color Scheme Not Applied Fix

**Version:** 0.261.541

## Issue

The light and dark colors an administrator set under **Admin settings → Appearance → Color scheme** showed in the admin page's preview but never colored the V2 interface. Every user, the administrator included, saw the SimpleChat default palette. A user's own custom color mode worked.

## Root Cause

`sanitize_settings_for_user()` in `functions_settings.py` stripped secrets by calling itself on every nested dict. Its tail also adds fields that describe the whole settings document, among them `public_workspace_labels`, so each recursive call added that field to the nested dict it was cleaning. The stored `v2_color_scheme` therefore reached the browser as:

```json
{"light": {"accent": "#BF0005", ..., "public_workspace_labels": {...}},
 "dark":  {"accent": "#7EA0FF", ..., "public_workspace_labels": {...}},
 "public_workspace_labels": {...}}
```

`normalizePalette()` in `application/v2_ui/src/lib/colorScheme.ts` rejects a palette with any key besides its eleven colors (the server's `normalize_palette` does the same), so `useColorSchemeRuntime` received `null` and wrote no color stylesheet.

A user's custom color mode comes from the user settings document, which is not passed through this function, so it was unaffected.

## Technical Details

### Files Modified

- `application/single_app/functions_settings.py`: the recursive filtering moved to a nested helper, `_strip_sensitive_settings()`, which only removes fields. `sanitize_settings_for_user()` calls it once and then adds the derived fields (logo flags, Latest Features visibility, migration notice override, `public_workspace_labels`) to the top level only.
- `application/single_app/config.py`: version 0.261.541.
- `functional_tests/test_color_schemes_admin_scheme_reaches_users.py`: new test.
- `functional_tests/test_mcp_user_settings_ingestion.py`: `GET /api/user/settings` now has `public_workspace_labels` on the top level of the response rather than inside its nested `settings` object (where it had been computed from the user document, not the app settings). No client read it there; the test asserts the new place.

### Impact

Every nested settings object sent to the browser is now the stored value minus sensitive fields, with nothing added. The color scheme is the case that broke visibly; other nested objects simply carried an extra field.

## Validation

- `test_color_schemes_admin_scheme_reaches_users.py`: the scheme is sent exactly as stored and passes the palette shape check; derived fields stay at the top level; nested secrets are still stripped. All four pass with the fix, three fail without it.
- Before: `/api/v2/bootstrap` on the beta deployment returned each palette with a `public_workspace_labels` key and the page had no `#sc-color-scheme` stylesheet.
- After: the palettes carry only their colors, so the client builds the stylesheet from them.
