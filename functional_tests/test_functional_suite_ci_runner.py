#!/usr/bin/env python3
# test_functional_suite_ci_runner.py
"""
Functional test for the full-suite CI workflow and its helpers.
Version: 1.0.336
Implemented in: 0.261.494
Test selection, the Development/Staging split and prune_known_failures.py added in: 0.261.496
Selection through helper code, module objects and same-module uses added in: 0.261.530
Changed decorators seen as a change to the definition in: 0.261.531
Non-Python probes in test_support read as the text of the tests that run them in: 1.0.184
Tests that list a folder selected for every change in: 1.0.234
The shrink guard passes the change that creates a list in: 1.0.336

This test ensures that the known-failures list guard reports only new entries and,
like the JavaScript runner, reads the list without pytest,
that run_tests.py splits the functional files into disjoint shards that cover
every file, that the workflow runs the selected Python files on pull requests into
Development and every file on pull requests into Staging and main, that
select_tests.py follows changed names through the application and test support
modules, including a name used inside its own module, a name called on a module
object (planner.plan_request) and a module a test reaches only through the
helper code it imports, that a changed decorator counts as a change to the
function or class it decorates, that a test that lists a folder is selected for every
change with no list to edit, and that prune_known_failures.py removes only entries
for tests that pass.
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


def test_guard_passes_the_change_that_creates_a_list():
    """A list that does not exist at the base revision is being created, so nothing is new."""
    guard = _load("check_known_failures_shrink")
    assert guard.text_at("HEAD", "ui_tests/no_such_known_failures.txt") is None
    assert guard.main(["--base", "HEAD", "--list", "ui_tests/no_such_known_failures.txt"]) == 0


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
    # feature/workspace-archive-and-hold is temporary, like its entry in the workflow.
    assert "    branches: [Development, Staging, main, feature/workspace-archive-and-hold]\n" in text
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
    chosen = set(select.select(["docs/README.md"]))
    listings = select.FolderListings(select.Helpers())
    listing = {path.name for path in select.FUNCTIONAL.glob("test_*.py") if listings.made_by(path)}
    assert chosen == listing | set(select.ALWAYS_RUN)


def test_selector_follows_test_support_modules_at_any_depth():
    """azure_stubs is used by group_agent_harness, which test_group_agent_apis uses."""
    select = _load("select_tests")
    chosen = select.select(["functional_tests/test_support/azure_stubs.py"])
    assert "test_group_agent_apis.py" in chosen
    assert "test_public_file_source_apis.py" in chosen
    assert "test_functional_suite_ci_runner.py" in chosen
    # Two test files import fixtures from test_group_agent_apis, so its change selects them too,
    # beside the files that every change selects.
    every_change = set(select.select(["docs/README.md"]))
    assert set(select.select(["functional_tests/test_group_agent_apis.py"])) - every_change == {
        "test_group_agent_apis.py", "test_group_agent_assertion_execution.py",
        "test_group_agent_runtime_compat.py",
    }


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


TINY_REPOSITORY = {
    "application/single_app/config.py": 'VERSION = "1.0.2"\n',
    "application/single_app/planner.py": (
        'PROMPT = "Answer the request."\n\n\n'
        "def _messages(request):\n    return [PROMPT, request]\n\n\n"
        "def plan(request):\n    return _messages(request)\n\n\n"
        'def describe():\n    return "planner"\n'
    ),
    "application/single_app/services.py": (
        "def discover(records):\n    return [record for record in records if record]\n\n\n"
        "def profiles():\n    return {}\n"
    ),
    "application/single_app/runtime.py": (
        "import planner as planning\n"
        "from services import profiles as load_profiles\n\n\n"
        "def run(request):\n    return planning.plan(request)\n\n\n"
        "def prepare():\n    return load_profiles()\n\n\n"
        "def idle():\n    return None\n"
    ),
    "functional_tests/test_support/harness.py": (
        "import importlib\n\n\n"
        "class Environment:\n"
        "    def __init__(self):\n"
        '        self.services = importlib.import_module("services")\n\n'
        "    def profiles(self):\n"
        "        return self.services.profiles()\n\n\n"
        'def step(name):\n    return {"id": name}\n'
    ),
    "functional_tests/test_support/versioning.py": (
        "import re\nfrom pathlib import Path\n\n"
        'CONFIG = Path(__file__).resolve().parents[2] / "application" / "single_app" / "config.py"\n\n\n'
        "def assert_version_at_least(floor):\n"
        '    """Read VERSION from config.py."""\n'
        "    found = re.search(r'^VERSION = \"([^\"]+)\"', CONFIG.read_text(), re.MULTILINE).group(1)\n"
        "    assert found >= floor\n"
    ),
    # A module object from import_module, and a function that reaches the changed constant.
    "functional_tests/test_plan_golden.py": (
        "import importlib\n\n\n"
        'def test_golden():\n    planner = importlib.import_module("planner")\n    assert planner.plan("x")\n'
    ),
    "functional_tests/test_plan_describe.py": (
        "import importlib\n\n\n"
        'def test_describe():\n    planner = importlib.import_module("planner")\n    assert planner.describe()\n'
    ),
    # Application importers: one holds the module object, one renames what it imports.
    "functional_tests/test_run.py": "from runtime import run\n\n\ndef test_run():\n    assert run('x')\n",
    "functional_tests/test_prepare.py": (
        "from runtime import prepare\n\n\ndef test_prepare():\n    assert prepare() == {}\n"
    ),
    "functional_tests/test_idle.py": "from runtime import idle\n\n\ndef test_idle():\n    assert idle() is None\n",
    # Helper code in test_support: it loads the module, the test calls the changed function.
    "functional_tests/test_aliases.py": (
        "from test_support.harness import Environment\n\n\n"
        "def test_aliases():\n    assert Environment().services.discover([1]) == [1]\n"
    ),
    "functional_tests/test_profiles.py": (
        "from test_support.harness import Environment\n\n\n"
        "def test_profiles():\n    assert Environment().profiles() == {}\n"
    ),
    "functional_tests/test_step.py": (
        "from test_support.harness import step\n\n\ndef test_step():\n    assert step('a')\n"
    ),
    # Helper code in another test file: fixtures.
    "functional_tests/test_fixture_home.py": (
        "import importlib\n\nimport pytest\n\n\n"
        '@pytest.fixture\ndef loaded():\n    return importlib.import_module("services")\n\n\n'
        "@pytest.fixture\ndef records():\n    return [1]\n\n\n"
        "def test_home(records):\n    assert records\n"
    ),
    "functional_tests/test_fixture_user.py": (
        "from test_fixture_home import loaded  # noqa: F401\n\n\n"
        "def test_user(loaded):\n    assert loaded.discover([1]) == [1]\n"
    ),
    "functional_tests/test_fixture_other.py": (
        "from test_fixture_home import records  # noqa: F401\n\n\n"
        "def test_other(records):\n    assert records\n"
    ),
    # The version floor read from config.py as text, and a test that reads VERSION itself.
    "functional_tests/test_floor.py": (
        "from test_support.versioning import assert_version_at_least\n\n\n"
        'def test_floor():\n    assert_version_at_least("1.0.0")\n'
    ),
    "functional_tests/test_reads_version.py": (
        "import config\n\n\ndef test_version():\n    assert config.VERSION\n"
    ),
    # Top-level route handlers: one behind a guard decorator, one without, and a plain function.
    "application/single_app/guards.py": (
        "def signed_in(handler):\n    return handler\n\n\n"
        "def audited(handler):\n    return handler\n"
    ),
    "application/single_app/routes.py": (
        "from guards import audited, signed_in\nfrom web import bp\n\n\n"
        '@bp.route("/api/items")\n@signed_in\ndef list_items():\n    return []\n\n\n'
        '@bp.route("/api/item")\ndef get_item():\n    return {}\n\n\n'
        'def health():\n    return "ok"\n'
    ),
    "functional_tests/test_route_list.py": (
        "import routes\n\n\ndef test_list():\n    assert routes.list_items() == []\n"
    ),
    "functional_tests/test_route_get.py": (
        "import routes\n\n\ndef test_get():\n    assert routes.get_item() == {}\n"
    ),
    "functional_tests/test_route_health.py": (
        "import routes\n\n\ndef test_health():\n    assert routes.health()\n"
    ),
}


def _tiny_selector(root):
    """select_tests.py pointed at a small application and test suite written under ``root``."""
    for name, text in TINY_REPOSITORY.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    select = _load("select_tests")
    select.REPO_ROOT = root
    select.FUNCTIONAL = root / "functional_tests"
    select.SUPPORT = select.FUNCTIONAL / "test_support"
    select.APP = root / "application" / "single_app"

    def changed(module, old, new):
        """The selection when ``old`` was ``new`` in ``module`` before the change."""
        path = f"application/single_app/{module}.py"
        before = TINY_REPOSITORY[path].replace(new, old, 1)
        assert before != TINY_REPOSITORY[path]
        return set(select.select([path], old_source=lambda asked: before if asked == path else None))

    return select, changed


def test_selector_follows_a_changed_name_inside_its_module_and_through_module_objects(tmp_path):
    """plan() reads PROMPT through _messages(); the test calls it as planner.plan(), runtime as planning.plan()."""
    select, changed = _tiny_selector(tmp_path)
    assert select.closed_names(TINY_REPOSITORY["application/single_app/planner.py"], {"PROMPT"}) == {
        "PROMPT", "_messages", "plan",
    }
    assert changed("planner", "Plan the request.", "Answer the request.") == {"test_plan_golden.py", "test_run.py"}
    assert select.importer_names("import planner as planning\n", "planner", {"plan"}) == ({"plan"}, True)
    assert select.importer_names("from planner import plan as make\n", "planner", {"plan"}) == ({"plan", "make"}, False)
    # runtime.py binds services.profiles as load_profiles; prepare() uses it under that name.
    assert "test_prepare.py" in changed("services", "return dict()", "return {}")


def test_selector_follows_application_modules_through_helper_code(tmp_path):
    """A test depends on what the helper definitions it imports load and call, not on the helper file."""
    select, changed = _tiny_selector(tmp_path)
    # The helper loads services; the test calls the changed function on what the helper holds.
    assert changed("services", "if record is not None", "if record") == {"test_aliases.py", "test_fixture_user.py"}
    # The helper calls the changed function; a test of that helper never names it.
    assert changed("services", "return dict()", "return {}") == {
        "test_aliases.py", "test_profiles.py", "test_prepare.py",
    }
    # With all of services changed, every test that can load it is selected. test_step and
    # test_fixture_other import a definition that never touches services from the same helper files.
    assert set(select.select(["application/single_app/services.py"])) == {
        "test_aliases.py", "test_profiles.py", "test_prepare.py", "test_fixture_home.py", "test_fixture_user.py",
    }


def test_selector_does_not_follow_the_version_floor_helper_on_a_version_bump(tmp_path):
    """Every pull request bumps VERSION. The helper finds it with a regular expression over
    config.py; that is not a name the helper resolves, so its users are not selected for a bump."""
    select, changed = _tiny_selector(tmp_path)
    assert changed("config", "1.0.1", "1.0.2") == {"test_reads_version.py"}
    assert set(select.select(["application/single_app/config.py"])) == {"test_floor.py", "test_reads_version.py"}
    code = select.helper_code(TINY_REPOSITORY["functional_tests/test_support/versioning.py"])
    assert "VERSION" not in code["assert_version_at_least"][2]
    assert {"search", "read_text", "CONFIG"} <= code["assert_version_at_least"][2]


def test_selector_sees_a_changed_decorator_as_a_change_to_its_definition(tmp_path):
    """A decorator runs at import and what it returns is what the name is bound to, so a
    definition changes with its decorators and uses the names in them."""
    select, changed = _tiny_selector(tmp_path)
    old = '@bp.route("/api/a")\n@login_required\ndef a():\n    return 1\n\ndef b():\n    return 2\n'
    new = '@bp.route("/api/a")\ndef a():\n    return 1\n\ndef b():\n    return 3\n'
    assert select.changed_names(old, new) == {"a", "b"}
    assert select.changed_names(old, old.replace("@login_required\n", "")) == {"a"}
    record = "@dataclass\nclass Record:\n    name: str\n"
    assert select.changed_names(record, record.replace("@dataclass", "@dataclass(frozen=True)")) == {"Record"}

    # The second guard came off list_items() in the change that edited health(): both are followed.
    path = "application/single_app/routes.py"
    before = TINY_REPOSITORY[path].replace("@signed_in\n", "@signed_in\n@audited\n", 1).replace('"ok"', '"up"', 1)
    assert select.changed_names(before, TINY_REPOSITORY[path]) == {"list_items", "health"}
    assert set(select.select([path], old_source=lambda asked: before if asked == path else None)) == {
        "test_route_list.py", "test_route_health.py",
    }
    # A decorator alone: the handler it decorates, no longer the whole module.
    assert changed("routes", "@signed_in\n@audited\n", "@signed_in\n") == {"test_route_list.py"}
    # A change to the decorator itself reaches the handlers it decorates.
    assert select.names_using(TINY_REPOSITORY[path], {"signed_in"}) == {"list_items"}
    assert changed("guards", "return handler or None", "return handler") == {"test_route_list.py"}
    # Helper code is cut the same way: the text of a fixture starts at its decorator.
    code = select.helper_code(TINY_REPOSITORY["functional_tests/test_fixture_home.py"])
    assert code["loaded"][0].startswith("@pytest.fixture\ndef loaded():")


def test_selector_follows_the_server_modules_a_node_probe_reads(tmp_path):
    """A test that runs a probe in test_support depends on the server modules the probe reads as
    text, and on the names it reads from them (1.0.184: the hand-off client probe was missed
    when the plan schema's constants moved)."""
    select, changed = _tiny_selector(tmp_path)
    support = tmp_path / "functional_tests" / "test_support"
    (support / "planner_probe.mjs").write_text(
        "import './shared_probe.mjs';\nconst MODULES = { planner: 'planner' };\n", encoding="utf-8",
    )
    (support / "shared_probe.mjs").write_text("const REQUEST = ['PROMPT'];\n", encoding="utf-8")
    (support / "other_probe.mjs").write_text("const MODULES = { planner: 'planner' };\n", encoding="utf-8")
    (tmp_path / "functional_tests" / "test_probe_client.py").write_text(
        'PROBE = "planner_probe.mjs"\n\n\ndef test_probe():\n    assert PROBE\n', encoding="utf-8",
    )
    (tmp_path / "functional_tests" / "test_other_probe.py").write_text(
        'PROBE = "other_probe.mjs"\n\n\ndef test_probe():\n    assert PROBE\n', encoding="utf-8",
    )
    # PROMPT is read through the script the probe imports; other_probe never reads PROMPT.
    selected = changed("planner", "Plan the request.", "Answer the request.")
    assert "test_probe_client.py" in selected
    assert "test_other_probe.py" not in selected
    assert "test_other_probe.py" in set(select.select(["application/single_app/planner.py"]))


def test_selector_selects_the_planner_goldens_and_the_alias_test():
    """The change that showed the gap: a planner prompt edit and discover_result_aliases.

    The five golden tests call planner.plan_request() on a module from import_module, and
    plan_request reaches the prompt through other planner functions. The alias test calls
    discover_result_aliases on the module that HarnessEnvironment in test_support loads.
    """
    select = _load("select_tests")
    planner = "application/single_app/functions_orchestration_planner.py"
    services = "application/single_app/functions_orchestration_services.py"
    before = {
        planner: (REPO_ROOT / planner).read_text(encoding="utf-8").replace(
            "PLANNER_PROMPT_SECTIONS = (", "PLANNER_PROMPT_SECTIONS = (  ", 1),
        services: (REPO_ROOT / services).read_text(encoding="utf-8").replace(
            "def discover_result_aliases(", "def discover_result_aliases(  ", 1),
    }
    assert select.changed_names(before[planner], (REPO_ROOT / planner).read_text(encoding="utf-8")) == {
        "PLANNER_PROMPT_SECTIONS",
    }
    assert select.changed_names(before[services], (REPO_ROOT / services).read_text(encoding="utf-8")) == {
        "discover_result_aliases",
    }
    chosen = set(select.select([planner, services], old_source=before.get))
    assert {
        "test_orchestration_workflow_setting_off_golden.py",
        "test_orchestration_workflow_runs_off_golden.py",
        "test_orchestration_workflow_results_off_golden.py",
        "test_orchestration_workflow_run_wait_off_golden.py",
        "test_orchestration_workflow_handoff_off_golden.py",
        "test_orchestration_workflow_results_aliases.py",
    } <= chosen


LISTING_TESTS = {
    "functional_tests/test_walks.py": (
        "import os\n\n\ndef test_walks():\n    assert list(os.walk('application'))\n"
    ),
    "functional_tests/test_globs.py": (
        "from pathlib import Path\n\nAPP = Path('application')\n\n\n"
        "def test_globs():\n    assert [path for path in APP.rglob('*.py')]\n"
    ),
    "functional_tests/test_renamed.py": (
        "from os import listdir as entries\n\n\ndef test_renamed():\n    assert entries('application')\n"
    ),
    # Through a helper: only the test that can run the definition that lists.
    "functional_tests/test_support/sources.py": (
        "import glob\n\n\ndef every_source():\n    return glob.glob('application/**/*.py', recursive=True)\n\n\n"
        "def one_source():\n    return 'application/single_app/config.txt'\n"
    ),
    "functional_tests/test_by_helper.py": (
        "from test_support.sources import every_source\n\n\ndef test_all():\n    assert every_source()\n"
    ),
    "functional_tests/test_by_other_helper.py": (
        "from test_support.sources import one_source\n\n\ndef test_one():\n    assert one_source()\n"
    ),
    # Through a script, and through a script that runs it.
    "scripts/check_sources.py": "import os\n\n\ndef check():\n    return os.listdir('application')\n",
    "scripts/check_everything.py": "import check_sources\n\n\ndef main():\n    return check_sources.check()\n",
    "scripts/print_version.py": "def main():\n    return '1.0.0'\n",
    "functional_tests/test_by_script.py": (
        "SCRIPT = 'scripts/check_sources.py'\n\n\ndef test_script():\n    assert SCRIPT\n"
    ),
    "functional_tests/test_by_outer_script.py": (
        "def test_script(load):\n    assert load('check_everything').main()\n"
    ),
    # None of these lists a folder.
    "functional_tests/test_other_script.py": (
        "SCRIPT = 'scripts/print_version.py'\n\n\ndef test_script():\n    assert SCRIPT\n"
    ),
    "functional_tests/test_tree_walk.py": (
        "import ast\n\n\ndef test_tree():\n    assert list(ast.walk(ast.parse('x = 1')))\n"
    ),
    "functional_tests/test_mentions.py": (
        '"""Run with scripts/check_sources.py; os.walk is not called here."""\n\n\n'
        "def test_mentions():\n    assert True\n"
    ),
}


def test_selector_picks_up_a_new_test_that_lists_a_folder_without_a_list_to_edit(tmp_path):
    """Writing the test file is enough: it is selected for a change it has no other link to."""
    select, changed = _tiny_selector(tmp_path)
    assert select.select(["docs/README.md"]) == []
    assert changed("config", "1.0.1", "1.0.2") == {"test_reads_version.py"}
    for name, text in LISTING_TESTS.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    select, changed = _tiny_selector(tmp_path)
    expected = {
        "test_walks.py", "test_globs.py", "test_renamed.py", "test_by_helper.py",
        "test_by_script.py", "test_by_outer_script.py",
    }
    assert set(select.select(["docs/README.md"])) == expected
    assert changed("config", "1.0.1", "1.0.2") == expected | {"test_reads_version.py"}
    assert not expected & set(select.ALWAYS_RUN)


def test_selector_selects_the_whole_tree_guards_for_a_planner_change():
    """The change that showed the gap: pull request 2228 added a built log_event message to the
    planner, and no check of that pull request ran the test that counts them."""
    select = _load("select_tests")
    planner = "application/single_app/functions_orchestration_planner.py"
    text = (REPO_ROOT / planner).read_text(encoding="utf-8")
    before = text.replace("PLANNER_PROMPT_SECTIONS = (", "PLANNER_PROMPT_SECTIONS = (  ", 1)
    assert before != text
    chosen = set(select.select([planner], old_source=lambda path: before if path == planner else None))
    assert {"test_log_event_fixed_messages.py", "test_import_layering.py"} <= chosen
    assert select.ALWAYS_RUN == ("test_functional_suite_ci_runner.py",)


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
