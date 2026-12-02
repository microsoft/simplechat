# Test Selection Missed Tests That Reach Changed Code Indirectly

Version: 0.261.530
Fixed in: 0.261.530

## Issue

Pull requests into Development run the Python functional test files that
`scripts/select_tests.py` selects (see
[FUNCTIONAL_TEST_SELECTION.md](../features/FUNCTIONAL_TEST_SELECTION.md)).

The pull request for 0.261.524 changed the orchestration planner's prompt and
`plan_request`, `discover_result_aliases` in the orchestration services, the
plan schema and the relational calculation code. The selector chose 363 of 2,043
test files. Six files that the change broke were not among them:

| Test file | What it checks |
|---|---|
| `test_orchestration_workflow_setting_off_golden.py` | The planner's system prompt and payload, byte for byte, against a stored fixture |
| `test_orchestration_workflow_runs_off_golden.py` | The same, for workflow runs |
| `test_orchestration_workflow_results_off_golden.py` | The same, for workflow results |
| `test_orchestration_workflow_run_wait_off_golden.py` | The same, for a run that waits |
| `test_orchestration_workflow_handoff_off_golden.py` | The same, for a handoff |
| `test_orchestration_workflow_results_aliases.py` | `discover_result_aliases` |

CI did not run them, so it passed. They were found by running them by hand.
Had they not been, the change would have merged with every check passing and
failed on the next full run.

## Root cause

A test was selected for a changed application module when its own text referred
to the module and held one of the changed names, not after a dot. Three ways of
depending on changed code did not fit that rule.

| Path | In the missed tests | Why it was not followed |
|---|---|---|
| A name used on a module object | The golden tests load the planner with `importlib.import_module("functions_orchestration_planner")` and call `planner.plan_request(...)` | A changed name counted only when no dot stood before it. The rule was written so that `self.name` in application code is not read as a use of `name`; it also threw out `planner.plan_request` |
| A module reached through helper code | The alias test builds a `HarnessEnvironment` from `test_support/orchestration_harness_execution.py`, which loads `functions_orchestration_services`, and calls `env.service_bindings.discover_result_aliases(...)`. The test never names the module | Only the test's own text was read. Helper files were followed when they changed themselves, never for what they load from the application |
| A changed name used inside its own module | `plan_request` builds its messages from `PLANNER_PROMPT_SECTIONS` through `build_planner_messages` and `planner_system_prompt` | The changed names were the definitions whose own source differed. Definitions in the same module that use them were not counted |

The third path did not cause the miss in that pull request, because
`plan_request` itself changed. It is the path a prompt-only edit takes: with
only `PLANNER_PROMPT_SECTIONS` changed, the selector chose 3 files and none of
the five golden tests.

The same two forms existed between application modules. A module that holds
another as an object (`import x as y`, `import_module("x")`) and calls
`y.name`, or renames what it imports (`from x import name as other`), was not
seen to use `name`. The application has about 250 imports of the first form and
about 90 of the second.

### How many tests depend on the application in these ways

Counted over the 2,043 test files of 0.261.525, where every figure in this
document was measured:

| Way | Test files |
|---|---|
| Use at least one name of a module they refer to only as `object.name` | 769 |
| Reach at least one application module only through helper code | 1,006 |
| The same, not counting the version helper's read of `config.py` | 751 |
| Name no application module at all in their own text, and reach one through helper code | 138 |
| At least one of the first two | 1,258 |

1,400 test files import helper code: definitions from about 250 other test files
and from the modules in `test_support`. A change limited to such a name or such a
module could not select those tests.

## Change

`scripts/select_tests.py`:

* **Inside a changed module**, the affected names are the changed names and the
  module's own definitions that use them, at any depth (`closed_names`). The
  same is done in each importer for the definitions that use an affected name.
* **Between application modules**, an importer that holds the module itself
  uses a name as `y.name`, and one that renames an import uses it under the new
  name (`importer_names`).
* **In a test's own text**, a changed name counts alone or after a dot.
* **Through helper code** (`Helpers`): a test depends on the definitions it
  imports from other test files and from `test_support`, the definitions those
  use in their own file, what they import in turn, and the module-level code of
  each file on the way. The test refers to an application module when that code
  does, and uses a name when that code does. Helper code is followed by
  definition: a test that imports one fixture from a 1,700-line test file
  depends on that fixture, not on the file.
* In helper code a name counts when Python resolves it as the code runs: an
  identifier, an attribute (`module.name`), an imported name, or a string that
  is exactly the name (`setattr(module, "name", ...)`). A word in a comment, a
  docstring or a longer string does not. Helper code is shared by many tests,
  so prose that happens to hold a changed name would select all of them.

Every file selected before is still selected: each rule only adds.

### One path that is not followed, on purpose

`test_support/versioning.py` reads `VERSION` from `config.py` with a regular
expression, and about 830 test files use it to check a version floor
(`assert_app_version_at_least("0.261.217")`). By the rule above the helper does
not resolve the name `VERSION`, so a version bump does not select those files.
Every pull request bumps the version; following the helper would add those
files to every run for a check that a higher version cannot fail. A test that reads
`config.VERSION` itself is selected, and a change to `config.py` that is not
name by name still selects every file that reaches it.

This depends on how the helper reads the version. If it imported `config`
instead, every pull request would select those files.
`test_selector_does_not_follow_the_version_floor_helper_on_a_version_bump`
fails in that case, so the choice is made again by a person.

## Cost

Selected files, before and now:

| Change | Before | Now | The six files |
|---|---|---|---|
| The four application modules of the 0.261.524 pull request, name by name | 123 | 431 | none, now all six |
| That whole pull request | 363 | 1,726 | none, now all six |
| That pull request without its one changed logging constant | 363 | 705 | none, now all six |
| A planner prompt edit alone | 3 | 274 | none, now the five golden tests |
| A version bump alone | 245 | 401 | |
| A planner prompt edit with its version bump | 247 | 474 | none, now the five golden tests |
| `functions_orchestration_planner.py` as a whole (`--changed`) | 139 | 387 | five, now all six |
| `functions_orchestration_services.py` as a whole | 150 | 292 | five, now all six |
| `functions_orchestration_schema.py` as a whole | 259 | 588 | five, now all six |
| `functions_tabular_relational.py` as a whole | 123 | 429 | none, now all six |

A typical planner change, a prompt edit with its version bump, goes from 247 to
474 files: five jobs of about 100 files instead of three. By the workflow's own
estimate a job of that size takes about ten minutes, so the wait is about the
same and the runner time grows by about two thirds. CI time was not measured
for this change.

A change to one name selects the files that depend on that name. The alias test
does not reach the planner's prompt, so a prompt edit alone selects the five
golden tests and not it. A change to `discover_result_aliases` alone selects the
alias test and the handoff golden test, which reads earlier results, and not the
other four.

Over the 25 pull requests merged into Development up to 0.261.525, one ran
everything. Of the other 24:

| Pull requests | Before | Now |
|---|---|---|
| 13 that changed little application code | 251–312 | 407–454 |
| 4 in between | 272–450 | 500–648 |
| 7 that changed widely used code | 349–1,278 | 1,229–1,726 |
| Median of the 24 | 300 | 454 |
| Mean of the 24 | 416 | 766 |

Two things account for the growth:

* **The version bump.** Every pull request changes `VERSION`. It is now followed
  into the functions that write the version into what they produce (maintenance
  records, backups, workflow context) and on to the functions that call them.
  That adds about 155 files to every pull request.
* **Widely used code.** The 0.261.524 pull request changed one constant that
  `log_event` reads. Following the constant into `log_event` affects 468 of the
  746 application modules, and the pull request selects 1,726 files. Before,
  that constant selected only the tests that name it.

Selection takes 20 to 25 seconds on a developer machine. Before, it took about
10 seconds for a change with no test files in it and about 20 with them.

## Files modified

| File | Change |
|---|---|
| `scripts/select_tests.py` | `closed_names`, `importer_names`, `Helpers`, `helper_code`, `tests_for_modules`; names are matched as sets of identifiers instead of regular expressions; imports are found by walking statements only |
| `functional_tests/test_functional_suite_ci_runner.py` | Four tests for the paths above |
| `docs/explanation/features/FUNCTIONAL_TEST_SELECTION.md` | The rules, the limits and the measured sizes |
| `docs/contributing/testing.md` | The selection rules and typical sizes in the test plan |
| `application/single_app/config.py` | `VERSION` 0.261.530 |

## Testing

`functional_tests/test_functional_suite_ci_runner.py`:

| Test | What it checks |
|---|---|
| `test_selector_follows_a_changed_name_inside_its_module_and_through_module_objects` | A changed constant selects the test that calls `planner.plan()` on a module from `import_module`, and the test of an importer that calls `planning.plan()`. The test of a function that does not reach the constant is not selected |
| `test_selector_follows_application_modules_through_helper_code` | A test is selected when the helper class it builds loads the module and the test calls the changed function, when the helper calls the changed function itself, and when a fixture imported from another test file loads the module. A test that imports an unrelated definition from the same helper file is not selected |
| `test_selector_does_not_follow_the_version_floor_helper_on_a_version_bump` | A version bump selects the test that reads `config.VERSION` and not the test that only checks a floor through the helper. A change to all of `config.py` selects both |
| `test_selector_selects_the_planner_goldens_and_the_alias_test` | In this repository, a change to `PLANNER_PROMPT_SECTIONS` and to `discover_result_aliases` selects the six files above |

The first three run on a small application and test suite the test writes to a
temporary folder. The selector before this change selects none of the expected
files there.

## Validation

* The 15 tests in `test_functional_suite_ci_runner.py` pass.
* The old and the new selector were run over the 25 merged pull requests above
  and over the changes in the cost table. In every case the new selection
  contains the old one.
* The faster way of finding imports was compared with the previous full walk
  over the 2,879 Python files the selector reads: it finds every import the
  full walk found.
* This change edits `scripts/select_tests.py`, which is test infrastructure, so
  its own pull request runs every test file.
