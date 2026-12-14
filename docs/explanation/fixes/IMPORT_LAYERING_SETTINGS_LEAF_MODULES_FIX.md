# Import Layering: Settings Leaf Modules Fix

**Version: 1.0.219**

Fixed in version: **1.0.219**, recorded in `application/single_app/config.py`.

## Issue

`functions_settings` is a platform module: 216 modules import it, and it builds a
Cosmos client at import time through `config`. Everything it imports at the top
of the file must therefore load without `config` or settings, which puts it in
the base band, below the platform.

Two of those imports took one small pure helper each from a large module:

- `get_default_document_action_capabilities` (a `deepcopy` of a constant) from
  `functions_document_actions`;
- `validate_legacy_plugin_settings_update` (the check that stops retired combined
  Microsoft Graph actions from coming back through a settings save) from
  `json_schema_validation`.

Because of those two imports, both modules and everything they import were held
in the base band. Many of those modules also import settings, configuration or
services inside functions, and each such import was an upward link on the import
layering guard's allow-list (`functional_tests/import_layers.json`).

## Root cause

The helpers lived next to the code that uses them most, not in the lowest module
their own dependencies allow. Neither helper needs anything from the application:
the defaults are constants, and the legacy check uses only `re`.

## Technical details

This is stage 3a of the import layering plan: the "move it down" mechanism of the
guard, applied to the two helpers.

### New leaf modules

| Module | Holds | Imports |
|---|---|---|
| `functions_document_action_defaults` | `DEFAULT_DOCUMENT_ACTION_CAPABILITIES`, `get_default_document_action_capabilities`, the analyze, comparison and merge action types, and the per-action document and row limits the defaults use | `copy` |
| `legacy_action_validation` | `validate_legacy_plugin_settings_update`, `validate_legacy_action_update`, `is_legacy_msgraph_type`, `LegacyActionCreationError`, `LEGACY_ACTION_CREATION_MESSAGE`, `ACTION_MIGRATION_ID_PREFIX` | `re` |

The code moved as it was; no value or condition changed. The old homes import
every moved name back at module level, so `from functions_document_actions import
DOCUMENT_ACTION_TYPE_MERGE`, `from functions_document_analysis import
CHAT_DOCUMENT_ANALYSIS_MAX_DOCUMENTS` and `from json_schema_validation import
LegacyActionCreationError` keep working and return the same objects.
`functions_settings` now imports the two helpers from the leaf modules.

### Bands

With the two imports gone, 28 modules no longer sit under the platform. They move
from the base band to services in `import_layers.json`: the document action,
analysis, comparison and tabular modules, the workflow stores and readiness
checks that `functions_document_actions` reached, `json_schema_validation` and
the action modules it reaches (`functions_agent_delegation`,
`functions_m365_data_lifecycle`, `semantic_kernel_plugins.agent_plugin`), and
`content_screening.access`, `content_screening.engine` and
`content_screening.model`.

A module may rise only when nothing in a lower band imports it, so each was raised
together with its lower importers, and a raise was kept only when the guard still
passed. The two new modules are in the base band.

### Allow-list

`allowed_links` goes from 173 to 154. The 19 links that left were upward imports
from those modules into settings, `config` or services; once the modules are in
the services band they point to the same band and close no cycle.
`scripts/check_import_layers_shrink.py --base origin/Development` reports no new
entries and 19 removed.

### CodeQL

The change moves modules between bands; it does not remove the cycles those
links are part of. CodeQL's open `py/cyclic-import` count on Development is 801.
A model of CodeQL's rule (an import between two modules of one strongly connected
component) expects 800 after this change. Stages 3b to 3d remove the cycles
through the platform.

### Files modified

- `application/single_app/functions_document_action_defaults.py` (new) and
  `application/single_app/legacy_action_validation.py` (new).
- `application/single_app/functions_settings.py`: two import lines.
- `application/single_app/functions_document_actions.py`,
  `functions_document_analysis.py`, `json_schema_validation.py`: the moved
  definitions are replaced by imports from the leaf modules. A comment in
  `functions_document_actions` that explained an import choice by "functions_settings
  imports this module" is removed, since that is no longer true.
- `functional_tests/import_layers.json`: the two new modules, 28 modules raised to
  services, 19 links removed.
- `functional_tests/cosmos_response_boundaries.json`: `module_sha256` refreshed for
  the eight Cosmos owners in `functions_settings`. No owner's code changed and no
  source review needed renewing.
- `functional_tests/test_app_settings_import_boundaries.py`: the probe that proves
  `functions_settings`' imports load without configuration now loads the two leaf
  modules.
- `functional_tests/test_plugin_routes_cosmos_contract.py` and
  `functional_tests/test_group_action_fixture_parity.py`: they run the real legacy
  action checks from source, and now read them from `legacy_action_validation.py`.
- Five test harnesses that run the real document action code from source, a few
  definitions at a time, now take the moved constants from
  `functions_document_action_defaults.py`:
  `test_support/orchestration_research.py` (`document_action_policy_module`, used
  by the orchestration and workflow tests), the `_document_analysis_seams` harness
  in `test_group_workflow_round_trip_preservation.py` (shared by the group workflow
  file-sync tests), `test_mixed_source_hardening.py`,
  `test_workflow_per_document_analysis_mode.py` and
  `test_v2_admin_actions_parity.py`. Without this, 108 test files failed in CI with
  "Missing evaluation definitions in functions_document_analysis.py" or a
  `NameError` on an action type. The application code was not at fault: those
  harnesses read the constants from the file they used to live in.

## Validation

- `test_import_layering.py`: 6 passed; 794 modules (base 324, platform 5,
  services 366, routes 97, app 2), 154 allow-listed links.
- `functions_settings.get_default_document_action_capabilities` returns the same
  dictionary as before, and `functions_settings`' settings, sanitization and admin
  paths are unchanged: the file's only change is two import lines.
- The tests that read, stub or run the moved names pass, among them
  `test_document_action_capability_settings.py`, `test_m365_action_lifecycle.py`,
  `test_m365_settings_ingress.py`, `test_action_route_cosmos_response_contract.py`
  and the two model endpoint tests that stub the settings imports.
- The 212 test files that read, stub or run the moved names, or that failed in the
  first CI run, pass locally (one process per file).
- The full functional suite was run locally again on the fixed commit, as the rule
  for settings changes asks.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
