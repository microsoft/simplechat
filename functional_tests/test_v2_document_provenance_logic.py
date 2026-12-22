# test_v2_document_provenance_logic.py
#!/usr/bin/env python3
"""
Functional test for the V2 document Provenance section.
Version: 1.0.349
Implemented in: 1.0.349

This test ensures that the V2 readers show only conversations the server returned and that can
be opened, by running test_v2_document_provenance_logic.ts, and that the details pane never shows
a count of conversations or a conversation title stored on the document.
"""

from pathlib import Path
import subprocess
import sys

import pytest

FUNCTIONAL_TESTS = Path(__file__).resolve().parent
if str(FUNCTIONAL_TESTS) not in sys.path:
    sys.path.insert(0, str(FUNCTIONAL_TESTS))

from test_support.node_tools import esbuild_command


V2_DIR = FUNCTIONAL_TESTS.parent / "application" / "v2_ui"
LOGIC_CHECK = FUNCTIONAL_TESTS / "test_v2_document_provenance_logic.ts"
DETAILS_PANE = V2_DIR / "src" / "components" / "documents" / "DocumentDetailsPane.tsx"
ESBUILD = V2_DIR / "node_modules" / "esbuild" / "bin" / "esbuild"


def test_provenance_logic_checks_pass(tmp_path):
    if not ESBUILD.exists():
        pytest.skip("application/v2_ui/node_modules is absent; run npm ci to include the TypeScript checks.")
    bundle = tmp_path / "provenance-check.mjs"
    subprocess.run(
        [*esbuild_command(ESBUILD), str(LOGIC_CHECK), "--bundle", "--platform=node", "--format=esm",
         "--define:import.meta.env={}", f"--outfile={bundle}", "--log-level=error"],
        cwd=V2_DIR, check=True, timeout=60,
    )
    result = subprocess.run(
        ["node", str(bundle)], cwd=V2_DIR, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("  ok  ") == 7, result.stdout


def test_the_pane_shows_no_count_and_no_stored_conversation_title():
    source = DETAILS_PANE.read_text(encoding="utf-8")
    assert '<Section title="Provenance">' in source
    assert "conversation_title_at_upload" not in source
    usage = source[source.index("function DocumentUsage("):]
    usage = usage[:usage.index("\n}\n") if "\n}\n" in usage else None]
    assert "Not used in any conversation you can open." in usage
    assert usage.count("entries.length") == 1 and "entries.length === 0" in usage


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
