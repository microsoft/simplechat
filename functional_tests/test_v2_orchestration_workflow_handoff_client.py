#!/usr/bin/env python3
# test_v2_orchestration_workflow_handoff_client.py
"""
Functional test for V2's workflow hand-off client.
Version: 0.261.525
Implemented in: 0.261.525

This test ensures that V2's hand-off client still agrees with the server: it runs
functional_tests/test_support/workflow_handoff_client_probe.mjs, whose server probe imports the
application's modules. Those imports need the app's Python packages, which only the Python job
installs, so the probe runs here rather than in the JavaScript job.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
V2_DIR = REPO_ROOT / "application" / "v2_ui"
PROBE = REPO_ROOT / "functional_tests" / "test_support" / "workflow_handoff_client_probe.mjs"


def test_the_handoff_client_agrees_with_the_server():
    """Run the hand-off client probe with this interpreter as its Python."""
    assert PROBE.exists(), f"The probe is missing: {PROBE}"
    if not (V2_DIR / "node_modules" / "zustand").exists():
        print("  application/v2_ui/node_modules is not installed; skipping the probe.")
        print("  Install it with: npm ci --prefix application/v2_ui")
        return
    node = shutil.which("node")
    if not node:
        print(f"  Node is not installed; skipping. Run it with: node {PROBE.relative_to(REPO_ROOT)}")
        return
    completed = subprocess.run(
        [node, str(PROBE)], capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(REPO_ROOT), env={**os.environ, "PYTHON": sys.executable}, check=False,
    )
    output = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode != 0:
        # Node's reporter draws ticks and crosses a Windows console's code page cannot print.
        print(output.encode("ascii", "replace").decode("ascii"))
        raise AssertionError(f"{PROBE.name} failed; see the output above.")
    passed = re.search(r"(?m)^.{0,3}pass (\d+)\s*$", output)
    failed = re.search(r"(?m)^.{0,3}fail (\d+)\s*$", output)
    assert passed and failed, f"{PROBE.name} printed no test summary:\n{output}"
    assert int(passed.group(1)) >= 1 and int(failed.group(1)) == 0, output
    print(f"  {PROBE.name}: {passed.group(1)} tests passed.")


if __name__ == "__main__":
    try:
        test_the_handoff_client_agrees_with_the_server()
        print("Test passed!")
        success = True
    except Exception as error:
        print(f"Test failed: {error}")
        import traceback
        traceback.print_exc()
        success = False
    sys.exit(0 if success else 1)
