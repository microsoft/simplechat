# test_chat_model_catalog_classic_fallback.py
"""
Functional test for the classic chat deployment in the model picker.
Version: 1.0.30
Implemented in: 1.0.30

0.261.x shipped with AI Connections for chat switched on by default. A deployment installed
on it and configured through the classic Azure OpenAI GPT section (one endpoint, one selected
deployment) therefore ran with the switch on and no connection that serves chat. 1.0's
embeddings import adds an embeddings-only connection, which changes nothing for chat. Chat
still answered, because a request that names no connection runs on the classic deployment,
but the chat model catalog only read connections, so the classic page showed "No models
available" and the V2 picker showed "Nothing available".

This test ensures that:
- the classic deployment is listed, as a Global row with no endpoint identity, whenever no
  enabled global connection publishes a chat model, and is not listed once one does;
- the capability filter still applies to the classic rows (a deployment declared non-chat
  stays out; one with no capability metadata stays in);
- the row survives the chat bootstrap cache, renders on the classic page and in the V2
  bootstrap, and replays;
- selecting it sends its deployment and no model id, so the chat route takes the classic path
  with that deployment instead of rejecting the request.
"""

import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

REPO_ROOT = Path(__file__).resolve().parents[1]
APP = REPO_ROOT / "application" / "single_app"
TESTS = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from functions_chat_model_catalog import build_chat_model_catalog  # noqa: E402
from functions_chat_retry import resolve_replay_selection  # noqa: E402

CLASSIC = {"deploymentName": "gpt-4.1-mini", "modelName": "gpt-4.1-mini"}
EMBEDDING_CONNECTION = {
    "id": "embedding-connection", "provider": "aoai", "enabled": True,
    "auth": {"type": "managed_identity"},
    "connection": {"endpoint": "https://embeddings.example.test", "api_version": "2024-10-21"},
    "models": [{
        "id": "text-embedding-3-small", "deploymentName": "text-embedding-3-small",
        "modelName": "text-embedding-3-small", "enabled": True,
        "enabled_capabilities": ["embeddings"],
    }],
}
CHAT_CONNECTION = {
    "id": "chat-connection", "provider": "aoai", "enabled": True,
    "auth": {"type": "managed_identity"},
    "connection": {"endpoint": "https://chat.example.test", "api_version": "2024-10-21"},
    "models": [{
        "id": "connection-model", "deploymentName": "gpt-4o-connection",
        "modelName": "gpt-4o", "enabled": True,
    }],
}


def upgraded_settings(**changes):
    """The state a 0.261.x install configured through the classic section upgrades into."""
    settings = {
        "enable_multi_model_endpoints": True,
        "enable_gpt_apim": False,
        "gpt_model": {"selected": [dict(CLASSIC)], "all": [dict(CLASSIC)]},
        "model_endpoints": [deepcopy(EMBEDDING_CONNECTION)],
    }
    settings.update(changes)
    return settings


def catalog(settings):
    return build_chat_model_catalog(
        user_id="user-1", settings=settings, user_settings_dict={}, user_groups_raw=[],
    )


def keys(rows):
    return [row["selection_key"] for row in rows]


def test_classic_rows_fill_an_empty_connection_catalog():
    """Switch on, nothing serving chat: the classic deployment is the catalog."""
    print("Testing the classic fallback with AI Connections on...")
    for endpoints in ([], [deepcopy(EMBEDDING_CONNECTION)]):
        rows = catalog(upgraded_settings(model_endpoints=endpoints))
        assert keys(rows) == ["gpt-4.1-mini"], rows
        row = rows[0]
        assert row["deployment_name"] == "gpt-4.1-mini"
        assert (row["scope_type"], row["scope_id"], row["scope_name"]) == ("global", "global", "Global")
        # No endpoint identity: the chat route sends this down its classic path.
        assert not row.get("endpoint_id") and not row.get("model_id"), row

    # A disabled chat connection, or one whose chat model is disabled, serves no chat either.
    disabled = deepcopy(CHAT_CONNECTION)
    disabled["enabled"] = False
    assert keys(catalog(upgraded_settings(model_endpoints=[disabled]))) == ["gpt-4.1-mini"]
    disabled_model = deepcopy(CHAT_CONNECTION)
    disabled_model["models"][0]["enabled"] = False
    assert keys(catalog(upgraded_settings(model_endpoints=[disabled_model]))) == ["gpt-4.1-mini"]

    # APIM classic deployments follow the same rule.
    apim = catalog(upgraded_settings(
        enable_gpt_apim=True, azure_apim_gpt_deployment="apim-one, apim-two", gpt_model={},
    ))
    assert keys(apim) == ["apim-one", "apim-two"], apim
    assert {row["scope_type"] for row in apim} == {"global"}
    print("Test passed!")


def test_a_chat_connection_replaces_the_classic_rows():
    """Once a global connection serves chat, the picker lists connections only."""
    print("Testing that a chat connection hides the classic rows...")
    rows = catalog(upgraded_settings(
        model_endpoints=[deepcopy(EMBEDDING_CONNECTION), deepcopy(CHAT_CONNECTION)],
    ))
    assert [row["deployment_name"] for row in rows] == ["gpt-4o-connection"], rows
    assert rows[0]["endpoint_id"] == "chat-connection"
    print("Test passed!")


def test_switch_off_keeps_the_classic_catalog_unchanged():
    """With the switch off the rows are what they were: no scope fields added."""
    print("Testing the classic catalog with AI Connections off...")
    rows = catalog(upgraded_settings(enable_multi_model_endpoints=False))
    assert keys(rows) == ["gpt-4.1-mini"], rows
    assert "scope_type" not in rows[0]
    assert catalog(upgraded_settings(
        enable_multi_model_endpoints=False, gpt_model={"selected": []},
    )) == []
    print("Test passed!")


def test_capability_filter_applies_to_classic_rows():
    """The fallback does not bypass the chat capability filter."""
    print("Testing the capability filter on classic rows...")
    for multi in (False, True):
        selected = [
            {"deploymentName": "bare-deployment"},  # no capability metadata: kept
            {"deploymentName": "declared-off", "modelName": "gpt-4o", "supportsChat": False},
            {"deploymentName": "embedder", "modelName": "text-embedding-3-small"},
            {"deploymentName": "unpublished", "modelName": "gpt-4o", "enabled_capabilities": ["embeddings"]},
            {"deploymentName": "switched-off", "modelName": "gpt-4o", "enabled": False},
            "not-a-record",
        ]
        rows = catalog(upgraded_settings(
            enable_multi_model_endpoints=multi, model_endpoints=[],
            gpt_model={"selected": selected},
        ))
        assert keys(rows) == ["bare-deployment"], (multi, rows)
    print("Test passed!")


def test_classic_row_replays_by_deployment():
    """A retry of a classic answer finds the classic row again."""
    print("Testing replay against the classic row...")
    rows = catalog(upgraded_settings())
    saved = {"model_selection": {"selected_model": "gpt-4.1-mini"}}
    assert resolve_replay_selection(saved, {}, models=rows, agents=[]) == {
        "model_deployment": "gpt-4.1-mini",
        "model_scope_type": "global",
        "model_scope_id": "global",
    }
    # The classic client also records the Global scope it read off the option.
    scoped = {"model_selection": {
        "selected_model": "gpt-4.1-mini", "model_scope_type": "global", "model_scope_id": "global",
    }}
    assert resolve_replay_selection(scoped, {}, models=rows, agents=[])["model_deployment"] == "gpt-4.1-mini"
    print("Test passed!")


CLIENT_PROBE = r"""
const fs = require('fs');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('function getCurrentModelSelection()');
const end = source.indexOf('\nfunction ', start + 10);
const body = source.slice(start, end);
function option(value, dataset) { return { value, dataset, textContent: value }; }
function run(selected) {
    const window = { appSettings: { enable_multi_model_endpoints: true } };
    const modelSelect = { value: selected.value, selectedIndex: 0, options: [selected] };
    const parseSafeJsonObject = () => ({});
    return new Function('window', 'modelSelect', 'parseSafeJsonObject',
        body + '\nreturn getCurrentModelSelection();')(window, modelSelect, parseSafeJsonObject);
}
const classic = run(option('gpt-4.1-mini', {
    deploymentName: 'gpt-4.1-mini', modelId: '', endpointId: '', scopeType: 'global', scopeId: 'global',
}));
const connection = run(option('gpt-4o-connection', {
    deploymentName: 'gpt-4o-connection', modelId: 'connection-model', endpointId: 'chat-connection',
    requestModel: 'gpt-4o-connection', scopeType: 'global', scopeId: 'global',
}));
const keyless = run(option('alias', { endpointId: 'chat-connection', modelId: '' }));
console.log(JSON.stringify({ classic, connection, keyless }));
"""


def test_classic_client_sends_the_deployment_without_a_model_id():
    """The classic page must not turn the option value into a model id with no endpoint."""
    print("Testing the classic client's model selection...")
    result = subprocess.run(
        ["node", "-e", CLIENT_PROBE, str(APP / "static" / "js" / "chat" / "chat-messages.js")],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stderr[-4000:]
    selections = json.loads(result.stdout.strip().splitlines()[-1])
    classic = selections["classic"]
    assert classic["modelDeployment"] == "gpt-4.1-mini", classic
    assert classic["modelId"] is None and classic["modelEndpointId"] is None, classic
    connection = selections["connection"]
    assert (connection["modelId"], connection["modelEndpointId"]) == ("connection-model", "chat-connection")
    # A connection option without a model id keeps the old value fallback.
    assert selections["keyless"]["modelId"] == "alias", selections["keyless"]
    print("Test passed!")


APP_PROBE = r'''
from contextlib import ExitStack
from copy import deepcopy
import json
import re
import sys
from unittest.mock import Mock, patch

sys.path[:0] = sys.argv[1:3]
from test_support.offline_bootstrap import offline_app_imports


def check(condition, message):
    if not condition:
        raise AssertionError(message)


with offline_app_imports() as environment:
    import app as web
    import functions_settings as settings_owner
    import functions_ui_pages as ui_pages
    import route_backend_chats as chats
    import route_backend_v2 as v2
    import route_frontend_chats as route

    classic = {"deploymentName": "gpt-4.1-mini", "modelName": "gpt-4.1-mini"}
    settings = settings_owner.get_settings()
    settings.update({
        "enable_user_workspace": False, "enable_group_workspaces": False,
        "enable_public_workspaces": False, "enable_semantic_kernel": False,
        "enable_user_agreement": False, "enable_idle_timeout": False,
        "allow_user_custom_endpoints": False, "allow_group_custom_endpoints": False,
        "enable_multi_model_endpoints": True, "enable_gpt_apim": False,
        "azure_openai_gpt_key": "private-classic-test-key",
        "gpt_model": {"selected": [classic], "all": [classic]},
        "model_endpoints": [{
            "id": "embedding-connection", "provider": "aoai", "enabled": True,
            "auth": {"type": "managed_identity"},
            "connection": {"endpoint": "https://private-embeddings.example.test", "api_version": "2024-10-21"},
            "models": [{
                "id": "text-embedding-3-small", "deploymentName": "text-embedding-3-small",
                "modelName": "text-embedding-3-small", "enabled": True,
                "enabled_capabilities": ["embeddings"],
            }],
        }],
    })
    user_document = {"id": "classic-user", "display_name": "Classic User", "settings": {"profileImage": None}}
    read_cache, write_cache = Mock(return_value=None), Mock()
    web.app.config.update(TESTING=True)
    with ExitStack() as patches:
        patches.enter_context(patch.object(ui_pages, "_probe_v2_bundle", return_value=False))
        patches.enter_context(patch.object(web, "get_request_settings", return_value=settings))
        patches.enter_context(patch.object(route, "get_settings", return_value=settings))
        patches.enter_context(patch.object(v2, "get_settings", return_value=settings))
        patches.enter_context(patch.object(route, "get_user_settings", return_value=user_document))
        patches.enter_context(patch.object(v2, "get_user_settings", return_value=user_document))
        patches.enter_context(patch.object(settings_owner, "get_user_settings", return_value=user_document))
        patches.enter_context(patch.object(settings_owner, "get_user_ui_settings", return_value=user_document))
        patches.enter_context(patch.object(route, "get_cached_chat_bootstrap_payload", read_cache))
        patches.enter_context(patch.object(route, "set_cached_chat_bootstrap_payload", write_cache))
        client = web.app.test_client()
        with client.session_transaction() as user_session:
            user_session["user"] = {
                "oid": "classic-user", "roles": ["User"], "name": "Classic User",
                "preferred_username": "classic@example.test",
            }

        # Cold render builds and caches the catalog; warm render reads it back unchanged.
        for warm in (False, True):
            with patch.object(route, "_build_chat_model_catalog", wraps=route._build_chat_model_catalog) as build:
                response = client.get("/chats")
            check(response.status_code == 200, f"/chats returned {response.status_code}")
            check(build.call_count == (0 if warm else 1), "wrong warm/cold catalog path")
            body = response.get_data(as_text=True)
            options = json.loads(re.search(r"window.chatModelOptions = (.*?);\n", body).group(1))
            check([row["deployment_name"] for row in options] == ["gpt-4.1-mini"], f"classic options: {options}")
            check(options[0]["scope_type"] == "global", "classic row is not in the Global section")
            initial = json.loads(re.search(r"window.initialChatModelSelection = (.*?);", body).group(1))
            check(initial.get("option_value") == "gpt-4.1-mini", f"initial selection: {initial}")
            check(initial.get("model_id") == "" and initial.get("endpoint_id") == "", "initial row gained an identity")
            check("private-classic-test-key" not in body, "raw settings reached the browser")
            if not warm:
                payload = write_cache.call_args.args[1]
                check([row["deployment_name"] for row in payload["chat_model_options"]] == ["gpt-4.1-mini"],
                      "the cached payload lost the classic row")
                read_cache.return_value = deepcopy(json.loads(json.dumps(payload)))

        response = client.get("/api/v2/bootstrap")
        check(response.status_code == 200, "/api/v2/bootstrap: " + response.get_data(as_text=True)[-800:])
        models = response.get_json()["catalogs"]["models"]
        check([row["deployment_name"] for row in models] == ["gpt-4.1-mini"], f"V2 models: {models}")
        check("private-classic-test-key" not in response.get_data(as_text=True), "raw settings reached V2")

    # The request the pickers now send: a deployment with no connection identity. The
    # connection resolver hands it to the classic path rather than rejecting it...
    check(chats.resolve_streaming_multi_endpoint_gpt_config(
        settings, {"model_deployment": "gpt-4.1-mini", "model_scope_type": "global", "model_scope_id": "global"},
        "classic-user",
    ) is None, "a deployment-only selection did not reach the classic path")
    # ...whereas the old classic client's model id without an endpoint is refused.
    try:
        chats.resolve_streaming_multi_endpoint_gpt_config(
            settings, {"model_deployment": "gpt-4.1-mini", "model_id": "gpt-4.1-mini"}, "classic-user",
        )
    except ValueError:
        pass
    else:
        raise AssertionError("a model id without an endpoint was accepted")
    check(not environment.network_attempts, "page bootstrap attempted external I/O")
print("PASS: classic picker")
'''


def test_classic_row_reaches_both_pickers_through_the_app():
    """The real routes render the classic row, through a cold and a warm cache."""
    print("Testing the classic page and V2 bootstrap...")
    result = subprocess.run(
        [sys.executable, "-B", "-c", APP_PROBE, str(APP), str(TESTS)],
        capture_output=True, text=True, timeout=600, check=False,
    )
    assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-6000:]
    assert "PASS: classic picker" in result.stdout
    print("Test passed!")


if __name__ == "__main__":
    tests = [
        test_classic_rows_fill_an_empty_connection_catalog,
        test_a_chat_connection_replaces_the_classic_rows,
        test_switch_off_keeps_the_classic_catalog_unchanged,
        test_capability_filter_applies_to_classic_rows,
        test_classic_row_replays_by_deployment,
        test_classic_client_sends_the_deployment_without_a_model_id,
        test_classic_row_reaches_both_pickers_through_the_app,
    ]
    results = []
    for test in tests:
        try:
            test()
            results.append(True)
        except Exception as error:
            print(f"Test failed: {error}")
            import traceback
            traceback.print_exc()
            results.append(False)
    sys.exit(0 if all(results) else 1)
