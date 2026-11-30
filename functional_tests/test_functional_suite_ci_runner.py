#!/usr/bin/env python3
# test_functional_suite_ci_runner.py
"""
Functional test for the full-suite CI workflow and its helpers.
Version: 0.261.499
Implemented in: 0.261.494
Test selection, the Development/Staging split and prune_known_failures.py added in: 0.261.496

This test ensures that the known-failures list guard reports only new entries and,
like the JavaScript runner, reads the list without pytest,
that run_tests.py splits the functional files into disjoint shards that cover
every file, that the workflow runs the selected Python files on pull requests into
Development and every file on pull requests into Staging and main, that
select_tests.py follows changed names through the application and test support
modules, and that prune_known_failures.py removes only entries for tests that pass.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "functional-test-suite.yml"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_guard_reports_only_new_entries():
    """Removed entries and changed reasons pass; a new test or file entry is reported."""
    print("Testing the shrink-only guard...")
    guard = _load("check_known_failures_shrink")
    base = "test_a.py::test_one   # old reason\ntest_b.py::test_two   # reason\ntest_c.py   # hangs\n"
    assert guard.new_entries(base, "test_a.py::test_one   # new reason\n") == []
    assert guard.new_entries(base, base + "test_d.py::test_new   # reason\ntest_e.py   # hangs\n") == [
        "test_d.py::test_new",
        "test_e.py",
    ]
    assert guard.new_entries("", "test_a.py::test_one   # reason\n") == ["test_a.py::test_one"]
    print("Test passed!")


def test_guard_passes_against_the_checked_in_list():
    """Comparing the list with itself finds nothing new."""
    guard = _load("check_known_failures_shrink")
    text = (REPO_ROOT / guard.LIST_PATH).read_text(encoding="utf-8")
    assert guard.new_entries(text, text) == []


def test_list_readers_work_without_pytest():
    """The guard and the JavaScript runner run in CI jobs that do not install pytest."""
    print("Testing that the list readers do not need pytest...")
    script = (
        "import sys; sys.modules['pytest'] = None; sys.path.insert(0, 'scripts'); "
        "import check_known_failures_shrink as guard, run_tests; "
        "text = open(guard.REPO_ROOT / guard.LIST_PATH, encoding='utf-8').read(); "
        "assert guard.new_entries(text, text) == []; "
        "assert isinstance(run_tests._known_failing_files(), dict)"
    )
    result = subprocess.run([sys.executable, "-c", script], cwd=REPO_ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    print("Test passed!")


def test_shards_are_disjoint_and_cover_every_file():
    """--shard K/N slices partition the functional test files."""
    print("Testing functional shards...")
    runner = _load("run_tests")
    files = sorted(runner.FUNCTIONAL.glob("test_*.py"))
    count = 8
    slices = [files[index - 1::count] for index in range(1, count + 1)]
    seen = [path for part in slices for path in part]
    assert sorted(seen) == files
    assert len(seen) == len(set(seen))
    assert runner._shard("2/8") == (2, 8)
    for bad in ("0/8", "9/8", "x/8", "3"):
        with pytest.raises(Exception):
            runner._shard(bad)
    print("Test passed!")


def test_workflow_runs_selected_tests_into_development_and_all_into_staging():
    """Development PRs run the selected Python files; Staging and main PRs run them all."""
    print("Testing the functional test suite workflow...")
    text = WORKFLOW.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "pull_request:\n    branches: [Development, Staging, main]" in text
    assert "push:" not in text  # the full suite runs before merging into Staging, not on every merge
    assert "github.base_ref == 'Development'" in text and "'--all'" in text
    assert "select_tests.py $SELECT_ARGS --output selected.txt --github-output" in text
    assert "shard: ${{ fromJSON(needs.plan.outputs.shards) }}" in text
    assert ("run_tests.py functional --files-from selected.txt "
            "--shard ${{ matrix.shard }}/${{ needs.plan.outputs.shard_count }}") in text
    assert "run_tests.py js" in text
    assert "check_known_failures_shrink.py" in text
    assert "fail-fast: false" in text
    assert "name: functional tests" in text and "needs: [known-failures-shrink-only, plan, python, javascript]" in text
    print("Test passed!")


def test_selector_runs_everything_when_test_infrastructure_changes():
    """A change to the runner, conftest, requirements or the workflow selects every file."""
    select = _load("select_tests")
    for path in ("functional_tests/conftest.py", "scripts/run_tests.py",
                 "application/single_app/requirements.txt", ".github/workflows/functional-test-suite.yml"):
        assert select.select([path]) == "all", path
    assert select.select(["docs/README.md"]) == list(select.ALWAYS_RUN)


def test_selector_follows_test_support_modules_at_any_depth():
    """azure_stubs is used by group_agent_harness, which test_group_agent_apis uses."""
    select = _load("select_tests")
    chosen = select.select(["functional_tests/test_support/azure_stubs.py"])
    assert "test_group_agent_apis.py" in chosen
    assert "test_public_file_source_apis.py" in chosen
    assert "test_functional_suite_ci_runner.py" in chosen
    # Two test files import fixtures from test_group_agent_apis, so its change selects them too.
    assert select.select(["functional_tests/test_group_agent_apis.py"]) == sorted({
        "test_group_agent_apis.py", "test_group_agent_assertion_execution.py",
        "test_group_agent_runtime_compat.py", *select.ALWAYS_RUN,
    })


def test_selector_follows_test_files_that_import_a_changed_test_file():
    """Shared fixtures live in test files: a change selects every file that imports it, at any depth."""
    select = _load("select_tests")
    chosen = select.select(["functional_tests/test_group_document_management.py"])
    assert "test_group_document_publication.py" in chosen
    assert "test_group_document_fixture_parity.py" in chosen
    # test_orchestration_workflow_run_capability imports test_orchestration_workflow_propose_capability,
    # and test_orchestration_workflow_run_wait_planner imports run_capability: two levels down.
    chosen = select.select(["functional_tests/test_orchestration_workflow_propose_capability.py"])
    assert "test_orchestration_workflow_run_capability.py" in chosen
    assert "test_orchestration_workflow_run_wait_planner.py" in chosen


def test_selector_follows_only_the_names_that_changed():
    """A VERSION bump selects far fewer tests than every test that mentions config."""
    select = _load("select_tests")
    config = "application/single_app/config.py"
    current = (REPO_ROOT / config).read_text(encoding="utf-8")
    bumped_from = current.replace('VERSION = "', 'VERSION = "0', 1)
    assert bumped_from != current
    version_only = select.select([config], old_source=lambda path: bumped_from if path == config else None)
    whole_module = select.select([config])
    assert set(version_only) < set(whole_module)
    assert len(version_only) < len(whole_module) / 2

    old = "X = 1\ndef a():\n    return X\ndef b():\n    return 2\n"
    new = "X = 2\ndef a():\n    return X\ndef b():\n    return 2\n"
    assert select.changed_names(old, new) == {"X"}
    using = select.names_using(new, {"X"})
    assert "a" in using and "b" not in using
    assert select.changed_names(old, old + "print('side effect')\n") == {select.WHOLE_MODULE}
    assert select.changed_names(None, new) == {select.WHOLE_MODULE}
    routes = '@bp.route("/api/groups/<group_id>/agents", methods=["GET"])\ndef list_agents():\n    pass\n'
    assert select.route_prefixes(routes, {"list_agents"}) == {"/api/groups/"}


def test_selector_shards_and_runner_file_lists(tmp_path):
    """The shard plan grows with the selection, and run_tests reads the selection file."""
    select = _load("select_tests")
    runner = _load("run_tests")
    assert [select.shard_count(n) for n in (0, 1, 100, 101, 799, 5000)] == [1, 1, 1, 2, 8, 8]
    listing = tmp_path / "selected.txt"
    listing.write_text("test_a.py\ntest_b.py\n", encoding="utf-8")
    assert runner._read_file_list(listing) == {"test_a.py", "test_b.py"}
    listing.write_text("all\n", encoding="utf-8")
    assert runner._read_file_list(listing) is None


def test_prune_removes_only_entries_for_tests_that_pass():
    """Passing tests lose their entries; failing tests and unknown files keep theirs."""
    print("Testing prune_known_failures.py...")
    prune = _load("prune_known_failures")
    lines = [
        "# header",
        "test_whole.py   # hangs",
        "test_a.py::test_fixed   # old",
        "test_a.py::test_broken[x]   # still fails",
        "test_b.py::test_other   # file did not finish",
        "test_c.py::test_untouched   # file not run",
    ]
    text = "".join(line + "\n" for line in lines)
    results = {"test_whole.py": set(), "test_a.py": {"test_a.py::test_broken[x]"}, "test_b.py": None}
    new_text, removed = prune.prune(text, results)
    assert removed == ["test_whole.py", "test_a.py::test_fixed"]
    assert new_text == "".join(line + "\n" for line in [lines[0], *lines[3:]])
    # A whole-file entry stays while any test in the file fails.
    assert prune.prune(lines[1], {"test_whole.py": {"test_whole.py::t"}})[1] == []
    windows_path = "ERROR functional_tests" + chr(92) + "test_a.py::test_setup"
    for line, test_id in (
        ("FAILED functional_tests/test_a.py::test_broken[x] - AssertionError", "test_a.py::test_broken[x]"),
        (windows_path, "test_a.py::test_setup"),
        # A test that fails only in a subtest still counts as failing.
        ("SUBFAILED(hint='a (b) c') functional_tests/test_a.py::T::test_sub - AssertionError: x)",
         "test_a.py::T::test_sub"),
        ("SUBFAILED(hint=None) functional_tests/test_a.py::T::test_sub", "test_a.py::T::test_sub"),
        # Parameters may contain spaces; such a test must not read as passing.
        ("FAILED functional_tests/test_a.py::test_p[normal Python] - AssertionError: x",
         "test_a.py::test_p[normal Python]"),
        ("FAILED functional_tests/test_a.py::test_p[0-- At most 10 minutes - for it.]",
         "test_a.py::test_p[0-- At most 10 minutes - for it.]"),
        ("SUBFAILED(n=1) functional_tests/test_a.py::test_p[Weekly digest] - IndexError: pop",
         "test_a.py::test_p[Weekly digest]"),
        # Only the path's backslashes become slashes; a parameter keeps its own (an escaped newline).
        ("FAILED functional_tests" + chr(92) + "test_a.py::test_p[Alpha." + chr(92) + "nBeta.-chat] - Error: x",
         "test_a.py::test_p[Alpha." + chr(92) + "nBeta.-chat]"),
    ):
        assert prune._normalize_test_id(prune.RESULT_LINE.match(line).group(1)) == test_id
    for line in ("FAILED functional_tests/test_a.py::test_p[x", "ERROR functional_tests/test_a.py::t[ ]x"):
        assert prune.RESULT_LINE.match(line) is None and prune.FAILURE_LINE.match(line)
    assert prune.listed_python_files(text) == ["test_a.py", "test_b.py", "test_c.py", "test_whole.py"]
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
