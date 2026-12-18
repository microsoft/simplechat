# Unbound Names Check Fix (v1.0.290)

## Issue

Six names the application read were bound nowhere, so each raised `NameError` or
`UnboundLocalError` when its code ran:

| Module | Name | What failed |
|---|---|---|
| `functions_group_workflows.py` | `datetime`, `timezone` | Deleting a group workflow (fixed in 1.0.281) |
| `functions_workflow_runner.py` | `resolved_workflow` | Resuming a durable run at a completed task whose document action is "choose" (1.0.285) |
| `functions_workflow_runner.py` | `copy` | A "choose" task in a run that is not durable (1.0.286) |
| `functions_data_management.py` | `BACKUP_RESOURCE_STATUS_PENDING` | Retrying a backup job that had started (1.0.287) |
| `functions_mcp_server_config.py` | `log_event` | The inbound MCP path check when a probe fails at the network level (1.0.288) |
| `functions_global_agents.py` | `save_settings` | Saving the default global agent at startup (1.0.289) |

Three test files read names they did not import either: `pytest` in
`test_retrieval_citation_system_prompt_restoration.py`, `request` in
`test_yaml_integration_with_inline_schemas.py` and `re` in
`ui_tests/test_manage_group_page_branding.py`.

## Root cause

Nothing in CI looked for a name that nothing binds.

- `scripts/check_names_before_assignment.py` (from 1.0.220) reported a local read before its
  function binds it only when an enclosing function or the module also binds the name. That
  condition caught the run 24 shape, but not `resolved_workflow`, which no outer scope has.
  It also compared source positions, which is not the order Python runs a statement in.
- Nothing reported a module global that the module never binds. pyflakes and ruff report
  thousands of uncertain names in the 63 application modules that use `from x import *`,
  because they do not follow star imports, so their result could not be used as a check.
- Many tests lift a function out of its module with `ast` and run it in a namespace the test
  fills in. The test supplies the name the module forgot, so the test passes.

Fixed in version: **1.0.290**

## Technical details

### Files modified

- `scripts/check_names_before_assignment.py`: two rules, below; parallel over files.
- `.github/workflows/python-syntax-check.yml`: also runs for changes under `deployers/`.
- `functional_tests/test_names_before_assignment_check.py`: extended.
- `functional_tests/test_retrieval_citation_system_prompt_restoration.py`: imports `pytest`,
  which its `__main__` runner uses.
- `functional_tests/test_yaml_integration_with_inline_schemas.py`: the sample Flask route
  imports `request` from Flask, as a real route does.
- `ui_tests/test_manage_group_page_branding.py`: imports `re`, which builds the expected
  class pattern for the download settings section.
- `docs/contributing/testing.md`, `docs/contributing.md`: the check and how to run it.
- `application/single_app/config.py`: version 1.0.290.

The six application findings are fixed by their own pull requests (1.0.281 and 1.0.285 to 1.0.289); this
one adds the check that keeps the class out, and merges after them.

### Rule 1: a local read before its function binds it

A name bound anywhere in a function is local to the whole function. The check now reports any
read of such a name that runs before every binding of it in the function, whether or not an
outer scope has the name.

"Before" follows evaluation order. The check walks each function's body the way Python runs it:

- an assignment runs its value before its targets, so `total = total + 1` is a read before
  binding, and `count += 1` reads `count` first;
- `x if (name := f()) else y` runs the condition first, so `name` is bound before `x` reads
  it (the application has two of these, which a source-order rule reports wrongly);
- a for loop evaluates its iterable, then binds its target;
- a list, set or dict comprehension runs where it stands, so its reads of the function's names
  count, and `:=` inside it binds in the function; a generator expression runs past its first
  iterable only when consumed, and lambda and nested function bodies run later, so their reads
  do not count;
- names declared `global` or `nonlocal` are not local, and a local annotation is never
  evaluated.

A value carried from one loop pass to the next is read before it is bound on the first pass, so
it is reported. Set it before the loop.

### Rule 2: a module global nothing binds

The compiler's own scoping (`symtable`) gives every name a module reads as a global, from module
level or from inside a function or class. Each must be:

- bound by the module: assigned, imported, defined, or assigned in a function under `global`;
- exported by one of the module's star imports; or
- a builtin, or a name every module has (`__file__`, `__name__` and so on).

`from x import *` is resolved from source, never by importing. The target is looked for next to
the importing file, then in `application/single_app` (the test folders put it on `sys.path`),
then at the repository root; relative star imports are resolved from the package. The target
exports its literal `__all__` (including `+=`, `.extend` and `.append` at module level), or,
when it has none, its public names, which include what its own star imports export. Chains are
followed to the end.

A star import whose target is not in the repository, or whose target's `__all__` is not a
literal, cannot be resolved without guessing. It is reported as an error, and that module's
names are not checked until it is fixed. There are none today.

There is no ignore list.

### Scope and run time

The check scans `application/single_app`, `scripts`, `deployers`, `functional_tests` and
`ui_tests`: about 3,830 files and 77 MB of Python. The workflow runs on changes to any of them.
Files are checked in parallel worker processes (as many as the machine has CPUs, at most eight),
each with its own cache of the star-import targets it has read.

| Run | Files | Time |
|---|---|---|
| Whole scope, 8 workers (development machine) | 3,830 | 18 to 26 s |
| Whole scope, 4 workers (as on a standard GitHub runner) | 3,830 | 39 s |
| Whole scope, 1 worker | 3,830 | 87 s |
| `application/single_app` only, 8 workers | 859 | 10 to 15 s |

Times were taken on a shared development machine with other work running, so they vary by a few seconds. The script prints its own count and time at the end of each run. The scratch version used for the investigation took about two minutes in one process.

### What it does not catch

The check reports names that are missing. It does not report a name that resolves to the wrong
thing: it would not have caught the saved-choice fingerprint mismatch fixed with
`resolved_workflow` in 1.0.285. A name supplied only at run time, through `globals()` or a
module `__getattr__`, is reported as unbound.

## Validation

### Tests

`functional_tests/test_names_before_assignment_check.py`:

- Rule 1: the run 24 shape, an import after the read, a read with no outer binding (the
  `resolved_workflow` shape), a loop-carried value, `x = x + 1` and `x += 1`, a comprehension
  that reads a name bound after it, and a method that reads a class body name. Not reported:
  conditional expressions with `:=`, `global` and `nonlocal`, nested functions, lambdas and
  generator expressions that run later, comprehension variables and `:=` inside a
  comprehension, `with`, `except` and `match` targets, local annotations, and arguments.
- Rule 2: an unbound global; names bound by imports, definitions, `global`, `with`, `except`,
  `for`, `match`, `:=` and class bodies; a class body name read in a method; `global` without an
  assignment; star imports with and without `__all__`, `__all__` extended at module level, a
  two-module chain, relative and application-folder star imports; a star import outside the
  repository, one that reaches such an import through another module, and an `__all__` that is
  not a literal.
- The script's annotations, the workflow's path filters, and a scan of every folder in scope
  that expects no finding.

### Before and after

On Development at 1.0.281, before the other fixes merged, the check reported exactly the
application findings in the table above that were still open (`datetime` and `timezone` were
fixed in 1.0.281), plus the three test files fixed here, and nothing else. The scan of the
repository passes once 1.0.285 to 1.0.289 are in Development. On Development at 1.0.289, with
all six fixes merged, it reports no finding in any of the five folders.
