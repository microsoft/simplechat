#!/usr/bin/env python3
# test_deployer_hook_step_labels.py
"""
Functional test for azd hook step label numbering.
Version: 1.0.86
Implemented in: 1.0.86 (deployer version 1.0.44)

This test ensures every hook script in deployers/azure.yaml labels its
progress steps with one shared total and numbers them 1..N in order, so the
predeploy hook no longer prints [1/4], [2/4], [3/5], [4/5], [5/5].
"""

import re
import sys
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
AZURE_YAML = REPO_ROOT / "deployers" / "azure.yaml"
STEP_LABEL = re.compile(r"\[(\d+)/(\d+)\]")


def collect_hook_scripts():
    """Return (hook name, shell, script text) for every inline hook script."""
    config = yaml.safe_load(AZURE_YAML.read_text(encoding="utf-8"))
    scripts = []
    for hook_name, hook in (config.get("hooks") or {}).items():
        for shell_name in ("posix", "windows"):
            run = (hook.get(shell_name) or {}).get("run")
            if isinstance(run, str):
                scripts.append((hook_name, shell_name, run))
    return scripts


def test_hook_step_labels_share_one_total():
    """Each hook script's step labels use one total and run 1..N."""
    print("Testing azure.yaml hook step labels...")
    scripts = collect_hook_scripts()
    assert scripts, "Expected azure.yaml to define inline hook scripts."

    labeled = 0
    for hook_name, shell_name, run in scripts:
        labels = [(int(n), int(total)) for n, total in STEP_LABEL.findall(run)]
        if not labels:
            continue
        labeled += 1
        where = f"{hook_name}/{shell_name}"
        totals = {total for _, total in labels}
        assert len(totals) == 1, f"{where}: step labels mix totals {sorted(totals)}: {labels}"
        total = totals.pop()
        steps = [n for n, _ in labels]
        assert steps == list(range(1, total + 1)), (
            f"{where}: expected steps 1..{total} in order, found {steps}"
        )
        print(f"  {where}: [1/{total}]..[{total}/{total}] OK")

    assert labeled, "Expected at least one hook script with step labels."

    predeploy = {shell: run for hook, shell, run in scripts if hook == "predeploy"}
    for shell_name in ("posix", "windows"):
        assert "[1/5] Stopping web service" in predeploy[shell_name], (
            f"predeploy/{shell_name}: expected five labeled steps starting at [1/5]."
        )
    print("Test passed!")


if __name__ == "__main__":
    try:
        test_hook_step_labels_share_one_total()
    except Exception as ex:
        print(f"Test failed: {ex}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
    sys.exit(0)
