#!/usr/bin/env python3
# test_cosmos_contract_shards.py
"""
Functional test for the sharded Cosmos response contract check.
Version: 1.0.218
Implemented in: 1.0.218

This test ensures that splitting the Cosmos contract tests across CI shards
drops, skips and weakens nothing: every selected contract test is in exactly
one shard for any shard count, every shard process loads the network guard,
a failed, stopped or empty file fails its shard, and the workflow keeps the
review gate and one roll-up check named cosmos-contracts that accepts only
success.
"""

from collections import Counter
import importlib.util
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "cosmos-response-contract-check.yml"
SPEC = importlib.util.spec_from_file_location(
    "cosmos_contract_shards_checker", ROOT / "scripts" / "check_cosmos_response_boundaries.py",
)
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)
PLUGIN_RUNTIME_FILES = (
    "functional_tests/test_plugin_discovery_identity.py",
    "functional_tests/test_orchestration_document_action_end_to_end.py",
    "functional_tests/test_orchestration_document_loader_reliability.py",
)


@pytest.fixture(scope="module")
def selection():
    inventory = json.loads(checker.INVENTORY.read_text(encoding="utf-8"))
    targets = checker.runtime_test_targets(inventory)
    return targets, checker.targets_by_file(targets)


@pytest.fixture(scope="module")
def workflow():
    return yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


@pytest.mark.parametrize("count", range(1, 9))
def test_every_contract_selector_is_in_exactly_one_shard(selection, count):
    targets, grouped = selection
    files_seen = Counter()
    selectors_seen = Counter()
    for index in range(1, count + 1):
        for filename in checker.shard_files(grouped, (index, count)):
            files_seen[filename] += 1
            selectors_seen.update(grouped[filename])
    assert set(files_seen) == set(grouped), "A contract test file is in no shard."
    assert set(files_seen.values()) == {1}, "A contract test file is in two shards."
    assert set(selectors_seen.values()) == {1}
    # Every selected test runs: on its own, or inside its whole file.
    for target in targets:
        filename = target.partition("::")[0]
        assert target in selectors_seen or filename in selectors_seen, target


def test_selection_names_real_files_and_keeps_plugin_runtime_files_whole(selection):
    _, grouped = selection
    for filename in grouped:
        assert (ROOT / filename).is_file(), filename
    for filename in PLUGIN_RUNTIME_FILES:
        assert grouped[filename] == [filename]


def test_shard_argument_uses_run_tests_rule_and_requires_run_contracts(monkeypatch):
    files = [f"functional_tests/test_{name}.py" for name in "fbdaec"]
    assert checker.shard_files(files, (2, 4)) == sorted(files)[1::4]
    assert checker.shard_files(files, None) == sorted(files)
    monkeypatch.setattr(sys, "argv", ["check_cosmos_response_boundaries.py", "--shard", "1/4"])
    with pytest.raises(SystemExit) as refused:
        checker.main()
    assert refused.value.code == 2
    monkeypatch.setattr(sys, "argv", ["check_cosmos_response_boundaries.py", "--run-contracts", "--shard", "5/4"])
    with pytest.raises(SystemExit) as refused:
        checker.main()
    assert refused.value.code == 2


@pytest.fixture
def stub_root(tmp_path, monkeypatch):
    inventory = tmp_path / "inventory.json"
    inventory.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(checker, "ROOT", tmp_path)
    monkeypatch.setattr(checker, "INVENTORY", inventory)
    monkeypatch.setattr(checker, "scan_boundaries", lambda: {})
    monkeypatch.setattr(checker, "scan_doubles", lambda: {})
    monkeypatch.setattr(checker, "validate_inventory", lambda *args, **kwargs: [])
    monkeypatch.setattr(checker, "runtime_test_targets", lambda inventory: [
        f"functional_tests/test_file_{index}.py" for index in range(1, 8)
    ])
    return tmp_path


def _stub_children(monkeypatch, outcomes):
    ran = []

    def run_child(command, **kwargs):
        argument_file = Path(next(argument[1:] for argument in command if argument.startswith("@")))
        name = Path(argument_file.read_text(encoding="utf-8").splitlines()[0]).name
        ran.append(name)
        assert command[command.index("test_support.cosmos_network_guard") - 1] == "-p"
        outcome = outcomes.get(name, 0)
        if outcome == "timeout":
            raise checker.subprocess.TimeoutExpired(command, kwargs["timeout"])
        summary = "no tests ran in 0.01s" if outcome == 5 else "3 passed in 0.01s"
        return SimpleNamespace(returncode=outcome, stdout=summary + "\n", stderr="")

    monkeypatch.setattr(checker.subprocess, "run", run_child)
    return ran


def test_shard_runs_only_its_files_and_counts_tests(stub_root, monkeypatch, capsys):
    ran = _stub_children(monkeypatch, {})
    monkeypatch.setattr(sys, "argv", ["check_cosmos_response_boundaries.py", "--run-contracts", "--shard", "2/3"])
    assert checker.main() == 0
    assert sorted(ran) == ["test_file_2.py", "test_file_5.py"]
    output = capsys.readouterr().out
    assert "Shard 2 of 3: 2 of 7 contract test files." in output
    assert "2 of 2 contract test files passed (6 tests), 0 failed." in output


@pytest.mark.parametrize(("outcome", "status"), [(1, "FAILED"), ("timeout", "TIMEOUT"), (5, "EMPTY")])
def test_failed_stopped_or_empty_file_fails_the_shard_and_is_named(stub_root, monkeypatch, capsys, outcome, status):
    ran = _stub_children(monkeypatch, {"test_file_4.py": outcome})
    monkeypatch.setattr(sys, "argv", ["check_cosmos_response_boundaries.py", "--run-contracts"])
    assert checker.main() == 1
    assert len(ran) == 7, "One failing file must not stop the others."
    output = capsys.readouterr().out
    assert re.search(rf"^{status}\s+functional_tests/test_file_4\.py", output, re.MULTILINE)
    assert "  failed: functional_tests/test_file_4.py" in output
    assert "6 of 7 contract test files passed" in output


def test_workflow_shards_contracts_and_rolls_up_into_cosmos_contracts(workflow):
    jobs = workflow["jobs"]
    assert set(jobs) == {"review", "contracts", "cosmos-contracts"}

    review_commands = [step["run"] for step in jobs["review"]["steps"] if "run" in step]
    assert review_commands[-1] == "python scripts/check_cosmos_response_boundaries.py"
    assert any("functional_tests/test_cosmos_contract_shards.py" in command for command in review_commands)

    contracts = jobs["contracts"]
    strategy = contracts["strategy"]
    assert strategy["fail-fast"] == "false"
    shards = [int(shard) for shard in strategy["matrix"]["shard"]]
    assert shards == list(range(1, len(shards) + 1)) and len(shards) >= 2
    commands = [step["run"] for step in contracts["steps"] if "run" in step]
    run_command = (
        "python scripts/check_cosmos_response_boundaries.py --run-contracts "
        "--shard ${{ matrix.shard }}/${{ strategy.job-total }}"
    )
    assert commands[-1] == run_command
    tokenizer = 'python -c "import tiktoken; tiktoken.get_encoding(\'cl100k_base\'); tiktoken.get_encoding(\'o200k_base\')"'
    assert commands.index(tokenizer) < commands.index(run_command)
    assert contracts["env"]["TIKTOKEN_CACHE_DIR"] == "${{ github.workspace }}/.cosmos-contract-assets/tiktoken"

    rollup = jobs["cosmos-contracts"]
    assert rollup["name"] == "cosmos-contracts"
    assert rollup["if"] == "always()"
    assert set(rollup["needs"]) == set(jobs) - {"cosmos-contracts"}
    script = rollup["steps"][-1]["run"]
    assert rollup["steps"][-1]["env"]["RESULTS"] == "${{ join(needs.*.result, ' ') }}"
    assert '[ "$result" != "success" ]' in script and "skipped" not in script

    assert workflow["concurrency"]["cancel-in-progress"] == "true"


def test_workflow_weakens_nothing_and_pins_every_action():
    source = WORKFLOW.read_text(encoding="utf-8")
    for weakening in ("-k ", "--maxfail", "--deselect", "continue-on-error", "--ignore"):
        assert weakening not in source, weakening
    uses = re.findall(r"uses:\s*(\S+)", source)
    assert uses
    for action in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", action), action


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", *sys.argv[1:]]))
