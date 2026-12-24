#!/usr/bin/env python3
# test_generated_artifact_workspace_promotion_modal.py
"""
Functional test for generated artifact workspace promotion target selection.
Version: 0.241.096
Implemented in: 0.241.096

This test ensures saving a generated chat file never blocks on the selected workspace scopes. The
confirmation modal this once checked was replaced in 1.0.372 by a control that saves to the
conversation's own workspace, with the person's other workspaces in its menu.
"""

from pathlib import Path
import traceback


ROOT = Path(__file__).resolve().parents[1]
CHAT_MESSAGES_FILE = ROOT / "application" / "single_app" / "static" / "js" / "chat" / "chat-messages.js"
SAVE_CONTROL_FILE = CHAT_MESSAGES_FILE.with_name("chat-workspace-save.js")


def test_saving_never_blocks_on_the_selected_scopes():
    """The control saves without a dialog and offers other workspaces from its menu."""
    chat_messages_content = CHAT_MESSAGES_FILE.read_text(encoding="utf-8")

    assert "Select exactly one workspace scope before adding this artifact." not in chat_messages_content, (
        "Expected workspace promotion to avoid the old dead-end warning toast."
    )
    save_control_content = SAVE_CONTROL_FILE.read_text(encoding="utf-8")
    assert "generated-artifact-workspace-modal" not in chat_messages_content + save_control_content, (
        "Expected the save control to replace the promotion modal."
    )
    assert "otherDestinations(this.answer)" in save_control_content, (
        "Expected the person's other workspaces in the control's menu."
    )
    assert "this.answer.destination" in save_control_content, (
        "Expected the server to name the conversation's own workspace."
    )
    return True


def run_tests():
    tests = [
        test_saving_never_blocks_on_the_selected_scopes,
    ]
    results = []

    for test in tests:
        print(f"\nRunning {test.__name__}...")
        try:
            results.append(bool(test()))
            print("PASS")
        except Exception as exc:
            print(f"FAIL: {exc}")
            traceback.print_exc()
            results.append(False)

    success = all(results)
    print(f"\nResults: {sum(results)}/{len(results)} tests passed")
    return success


if __name__ == "__main__":
    raise SystemExit(0 if run_tests() else 1)