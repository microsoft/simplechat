# Code Scanning Quality Notes and Warnings Fix

**Version:** 1.0.106

## Issue

CodeQL code scanning reported about 3,100 open quality alerts (notes, warnings and a few errors), not counting security alerts. 781 of them are `py/cyclic-import` and 226 are `py/polluting-import`. Both are about how the modules import each other, and need a separate restructuring, so this change leaves them open.

The other 2,099 alerts were reviewed one rule at a time. Most were fixed in the code. The rest are dismissed in GitHub with a reason on each alert.

## Root Cause

The application and its functional tests grew quickly, and over time collected:

- Imports, local variables, module globals and JavaScript functions that nothing uses any more.
- `except ...: pass` handlers that do not say why the error is ignored.
- Files opened with `open(...)` and not closed.
- Functions that return a value on some paths and fall off the end on others.
- Asserts in tests whose expression also does the work being tested, which `python -O` would skip.
- Unreachable code after `raise` or `return`, duplicate checks and repeated dictionary keys.

None of these was causing a known bug. A few hid one, listed under Behavior Changes below.

## Technical Details

### What Was Fixed

| Rule | Fixed | How |
|------|-------|-----|
| `py/unused-import` | 349 | Removed. Imports that another module reaches through `from M import *`, that a test imports by name, that register a pytest fixture, or that sit in a `try` block are kept. |
| `py/unused-local-variable` | 258 | Removed. Where the right-hand side has a side effect, the call is kept without the name. |
| `py/empty-except` | 116 | Each `pass` has a comment saying why the error is ignored. Unused `as ex` names were dropped. |
| `py/mixed-returns` | 66 | Bare `return` became `return None`, and functions that fell off the end return `None` explicitly. |
| `py/file-not-always-closed` | 48 | `with open(...) as ...:` blocks. |
| `py/side-effect-in-assert` | 36 | The call runs first and the assert checks its result. |
| `py/unnecessary-lambda` | 25 | Replaced by the function itself, such as `bool`. |
| `py/implicit-string-concatenation-in-list` | 11 | Wrapped in parentheses so the joining is visible. |
| `py/unused-global-variable` | 8 | Removed. |
| `py/unreachable-statement`, `py/multiple-definition`, `py/uninitialized-local-variable` | about 20 | Dead code removed and variables set before the `try`. |
| `py/duplicate-key-dict-literal` | 5 | The earlier, overwritten entries removed. The values in effect are unchanged. |
| `py/imprecise-assert` | 7 | `assertTrue(a <= b)` became `assertLessEqual(a, b)`. |
| Other Python rules | about 15 | `exit()` became `sys.exit()`, a `return` inside `finally`, a redundant comparison, nested loop variables that shadowed the outer loop, a bare `except:`, unnecessary `pass` statements and commented-out code. |
| JavaScript rules | about 90 | Unused functions, variables and imports removed; duplicate object properties; missing semicolons; a duplicate comparison; redundant null checks. |

### Behavior Changes

- `route_backend_chats.py`: `_release_chat_destination_lease` returned from its `finally` block, which would have swallowed an exception from the lease release. The dispatch now runs under an `if`, with no `return` in `finally`.
- `route_backend_documents.py`, `route_backend_group_documents.py`, `route_backend_public_documents.py`, `route_external_public_documents.py`: the temporary upload path is recorded before `file.save`, so a save that fails part way is still cleaned up.
- `route_backend_control_center.py`: `enhance_public_workspace_with_activity` no longer runs a Cosmos query whose results were never read. The Cosmos response inventory records the change.
- `route_backend_public_documents.py`: invalid `page` and `page_size` values are caught as `TypeError` or `ValueError` rather than by a bare `except:`.
- `chat-messages.js`: when a message is not found, the toast says the messages are being reloaded and the messages reload directly.

### What Was Dismissed

Each dismissed alert has a reason in GitHub:

- **False positive**: unreachable or uninitialized code reported in tests where a context manager or `pytest.skip` ends the block, `...` bodies of `Protocol` methods, module-level caches that are read through `global`, and `js/syntax-error` on Jinja templates.
- **Won't fix**: function-level imports that repeat a module-level import (functional tests run those functions on their own, with only the names they need), `import` and `from ... import` of the same module, imports of a module attribute that can change, overridden class attributes, vendored DataTables, Bootstrap and SimpleMDE files, imports marked `# noqa: F401` because they register fixtures or re-export names, lambdas that rely on late binding, and names that functional tests check for in the source.
- **Used in tests**: alerts in functional test HTML fixtures and test-only patterns, and imports in tests that look unused but are needed: pytest fixtures such as `connect_options`, and names used by application code that a test runs inside its own module namespace.

### Files Modified

About 500 files under `application/single_app/`, `application/single_app/static/js/`, `functional_tests/` and `ui_tests/`. The changes are mechanical except for the behavior changes listed above.

## Testing

- `functional_tests/test_code_scanning_quality_cleanup.py` checks the application code for empty exception handlers without a comment, bare `except:` clauses, repeated dictionary keys, `return` inside `finally`, and `exit()` in `app.py`.
- Every changed Python file compiles, and ruff reports no new undefined or unused names compared with the base.
- Every changed JavaScript file passes `node --check`.
- The functional tests that changed were run, and the pull request runs the tests that the change affects.

## Validation

Before: 2,099 open quality alerts outside the two import-structure rules. After: the fixed alerts close when the change reaches `main`, and the rest are dismissed with a reason. `py/cyclic-import` and `py/polluting-import` remain open for separate work.
