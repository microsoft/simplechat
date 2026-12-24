#!/usr/bin/env python3
# test_map_citation_reader_tokens.py
"""
Functional test for the imagery on a saved map, read back through the conversation page's routes.
Version: 1.0.460
Implemented in: 1.0.460

This test runs the real page, message and citation routes over SDK-shaped storage. It ensures that a map saved
with a token issued to someone else comes back with one that works for the person reading it and for nobody
else, that reading changes nothing in storage, and that a person who may not read the conversation gets no map.
"""

import importlib
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Blueprint
from werkzeug.test import Client
from werkzeug.wrappers import Response

from test_orchestration_output_lifecycle import lifecycle, production_modules  # noqa: F401

CASES = Path(__file__).resolve().parent / "test_support" / "map_layer_contract_cases.json"
CONVERSATION = "conversation-1"
ARTIFACT = "artifact-map"


@pytest.fixture
def pages(lifecycle, monkeypatch):  # noqa: F811
    routes = importlib.import_module("route_frontend_conversations")
    authentication = importlib.import_module("functions_authentication")
    tokens = importlib.import_module("functions_map_layer_tokens")
    settings = importlib.import_module("functions_settings")
    hook = settings.platform_hook
    # A person's first request looks up their profile photo, which would leave this process.
    monkeypatch.setattr(settings, "platform_hook", lambda name: (lambda: None) if name == "get_user_profile_image" else hook(name))
    monkeypatch.setattr(routes, "cosmos_conversations_container", lifecycle.conversations)
    monkeypatch.setattr(routes, "cosmos_messages_container", lifecycle.messages)
    monkeypatch.setattr(routes, "render_template", lambda _page, **values: json.dumps(values["messages"]))
    app = lifecycle.app
    app.config.update(TESTING=True, SECRET_KEY="local-map-citation-test")
    blueprint = Blueprint("frontend_conversations", __name__)
    blueprint.before_request(authentication.user_required_blueprint())
    routes.register_route_frontend_conversations(blueprint)
    app.register_blueprint(blueprint)

    layer = deepcopy(json.loads(CASES.read_text(encoding="utf-8"))["accepted"][0])
    layer = layer.get("layer", layer)
    layer["tile_token"] = tokens.create_layer_tile_token(layer, "whoever-made-it", now=1000)
    citation = {
        "tool_name": "Maps", "function_name": "create_map_visualization", "success": True,
        "function_result": {
            "success": True, "render_type": "azure_maps_openlayers",
            "map_payload": {"title": "Harbor", "markers": [], "paths": [], "areas": [], "layers": [layer]},
        },
    }
    for message in (
        {"id": "answer-map", "role": "assistant", "content": "Here is the map.", "timestamp": "2026-12-23T10:00:00", "agent_citations": [citation]},
        {"id": ARTIFACT, "role": "assistant_artifact", "timestamp": "2026-12-23T10:00:01", "content": json.dumps({"citation": citation})},
    ):
        lifecycle.messages.upsert_item({"conversation_id": CONVERSATION, "metadata": {}, **message})

    def read(path, user="owner"):
        client = Client(app, Response)
        cookie = app.session_interface.get_signing_serializer(app).dumps({"user": {"oid": user, "roles": ["User"]}})
        client.set_cookie(app.config["SESSION_COOKIE_NAME"], cookie)
        return client.get(path)

    return SimpleNamespace(read=read, tokens=tokens, layer=layer, messages=lifecycle.messages)


def shown_layer(answer):
    """The layer in whichever shape the route answers with."""
    if isinstance(answer, dict) and "citation" in answer:
        citation = answer["citation"]
    else:
        messages = answer["messages"] if isinstance(answer, dict) else answer
        citation = next(item for item in messages if item["id"] == "answer-map")["agent_citations"][0]
    result = citation["function_result"]
    return (json.loads(result) if isinstance(result, str) else result)["map_payload"]["layers"][0]


PATHS = [
    f"/conversation/{CONVERSATION}", f"/conversation/{CONVERSATION}/messages",
    f"/api/conversation/{CONVERSATION}/agent-citation/{ARTIFACT}",
]


@pytest.mark.parametrize("path", PATHS)
def test_a_saved_map_comes_back_with_a_token_for_its_reader(pages, path):
    before = deepcopy(pages.messages.items)
    response = pages.read(path)
    assert response.status_code == 200, response.get_data(as_text=True)
    layer = shown_layer(json.loads(response.get_data(as_text=True)))
    assert layer["title"] == pages.layer["title"]
    assert pages.tokens.read_layer_tile_token(layer["tile_token"], "owner")["source"] == pages.layer["source"]
    with pytest.raises(pages.tokens.LayerTileError):
        pages.tokens.read_layer_tile_token(layer["tile_token"], "whoever-made-it")
    assert pages.messages.items == before


@pytest.mark.parametrize("path", PATHS)
def test_someone_who_may_not_read_the_conversation_gets_no_map(pages, path):
    response = pages.read(path, user="stranger")
    assert response.status_code == 403
    assert "tile_token" not in response.get_data(as_text=True)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
