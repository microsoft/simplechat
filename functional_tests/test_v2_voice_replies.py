#!/usr/bin/env python3
# test_v2_voice_replies.py
"""
Functional test for smoother spoken replies, read-along and voice controls.
Version: 1.0.297
Implemented in: 1.0.297

This test ensures that the text-to-speech route reads the same voice persona at HD or SD
quality and reports the voice and quality it actually used; that the ttsQuality preference is
accepted only as 'hd' or 'sd'; that the V2 reader plays a reply sentence by sentence with Pause,
Stop and quality in one capsule, tints the sentence being read, offers the voice-reply control
in the chat composer and Ask AI, and waits for a finished reply before auto-playing it. It also
runs the Node logic suite for those modules.
"""

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, str(REPO_ROOT / "application" / "single_app"))

from test_support.versioning import assert_app_version_at_least  # noqa: E402
from route_backend_tts import (  # noqa: E402
    _is_hd_tts_voice,
    _normalize_tts_quality,
    _select_tts_voice_for_quality,
    _tts_voice_persona,
)

V2_SRC = REPO_ROOT / "application" / "v2_ui" / "src"
VOICES = [
    {"name": "en-US-Andrew:DragonHDLatestNeural"},
    {"name": "en-US-AndrewMultilingualNeural"},
    {"name": "en-US-AndrewNeural"},
    {"name": "en-US-JennyNeural"},
    {"name": "en-US-Ava:DragonHDLatestNeural"},
]


def _read(*parts: str) -> str:
    return V2_SRC.joinpath(*parts).read_text(encoding="utf-8")


def test_version_at_least_implemented():
    """Verify VERSION in config.py is at least 1.0.297."""
    assert_app_version_at_least("1.0.297")
    return True


def test_quality_selects_the_same_persona():
    """HD and SD read the same persona; a voice without the quality returns None."""
    assert _tts_voice_persona("en-US-Andrew:DragonHDLatestNeural") == "en-US-Andrew"
    assert _tts_voice_persona("en-US-AndrewMultilingualNeural") == "en-US-Andrew"
    assert _tts_voice_persona("en-US-JennyNeural") == "en-US-Jenny"
    assert _is_hd_tts_voice("en-US-Ava:DragonHDLatestNeural")
    assert not _is_hd_tts_voice("en-US-AvaMultilingualNeural")

    assert _select_tts_voice_for_quality("en-US-Andrew:DragonHDLatestNeural", "sd", VOICES) == "en-US-AndrewMultilingualNeural"
    assert _select_tts_voice_for_quality("en-US-AndrewNeural", "hd", VOICES) == "en-US-Andrew:DragonHDLatestNeural"
    assert _select_tts_voice_for_quality("en-US-AndrewNeural", "sd", VOICES) == "en-US-AndrewNeural", (
        "A requested voice that already has the quality is kept"
    )
    # No saved voice: the default persona (Andrew) at the requested quality.
    assert _select_tts_voice_for_quality("", "sd", VOICES) == "en-US-AndrewMultilingualNeural"
    # Jenny has no HD voice on this resource: the caller falls back and the header reports SD.
    assert _select_tts_voice_for_quality("en-US-JennyNeural", "hd", VOICES) is None
    return True


def test_quality_request_values():
    """Only 'hd' and 'sd' are accepted; no quality keeps the old behavior."""
    assert _normalize_tts_quality(None) is None
    assert _normalize_tts_quality(" HD ") == "hd"
    try:
        _normalize_tts_quality("ultra")
    except ValueError:
        pass
    else:
        raise AssertionError("An unknown quality must be rejected")
    return True


def test_route_reports_voice_and_quality_and_accepts_preference():
    """The route names the voice and quality used; the settings route validates ttsQuality."""
    tts = (REPO_ROOT / "application" / "single_app" / "route_backend_tts.py").read_text(encoding="utf-8")
    assert "response.headers['X-TTS-Voice'] = voice" in tts
    assert "response.headers['X-TTS-Quality']" in tts
    users = (REPO_ROOT / "application" / "single_app" / "route_backend_users.py").read_text(encoding="utf-8")
    assert "'ttsQuality'" in users
    assert 'tts_quality not in ("hd", "sd")' in users
    settings = _read("lib", "userSettings.ts")
    assert "'ttsQuality'," in settings, "V2 must be allowed to write the quality preference"
    return True


def test_reader_and_controls_are_wired():
    """Sentence playback, the capsule, read-along and the voice-reply control are in place."""
    playback = _read("lib", "speechPlayback.ts")
    for name in ("export function pauseSpeech(", "export function resumeSpeech(", "export function seekSpeech(",
                 "export function setSpeechQuality(", "speechSentences(text)", "watchMessages"):
        assert name in playback, f"speechPlayback.ts is missing {name}"
    assert "synthesizeSpeechClip(" in playback

    actions = _read("components", "chat", "MessageActions.tsx")
    assert "<SpeechCapsule" in actions, "Chat replies must use the Read aloud capsule"
    capsule = _read("components", "chat", "SpeechCapsule.tsx")
    assert "pauseSpeech" in capsule and "resumeSpeech" in capsule and "stopSpeech" in capsule
    assert "<QualityPill" in capsule

    message_list = _read("components", "chat", "MessageList.tsx")
    assert "useReadAlong(message.id, bodyRef)" in message_list
    read_along = _read("lib", "useReadAlong.ts")
    assert "CSS" in read_along and "highlights" in read_along, "Read-along must not rewrite the message DOM"
    theme = _read("styles", "theme.css")
    assert "::highlight(speech-reading)" in theme and "::highlight(speech-paused)" in theme

    composer = _read("components", "chat", "Composer.tsx")
    assert "features.enable_text_to_speech && <VoiceReplyControl />" in composer
    assist = _read("components", "chat", "AssistThread.tsx")
    assert "ttsEnabled && <VoiceReplyControl compact />" in assist
    control = _read("components", "chat", "VoiceReplyControl.tsx")
    assert "ttsAutoplay: true, ttsEnabled: true" in control
    assert "setSpeechQuality(" in control

    runtime = _read("lib", "useNotificationRuntime.ts")
    assert "watchMessages:" in runtime, "Auto-play must wait for the finished reply to reach the screen"
    return True


def test_node_voice_reply_logic_suite():
    """Run the Node TypeScript logic tests in test_v2_voice_replies_logic.mjs."""
    script = Path(__file__).with_name("test_v2_voice_replies_logic.mjs")
    result = subprocess.run(["node", str(script)], cwd=str(REPO_ROOT), capture_output=True, text=True, check=False)
    if result.returncode != 0:
        print(result.stdout)
        print(result.stderr)
        raise AssertionError(f"test_v2_voice_replies_logic.mjs failed with exit code {result.returncode}")
    return True


if __name__ == "__main__":
    tests = [
        test_version_at_least_implemented,
        test_quality_selects_the_same_persona,
        test_quality_request_values,
        test_route_reports_voice_and_quality_and_accepts_preference,
        test_reader_and_controls_are_wired,
        test_node_voice_reply_logic_suite,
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
