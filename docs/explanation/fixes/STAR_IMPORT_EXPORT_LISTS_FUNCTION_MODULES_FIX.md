# Star Import Export Lists for the Function Modules Fix

**Version: 1.0.216**

Fixed in version: **1.0.216**, recorded in `application/single_app/config.py`.

## Issue

Twelve function modules were star-imported (`from functions_group import *`) but
defined no `__all__`. A star import of such a module hands the importer every
public name the module binds, including the names it imported itself (`logging`,
`copy`, `log_event`, Cosmos containers from `config`, helpers from other modules).
Importers came to rely on those names without importing them, so a change to one
module's imports could break another module that never mentioned it. CodeQL
reports each such star import as `py/polluting-import`: 26 of the 68 open alerts
are star imports of these twelve modules.

## Root cause

The modules were written before the codebase used explicit export lists. 1.0.198
and 1.0.206 gave `config`, `functions_authentication`, `functions_settings`,
`functions_documents` and `functions_logging` an `__all__`; these twelve were
the function modules left (stage 2a of the import layering plan; the 42 route
modules that `app.py` star-imports are stage 2b).

## Technical details

### Export lists

Each module gets a literal `__all__` of its own definitions that another module
takes from it, through a star import or by name. Nothing a module imports is
listed: a module that uses `logging` or `log_event` imports it itself.

| Module | Names |
|---|---|
| `functions_activity_logging` | 2 |
| `functions_appinsights` | 3 |
| `functions_approvals` | 14 |
| `functions_chat` | 1 |
| `functions_content` | 19 |
| `functions_global_actions` | 5 |
| `functions_group` | 16 |
| `functions_notifications` | 10 |
| `functions_personal_actions` | 13 |
| `functions_prompts` | 7 |
| `functions_public_workspaces` | 16 |
| `functions_search` | 4 |

### Names importers now import directly

Twelve names reached a module only through one of these star imports. Each
importer now imports the name itself, above its first star import:

| Importer | Names | From |
|---|---|---|
| `functions_documents` | `Any`, `Dict` | `typing` (were reaching it through `functions_search`) |
| `functions_public_workspaces` | `copy`, `MatchConditions` | `copy`, `azure.core` (through `functions_group`) |
| `route_backend_chats` | `logging` | through `functions_chat` |
| `route_backend_control_center` | `cosmos_approvals_container` | `config` (through `functions_approvals`) |
| `route_backend_groups` | `log_event` | `functions_appinsights` (through `functions_group`) |
| `route_backend_notifications` | `logging` | through `functions_notifications` |
| `route_backend_plugins` | `cosmos_global_actions_container`, `cosmos_personal_actions_container` | `config` (through the two action modules) |
| `route_frontend_chats` | `extract_docx_comments`, `format_word_comments_section` | `functions_office_media` (through `functions_content`) |

### Files modified

- The 12 modules above and the 8 importers.
- `functional_tests/test_module_all_exports.py`: the 12 modules join
  `CHECKED_MODULES`, so their lists are kept exact.
- `functional_tests/cosmos_response_boundaries.json`: `module_sha256` refreshed
  for the owners in the changed modules, and the source-only review of 32 owners
  renewed. No owner's own code changed; each renewed contract records that.
- `functional_tests/import_layers.json`: the 12 modules leave
  `star_targets_without_all`.

## Validation

`test_module_all_exports.py` checks, without importing the application, that each
of the 17 checked modules' `__all__` lists exactly the names other modules take
from it, that each listed name is bound on every path and is not one of the
module's own imports, and that no module lost a name it reached through a chain of
star imports. Before the importer changes it reported the 12 lost names above;
after them it reports none.

The import layering guard (1.0.214) listed these twelve modules under
`star_targets_without_all` in `functional_tests/import_layers.json`. This change
takes them off the list, which goes from 54 to 42 entries: the 42 route modules
that `app.py` star-imports.
