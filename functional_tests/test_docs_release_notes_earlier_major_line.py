#!/usr/bin/env python3
# test_docs_release_notes_earlier_major_line.py
"""
Functional test for the earlier-releases rule of the release notes pages.
Version: 1.0.22
Implemented in: 1.0.22

scripts/build_release_notes_pages.py folds old 0.x releases into
earlier-releases.md. The rule read only the minor number, so once the 1.0 line
had more releases than the index shows inline, v1.0.0 (minor 0) was written to
a page titled "Earlier releases".

This test ensures that only 0.x releases at or below the cutoff count as
earlier, and that 1.0 releases past the inline ones go to a 1.0 series page.
"""

import importlib.util
import os
import sys
from pathlib import Path

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "build_release_notes_pages.py"


def load_builder():
    spec = importlib.util.spec_from_file_location("build_release_notes_pages", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def make_release(builder, version, index=0):
    content = f"### **(v{version})**\n\n#### Bug Fixes\n\n*   **Entry {version}**\n"
    return builder.ReleaseSection(version=version, content=content, source_index=index)


def test_earlier_release_rule_reads_major_version():
    """1.0 releases are never earlier; 0.x releases at or below the cutoff are."""
    builder = load_builder()
    cutoff = builder.EARLIER_MINOR_CUTOFF

    assert not builder.is_earlier_release(make_release(builder, "1.0.0"))
    assert not builder.is_earlier_release(make_release(builder, f"1.{cutoff}.0"))
    assert builder.is_earlier_release(make_release(builder, f"0.{cutoff}.3"))
    assert builder.is_earlier_release(make_release(builder, "0.100.1"))
    assert not builder.is_earlier_release(make_release(builder, f"0.{cutoff + 1}.0"))


def test_archived_1_0_releases_get_a_series_page():
    """An archived v1.0.0 lands on a 1.0 series page, never on earlier-releases.md."""
    builder = load_builder()
    archived = [
        make_release(builder, "1.0.0", 0),
        make_release(builder, "0.215.9", 1),
    ]
    pages = builder.build_archive_pages(archived)
    by_name = {page.filename: page for page in pages}

    assert "v1.0.md" in by_name, sorted(by_name)
    assert [r.version for r in by_name["v1.0.md"].releases] == ["1.0.0"]
    earlier = [page for page in pages if page.filename.startswith("earlier-releases")]
    assert earlier, sorted(by_name)
    for page in earlier:
        assert "1.0.0" not in [r.version for r in page.releases]


if __name__ == "__main__":
    ok = True
    for check in (test_earlier_release_rule_reads_major_version, test_archived_1_0_releases_get_a_series_page):
        try:
            check()
            print(f"{check.__name__}: passed")
        except Exception as error:
            import traceback
            traceback.print_exc()
            print(f"{check.__name__}: failed: {error}")
            ok = False
    sys.exit(0 if ok else 1)
