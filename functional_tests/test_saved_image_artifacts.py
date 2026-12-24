#!/usr/bin/env python3
# test_saved_image_artifacts.py
"""
Functional test for generated images saved to a workspace as one item with one history.
Version: 1.0.474
Implemented in: 1.0.474

This test ensures that saving an image gives every version a file of its own in the workspace, that every
conversation showing it serves the current version, that a change is made once and refused on an older
version, that nothing sent to a browser says where a file is kept, that files are removed with the versions
they belong to, and that deleting the item, or losing access to it, leaves each conversation an image.
"""

import base64
import json
import sys

import pytest

from test_support.saved_blocks_harness import GROUP, World, picture, saved_block_modules


MESSAGE = "c1_image_1_1"
RED, GREEN, BLUE = picture("red"), picture("green"), picture("blue")
CAPABILITY = {
    "enabled": True, "editing": True, "masking": True, "input_formats": ["image/png"], "max_reference_images": 4,
    "sizes": [], "qualities": [], "backgrounds": [],
}


@pytest.fixture
def world():
    world = World()
    world.settings["enable_image_generation"] = True
    for name in ("avery", "blake", "casey"):
        world.user(name)
    world.roles.update({(GROUP, "avery"): "Owner", (GROUP, "blake"): "User"})
    return world


@pytest.fixture
def model():
    """What the image model answers next, and what it was asked."""
    return {"image": GREEN, "calls": [], "meanwhile": None}


@pytest.fixture
def modules(world, model, monkeypatch):
    def request_image_edit(_settings, source, prompt, **_options):
        model["calls"].append({"source": source and source["bytes"], "prompt": prompt})
        if model["meanwhile"]:
            hook, model["meanwhile"] = model["meanwhile"], None
            hook()
        return {
            "bytes": model["image"], "mime_type": "image/png", "width": 8, "height": 8, "method": "edit",
            "model": "image-model", "size": "", "quality": "", "background": "",
        }

    with saved_block_modules(world) as loaded:
        monkeypatch.setattr(loaded.image_edit, "request_image_edit", request_image_edit)
        monkeypatch.setattr(loaded.image_edit, "resolve_image_edit_capability", lambda _settings: CAPABILITY)
        monkeypatch.setitem(sys.modules, "functions_image_instruction_options", type(sys)("functions_image_instruction_options"))
        sys.modules["functions_image_instruction_options"].resolve_instruction_image_options = (
            lambda *_args, explicit, **_options: explicit
        )
        yield loaded


@pytest.fixture
def personal(world):
    world.conversation("c1", "avery")
    world.image("c1")
    return world


def place(modules, user="avery", conversation="c1", message=MESSAGE, shared=False):
    return modules.saved_blocks.find_block(
        user, conversation, message, {"block_kind": "image"}, shared=shared, display_name=user.title(),
    )


def save(modules, *args, to_personal=False, **named):
    return modules.saved_blocks.save_block(place(modules, *args, **named), to_personal=to_personal)


def stored(world, message=MESSAGE, container=None):
    return (container or world.messages).one(message)


def workspace_files(world, container="user-documents"):
    return world.files.of(container)


def edit_in_message(modules, world, image=GREEN, *, user="avery", instruction="Make it green"):
    """An edit to an image that isn't saved, as the image route stores it."""
    document = stored(world)
    location = modules.image_edit.store_revision_image("avery", "c1", MESSAGE, image, "image/png")
    modules.message_image_revisions.apply_image_revision(
        document, location, prompt=f"A lighthouse. {instruction}", instruction=instruction, author_id=user,
        author_name=user.title(),
    )
    world.messages.upsert_item(document)
    modules.saved_blocks.note_block_changed(document, "image", 0)


def version_of(modules, world, user="avery", conversation="c1"):
    entry = shown(modules, stored(world), user, world.conversations.one(conversation))
    return entry["artifact"]["version"]


def edit_saved(modules, world, model, image=GREEN, *, user="avery", version=None, **request):
    """The same for a saved image, as the image route does it."""
    message, conversation = stored(world), world.conversations.one("c1")
    edit = modules.saved_images.open_saved_image(user, message, conversation=conversation)
    model["image"] = image
    return modules.saved_images.revise_saved_image(
        edit, message, {
            "instruction": "Make it green", "expected_version": version_of(modules, world) if version is None else version,
            **request,
        },
        world.settings, author_name=user.title(), image_url=f"/api/image/{MESSAGE}",
    )


def restore(modules, world, revision_id):
    message = stored(world)
    edit = modules.saved_images.open_saved_image("avery", message, conversation=world.conversations.one("c1"))
    return modules.saved_images.restore_saved_image(
        edit, message, {"revision_id": revision_id, "expected_version": version_of(modules, world)},
        image_url=f"/api/image/{MESSAGE}",
    )


def shown(modules, message, user="avery", conversation=None):
    return modules.saved_blocks.hydrate_saved_blocks([message], user, conversation)[0]["metadata"]["image_revisions"]


def served(modules, world, user="avery", conversation=None, message=None, revision_id=""):
    """The bytes the image address answers with, or None when the message's own image applies."""
    revision = modules.saved_images.saved_image_version(
        message or stored(world), user, conversation or world.conversations.one("c1"), revision_id,
    )
    return revision and modules.saved_image_files.load_version_file(revision)[1]


def remove(modules, world, document_id):
    modules.workspace_artifacts.delete_artifact_source(world.documents.one(document_id), "avery")
    world.documents.delete_item(document_id, document_id)


# --- Saving ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("in_storage", [True, False])
def test_saving_gives_every_version_a_file_in_the_workspace(modules, world, in_storage):
    world.conversation("c1", "avery")
    world.image("c1", in_storage=in_storage)
    edit_in_message(modules, world)
    before = stored(world)["metadata"]["image_revisions"]["revisions"]
    own_files = dict(world.files.of("personal-chat"))
    state = save(modules)

    head = modules.artifact_content.read_head(state["document_id"])
    after = modules.artifact_content.read_history(state["document_id"], head)
    assert [item["id"] for item in after] == [item["id"] for item in before]
    assert [modules.saved_image_files.load_version_file(item)[1] for item in after] == [RED, GREEN]
    assert all(path.startswith(f"avery/artifacts/{state['document_id']}/") for path in workspace_files(world))
    assert world.files.of("personal-chat") == own_files, "the conversation keeps its own files"
    entry = stored(world)["metadata"]["image_revisions"]
    assert set(entry) == {"artifact", "shown"} and entry["artifact"]["document_id"] == state["document_id"]


def test_the_record_names_no_file_and_is_titled_by_its_prompt(modules, world):
    world.conversation("c1", "avery")
    world.image("c1", prompt="A red lighthouse " * 20)
    record = world.documents.one(save(modules)["document_id"])
    assert (record["artifact_type"], record["system_tags"]) == ("image", ["image"])
    assert len(record["title"]) <= 80 and record["title"].startswith("A red lighthouse")
    assert not {"blob_path", "blob_container", "archived_blob_path"} & set(record), "file-only work can't reach it"
    assert not world.files.of("user-documents").keys() & {f"avery/{record['file_name']}"}


def test_an_image_the_assistant_proposed_keeps_the_title_it_was_proposed_with(modules, world):
    world.conversation("c1", "avery")
    world.image("c1", metadata={"image_proposal": {"title": "Harbour at dusk"}})
    answer = save(modules)
    assert world.documents.one(answer["document_id"])["title"] == "Harbour at dusk"


def test_saving_twice_is_one_save(modules, personal):
    first = save(modules)["document_id"]
    answer = save(modules)
    assert answer["document_id"] == first
    assert len(personal.documents.items) == 1 and len(workspace_files(personal)) == 1


def test_a_save_that_stopped_before_its_record_is_completed_without_leaving_files(modules, personal):
    personal.documents.fail_writes = True
    with pytest.raises(RuntimeError):
        save(modules)
    personal.documents.fail_writes = False
    edit_in_message(modules, personal)
    save(modules)
    assert served(modules, personal) == GREEN and len(workspace_files(personal)) == 2


@pytest.mark.parametrize("extra", [
    {"metadata": {"is_user_upload": True}}, {"workspace_document_id": "doc-1"}, {"role": "assistant"},
])
def test_only_an_image_the_assistant_made_can_be_saved(modules, world, extra):
    world.conversation("c1", "avery")
    world.image("c1", **extra)
    with pytest.raises(modules.saved_blocks.SavedBlockError) as refused:
        place(modules)
    assert refused.value.status_code == 404


def test_without_file_storage_the_control_says_why(modules, personal):
    sys.modules["config"].CLIENTS.clear()
    assert modules.saved_blocks.block_save_state(place(modules)) == {"state": "blocked", "reason_code": "no_file_storage"}
    with pytest.raises(modules.saved_blocks.SavedBlockError):
        save(modules)


@pytest.mark.parametrize("mode, saved", [("always", 1), ("ask", 0), ("never", 0)])
def test_each_choice_for_a_new_image(modules, personal, mode, saved):
    personal.user("avery", mode)
    modules.saved_blocks._save_reply_blocks("avery", "c1", MESSAGE)
    modules.saved_blocks._save_reply_blocks("avery", "c1", MESSAGE)
    assert len(personal.documents.items) == saved


def test_a_workflows_images_are_not_saved_by_the_choice(modules, world):
    world.user("avery", "always")
    world.conversation("c1", "avery", chat_type="workflow")
    world.image("c1")
    modules.saved_blocks._save_reply_blocks("avery", "c1", MESSAGE)
    assert not world.documents.items


# --- What is shown and served ---------------------------------------------------------------------


def test_the_current_version_is_shown_and_no_payload_says_where_a_file_is(modules, personal, model):
    save(modules)
    answer = edit_saved(modules, personal, model)
    message = modules.saved_blocks.hydrate_saved_blocks([stored(personal)], "avery", personal.conversations.one("c1"))[0]
    entry = message["metadata"]["image_revisions"]
    current = entry["revisions"][entry["current"]]
    assert message["content"] == f"/api/image/{MESSAGE}?rev={current['id']}"
    assert served(modules, personal, revision_id=current["id"]) == GREEN
    assert served(modules, personal, revision_id=entry["revisions"][0]["id"]) == RED, "an earlier version has its own address"
    assert served(modules, personal, revision_id="gone") == GREEN, "an old address shows the image as it now is"
    for payload in (answer, entry, modules.message_image_revisions.serialize_image_revisions(entry)):
        assert "blob" not in json.dumps(payload) and "artifacts/" not in json.dumps(payload)
    assert "made_in" not in json.dumps(entry)


def test_reading_the_list_through_the_image_code_changes_nothing(modules, personal, model):
    save(modules)
    edit_saved(modules, personal, model, mask_regions=0)
    message = modules.saved_blocks.hydrate_saved_blocks([stored(personal)])[0]
    listed = modules.image_messages.hydrate_image_messages([message], lambda image_id: f"/api/image/{image_id}")[0]
    assert listed["content"] == message["content"]
    assert listed["metadata"]["image_revisions"] == message["metadata"]["image_revisions"]


def test_a_reader_that_skips_hydration_still_names_the_version_last_shown(modules, personal, model):
    save(modules)
    edit_saved(modules, personal, model)
    message = stored(personal)
    address = modules.message_image_revisions.resolve_image_message_content(message, "/api/image/x")
    assert address == f"/api/image/x?rev={message['metadata']['image_revisions']['shown']['revision_id']}"
    public = modules.message_image_revisions.publicize_message_image_revisions(message)
    assert set(public["metadata"]["image_revisions"]) == {"artifact", "shown"}


def test_an_unsaved_image_is_served_as_before(modules, personal):
    assert served(modules, personal) is None
    edit_in_message(modules, personal)
    assert served(modules, personal) is None


# --- Changing -------------------------------------------------------------------------------------


def test_an_edit_starts_from_the_current_version_and_is_stored_with_the_item(modules, personal, model):
    document_id = save(modules)["document_id"]
    edit_saved(modules, personal, model, GREEN)
    answer = edit_saved(modules, personal, model, BLUE, instruction="Now blue")
    assert [call["source"] for call in model["calls"]] == [RED, GREEN]
    assert served(modules, personal) == BLUE and len(workspace_files(personal)) == 3
    assert len(personal.files.of("personal-chat")) == 1, "nothing is added to the conversation's own files"
    revisions = answer["image_revisions"]["revisions"]
    assert [item["author_name"] for item in revisions] == ["", "Avery", "Avery"]
    assert revisions[-1]["made_in"] == {"place": "conversation", "conversation_id": "c1", "title": "Chat c1"}
    assert [turn["role"] for turn in answer["image_revisions"]["chat"]] == ["user", "assistant"] * 2
    assert answer["image_revisions"]["artifact"]["complete"] is True
    assert ("c1", document_id, "edited") in personal.uses


def test_an_edit_on_an_older_version_is_refused_before_the_model_is_asked(modules, personal, model):
    save(modules)
    edit_saved(modules, personal, model, GREEN, version=1)
    asked = len(model["calls"])
    with pytest.raises(modules.saved_blocks.SavedBlockError) as refused:
        edit_saved(modules, personal, model, BLUE, version=1)
    payload = refused.value.payload
    assert refused.value.status_code == 409 and payload["code"] == "saved_item_changed" and payload["changed_by"] == "Avery"
    assert len(model["calls"]) == asked, "no image was paid for"
    assert payload["image_revisions"]["artifact"]["version"] == 2 and "blob" not in json.dumps(payload)


@pytest.mark.parametrize("version", ["", "1", 7])
def test_an_edit_that_names_no_current_version_is_refused(modules, personal, model, version):
    save(modules)
    with pytest.raises(modules.saved_blocks.SavedBlockError):
        edit_saved(modules, personal, model, version=version)
    assert not model["calls"]


def test_a_change_made_while_the_model_worked_wins_and_the_late_file_is_removed(modules, personal, model):
    save(modules)
    model["meanwhile"] = lambda: edit_saved(modules, personal, model, BLUE, version=1)
    with pytest.raises(modules.saved_blocks.SavedBlockError) as refused:
        edit_saved(modules, personal, model, GREEN, version=1)
    assert refused.value.status_code == 409
    assert served(modules, personal) == BLUE
    assert len(workspace_files(personal)) == 2


def test_an_item_deleted_while_the_model_worked_is_not_brought_back(modules, personal, model):
    document_id = save(modules)["document_id"]
    model["meanwhile"] = lambda: remove(modules, personal, document_id)
    with pytest.raises(modules.saved_blocks.SavedBlockError) as refused:
        edit_saved(modules, personal, model, version=1)
    assert refused.value.status_code == 409 and not workspace_files(personal) and not personal.content.items


def test_a_repeated_request_is_answered_from_what_was_stored(modules, personal, model):
    save(modules)
    edit_saved(modules, personal, model, version=1, submission_id="ask-1")
    again = edit_saved(modules, personal, model, BLUE, version=1, submission_id="ask-1")
    assert again["replayed"] is True and len(model["calls"]) == 1 and served(modules, personal) == GREEN
    with pytest.raises(modules.saved_blocks.SavedBlockError) as refused:
        edit_saved(modules, personal, model, submission_id="ask-1", instruction="Something else")
    assert refused.value.payload["code"] == "submission_conflict"


def test_an_image_saved_while_an_ordinary_edit_ran_keeps_its_versions(modules, personal):
    save(modules)
    with pytest.raises(modules.message_image_revisions.ImageRevisionConflictError):
        modules.message_image_revisions.apply_image_revision(
            stored(personal), {"blob_container": "a", "blob_path": "b"}, prompt="Late",
        )


def test_going_back_to_the_first_version_shows_it_everywhere(modules, personal, model):
    save(modules)
    first = edit_saved(modules, personal, model)["image_revisions"]["revisions"][0]["id"]
    answer = restore(modules, personal, first)
    assert answer["image_url"].endswith(f"?rev={first}") and served(modules, personal) == RED
    entry = shown(modules, stored(personal))
    assert entry["revisions"][entry["current"]]["id"] == first
    with pytest.raises(modules.saved_blocks.SavedBlockError):
        restore(modules, personal, "gone")


def test_the_limit_drops_old_versions_with_their_files(modules, personal, model):
    personal.settings["artifact_revision_limit"] = 20
    save(modules)
    for number in range(24):
        edit_saved(modules, personal, model, picture((number, 0, 0)))
    assert len(workspace_files(personal)) == 20
    assert RED in workspace_files(personal).values(), "the first version always stays"
    assert served(modules, personal) == picture((23, 0, 0))


# --- Shared conversations and access --------------------------------------------------------------


@pytest.fixture
def shared(personal):
    personal.share("s1", "c1", "avery", ["avery", "blake"])
    return personal


def test_participants_see_and_change_the_owners_saved_image(modules, shared, model):
    save(modules)
    mirror = stored(shared, f"shared-{MESSAGE}", shared.shared_messages)
    assert mirror["metadata"]["image_revisions"]["artifact"]
    source = stored(shared)
    edit = modules.saved_images.open_saved_image(
        "blake", source, conversation=shared.shared["s1"], shared_message_id=mirror["id"],
    )
    answer = modules.saved_images.revise_saved_image(
        edit, source, {"instruction": "Greener", "expected_version": 1}, shared.settings, author_name="Blake",
        image_url="/api/collaboration/conversations/s1/images/x",
    )
    assert answer["image_revisions"]["revisions"][-1]["made_in"]["title"] == "Shared chat"
    assert served(modules, shared, "avery") == GREEN
    assert served(modules, shared, "blake", shared.shared["s1"]) == GREEN


def test_a_participants_own_save_is_a_separate_image(modules, shared):
    state = save(modules, user="blake", conversation="s1", message=f"shared-{MESSAGE}", shared=True)
    assert shared.documents.one(state["document_id"])["user_id"] == "blake"
    assert all(path.startswith("blake/artifacts/") for path in workspace_files(shared))
    assert "image_revisions" not in stored(shared)["metadata"]


def share_with(world, document_id, entry):
    world.documents.upsert_item({**world.documents.one(document_id), "shared_user_ids": [entry]})


def test_after_a_share_ends_a_conversation_serves_only_the_version_it_showed(modules, personal, model):
    document_id = save(modules)["document_id"]
    share_with(personal, document_id, "blake,approved")
    personal.conversation("b1", "blake")
    body = personal.conversations.one("b1")
    modules.saved_blocks.attach_selected_blocks(body, "blake", None, message_id="q1", selected_document_ids=[document_id])
    conversation = personal.conversations.one("b1")
    seen = modules.saved_blocks.list_attached_blocks("blake", conversation)[0]
    assert seen["live"] and seen["prompt"] == "A red lighthouse" and seen["block_kind"] == "image"
    share_with(personal, document_id, "nobody")
    newest = edit_saved(modules, personal, model)["image_revisions"]["revisions"][-1]["id"]

    _record, revision = modules.saved_images.readable_image(
        "blake", document_id, conversation=conversation, revision_id=newest,
    )
    assert revision["id"] == seen["revision_id"], "whichever version is asked for"
    with pytest.raises(modules.saved_blocks.SavedBlockError) as refused:
        modules.saved_images.readable_image("blake", document_id)
    assert refused.value.status_code == 404


def test_a_chart_cannot_be_read_as_an_image(modules, personal):
    personal.reply("c1")
    chart = modules.saved_blocks.save_block(modules.saved_blocks.find_block("avery", "c1", "reply-1", {
        "block_kind": "simplechart", "block_index": 0,
        "source_hash": modules.saved_blocks.reply_blocks(personal.messages.one("reply-1"))[0]["source_hash"],
    }))
    with pytest.raises(modules.saved_blocks.SavedBlockError):
        modules.saved_images.readable_image("avery", chart["document_id"])


# --- Groups ---------------------------------------------------------------------------------------


@pytest.fixture
def group(world):
    world.conversation("c1", "blake", group=GROUP)
    world.image("c1")
    return world


def decide(modules, world, choice):
    return modules.saved_blocks.decide_block_request("avery", world.group_documents.rows()[0], choice)


def test_a_members_image_waits_and_the_request_follows_their_edits(modules, group):
    answer = save(modules, user="blake")
    assert answer["state"] == "waiting_approval"
    seen = group.group_documents.rows()[0]
    edit_in_message(modules, group, user="blake")
    assert len(workspace_files(group, "group-documents")) == 2
    with pytest.raises(modules.workspace_artifacts.ArtifactOperationError) as refused:
        modules.saved_blocks.decide_block_request("avery", seen, "approved")
    assert refused.value.status_code == 409
    decide(modules, group, "approved")
    assert served(modules, group, "blake") == GREEN


def test_a_rejected_image_leaves_no_file_in_the_group(modules, group):
    save(modules, user="blake")
    decide(modules, group, "rejected")
    assert not workspace_files(group, "group-documents") and not group.content.items
    answer = save(modules, user="blake", to_personal=True)
    assert answer["state"] == "saved"
    assert all(path.startswith("blake/artifacts/") for path in workspace_files(group))


# --- Duplicate and delete -------------------------------------------------------------------------


def test_a_duplicate_has_a_file_of_its_own(modules, personal, model):
    document_id = save(modules)["document_id"]
    edit_saved(modules, personal, model)
    copy = modules.saved_block_jobs.duplicate_block("avery", document_id, "personal", display_name="Avery")
    assert copy["artifact_type"] == "image" and copy["derived_from"]["document_id"] == document_id
    remove(modules, personal, document_id)
    _record, revision = modules.saved_images.readable_image("avery", copy["id"])
    assert modules.saved_image_files.load_version_file(revision)[1] == GREEN
    assert len(workspace_files(personal)) == 1


def own_bytes(modules, message):
    return modules.image_edit.load_current_image_bytes(message)[1]


def test_deleting_gives_each_conversation_the_last_version(modules, shared, model):
    document_id = save(modules)["document_id"]
    edit_saved(modules, shared, model)
    remove(modules, shared, document_id)
    assert not workspace_files(shared) and not shared.content.items
    mirror = stored(shared, f"shared-{MESSAGE}", shared.shared_messages)
    assert own_bytes(modules, stored(shared)) == GREEN == own_bytes(modules, mirror)
    assert len(shared.files.of("personal-chat")) == 2, "both copies of the message share one file"
    assert modules.saved_blocks.block_save_state(place(modules))["state"] == "removed"
    answer = save(modules)
    assert answer["state"] == "saved", "and it can be saved again"


def test_deleting_an_image_nobody_changed_leaves_the_message_as_it_was(modules, personal):
    before = stored(personal)
    remove(modules, personal, save(modules)["document_id"])
    assert "image_revisions" not in stored(personal)["metadata"]
    assert own_bytes(modules, stored(personal)) == RED and stored(personal)["blob_path"] == before["blob_path"]


def test_nothing_is_deleted_when_a_conversation_cannot_keep_its_copy(modules, personal, model):
    document_id = save(modules)["document_id"]
    edit_saved(modules, personal, model)
    personal.files.fail_writes = True
    with pytest.raises(modules.workspace_artifacts.ArtifactOperationError):
        modules.workspace_artifacts.delete_artifact_source(personal.documents.one(document_id), "avery")
    assert personal.content.items and len(workspace_files(personal)) == 2


def test_a_copied_conversation_is_left_its_image_too(modules, personal, model):
    document_id = save(modules)["document_id"]
    edit_saved(modules, personal, model)
    # A copied conversation brings the reference along; showing it is what tells the item about it.
    personal.conversation("c9", "avery")
    personal.messages.create_item({**stored(personal), "id": "c9_image_1_1", "conversation_id": "c9"})
    modules.saved_blocks.hydrate_saved_blocks(
        [stored(personal, "c9_image_1_1")], "avery", personal.conversations.one("c9"), remember=True,
    )
    remove(modules, personal, document_id)
    assert own_bytes(modules, stored(personal, "c9_image_1_1")) == GREEN


def test_a_message_the_delete_missed_shows_its_own_image(modules, personal, model):
    save(modules)
    edit_saved(modules, personal, model)
    personal.documents.items.clear()
    entry = shown(modules, stored(personal))
    assert entry["artifact"]["live"] is False and entry["artifact"]["frozen_reason"] == "deleted"
    assert [item["id"] for item in entry["revisions"]] == ["original"] and served(modules, personal) is None


# --- Search and reuse -----------------------------------------------------------------------------


def refresh(modules, world):
    for record in world.documents.rows():
        world.documents.upsert_item({**record, "artifact_refresh_after": "2000-01-01T00:00:00Z"})
    return modules.saved_block_jobs.refresh_due_block_records()


def test_search_finds_an_image_by_its_prompt(modules, personal):
    document_id = save(modules)["document_id"]
    refreshed = refresh(modules, personal)
    assert refreshed == {"due": 1, "refreshed": 1, "failed": 0}
    assert personal.chunks[document_id]["text"] == "Image: A red lighthouse\nPrompt: A red lighthouse"
    assert not personal.described, "the image model is asked only when image analysis is on"


def test_an_image_is_described_once_for_each_version(modules, personal, model):
    personal.settings["enable_multimodal_vision"] = True
    document_id = save(modules)["document_id"]
    refresh(modules, personal)
    text = personal.chunks[document_id]["text"]
    assert "Description: A lighthouse at dusk" in text and "Text in the image: KEEP OUT" in text
    first = edit_saved(modules, personal, model)["image_revisions"]["revisions"][0]["id"]
    refresh(modules, personal)
    restore(modules, personal, first)
    refresh(modules, personal)
    assert personal.described == [(document_id, RED), (document_id, GREEN)], "going back asks nothing"


def test_an_image_that_cannot_be_described_is_still_found(modules, personal):
    personal.settings["enable_multimodal_vision"] = True
    personal.seen = None
    document_id = save(modules)["document_id"]
    refreshed = refresh(modules, personal)
    assert refreshed["refreshed"] == 1
    assert "Prompt: A red lighthouse" in personal.chunks[document_id]["text"]


def test_a_saved_image_is_a_reference_image_from_the_conversation_and_from_documents(modules, personal, model):
    document_id = save(modules)["document_id"]
    edit_saved(modules, personal, model)
    resolved = modules.image_references.resolve_image_references(
        personal.settings, "avery", "c1",
        [{"type": "message", "message_id": MESSAGE}, {"type": "document", "document_id": document_id, "scope": "personal"}],
        CAPABILITY, **modules.saved_images.REFERENCE_READERS,
    )
    assert len(resolved["sources"]) == 2
    assert resolved["provenance"][1]["file_name"] == "A red lighthouse.png"
    with pytest.raises(modules.image_references.ImageReferenceError):
        modules.image_references.resolve_image_references(
            personal.settings, "casey", "c1", [{"type": "document", "document_id": document_id, "scope": "personal"}],
            CAPABILITY, **modules.saved_images.REFERENCE_READERS,
        )


def test_a_download_is_named_by_the_title_and_nothing_else(modules):
    name = modules.saved_images.download_name
    assert name('Harbour: "dusk"/../x', "image/jpeg") == "Harbour dusk .. x.jpg"
    assert name("\r\n", "image/png") == "image.png"


def test_the_image_text_the_model_gets_is_the_prompt(modules, personal):
    document_id = save(modules)["document_id"]
    body = personal.conversation("c2", "avery")
    modules.saved_blocks.attach_selected_blocks(body, "avery", None, selected_document_ids=[document_id])
    text = modules.saved_blocks.attached_block_context(personal.conversations.one("c2"), "avery")["content"]
    assert "generated from this prompt: A red lighthouse" in text and base64.b64encode(RED).decode()[:20] not in text


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
