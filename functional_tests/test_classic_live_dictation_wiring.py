#!/usr/bin/env python3
# test_classic_live_dictation_wiring.py
"""
Functional test for live dictation on the classic Flask pages.
Version: 1.0.299
Implemented in: 1.0.299

This test ensures that the classic chat input and form-voice-input.js load the shared live
dictation module from the V2 build, try it before recording, keep the record-and-upload path as
the fallback, keep the classic chat's voice-in, voice-out turn, and that the V2 build emits the
module at the fixed path the pages load.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
V2 = ROOT / "application" / "v2_ui"


def _read(path):
    return path.read_text(encoding="utf-8")


def test_build_emits_classic_entry_at_fixed_path():
    vite = _read(V2 / "vite.config.ts")
    assert "'classic-live-dictation': 'src/classic/liveDictationClassic.ts'" in vite
    assert "'classic/live-dictation.js'" in vite
    entry = _read(V2 / "src" / "classic" / "liveDictationClassic.ts")
    assert "window.SimpleChatLiveDictation = {" in entry and "start: startLiveDictation," in entry
    # The classic entry reuses the React UI's modules rather than a copy of them.
    assert "from '../lib/liveDictation'" in entry
    assert "from '../lib/dictationEngines'" in entry


def test_base_template_points_pages_at_the_module():
    base = _read(APP / "templates" / "base.html")
    # The module is a V2 build output, not a committed asset: the server names it only when built.
    assert "window.simplechatLiveDictationUrl = {{ live_dictation_bundle_url | tojson }};" in base
    assert "filename='v2/" not in base
    url_at = base.index("window.simplechatLiveDictationUrl")
    helper_at = base.index("js/form-voice-input.js")
    assert url_at < helper_at, "the URL must be set before form-voice-input.js loads"
    app_source = _read(APP / "app.py")
    assert "live_dictation_bundle_url=classic_bundle_url(app.static_folder, url_for, VERSION)" in app_source


def test_bundle_url_only_when_the_v2_build_has_it(tmp_path):
    sys.path.insert(0, str(APP))
    from functions_live_dictation import CLASSIC_BUNDLE_PATH, classic_bundle_url

    def fake_url_for(endpoint, filename):
        return f"/static/{filename}"

    assert classic_bundle_url(str(tmp_path), fake_url_for, "1.0.299") is None
    assert classic_bundle_url(None, fake_url_for, "1.0.299") is None
    bundle = tmp_path.joinpath(*CLASSIC_BUNDLE_PATH.split("/"))
    bundle.parent.mkdir(parents=True)
    bundle.write_text("// built", encoding="utf-8")
    assert classic_bundle_url(str(tmp_path), fake_url_for, "1.0.299") == "/static/v2/classic/live-dictation.js?v=1.0.299"


def test_admin_test_explains_a_missing_v2_build():
    admin = _read(APP / "static" / "js" / "admin" / "admin_live_dictation_test.js")
    assert "window.simplechatLiveDictationUrl === null" in admin


def test_form_helper_tries_live_then_uploads():
    helper = _read(APP / "static" / "js" / "form-voice-input.js")
    assert "function loadLiveDictation()" in helper
    assert "import(url)" in helper
    assert "loadLiveDictation," in helper, "the loader is shared with the chat input"
    # Live only for free-text append fields; tag, comma-list, replace and editor fields upload.
    can_live = helper[helper.index("function canDictateLive"):helper.index("function canDictateLive") + 800]
    assert "(options.mode || 'text') === 'text'" in can_live
    assert "(options.insertMode || 'append') === 'append'" in can_live
    start = helper[helper.index("async function startRecording(control)"):]
    assert start.index("await startLiveDictation(control)") < start.index("navigator.mediaDevices.getUserMedia")
    assert "DEFAULT_TRANSCRIPTION_ENDPOINT = '/api/speech/transcribe-chat'" in helper


def test_chat_input_tries_live_and_keeps_voice_turn():
    chat = _read(APP / "static" / "js" / "chat" / "chat-speech-input.js")
    start = chat[chat.index("async function startRecording()"):]
    assert start.index("await startLiveChatDictation()") < start.index("navigator.mediaDevices.getUserMedia")
    assert "window.SimpleChatVoiceInput?.loadLiveDictation?.()" in chat
    # Finishing live dictation starts the same auto-send, which sends a voice turn.
    finish = chat[chat.index("async function finishLiveDictation"):chat.index("function cancelLiveDictation")]
    assert "startAutoSendCountdown();" in finish
    assert "responseModality: 'voice'" in chat
    # Escape stops without sending; Cancel removes only dictated words.
    assert "liveDictation.stopNow();" in chat
    assert "liveDictation.cancel();" in chat
    # The upload path is still there.
    assert "fetch('/api/speech/transcribe-chat'" in chat
    # No inline display toggling for the new controls: Bootstrap's d-none.
    cancel_ui = chat[chat.index("function setLiveButtonState"):]
    assert "classList.add('d-none')" in cancel_ui
    assert ".style.display" not in cancel_ui[:cancel_ui.index("/**")]


if __name__ == "__main__":
    import sys
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
