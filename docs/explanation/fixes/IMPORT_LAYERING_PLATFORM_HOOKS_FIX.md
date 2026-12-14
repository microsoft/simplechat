# Import Layering: Platform Hooks Fix

**Version: 1.0.232**

Fixed in version: **1.0.232**, recorded in `application/single_app/config.py`.

## Issue

The platform band holds `config`, `functions_settings`, `functions_keyvault`,
`functions_authentication` and `functions_mcp_server_config`. Most of the
application imports them, so any import from a platform module up into a
service, or from a module below the platform up into it, closes an import cycle.
After stage 3a, ten such links were left on the import layering guard's
allow-list (`functional_tests/import_layers.json`):

| Link | What crossed |
|---|---|
| `functions_settings` → `content_screening.service` | `initialize_screening_policy`, `validate_screening_configuration` |
| `functions_settings` → `functions_embedding_compatibility` | `embedding_settings_write_guard` |
| `functions_settings` → `functions_global_agents` | `get_all_global_agents` |
| `functions_settings` → `functions_authentication` | `get_current_user_id`, `get_user_profile_image` |
| `functions_keyvault` → `functions_keyvault_reminders` | three reminder functions |
| `functions_keyvault` → `functions_model_endpoint_app_identity` | `resolve_application_identity_for_use` |
| `functions_cosmos_throughput` → `config` | `authority`, `resource_manager`, `credential_scopes` |
| `functions_web_iq` → `functions_keyvault` | the Web IQ credential lookup |
| `functions_service_health` → `functions_settings` | `get_settings`, `update_settings` |
| `functions_workflow_limits` → `functions_settings` | `get_settings` |

## Root cause

The first six are real calls from the platform up into services: saving settings
checks embedding compatibility and content screening, reading user settings
fetches a profile image and the first global agent, and Key Vault syncs secret
reminders and applies the application identity rule. They were written as
imports inside functions to dodge the cycle at load time. The cycle was still
there.

The last four modules sat below the platform only because `functions_settings`
imported one pure piece of each at the top of its file: the Web IQ settings
readers, the Cosmos throughput defaults, the service-health defaults, and the
workflow limit defaults and validators. Their own reads of settings, `config` and
Key Vault then pointed up.

## Technical details

This is stage 3b of the import layering plan.

### Move it down: four leaf modules

| New module | Holds | Imports |
|---|---|---|
| `functions_web_iq_policy` | `get_web_search_provider`, `get_web_iq_config`, `web_iq_policy`, `WebIQError`, the endpoint and media-mode constants | none |
| `functions_cosmos_throughput_defaults` | `get_default_cosmos_throughput_settings` and the default RU and database name constants | `os` |
| `functions_service_health_defaults` | `get_default_service_health` and its two keys | none |
| `functions_workflow_limit_policy` | the workflow and chat orchestration limit defaults, bounds and validators, `WorkflowLoopInputError`, `WorkflowLoopLimitError` | none |

None of them reads settings, Cosmos or the network. The code moved as it was. The
old modules import every moved name back, so existing imports keep working and
return the same objects. `functions_settings` imports from the leaf modules, and
the four old modules rise from base to services, where their reads of settings,
`config` and Key Vault point down.

The plan named "pass it in" for the service-health and workflow-limit reads. Moving
the pieces down needs no caller change; passing settings in would have added an
argument to about 20 call sites. The departure is recorded in the plan.

### Register once at startup: ten hooks

`platform_hooks` (base band) names the ten functions the platform calls upward and
holds them in a registry:

- `register_platform_hooks(**hooks)` accepts only the ten names, and only callables.
- `platform_hook(name)` returns the registered function. A name that was never
  registered raises `PlatformHookNotRegisteredError`.
- There is no default and no fallback import.

`platform_hook_registration` imports the ten functions from their owners and
registers them when it is imported. `app.py` and `simplechat_scheduler.py` import
it at module level, so both process entries register every hook before any
request or job runs. The module also checks, at import, that no hook was left
out.

`functions_settings` and `functions_keyvault` now call `platform_hook(...)` where
they used to import. The functions called, their arguments and the handlers
around them are unchanged. The ImportError fallback that imported
`application.single_app.functions_authentication` is gone; the hook is the one
path.

`PlatformHookNotRegisteredError` derives from `BaseException`. Two of the hook
calls (the profile image and the first global agent in `get_user_settings`) sit
inside `except Exception` handlers that log and continue, and `update_settings`
has one around the whole save. An error derived from `Exception` would be logged
and swallowed there; this one passes through them, so a process that forgot to
register fails loudly. A test also checks that no hook call sits inside a bare
`except` or `except BaseException`.

### Bands and allow-list

- New modules: the four leaf modules and `platform_hooks` in base,
  `platform_hook_registration` in services.
- Raised from base to services: `functions_cosmos_throughput`,
  `functions_service_health`, `functions_web_iq`, `functions_workflow_limits`, and
  with it its importers `functions_workflow_assist`,
  `functions_workflow_assist_limits`, `functions_workflow_assist_operations`,
  `functions_workflow_document_selection`, `functions_workflow_handoff_builder`,
  `functions_workflow_identity` and `functions_workflow_journal`.
- `allowed_links` goes from 154 to 144. No allowed link has a platform module at
  either end any more.

### CodeQL

CodeQL's open `py/cyclic-import` count on Development is 801. A model of its rule
(an import between two modules of one strongly connected component) expects about
548 after stages 3a and 3b, because `functions_settings` and `functions_keyvault`
are no longer in a cycle with the services they call.

### Files modified

- New: `functions_web_iq_policy.py`, `functions_cosmos_throughput_defaults.py`,
  `functions_service_health_defaults.py`, `functions_workflow_limit_policy.py`,
  `platform_hooks.py`, `platform_hook_registration.py`.
- `functions_web_iq.py`, `functions_cosmos_throughput.py`,
  `functions_service_health.py`, `functions_workflow_limits.py`: the moved
  definitions are replaced by imports from the leaf modules.
- `functions_settings.py`: four import lines point at the leaf modules, and seven
  local imports become hook calls.
- `functions_keyvault.py`: two local imports become hook calls.
- `app.py`, `simplechat_scheduler.py`: import `platform_hook_registration`.
- `functional_tests/import_layers.json`: six new modules, eleven modules raised,
  ten links removed.
- `functional_tests/cosmos_response_boundaries.json`: `get_user_settings` and
  `update_user_settings` re-reviewed (their bodies call hooks; their Cosmos reads,
  writes and response use are unchanged), and `module_sha256` refreshed for the
  settings and Key Vault owners.
- `functional_tests/test_platform_hooks_registration.py` (new): an unregistered hook
  passes through `except Exception`; registration accepts only known names and
  callables; every hook is called and every call names a hook; no hook call sits
  under a handler that catches `BaseException`; the registration module registers
  each hook from its owner; both process entries import it at module level.
- `functional_tests/test_app_settings_import_boundaries.py`: the probe that proves
  `functions_settings`' imports load without configuration now loads the four leaf
  modules and `platform_hooks`, and calls them.

## Validation

- `test_import_layering.py`: 6 passed; 144 allow-listed links.
- `test_platform_hooks_registration.py`: 7 passed.
- `test_app_settings_import_boundaries.py`: 10 passed.
- `test_module_all_exports.py`: 3 passed.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- Admin settings stay unsanitized and every other settings path still goes
  through `sanitize_settings_for_user`: neither function nor any route changed.
