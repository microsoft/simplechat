#!/usr/bin/env python3
# test_map_artifacts.py
"""
Functional test for shared maps as records in Documents.
Version: 1.0.368
Implemented in: 1.0.367

This test ensures that a shared map is listed in Documents when it is made, that only people who can
read the record can open the map through it and only its owners can change it, that a group's Owner and
Admins are told once, that a map selected as a source stays readable in the conversation after it is
deleted or no longer shared, that a duplicate is complete and independent, and that maps made before
this feature are listed once. The real map server engine answers every call, in memory.
"""

import contextlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support import map_server_harness as harness  # noqa: E402
from test_support.shared_map_harness import (  # noqa: E402
    DOCUMENTS, GROUP_CONVERSATION, PERSONAL_CONVERSATION, STATE, connect, map_action, points, reset_state,
    shared_map_modules,
)


@contextlib.contextmanager
def world():
    reset_state()
    with harness.make_client() as test_client, shared_map_modules() as modules:
        session = connect(modules, test_client)
        yield modules, session


def make_map(modules, session, *, group=False, user_id="user-1", title="Case 42", features=3):
    """A map made by an agent, and its documents record."""
    STATE["identity"] = (user_id, GROUP_CONVERSATION if group else PERSONAL_CONVERSATION)
    action = map_action(modules, session)
    opened = action.open_map(title=title, first_phase_name="Initial")
    assert opened["success"] is True, opened
    if features:
        assert action.add_to_map(features_json=json.dumps(points(features)))["success"] is True
    map_id = opened["shared_map"]["map_id"]
    return action, map_id, record_of(modules, map_id, group=group)


def record_of(modules, map_id, *, group=False):
    return DOCUMENTS["group" if group else "user"].records.get(modules.functions_map_artifacts.map_document_id(map_id))


def refused(modules, call, status, code=None):
    with pytest.raises(modules.functions_shared_maps.SharedMapError) as raised:
        call()
    assert raised.value.status == status, raised.value.message
    if code:
        assert raised.value.code == code
    return raised.value


# --- The record -----------------------------------------------------------------------------------


def test_a_new_map_is_listed_as_a_map_and_not_as_a_file():
    with world() as (modules, session):
        _action, map_id, record = make_map(modules, session)
        assert (record["document_kind"], record["artifact_type"], record["artifact_ref"]["map_id"]) == ("artifact", "map", map_id)
        assert (record["title"], record["user_id"], record["percentage_complete"]) == ("Case 42", "user-1", 100)
        assert record["tags"] == record["system_tags"] == ["map"]
        assert not {"blob_path", "blob_container", "file_size", "group_id"} & set(record)
        assert record["revision_family_id"] == record["id"] and record["is_current_version"] is True
        assert record["origin"]["conversation_id"] == PERSONAL_CONVERSATION
        # The writes after creation moved the record's version on, so the summary is due.
        assert record["artifact_version"] > record["artifact_indexed_version"] == 0
        assert {use[2] for use in STATE["uses"]} == {"edited"}


def test_a_title_that_looks_like_a_file_never_becomes_a_file_name():
    with world() as (modules, session):
        _action, _map_id, record = make_map(modules, session, title="survey.pdf", features=0)
        assert (record["title"], record["file_name"]) == ("survey.pdf", "survey.pdf (map)")


def test_creating_the_record_twice_keeps_the_first():
    with world() as (modules, session):
        _action, map_id, record = make_map(modules, session, features=0)
        artifacts = modules.functions_map_artifacts
        again = artifacts.build_map_record(map_id, "user:user-1", title="Other", version=9, user_id="user-1")
        assert again["id"] == record["id"]
        assert artifacts.save_new_map_record(again) is False
        assert record_of(modules, map_id)["title"] == "Case 42"


def test_a_record_that_cannot_be_saved_does_not_fail_the_map():
    with world() as (modules, session):
        def broken(body):
            raise RuntimeError("Cosmos is down")

        modules.functions_map_artifacts.save_new_map_record = broken
        action = map_action(modules, session)
        assert action.open_map(title="Still works")["success"] is True
        assert any("couldn't be listed" in message for message, _ in STATE["logs"])


def test_a_group_map_tells_the_owner_and_admins_once():
    with world() as (modules, session):
        _action, map_id, record = make_map(modules, session, group=True)
        assert record["group_id"] == "team-1"
        assert sorted(item["user_id"] for item in STATE["notifications"]) == ["admin-1", "owner-1"]
        assert {item["notification_type"] for item in STATE["notifications"]} == {"group_map_listed"}
        assert len({item["idempotency_key"] for item in STATE["notifications"]}) == 2
        assert all(record["id"] in item["link_url"] for item in STATE["notifications"])


# --- Who can open and change a map ----------------------------------------------------------------


def test_personal_access_follows_the_document():
    with world() as (modules, session):
        _action, map_id, record = make_map(modules, session)
        resolve = modules.functions_map_artifacts.resolve_map_access
        owner = resolve("user-1", map_id, document_id=record["id"], workspace="personal")
        assert (owner.via, owner.can_write, owner.actor.scope) == ("document", True, "user:user-1")

        stored = DOCUMENTS["user"].records[record["id"]]
        stored["shared_user_ids"] = ["user-2,approved", "user-3,not_approved"]
        shared = resolve("user-2", map_id, document_id=record["id"], workspace="personal")
        assert (shared.via, shared.can_write, shared.owner_scope) == ("share", False, "user:user-1")
        client = modules.functions_map_artifacts.MapServerClient(
            {"url": STATE["settings"]["shared_map_server_url"], "audience": harness.AUDIENCE})
        assert len(client.snapshot(shared.actor, map_id)["markers"]) == 3

        for user_id in ("user-3", "user-9"):
            refused(modules, lambda: resolve(user_id, map_id, document_id=record["id"], workspace="personal"), 404)
        # A share that was removed closes the map at once.
        stored["shared_user_ids"] = []
        refused(modules, lambda: resolve("user-2", map_id, document_id=record["id"]), 404)


def test_a_document_opens_only_its_own_map_in_its_own_workspace():
    with world() as (modules, session):
        _action, map_id, record = make_map(modules, session)
        resolve = modules.functions_map_artifacts.resolve_map_access
        refused(modules, lambda: resolve("user-1", "map-" + "0" * 20, document_id=record["id"]), 404)
        refused(modules, lambda: resolve("user-1", map_id, document_id=record["id"], workspace="group:team-1"), 404)
        DOCUMENTS["user"].create_item({"id": "file-1", "user_id": "user-1", "file_name": "a.pdf", "artifact_ref": {"map_id": map_id}})
        refused(modules, lambda: resolve("user-1", map_id, document_id="file-1"), 404)
        STATE["settings"]["enable_user_workspace"] = False
        refused(modules, lambda: resolve("user-1", map_id, document_id=record["id"]), 404)


def test_group_access_follows_the_role_and_the_share():
    with world() as (modules, session):
        _action, map_id, record = make_map(modules, session, group=True)
        STATE["roles"].update({("team-2", "user-5"): "Owner", ("team-2", "user-1"): "User"})
        resolve = modules.functions_map_artifacts.resolve_map_access
        manager = resolve("user-1", map_id, document_id=record["id"], workspace="group:team-1")
        member = resolve("user-2", map_id, document_id=record["id"], workspace="group:team-1")
        assert (manager.can_write, member.can_write, member.via) == (True, False, "document")
        refused(modules, lambda: resolve("user-5", map_id, document_id=record["id"], workspace="group:team-2"), 404)

        DOCUMENTS["group"].records[record["id"]]["shared_group_ids"] = ["team-2,approved"]
        # An Owner in the receiving group still only reads: the map belongs to the other group.
        receiving = resolve("user-5", map_id, document_id=record["id"], workspace="group:team-2")
        assert (receiving.via, receiving.can_write, receiving.owner_scope) == ("share", False, "group:team-1")
        # With no workspace named, the group that owns the map counts first.
        assert resolve("user-1", map_id, document_id=record["id"]).can_write is True


def test_a_shared_map_cannot_be_written_even_by_a_forged_actor():
    with world() as (modules, session):
        _action, map_id, _record = make_map(modules, session)
        shared = modules.functions_shared_maps
        client = modules.functions_map_artifacts.MapServerClient(
            {"url": STATE["settings"]["shared_map_server_url"], "audience": harness.AUDIENCE})
        forged = shared.MapActor(user_id="user-2", scope="user:user-1", can_write=True, via="share")
        with pytest.raises(shared.SharedMapError):
            client.update_map(forged, map_id, {"title": "Taken over"})


# --- Maps selected as a source --------------------------------------------------------------------


def select_shared_map(modules, session):
    """user-2 asks about user-1's shared map in their own conversation."""
    _action, map_id, record = make_map(modules, session)
    DOCUMENTS["user"].records[record["id"]]["shared_user_ids"] = ["user-2,approved"]
    STATE["conversations"]["conv-two"] = {"id": "conv-two", "user_id": "user-2", "access": {}}
    conversation = dict(STATE["conversations"]["conv-two"])
    modules.functions_map_artifacts.attach_selected_maps(
        conversation, "user-2", {}, message_id="m-1", selected_document_ids=[record["id"]],
    )
    assert STATE["conversations"]["conv-two"]["attached_artifacts"] == conversation["attached_artifacts"]
    return map_id, record


def test_a_selected_map_is_read_only_in_someone_elses_conversation():
    with world() as (modules, session):
        map_id, record = select_shared_map(modules, session)
        assert ("conv-two", record["id"], "shown") in STATE["uses"]
        STATE["identity"] = ("user-2", "conv-two")
        action = map_action(modules, session)
        assert action.get_map_summary()["success"] is True
        answer = action.add_to_map(features_json=json.dumps(points(1, prefix="New")))
        assert (answer["success"], answer["error_type"]) == (False, "read_only"), answer
        # Asking for a map of their own still makes one, which they can change.
        own = action.open_map(title="My own map")
        assert own["shared_map"]["map_id"] != map_id
        assert action.add_to_map(features_json=json.dumps(points(1)), map_id=own["shared_map"]["map_id"])["success"] is True


@pytest.mark.parametrize("change, reason", [("unshare", "unshared"), ("delete", "deleted")])
def test_a_conversation_keeps_the_version_it_last_showed(change, reason):
    with world() as (modules, session):
        map_id, record = select_shared_map(modules, session)
        artifacts = modules.functions_map_artifacts
        resolve = artifacts.resolve_map_access
        access = resolve("user-2", map_id, conversation_id="conv-two")
        assert access.live is True
        client = artifacts.MapServerClient({"url": STATE["settings"]["shared_map_server_url"], "audience": harness.AUDIENCE})
        shown = int(client.snapshot(access.actor, map_id)["version"])
        artifacts.note_map_shown(access, map_id, shown)

        if change == "unshare":
            DOCUMENTS["user"].records[record["id"]]["shared_user_ids"] = []
            STATE["identity"] = ("user-1", PERSONAL_CONVERSATION)
            assert map_action(modules, session).add_to_map(features_json=json.dumps(points(2, prefix="Later")))["success"]
        else:
            artifacts.archive_deleted_map(record, "user-1")
            DOCUMENTS["user"].records.pop(record["id"])

        frozen = resolve("user-2", map_id, conversation_id="conv-two")
        assert (frozen.live, frozen.can_write, frozen.frozen_reason, frozen.pinned_version) == (False, False, reason, shown)
        # Asking for a later version still gives the last one shown.
        assert frozen.version_to_show(shown + 50) == shown and frozen.version_to_show(1) == 1
        assert len(client.snapshot(frozen.actor, map_id, as_of_version=frozen.version_to_show(None))["markers"]) == 3
        assert "scope" not in json.dumps(frozen.public_view()) and "user-1" not in json.dumps(frozen.public_view())
        # The document itself no longer opens it.
        refused(modules, lambda: resolve("user-2", map_id, document_id=record["id"]), 404)


def test_a_person_cannot_attach_a_map_they_cannot_read():
    with world() as (modules, session):
        _action, _map_id, record = make_map(modules, session)
        conversation = {"id": "conv-three", "user_id": "user-9", "access": {}}
        STATE["conversations"]["conv-three"] = dict(conversation)
        modules.functions_map_artifacts.attach_selected_maps(
            conversation, "user-9", {}, selected_document_ids=[record["id"]],
        )
        assert "attached_artifacts" not in conversation


# --- Rename and delete ----------------------------------------------------------------------------


def test_renaming_the_record_renames_the_map():
    with world() as (modules, session):
        _action, map_id, record = make_map(modules, session)
        rename = modules.functions_workspace_artifacts.rename_artifact_source
        fields = rename(record, "user-1", "Case 42, final")
        assert (fields["title"], fields["file_name"]) == ("Case 42, final", "Case 42, final")
        assert fields["artifact_version"] > record["artifact_version"]
        client = modules.functions_map_artifacts.MapServerClient(
            {"url": STATE["settings"]["shared_map_server_url"], "audience": harness.AUDIENCE})
        assert client.get_map(modules.functions_map_artifacts.system_actor("user:user-1"), map_id)["title"] == "Case 42, final"
        with pytest.raises(modules.functions_workspace_artifacts.ArtifactOperationError) as raised:
            rename(record, "user-2", "Not mine")
        assert raised.value.status_code == 403


def test_deleting_stops_the_map_and_an_agent_starts_a_new_one():
    with world() as (modules, session):
        action, map_id, record = make_map(modules, session)
        delete = modules.functions_workspace_artifacts.delete_artifact_source
        delete(record, "user-1")
        delete(record, "user-1")
        refused_write = action.add_to_map(features_json=json.dumps(points(1, prefix="Late")), map_id=map_id)
        assert (refused_write["success"], refused_write["error_type"]) == (False, "map_archived"), refused_write
        assert action.show_map(map_id=map_id)["success"] is True, "the conversation still shows what it had"
        fresh = action.open_map(title="Case 42")
        assert fresh["created"] is True and fresh["shared_map"]["map_id"] != map_id


def test_a_map_that_cannot_be_archived_is_not_deleted():
    with world() as (modules, session):
        _action, _map_id, record = make_map(modules, session, features=0)
        STATE["settings"]["enable_shared_map_server"] = False
        with pytest.raises(modules.functions_workspace_artifacts.ArtifactOperationError) as raised:
            modules.functions_workspace_artifacts.delete_artifact_source(record, "user-1")
        assert raised.value.status_code == 503


# --- Duplicate ------------------------------------------------------------------------------------


def contents(client, actor, map_id):
    details = client.get_map(actor, map_id)
    names = {phase["id"]: phase["name"] for phase in details["phases"]}
    page = client.list_features(actor, map_id, limit=200)
    return sorted((names[item["phase_id"]], item["label"], json.dumps(item["geometry"])) for item in page["items"])


def test_a_share_recipient_duplicates_into_their_own_documents():
    with world() as (modules, session):
        action, map_id, record = make_map(modules, session, features=90)
        action.start_phase(name="Second")
        action.add_to_map(features_json=json.dumps(points(5, prefix="Hotel")))
        source = DOCUMENTS["user"].records[record["id"]]
        source["shared_user_ids"] = ["user-2,approved"]
        jobs, artifacts = modules.functions_map_artifact_jobs, modules.functions_map_artifacts

        copy = jobs.duplicate_map("user-2", record["id"], "personal", display_name="Second person")
        assert (copy["user_id"], copy["title"], copy["shared_user_ids"]) == ("user-2", "Case 42 (copy)", [])
        assert copy["derived_from"]["document_id"] == record["id"]
        assert copy["percentage_complete"] < 100
        jobs.run_map_copy_now(copy["id"], "personal")

        saved = DOCUMENTS["user"].records[copy["id"]]
        assert (saved["percentage_complete"], "artifact_copy" in saved) == (100, False)
        client = artifacts.MapServerClient({"url": STATE["settings"]["shared_map_server_url"], "audience": harness.AUDIENCE})
        copied_id = saved["artifact_ref"]["map_id"]
        before = contents(client, artifacts.system_actor("user:user-1"), map_id)
        assert len(before) == 95 and contents(client, artifacts.system_actor("user:user-2"), copied_id) == before

        # The copy is its own map: its owner can change it, and the source doesn't follow.
        own = artifacts.resolve_map_access("user-2", copied_id, document_id=copy["id"], workspace="personal")
        client.update_map(own.actor, copied_id, {"title": "Mine now"})
        assert client.get_map(artifacts.system_actor("user:user-1"), map_id)["title"] == "Case 42"


def test_a_copy_that_stopped_half_way_finishes_without_repeating():
    with world() as (modules, session):
        _action, map_id, record = make_map(modules, session, features=90)
        jobs, artifacts = modules.functions_map_artifact_jobs, modules.functions_map_artifacts
        copy = jobs.duplicate_map("user-1", record["id"], "personal")
        real, calls = jobs.copy_map_contents, []

        def stops(client, item, *, on_batch=None):
            def batch():
                calls.append(1)
                raise RuntimeError("the process stopped")
            return real(client, item, on_batch=batch)

        jobs.copy_map_contents = stops
        jobs.run_map_copy_now(copy["id"], "personal")
        stored = DOCUMENTS["user"].records[copy["id"]]
        assert calls and stored["artifact_copy"]["attempts"] == 1

        jobs.copy_map_contents = real
        assert jobs.run_due_map_copies() == 0, "the next attempt waits"
        stored["artifact_copy"]["lease_until"] = "2020-01-01T00:00:00Z"
        assert jobs.run_due_map_copies() == 1
        client = artifacts.MapServerClient({"url": STATE["settings"]["shared_map_server_url"], "audience": harness.AUDIENCE})
        reader = artifacts.system_actor("user:user-1")
        assert contents(client, reader, copy["artifact_ref"]["map_id"]) == contents(client, reader, map_id)


def test_imagery_layers_follow_the_map_into_its_summary_and_its_copy():
    accepted = json.loads(
        (ROOT / "functional_tests" / "test_support" / "map_layer_contract_cases.json").read_text(encoding="utf-8")
    )["accepted"]
    scene, mosaic = accepted[0]["layer"], accepted[1]["layer"]
    with world() as (modules, session):
        _action, map_id, record = make_map(modules, session)
        jobs, artifacts = modules.functions_map_artifact_jobs, modules.functions_map_artifacts
        client = artifacts.MapServerClient({"url": STATE["settings"]["shared_map_server_url"], "audience": harness.AUDIENCE})
        own = artifacts.resolve_map_access("user-1", map_id, document_id=record["id"], workspace="personal").actor
        client.add_layer(own, map_id, scene)
        client.add_layer(own, map_id, {**mosaic, "title": "Mosaic"})
        client.update_layer(own, map_id, "L-0002", {"opacity": 0.4, "visible": False})

        jobs.refresh_map_record(client, record_of(modules, map_id))
        text = STATE["chunks"][record["id"]]["text"]
        assert f"- {scene['title']} ({scene['acquired_at']})" in text
        assert f"- Mosaic ({mosaic['acquired_from']} to {mosaic['acquired_to']})" in text

        copy = jobs.duplicate_map("user-1", record["id"], "personal")
        fields = modules.map_layer_contract.LAYER_FIELDS

        def layers(of_map):
            items = client.list_layers(own, of_map)["items"]
            return [{name: item.get(name) for name in fields} for item in items]

        copied_id = copy["artifact_ref"]["map_id"]
        for _ in range(2):
            jobs.copy_map_contents(client, copy)
            assert len(layers(copied_id)) == 2 and layers(copied_id) == layers(map_id)

        # A deleted map keeps its layers and takes no more changes to them.
        client.archive_map(own, map_id)
        for call in (
            lambda: client.add_layer(own, map_id, {**scene, "source": {**scene["source"], "item": "another"}}),
            lambda: client.update_layer(own, map_id, "L-0001", {"opacity": 0.1}),
            lambda: client.remove_layer(own, map_id, "L-0001", "Cloudy"),
        ):
            refused(modules, call, 409, "map_archived")
        assert len(client.snapshot(own, map_id)["layers"]) == 2


def test_only_group_writers_duplicate_into_a_group():
    with world() as (modules, session):
        _action, _map_id, record = make_map(modules, session, group=True)
        jobs = modules.functions_map_artifact_jobs
        refusal = modules.functions_workspace_artifacts.ArtifactOperationError
        with pytest.raises(refusal) as raised:
            jobs.duplicate_map("user-2", record["id"], "group:team-1")
        assert raised.value.status_code == 403
        with pytest.raises(refusal) as raised:
            jobs.duplicate_map("user-9", record["id"], "group:team-1")
        assert raised.value.status_code == 404
        assert jobs.duplicate_map("user-1", record["id"], "group:team-1")["group_id"] == "team-1"


# --- Maps made before this feature ----------------------------------------------------------------


def test_older_maps_are_listed_once_and_deleted_ones_stay_away():
    with world() as (modules, session):
        _a, personal_id, _r = make_map(modules, session)
        make_map(modules, session, group=True)
        for container in DOCUMENTS.values():
            container.records.clear()
        STATE["notifications"].clear()
        jobs = modules.functions_map_artifact_jobs

        assert jobs.reconcile_map_records() == {"listed": 2}
        record = record_of(modules, personal_id)
        assert record["origin"]["conversation_id"] == PERSONAL_CONVERSATION and record["user_id"] == "user-1"
        assert sorted(item["user_id"] for item in STATE["notifications"]) == ["admin-1", "owner-1"]
        assert jobs.reconcile_map_records() == {"current": 2}
        assert len(STATE["notifications"]) == 2

        modules.functions_map_artifacts.archive_deleted_map(record, "user-1")
        DOCUMENTS["user"].records.clear()
        assert jobs.reconcile_map_records() == {"skipped": 1, "current": 1}
        assert record_of(modules, personal_id) is None


def test_an_older_map_server_is_refused_for_documents_and_works_for_chats():
    with world() as (modules, session):
        action, map_id, record = make_map(modules, session)
        real = session.request

        class Health:
            status_code, headers, content = 200, {}, b"{}"

            @staticmethod
            def json():
                return {"status": "ok", "version": "0.2.0"}

        session.request = lambda method, url, **kwargs: Health() if url.endswith("/healthz") else real(method, url, **kwargs)
        session.get = lambda url, **kwargs: Health()
        modules.functions_shared_maps._SERVER_VERSIONS._versions.clear()
        assert action.get_map_summary()["success"] is True
        access = modules.functions_map_artifacts.resolve_map_access("user-1", map_id, document_id=record["id"])
        client = modules.functions_map_artifacts.MapServerClient(
            {"url": STATE["settings"]["shared_map_server_url"], "audience": harness.AUDIENCE})
        refused(modules, lambda: client.snapshot(access.actor, map_id), 503, "map_server_outdated")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
