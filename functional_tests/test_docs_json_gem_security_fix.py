#!/usr/bin/env python3
# test_docs_json_gem_security_fix.py
"""
Functional test for docs json gem security fix.
Version: 0.261.516
Implemented in: 0.239.136

This test ensures the docs site bundle pins the Ruby json gem to a patched
version and that the lockfile resolves to a non-vulnerable release.
"""

import re
import sys
from pathlib import Path
from test_support.versioning import assert_app_version_at_least  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
GEMFILE_PATH = ROOT / "docs" / "Gemfile"
LOCKFILE_PATH = ROOT / "docs" / "Gemfile.lock"
CONFIG_PATH = ROOT / "application" / "single_app" / "config.py"
FIX_DOC_PATH = ROOT / "docs" / "explanation" / "fixes" / "v0.241.001" / "DOCS_JSON_GEM_SECURITY_FIX.md"


def assert_contains(file_path: Path, expected: str) -> None:
    content = file_path.read_text(encoding="utf-8")
    if expected not in content:
        raise AssertionError(f"Expected to find {expected!r} in {file_path}")


def assert_version_at_least(file_path: Path, pattern: str, minimum: tuple) -> None:
    """Find a json gem version with ``pattern`` and check it is at least ``minimum``."""
    content = file_path.read_text(encoding="utf-8")
    match = re.search(pattern, content)
    if not match:
        raise AssertionError(f"Expected a json gem version matching {pattern!r} in {file_path}")
    version = tuple(int(part) for part in match.group(1).split("."))
    if version < minimum:
        raise AssertionError(f"json gem {match.group(1)} in {file_path} is older than {minimum}")


def test_docs_json_gem_security_fix() -> bool:
    print("Testing docs json gem security fix...")

    # The docs bundle has since pinned a later patched release exactly (gem "json", "= 2.19.9").
    patched = (2, 19, 2)
    assert_version_at_least(GEMFILE_PATH, r'gem "json", "(?:>=|=|~>) ?(\d+\.\d+\.\d+)"', patched)
    assert_version_at_least(LOCKFILE_PATH, r'\n    json \((\d+\.\d+\.\d+)\)', patched)
    assert_version_at_least(LOCKFILE_PATH, r'\n  json \((?:>=|=|~>) ?(\d+\.\d+\.\d+)\)', patched)
    assert_app_version_at_least("0.239.136")
    assert_contains(FIX_DOC_PATH, 'Fixed/Implemented in version: **0.239.136**')

    print("Docs json gem security fix checks passed!")
    return True


if __name__ == "__main__":
    try:
        success = test_docs_json_gem_security_fix()
    except Exception as exc:
        print(f"Test failed: {exc}")
        import traceback
        traceback.print_exc()
        success = False

    sys.exit(0 if success else 1)