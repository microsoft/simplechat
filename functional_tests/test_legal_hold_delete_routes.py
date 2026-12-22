#!/usr/bin/env python3
# test_legal_hold_delete_routes.py
"""
Functional test for the conversation and message delete routes under a legal hold.
Version: 1.0.357
Implemented in: 1.0.357

This test ensures that the real delete routes refuse a held conversation, one of its messages, and
a held conversation in a bulk delete, before anything is canceled, archived or removed, and that a
check that can't be completed refuses the delete too. It runs the real routes offline in a new
process with in-memory storage.
"""

import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROBE = r'''
from contextlib import ExitStack
from copy import deepcopy
from unittest.mock import patch
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from flask import Blueprint, Flask
from test_support.offline_bootstrap import offline_app_imports
from test_support.orchestration_results import ResultContainer

def check(condition, message):
    if not condition:
        raise AssertionError(message)

def container(partition):
    value = ResultContainer()
    value.partition_field = partition
    return value

with offline_app_imports(), ExitStack() as stack:
    import functions_authentication as auth
    import functions_legal_hold as legal_hold
    import route_backend_conversations as route

    messages, conversations = container("conversation_id"), container("id")
    archived, archived_conversations = container("conversation_id"), container("id")
    settings = {"enable_legal_hold": True}
    canceled = []
    broken = [False]

    def held_groups():
        if broken[0]:
            raise ConnectionError("AccountKey=secret")
        return {"case"}

    def message_query(*args, **kwargs):
        wanted = {p["name"]: p["value"] for p in kwargs.get("parameters", [])}.get("@message_id")
        return [deepcopy(row) for row in messages.items.values() if wanted in (None, row["id"])]

    class NoUse:
        def query_items(self, **kwargs):
            return iter(())

    import config
    for target, name, value in [
        (messages, "query_items", message_query),
        (config, "cosmos_workspace_conversation_usage_container", NoUse()),
        (legal_hold, "list_held_group_ids", held_groups),
        (legal_hold, "get_settings", lambda: settings),
        (route, "get_settings", lambda: settings),
        (route, "cosmos_messages_container", messages),
        (route, "cosmos_conversations_container", conversations),
        (route, "cosmos_archived_messages_container", archived),
        (route, "cosmos_archived_conversations_container", archived_conversations),
        (route, "cancel_m365_conversation_deliveries", canceled.append),
    ]:
        stack.enter_context(patch.object(target, name, value))
    conversations.create_item({"id": "held", "user_id": "owner", "group_id": "case"})
    messages.create_item({"id": "question", "conversation_id": "held", "role": "user",
                          "metadata": {"user_info": {"user_id": "owner"}}})
    before = deepcopy((conversations.items, messages.items))

    app = Flask("legal-hold-deletes")
    app.config.update(TESTING=True, SECRET_KEY="legal-hold-test-secret")
    blueprint = Blueprint("hold_conversations", __name__)
    blueprint.before_request(auth.user_required_blueprint())
    route.register_route_backend_conversations(blueprint)
    app.register_blueprint(blueprint)
    client = app.test_client()
    with client.session_transaction() as session:
        session["user"] = {"oid": "owner", "roles": ["Admin"]}

    for archiving in (False, True):
        settings["enable_conversation_archiving"] = archiving
        for broken[0], status, code in ((False, 409, "conversation_retained"), (True, 503, "conversation_retention_unavailable")):
            for path in ("/api/conversations/held", "/api/message/question"):
                answer = client.delete(path, json={})
                check((answer.status_code, answer.json["code"]) == (status, code), f"{path}: {answer.get_data(as_text=True)}")
                check("secret" not in answer.get_data(as_text=True), "A storage error must not be shown.")
            answer = client.post("/api/delete_multiple_conversations", json={"conversation_ids": ["held"]})
            check(answer.json["deleted_count"] == 0 and answer.json["failed_ids"] == ["held"], "A bulk delete must keep it.")
            check((answer.json["failures"][0]["code"], answer.json["failures"][0]["status_code"]) == (code, status), "It must say why.")
    check((conversations.items, messages.items) == before, "A refused delete must change nothing.")
    check(not archived.items and not archived_conversations.items and not canceled, "A refused delete must have no effect.")

    # A message whose conversation has no record is still checked, by its id.
    check(route._conversation_for_hold_check("gone") == {"id": "gone"}, "A missing conversation is checked by id.")
    check(route._conversation_for_hold_check("held")["group_id"] == "case", "The stored conversation is checked.")
    class Sdk:
        def read_item(self, item, partition_key):
            return CosmosDict({"id": item, "group_id": "case"}, response_headers={})
    with patch.object(route, "cosmos_conversations_container", Sdk()):
        check(legal_hold.conversation_is_held(route._conversation_for_hold_check("sdk"), {"case"}), "An SDK response is checked.")
    print("LEGAL_HOLD_DELETE_ROUTES_OK")
'''


def test_the_delete_routes_refuse_a_held_conversation_and_change_nothing():
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([
        str(ROOT / "application" / "single_app"), str(ROOT / "functional_tests"),
    ])}
    result = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "LEGAL_HOLD_DELETE_ROUTES_OK" in result.stdout


if __name__ == "__main__":
    test_the_delete_routes_refuse_a_held_conversation_and_change_nothing()
    print("Test passed!")
