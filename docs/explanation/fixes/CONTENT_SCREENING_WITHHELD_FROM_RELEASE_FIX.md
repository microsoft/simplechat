# Content Screening Withheld From The 1.0 Release

Fixed/Implemented in version: **0.261.513**

## Issue

Content Screening runs through much of the application: uploads, document reads, search,
chat checks, approvals, workflows and the admin and workspace pages. Turned on, it caused
problems across that path, so it was kept off. But an administrator could still turn it on
from Admin Settings (classic and V2) or the `PUT /api/content-screening/configuration`
route, and every user saw a "Screening scans" button and a screening toolbar in their
workspaces, even with the capability off.

The capability is withheld from the 1.0 release and is planned to return later (December
or January) once it has been fixed and measured through the deployed application.

## Root cause

Nothing could turn the capability off for a release. `enable_content_screening` was an
ordinary admin switch, and some workspace controls were shown whatever its value.

## Technical details

One constant decides it: `CONTENT_SCREENING_AVAILABLE = False` in
`content_screening/contracts.py`. Setting it to `True` restores the capability as it was.

### Files modified

| File | Change |
|------|--------|
| `content_screening/contracts.py` | `CONTENT_SCREENING_AVAILABLE` and the typed `ScreeningUnavailableError` (`content_screening_unavailable`, 400). |
| `functions_settings.py` | `normalize_content_screening_availability()` loads stored settings with `enable_content_screening` off, and the loader persists that. `validate_content_screening_settings()` refuses a save that turns it on. Every settings write goes through this validator: classic form, V2 admin save and the screening configuration route. |
| `admin_settings_nav.py` | `WITHHELD_TAB_IDS` leaves the Content Screening tab out of `ADMIN_NAV`. `DECLARED_ADMIN_NAV` keeps every declared tab, so tests can still check the schema against the navigation. |
| `admin_settings_fields.py` | "When to show AI replies" and "When a chat check cannot finish" move from the Content Screening section to Content Safety. Both scanners use them, so they must stay editable. |
| `templates/admin_settings.html`, `templates/admin/_panes/*.html`, `app.py` | The classic page leaves out the screening pane and the Extraction notice through `content_screening_available`. The shared chat behavior fieldset and the `chat_content_settings_present` form marker move to the Content Safety pane. Without that marker, a classic save would ignore every chat content setting. |
| `templates/_content_screening_toolbar.html` | Classic workspace toolbar renders only while screening is on. |
| `v2_ui/.../ScreeningWorkspaceControls.tsx` | The V2 "Screening scans" button renders only while `features.enable_content_screening` is true. |

### What is not changed

- **`content_screening/access.py`** is the application's document authorization layer, despite its name. Every document read, search and download goes through it, so it is unchanged.
- **Documents enrolled while screening was on keep their marker and their hold.** A held document stays unavailable. Its owner can still delete it, because `prepare_document_deletion()` does not depend on the switch, and re-upload it, which now takes normal processing. `/content-review` is still reachable by URL for reviewers. Releasing held documents in bulk was left out on purpose. A hold can come from findings that need a reviewer, and an enrolled document's readable copy can be a published derivative rather than the original.
- The screening routes, scheduler, review pages and stored policies are unchanged. They do nothing while the switch is off.

## Testing

- New: `functional_tests/test_content_screening_release_withheld.py` covers loading, the refused save, other saves that still validate, the navigation, where the shared fields now live, the classic templates and the workspace controls.
- Updated so they still test the capability as it will return: `test_content_screening_settings_api.py` and `test_content_screening_empty_policy.py` (through its loader) run with `CONTENT_SCREENING_AVAILABLE` set to `True`, and `test_content_screening_admin_settings_fix.py` reads `DECLARED_ADMIN_NAV`.
- Updated to treat a withheld tab as declared: `test_admin_settings_fields_registry_integrity.py`, `test_v2_admin_appearance_parity.py`, `test_v2_admin_workspaces_parity.py`, `test_v2_admin_security_parity.py`. `test_app_settings_store_consistency.py` supplies the new names its loader reads.
- `functional_tests/cosmos_response_boundaries.json` was re-reviewed for the module digest change in `functions_settings.py` and the import digest change in `test_content_screening_settings_api.py`. No storage call or response consumer changed.

### Known limitation

The browser suites `ui_tests/test_content_screening_classic.py`, `test_v2_content_screening.py` and `test_content_screening_policy_parity.py` turn screening on through the admin UI, so they cannot pass while it is withheld. CI does not run them. They apply again once the constant is `True`.

## Validation

| | Before | After |
|---|---|---|
| Turn screening on (any admin surface or API) | Saved | `400 content_screening_unavailable` |
| Stored `enable_content_screening: true` | New uploads enrolled | Loaded and persisted as off |
| Admin Settings, Security group | Content Screening tab | No tab; chat check behavior under Content Safety |
| Workspace pages | Screening toolbar / "Screening scans" button | Not shown |
| Previously held document | Held | Held; can be deleted |
