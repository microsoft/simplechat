# Functional Test Selection for Development Pull Requests

Implemented in version: **0.261.496**

Updated in **0.261.530**: names are followed inside the changed module, on module
objects (`planner.plan_request`) and through the helper code a test imports. See
[FUNCTIONAL_TEST_SELECTION_INDIRECT_DEPENDENCIES_FIX.md](../fixes/FUNCTIONAL_TEST_SELECTION_INDIRECT_DEPENDENCIES_FIX.md).

Updated in **0.261.531**: the decorators of a top-level function or class are
part of its definition. See
[FUNCTIONAL_TEST_SELECTION_DECORATOR_CHANGES_FIX.md](../fixes/FUNCTIONAL_TEST_SELECTION_DECORATOR_CHANGES_FIX.md).

Updated in **1.0.184**: the Node probes in `test_support` that a test runs are read
as part of the test, so the server modules a probe reads as text select it. See
[FUNCTIONAL_TEST_SELECTION_NODE_PROBES_FIX.md](../fixes/FUNCTIONAL_TEST_SELECTION_NODE_PROBES_FIX.md).

Updated in **1.0.234**: a test that lists a folder is selected for every change. See
[FUNCTIONAL_TEST_SELECTION_WHOLE_TREE_TESTS_FIX.md](../fixes/FUNCTIONAL_TEST_SELECTION_WHOLE_TREE_TESTS_FIX.md).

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
| Tests | `functional_tests/test_functional_suite_ci_runner.py` | The infrastructure rule, test-support depth, name-level propagation (inside a module, on module objects, through helper code), route prefixes, shard counts and the workflow's branches. |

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
   functions, classes and assignments whose source differs. The source of a
   function or class starts at its first decorator (0.261.531): a decorator that
   was added, removed or edited changes the definition, and a definition uses
   the names in its decorators. A changed statement
   that defines no name, or a file that cannot be compared, makes the whole
   module count as changed: every test that refers to it is selected, and every
   name it defines counts as changed for its importers.
   * **Inside the module**, the affected names are the changed names and the
     module's own definitions that use them, at any depth (0.261.530).
     `plan_request` builds its messages from `PLANNER_PROMPT_SECTIONS` through
     two other functions, so a change to the prompt affects `plan_request`.
   * **An importer** of an affected module is affected when one of its
     definitions uses an affected name. Its affected names are those definitions
     and its own definitions that use them. This repeats through the import
     graph, which includes lazy imports and `import_module("x")`. An importer
     that renames what it imports (`from x import name as other`) uses it under
     that name. One that holds the module itself (`import x as y`,
     `import_module("x")`) uses it as `y.name` (0.261.530).
   * **A test** is selected for an affected module when it refers to the module
     **and** uses one of its affected names, or requests the URL prefix of an
     affected route handler (`/api/groups/` for `/api/groups/<group_id>/agents`).
     When the whole module counts as changed, referring to it is enough.
     * It refers to the module in its own text (`import x`, `from x import`, the
       quoted name `"x"`, or the path `x.py`), or through the helper code it can
       run (0.261.530). That is the definitions it imports from other test files
       and from `test_support`, the definitions those use in their own file,
       what they import in turn, and the module-level code of each file on the
       way. A test that imports one fixture from a test file depends on that
       fixture, not on the whole file.
     * The `.mjs`, `.cjs`, `.js` and `.ts` scripts in `test_support` that a test
       names by file name, and the scripts those name, count as the test's own
       text (1.0.184). A Python test that runs a Node probe reading the server's
       constants from source therefore depends on what the probe reads.
     * It uses a name in its own text, where the name counts as a whole word
       alone or after a dot (`planner.plan_request`, 0.261.530), or through that
       helper code. In helper code the name must be one Python resolves when the
       code runs: an identifier, an attribute (`module.name`), an imported name,
       or a string that is exactly the name (`setattr(module, "name", ...)`). A
       word in a comment, a docstring or a longer string does not count there,
       because helper code is shared by many tests.
5. **Other changed files under `application/`** (templates, scripts, stylesheets,
   V2 UI sources): tests that name the file are selected.
6. **Tests that list a folder** are selected for every change (1.0.234). A test
   that walks `application/single_app`, `templates/`, the V2 UI sources or `docs/`
   and checks every file names none of them. The selector reads the listing from
   the code, so a new test of this kind needs no entry in a list. It looks for
   `os.walk`, `os.fwalk`, `os.listdir`, `os.scandir`, `glob.glob`, `glob.iglob`,
   `pkgutil.iter_modules`, `pkgutil.walk_packages` (under the name the file imports
   them with) and the path methods `glob`, `rglob`, `iterdir` and `walk`, in:
   * the test's own code;
   * the helper code it can run, followed by definition as in step 4;
   * a script in `scripts/` that either one imports or names in a string
     (`"check_turn_ends.py"`, `"scripts/check_turn_ends.py"`, or the stem alone),
     and a script that one uses in turn. A mention in a docstring or comment does
     not count.

   Which folder is listed is not looked at.
7. `test_functional_suite_ci_runner.py` always runs.

Requiring a changed name is what keeps a version bump from selecting every test
that mentions `config`. A bump selects the tests that read `VERSION`, the tests
of the functions that write it into what they produce, and the tests of
`app.py`, which uses it at import: 650 files at 1.0.231, and 735 with the tests
that list a folder.

### Limits

* The selector reads source text and runs nothing. A test is not selected when
  the text does not show the path: a module name built at run time, a function
  handed over under another name, a fixture from `conftest.py`. The full run on
  the pull request into Staging catches it.
* A folder listed by a child process (`git ls-files`, inline code given to
  `python -c`) or by application code that a test calls (the plugin loader, the MCP
  preset loader) does not count as the test listing a folder. A test of such
  application code is selected when the code it names changes.
  `test_dependency_pin_audit.py` is the known case of the first kind: it runs
  `scripts/check_dependency_pins.py`, which asks git for the tracked files.
* A test that lists only a temporary folder of its own runs on every pull request
  too: 13 of the 140 files list nothing in the repository.
* The version helper is not followed on a version bump.
  `test_support/versioning.py` finds `VERSION` in `config.py` with a regular
  expression, which is not a name the helper resolves. So a bump does not select
  a file only because it checks a version floor with
  `assert_app_version_at_least`, as about 830 files do; a test that reads
  `config.VERSION` itself is selected. Every pull request bumps the version, so
  following the helper would add those files to every run.
  `test_selector_does_not_follow_the_version_floor_helper_on_a_version_bump`
  holds this in place: if the helper starts importing `config`, that test fails.
* Following every path costs time when widely used code changes. A change to
  anything `log_event` or `get_settings` uses selects 1,300–1,700 of the 2,043
  files, because nearly every module calls them.
* Name matching in a test's own text is textual: a test that uses an unrelated
  name equal to a changed one is selected anyway. That costs time, not
  correctness.
* Selection takes 20 to 35 seconds; every Python job repeats it, so all jobs run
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
  The paths added in 0.261.530 are tested on a small application and test suite
  written for the purpose, and on the six test files whose omission showed the
  gap. Decorators (0.261.531) are tested on the same small application.
* Run over the 25 pull requests merged into Development up to 0.261.525, one
  changed test infrastructure and ran everything. Of the other 24:

  | Pull requests | Selected before 0.261.530 | Selected now |
  |---|---|---|
  | 13 that changed little application code | 251–312 | 407–454 |
  | 4 in between | 272–450 | 500–648 |
  | 7 that changed widely used code | 349–1,278 | 1,229–1,726 |
  | Median of the 24 | 300 | 454 |
  | Mean of the 24 | 416 | 766 |

  Every file selected before is selected now. The 13 small ones grow by about
  155 files: a version bump alone now selects 401 files (245 before), because
  the functions that write the version into what they produce, and the functions
  that call those, are followed.
* With no base to compare with (`--changed`), all of a file counts as changed:
  `functions_orchestration_planner.py` selects 387 files,
  `functions_orchestration_schema.py` 588 and `config.py` 1,690.
