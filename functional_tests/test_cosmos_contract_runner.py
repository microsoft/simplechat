# test_cosmos_contract_runner.py
"""Functional tests for portable, isolated Cosmos contract subprocess execution.

Version: 1.0.218
Implemented in: 0.261.399; one process per file in 1.0.218

The full selection must survive Windows command limits without changing node
IDs, child exit codes, or network blocking before collection.
"""

import importlib.util
import ast
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import warnings
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "cosmos_contract_runner_checker", ROOT / "scripts" / "check_cosmos_response_boundaries.py",
)
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)


def test_inventory_digest_preserves_reviewed_empty_ast_fields():
    """Python 3.13's dump default must not invalidate unchanged 3.12 reviews."""
    node = ast.parse("def example():\n    return None\n").body[0]
    options = {"include_attributes": False}
    if sys.version_info >= (3, 13):
        options["show_empty"] = True
    expected = hashlib.sha256(ast.dump(node, **options).encode("utf-8")).hexdigest()
    assert checker._digest(node) == expected


def test_inventory_digest_emits_no_constructor_deprecation_warnings():
    """The touched digest path must stay quiet without suppressing app warnings."""
    tree = ast.parse("def example(value=None):\n    return {'value': value}\n")
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always", DeprecationWarning)
        checker._digest(tree)
        checker._digest(ast.Module(body=tree.body, type_ignores=[]))
    assert not [item for item in captured if issubclass(item.category, DeprecationWarning)]


@pytest.fixture
def contract_runner_root(tmp_path, monkeypatch):
    root = tmp_path / "workspace with spaces"
    root.mkdir()
    inventory = root / "inventory.json"
    inventory.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(checker, "ROOT", root)
    monkeypatch.setattr(checker, "INVENTORY", inventory)
    monkeypatch.setattr(checker, "scan_boundaries", lambda: {})
    monkeypatch.setattr(checker, "scan_doubles", lambda: {})
    monkeypatch.setattr(checker, "validate_inventory", lambda *args, **kwargs: [])
    monkeypatch.setattr(sys, "argv", ["check_cosmos_response_boundaries.py", "--run-contracts"])
    return root




@pytest.mark.parametrize("launch_failure", [False, True])
def test_contract_runner_runs_one_guarded_child_per_file_and_cleans_argument_files(
    contract_runner_root, monkeypatch, launch_failure,
):
    root = contract_runner_root
    long_ids = [
        f"functional_tests/test_owner_long.py::test_contract[case {index:04d} with spaces]"
        for index in range(512)
    ]
    targets = [
        *long_ids,
        "functional_tests/test_owner_whole.py",
        "functional_tests/test_owner_mixed.py",
        "functional_tests/test_owner_mixed.py::test_already_inside_the_whole_file",
    ]
    expected = {
        "test_owner_long.py": [str(root / target) for target in sorted(long_ids)],
        "test_owner_whole.py": [str(root / "functional_tests" / "test_owner_whole.py")],
        "test_owner_mixed.py": [str(root / "functional_tests" / "test_owner_mixed.py")],
    }
    old_length = len(subprocess.list2cmdline([sys.executable, "-m", "pytest", *expected["test_owner_long.py"]]))
    assert old_length > 32767
    monkeypatch.setattr(checker, "runtime_test_targets", lambda inventory: targets)
    monkeypatch.setenv("PYTHONPATH", "retained-python-path")
    monkeypatch.setenv("COSMOS_RUNNER_SENTINEL", "retained")
    seen = {}

    def run_child(command, *, cwd, env, check, **kwargs):
        argument_files = [argument[1:] for argument in command if argument.startswith("@")]
        assert len(argument_files) == 1
        argument_file = Path(argument_files[0])
        actual = argument_file.read_text(encoding="utf-8").splitlines()
        name = Path(actual[0].partition("::")[0]).name
        seen[name] = argument_file
        assert actual == expected[name]
        assert len(subprocess.list2cmdline(command)) < 32767
        assert command[:3] == [sys.executable, "-m", "pytest"]
        # The guard is a -p plugin, so it loads before any selector is collected.
        guard = command.index("test_support.cosmos_network_guard")
        assert command[guard - 1] == "-p" and guard < command.index(f"@{argument_file}")
        assert command[-3:] == ["-q", "--disable-warnings", "--tb=short"]
        assert cwd == root and check is False
        assert kwargs["capture_output"] is True and kwargs["timeout"] == checker.CONTRACT_FILE_TIMEOUT_SECONDS
        assert env["COSMOS_RUNNER_SENTINEL"] == "retained"
        assert env["PYTHONPATH"].split(os.pathsep) == [
            str(root / "application" / "single_app"), str(root / "functional_tests"),
            "retained-python-path",
        ]
        if launch_failure:
            raise OSError("Contract child could not start.")
        code = 7 if name == "test_owner_whole.py" else 0
        return SimpleNamespace(returncode=code, stdout="1 passed in 0.01s\n", stderr="")

    monkeypatch.setattr(checker.subprocess, "run", run_child)
    if launch_failure:
        with pytest.raises(OSError, match="could not start"):
            checker.main()
    else:
        assert checker.main() == 1
        assert set(seen) == set(expected)
    assert seen
    assert not any(argument_file.parent.exists() for argument_file in seen.values())


def test_contract_runner_uses_real_child_selection_and_guard_before_collection(
    contract_runner_root, monkeypatch, capsys,
):
    tests = contract_runner_root / "functional_tests"
    tests.mkdir()
    test_file = tests / "test_selected.py"
    test_file.write_text(
        "import socket\n"
        "import pytest\n"
        "if socket.getaddrinfo.__module__ != 'test_support.cosmos_network_guard':\n"
        "    raise AssertionError('Network guard was not active before collection.')\n"
        "with pytest.raises(AssertionError, match='cannot access the network'):\n"
        "    socket.getaddrinfo('contract.invalid', 443)\n"
        "@pytest.mark.parametrize('choice', ['case with spaces', 'second'])\n"
        "def test_selected(choice):\n"
        "    if choice not in {'case with spaces', 'second'}:\n"
        "        raise AssertionError('Unexpected parameter.')\n"
        "def test_unselected():\n"
        "    raise AssertionError('An unselected test ran.')\n",
        encoding="utf-8",
    )
    targets = [
        "functional_tests/test_selected.py::test_selected[case with spaces]",
        "functional_tests/test_selected.py::test_selected[second]",
    ]
    monkeypatch.setattr(checker, "runtime_test_targets", lambda inventory: targets)
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "functional_tests"))
    result = checker.main()
    output = capsys.readouterr().out
    assert result == 0, output
    assert "ok      functional_tests/test_selected.py" in output
    assert "2 passed" in output
    assert "1 of 1 contract test files passed (2 tests), 0 failed." in output
