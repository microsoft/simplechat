# Functional Test Selection for Development Pull Requests

Implemented in version: **0.261.496**

## Overview and Purpose

Since 0.261.494, every pull request ran all 2,000 Python functional test files,
which takes about 27 minutes across eight jobs. Development takes many pull
requests a day, so that cost was paid over and over for changes that touch a few
files.

Pull requests into Development now run only the Python test files a change can
affect. Pull requests into Staging and main still run every test, so nothing
reaches Staging without the full suite passing.

Dependencies: none. `scripts/select_tests.py` uses only the Python standard
library and git.

## Technical Specifications

### Architecture

| Piece | File | What it does |
|---|---|---|
| Selector | `scripts/select_tests.py` | Prints `all` or the test file names a change can affect; `--github-output` also writes the shard plan for the workflow. |
| Runner | `scripts/run_tests.py` | `--files-from selected.txt` limits `functional` to the listed files; a list that says `all` runs every file. |
| Workflow | `.github/workflows/functional-test-suite.yml` | `plan` runs the selector; `python (shard K of N)` runs the selection in up to eight jobs of about 100 files; `functional tests` summarizes every job as one check. |
| Tests | `functional_tests/test_functional_suite_ci_runner.py` | The infrastructure rule, test-support depth, name-level propagation, route prefixes, shard counts and the workflow's branches. |

### How a test file is selected

Given the paths changed between the pull request and its merge base with
Development:

1. **Test infrastructure changed** (`conftest.py`, the known-failures plugin,
   `run_tests.py`, `select_tests.py`, the requirements files, the workflow):
   every file runs.
2. **Changed test files** and files whose `known_failures.txt` entries changed
   are selected. So is every test file that imports a changed test file
   (`from test_group_document_management import management`), and every file
   that imports one of those, at any depth: shared fixtures live in test files
   too (0.261.499).
3. **Changed `test_support` modules**: every support module that refers to one
   (`test_support.x`, `from test_support import x`, `from .x import`) is treated
   as changed too, at any depth. Every test that refers to any of them is
   selected.
4. **Changed application modules**: the selector compares each changed module
   with its version at the merge base. The changed names are its top-level
   functions, classes and assignments whose source differs. A changed statement
   that defines no name, or a file that cannot be compared, makes the whole
   module count as changed: every test that refers to it is selected, and every
   name it defines counts as changed for its importers.
   * An importer of an affected module is affected when its text uses one of the
     changed names. Its own changed names are then its definitions that use them.
     This repeats through the import graph, which includes lazy imports and
     `import_module("x")`.
   * A test is selected for an affected module when it refers to the module
     (`import x`, `from x import`, the quoted name `"x"`, or the path `x.py`),
     **and** it uses one of the module's changed names or requests the URL
     prefix of a changed route handler (`/api/groups/` for
     `/api/groups/<group_id>/agents`). When the whole module counts as changed,
     referring to it is enough.
5. **Other changed files under `application/`** (templates, scripts, stylesheets,
   V2 UI sources): tests that name the file are selected.
6. `test_functional_suite_ci_runner.py` always runs.

Requiring the test to use a changed name is what keeps a version bump small:
about 580 tests mention `config`, mostly to stub it, but only the ones that read
`VERSION` (and the tests of `app.py`, which uses it at import) are selected.

### Limits

* A test that reaches changed code without naming its module, a changed name or
  a route URL is not selected. For example, it might only call a function that
  calls the changed code in another module. The full run on the pull request into
  Staging catches it.
* Name matching is textual: a test that uses an unrelated name equal to a changed
  one is selected anyway. That costs time, not correctness.
* Selection takes about 15 seconds; every Python job repeats it, so all jobs run
  the same list.

## Usage

CI does this on its own. To see what CI will run for your branch, or which tests
cover a file:

```powershell
python scripts/select_tests.py --base origin/Development
```

```powershell
python scripts/select_tests.py --changed application/single_app/functions_documents.py
```

```powershell
python scripts/select_tests.py --base origin/Development --output selected.txt
python scripts/run_tests.py functional --files-from selected.txt
```

To require the functional tests in branch protection, require the single
`functional tests` check: the number of Python jobs changes with the selection.

## Testing and Validation

* `functional_tests/test_functional_suite_ci_runner.py` covers the rules above.
* Run over the 24 pull requests merged into Development before this change, most
  selected 255–360 files (about 15% of the suite). Four that changed widely used
  code, such as `get_settings`, selected 760–1,215. Two that changed test
  infrastructure ran everything.
* With no base to compare with (`--changed`), all of a file counts as changed:
  `functions_yamcs_operations.py` selects 141 files, `route_backend_chats.py`
  330, `functions_documents.py` 373 and `config.py` 1,147.
