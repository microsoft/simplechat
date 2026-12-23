# benchmark_workflow_record_authorization.py
"""Benchmark a workflow run that loops over documents, before and after a change.

Written for 1.0.282 (a saved record input proves its lineage once; until then every record read
proved the whole lineage again). Runs the shipped runtime, runner, result store and readers from
two versions of the repository: a base git ref, by default HEAD (the code before the change under
test), checked out into a temporary worktree, and the working tree. Each run goes through the
functional tests' end-to-end hand-off harness (``benchmark_workflow_record_authorization_driver.py``):
one accepted run whose For each analyzes every document, whose Collect gathers the records and
whose last task reports over them. Storage is in memory and the model's replies are scripted, so
model time and network time are in no measured figure.

Configurations:
    --check on,off   the workflow answer check (on by default in the product). With it on, each
                     task's answer is checked, which reads the task's saved inputs again.
    Blob storage     is not run. With it, each "read result chunk" below is one Blob download in
                     place of a Cosmos point read; every other count is the same.

Figures:
    seconds          measured processor time of the run, in-memory storage (no network).
    with network     seconds plus --round-trip milliseconds (default 6, the median Cosmos call seen
                     on a lightly loaded instance) for every container call: an estimate.
    RU               estimated from the bytes each call returns: a point read 1 RU per KB (at least
                     1), a query 2.5 RU plus 1 RU per KB, a write 5 RU plus 1 RU per KB, a batch as
                     a write. Measure your own account before relying on them.

The base version is not run above --base-limit documents (default 100): its cost grows with the
square of the documents, so 200 takes many minutes. Pass --base-limit 200 to run it.

Usage:
    python scripts/benchmark_workflow_record_authorization.py --out loop_results.json
    python scripts/benchmark_workflow_record_authorization.py --quick
    python scripts/benchmark_workflow_record_authorization.py --report loop_results.json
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
DRIVER = Path(__file__).resolve().parent / "benchmark_workflow_record_authorization_driver.py"
WORKING_TREE = "working-tree"
USERS = (1, 10, 100, 1000)


def _run(tree, documents, check, out):
    tests = Path(tree) / "functional_tests"
    environment = {
        **os.environ, "BENCH_TESTS": str(tests), "BENCH_OUT": str(out), "BENCH_DOCUMENTS": str(documents),
        "BENCH_CHECK": check, "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": os.pathsep.join([str(tests), os.environ.get("PYTHONPATH", "")]),
    }
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "conftest",
         "--rootdir", str(tests), f"{DRIVER}::test_loop_run"],
        cwd=tests, env=environment, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if completed.returncode != 0 or not Path(out).exists():
        raise RuntimeError(f"The run failed in {tree}:\n{completed.stdout[-4000:]}\n{completed.stderr[-2000:]}")
    return json.loads(Path(out).read_text(encoding="utf-8"))


def _ru(record, count, size):
    kilobytes = size / 1024
    if record.startswith("read "):
        return max(count, kilobytes)
    if record == "query_items":
        return 2.5 * count + kilobytes
    return 5.0 * count + kilobytes


def _summary(result, round_trip_ms):
    calls = {record: count for record, (count, _) in result["calls"].items()}
    total = sum(calls.values())
    return {
        "seconds": result["seconds"], "calls": total, "by_record": calls,
        "with_network_seconds": result["seconds"] + total * round_trip_ms / 1000,
        "ru": sum(_ru(record, count, size) for record, (count, size) in result["calls"].items()),
        "megabytes": sum(size for _, size in result["calls"].values()) / 1_000_000,
        "walks": result["lineage"].get("walks", 0), "proofs": result["lineage"].get("proofs", 0),
    }


def measure(base_ref, documents, checks, base_limit, round_trip_ms):
    measured = {}
    with tempfile.TemporaryDirectory(prefix="loop-benchmark-") as scratch:
        base = Path(scratch) / "base"
        subprocess.run(["git", "-C", str(ROOT), "worktree", "add", "--detach", str(base), base_ref],
                       check=True, capture_output=True)
        try:
            for version, tree in ((base_ref, base), (WORKING_TREE, ROOT)):
                for check in checks:
                    for count in documents:
                        if version == base_ref and count > base_limit:
                            continue
                        print(f"{version}: {count} documents, check {check}", flush=True)
                        out = Path(scratch) / f"{version.replace('/', '_')}-{count}-{check}.json"
                        result = _run(tree, count, check, out)
                        measured.setdefault(f"{count} documents, check {check}", {})[version] = _summary(result, round_trip_ms)
        finally:
            subprocess.run(["git", "-C", str(ROOT), "worktree", "remove", "--force", str(base)], capture_output=True)
            shutil.rmtree(base, ignore_errors=True)
    return measured


def _cell(summary, field, form="{:,.0f}"):
    return "not run" if summary is None else form.format(summary[field])


def report(results):
    base_ref = results["base_ref"]
    lines = []
    for key, versions in results["measured"].items():
        before, after = versions.get(base_ref), versions[WORKING_TREE]
        lines.append(f"\n## {key}")
        lines.append(f"| Measure | {base_ref} (before) | working tree (after) |")
        lines.append("|---|---|---|")
        lines.append(f"| seconds, in-memory storage | {_cell(before, 'seconds', '{:.1f}')} | {_cell(after, 'seconds', '{:.1f}')} |")
        lines.append(
            f"| seconds with {results['round_trip_ms']:g} ms a container call (estimate) "
            f"| {_cell(before, 'with_network_seconds')} | {_cell(after, 'with_network_seconds')} |"
        )
        lines.append(f"| lineage walks | {_cell(before, 'walks')} | {_cell(after, 'walks')} |")
        lines.append(f"| lineage proofs expanded | {_cell(before, 'proofs')} | {_cell(after, 'proofs')} |")
        lines.append(f"| container calls | {_cell(before, 'calls')} | {_cell(after, 'calls')} |")
        for record in sorted(set((before or {}).get("by_record", {})) | set(after["by_record"])):
            left = "not run" if before is None else f"{before['by_record'].get(record, 0):,}"
            lines.append(f"| calls, {record} | {left} | {after['by_record'].get(record, 0):,} |")
        lines.append(f"| MB returned | {_cell(before, 'megabytes', '{:.1f}')} | {_cell(after, 'megabytes', '{:.1f}')} |")
        lines.append(f"| estimated RU | {_cell(before, 'ru')} | {_cell(after, 'ru')} |")
        lines.append(
            "\n| Users, one such run each in the same hour | Container calls a second (before / after) "
            "| Estimated RU/s (before / after) | Calls a day at one run a user a day (before / after) |"
        )
        lines.append("|---|---|---|---|")
        for users in USERS:
            def pair(field, scale, form="{:,.1f}"):
                left = "not run" if before is None else form.format(before[field] * scale)
                return f"{left} / {form.format(after[field] * scale)}"
            lines.append(
                f"| {users:,} | {pair('calls', users / 3600)} | {pair('ru', users / 3600)} "
                f"| {pair('calls', users, '{:,.0f}')} |"
            )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-ref", default="HEAD")
    parser.add_argument("--documents", default="10,20,40,100,200")
    parser.add_argument("--check", default="on,off")
    parser.add_argument("--base-limit", type=int, default=100)
    parser.add_argument("--round-trip", type=float, default=6.0)
    parser.add_argument("--quick", action="store_true", help="Only 10 and 20 documents with the check on.")
    parser.add_argument("--out")
    parser.add_argument("--report")
    arguments = parser.parse_args()
    if arguments.report:
        print(report(json.loads(Path(arguments.report).read_text(encoding="utf-8"))))
        return
    documents = [10, 20] if arguments.quick else [int(value) for value in arguments.documents.split(",")]
    checks = ["on"] if arguments.quick else arguments.check.split(",")
    results = {
        "base_ref": arguments.base_ref, "round_trip_ms": arguments.round_trip,
        "measured": measure(arguments.base_ref, documents, checks, arguments.base_limit, arguments.round_trip),
    }
    if arguments.out:
        Path(arguments.out).write_text(json.dumps(results, indent=1), encoding="utf-8")
    print(report(results))


if __name__ == "__main__":
    main()
