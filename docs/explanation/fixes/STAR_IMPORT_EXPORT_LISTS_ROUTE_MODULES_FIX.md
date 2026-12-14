# Star Import Export Lists for the Route Modules Fix

**Version: 1.0.217**

Fixed in version: **1.0.217**, recorded in `application/single_app/config.py`.

## Issue

`app.py` star-imports 42 route modules (`from route_backend_chats import *`) to
reach each module's `register_route_*` function. None of them defined `__all__`,
so each star import also copied every public name the route module bound into
`app.py`: Flask helpers, Cosmos containers, settings functions and everything the
route module had itself star-imported. `app.py` came to rely on two of those names
without importing them. CodeQL reports each of the 42 star imports as
`py/polluting-import`, 42 of the 68 open alerts.

## Root cause

The route modules were written before the codebase used explicit export lists.
This is stage 2b of the import layering plan; stage 2a (1.0.216) gave the twelve
star-imported function modules their lists.

## Technical details

### Export lists

Each of the 42 route modules gets a literal `__all__` holding its registration
function, the only name another module takes from it through the star import:
`register_route_backend_chats`, `register_route_frontend_workspace`, and so on.
`route_external_health` lists two, `register_route_external_health` and
`register_no_auth_health`.

Names that other modules import from a route module by name
(`from route_backend_chats import _create_personal_conversation`) do not depend
on `__all__` and keep working.

### Names app.py now imports directly

`app.py` used `swagger_route` and `get_auth_security` from `swagger_wrapper` for
its own routes, but received them only through `from route_external_health import *`.
It now imports them with `register_swagger_routes` on the existing
`from swagger_wrapper import ...` line. That line runs after the route modules,
which already load `swagger_wrapper`, so startup import order does not change.

### Files modified

- The 42 route modules and `app.py`.
- `functional_tests/test_module_all_exports.py`: the 42 route modules join
  `CHECKED_MODULES`, so their lists are kept exact.
- `functional_tests/cosmos_response_boundaries.json`: `module_sha256` refreshed
  for the owners in the changed modules, and the source-only review of 27 owners
  renewed. No owner's own code changed; each renewed contract records that.
- `functional_tests/import_layers.json`: the 42 route modules leave
  `star_targets_without_all`, which is now empty.
- `functional_tests/test_all_executor_fixes.py`: took Flask's `current_app` as
  `app.current_app`, which only worked because the route star imports passed it on.
  It now imports `current_app` from `flask`. No other test reads a name from `app`
  that `app.py` no longer binds.

## Validation

`test_module_all_exports.py` checks, without importing the application, that every
checked module's `__all__` lists exactly the names other modules take from it,
that each listed name is bound on every path, and that no module lost a name it
reached through a chain of star imports. Before the `app.py` change it reported
`swagger_route` and `get_auth_security`; after it, nothing.

The import layering guard (1.0.214) listed these 42 modules under
`star_targets_without_all` in `functional_tests/import_layers.json`. With stage 2a
already in, this change takes them off and the list is empty: every module that is
star-imported now defines `__all__`, and the guard fails any new star import of a
module without one.
