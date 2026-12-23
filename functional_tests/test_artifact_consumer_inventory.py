#!/usr/bin/env python3
# test_artifact_consumer_inventory.py
"""
Functional test for every place that assumes a document is an extracted file.
Version: 1.0.367
Implemented in: 1.0.367

This test ensures that each function that finds a document's stored file, or matches documents by file
name, has a recorded answer for a workspace artifact, which has no file and whose title may repeat. A new function of that kind fails here until someone decides what
it does and writes it in artifact_document_consumers.json. Where the answer is a check in the
function itself, the check must be there.
"""

import ast
import functools
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / "application" / "single_app"
INVENTORY = ROOT / "functional_tests" / "artifact_document_consumers.json"

FILE_CALLS = {"get_document_blob_storage_info", "get_document_blob_delete_targets", "_active_blob_reference"}
NAME_MATCH = re.compile(r"c\.file_name\s*=\s*@")
ARTIFACT_RULES = {
    "is_artifact_document", "without_artifacts", "document_name_identity", "apply_system_tags",
    "check_artifact_update", "delete_artifact_source",
}
TREATMENTS = {"checked_here", "checked_by_callee", "name_rule"}


def own_nodes(function):
    """The function's own statements, leaving nested functions to be listed under their own names."""
    pending = list(ast.iter_child_nodes(function))
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        yield node
        pending.extend(ast.iter_child_nodes(node))


@functools.lru_cache(maxsize=None)
def find_consumers():
    """Every function of either kind, as ``file::function``, with the kinds it is."""
    found = {}
    for path in sorted(APP_ROOT.rglob("*.py")):
        relative = path.relative_to(APP_ROOT).as_posix()
        if relative.startswith(("static/", "node_modules/")):
            continue
        source = path.read_text(encoding="utf-8-sig")
        if not (NAME_MATCH.search(source) or any(name in source for name in FILE_CALLS)):
            continue
        for function in ast.walk(ast.parse(source)):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            kinds, rules = set(), set()
            for node in own_nodes(function):
                if isinstance(node, ast.Call):
                    name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                    if name in FILE_CALLS:
                        kinds.add("reads_file")
                    if name in ARTIFACT_RULES:
                        rules.add(name)
                elif isinstance(node, ast.Constant) and isinstance(node.value, str) and NAME_MATCH.search(node.value):
                    kinds.add("matches_name")
            if kinds:
                entry = found.setdefault(f"{relative}::{function.name}", {"kinds": set(), "rules": set()})
                entry["kinds"] |= kinds
                entry["rules"] |= rules
    return found


def test_every_consumer_has_a_recorded_answer():
    found = find_consumers()
    recorded = json.loads(INVENTORY.read_text(encoding="utf-8"))["consumers"]
    missing = sorted(set(found) - set(recorded))
    assert not missing, (
        "These functions read a document's file or match documents by name. Decide what each does "
        f"with a map, which has no file, and record it in {INVENTORY.name}: {missing}"
    )
    gone = sorted(set(recorded) - set(found))
    assert not gone, f"Remove these from {INVENTORY.name}; they no longer do any of that: {gone}"


def test_each_answer_is_one_the_code_gives():
    found = find_consumers()
    recorded = json.loads(INVENTORY.read_text(encoding="utf-8"))["consumers"]
    for name, answer in recorded.items():
        assert answer["treatment"] in TREATMENTS, (name, answer)
        assert len(answer["reason"]) >= 20, (name, "say why")
        assert sorted(answer["kinds"]) == sorted(found[name]["kinds"]), (name, found[name]["kinds"])
        if answer["treatment"] == "checked_here":
            assert found[name]["rules"], f"{name} is recorded as checking for a map, but doesn't."


if __name__ == "__main__":
    if "--list" in sys.argv:
        for consumer, details in find_consumers().items():
            print(consumer, sorted(details["kinds"]), sorted(details["rules"]))
        sys.exit(0)
    for check in (test_every_consumer_has_a_recorded_answer, test_each_answer_is_one_the_code_gives):
        check()
    print("All document consumers have a recorded answer for maps.")
