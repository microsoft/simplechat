#!/usr/bin/env python3
# test_v2_ask_ai_spoken_replies.py
"""
Functional test for spoken replies in V2 Ask AI.
Version: 0.261.533
Implemented in: 0.261.533

This test ensures that every V2 Ask AI surface offers the chat page's voice controls both ways:
dictation in the input (AssistThread's VoiceInput) and spoken replies (Read aloud on each reply,
auto-play following the reader's preference) through the shared speech reader, and that the
Review center's Ask AI panel reads its suggestion aloud. It also runs the Node logic suite for
which reply auto-play reads.
"""

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_support.versioning import assert_app_version_at_least  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
V2_SRC = REPO_ROOT / "application" / "v2_ui" / "src"


def _read(*parts: str) -> str:
    return V2_SRC.joinpath(*parts).read_text(encoding="utf-8")


def test_version_at_least_implemented():
    """Verify VERSION in config.py is at least 0.261.533."""
    print("Testing version is at least 0.261.533...")
    assert_app_version_at_least("0.261.533")
    print("Version test passed!")
    return True


def test_assist_thread_offers_voice_both_ways():
    """AssistThread keeps dictation and adds Read aloud and auto-play behind the admin flag."""
    print("Testing AssistThread voice input and spoken replies...")
    source = _read("components", "chat", "AssistThread.tsx")

    assert "<VoiceInput" in source, "Ask AI input must keep voice dictation"
    assert "state.data?.features?.enable_text_to_speech" in source, (
        "Spoken replies must follow the admin text-to-speech setting"
    )
    assert "<ReadAloudButton" in source, "Ask AI replies must offer Read aloud"
    assert "readAloud(turn.key, turnSpeechText(turn))" in source, "Stored turns must offer Read aloud"
    assert "readAloud(exchangeSpeechKey(exchange.id), exchangeSpeechText(exchange))" in source, (
        "Finished exchanges must offer Read aloud"
    )
    assert "nextAssistAutoplay(" in source and "speechAutoplayAllowed()" in source, (
        "Auto-play must read a new reply only when the reader turned it on"
    )
    assert "stopSpeechWhere(" in source, "Closing an editor must stop reading its replies"

    pending = _read("components", "approvals", "PendingActionEditor.tsx")
    assert "speechText: record.reply" in pending, (
        "Pending action turns render rich content, so they must give Read aloud plain text"
    )
    print("AssistThread voice test passed!")
    return True


def test_read_aloud_uses_the_shared_reader():
    """ReadAloudButton plays through lib/speechPlayback, like the chat page's Read aloud."""
    print("Testing ReadAloudButton uses the shared reader...")
    button = _read("components", "chat", "ReadAloudButton.tsx")
    assert "<SpeechCapsule" in button, "Ask AI's Read aloud must use the shared capsule"
    assert "dangerouslySetInnerHTML" not in button
    # Since 1.0.294 the capsule (Pause, Stop, quality) holds the reader calls for chat and Ask AI.
    capsule = _read("components", "chat", "SpeechCapsule.tsx")
    assert "from '../../lib/speechPlayback'" in capsule
    assert "useSpeechProgress(speechKey)" in capsule
    assert "speak(speechKey, text)" in capsule
    assert "dangerouslySetInnerHTML" not in capsule

    playback = _read("lib", "speechPlayback.ts")
    assert "export function speechAutoplayAllowed()" in playback
    assert "export function stopSpeechWhere(" in playback
    print("Shared reader test passed!")
    return True


def test_review_ask_ai_reads_its_suggestion():
    """The Review center's Ask AI panel offers Read aloud and auto-plays the analysis it was asked for."""
    print("Testing Review Ask AI spoken suggestions...")
    source = _read("components", "review", "ReviewAskAiPanel.tsx")
    assert "<ReadAloudButton" in source
    assert "state.data?.features?.enable_text_to_speech" in source
    assert "speechAutoplayAllowed()" in source
    assert "stopSpeechWhere(" in source
    print("Review Ask AI test passed!")
    return True


def test_node_spoken_reply_logic_suite():
    """Run the Node TypeScript logic tests in test_v2_ask_ai_spoken_replies_logic.mjs."""
    print("Running Node test_v2_ask_ai_spoken_replies_logic.mjs...")
    script = Path(__file__).with_name("test_v2_ask_ai_spoken_replies_logic.mjs")
    result = subprocess.run(
        ["node", str(script)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(result.stdout)
        print(result.stderr)
        raise AssertionError(
            f"test_v2_ask_ai_spoken_replies_logic.mjs failed with exit code {result.returncode}"
        )
    print(result.stdout.strip())
    return True


if __name__ == "__main__":
    tests = [
        test_version_at_least_implemented,
        test_assist_thread_offers_voice_both_ways,
        test_read_aloud_uses_the_shared_reader,
        test_review_ask_ai_reads_its_suggestion,
        test_node_spoken_reply_logic_suite,
    ]
    results = []
    for test_fn in tests:
        print(f"\nRunning {test_fn.__name__}...")
        try:
            results.append(bool(test_fn()))
        except Exception as exc:
            print(f"Test failed: {exc}")
            import traceback
            traceback.print_exc()
            results.append(False)
    success = all(results)
    print(f"\nResults: {sum(results)}/{len(results)} tests passed")
    sys.exit(0 if success else 1)
