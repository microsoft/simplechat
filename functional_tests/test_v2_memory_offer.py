#!/usr/bin/env python3
# test_v2_memory_offer.py
"""
Functional test for the memory offer under an answer in V2.
Version: 1.0.421
Implemented in: 1.0.421

This test ensures that a memory change under an answer is shown as an offer with Save or Forget,
also for a record that carries the flag used before 1.0.421, and that a saved one offers Undo. The
real component is bundled with the V2 toolchain and rendered; no browser or service is needed.
"""

import subprocess
from pathlib import Path

from test_support.node_tools import esbuild_command
from test_support.versioning import assert_app_version_at_least


ROOT = Path(__file__).resolve().parents[1]
V2_DIR = ROOT / "application" / "v2_ui"
LOGIC_TEST = Path(__file__).with_name("test_v2_memory_offer_logic.tsx")


def test_version():
    assert_app_version_at_least("1.0.421")


def test_a_memory_change_is_shown_as_an_offer():
    esbuild = V2_DIR / "node_modules" / "esbuild" / "bin" / "esbuild"
    assert esbuild.is_file(), "The V2 toolchain is missing; run npm ci in application/v2_ui."
    bundle = V2_DIR / "node_modules" / ".cache-memory-offer-check.mjs"
    try:
        subprocess.run(
            [
                *esbuild_command(esbuild), str(LOGIC_TEST), "--bundle", "--platform=node",
                "--format=esm", "--packages=external", "--jsx=automatic", "--define:import.meta.env={}",
                f"--outfile={bundle}", "--log-level=error",
            ],
            cwd=V2_DIR, check=True,
        )
        result = subprocess.run(
            ["node", str(bundle)], cwd=V2_DIR, capture_output=True, text=True, encoding="utf-8", check=False,
        )
    finally:
        bundle.unlink(missing_ok=True)
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "  ok  memory offer" in result.stdout


if __name__ == "__main__":
    test_version()
    test_a_memory_change_is_shown_as_an_offer()
    print("Memory offer checks passed.")
