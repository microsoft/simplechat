#!/usr/bin/env python3
# test_saved_block_routes.py
"""
Functional test for the requests behind saved charts, diagrams and images.
Version: 1.0.474
Implemented in: 1.0.408

This test ensures that a participant can read the history of a chart through the reply that shows it and
of nothing else, that a reply says when it is the saved item itself, that a change made from Documents
follows the same access and conflict rules as one made in a conversation, and that a failure says nothing
about its cause.
"""

import importlib.util
import json
import sys
import types

import pytest
from flask import Flask

from test_support.saved_blocks_harness import APP, CHART, World, picture, saved_block_modules


NEW = json.dumps({**json.loads(CHART), "title": "Revised"})


def stub(name, **attributes):
    module = types.ModuleType(name)
    module.__dict__.update(attributes)
    return module


class BlockAssistError(Exception):
    code, http_status = "model_unavailable", 502


@pytest.fixture
def world():
    world = World()
    for name in ("avery", "blake", "casey"):
        world.user(name)
    world.conversation("c1", "avery")
    world.reply("c1")
    world.share("s1", "c1", "avery", ["avery", "blake"])
    return world


@pytest.fixture
def api(world, monkeypatch):
    """The real routes over the in-memory containers, called as a named person."""
    signed_in = {}
    passed = lambda function: function
    with saved_block_modules(world) as modules:
        for module in (
            stub(
                "functions_authentication", login_required=passed, user_required=passed,
                get_current_user_id=lambda: signed_in["user"], get_current_user_info=lambda: {"displayName": signed_in["user"].title()},
            ),
            stub(
                "functions_block_revision_assist", BlockAssistError=BlockAssistError,
                assist_reader_message=lambda code, kind: "The model is not available.", normalize_instruction=lambda value: value,
                request_block_edit=lambda *_args, **_options: {"source": NEW},
            ),
            stub("functions_model_connection_requests", read_model_selection=lambda _body: None),
            stub("swagger_wrapper", get_auth_security=lambda: [], swagger_route=lambda **_options: passed),
        ):
            monkeypatch.setitem(sys.modules, module.__name__, module)
        spec = importlib.util.spec_from_file_location("route_backend_saved_blocks", APP / "route_backend_saved_blocks.py")
        routes = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(routes)
        app = Flask(__name__)
        routes.register_route_backend_saved_blocks(app)
        client = app.test_client()

        def call(user, method, path, values=None):
            signed_in["user"] = user
            if method == "GET":
                answer = client.get(path, query_string=values)
            else:
                answer = client.post(path, json=values)
            return answer.status_code, answer.get_json()

        def image(user, document_id, values=None):
            signed_in["user"] = user
            return client.get(f"/api/saved-blocks/{document_id}/image", query_string=values)

        call.image, call.modules, call.world = image, modules, world
        call.fingerprint = modules.message_block_revisions.fingerprint_source
        yield call


def named(api, conversation="c1", message="reply-1", **extra):
    return {
        "conversation_id": conversation, "message_id": message, "block_kind": "simplechart", "block_index": 0,
        "source_hash": api.fingerprint(CHART), **extra,
    }


@pytest.fixture
def item(api):
    status, saved = api("avery", "POST", "/api/saved-blocks", named(api))
    assert status == 200 and saved["state"] == "saved"
    return saved["document_id"]


def test_a_participant_reads_the_history_through_the_reply_that_shows_it(api, item):
    through = named(api, "s1", "shared-reply-1", shared="true")
    status, view = api("blake", "GET", f"/api/saved-blocks/{item}", through)
    assert status == 200 and view["original_source"] == CHART
    assert view["block_revisions"]["simplechart"]["0"]["revisions"][0]["source"] == CHART


def test_an_item_the_conversation_does_not_show_stays_closed(api, world, item):
    # The participant can open the conversation, but none of these requests names this item's own reply.
    world.reply("c1", "reply-2")
    unsaved = named(api, "c1", "reply-2")
    for values in (None, {"conversation_id": "s1", "shared": "true"}, unsaved):
        status, answer = api("blake", "GET", f"/api/saved-blocks/{item}", values)
        assert status in (403, 404) and "block_revisions" not in answer, values
    assert api("casey", "GET", f"/api/saved-blocks/{item}", named(api))[0] == 403


def test_a_reply_says_when_it_is_the_item_itself(api, world, item):
    asked = {"conversation_id": "c1", "blocks": [named(api)]}
    state = api("avery", "POST", "/api/saved-blocks/state", asked)[1]["blocks"][0]
    assert state["state"] == "saved" and state["live_item_id"] == item
    # A participant's own save is a copy, so the reply they save from isn't that copy.
    world.conversation("c2", "avery")
    world.reply("c2", "reply-9")
    world.share("s2", "c2", "avery", ["avery", "blake"])
    copied = api("blake", "POST", "/api/saved-blocks", named(api, "s2", "shared-reply-9", shared=True))[1]
    assert copied["state"] == "saved" and "live_item_id" not in copied


def test_a_change_from_documents_shows_in_the_conversation(api, item):
    status, view = api("avery", "POST", f"/api/saved-blocks/{item}/revision", {
        "workspace": "personal", "source": NEW, "expected_version": 1,
    })
    entry = view["block_revisions"]["simplechart"]["0"]
    assert status == 200 and entry["artifact"]["version"] == 2 and entry["revisions"][-1]["author_name"] == "Avery"
    seen = api("blake", "GET", f"/api/saved-blocks/{item}", named(api, "s1", "shared-reply-1", shared="true"))[1]
    assert seen["block_revisions"]["simplechart"]["0"]["revisions"][-1]["source"] == NEW

    status, view = api("avery", "POST", f"/api/saved-blocks/{item}/current", {
        "workspace": "personal", "revision_id": entry["revisions"][0]["id"], "expected_version": 2,
    })
    assert status == 200 and view["block_revisions"]["simplechart"]["0"]["current"] == 0


@pytest.mark.parametrize("action", ["revision", "current", "assist"])
def test_every_change_must_be_made_on_the_newest_version(api, item, action):
    body = {"workspace": "personal", "source": NEW, "instruction": "Make it a line chart."}
    assert api("avery", "POST", f"/api/saved-blocks/{item}/revision", {**body, "expected_version": 1})[0] == 200
    status, answer = api("avery", "POST", f"/api/saved-blocks/{item}/{action}", {**body, "expected_version": 1})
    assert status == 409 and answer["code"] == "saved_item_changed"
    assert answer["block_revisions"]["simplechart"]["0"]["artifact"]["version"] == 2


@pytest.mark.parametrize("action", ["revision", "current", "assist"])
def test_someone_it_is_shared_with_cannot_change_it(api, world, item, action):
    world.documents.upsert_item({**world.documents.one(item), "shared_user_ids": ["casey,approved"]})
    assert api("casey", "GET", f"/api/saved-blocks/{item}", {"workspace": "personal"})[0] == 200
    status, _answer = api("casey", "POST", f"/api/saved-blocks/{item}/{action}", {
        "workspace": "personal", "source": NEW, "instruction": "Change it.", "expected_version": 1,
    })
    assert status == 403
    assert api("avery", "GET", f"/api/saved-blocks/{item}", {"workspace": "personal"})[1][
        "block_revisions"]["simplechart"]["0"]["artifact"]["version"] == 1


def test_a_failure_says_nothing_about_its_cause(api, world, item, monkeypatch):
    def fail(*_args, **_options):
        raise RuntimeError("AccountKey=not-for-readers")

    monkeypatch.setattr(world.content, "read_item", fail)
    status, answer = api("avery", "GET", f"/api/saved-blocks/{item}", {"workspace": "personal"})
    assert status >= 500 and "AccountKey" not in json.dumps(answer) and "AccountKey" not in str(world.logs)


def test_a_version_that_cannot_be_stored_says_why(api, item):
    status, answer = api("avery", "POST", f"/api/saved-blocks/{item}/revision", {
        "workspace": "personal", "source": "", "expected_version": 1,
    })
    assert status == 400 and answer["error"] and "completed" not in answer["error"]


@pytest.mark.parametrize("body", [None, [], "text"])
def test_a_request_without_an_object_is_refused(api, body):
    assert api("avery", "POST", "/api/saved-blocks", body)[0] == 400


# --- Images ---------------------------------------------------------------------------------------


IMAGE = {"conversation_id": "c1", "message_id": "c1_image_1_1", "block_kind": "image", "block_index": 0, "source_hash": "image"}


@pytest.fixture
def image_item(api, world, monkeypatch):
    world.settings["enable_image_generation"] = True
    world.image("c1")
    capability = {
        "enabled": True, "editing": True, "masking": True, "input_formats": ["image/png"], "max_reference_images": 1,
        "sizes": [], "qualities": [], "backgrounds": [],
    }
    monkeypatch.setattr(api.modules.image_edit, "resolve_image_edit_capability", lambda _settings: capability)
    monkeypatch.setattr(api.modules.image_edit, "request_image_edit", lambda *_args, **_options: {
        "bytes": picture("green"), "mime_type": "image/png", "width": 8, "height": 8, "method": "edit", "model": "m",
        "size": "", "quality": "", "background": "",
    })
    monkeypatch.setitem(sys.modules, "functions_image_instruction_options", stub(
        "functions_image_instruction_options", resolve_instruction_image_options=lambda *_args, explicit, **_options: explicit,
    ))
    status, saved = api("avery", "POST", "/api/saved-blocks", IMAGE)
    assert status == 200 and saved["state"] == "saved" and saved["live_item_id"] == saved["document_id"]
    return saved["document_id"]


def test_an_image_is_opened_changed_and_restored_from_documents(api, image_item):
    status, view = api("avery", "GET", f"/api/saved-blocks/{image_item}", {"workspace": "personal"})
    assert status == 200 and view["block_kind"] == "image" and view["title"] == "A red lighthouse"
    first = view["image_revisions"]["revisions"][0]["id"]
    change = {"workspace": "personal", "instruction": "Greener", "expected_version": 1}
    status, view = api("avery", "POST", f"/api/saved-blocks/{image_item}/revision", change)
    assert status == 200 and view["image_revisions"]["artifact"]["version"] == 2
    assert view["image_revisions"]["revisions"][-1]["made_in"] == {"place": "documents"}
    assert "blob" not in json.dumps(view)
    status, conflict = api("avery", "POST", f"/api/saved-blocks/{image_item}/revision", change)
    assert status == 409 and conflict["code"] == "saved_item_changed" and conflict["image_revisions"]
    status, view = api("avery", "POST", f"/api/saved-blocks/{image_item}/current", {
        "workspace": "personal", "revision_id": first, "expected_version": 2,
    })
    assert status == 200 and view["image_revisions"]["current"] == 0


def test_an_images_file_goes_only_to_people_who_may_see_it(api, world, image_item):
    answer = api.image("avery", image_item, {"workspace": "personal"})
    assert answer.data == picture("red") and answer.mimetype == "image/png"
    assert answer.headers["Cache-Control"] == "private, no-store" and answer.headers["X-Content-Type-Options"] == "nosniff"
    saved = api.image("avery", image_item, {"download": "1"})
    assert "Content-Disposition" not in answer.headers
    assert "attachment" in saved.headers["Content-Disposition"] and "A red lighthouse.png" in saved.headers["Content-Disposition"]
    assert api.image("casey", image_item).status_code == 404
    world.documents.upsert_item({**world.documents.one(image_item), "shared_user_ids": ["casey,approved"]})
    assert api.image("casey", image_item).status_code == 200
    change = {"workspace": "personal", "instruction": "Greener", "expected_version": 1}
    answer = api("casey", "POST", f"/api/saved-blocks/{image_item}/revision", change)
    assert answer[0] == 403
    assert api.image("avery", "missing").status_code == 404


def test_a_stored_type_that_is_not_a_picture_is_never_sent(api):
    served = api.modules.saved_image_files.served_image_type
    assert [served(kind) for kind in ("image/webp", "IMAGE/JPEG", "text/html", "image/svg+xml", None)] == [
        "image/webp", "image/jpeg", "image/png", "image/png", "image/png",
    ]


def test_an_image_can_be_added_to_a_saved_one_as_its_newest_version(api, world, image_item):
    world.conversation("c2", "avery")
    world.image("c2", "c2_image_1_1", color="blue")
    status, answer = api("avery", "POST", "/api/saved-blocks", {
        **IMAGE, "conversation_id": "c2", "message_id": "c2_image_1_1", "as_version_of": image_item,
    })
    assert status == 200 and answer["document_id"] == image_item and len(world.documents.items) == 1
    assert api.image("avery", image_item).data == picture("blue")


def test_a_model_that_refuses_an_image_says_so_and_stores_nothing(api, world, image_item, monkeypatch):
    def refuse(*_args, **_options):
        raise api.modules.image_edit.ImageEditError("The model declined this request.", code="image_refused", status_code=502)

    monkeypatch.setattr(api.modules.image_edit, "request_image_edit", refuse)
    files = dict(world.files.files)
    status, answer = api("avery", "POST", f"/api/saved-blocks/{image_item}/revision", {
        "workspace": "personal", "instruction": "Greener", "expected_version": 1,
    })
    assert status >= 400 and answer["error"] and world.files.files == files


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
