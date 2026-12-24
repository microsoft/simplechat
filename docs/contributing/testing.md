---
layout: page
title: "Running the tests"
description: "How to set up, run and extend SimpleChat's functional, JavaScript and UI test suites, including in a fork."
section: "Contributing"
permalink: /contributing/testing/
---

Implemented in version: **0.261.491** (`application/single_app/config.py`).

SimpleChat ships three test suites. All of them can run on a developer machine
or in a fork's CI without access to the SimpleChat team's Azure resources.
Tests that do need a live deployment skip themselves and say what is missing.

| Suite | Location | Runner | Needs |
|---|---|---|---|
| Python functional tests | `functional_tests/test_*.py` | pytest | Python packages only |
| JavaScript functional tests | `functional_tests/test_*.js`, `test_*.mjs` | Node's built-in test runner | Node and `npm ci` in `application/v2_ui` |
| UI tests | `ui_tests/test_*.py` | pytest with Playwright | Chromium, `npm ci` and the built v2 SPA, and for some tests a running SimpleChat |

## One-time setup

From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r application/single_app/requirements.txt -r requirements-dev.txt -r ui_tests/requirements.txt
python -m playwright install chromium
```

```powershell
cd application/v2_ui
npm ci
npm run build
```

`npm ci` is needed by the JavaScript tests that load the v2 UI's TypeScript
sources, and by the UI tests that bundle single V2 components with esbuild.
`npm run build` writes the v2 SPA to `application/single_app/static/v2/`
(git-ignored), which the v2 UI tests serve. A few UI tests serve the same build
from `ui_tests/artifacts/orchestration-plan-editor` and
`ui_tests/artifacts/saved-analysis`; `python scripts/run_tests.py ui
--prepare-ui-build` copies it there. Build again after changing the V2 source.

pytest-timeout is optional. When it is installed, `scripts/run_tests.py` stops
any single test after five minutes; without it, only a whole file that runs
longer than `--file-timeout` is stopped. It is not in `requirements-dev.txt`
because new dependencies go through the [dependency pinning](dependency-pinning.md)
review.

## Running the suites

`scripts/run_tests.py` runs each suite with the flags it needs:

```powershell
python scripts/run_tests.py functional
```

```powershell
python scripts/run_tests.py js
```

```powershell
python scripts/run_tests.py ui
```

```powershell
python scripts/run_tests.py all
```

Arguments after `--` go to pytest (or to Node for `js`), for example
`python scripts/run_tests.py functional -- -k image_edit`. The functional suite
runs each test file in its own pytest process, as many at once as the machine
has CPUs (`--jobs N` to change that), and stops a file after 15 minutes
(`--file-timeout SECONDS`). `--shard K/N` runs only every Nth file, starting with
the Kth, which is how CI splits the suite:

```powershell
python scripts/run_tests.py functional --shard 1/8
```

The UI suite runs the same way, one `ui_tests/test_*.py` file per process, and
takes the same `--shard`, `--jobs` and `--file-timeout` options. Browser tests are
heavier than functional tests, so use fewer jobs than CPUs:

```powershell
python scripts/run_tests.py ui --prepare-ui-build --jobs 4
```

`--trace-dir FOLDER` keeps a Playwright trace of each failed test, in one folder per test
file, for tests that use pytest-playwright's `page` fixture. Open a trace with
`python -m playwright show-trace FOLDER/<file>/<test>/trace.zip`. The UI Test Suite workflow
passes `--trace-dir ui-test-traces` and, when a shard fails, uploads that folder as the
`ui-test-traces-shard-K` artifact, kept for three days.

## Cosmos response contracts

The Cosmos Response Contracts workflow (`cosmos-response-contract-check.yml`)
runs on pull requests that change Python, requirements or the Cosmos boundary
inventory. A `review` job checks that every Cosmos storage call and test double
has a current reviewed entry in `functional_tests/cosmos_response_boundaries.json`;
four `contracts (shard K of 4)` jobs run the contract tests that inventory names,
one pytest process per file with the network blocked before collection. The
`cosmos-contracts` check passes only when all five jobs succeed. To run one shard
locally:

```powershell
python scripts/check_cosmos_response_boundaries.py --run-contracts --shard 1/4
```

Leave out `--shard` to run every contract file. See
[the Cosmos boundary rules](https://github.com/microsoft/simplechat/blob/main/.github/instructions/cosmos-response-boundaries.instructions.md).

## Test plan

Changes flow Development → Staging → main (`enforce-branch-flow.yml`). Each step
runs more tests than the one before:

| When | Functional tests | Other test and check workflows |
|---|---|---|
| Pull request into **Development** | The Python test files the change can affect (`scripts/select_tests.py`, below), all JavaScript tests, and the known-failures shrink guard; every UI test file when the change touches the application or the tests' shared code | Python syntax, Swagger routes, XSS sinks, broken access control, Cosmos response contracts, release notes, local browser assets, model catalog contracts (each when its paths change), and the malicious-PR review |
| Pull request into **Staging** | **Every** Python, JavaScript and UI test, and the shrink guards | Swagger routes; the staging UI smoke test when its files change |
| Merge into **Staging** | — (the pull request already ran them all) | The staging UI smoke test (`ui_tests/test_staging_chat_smoke.py`) against the staging deployment |
| Pull request into **main** | **Every** Python, JavaScript and UI test, and the shrink guards | Python syntax, Swagger routes |
| Any time (Actions tab, *Run workflow*) | **Every** test | The XSS and broken-access-control full scans |

Everything runs before Staging, so a test that a Development pull request did not
select still has to pass before the change reaches Staging. If a full run on a
Staging pull request finds a broken test, fix it in a pull request into Development
as usual.

The UI suite (`ui_tests/`, about 500 files) runs in its own workflow, below.
Files that need a live deployment skip there, as they do locally; the staging
smoke test covers the deployed application.

### Which Python tests a Development pull request runs

`scripts/select_tests.py` compares the pull request with Development and selects
a test file when:

* the test file itself changed, or its entry in `known_failures.txt` changed;
* it imports a changed test file, directly or through other test files (shared
  fixtures such as `test_group_document_management.management` live in test
  files);
* it uses a changed module in `functional_tests/test_support/`, directly or
  through another support module;
* it refers to an affected application module **and** uses one of that module's
  affected names, or the URL of an affected route.
  * An application module is affected when it changed, or when it imports an
    affected module and uses one of its affected names. The affected names of a
    changed module are the functions, classes and assignments that changed and
    the ones in the same module that use them. In an importer they are the
    definitions that use them, and so on through the imports.
  * A test refers to a module by importing it, quoting its name
    (`import_module("x")`, `sys.modules["x"]`) or using its path (`x.py`), in
    its own text or in the helper code it imports from other test files and
    from `test_support` (a fixture, a harness class and what those use). A
    Node probe in `test_support` that the test names by file name counts as
    its own text.
  * A test uses a name alone or after a dot (`planner.plan_request`), in its own
    text or in that helper code.

  A version bump in `config.py` therefore selects the tests that read
  `VERSION`, the tests of the functions that write it into what they produce,
  and the tests of `app.py`, which uses it at import. It does not select every
  test that stubs `config`, or the tests that only check a version floor with
  `assert_app_version_at_least`;
* it names a changed template, script, stylesheet or V2 UI file by file name;
* it lists a folder (`os.walk`, `os.listdir`, `glob.glob`, `Path.rglob` and the
  like) in its own code, in the helper code it imports, or in a script of
  `scripts/` that it imports or names in a string. Such a test reads whatever
  files it finds, so it names no module and any change can break it. The selector
  sees this from the code: a new test of this kind runs on every pull request
  without being added to a list;
* or it is `test_functional_suite_ci_runner.py`, which checks the CI itself.

A change to the test infrastructure runs every file. That covers
`functional_tests/conftest.py`, the known-failures plugin, `run_tests.py`,
`select_tests.py`, the requirements files and the workflow. Typical pull requests
select 735 to 850 of the 2,220 files, in eight jobs. A version bump alone selects
735, of which 140 are the tests that list a folder. A
change to something much of the application uses, such as `get_settings` or
anything `log_event` reads, selects 1,200 or more.

The same script answers *which tests cover this file?*:

```powershell
python scripts/select_tests.py --changed application/single_app/functions_documents.py
```

```powershell
python scripts/select_tests.py --base origin/Development
```

The first lists every test that depends on the file (with no base to compare
with, all of the file counts as changed). The second lists what CI will run for
your branch.

### The functional test workflow

The **Functional test suite** workflow
(`.github/workflows/functional-test-suite.yml`) has these jobs:

* `plan` chooses the Python test files and how many jobs to split them across
  (about 100 files per job, at most eight);
* `python (shard K of N)` runs `run_tests.py functional --files-from selected.txt
  --shard K/N`;
* `javascript` runs all JavaScript functional tests with `run_tests.py js`;
* `known-failures-shrink-only` runs `scripts/check_known_failures_shrink.py`,
  which fails the pull request when `functional_tests/known_failures.txt` gains
  an entry, and `scripts/check_import_layers_shrink.py`, which fails it when
  `functional_tests/import_layers.json` gains a loader;
* `functional tests` passes only when all the others passed. It is the one
  check to require in branch protection, since the number of Python jobs varies.

A pull request that breaks a test therefore has to fix it in the same change,
and one that fixes a listed test has to remove its line. A fork gets the same
checks by enabling GitHub Actions.

### The UI test workflow

The **UI test suite** workflow (`.github/workflows/ui-test-suite.yml`) has these
jobs:

* `plan` decides whether the suite runs. Pull requests into Development run it
  when they change anything under `application/`, `ui_tests/` or
  `functional_tests/test_support/`, `run_tests.py`, the shrink guard,
  `requirements-dev.txt` or the workflow: UI tests serve the built V2 UI, read the
  classic templates and scripts, and import application modules, so any
  application change can break one. Pull requests into Staging and main, and
  manual runs, always run it;
* `build` runs `npm ci` and `npm run build` in `application/v2_ui` once and
  shares the build with the shards;
* `ui (shard K of 8)` installs the application, test and UI requirements,
  `npm ci` (for the component harnesses), and Chromium with its system packages,
  then runs `run_tests.py ui --prepare-ui-build --shard K/8 --jobs 3`;
* `known-failures-shrink-only` fails the pull request when
  `ui_tests/known_failures.txt` gains an entry (the change that creates a list
  passes, as there is nothing to compare it with);
* `ui tests` passes only when all the others passed or were skipped. It is the
  one check to require in branch protection.

### What the tests cover

| Suite | Files | Main areas (by file name prefix) |
|---|---|---|
| Python functional | about 2,030 | orchestration (230), V2 UI and APIs (185), workflows (160), group workspaces (120), chat (100), tabular analysis (70), documents (60), public workspaces (60), admin (45), models, Microsoft 365, agents, content screening, data management, Cosmos contracts, Control Center, actions, plugins and MCP |
| JavaScript functional | about 130 | V2 UI logic (`test_v2_*.mjs`), workflow and model connection clients |
| UI (Playwright) | about 500 | V2 pages and workspaces, admin settings, chat; one staging smoke test |

Each test file's header says what it checks and the version it was added in. To
find the tests for a part of the application, use `select_tests.py --changed`
as shown above, or search `functional_tests/` for the module name.

### Open items

Work on the test plan that is not done yet. Check an item off, with the date and
who did it, in the change that finishes it.

- [ ] **Require the `functional tests` check.** In the repository's branch
  settings for Development, Staging and main, add `functional tests` as a
  required status check. Until then nothing blocks a pull request with failing
  tests from merging. Only a repository administrator can change this.
- [ ] **Require the `ui tests` check.** The same setting for the UI test suite
  workflow, once it has run on a few pull requests.
- [ ] **Empty `ui_tests/known_failures.txt`.** 16 entries in 1.0.336. 15 catch
  an application bug and go when it is fixed; one waits for a functional test on
  the other list. See the reason on each line.
- [ ] **Confirm the first Development pull request runs a subset.** The first
  pull request into Development after 0.261.496 should list fewer than 2,000
  files in its `plan` job and finish in about 10 minutes. If it selects too much
  or too little, adjust the rules in `scripts/select_tests.py` and
  [FUNCTIONAL_TEST_SELECTION.md](https://github.com/microsoft/simplechat/blob/main/docs/explanation/features/FUNCTIONAL_TEST_SELECTION.md).
- [ ] **Empty `functional_tests/known_failures.txt`.** 2,451 entries in
  0.261.494; 531 removed in 0.261.496, 414 in 0.261.497, 250 in 0.261.498, 161 in
  0.261.499, 150 in 0.261.505, 41 in 0.261.507, 35 in 0.261.508, 46 in 0.261.511,
  35 in 0.261.512, 44 in 0.261.515, 35 in 0.261.516, 41 in 0.261.517, 42 in 0.261.518, 35 in 0.261.520, 37 in 0.261.521, 37 in 0.261.525, 44 in 0.261.526, 39 in 0.261.538, 38 in 0.261.539, 41 in 0.261.543, 38 in 0.261.544, 41 in 0.261.550 and 36 in 0.261.551, leaving 238. Most of the rest are assertions that fell behind the application
  and tests whose harness lacks a fake Cosmos method; see the reason on each line.

## Running single test files

Running a single file still works both ways:

```powershell
python -m pytest functional_tests/test_message_image_revisions.py -q
```

```powershell
python functional_tests/test_message_image_revisions.py
```

JavaScript test files are run with Node's test runner. Several evaluate ES
modules through `node:vm`, so always pass `--experimental-vm-modules`:

```powershell
node --experimental-vm-modules --test functional_tests/test_workflow_settings_client.js
```

## Tests that need a live deployment

Most functional tests import application modules through the offline seams in
`functional_tests/test_support/` (`app_stubs`, `offline_bootstrap`) and never
touch Azure. A few still import the real `config.py`, which constructs a Cosmos
DB client and contacts the account while doing so. Those files call
`require_live_cosmos(__file__)` from `test_support/live_services.py` and are
skipped unless a Cosmos DB account is configured, either in the environment or
in `application/single_app/.env` (or the file named by `SIMPLECHAT_ENV_FILE`),
exactly as the app itself reads it. Set `SIMPLECHAT_TESTS_OFFLINE=1` to skip them
even when a deployment is configured.

A few older functional tests send HTTPS requests to a locally running app. They
always verify its certificate; for a self-signed development certificate, set
`REQUESTS_CA_BUNDLE` to its file.

When no Cosmos DB account is configured at all, `functional_tests/conftest.py`
lets the real `config.py` import against an in-memory Cosmos client
(`test_support/offline_cosmos.py`), so tests that only need settings and
containers to exist still run. Tests that depend on real data cannot pass that
way and should call `require_live_cosmos(__file__)`.

UI tests come in two kinds:

* **Offline UI tests** serve the built v2 SPA, a bundled component or a local
  Flask app with stubbed services and drive it with Playwright. They need
  Chromium, `npm ci` and the built v2 SPA, nothing else. As in the functional
  suite, `ui_tests/conftest.py` lets a test that imports `config.py` run against
  the in-memory Cosmos client when no account is configured.
* **Live UI tests** drive a running SimpleChat and skip unless
  `SIMPLECHAT_UI_BASE_URL` is set. Most also need a signed-in Playwright storage
  state in `SIMPLECHAT_UI_STORAGE_STATE` (and `SIMPLECHAT_UI_ADMIN_STORAGE_STATE`
  for admin pages).

### Fixtures that answer the page's requests themselves

Many offline V2 tests serve the built page and answer every request it makes from
a route handler in the test (a closed API): a request the handler does not know
is refused and fails the test with the route's name.

While a conversation is open the V2 chat also makes a few requests in the
background (saved Microsoft 365 actions, action credentials waiting for
re-entry, guided questions, orchestration questions). They are listed once, in
`ui_tests/fixtures/v2_pending_action_stubs.py`, and a handler answers them with
one call before it records or routes anything of its own:

```python
from v2_pending_action_stubs import answer_background_poll

def handle(route):
    if answer_background_poll(route):
        return
    ...
```

The V2 Admin Settings page also reads the document readiness checklist on every
load; it is listed in the same file, in `ADMIN_BACKGROUND_READ_PAYLOADS`, and the
shared Admin Settings fixture (`ui_tests/fixtures/v2_admin_settings.py`) answers
it with the same call.

* When the chat or the Admin Settings page gains another background request, add
  its path to `BACKGROUND_POLL_PAYLOADS` or `ADMIN_BACKGROUND_READ_PAYLOADS` in
  that file. Do not answer it in each test file.
* A test about one of these requests answers that path itself before the call.
* A fixture that forwards part of the API to the real Flask routes forwards
  first and calls `answer_background_poll` for the rest.
* Do not add a handler that answers every unknown route. Report the refused
  requests with `unanswered_requests_message(requests)`, which names each route
  and says where it belongs.

## Known failures

Some functional tests fell behind the application and have not been fixed yet.
They are listed in `functional_tests/known_failures.txt`, one per line, each with
a reason:

```text
test_example.py::test_old_wording   # source text check out of date
test_hangs.py                       # whole file: hangs without Cosmos DB
```

* A listed test runs as an expected failure (`xfailed`), so the suite passes
  while only listed tests fail and any new failure stands out.
* A listed test that passes fails the run (`XPASS(strict)`). Remove its line in
  the same change that fixed it. The list can only shrink.
* A listed test with subtests counts as failing while it or any of its subtests
  fails.
* A listed file (no `::`) is not collected. This is only for the few files that
  cannot be imported or that hang.
* JavaScript tests are listed as whole files (`test_example.mjs  # reason`).
  `scripts/run_tests.py js` reports a listed file that fails as `xfail` and one
  that passes as `XPASS`, which fails the run.
* Entries are never added. A change that breaks a test fixes the test, or the
  application if the test found a real problem. The Functional test suite
  workflow fails a pull request that adds an entry
  (`scripts/check_known_failures_shrink.py`).

To work on the listed tests, run them normally with
`SIMPLECHAT_IGNORE_KNOWN_FAILURES=1`.

The UI suite has its own list, `ui_tests/known_failures.txt`, with the same
format and rules, relative to `ui_tests/`. Its shrink guard runs in the UI test
suite workflow:

```powershell
python scripts/check_known_failures_shrink.py --base origin/Development --list ui_tests/known_failures.txt
```

After a fix, remove the entries that now pass with
`scripts/prune_known_failures.py`:

```powershell
python scripts/prune_known_failures.py test_group_agent_apis.py test_group_action_apis.py
python scripts/prune_known_failures.py --dry-run --all-listed
```

It runs each named file with the list switched off and removes the entries for
tests that no longer fail, and a whole-file entry when every test in the file
passes. It keeps the entries of a file that cannot be collected or that does not
finish. `--all-listed` checks every Python file on the list, which takes a long
time; name the files a change touches instead.

## Import layering

`test_import_layering.py` runs on every pull request. It reads the imports of
every module in `application/single_app` from the source, including imports
inside functions and `importlib.import_module("name")` calls, and checks them
against `functional_tests/import_layers.json`: five bands (base, platform,
services, routes, app) and the band of every module. It has no allow-list. It
fails when:

* a new module has no band. Run
  `python functional_tests/test_import_layering.py --update`, which gives it the
  lowest band its imports allow, and review the result;
* an import points to a higher band, or the imports form a cycle. The message
  names the file and line of each import. Fix it in the code, never on the list:
  move what the lower module needs down to a module in its band, pass it in as
  an argument, or (for settings, secrets and sign-in calling up) register it once
  at startup;
* a module calls `import_module` with a computed name and is not a declared
  loader, or a star-imported module has no `__all__`;
* `import_layers.json` has a key the guard does not know, such as an
  `allowed_links` list.

The loaders may only shrink: `scripts/check_import_layers_shrink.py` fails the
pull request when the list gains an entry. Which band a new module goes in is in
the contributor guide (`CONTRIBUTING.md`). Details are in
[IMPORT_LAYERING_GUARD.md](https://github.com/microsoft/simplechat/blob/main/docs/explanation/features/IMPORT_LAYERING_GUARD.md).

## Writing and updating tests

New tests follow the template in `CLAUDE.md`. In short:

* Name files `test_{feature_area}_{specific_test}.py` (or `.js`). Only
  `test_*.py` files are collected; one-off debugging scripts belong in a
  `debug_*.py` or `quick_*.py` file, which pytest ignores.
* Start each file with its filename comment, then a docstring with
  `Version:` (the release the file was last validated against) and
  `Implemented in:` (the release the feature or fix shipped in).
* Check behavior with `assert`. A pytest test that returns `False` fails
  (#1572), but returning a value is only for the `__main__` runner.
* **Never assert an exact application version.** A check such as
  `'VERSION = "0.241.042"' in config_text` fails on the next version bump, and
  on every bump a fork makes, although the feature it guards is still there.
  Use `assert_app_version_at_least("0.241.042")` or
  `app_version_is_at_least(...)` from `test_support/versioning.py`.
* Do not save a source line number in a fixture: it moves whenever the file is
  edited. Record log entries for a golden with `golden_log_record` from
  `test_support/golden_records.py`, which stores where an error was raised as a
  file and function. `test_golden_fixtures_hold_no_source_line.py` fails and
  names any JSON fixture that holds a line of an application source file.
* Every name a test reads must be bound where Python looks for it. The Python
  syntax workflow runs `scripts/check_names_before_assignment.py` over
  `application/single_app`, `scripts`, `deployers`, `functional_tests` and
  `ui_tests`. It fails on a module global that nothing binds, such as a missing
  import, and on a local read before its function binds it. A star import such as
  `from config import *` is resolved from the repository's source, so the names it
  supplies count. Run it before you push; it takes under a minute:

  ```powershell
  python scripts/check_names_before_assignment.py
  ```

* Import application code through `test_support.app_stubs` or
  `test_support.offline_bootstrap`, not the real `config.py`. If a test truly
  needs live services, call `require_live_cosmos(__file__)` before the first
  application import.
* Stubs that a test file installs in `sys.modules` at import time are taken back
  after the file is collected and re-installed while that file's own tests run
  (`test_support/module_isolation.py`), so they can no longer break files that
  run after it. Prefer `unittest.mock.patch.dict(sys.modules, ...)` inside the
  test anyway. Set `SIMPLECHAT_TEST_MODULE_ISOLATION=0` to switch the isolation
  off while investigating an ordering problem.

`scripts/normalize_test_headers.py` checks and fixes file headers:

```powershell
python scripts/normalize_test_headers.py --check
```

```powershell
python scripts/normalize_test_headers.py --write --set-version
```

`--set-version` sets every file's `Version:` line to the current `config.py`
VERSION. Run it after the whole suite passes against a release, for example
after merging upstream changes into a fork. `Implemented in:` is never changed.

## Keeping a fork's tests green

After merging an upstream release into a fork, or after customizing SimpleChat:

1. Reinstall requirements and rerun `npm ci` and `npm run build` in
   `application/v2_ui`.
2. Run `python scripts/run_tests.py all`.
3. A failing test either found a real regression in your change, or asserts
   upstream behavior you changed on purpose. In the second case update the test
   to describe your behavior; do not delete it.
4. Run `python scripts/normalize_test_headers.py --write --set-version` once the
   suites pass, and commit the result with your version bump.
