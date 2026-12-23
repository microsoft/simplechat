# test_v2_orchestration_start_mode_preference.py
"""
Functional regressions for the account-level Orchestrate starting mode.
Version: 0.261.522
Implemented in: 0.261.522

Turning Orchestrate off was remembered only for that one conversation, so every new chat
started with it on again. Users now choose in Settings whether new conversations start in
Orchestrate, in normal chat, or the way they last set the toggle (the default). Exercise the
real settings route with isolated authentication/storage dependencies, the V2 key
declarations, the composer and Settings wiring, and the real TypeScript logic.
Run with python -m pytest functional_tests/test_v2_orchestration_start_mode_preference.py.
"""

import ast
import copy
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from flask import Flask, jsonify, request

from test_support.versioning import assert_app_version_at_least


REPO_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = REPO_ROOT / "application" / "single_app"
V2_ROOT = REPO_ROOT / "application" / "v2_ui" / "src"
START = "orchestrationStartMode"
LAST = "orchestrationLastMode"


@pytest.fixture
def settings_api():
    source = APP_ROOT / "route_backend_users.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    registrar = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "register_route_backend_users"
    )
    route = next(
        node for node in registrar.body
        if isinstance(node, ast.FunctionDef) and node.name == "user_settings"
    )
    route.decorator_list = []
    state = {
        "actor": "alice",
        "writes": [],
        "documents": {
            "alice": {"id": "alice", "settings": {"darkModeEnabled": True}},
            "bob": {"id": "bob", "settings": {START: "chat", LAST: "orchestrate"}},
        },
    }

    def update_settings(user_id, partial):
        state["writes"].append((user_id, copy.deepcopy(partial)))
        state["documents"][user_id]["settings"].update(copy.deepcopy(partial))
        return True

    namespace = {
        "APPROVAL_MODES": ("manual", "timed", "auto"),
        "AI_NOTICE_USER_SETTINGS_KEY": "aiNoticeDismissal",
        "ARTIFACT_SAVE_MODE_SETTING": "artifactSaveMode",
        "is_artifact_save_mode": lambda value: value in ("always", "ask", "never"),
        "LATEST_FEATURES_HIDDEN_VERSION_SETTING": "latestFeaturesHiddenVersion",
        "get_current_user_id": lambda: state["actor"],
        "get_user_settings": lambda user_id: copy.deepcopy(state["documents"][user_id]),
        # The GET path sanitizes before returning; these documents hold no secrets.
        "sanitize_settings_for_user": copy.deepcopy,
        "update_user_settings": update_settings,
        "jsonify": jsonify,
        "request": request,
    }
    module = ast.fix_missing_locations(ast.Module(body=[route], type_ignores=[]))
    exec(compile(module, str(source), "exec"), namespace)
    app = Flask(__name__)

    def call_route(method="GET", body=None):
        with app.test_request_context("/api/user/settings", method=method, json=body):
            response, status = namespace["user_settings"]()
            response.status_code = status
            return response

    return call_route, state


def read_v2(relative):
    return (V2_ROOT / relative).read_text(encoding="utf-8")


def test_implementation_version():
    assert_app_version_at_least("0.261.522")


def test_keys_are_typed_declared_writable_and_whitelisted():
    source = read_v2("lib/userSettings.ts")
    assert f"{START}?: OrchestrationStartMode;" in source
    assert f"{LAST}?: OrchestrationLastMode;" in source
    writable = re.search(r"WRITABLE_USER_SETTING_KEYS = \[(.*?)\] as const", source, re.DOTALL)
    assert writable and f"'{START}'" in writable.group(1) and f"'{LAST}'" in writable.group(1)
    users = (APP_ROOT / "route_backend_users.py").read_text(encoding="utf-8")
    allowed = re.search(r"allowed_keys = \{(.*?)\}", users, re.DOTALL)
    assert allowed and f"'{START}'" in allowed.group(1) and f"'{LAST}'" in allowed.group(1)


@pytest.mark.parametrize("mode", ["orchestrate", "chat", "last"])
def test_start_mode_round_trip_preserves_other_settings(settings_api, mode):
    client, state = settings_api
    response = client("POST", {"settings": {START: mode}})
    assert response.status_code == 200
    assert state["writes"] == [("alice", {START: mode})]
    assert client().get_json()["settings"] == {"darkModeEnabled": True, START: mode}


@pytest.mark.parametrize("mode", ["orchestrate", "chat"])
def test_last_mode_round_trip(settings_api, mode):
    client, state = settings_api
    response = client("POST", {"settings": {LAST: mode}})
    assert response.status_code == 200
    assert client().get_json()["settings"][LAST] == mode


@pytest.mark.parametrize("value", ["", "Orchestrate", "on", "off", None, True, 1, [], {}])
def test_invalid_start_mode_rejects_the_entire_update(settings_api, value):
    client, state = settings_api
    before = copy.deepcopy(state["documents"])
    response = client("POST", {"settings": {START: value, "darkModeEnabled": False}})
    assert response.status_code == 400
    assert response.get_json() == {"error": "Invalid orchestration start mode"}
    assert state["documents"] == before and not state["writes"]


@pytest.mark.parametrize("value", ["", "last", "Chat", None, False, 0, [], {}])
def test_invalid_last_mode_rejects_the_entire_update(settings_api, value):
    client, state = settings_api
    before = copy.deepcopy(state["documents"])
    response = client("POST", {"settings": {LAST: value, "darkModeEnabled": False}})
    assert response.status_code == 400
    assert response.get_json() == {"error": "Invalid orchestration last mode"}
    assert state["documents"] == before and not state["writes"]


def test_preference_is_scoped_to_the_authenticated_user(settings_api):
    client, state = settings_api
    response = client("POST", {"user_id": "bob", "settings": {START: "orchestrate"}})
    assert response.status_code == 200
    assert state["writes"] == [("alice", {START: "orchestrate"})]
    state["actor"] = "bob"
    assert client().get_json()["settings"] == {START: "chat", LAST: "orchestrate"}


def test_composer_follows_the_start_mode_and_records_the_last_choice():
    composer = read_v2("components/chat/Composer.tsx")
    assert "savedMode.choice ?? startsOrchestrating(startModeSettings)" in composer
    assert "(savedMode.choice ?? true)" not in composer, "new chats must not always start in Orchestrate"
    toggle = composer[composer.index("const toggleOrchestration = () => {"):]
    toggle = toggle[:toggle.index("\n    };") + 7]
    assert "rememberConversationMode(modeAccountId, activeConversationId, next);" in toggle
    assert "orchestrationLastModeUpdate(next)" in toggle and "preferences.flush()" in toggle
    # Sending before the preference loads could orchestrate a message meant for normal chat.
    assert composer.count("startModePending ||") == 2
    assert "if (startModePending) {" in composer


def test_draft_default_is_registered_from_the_settings_store():
    store = read_v2("stores/userSettingsStore.ts")
    assert "conversationModes.setDraftDefault(" in store
    assert "state.loading ? undefined : startsOrchestrating(state.settings)" in store


def test_settings_page_offers_the_start_mode_where_orchestration_is_available():
    tab = read_v2("components/settings/PreferencesTab.tsx")
    assert 'title="Starting mode"' in tab
    assert "update({ orchestrationStartMode: next })" in tab
    assert "orchestrationAvailable && (" in tab
    assert "enabled('enable_chat_orchestration') && orchestrationConfigured" in tab


def test_real_start_mode_logic():
    node = shutil.which("node")
    assert node, "Node is required for the existing v2 TypeScript runtime tests."
    result = subprocess.run(
        [node, str(REPO_ROOT / "functional_tests" / "test_v2_orchestration_start_mode_logic.mjs")],
        cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
