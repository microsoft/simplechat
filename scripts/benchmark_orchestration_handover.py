# benchmark_orchestration_handover.py
"""Benchmark an Orchestrate hand-over and the planner's context build, before and after a change.

Written for 1.0.163 (reads of the conversation and the run) and extended in 1.0.165 (reads of
a retained result's records). Runs the shipped route, recovery, executor and stores from two
versions of the repository: a base git ref, by default HEAD (the code before the change under
test), checked out into a temporary worktree, and the working tree. Each scenario runs through
the functional tests' real HTTP harness (``benchmark_orchestration_handover_driver.py``):
storage is in memory, and every Cosmos and Blob call waits a network round trip before it
returns. The model's replies are scripted, so model time is not part of any figure.

From 1.0.165 the report also counts result item calls by the record they touch (the analysis
guard, the commit row, the manifest record, a receipt), reads of an item that is missing (a
guard or receipt not yet written; counted from 1.0.165 in both versions), and Blob calls apart
from the Cosmos totals. The users table adds result item calls a second.

Scenarios (one per number of gather steps, ``--gathers``, default 0, 2 and 3; run 21's OIG-11
and TRE-14 had 3 gather steps, FAA-02 had 2):
    hand_over_0      an answer step alone. Its check finds a requirement unmet, so the first
                     attempt holds its answer, and the server follows it with the next attempt,
                     which delivers the held answer from its saved check: run 21's hand-over.
    hand_over_N      N gather steps and the answer step that reads them. The first attempt
                     completes the gathers and its answer step's model call fails; the server
                     follows it with the next attempt, which reuses every gather and answers
                     again: the hand-over of any attempt that follows a failed one with retained
                     steps, as after the planner decides to gather again (1.0.145). Gather steps
                     are compose steps standing in for the cases' searches and analyses, each
                     returning --result-bytes of text.
    context_build_N  the planner's decision about a gap the answer states (``_decide_gap``),
                     up to its first model call, after the hand_over_N turn.

Round trips (``--round-trips``, milliseconds, default 6): 6 is the median Cosmos call in run 21
on an instance with little else running; 18 was the median on the instance that ran OIG-11's
context build, which was making about 131 Cosmos calls a second. Call counts do not depend on it.

Cosmos request units (RU) are estimates from the bytes each call returns: a point read is 1 RU
per KB (at least 1), a query 2.5 RU plus 1 RU per KB, a write 5 RU plus 1 RU per KB. Measure
your own account before relying on them.

Usage:
    python scripts/benchmark_orchestration_handover.py --out handover_results.json
    python scripts/benchmark_orchestration_handover.py --quick
    python scripts/benchmark_orchestration_handover.py --report handover_results.json
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DRIVER = Path(__file__).resolve().parent / "benchmark_orchestration_handover_driver.py"
WORKING_TREE = "working-tree"
USERS = (1, 10, 100, 1000)
PHASES = ("prepare", "admission", "attempt")


def _run(tree, test, gathers, round_trip_ms, result_bytes, out):
    tests = Path(tree) / "functional_tests"
    environment = {
        **os.environ, "BENCH_TESTS": str(tests), "BENCH_OUT": str(out), "BENCH_GATHERS": str(gathers),
        "BENCH_ROUND_TRIP_MS": str(round_trip_ms), "BENCH_RESULT_BYTES": str(result_bytes),
        "PYTHONPATH": os.pathsep.join([str(tests), os.environ.get("PYTHONPATH", "")]),
    }
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "conftest",
         "--rootdir", str(tests), f"{DRIVER}::{test}"],
        cwd=tests, env=environment, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if completed.returncode != 0 or not Path(out).exists():
        raise RuntimeError(f"{test} failed in {tree}:\n{completed.stdout[-4000:]}\n{completed.stderr[-2000:]}")
    return json.loads(Path(out).read_text(encoding="utf-8"))


def _ru(call):
    kilobytes = call["bytes"] / 1024
    if call["call"].endswith("read_item"):
        return max(1.0, kilobytes)
    if call["call"].endswith("query_items"):
        return 2.5 + kilobytes
    return 5.0 + kilobytes


def _summary(result):
    # Blob calls are counted apart (from 1.0.165); every other figure is Cosmos calls.
    blob_calls = [call for call in result["calls"] if call["call"].startswith("blobs.")]
    calls = [call for call in result["calls"] if not call["call"].startswith("blobs.")]
    by_phase = {}
    for call in calls:
        by_phase[call["phase"] or "other"] = by_phase.get(call["phase"] or "other", 0) + 1
    by_collection = {}
    for call in calls:
        name = call["call"].split(".")[0]
        by_collection[name] = by_collection.get(name, 0) + 1
    # Result item calls by the record they touch (from 1.0.165): the analysis guard, the
    # commit row, the manifest, a receipt; writes and queries by their operation.
    by_result_record = {}
    for call in calls:
        if call["call"].startswith("results."):
            record = call.get("record") or call["call"].split(".", 1)[1]
            by_result_record[record] = by_result_record.get(record, 0) + 1
    return {
        "calls": len(calls), "by_phase": by_phase, "by_collection": by_collection,
        "by_result_record": by_result_record,
        "missing": sum(1 for call in calls if call.get("missing")),
        "blob_calls": len(blob_calls),
        "megabytes": sum(call["bytes"] for call in calls) / 1_000_000,
        "ru": sum(_ru(call) for call in calls), "seconds": result["seconds"],
        "reused": result.get("reused"), "reached_planner": result.get("reached_planner"),
        "build_phases_ms": result.get("build_phases_ms"),
    }


def measure(base_ref, gathers, round_trips, result_bytes):
    measured = {}
    with tempfile.TemporaryDirectory(prefix="handover-benchmark-") as scratch:
        base = Path(scratch) / "base"
        subprocess.run(["git", "-C", str(ROOT), "worktree", "add", "--detach", str(base), base_ref],
                       check=True, capture_output=True)
        try:
            for version, tree in ((base_ref, base), (WORKING_TREE, ROOT)):
                for count in gathers:
                    for round_trip in round_trips:
                        for test, name in (("test_handover", "hand_over"), ("test_context_build", "context_build")):
                            if name == "context_build" and count != gathers[-1]:
                                # The decision's context does not depend on how many steps
                                # the plan gathers with; it is measured once a round trip.
                                continue
                            # A ref such as origin/Development names no folder of the scratch directory.
                            label = version.replace("/", "_")
                            out = Path(scratch) / f"{label}-{name}-{count}-{round_trip}.json"
                            print(f"{version}: {name}_{count} at {round_trip} ms", flush=True)
                            result = _run(tree, test, count, round_trip, result_bytes, out)
                            measured.setdefault(f"{name}_{count}@{round_trip}", {})[version] = _summary(result)
        finally:
            subprocess.run(["git", "-C", str(ROOT), "worktree", "remove", "--force", str(base)], capture_output=True)
            shutil.rmtree(base, ignore_errors=True)
    return measured


def report(results):
    base_ref = results["base_ref"]
    lines = []
    for key, versions in results["measured"].items():
        before, after = versions[base_ref], versions[WORKING_TREE]
        lines.append(f"\n## {key}")
        lines.append(f"| Measure | {base_ref} (before) | working tree (after) |")
        lines.append("|---|---|---|")
        lines.append(f"| Cosmos calls | {before['calls']:,} | {after['calls']:,} |")
        for phase in sorted(set(before["by_phase"]) | set(after["by_phase"])):
            lines.append(f"| calls, {phase} | {before['by_phase'].get(phase, 0):,} | {after['by_phase'].get(phase, 0):,} |")
        for name in sorted(set(before["by_collection"]) | set(after["by_collection"])):
            lines.append(f"| calls, {name} | {before['by_collection'].get(name, 0):,} | {after['by_collection'].get(name, 0):,} |")
        records = before.get("by_result_record") or {}, after.get("by_result_record") or {}
        for name in sorted(set(records[0]) | set(records[1])):
            lines.append(f"| result item calls, {name} | {records[0].get(name, 0):,} | {records[1].get(name, 0):,} |")
        if "blob_calls" in before or "blob_calls" in after:
            lines.append(f"| Blob calls (not in the Cosmos totals) | {before.get('blob_calls', 0):,} | {after.get('blob_calls', 0):,} |")
        if before.get("missing") or after.get("missing"):
            lines.append(
                f"| reads of a missing item (counted above) | {before.get('missing', 0):,} | {after.get('missing', 0):,} |"
            )
        for phase, seconds in before["seconds"].items():
            if seconds is not None:
                lines.append(f"| seconds, {phase} | {seconds:.2f} | {after['seconds'].get(phase) or 0:.2f} |")
        lines.append(f"| MB returned | {before['megabytes']:.2f} | {after['megabytes']:.2f} |")
        lines.append(f"| estimated RU | {before['ru']:,.0f} | {after['ru']:,.0f} |")
        if after.get("build_phases_ms"):
            lines.append(f"\nThe build's parts as the decision logs them (working tree): {after['build_phases_ms']}")
        if not key.startswith("context_build"):
            results_before = before["by_collection"].get("results", 0)
            results_after = after["by_collection"].get("results", 0)
            lines.append(
                "\n| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) "
                "| Result item calls a second (before / after) | Estimated RU/s (before / after) |"
            )
            lines.append("|---|---|---|---|")
            for users in USERS:
                lines.append(
                    f"| {users:,} | {before['calls'] * users / 60:,.0f} / {after['calls'] * users / 60:,.0f} "
                    f"| {results_before * users / 60:,.1f} / {results_after * users / 60:,.1f} "
                    f"| {before['ru'] * users / 60:,.0f} / {after['ru'] * users / 60:,.0f} |"
                )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-ref", default="HEAD")
    parser.add_argument("--gathers", default="0,2,3")
    parser.add_argument("--round-trips", default="6")
    parser.add_argument("--result-bytes", type=int, default=30000)
    parser.add_argument("--quick", action="store_true", help="Only 3 gather steps at 6 ms.")
    parser.add_argument("--out")
    parser.add_argument("--report")
    arguments = parser.parse_args()
    if arguments.report:
        print(report(json.loads(Path(arguments.report).read_text(encoding="utf-8"))))
        return
    gathers = [3] if arguments.quick else [int(value) for value in arguments.gathers.split(",")]
    round_trips = [6.0] if arguments.quick else [float(value) for value in arguments.round_trips.split(",")]
    results = {
        "base_ref": arguments.base_ref, "result_bytes": arguments.result_bytes,
        "measured": measure(arguments.base_ref, gathers, round_trips, arguments.result_bytes),
    }
    if arguments.out:
        Path(arguments.out).write_text(json.dumps(results, indent=1), encoding="utf-8")
    print(report(results))


if __name__ == "__main__":
    main()
