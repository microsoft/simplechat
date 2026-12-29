#!/usr/bin/env python3
# test_classic_pages_without_geospatial.py
"""
Functional test for what the classic pages do with features that only the modern UI offers.
Version: 1.0.487
Implemented in: 1.0.487

This test ensures that the document lists leave saved maps, charts, diagrams and images out only for a caller
that asks, that every classic list asks, that a map file waiting for a coordinate system reads as stopped with
its reason, and that the classic Add to Workspace button still works against the current save route.
"""

import json
import logging
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Blueprint, Flask, g, jsonify, request

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_analysis_artifact_publication import publication  # noqa: E402,F401 - the shared publication fixture
from test_generated_file_workspace_saves import GROUP, saves  # noqa: E402,F401 - the real saves over its stores
from test_support.app_source import run_definitions  # noqa: E402
from test_support.workspace_artifacts import workspace_artifact_names  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "application" / "single_app"
JS = APP / "static" / "js"
USER = "person-1"


def unchanged(function):
    return function


def rows():
    owner = {"user_id": USER, "group_id": "group-1", "percentage_complete": 100}
    return [
        {**owner, "id": "report", "file_name": "report.pdf"},
        {**owner, "id": "map", "file_name": "Sites", "document_kind": "artifact", "artifact_type": "map"},
        {**owner, "id": "notes", "file_name": "notes.md"},
        {**owner, "id": "chart", "file_name": "Sales", "document_kind": "artifact", "artifact_type": "chart"},
        {**owner, "id": "sites", "file_name": "sites.geojson"},
    ]


# --- Saved items in the document lists --------------------------------------------------------------


class QueryRows:
    """The documents container as a query answers it: plain dictionaries decoded from JSON."""

    def query_items(self, query, **_options):
        return iter([0] if "COUNT(1)" in query else json.loads(json.dumps(rows())))


@pytest.fixture(params=["personal", "group"])
def list_scope(request):  # noqa: F811 - pytest's request, not Flask's
    return request.param


@pytest.fixture
def list_source():
    """Whether the document access index answers, as it does once it is built."""
    return SimpleNamespace(indexed=True)


@pytest.fixture
def document_list(list_scope, list_source):
    """One real list route over a fixed set of rows."""
    blueprint = Blueprint("lists", __name__)
    shared = {
        **workspace_artifact_names(),
        "bp": blueprint, "request": request, "jsonify": jsonify, "g": g, "logging": logging,
        "swagger_route": lambda **_kwargs: unchanged, "get_auth_security": lambda: [],
        "login_required": unchanged, "user_required": unchanged, "enabled_required": lambda _name: unchanged,
        "get_current_user_id": lambda: USER, "get_settings": lambda: {},
        "query_document_access_index_documents": lambda **_kwargs: {"success": list_source.indexed, "documents": rows()},
        "query_items_with_cosmos_diagnostics": lambda container, query, **_kwargs: (list(container.query_items(query)), {}),
        "select_current_documents": lambda documents: documents,
        "validate_document_access_index_shadow": lambda *_args, **_kwargs: None,
        "cosmos_user_documents_container": QueryRows(), "cosmos_group_documents_container": QueryRows(),
        "query_document_access_index_legacy_count": lambda **_kwargs: {"success": True, "legacy_count": 0},
        "is_document_access_shadow_validation_enabled": lambda: False,
        "sort_documents": lambda documents, **_kwargs: documents,
        "log_event": lambda *_args, **_kwargs: None, "debug_print": lambda *_args, **_kwargs: None,
        "log_route_exception": lambda name, error, *_args, **_kwargs: pytest.fail(f"{name} failed: {error!r}"),
    }
    if list_scope == "personal":
        run_definitions("route_backend_documents.py", set(), {
            **shared,
            "DOCUMENT_PLACE_FILTERS": {"all"}, "ALLOWED_DOCUMENT_SORT_FIELDS": {"_ts"},
            "DEFAULT_DOCUMENT_SORT_FIELD": "_ts", "DOCUMENT_ACCESS_SCOPE_PERSONAL": "personal",
            "origin_list_filter": lambda *_args, **_kwargs: None, "DocumentOriginFilterError": ValueError,
            "filter_documents_by_place": lambda documents, *_args: documents,
            "is_personal_workspace_file_download_enabled": lambda _settings: False,
        }, register="register_route_backend_documents", nested={"api_get_user_documents"})
        path = "/api/documents"
    else:
        run_definitions("route_backend_group_documents.py", set(), {
            **shared,
            "DOCUMENT_ACCESS_SCOPE_GROUP": "group", "_group_document_read_boundary": unchanged,
            "origin_filter_requested": lambda _args: False, "explicit_group_document_read_id": lambda _args: None,
            "_require_active_group_document_context": lambda *_args, **_kwargs: ("group-1", {}, "User", None),
            "require_group_document_read_context": lambda *_args: ({"id": "group-1"}, "User"),
            "GroupDocumentReadError": LookupError,
            "GROUP_DOCUMENT_DOWNLOAD_MANAGER_ROLES": (),
            "is_group_workspace_file_download_enabled": lambda *_args: False,
            "find_group_by_id": lambda _group_id: {"id": "group-1"},
        }, register="register_route_backend_group_documents", nested={"api_get_group_documents"})
        path = "/api/group_documents"
    app = Flask("lists")
    app.testing = True
    app.register_blueprint(blueprint)
    client = app.test_client()

    def read(**args):
        response = client.get(path, query_string=args)
        assert response.status_code == 200, response.get_data(as_text=True)
        body = response.get_json()
        return [document["id"] for document in body["documents"]], body["total_count"]

    return read


def test_a_classic_list_leaves_saved_items_out_and_pages_correctly(document_list):
    assert document_list(saved_items="exclude") == (["report", "notes", "sites"], 3)
    # The total and the pages describe the shorter list, so no page comes up short.
    assert document_list(saved_items="exclude", page_size=2) == (["report", "notes"], 3)
    assert document_list(saved_items="exclude", page_size=2, page=2) == (["sites"], 3)


@pytest.mark.parametrize("args", [{}, {"saved_items": ""}, {"saved_items": "include"}])
def test_every_other_caller_still_gets_saved_items(document_list, args):
    assert document_list(**args) == (["report", "map", "notes", "chart", "sites"], 5)


def test_a_list_read_from_the_documents_container_follows_the_same_rule(document_list, list_source):
    list_source.indexed = False
    assert document_list(saved_items="exclude") == (["report", "notes", "sites"], 3)
    assert document_list() == (["report", "map", "notes", "chart", "sites"], 5)


CLASSIC_LISTS = {
    JS / "workspace" / "workspace-documents.js": 1,
    JS / "workspace" / "workspace-tags.js": 5,
    JS / "chat" / "chat-documents.js": 2,
    APP / "templates" / "group_workspaces.html": 6,
}


@pytest.mark.parametrize("path", CLASSIC_LISTS, ids=lambda path: path.name)
def test_every_classic_document_list_asks_for_files_only(path):
    source = path.read_text(encoding="utf-8")
    requests = re.findall(r"fetch\((?:`|'|\")/api/(?:group_)?documents\?[^\n]*", source)
    assert len(requests) == CLASSIC_LISTS[path], requests
    for call in requests:
        # The main personal list builds its query beforehand.
        assert "saved_items=exclude" in call or "params.append('saved_items', 'exclude')" in source, call


# --- A map file that waits for a coordinate system -----------------------------------------------------


def test_a_waiting_map_file_reads_as_stopped_and_says_what_to_do():
    probe = """
        global.window = {};
        require(process.argv[1]);
        const status = window.DocumentStatus;
        console.log(JSON.stringify(JSON.parse(process.argv[2]).map((value) => [
            status.isStopped(value), status.stoppedLabel(value), status.stoppedText(value, "Error: "),
        ])));
    """
    statuses = ["Coordinate system needed", "Error: the file is damaged", "Processing complete", "Extracting text"]
    completed = subprocess.run(
        ["node", "-e", probe, str(JS / "document-status.js"), json.dumps(statuses)],
        check=True, capture_output=True, text=True, timeout=30,
    )
    waiting, failed, complete, working = json.loads(completed.stdout)
    assert waiting == [
        True, "Coordinate system needed",
        "This map file doesn't say which coordinate system it uses, so it can't be read yet. "
        "You can choose one in the modern UI.",
    ]
    assert failed == [True, "Error", "Error: Error: the file is damaged"]
    assert complete[0] is False and working[0] is False


@pytest.mark.parametrize("path", [
    JS / "workspace" / "workspace-documents.js", JS / "workspace" / "workspace-tags.js",
    JS / "public" / "public_workspace.js", JS / "chat" / "chat-messages.js", APP / "templates" / "group_workspaces.html",
], ids=lambda path: path.name)
def test_every_classic_status_check_stops_for_a_waiting_file(path):
    source = path.read_text(encoding="utf-8")
    assert "DocumentStatus.isStopped(" in source and "DocumentStatus.stoppedText(" in source
    # The chat page also asks whether an upload succeeded, which a file below 100 percent has not either way.
    allowed = 1 if path.name == "chat-messages.js" else 0
    assert source.count("DocumentStatus.isFailure(") == allowed, "a waiting file would be polled forever"


# --- The classic Add to Workspace button -----------------------------------------------------------------


def classic_payload(target):
    """The body the classic page builds, by running its own lines."""
    source = (JS / "chat" / "chat-messages.js").read_text(encoding="utf-8")
    start = source.index("const requestPayload = {", source.index("await chooseGeneratedArtifactPromotionTarget("))
    lines = source[start:source.index("const response = await fetch('/api/chat_artifacts/promote'", start)]
    script = (
        "const [normalizedConversationId, normalizedArtifactMessageId, target] = JSON.parse(process.argv[1]);"
        f"{lines}\nconsole.log(JSON.stringify(requestPayload));"
    )
    completed = subprocess.run(
        ["node", "-e", script, json.dumps(["conversation-1", "artifact-1", target])],
        check=True, capture_output=True, text=True, timeout=30,
    )
    return json.loads(completed.stdout)


@pytest.fixture
def promote(saves):  # noqa: F811
    blueprint = Blueprint("promotion", __name__)
    run_definitions("route_enhanced_citations.py", {
        "_normalize_generated_artifact_target_scope", "_resolve_generated_artifact_file_name",
    }, {
        "bp": blueprint, "request": request, "jsonify": jsonify, "os": __import__("os"),
        "swagger_route": lambda **_kwargs: unchanged, "get_auth_security": lambda: [],
        "login_required": unchanged, "user_required": unchanged,
        "get_current_user_id": lambda: "actor", "get_current_user_info": lambda: {"displayName": "Avery"},
        "_get_authorized_chat_artifact_message": lambda _user, _conversation, message_id: {
            "id": message_id, "filename": "report.md",
        },
        "authorize_generated_artifact_source": lambda *_args, **_kwargs: None, "authorize_analysis_artifact": None,
        "save_generated_file": saves.saves.save_generated_file,
        "log_event": lambda message, extra=None, **_kwargs: pytest.fail(f"{message}: {extra}"),
    }, register="register_enhanced_citations_routes", nested={"promote_chat_artifact_to_workspace"})
    app = Flask("promotion")
    app.register_blueprint(blueprint)
    return SimpleNamespace(client=app.test_client(), env=saves)


@pytest.mark.parametrize("scope,role,status", [
    ("personal", None, 200),
    ("group", "Owner", 200),  # Managers save to their group directly.
    ("group", "User", 202),  # Everyone else asks, and the button says the file waits for approval.
])
def test_the_classic_button_saves_through_the_current_route(promote, scope, role, status):
    target = {"workspace_scope": scope}
    if scope == "group":
        target["group_id"] = GROUP
        promote.env.state["group_role"] = role
    response = promote.client.post("/api/chat_artifacts/promote", json=classic_payload(target))
    body = response.get_json()
    assert response.status_code == status, body
    # The two fields the classic page reads from the answer.
    assert body["approval_required"] is (status == 202)
    assert body["workspace_scope"] == scope
    assert len(promote.env.destinations[scope].records) == 1


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
