# Functional Test Selection Covers Whole-Tree Tests Fix

**Version:** 1.0.234

## Issue

`test_log_event_fixed_messages.py` failed on Development at 1.0.231: `functions_orchestration_planner.py` held two built `log_event` messages against a held count of 1. The second one came from pull request #2228 (1.0.224), whose CI passed, as did the CI of every pull request after it.

## Root Cause

Pull requests into Development run only the test files that `scripts/select_tests.py` chooses. The selector links a test to an application module when the test, or helper code it can run, refers to that module by import, quoted name or path. `test_log_event_fixed_messages.py` walks `application/single_app` and reads every module it finds. It names none of them, so no application change selected it.

`test_import_layering.py` has the same shape. It was added to the `ALWAYS_RUN` list by hand in 1.0.214, which covered that one test and not the others or the next one.

## Technical Details

### Files Modified

- `scripts/select_tests.py`
- `functional_tests/test_functional_suite_ci_runner.py`
- `docs/contributing/testing.md`, `FUNCTIONAL_TEST_SELECTION.md`, `IMPORT_LAYERING_GUARD.md`
- `application/single_app/config.py` (version 1.0.234)

### Code Changes

- **The rule:** a test that lists a folder is selected for every change. `folder_listing_names` reads the listing calls from the syntax tree: the `os`, `glob` and `pkgutil` functions, under the name the file imports them with, and the path methods `glob`, `rglob`, `iterdir` and `walk`. `ast.walk(tree)` is not a listing, because `ast` is an imported module.
- **Where it looks:** the new `FolderListings` class covers the test's own code, the helper code it can run (the selector's existing `Helpers`, followed by definition), and a script in `scripts/` that either one imports or names in a string.
- **No list to keep:** `test_import_layering.py` left `ALWAYS_RUN`, since the rule finds it. The list holds only `test_functional_suite_ci_runner.py`, which checks the CI itself.
- The rule does not look at which folder is listed. A path passed in or built at run time cannot be read from the source, and most of the files selected do list the repository.
- `select_tests.py` is a test infrastructure file, so the pull request with this fix runs every test file.

### What the Rule Cannot See

- **A child process that lists a folder:** `git ls-files`, or inline code given to `python -c`. The known case is `test_dependency_pin_audit.py`, which runs `scripts/check_dependency_pins.py`; that script asks git for the tracked files.
- **Application code that lists a folder when a test calls it:** the plugin loader and the MCP preset loader, for example. Such a test is selected when the code it names changes, not when a file is added to the folder.

The full run on the pull request into Staging covers both.

## Validation

- **Replaying #2228:** the old selector chose 731 test files for that pull request, without `test_log_event_fixed_messages.py`. The new one chooses 813, with it, and drops none. Run at that pull request's last commit, the test fails with `functions_orchestration_planner.py: 2 (held 1)`, so its CI would have failed.
- **Against what tests do when they run:** 144 candidate files were found by searching the code for listing calls. Each ran alone with a probe that recorded every folder listed. 127 list the repository, and the rule selects all 127. It selects 140 files in total; the other 13 list only a temporary folder, or use a helper or script without reaching its listing.
- **On unchanged Development 1.0.231:** 143 of the 144 pass. The one that fails is `test_log_event_fixed_messages.py`; #2231 fixes the message itself.
- **New tests** in `test_functional_suite_ci_runner.py`: in a small repository, new test files that list a folder directly, under a renamed import, through a helper, through a script and through a script that runs another are selected with no list edited, and files that do not list one are not. In the real repository, a planner change selects `test_log_event_fixed_messages.py` and `test_import_layering.py`.

### Before and After

| | Before | After |
|---|---|---|
| A new test that scans every module | runs only when added to `ALWAYS_RUN` | runs on every pull request |
| Files selected for #2228 | 731 | 813 |
| Files selected for #2232 | 759 | 842 |
| Files selected for a version bump alone | 650 | 735 |
| Time to select | 34.3 s | 35.0 s |
