#!/usr/bin/env python3
# test_inline_map_editor.py
"""
Functional test for editing a map inside an answer.
Version: 1.0.439
Implemented in: 1.0.439

This test ensures that a described change becomes a new version of the answer's map without touching the answer's own
record or adding a message, that every reader of the conversation gets the version that is kept, that going back keeps
every version, that a position still needs a source, that two people editing at once never lose a version, that a request
sent again changes the map once, and that only people who may take part in the conversation can edit. The model's replies
are scripted; the routes, the stored records and the Ask AI loop are the real ones.
"""

import contextlib
import copy
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import CosmosAccessConditionFailedError, CosmosResourceExistsError, CosmosResourceNotFoundError
from flask import Blueprint, Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support.shared_map_harness import APP_DIR, STATE, _stub, reset_state, shared_map_modules  # noqa: E402

CONVERSATION, SHARED = "conv-1", "shared-1"
MAP = "msg-1_artifact_1"
TEMPLATE = "/api/azure-maps/tile?token=secret-token&api-version=1&tilesetId=microsoft.base.road&zoom={z}&x={x}&y={y}&tileSize=256"
LOADED = ("inline_map_payload", "functions_message_artifacts", "functions_inline_map_history", "route_backend_inline_maps")


class Container:
    """A Cosmos container of messages, with ETags and the one prefix query the store sends.

    Writes answer with the installed SDK's own response type, as the real container does. Query rows are plain.
    """

    def __init__(self):
        self.rows, self._etag, self.before_replace = {}, 0, None

    def _save(self, body):
        self._etag += 1
        self.rows[body["id"]] = {**copy.deepcopy(body), "_etag": f"e{self._etag}"}
        return CosmosDict(copy.deepcopy(self.rows[body["id"]]), response_headers={})

    def query_items(self, query, parameters, partition_key):
        assert "STARTSWITH(c.id, @artifact_id)" in query
        prefix = next(item["value"] for item in parameters if item["name"] == "@artifact_id")
        return [copy.deepcopy(row) for row in self.rows.values() if row["conversation_id"] == partition_key and row["id"].startswith(prefix)]

    def create_item(self, body):
        if body["id"] in self.rows:
            raise CosmosResourceExistsError(status_code=409, message="Exists")
        return self._save(body)

    def replace_item(self, item, body, etag, match_condition):
        if self.before_replace:
            hook, self.before_replace = self.before_replace, None
            hook()
        if self.rows[item]["_etag"] != etag:
            raise CosmosAccessConditionFailedError(status_code=412, message="Changed")
        return self._save(body)

    def delete_item(self, item, partition_key):
        if item not in self.rows:
            raise CosmosResourceNotFoundError(status_code=404, message="Not found")
        del self.rows[item]


def map_payload():
    return {
        "title": "Harbour", "summary": "Where things are", "tileset_id": "microsoft.base.road", "tile_url_template": TEMPLATE,
        "tile_attribution": "Azure Maps", "view": {"center": [-122.3, 47.6], "zoom": 10, "max_zoom": 15, "fit_to_features": False},
        "markers": [
            {"id": "marker-1", "label": "Pier", "description": "", "latitude": 47.605, "longitude": -122.345, "color": "#0d6efd", "icon_name": ""},
            {"id": "marker-2", "label": "Lighthouse", "description": "Built 1881", "latitude": 47.62, "longitude": -122.36, "color": "#0d6efd", "icon_name": ""},
        ],
        "paths": [], "areas": [], "source_action_name": "maps",
    }


class Editor:
    def __init__(self, modules, client, messages, shared_messages):
        self.modules, self.client, self.messages, self.shared_messages = modules, client, messages, shared_messages
        self.replies, self.asked, self.events = [], [], []

    def _url(self, action, conversation, artifact):
        return f"/api/conversation/{conversation}/map/{artifact}/{action}"

    def ask(self, instruction, *replies, conversation=CONVERSATION, artifact=MAP, **body):
        self.replies = list(replies)
        return self.client.post(self._url("assist", conversation, artifact), json={"instruction": instruction, **body})

    def answer(self, instruction, *replies, **options):
        response = self.ask(instruction, *replies, **options)
        assert response.status_code == 200, response.get_json()
        return response.get_json()

    def restore(self, revision_id, conversation=CONVERSATION, artifact=MAP):
        return self.client.post(self._url("restore", conversation, artifact), json={"revision_id": revision_id})

    def history(self, conversation=CONVERSATION, artifact=MAP):
        response = self.client.get(self._url("history", conversation, artifact))
        assert response.status_code == 200, response.get_json()
        return response.get_json()

    def shown(self, container=None):
        """The map as any reader of the conversation gets it."""
        artifacts = self.modules["functions_message_artifacts"]
        payloads = artifacts.build_message_artifact_payload_map(list((container or self.messages).rows.values()))
        [message] = artifacts.hydrate_agent_citations_from_artifacts([{"id": "msg-1", "agent_citations": [{"artifact_id": MAP}]}], payloads)
        assert not [key for key in payloads if "_map_" in key], "a version's own record is never handed out"
        result = message["agent_citations"][0]["function_result"]
        return result, result["map_payload"]


def _undecorated(function):
    return function


@contextlib.contextmanager
def editor():
    reset_state()
    STATE["signed_in"] = "user-1"
    STATE["settings"].update(enable_map_ask_ai=True, enable_shared_map_server=False)
    messages, shared_messages = Container(), Container()
    conversations = {CONVERSATION: {"id": CONVERSATION, "user_id": "user-1"}}
    shared = {SHARED: {"id": SHARED, "source_conversation_id": "", "people": ["user-1", "user-2"]}}

    def read_conversation(item, partition_key):
        if item not in conversations:
            raise CosmosResourceNotFoundError(status_code=404, message="Not found")
        return CosmosDict(dict(conversations[item]), response_headers={})

    def read_shared(conversation_id):
        if conversation_id not in shared:
            raise CosmosResourceNotFoundError(status_code=404, message="Not found")
        return shared[conversation_id]

    def participate(user_id, conversation):
        if user_id not in conversation["people"]:
            raise PermissionError("not a participant")

    with shared_map_modules() as base:
        here = Editor({}, None, messages, shared_messages)
        extra = {
            "config": _stub(
                "config", cosmos_messages_container=messages, cosmos_collaboration_messages_container=shared_messages,
                cosmos_conversations_container=SimpleNamespace(read_item=read_conversation),
            ),
            "functions_azure_maps": _stub("functions_azure_maps", refresh_azure_maps_citation_payload=lambda citation: citation),
            "collaboration_models": _stub("collaboration_models", is_shared_conversation_backing=lambda conversation: False),
            "functions_collaboration": _stub(
                "functions_collaboration", get_collaboration_conversation=read_shared,
                assert_user_can_participate_in_collaboration_conversation=participate,
                publish_collaboration_event=lambda conversation_id, event: here.events.append((conversation_id, event)),
            ),
            "functions_authentication": _stub(
                "functions_authentication", get_current_user_id=lambda: STATE["signed_in"],
                get_current_user_info=lambda: {"displayName": f"Name of {STATE['signed_in']}"},
                login_required=_undecorated, user_required=_undecorated,
            ),
            "swagger_wrapper": _stub("swagger_wrapper", get_auth_security=lambda: [], swagger_route=lambda **kwargs: _undecorated),
        }

        def create(*, model, messages, **_parameters):
            here.asked.append(copy.deepcopy(messages))
            return SimpleNamespace(usage=None, choices=[SimpleNamespace(
                finish_reason="stop", message=SimpleNamespace(content=json.dumps(here.replies.pop(0))),
            )])

        binding = SimpleNamespace(
            client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
            deployment="test-model", provider="aoai", source="default", model_metadata={}, close=lambda: None,
        )
        base.functions_map_assist.resolve_assist_model = lambda settings, **kwargs: binding
        saved = {name: sys.modules.get(name) for name in (*extra, *LOADED)}
        sys.modules.update(extra)
        try:
            for name in LOADED:
                spec = importlib.util.spec_from_file_location(name, APP_DIR / f"{name}.py")
                module = importlib.util.module_from_spec(spec)
                sys.modules[name] = module
                spec.loader.exec_module(module)
                here.modules[name] = module
            blueprint = Blueprint("inline_maps", __name__)
            here.modules["route_backend_inline_maps"].register_route_backend_inline_maps(blueprint)
            app = Flask(__name__)
            app.register_blueprint(blueprint)
            here.client = app.test_client()
            for container, conversation in ((messages, CONVERSATION), (shared_messages, SHARED)):
                citations = [
                    {"function_name": "create_map_visualization", "function_result": {
                        "success": True, "render_type": "azure_maps_openlayers", "summary": "Two markers", "map_payload": map_payload(),
                    }},
                    {"function_name": "search", "function_result": "not a map"},
                ]
                _compact, documents = here.modules["functions_message_artifacts"].build_agent_citation_artifact_documents(
                    conversation, "msg-1", citations, "2026-12-20T10:00:00Z",
                )
                for document in documents:
                    container.create_item(document)
            yield here
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module


def change(*operations, reply="Done."):
    return {"operations": list(operations), "reply": reply}


def rename(feature_id, label):
    return change({"type": "update_feature", "feature_id": feature_id, "changes": {"label": label}})


def labels(payload):
    return [item["label"] for name in ("markers", "paths", "areas") for item in payload[name]]


def test_a_change_is_a_new_version_and_the_answer_keeps_its_own():
    with editor() as here:
        made_with = copy.deepcopy(here.messages.rows[MAP])
        answer = here.answer(
            "Rename the pier and draw a line to the lighthouse",
            change(
                {"type": "update_feature", "feature_id": "F-0001", "changes": {"label": "Pier 9", "style": {"color": "#d63384"}}},
                {"type": "add_feature", "label": "Crossing", "style": {"line_width": 6}, "position": {"type": "points", "shape": "path", "of": [
                    {"type": "feature", "feature_id": "F-0001"}, {"type": "feature", "feature_id": "F-0002"},
                ]}},
            ),
        )
        assert answer["summary"] == "Added 1 feature, changed 1 feature."
        result, payload = here.shown()
        assert labels(payload) == ["Pier 9", "Lighthouse", "Crossing"] and "3 features" in result["summary"]
        assert payload["markers"][0]["color"] == "#d63384"
        assert (payload["paths"][0]["coordinates"], payload["paths"][0]["line_width"]) == ([[-122.345, 47.605], [-122.36, 47.62]], 6)
        assert payload["view"]["fit_to_features"] is True, "a new place outside a fixed view would never be seen"
        assert payload["tile_url_template"] == TEMPLATE and payload["source_action_name"] == "maps"

        assert here.messages.rows[MAP] == made_with, "the answer's own record is never rewritten"
        added = [row for key, row in here.messages.rows.items() if "_map_" in key]
        assert added and all(row["role"].startswith("assistant_artifact") for row in added), "nothing here is a message"
        assert "secret-token" not in json.dumps(added), "a version never keeps the tile sign-in"
        history = here.history()
        assert [item["origin"] for item in history["revisions"]] == ["original", "ai"]
        assert history["revisions"][1]["note"] == "Rename the pier and draw a line to the lighthouse"
        assert history["revisions"][1]["author_name"] == "Name of user-1" and history["can_ask"] is True
        assert "request_id" not in history["revisions"][1] and "author_id" not in history["revisions"][1]


def test_going_back_keeps_every_version():
    with editor() as here:
        here.answer("Rename", rename("F-0001", "Pier 9"))
        here.answer("Remove the lighthouse", change({"type": "retract_feature", "feature_id": "F-0002", "reason": "Not needed"}))
        first, second = [item["id"] for item in here.history()["revisions"][1:]]
        assert here.restore(first).get_json()["current"] == first
        assert labels(here.shown()[1]) == ["Pier 9", "Lighthouse"]
        assert here.restore("").status_code == 200
        assert labels(here.shown()[1]) == ["Pier", "Lighthouse"]
        # A change builds on the version that is kept, and the ones after it stay in the list.
        here.answer("Rename", rename("F-0002", "Beacon"))
        assert labels(here.shown()[1]) == ["Pier", "Beacon"]
        assert here.restore(second).status_code == 200 and labels(here.shown()[1]) == ["Pier 9"]
        assert len(here.history()["revisions"]) == 4
        assert here.restore("msg-1_artifact_1_map_unknown").status_code == 404
        assert here.client.post(here._url("restore", CONVERSATION, MAP), json={}).status_code == 400


def test_the_oldest_edits_go_first_and_the_original_never():
    with editor() as here:
        for number in range(25):
            here.answer("Rename", rename("F-0001", f"Pier {number}"))
        history = here.history()["revisions"]
        assert len(history) == 20 and history[0]["origin"] == "original"
        kept = {item["id"] for item in history[1:]}
        stored = {key for key in here.messages.rows if "_map_" in key and not key.endswith("_map_history")}
        assert stored == kept, "a version that dropped off the list is removed"
        assert here.restore("").status_code == 200 and labels(here.shown()[1]) == ["Pier", "Lighthouse"]


@pytest.mark.parametrize("operation, code", [
    ({"type": "add_feature", "label": "X", "geometry": {"type": "Point", "coordinates": [0, 0]}}, "unknown_field"),
    ({"type": "add_feature", "label": "X", "position": {"type": "typed", "longitude": 1, "latitude": 2}}, "no_coordinate_source"),
    ({"type": "start_phase", "name": "Next"}, "not_available"),
    ({"type": "set_layer_opacity", "layer_id": "L-0001", "opacity": 1}, "not_available"),
    ({"type": "set_basemap", "basemap": "none"}, "not_available"),
    ({"type": "retract_feature", "feature_id": "F-0009", "reason": "x"}, "not_on_map"),
    ({"type": "update_feature", "feature_id": "F-0001", "changes": {"style": {"line_width": 3}}}, "invalid_value"),
])
def test_what_a_map_in_an_answer_refuses(operation, code):
    with editor() as here:
        before = copy.deepcopy(here.messages.rows)
        answer = here.answer("Do it", *[change(operation)] * 3)
        assert answer["version"] is None and answer["refused"]
        assert json.loads(here.asked[-1][-1]["content"].split("\n", 1)[1])[0]["code"] == code
        assert here.messages.rows == before


def test_a_map_is_never_left_empty():
    with editor() as here:
        both = change(*[{"type": "retract_feature", "feature_id": f"F-000{n}", "reason": "x"} for n in (1, 2)])
        assert here.answer("Remove everything", both, both, both)["version"] is None
        assert labels(here.shown()[1]) == ["Pier", "Lighthouse"]


def test_an_edit_keeps_the_imagery_and_imagery_alone_is_enough():
    with editor() as here:
        apply_operations = here.modules["inline_map_payload"].apply_operations
        layers = [{"id": "L-0001", "title": "24 Aug 2026", "tile_token": "sealed"}]
        payload = {**map_payload(), "layers": layers}
        gone = [{"type": "retract_feature", "feature_id": f"F-000{n}", "reason": "x"} for n in (1, 2)]
        changed, done, findings = apply_operations(payload, gone)
        assert findings == [] and changed["layers"] == layers and len(done["retracted"]) == 2
        changed, _done, findings = apply_operations(changed, [{"type": "set_basemap", "basemap": "microsoft.imagery"}])
        assert findings == [] and changed["layers"] == layers and changed["tileset_id"] == "microsoft.imagery"


def test_a_question_and_a_new_basemap():
    with editor() as here:
        assert here.answer("What is this?", {"reply": "Two places."})["version"] is None
        assert here.history()["current"] == "" and not [key for key in here.messages.rows if "_map_" in key]
        assert "no phases, an imagery layer on it can't be read or changed" in here.asked[0][1]["content"]
        here.answer("Use satellite", change({"type": "set_basemap", "basemap": "microsoft.imagery"}))
        template = here.shown()[1]["tile_url_template"]
        assert "tilesetId=microsoft.imagery" in template and "token=secret-token" in template and "zoom={z}&x={x}&y={y}" in template


def test_two_people_at_once_never_lose_a_version():
    with editor() as here:
        here.answer("Rename", rename("F-0001", "Pier 9"))
        store = here.modules["functions_inline_map_history"]

        def somebody_else():
            other = store.InlineMapHistory(here.messages, CONVERSATION, MAP)
            other.load()
            store.InlineMapClient(other, "Other").apply_operations(
                SimpleNamespace(user_id="user-2"), MAP, [{"type": "update_feature", "feature_id": "F-0002", "changes": {"label": "Beacon"}}],
            )

        here.messages.before_replace = somebody_else
        here.answer("Rename again", rename("F-0001", "Pier 10"))
        assert labels(here.shown()[1]) == ["Pier 10", "Beacon"]
        assert [item["author_name"] for item in here.history()["revisions"]] == ["", "Name of user-1", "Other", "Name of user-1"]
        stored = [key for key in here.messages.rows if "_map_" in key and not key.endswith("_map_history")]
        assert len(stored) == 3, "the attempt that lost leaves nothing behind"


def test_a_request_sent_again_changes_the_map_once():
    with editor() as here:
        here.answer("Rename", rename("F-0001", "Pier 9"), submission_id="ask-1")
        again = here.answer("Rename", submission_id="ask-1")
        assert again["summary"] == "Changed 1 feature." and len(here.history()["revisions"]) == 2


def test_who_can_edit():
    with editor() as here:
        STATE["signed_in"] = "user-2"
        for response in (here.ask("x"), here.restore(""), here.client.get(here._url("history", CONVERSATION, MAP))):
            assert (response.status_code, response.get_json()["error_code"]) == (404, "not_found")
        # Someone who takes part in a shared conversation can, and the others are told.
        here.answer("Rename", rename("F-0001", "Pier 9"), conversation=SHARED)
        assert labels(here.shown(here.shared_messages)[1]) == ["Pier 9", "Lighthouse"]
        [(conversation, event)] = here.events
        assert (conversation, event["event_type"]) == (SHARED, "collaboration.message.map_revised")
        assert event["payload"] == {"artifact_id": MAP, "updated_by_user_id": "user-2"}
        assert labels(here.shown()[1]) == ["Pier", "Lighthouse"], "the other conversation's map is another map"
        STATE["signed_in"] = "user-3"
        assert here.ask("x", conversation=SHARED).status_code == 404

        STATE["signed_in"] = "user-1"
        for artifact in ("msg-1_artifact_2", "msg-1_artifact_9", "msg-1_artifact", "../x"):
            assert here.client.get(here._url("history", CONVERSATION, artifact)).status_code == 404, artifact
        STATE["settings"]["enable_map_ask_ai"] = False
        assert here.ask("x").status_code == 404 and here.history()["can_ask"] is False


def test_carrying_an_answer_on_takes_the_kept_map():
    with editor() as here:
        here.answer("Rename", rename("F-0001", "Pier 9"))
        artifacts = here.modules["functions_message_artifacts"]

        class Reader:
            def query_items(self, **_kwargs):
                return list(here.messages.rows.values())

        message = {"id": "msg-1", "conversation_id": CONVERSATION, "agent_citations": [{"artifact_id": MAP}]}
        [citation] = artifacts.hydrate_stored_message_agent_citations(Reader(), message)
        assert labels(citation["function_result"]["map_payload"]) == ["Pier 9", "Lighthouse"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
