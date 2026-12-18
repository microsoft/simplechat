#!/usr/bin/env python3
# test_live_dictation_token_route.py
"""
Functional test for the live dictation token route.
Version: 1.0.299
Implemented in: 1.0.299

This test ensures that /api/speech/token hands the browser a short-lived Speech token and never
the key, that managed identity stays on the upload path unless explicitly allowed, that sovereign
clouds get the right host or fall back, and that the route keeps its swagger and auth decorators.
The route probe loads the real module offline in a fresh process.
"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP_DIR))

from functions_live_dictation import (  # noqa: E402  (path set above)
    LiveDictationUnavailable,
    issue_live_transcription_session,
    resolve_speech_region,
)

SCOPE = "https://cognitiveservices.azure.com/.default"
RESOURCE_ID = "/subscriptions/0000/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/speech"


def _key_settings(**overrides):
    settings = {
        "enable_speech_to_text_input": True,
        "speech_service_endpoint": "https://eastus.api.cognitive.microsoft.com/",
        "speech_service_location": "",
        "speech_service_key": "secret-key",
        "speech_service_authentication_type": "key",
        "speech_service_locale": "en-GB",
    }
    settings.update(overrides)
    return settings


def _reason(callable_):
    with pytest.raises(LiveDictationUnavailable) as caught:
        callable_()
    return caught.value.reason


def test_key_auth_exchanges_key_for_sts_token():
    post = Mock(return_value=SimpleNamespace(status_code=200, text=" sts-token "))
    session = issue_live_transcription_session(_key_settings(), "public", SCOPE, http_post=post)

    assert session == {
        "provider": "azure_speech",
        "token": "sts-token",
        "region": "eastus",
        "host": None,
        "locale": "en-GB",
        "expires_in": 540,
    }
    url = post.call_args.args[0]
    assert url == "https://eastus.api.cognitive.microsoft.com/sts/v1.0/issueToken"
    assert post.call_args.kwargs["headers"]["Ocp-Apim-Subscription-Key"] == "secret-key"
    assert "secret-key" not in repr(session)


def test_key_auth_failures_fall_back():
    failing = Mock(return_value=SimpleNamespace(status_code=401, text=""))
    assert _reason(lambda: issue_live_transcription_session(
        _key_settings(), "public", SCOPE, http_post=failing)) == "token_exchange_failed"
    assert _reason(lambda: issue_live_transcription_session(
        _key_settings(speech_service_key=""), "public", SCOPE, http_post=failing)) == "key_missing"
    assert _reason(lambda: issue_live_transcription_session(
        _key_settings(enable_speech_to_text_input=False), "public", SCOPE)) == "disabled"


def test_region_comes_from_location_or_regional_endpoint():
    assert resolve_speech_region({"speech_service_location": " WestUS2 "}) == "westus2"
    assert resolve_speech_region({"speech_service_endpoint": "https://usgovvirginia.api.cognitive.microsoft.us"}) == "usgovvirginia"
    custom_domain = {"speech_service_endpoint": "https://contoso-speech.cognitiveservices.azure.com/"}
    assert resolve_speech_region(custom_domain) == ""
    assert _reason(lambda: issue_live_transcription_session(
        _key_settings(**custom_domain), "public", SCOPE)) == "region_missing"
    # A custom-domain endpoint still works once the location is set.
    post = Mock(return_value=SimpleNamespace(status_code=200, text="t"))
    session = issue_live_transcription_session(
        _key_settings(speech_service_location="eastus", **custom_domain), "public", SCOPE, http_post=post)
    assert post.call_args.args[0] == "https://contoso-speech.cognitiveservices.azure.com/sts/v1.0/issueToken"
    assert session["region"] == "eastus"


def test_sovereign_clouds():
    post = Mock(return_value=SimpleNamespace(status_code=200, text="t"))
    gov = issue_live_transcription_session(_key_settings(
        speech_service_endpoint="https://usgovvirginia.api.cognitive.microsoft.us/"), "usgovernment", SCOPE, http_post=post)
    assert gov["host"] == "wss://usgovvirginia.stt.speech.azure.us"
    assert _reason(lambda: issue_live_transcription_session(
        _key_settings(speech_service_location="chinaeast2"), "custom", SCOPE, http_post=post)) == "custom_cloud"


def test_managed_identity_is_opt_in():
    credential = Mock()
    credential.get_token.return_value = SimpleNamespace(token="entra", expires_on=10_000)
    factory = Mock(return_value=credential)
    settings = {
        "enable_speech_to_text_input": True,
        "speech_service_authentication_type": "managed_identity",
        "speech_service_location": "eastus",
        "speech_service_resource_id": RESOURCE_ID,
    }
    assert _reason(lambda: issue_live_transcription_session(
        settings, "public", SCOPE, credential_factory=factory)) == "managed_identity_not_enabled"
    factory.assert_not_called()

    settings["speech_live_dictation_allow_entra_token"] = True
    session = issue_live_transcription_session(
        settings, "public", SCOPE, credential_factory=factory, now=lambda: 6_000)
    assert session["token"] == f"aad#{RESOURCE_ID}#entra"
    assert session["expires_in"] == 3_700
    credential.get_token.assert_called_once_with(SCOPE)

    settings["speech_service_resource_id"] = ""
    assert _reason(lambda: issue_live_transcription_session(
        settings, "public", SCOPE, credential_factory=factory)) == "resource_id_missing"


def test_route_decorators_and_responses():
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join((
            str(APP_DIR), str(ROOT / "functional_tests"), os.environ.get("PYTHONPATH", ""),
        )),
    }
    result = subprocess.run(
        [sys.executable, "-c", (
            "import runpy; "
            f"runpy.run_path({str(Path(__file__).resolve())!r})['_probe_route']()"
        )],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _probe_route():
    import inspect
    from unittest.mock import patch
    from test_support.offline_bootstrap import offline_app_imports

    with offline_app_imports():
        import route_backend_speech as speech
        from flask import Blueprint, Flask

        source = inspect.getsource(speech.register_route_backend_speech)
        decorators = (
            "@bp.route('/api/speech/token', methods=['GET'])\n"
            "    @swagger_route(security=get_auth_security())\n"
            "    @login_required\n"
            "    @user_required\n"
        )
        assert decorators in source

        settings = _key_settings()
        passthrough = lambda function: function  # noqa: E731
        with patch.object(speech, "login_required", passthrough), \
                patch.object(speech, "user_required", passthrough), \
                patch.object(speech, "get_current_user_id", return_value="user-1"), \
                patch.object(speech, "get_settings", side_effect=lambda: settings):
            app = Flask("probe")
            bp = Blueprint("speech_probe", "probe")
            speech.register_route_backend_speech(bp)
            app.register_blueprint(bp)
            client = app.test_client()

            def issued(*args, **kwargs):
                return {"provider": "azure_speech", "token": "sts", "region": "eastus",
                        "host": None, "locale": "en-US", "expires_in": 540}

            with patch.object(speech, "issue_live_transcription_session", side_effect=issued):
                response = client.get("/api/speech/token")
                assert response.status_code == 200
                assert response.headers["Cache-Control"] == "no-store"
                body = response.get_json()
                assert body["success"] is True and body["token"] == "sts"
                assert "secret-key" not in response.get_data(as_text=True)

            def unavailable(*args, **kwargs):
                raise speech.LiveDictationUnavailable("custom_cloud")

            with patch.object(speech, "issue_live_transcription_session", side_effect=unavailable):
                response = client.get("/api/speech/token")
                assert response.status_code == 503
                assert response.get_json() == {"success": False, "reason": "custom_cloud"}

            with patch.object(speech, "issue_live_transcription_session", side_effect=RuntimeError("boom")):
                response = client.get("/api/speech/token")
                assert response.status_code == 503
                assert response.get_json()["reason"] == "token_exchange_failed"

            settings["enable_speech_to_text_input"] = False
            assert client.get("/api/speech/token").status_code == 403
    print("Route probe passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
