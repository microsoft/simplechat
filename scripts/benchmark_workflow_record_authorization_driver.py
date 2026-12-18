# benchmark_workflow_record_authorization_driver.py
"""The scenarios ``benchmark_workflow_record_authorization.py`` runs in one version of the repository.

Run by that script with pytest, inside the functional tests of the version measured (base ref or
working tree), so that version's runtime, runner, result store and readers run against the tests'
in-memory containers. Every container call is counted by the record it touches and its returned
bytes are measured; lineage walks and the proofs they expand are counted too.
Not a test: it records what it measured in ``BENCH_OUT`` (JSON).
"""

import importlib
import json
import os
import sys
import time

TESTS = os.environ["BENCH_TESTS"]
sys.path.insert(0, TESTS)

import test_workflow_handoff_end_to_end as base  # noqa: E402

from test_support.claim_check_stand_in import reply_to_completion  # noqa: E402

# The pytest fixtures this run uses, from the measured version of the end-to-end test; pytest finds them by name.
e2e, hw, modules = base.e2e, base.hw, base.modules
__all__ = ["e2e", "hw", "modules", "test_loop_run"]

OUT = os.environ["BENCH_OUT"]
DOCUMENTS = int(os.environ.get("BENCH_DOCUMENTS", "10"))
CHECK = os.environ.get("BENCH_CHECK", "on") == "on"
OPERATIONS = ("read_item", "query_items", "create_item", "replace_item", "upsert_item", "execute_item_batch")


def _size(value):
    try:
        return len(json.dumps(value, default=str))
    except (TypeError, ValueError):
        return 0


def _record(operation, args, kwargs):
    """Which stored record a point read touched; other operations are named by themselves."""
    if operation != "read_item":
        return operation
    item = kwargs.get("item", args[0] if args else "")
    item = item if isinstance(item, str) else ""
    if item.startswith("workflow-runtime:"):
        return "read control row"
    if item.startswith("analysis-work:"):
        return "read analysis control"
    if item.endswith(":manifest"):
        return "read result manifest"
    if ":chunk:" in item:
        return "read result chunk"
    return "read journal row"


def _count_calls(container, calls, measuring):
    for operation in OPERATIONS:
        real = getattr(container, operation, None)
        if real is None:
            continue

        def counted(*args, _real=real, _operation=operation, **kwargs):
            result = _real(*args, **kwargs)
            began = time.perf_counter()
            entry = calls.setdefault(_record(_operation, args, kwargs), [0, 0])
            entry[0] += 1
            entry[1] += _size(result) if isinstance(result, (dict, list)) else 0
            measuring[0] += time.perf_counter() - began
            return result

        setattr(container, operation, counted)


def _count_lineage(monkeypatch, lineage):
    results = importlib.import_module("functions_workflow_node_results")
    for name, key in (("_walk", "walks"), ("_children", "proofs")):
        real = getattr(results.WorkflowLineageAuthorization, name)

        def counted(*args, _real=real, _key=key, **kwargs):
            lineage[_key] = lineage.get(_key, 0) + 1
            return _real(*args, **kwargs)

        monkeypatch.setattr(results.WorkflowLineageAuthorization, name, counted)


def test_loop_run(e2e, monkeypatch):
    """One accepted hand-off: For each document Analyze, Collect, then one report over the records."""
    hw = e2e.hw
    if not CHECK:
        hw.settings["enable_workflow_completeness_check"] = False
    real_create = e2e.model.create

    def create(model=None, messages=None, **kwargs):
        # Answer the workflow answer check the same way in every version measured.
        checked = reply_to_completion({"messages": messages or [], **kwargs})
        return base._completion(checked) if checked is not None else real_create(model=model, messages=messages, **kwargs)

    e2e.model.chat.completions.create = create
    e2e.use_documents(DOCUMENTS)
    base.seed_handoff_run(hw, loop=base.query_loop(hw))
    base.login(hw)
    base.expect(base.accept(hw), 201)
    run_id = base.stored_runs(hw)[0]["id"]
    calls, lineage, measuring = {}, {}, [0.0]
    _count_calls(e2e.journal, calls, measuring)
    _count_lineage(monkeypatch, lineage)
    started = time.perf_counter()
    _, state = base.drive(e2e, run_id)
    # Measuring the bytes of every call is the benchmark's own work, so it is left out.
    seconds = time.perf_counter() - started - measuring[0]
    if state != "completed" or len(e2e.dispatches) != DOCUMENTS:
        raise AssertionError(f"The run ended {state!r} after {len(e2e.dispatches)} of {DOCUMENTS} documents.")
    with open(OUT, "w", encoding="utf-8") as handle:
        json.dump({
            "documents": DOCUMENTS, "check": CHECK, "seconds": seconds, "calls": calls, "lineage": lineage,
        }, handle)
