# check_cosmos_response_boundaries.py
"""Maintain reviewed Cosmos point boundaries and test-double representation contracts.

This is a change/inventory guard, not a static proof of interprocedural safety.
Regeneration retains reviews only for unchanged boundary implementations.

``--run-contracts`` runs every selected test file in its own pytest process,
several at once (``--jobs``, default: the number of CPUs), each with the network
guard loaded before collection. ``--shard K/N`` runs every Nth selected file
starting with the Kth, the same rule ``scripts/run_tests.py`` uses, which is how
CI splits the contracts across jobs.
"""

import argparse
import ast
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CONTRACT_FILE_TIMEOUT_SECONDS = 1200
# pytest's exit code when it collected no tests.
NO_TESTS_COLLECTED = 5
INVENTORY = ROOT / "functional_tests" / "cosmos_response_boundaries.json"
POINT_METHODS = frozenset({
    "read_item", "create_item", "replace_item", "upsert_item", "patch_item", "delete_item",
})
BATCH_METHODS = frozenset({"execute_item_batch", "read_many"})
CLASSIFICATIONS = frozenset({
    "normalized-strict", "sdk-compatible", "response-unused", "not-cosmos",
})
DOUBLE_CLASSIFICATIONS = frozenset({
    "sdk-default", "legacy-inline", "domain-double", "fault-injection", "explicit-compatibility",
})
COSMOS_DOUBLE_BASES = frozenset({
    "AtomicMemoryContainer", "CosmosContainer", "OfflineContainer", "FakeCosmosContainer", "ResultContainer",
})
DOMAIN_DOUBLE_TARGETS = frozenset({
    "functional_tests/test_support/workflow_chat_delivery_fakes.py::FakeRuntime",
    "functional_tests/test_support/workflow_chat_delivery_fakes.py::FakeRuntime.factory._Store",
    "functional_tests/test_support/workflow_chat_delivery_fakes.py::FakeResultReader",
    "functional_tests/test_support/orchestration_results.py::ResultFixture",
})
CORE_CONTRACT_TESTS = frozenset({
    "functional_tests/test_cosmos_contract_runner.py",
    "functional_tests/test_cosmos_document_boundaries.py",
    "functional_tests/test_orchestration_cosmos_response_contract.py",
    "functional_tests/test_orchestration_operation_runtime.py",
    "functional_tests/test_orchestration_email_review_flow.py",
    "functional_tests/test_orchestration_operation_imports.py",
    "functional_tests/test_orchestration_result_imports.py",
    "functional_tests/test_orchestration_failure_telemetry.py",
    "functional_tests/test_m365_cosmos_sdk_contract.py",
    "functional_tests/test_m365_pending_authorization.py",
    "functional_tests/test_workflow_chat_delivery_concurrency.py",
    "functional_tests/test_workflow_chat_delivery_save_guard.py",
    "functional_tests/test_orchestration_harness_execution.py::test_catalog_and_scheduler_fixtures_share_current_transport_types",
    # Real plugin discovery and document-action runtime with the network blocked.
    "functional_tests/test_plugin_discovery_identity.py",
    "functional_tests/test_orchestration_document_action_end_to_end.py",
    "functional_tests/test_orchestration_document_loader_reliability.py",
})


def _digest(node):
    options = {"include_attributes": False}
    if sys.version_info >= (3, 13):
        # 3.13 omits empty optional fields by default. Keep the existing reviewed
        # representation rather than reapproving every unchanged storage owner.
        options["show_empty"] = True
    return hashlib.sha256(ast.dump(node, **options).encode("utf-8")).hexdigest()


def review_digest(boundary):
    return hashlib.sha256(json.dumps(boundary, sort_keys=True).encode("utf-8")).hexdigest()


def _python_files(directory):
    for parent, directories, filenames in os.walk(directory):
        directories[:] = sorted(
            name for name in directories if name not in {".venv", "node_modules", "__pycache__"}
        )
        for name in sorted(filenames):
            if name.endswith(".py"):
                yield Path(parent) / name


class BoundaryVisitor(ast.NodeVisitor):
    def __init__(self):
        self.scope = []
        self.owners = {}

    def visit_ClassDef(self, node):
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_FunctionDef(self, node):
        self.scope.append(node.name)
        self._record_scope(node, ".".join(self.scope))
        self.generic_visit(node)
        self.scope.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Module(self, node):
        self._record_scope(node, "<module>")
        self.generic_visit(node)

    def _record_scope(self, node, owner):
        points = []
        queries = []
        batches = []
        parents = {child: parent for parent in ast.walk(node) for child in ast.iter_child_nodes(parent)}
        pending = list(ast.iter_child_nodes(node))
        children = []
        while pending:
            child = pending.pop(0)
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            children.append(child)
            pending.extend(ast.iter_child_nodes(child))
        for child in sorted(children, key=lambda value: (getattr(value, "lineno", 0), getattr(value, "col_offset", 0))):
            methods = POINT_METHODS | BATCH_METHODS | {"query_items", "read_all_items"}
            if isinstance(child, ast.Attribute) and child.attr in methods:
                method, receiver = child.attr, child.value
            elif (
                isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
                and child.func.id == "getattr" and len(child.args) > 1
                and isinstance(child.args[1], ast.Constant) and child.args[1].value in methods
            ):
                method, receiver = child.args[1].value, child.args[0]
            else:
                continue
            parent = parents.get(child)
            called = isinstance(parent, ast.Call) and parent.func is child
            statement = parents.get(parent) if called else parent
            exposure = (
                "unused" if isinstance(statement, ast.Expr)
                else "returned" if isinstance(statement, ast.Return)
                else "consumed" if called else "helper-reference"
            )
            entry = {
                "method": method,
                "receiver": ast.unparse(receiver),
                "response": exposure,
            }
            target = (
                queries if method in {"query_items", "read_all_items"}
                else batches if method in BATCH_METHODS else points
            )
            target.append(entry)
        if points or queries or batches:
            self.owners[owner] = {"sha256": _digest(node), "points": points, "queries": queries, "batches": batches}


def scan_boundaries(root=ROOT):
    owners = {}
    for directory in ("application", "scripts", "deployers"):
        for path in _python_files(root / directory):
            visitor = BoundaryVisitor()
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            visitor.visit(tree)
            module_digest = _digest(tree)
            for name, value in visitor.owners.items():
                value["module_sha256"] = module_digest
                owners[f"{path.relative_to(root).as_posix()}::{name}"] = value
    return owners


def inspect_doubles(filename, source):
    doubles = {}

    class DoubleVisitor(ast.NodeVisitor):
        def __init__(self, filename):
            self.filename = filename
            self.scope = []
            self.seams = {}

        def visit_FunctionDef(self, node):
            self.scope.append(node.name)
            self.generic_visit(node)
            self.scope.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node):
            self.scope.append(node.name)
            methods = {item.name for item in node.body if isinstance(item, ast.FunctionDef)}
            key = f"{self.filename}::{'.'.join(self.scope)}"
            inherited = [
                ast.unparse(base) for base in node.bases
                if isinstance(base, ast.Name) and base.id in COSMOS_DOUBLE_BASES
            ]
            cosmos = bool(methods & (POINT_METHODS | BATCH_METHODS) or inherited)
            if cosmos or key in DOMAIN_DOUBLE_TARGETS:
                doubles[key] = {
                    "sha256": _digest(node), "methods": sorted(methods & (POINT_METHODS | BATCH_METHODS)),
                    "kind": "class" if cosmos else "domain", "inherited_bases": inherited,
                }
            self.generic_visit(node)
            self.scope.pop()

        def visit_Call(self, node):
            methods = {keyword.arg for keyword in node.keywords} & (POINT_METHODS | BATCH_METHODS)
            patched = (
                isinstance(node.func, ast.Attribute) and node.func.attr in {"setattr", "object"}
                and len(node.args) > 1 and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in POINT_METHODS | BATCH_METHODS
            )
            if patched:
                methods.add(node.args[1].value)
            if methods:
                scope = ".".join(self.scope) or "<module>"
                sequence = self.seams.get(scope, 0) + 1
                self.seams[scope] = sequence
                key = f"{self.filename}::{scope}::point-seam-{sequence}"
                doubles[key] = {"sha256": _digest(node), "methods": sorted(methods), "kind": "seam"}
            self.generic_visit(node)

    tree = ast.parse(source)
    DoubleVisitor(filename).visit(tree)
    for node in ast.walk(tree):
        if (
            not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Constant)
            or not isinstance(node.value.value, str)
            or not any(f"def {method}(" in node.value.value for method in POINT_METHODS | BATCH_METHODS)
        ):
            continue
        targets = [target.id for target in node.targets if isinstance(target, ast.Name)]
        if not targets:
            continue
        try:
            embedded_tree = ast.parse(node.value.value)
        except SyntaxError:
            continue
        embedded = inspect_doubles(f"{filename}::embedded-{targets[0]}", node.value.value)
        for value in embedded.values():
            value["embedded_source_sha256"] = _digest(embedded_tree)
        doubles.update(embedded)
    imports = [
        node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
    ]
    imports_digest = _digest(ast.Module(body=imports, type_ignores=[]))
    for value in doubles.values():
        value["imports_sha256"] = imports_digest
    return doubles


def scan_doubles(root=ROOT):
    doubles = {}
    for directory in ("functional_tests", "ui_tests"):
        for path in _python_files(root / directory):
            doubles.update(inspect_doubles(
                path.relative_to(root).as_posix(), path.read_text(encoding="utf-8-sig"),
            ))
    return doubles


def validate_inventory(actual, doubles, inventory, root=ROOT, *, domain_targets=()):
    errors = []
    evidence_cache = {}
    for section, current, classifications in (
        ("owners", actual, CLASSIFICATIONS), ("doubles", doubles, DOUBLE_CLASSIFICATIONS),
    ):
        reviewed = inventory.get(section, {})
        for key in sorted(current.keys() | reviewed.keys()):
            if key not in reviewed:
                errors.append(f"Unreviewed {section}: {key}")
                continue
            if key not in current:
                errors.append(f"Stale {section} review: {key}")
                continue
            entry = reviewed[key]
            if entry.get("boundary") != current[key]:
                errors.append(f"Changed {section} requires review: {key}")
            if entry.get("classification") not in classifications or not entry.get("contract", "").strip():
                errors.append(f"Missing classification/consumer contract: {key}")
            if section == "owners" and entry.get("classification") in {"normalized-strict", "sdk-compatible"}:
                if entry.get("evidence_scope") not in {"owner-runtime", "sdk-api-and-source-review"}:
                    errors.append(f"Missing runtime evidence scope: {key}")
                elif entry.get("evidence_scope") == "owner-runtime" and entry.get("tests") == [
                    "functional_tests/test_cosmos_document_boundaries.py"
                ]:
                    errors.append(f"Utility-only test is not owner-runtime evidence: {key}")
            evidence = entry.get("tests", [])
            if entry.get("classification") not in {"response-unused", "not-cosmos", "domain-double", "legacy-inline"}:
                if not evidence:
                    errors.append(f"Missing runtime evidence: {key}")
            for test in evidence:
                filename, _, function = test.partition("::")
                path = root / filename
                if not path.resolve().is_relative_to(root.resolve()) or not filename.startswith(("functional_tests/", "ui_tests/")):
                    errors.append(f"Evidence must be a repository test: {test}")
                    continue
                if filename not in evidence_cache:
                    evidence_cache[filename] = (
                        {node.name for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig")))
                         if isinstance(node, ast.FunctionDef)}
                        if path.is_file() else None
                    )
                names = evidence_cache[filename]
                if names is None:
                    errors.append(f"Missing evidence file: {test}")
                elif function and function not in names:
                    errors.append(f"Stale evidence function: {test}")
    baseline = inventory.get("legacy_double_baseline", {})
    for key, digest in baseline.items():
        if key not in doubles or review_digest(doubles[key]) != digest:
            errors.append(f"Stale legacy double exemption: {key}")
    for key, entry in inventory.get("doubles", {}).items():
        if entry.get("classification") == "legacy-inline" and (
            key not in doubles or baseline.get(key) != review_digest(doubles[key])
        ):
            errors.append(f"New/changed Cosmos double cannot use legacy-inline: {key}")
    seam_baseline = inventory.get("compatibility_seam_baseline", {})
    for key, digest in seam_baseline.items():
        if key not in doubles or review_digest(doubles[key]) != digest:
            errors.append(f"Stale compatibility seam exemption: {key}")
    for key, entry in inventory.get("doubles", {}).items():
        if entry.get("classification") == "explicit-compatibility" and (
            key not in doubles or doubles[key].get("kind") != "seam"
            or seam_baseline.get(key) != review_digest(doubles[key])
        ):
            errors.append(f"New/changed seam needs runtime fault-injection evidence: {key}")
    owner_baseline = inventory.get("source_review_baseline", {})
    for key, digest in owner_baseline.items():
        if key not in actual or review_digest(actual[key]) != digest:
            errors.append(f"Stale source-only owner review: {key}")
    for key, entry in inventory.get("owners", {}).items():
        if entry.get("evidence_scope") == "sdk-api-and-source-review":
            if key not in actual or owner_baseline.get(key) != review_digest(actual[key]):
                errors.append(f"New/changed owner needs owner-runtime SDK evidence: {key}")
    for key in domain_targets:
        if key not in doubles:
            errors.append(f"Stale domain-double classification target: {key}")
    return errors


def refresh_inventory(current, doubles, previous):
    """Never assign a compatibility classification or preserve a changed review automatically."""
    result = {
        **previous,
        "schema_version": 1,
        "legacy_double_baseline": previous.get("legacy_double_baseline", {}),
        "source_review_baseline": previous.get("source_review_baseline", {}),
        "owners": {}, "doubles": {},
    }
    for section, entries in (("owners", current), ("doubles", doubles)):
        for key, boundary in sorted(entries.items()):
            prior = previous.get(section, {}).get(key, {})
            result[section][key] = (
                prior if prior.get("boundary") == boundary else {
                    "boundary": boundary, "classification": "review-required",
                    "contract": "", "tests": [],
                }
            )
    return result


def runtime_test_targets(inventory):
    targets = set(CORE_CONTRACT_TESTS)
    for section in ("owners", "doubles"):
        for entry in inventory.get(section, {}).values():
            if entry.get("evidence_scope") == "owner-runtime" or entry.get("classification") in {
                "sdk-default", "domain-double", "fault-injection",
            }:
                targets.update(entry.get("tests", []))
    return sorted(targets)


def _load_shard_parser():
    """Use run_tests.py's K/N parser so both runners read --shard the same way."""
    spec = importlib.util.spec_from_file_location(
        "simplechat_run_tests", Path(__file__).resolve().parent / "run_tests.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._shard


def targets_by_file(targets):
    """Group selectors by test file: a whole file stays whole, test ids stay together."""
    grouped = {}
    for target in targets:
        filename, separator, scope = target.partition("::")
        grouped.setdefault(filename, set()).add(target if separator else filename)
    result = {}
    for filename, selectors in grouped.items():
        # A whole-file selector already runs every test id of that file.
        result[filename] = [filename] if filename in selectors else sorted(selectors)
    return dict(sorted(result.items()))


def shard_files(files, shard):
    """Every Nth file starting with the Kth, as scripts/run_tests.py shards the functional suite."""
    files = sorted(files)
    if not shard:
        return files
    index, count = shard
    return files[index - 1::count]


def _pytest_summary(output):
    for line in reversed(output.strip().splitlines()):
        if re.search(r"\b\d+ (passed|failed|errors?|skipped)\b|no tests ran", line):
            return line.strip().strip("=").strip()
    return ""


def run_contract_files(file_selectors, jobs=None, file_timeout=CONTRACT_FILE_TIMEOUT_SECONDS):
    """Run each test file in its own guarded pytest process; return 1 if any file did not pass."""
    environment = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join((
            str(ROOT / "application" / "single_app"), str(ROOT / "functional_tests"),
            os.environ.get("PYTHONPATH", ""),
        )),
    }
    print(f"Running {len(file_selectors)} contract test files, one pytest process each.", flush=True)
    with tempfile.TemporaryDirectory(prefix="simplechat-cosmos-contracts-") as directory:

        def run_file(position, filename, selectors):
            # Selectors go in an argument file: test ids with spaces and long
            # selections must survive the Windows command-length limit.
            arguments = Path(directory) / f"pytest-arguments-{position:04d}.txt"
            arguments.write_text(
                "\n".join(str(ROOT / selector) for selector in selectors) + "\n", encoding="utf-8",
            )
            command = [
                sys.executable, "-m", "pytest", "-p", "test_support.cosmos_network_guard",
                "-p", "no:cacheprovider", f"@{arguments}", "-q", "--disable-warnings", "--tb=short",
            ]
            started = time.monotonic()
            try:
                result = subprocess.run(
                    command, cwd=ROOT, env=environment, check=False, capture_output=True,
                    text=True, encoding="utf-8", errors="replace", timeout=file_timeout,
                )
                code, output = result.returncode, (result.stdout or "") + (result.stderr or "")
            except subprocess.TimeoutExpired:
                code, output = "timeout", f"stopped after {file_timeout}s"
            return filename, code, output, time.monotonic() - started

        failed = []
        passed_tests = 0
        with ThreadPoolExecutor(max_workers=jobs or os.cpu_count() or 1) as pool:
            futures = [
                pool.submit(run_file, position, filename, selectors)
                for position, (filename, selectors) in enumerate(file_selectors.items())
            ]
            for future in as_completed(futures):
                filename, code, output, seconds = future.result()
                summary = _pytest_summary(output)
                if code == 0:
                    match = re.search(r"\b(\d+) passed\b", summary)
                    passed_tests += int(match.group(1)) if match else 0
                    print(f"ok      {filename}  {seconds:.0f}s  {summary}", flush=True)
                    continue
                failed.append(filename)
                if code == "timeout":
                    status = "TIMEOUT"
                elif code == NO_TESTS_COLLECTED:
                    # A contract file that collects nothing proves nothing.
                    status = "EMPTY"
                else:
                    status = "FAILED"
                print(f"{status:7} {filename}  {seconds:.0f}s  {summary}", flush=True)
                print(output[-6000:], flush=True)
    print(
        f"{len(file_selectors) - len(failed)} of {len(file_selectors)} contract test files passed "
        f"({passed_tests} tests), {len(failed)} failed."
    )
    for filename in sorted(failed):
        print(f"  failed: {filename}")
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--refresh", action="store_true", help="Stage changed boundaries for manual review.")
    mode.add_argument("--run-contracts", action="store_true", help="Run core and reviewed owner/double SDK tests with network blocked.")
    parser.add_argument("--shard", type=_load_shard_parser(), help="K/N: with --run-contracts, run only the Kth of N slices of the contract files")
    parser.add_argument("--jobs", type=int, help="with --run-contracts, contract test files run at once (default: CPU count)")
    args = parser.parse_args()
    if (args.shard or args.jobs) and not args.run_contracts:
        parser.error("--shard and --jobs apply only with --run-contracts")
    previous = json.loads(INVENTORY.read_text(encoding="utf-8")) if INVENTORY.exists() else {}
    owners, doubles = scan_boundaries(), scan_doubles()
    if args.refresh:
        result = refresh_inventory(owners, doubles, previous)
        INVENTORY.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        return 0
    errors = validate_inventory(owners, doubles, previous, domain_targets=DOMAIN_DOUBLE_TARGETS)
    for error in errors:
        print(error)
    print(f"Cosmos boundary review: {len(owners)} owners, {len(doubles)} doubles, {len(errors)} review gaps.")
    if errors:
        return 1
    if args.run_contracts:
        grouped = targets_by_file(runtime_test_targets(previous))
        chosen = shard_files(grouped, args.shard)
        if args.shard:
            print(f"Shard {args.shard[0]} of {args.shard[1]}: {len(chosen)} of {len(grouped)} contract test files.")
        return run_contract_files({filename: grouped[filename] for filename in chosen}, jobs=args.jobs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
