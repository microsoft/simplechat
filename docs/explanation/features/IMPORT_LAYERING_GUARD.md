# Import Layering Guard

Implemented in version: **1.0.214**
Locked in version: **1.0.404**: the allow-list is gone, and any upward import or cycle fails.

## Overview and Purpose

`application/single_app` has 792 Python modules and, before this change, no rule
about which module may import which. Imports at the top of files form no cycle,
which is why the application starts. The cycles were hidden inside functions:
about 1,660 `import` statements and 149 `importlib.import_module("name")` calls
run when a function is first called. Counting those, 290 modules sat in import
cycles, 278 of them in one knot that held settings, sign-in, Key Vault, groups,
documents, the workflow engine and orchestration. CodeQL reports them as
`py/cyclic-import` (787 open alerts) and the star imports without `__all__` as
`py/polluting-import` (68).

The guard (1.0.214) added the rule and the test that enforces it, and changed no
application code. Every module gets one of five bands. A module imports only from
its own band or a lower one, and the imports form no cycle. The imports that
break the rule today are listed, and the list may only shrink, so the problem
stopped growing, and later changes removed the listed imports one group at a
time. 1.0.310 removed the last one. 1.0.404 locks the guard: `import_layers.json` has
no allow-list and no list of star targets without `__all__`, and the guard fails
on any key it does not know, so an exemption cannot be added back. Every import
that points upward or closes a cycle fails the pull request.

Dependencies: none. The test uses `ast` from the standard library and never
imports the application.

## Technical Specifications

### The bands

| Band (lowest first) | Modules | What it holds |
|---|---|---|
| base | 350 | Modules with no import path to `config`: contracts, policies, the telemetry client (`functions_appinsights`, which `config` itself imports), the settings cache and store, pure helpers |
| platform | 5 | `config`, `functions_settings`, `functions_authentication`, `functions_keyvault`, `functions_mcp_server_config` |
| services | 338 | Everything else that reaches `config` and registers no routes: documents, groups, search, agents, workflows, orchestration |
| routes | 97 | The `route_*` modules |
| app | 2 | `app`, `gunicorn.conf` |

The bands follow the measured import graph, not module names. A name-based
layering (routes above orchestration above features above platform) would need
hundreds of exceptions: 124 of the 141 orchestration and workflow modules are pure
code that never reaches `config`. With these five bands every one of the 4,392
module-level import links already points to the same band or lower. Finer bands
inside services can be added later by editing the band file.

### Files

| File | What it does |
|---|---|
| `functional_tests/test_import_layering.py` | Builds the import graph from source and runs the checks below. Inline self-tests cover each check on small fake module sets. `--update` gives new modules their band and drops entries that are gone. |
| `functional_tests/import_layers.json` | The bands, the band of every module, rules for the band of a new module, and `loaders`. It takes no other key: the allow-list (`allowed_links`) and `star_targets_without_all` were removed at 1.0.404. One entry per line, so a change shows as a small diff. |
| `scripts/check_import_layers_shrink.py` | Fails a pull request when `loaders` gains an entry compared with the base branch. Until 1.0.404 it also covered `allowed_links` and `star_targets_without_all`. |
| `.github/workflows/functional-test-suite.yml` | Runs the shrink script in the `known-failures-shrink-only` job. |
| `scripts/select_tests.py` | Any change to any module can break the layering, so `test_import_layering.py` runs on every pull request. From 1.0.214 it was on the `ALWAYS_RUN` list; from 1.0.234 the selector finds it by rule, like every test that lists a folder. It takes about 10 seconds. |

### What counts as an import

- `import x`, `from x import y`, `from . import y`, star imports: a link from the
  importing module to the project module named. `from pkg import sub` links to
  `pkg.sub` when `sub` is a module.
- The same statements inside a function, a method or a `try` block. A cycle hidden
  in a function is still a cycle: it runs the first time the function is called.
- `importlib.import_module("literal")` and `__import__("literal")`. CodeQL does not
  see these; 22 of the listed links are written this way.
- Not counted: imports under `if TYPE_CHECKING:` (they never run), and imports of
  packages outside `application/single_app`.
- `import_module(name)` with a computed name: allowed only in a module listed under
  `loaders`, which says what it loads. Three exist: the plugin loader and the
  logged plugin loader, which find plugin modules by file name or manifest, and
  `functions_document_transform`, which loads a format adapter chosen at run time.
  What they load is not in the graph.

### The checks

1. Every module has a band, and no band entry names a module that is gone.
2. `import_layers.json` has only the keys the guard knows (`LAYERS_KEYS`); an
   `allowed_links` list, or any other exemption, fails.
3. Every import points to the same band or lower.
4. The imports form no cycle. A failure prints the cycle as a path of `file:line`
   imports.
5. A computed `import_module` call is made only by a declared loader, and every
   declared loader still makes one.
6. Every star-imported module defines `__all__`.

Until 1.0.404 checks 3 and 4 skipped the links on the allow-list, a listed link that was
gone or no longer needed failed, and a star target on `star_targets_without_all` was exempt
from check 6.

### The starting lists (1.0.214 to 1.0.310)

Measured on Development at 1.0.213:

- `allowed_links`: 173 links (277 import statements in 80 importing files). 77
  point to a higher band; 96 close a cycle inside a band. This is the 174 links of
  the measured plan, less six that no longer close a cycle once the others are
  listed, plus three that the new `functions_workflow_deliverables` module (1.0.210)
  added, plus two that the workflow file-branch fix (1.0.213) added to it: the
  merged file's name now reads `functions_workflow_merge` (a higher band) and
  `functions_document_actions` (which closes a cycle).
- `star_targets_without_all`: 54 modules, 42 of them route modules that `app.py`
  star-imports. These are the 68 `py/polluting-import` alerts.
- `loaders`: 3.

### How a listed link is removed

Each listed link is fixed in the code by one of three mechanisms, chosen per
imported name:

| Test, in order | Mechanism |
|---|---|
| The importer is a platform module (settings, secrets, sign-in calling up), or a dispatcher that many of its owners' callers import (the generated artifact sources) | **Register once at startup**: the module calls a named hook from `platform_hooks`, which has no default. `platform_hook_registration` registers each hook when a process entry imports it (`app.py`, `simplechat_scheduler.py`, and the test process through `functional_tests/conftest.py`); each hook imports its owner when called, as the local import it replaces did. A hook called before it is registered raises `PlatformHookNotRegisteredError`, which derives from `BaseException` so an `except Exception` handler cannot swallow it. |
| The imported definition, with everything it uses, has no import path back to the importer | **Move it down** to a module in the band of its own highest dependency. The old module keeps the name importable from the new home. |
| Otherwise | **Pass it in** as an argument: the lower function takes the value or callable; the higher caller supplies it. No default that imports. |

There is no fallback. A link that fits none of the three is a design question.

Moving code down can free the modules that held it. A module that sat in a low
band only because a lower module imported it may then rise: edit its band in
`import_layers.json`, together with any lower-band module that imports it, and
keep the change only if the test still passes. `--update` never raises a band;
after a raise it drops the links that no longer point upward. 1.0.228 raised 28
modules from base to services this way, and the list went from 173 to 154 links.
1.0.233 moved four more pure pieces out of modules `functions_settings` imported,
raised eleven modules and replaced the platform's ten upward calls with hooks: the
list went to 144 links, and none has a platform module at either end.
1.0.235 gave the workflow stores three modules of shared definitions, passed two
functions in from above as required arguments and raised six modules: the list went
to 134 links.
1.0.236 gave the shared helpers twelve modules of their own, ten below the modules
that held the code and two above, and raised one module: the list went to 112 links.
1.0.256 moved the functions services took from route modules into sixteen modules, most of
them out of the chat route: the list went to 98 links, and none ends at a route.
`test_route_layering.py` also refuses a route's module name held as a string below the routes
band, because a `sys.modules` lookup is a dependency this guard does not see.
1.0.267 moved four pieces below the agent runtimes, the kernel loader and the MCP plugin: the
list went to 90 links.
1.0.274 moved nine pieces below the modules that read a workflow's saved results: the list went to
76 links.
1.0.283 split the workflow runtime from its background worker and moved three pieces below the runtime,
plan replay and chat execution: the list went to 58 links.
1.0.295 passed the four workflow step preparers to the plan validator as one required object, and moved
the workflow availability checks below the capability registry: the list went to 52 links.
1.0.303 moved the lease helpers, the chat Analyze cleanup and the chat file cleanup below collaboration
storage, plan revision and recovery, moved deleting a shared conversation's Orchestrate backing above
them, and passed that deletion and recovery's output cleanup in as required arguments: the list went
from 52 to 42 links.
1.0.304 moved the document revision and tag filter helpers below `functions_documents`, and passed
provenance's summary reader to `get_document` instead of importing it: the list went from 42 to 34 links.
1.0.305 passed the document helpers to screening publication instead of importing them: the list went
from 34 to 33 links.
1.0.306 moved six orchestration step contracts (the source manifest resolver, the document transformation
preparation, the native computation contract, the image readiness check, the saved workflow catalog lookup
and the workflow run outcomes) below the modules that use them, and the image edit capability below the image editor: the list went from 33 to 23 links.
1.0.307 moved the planner client and its base error, the checkpoint error, and the external directory and
configuration errors below the modules that use them: the list went from 23 to 18 links.
1.0.308 moved the workflow run item ids, the saved report checks, the alert signals and the chat image
upload below their users, and passed the saved Analyze uploaders and the workflow file uploader in as
required arguments: the list went from 18 to 12 links.
1.0.309 moved the scan job lease fence below the screening repository, and the scan pipeline, the job
runner and the review decisions above the screening service into `content_screening.document_scans`, with
the document intake entry points above both in `functions_document_intake`: the list went from 12 to 8
links.
1.0.310 moved nine small pieces, among them the native compute callback, the document publication
views, the runtime usage recorder and the orchestration output's source binding, and gave the
generated artifact sources six startup hooks to their owners: the list went from 8 to 0 links.
1.0.404 removed the empty `allowed_links` and `star_targets_without_all` lists from the band file
and the guard, which now fails on any key it does not know. CodeQL's `py/cyclic-import` and
`py/polluting-import` were at 0 open alerts.

## Usage Instructions

### When the test fails

- **A new module has no band.** Run
  `python functional_tests/test_import_layering.py --update`. It gives the module
  the lowest band its imports allow: `route_*` modules go to routes, a module that
  imports a platform module goes to services, and otherwise the highest band it
  imports from. Review the result and commit the band file.
- **An import points to a higher band, or the imports form a cycle.** Fix the code
  with one of the three mechanisms above. There is no list to add it to.
- **`import_layers.json` has a key the guard does not know.** Remove it. An
  exemption list is not a fix; the three mechanisms are.
- **A star-imported module has no `__all__`.** Give it an `__all__` of its own
  definitions that other modules take through the star import.

### Running it

```bash
python -m pytest functional_tests/test_import_layering.py
python functional_tests/test_import_layering.py            # same checks, plain output
python functional_tests/test_import_layering.py --update   # bands for new modules; drop gone modules
python scripts/check_import_layers_shrink.py --base origin/Development
```

## Testing and Validation

- `test_import_layering.py`: four self-tests on inline module sets (which imports
  are recorded; upward links and cycles fail until the code changes; an
  `allowed_links` list in the band file fails and exempts nothing; new and gone
  modules, undeclared loaders and star targets without `__all__`), one test of the
  shrink script, and the check of the real application.
- The per-change layering tests (`test_*_layering.py`, `test_import_layering_small_links.py`)
  check that the band file has no `allowed_links` key, alongside their own checks
  of where moved definitions live.
- `test_functional_suite_ci_runner.py` checks that a planner change selects this test, and
  the workflow step.
- Limits: the graph links `import a.b` to `a.b` and not to the package `a`, the
  same model CodeQL's alerts match (786 of 787 alert lines). What a declared loader
  loads by computed name is outside the graph.
