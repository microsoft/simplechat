# prune_known_failures.py
"""Remove known-failures entries for tests that now pass.

Version: 0.261.499
Implemented in: 0.261.496
Subtest failures counted in: 0.261.497
Parameters with spaces read in: 0.261.498
Backslashes in parameters kept in: 0.261.499

Usage (from the repository root):

    python scripts/prune_known_failures.py test_group_agent_apis.py test_group_action_apis.py
    python scripts/prune_known_failures.py --all-listed      # every Python file on the list
    python scripts/prune_known_failures.py --dry-run test_group_agent_apis.py

Each named Python test file runs in its own pytest process with the list switched
off (``SIMPLECHAT_IGNORE_KNOWN_FAILURES=1``). Then, in
``functional_tests/known_failures.txt``:

- an entry ``file::test`` is removed when that test no longer fails or errors;
- a whole-file entry is removed when every test in the file passes.

Entries for a file that cannot be collected, that runs past ``--file-timeout``, or
that reports a failure line this script cannot read, are kept. Run this after a fix, then commit the shorter list with it: a listed test
that passes fails the suite (see docs/contributing/testing.md).
"""

import argparse
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
FUNCTIONAL = REPO_ROOT / "functional_tests"
LIST_PATH = FUNCTIONAL / "known_failures.txt"
FILE_TIMEOUT_SECONDS = 900
# "FAILED functional_tests/test_x.py::test_y[param] - message" or "ERROR ...". A test that
# fails only in subtests is reported as "SUBFAILED(<subtest parameters>) <test id> - message"
# and counts as failing; the parameters may contain spaces and parentheses. The test id's
# own parameters ("[normal Python]", "[0-- At most 10 minutes ...]") may contain spaces too.
RESULT_LINE = re.compile(
    r"^(?:FAILED|ERROR|SUBFAILED\(.*?\)) (?:functional_tests[/\\])?([^\s\[]+(?:\[.*?\])?)(?: - .*)?$"
)
# Any line pytest reports a failure on. One that RESULT_LINE cannot read must not count as a pass.
FAILURE_LINE = re.compile(r"^(?:(?:FAILED|ERROR) |SUBFAILED\()")


def _normalize_test_id(test_id):
    """Use forward slashes in the file path only; parameters keep their backslashes (``\\n``)."""
    path, separator, rest = test_id.partition("::")
    return path.replace("\\", "/") + separator + rest


def failing_tests(file_name, file_timeout=FILE_TIMEOUT_SECONDS):
    """Return the set of failing test ids in ``file_name``, or ``None`` if unknown.

    ``None`` means the file could not be collected or did not finish, so nothing
    about its entries can be concluded.
    """
    env = dict(os.environ, SIMPLECHAT_IGNORE_KNOWN_FAILURES="1", PYTHONDONTWRITEBYTECODE="1")
    command = [sys.executable, "-m", "pytest", str(FUNCTIONAL / file_name), "-q", "-rfE",
               "--tb=no", "-p", "no:cacheprovider", "-W", "ignore"]
    try:
        result = subprocess.run(command, cwd=REPO_ROOT, env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=file_timeout)
    except subprocess.TimeoutExpired:
        return None
    # 0: all passed, 1: some tests failed. Anything else (interrupted, internal
    # error, usage error, nothing collected) says nothing about individual tests.
    if result.returncode not in (0, 1):
        return None
    failing = set()
    for line in result.stdout.splitlines():
        match = RESULT_LINE.match(line.strip())
        if not match:
            if FAILURE_LINE.match(line.strip()):
                return None  # a failure this script cannot name
            continue
        test_id = _normalize_test_id(match.group(1))
        if "::" not in test_id:
            return None  # a collection error for the whole file
        failing.add(test_id)
    return failing


def prune(text, results):
    """Return ``(new_text, removed)`` with passing entries dropped from the list text.

    ``results`` maps a file name to its failing test ids, or ``None`` to keep its
    entries.
    """
    kept, removed = [], []
    for line in text.splitlines(keepends=True):
        entry = line.split("#", 1)[0].strip()
        if entry and not line.lstrip().startswith("#"):
            file_name, _, test = entry.partition("::")
            failing = results.get(file_name, None) if file_name in results else None
            if failing is not None and ((test and entry not in failing) or (not test and not failing)):
                removed.append(entry)
                continue
        kept.append(line)
    return "".join(kept), removed


def listed_python_files(text):
    names = set()
    for line in text.splitlines():
        entry = line.split("#", 1)[0].strip()
        if entry:
            names.add(entry.partition("::")[0])
    return sorted(name for name in names if name.endswith(".py"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="*", help="test file names in functional_tests/")
    parser.add_argument("--all-listed", action="store_true", help="every Python file on the list")
    parser.add_argument("--dry-run", action="store_true", help="report, but leave the list unchanged")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    parser.add_argument("--file-timeout", type=int, default=FILE_TIMEOUT_SECONDS)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")

    with LIST_PATH.open(encoding="utf-8", newline="") as handle:
        text = handle.read()
    files = sorted({Path(name).name for name in args.files})
    if args.all_listed:
        files = sorted(set(files) | set(listed_python_files(text)))
    files = [name for name in files if name.endswith(".py")]
    if not files:
        parser.error("name at least one Python test file, or pass --all-listed")

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = dict(zip(files, pool.map(lambda name: failing_tests(name, args.file_timeout), files)))
    for name in files:
        failing = results[name]
        status = "unknown (kept)" if failing is None else f"{len(failing)} failing"
        print(f"{name}: {status}")

    new_text, removed = prune(text, results)
    for entry in removed:
        print(f"  now passes: {entry}")
    print(f"{len(removed)} entries {'would be ' if args.dry_run else ''}removed.")
    if removed and not args.dry_run:
        with LIST_PATH.open("w", encoding="utf-8", newline="") as handle:
            handle.write(new_text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
