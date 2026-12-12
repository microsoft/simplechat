# Markup Import Test After Config Sweep Fix

**Version:** 1.0.187

## Issue

After 1.0.186 merged, the Development to Staging pull request (#2184) failed `functional_tests/test_flask_markup_import_fix.py::test_config_uses_markupsafe_markup_for_flask_3`:

```
config.py should import Markup from markupsafe for Flask 3.x compatibility.
assert 'Markup' in []
```

## Root Cause

The test was written in 0.240.016, when `config.py` imported `Markup` for the whole application. Flask 3 removed `flask.Markup`, so that import had to come from `markupsafe`, and the test pinned it to `config.py`.

1.0.186 (`CONFIG_UNUSED_IMPORTS_SWEEP_FIX.md`) removed every import that `config.py` does not use itself, including `Markup`. Nothing read `Markup` through `from config import *`. The only two modules that use it, `app.py` and `functions_landing_layout.py`, already import it from `markupsafe` themselves. The application was correct; the test still looked for the import in its old place.

Templates need nothing here: Jinja2 uses `markupsafe` itself, and the templates that mention `Markup` only receive values built in `app.py` and `functions_landing_layout.py`.

## Technical Details

### Files Modified

- `functional_tests/test_flask_markup_import_fix.py`
- `application/single_app/config.py` (version only)

### Change

The import stays where it is used, and the test now checks every application module under `application/single_app`, not only `config.py`. It fails when:

- any module imports `Markup` from `flask` (the Flask 3 break the test exists for);
- any module reads `Markup` without importing it from `markupsafe` itself, which would mean it relies on a star import that no longer provides it;
- `app.py` no longer imports `Markup` from `markupsafe`.

The test function keeps its name, so CI history and shard selection still line up. The documentation check is unchanged.

## Validation

- `test_flask_markup_import_fix.py`: 2 passed. It finds `Markup` imported from `markupsafe` in `app.py` and `functions_landing_layout.py`.
- Mutation checks, each reverted afterwards:
  - with `app.py` changed to `from flask import Markup`, the test fails and names `app.py`;
  - with the `markupsafe` import removed from `functions_landing_layout.py`, the test fails and names that module.
- `test_landing_page_layout_blocks.py` (15 passed) and `test_modern_standalone_pages.py` (71 passed) cover the pages that render these `Markup` values.
- The Cosmos boundary checker reports 0 review gaps.

| | Before | After |
|---|---|---|
| Where the test looks | `config.py` only | every application module |
| Flask 3 import guard | `config.py` only | any module |
| Result on Development at 1.0.186 | fails | passes |
