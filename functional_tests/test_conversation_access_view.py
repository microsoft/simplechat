#!/usr/bin/env python3
# test_conversation_access_view.py
"""
Functional test for what a person with approved access sees of a conversation.
Version: 1.0.419
Implemented in: 1.0.375

This test ensures that a reader sees message text and citations and nothing else: files and images
are named but not shown, documents from other workspaces are not named in citations or in the text's
citation markers, tool calls hide what was sent and returned, masked, deleted and replaced messages
stay out, and only turns that used the group's documents appear when the setting says so.
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support.conversation_access_harness import World  # noqa: E402

DOC_X = "11111111-1111-4111-8111-111111111111"
DOC_Y = "22222222-2222-4222-8222-222222222222"
OURS = {"document_id": DOC_X, "citation_id": f"{DOC_X}_3", "file_name": "ledger (1).pdf", "group_id": "gx", "page_number": 3}
THEIRS = {
    "document_id": DOC_Y, "citation_id": f"{DOC_Y}_4", "file_name": "HR plan.docx", "group_id": "gy",
    "page_number": 4, "metadata_content": "HR abstract",
}
USER = {"role": "user", "content": "Who paid?"}
MASKED = "\u27e6masked\u27e7"


@pytest.fixture
def world(monkeypatch):
    state = World(monkeypatch)
    state.add_usage(documents=(DOC_X,), others=("gy",))
    state.add_grant()
    yield state
    state.close()


def answer(content="It was Acme.", **changes):
    return {"role": "assistant", "content": content, **changes}


def test_a_conversation_is_returned_with_its_owner_and_end_date(world):
    world.add_conversation("c1", USER, answer(agent_display_name="Auditor", model_deployment_name="gpt"))
    shown = world.read()
    assert shown["conversation"] == {
        "id": "c1", "kind": "personal", "title": "Bank records",
        "owner": {"id": "sam", "display_name": "Sam", "email": "sam@example.test"},
    }
    assert shown["access"] == {"grant_id": "g1", "expires_at": world.grants.items["g1"]["expires_at"]}
    assert [(entry["role"], entry["author"], entry["content"]) for entry in shown["messages"]] == [
        ("user", "Sam", "Who paid?"), ("assistant", "Auditor", "It was Acme."),
    ]
    assert (shown["other_workspace_count"], shown["hidden_turn_count"], shown["truncated"]) == (1, 0, False)
    # Results saved by an analysis are withheld exactly as they are for the owner, never the reader.
    assert world.withheld_for == ["sam"]


def test_reading_changes_nothing(world):
    world.add_conversation("c1", USER, answer())
    world.read()
    assert not (world.conversations.writes or world.messages.writes or world.grants.writes or world.usage.writes)


def test_files_and_images_are_named_but_never_shown(world):
    world.add_conversation(
        "c1",
        {"role": "file", "filename": "diary.txt", "file_content": "SECRET", "extracted_text": "SECRET", "content": "SECRET"},
        {"role": "image", "filename": "home.png", "content": "data:image/png;base64,SECRET",
         "vision_analysis": {"description": "SECRET"}, "metadata": {"is_user_upload": True}},
        {"role": "image", "content": "/api/image/SECRET", "prompt": "SECRET", "filename": "SECRET.png"},
    )
    shown = world.read()["messages"]
    assert [(entry["role"], entry["file_name"], entry["uploaded"], entry["content_shown"]) for entry in shown] == [
        ("file", "diary.txt", True, False), ("image", "home.png", True, False), ("image", "", False, False),
    ]
    assert "SECRET" not in json.dumps(shown)


def test_a_document_from_another_workspace_is_never_named(world):
    text = (
        f"Paid (Source: ledger (1).pdf, Page: 3) [#{DOC_X}_3]. Fired (Source: HR plan.docx, Page: 4) [#{DOC_Y}_4]. "
        f"Both (Source: HR plan.docx, Pages: 3, 4) [#{DOC_X}_3] [#{DOC_Y}_4]. Lost (Source: HR plan.docx, Page: 4). "
        f"Bare (Source: HR plan.docx). Kept (Source: ledger (1).pdf). Raw [#{DOC_Y}_4] \u3010{DOC_Y}_4\u3011 [{DOC_Y}_4]. "
        "Web (Source: https://example.test/a, Page: 1) [#w1]. Mail (Source: Budget, Location: Inbox) [#m365-0123456789abcdef]."
    )
    world.add_conversation("c1", USER, answer(text, hybrid_citations=[OURS, THEIRS], citations=[{"title": "HR plan.docx"}]))
    shown = world.read()["messages"][1]
    assert "HR" not in json.dumps(shown) and DOC_Y not in json.dumps(shown) and "Budget" not in shown["content"]
    assert f"Paid (Source: ledger (1).pdf, Page: 3) [#{DOC_X}_3]. Fired (A document from another workspace)" in shown["content"]
    assert "Kept (Source: ledger (1).pdf)." in shown["content"]
    assert "Web (Source: https://example.test/a, Page: 1) [#w1]. Mail (A Microsoft 365 item)." in shown["content"]
    ours, theirs, legacy = shown["citations"]
    assert (ours["in_workspace"], ours["title"], ours["document_id"], ours["location_value"]) == (
        True, "ledger (1).pdf", DOC_X, "3",
    )
    assert theirs == legacy == {
        "type": "document", "in_workspace": False, "title": "A document from another workspace",
    }


def test_a_document_shared_into_the_group_counts_as_its_own(world):
    shared = {**OURS, "group_id": "gz"}
    world.add_conversation("c1", USER, answer(hybrid_citations=[shared]))
    assert world.read()["messages"][1]["citations"][0]["in_workspace"] is True


def test_tool_calls_and_microsoft_365_items_hide_their_content(world):
    world.add_conversation("c1", USER, answer(
        agent_citations=[{
            "tool_name": "Search mail", "success": True, "function_arguments": {"q": "SECRET"},
            "function_result": "SECRET", "error_message": "SECRET", "plugin_name": "SECRET",
        }],
        m365_citations=[{"title": "SECRET", "web_url": "https://example.test/SECRET"}],
        web_search_citations=[
            {"title": "News", "url": "https://example.test/news"}, {"title": "Bad", "url": "javascript:alert(1)"}, "text",
        ],
    ))
    citations = world.read()["messages"][1]["citations"]
    assert "SECRET" not in json.dumps(citations)
    assert [(entry["type"], entry["title"]) for entry in citations] == [
        ("web", "News"), ("tool", "Search mail"), ("m365", "A Microsoft 365 item"),
    ]


def searched(*group_ids, cited=True):
    return {
        "metadata": {"case_conversation_search": {"group_ids": list(group_ids)}},
        "case_conversation_citations": [
            {"group_id": group_id, "cited": cited, "author_name": "SECRET", "conversation_id": "SECRET"}
            for group_id in group_ids
        ],
    }


def test_an_answer_from_this_workspaces_conversations_is_shown_without_saying_whose(world):
    world.add_conversation("c1", USER, answer(**searched("gx")), answer("More.", **searched("gx", cited=False)))
    shown = world.read()["messages"]
    assert shown[1]["content"] == "It was Acme." and "SECRET" not in json.dumps(shown)
    assert [entry["type"] for entry in shown[1]["citations"]] == ["case_conversation"]
    assert shown[2]["citations"] == []


@pytest.mark.parametrize("found", [searched("gy"), searched("gx", "gy"), {"metadata": {"case_conversation_search": {}}}])
def test_what_was_said_in_another_workspace_is_withheld_from_the_first_search_of_it_on(world, found):
    world.add_conversation(
        "c1", USER, answer(), {**USER, "metadata": found["metadata"]}, answer("Dana said so.", **found),
        {**USER, "content": "And again?"}, answer("As I said, Dana."),
    )
    shown = world.read()["messages"]
    assert [entry.get("unavailable", False) for entry in shown] == [False, False, False, True, False, True]
    assert "Dana" not in json.dumps(shown)


@pytest.mark.parametrize("metadata", [
    {"own_conversation_search": {"all": True}}, {"own_conversation_search": {"all": True, "from_shared_chats": False}},
    {"conversation_references": [{"id": "c9", "from_shared_chats": True}]},
])
def test_what_was_said_in_the_persons_other_chats_is_withheld_from_then_on(world, metadata):
    """The approval is for this conversation. Nobody approved the others, and other people wrote in some."""
    world.add_conversation(
        "c1", USER, answer(), {**USER, "metadata": metadata}, answer("Ben said so.", own_conversation_citations=[{"cited": True}]),
        {**USER, "content": "And again?"}, answer("As I said, Ben."),
    )
    shown = world.read()["messages"]
    assert [entry.get("unavailable", False) for entry in shown] == [False, False, False, True, False, True]
    assert "Ben" not in json.dumps(shown)


def test_masked_text_stays_masked(world):
    world.add_conversation(
        "c1", {**USER, "metadata": {"masked": True}},
        answer("Call Sam at home", metadata={"masked_ranges": [{"start": 5, "end": 8}]}),
    )
    shown = world.read()["messages"]
    assert (shown[0]["content"], shown[0]["masked"]) == ("", "all")
    assert (shown[1]["content"], shown[1]["masked"]) == (f"Call {MASKED} at home", "part")


@pytest.mark.parametrize("ranges, expected", [
    ([(0, 4), (5, 8)], f"{MASKED} {MASKED} at home"),
    ([(5, 11), (0, 8)], f"{MASKED} home"),
    ([(0, 16), (5, 8)], MASKED),
    ([(12, 900)], f"Call Sam at {MASKED}"),
    ([(5, 5), (900, 950)], "Call Sam at home"),
])
def test_each_masked_passage_is_marked_where_it_was(world, ranges, expected):
    masked = [{"start": start, "end": end} for start, end in ranges]
    world.add_conversation("c1", USER, answer("Call Sam at home", metadata={"masked_ranges": masked}))
    assert world.read()["messages"][1]["content"] == expected


@pytest.mark.parametrize("entry", [{"start": "x", "end": 4}, {"start": 1}, {"end": 4}, None, "text"])
def test_a_mask_that_cannot_be_read_hides_the_whole_message(world, entry):
    world.add_conversation("c1", USER, answer("Call Sam at home", metadata={"masked_ranges": [entry]}))
    shown = world.read()["messages"][1]
    assert (shown["content"], shown["masked"]) == ("", "all")


@pytest.mark.parametrize("metadata", [
    {"masked_ranges": {"start": 5, "end": 8}}, {"masked_ranges": "5-8"}, {"masked_ranges": 5}, {"masked_ranges": True},
    {"masked": "true"}, {"masked": 1},
])
def test_a_mask_saved_in_another_form_hides_the_whole_message(world, metadata):
    world.add_conversation("c1", {**USER, "metadata": metadata}, answer("Call Sam at home", metadata=metadata))
    for shown in world.read()["messages"]:
        assert (shown["content"], shown["masked"]) == ("", "all")


@pytest.mark.parametrize("ranges", [[], None, {}, ""])
def test_an_empty_mask_hides_nothing(world, ranges):
    world.add_conversation("c1", USER, answer("Call Sam at home", metadata={"masked": False, "masked_ranges": ranges}))
    shown = world.read()["messages"][1]
    assert shown["content"] == "Call Sam at home" and "masked" not in shown


def test_a_mask_that_cuts_a_citation_marker_leaves_no_name_behind(world):
    text = f"Fired (Source: HR plan.docx, Page: 4) [#{DOC_Y}_4]. Done."
    start = text.index("Page")
    world.add_conversation("c1", USER, answer(
        text, hybrid_citations=[THEIRS], metadata={"masked_ranges": [{"start": start, "end": start + 4}]},
    ))
    shown = world.read()["messages"][1]
    assert "HR" not in json.dumps(shown) and DOC_Y not in json.dumps(shown)
    assert shown["content"] == f"Fired {MASKED}. Done."


def test_messages_that_are_not_part_of_the_conversation_are_left_out(world):
    world.add_conversation(
        "c1", USER,
        answer("old", metadata={"thread_info": {"active_thread": False}}),
        answer("gone", metadata={"is_deleted": True}),
        answer("artifact", metadata={"is_generated_chat_artifact": True}),
        {"role": "assistant_artifact", "content": "tool data"},
        {"role": "safety", "content": "the blocked words"},
        answer("current"),
    )
    shown = world.read()["messages"]
    assert [entry["content"] for entry in shown] == [
        "Who paid?", "This message was blocked by content safety.", "current",
    ]


def test_a_removed_reply_stays_removed(world):
    from content_screening.contracts import ScreeningError

    marked = answer("the original", metadata={"content_moderation": {"removed": True}})
    world.add_conversation("c1", USER, marked)
    world.refresh = lambda message: {**message, "content": "Reply removed."}
    assert world.read()["messages"][1]["content"] == "Reply removed."

    def unavailable(_message):
        raise ScreeningError("no")

    world.refresh = unavailable
    assert world.read()["messages"][1]["content"] == "This message is not available."


@pytest.mark.parametrize("scope", ["workspace_turns", "unknown", None])
def test_only_turns_that_used_the_group_are_shown_when_restricted(world, scope):
    world.settings["conversation_access_content_scope"] = scope
    world.add_conversation(
        "c1", {"role": "file", "filename": "before.txt"},
        {**USER, "content": "ours?"}, answer("ours", hybrid_citations=[OURS]),
        {**USER, "content": "theirs?"}, answer("theirs", hybrid_citations=[THEIRS]),
        {**USER, "content": "chat"}, answer("chat"),
    )
    shown = world.read()
    assert [entry["content"] for entry in shown["messages"]] == ["ours?", "ours"]
    assert (shown["content_scope"], shown["hidden_turn_count"]) == ("workspace_turns", 3)


def test_a_shared_conversation_names_who_said_what(world):
    world.add_usage("s1", kind="collaboration", documents=(DOC_X,))
    world.add_grant(conversations=("s1",))
    world.shared.add({"id": "s1", "created_by_user_id": "sam", "title": "Team"})
    world.shared_messages.add(
        {"id": "a", "conversation_id": "s1", "role": "user", "timestamp": "1", "content": "Hi",
         "metadata": {"sender": {"display_name": "Kim"}}},
        {"id": "b", "conversation_id": "s1", "role": "user", "timestamp": "2", "content": "[FILE_SHARED] diary.txt",
         "filename": "diary.txt", "metadata": {"source_role": "file"}},
    )
    shown = world.read(conversation_id="s1")
    assert shown["messages"][0]["author"] == "Kim"
    assert (shown["messages"][1]["role"], shown["messages"][1]["file_name"]) == ("file", "diary.txt")


def test_a_conversation_shared_since_needs_its_own_approval(world):
    world.add_conversation("c1", USER, collaboration_conversation_id="s1")
    with pytest.raises(world.access.ConversationAccessError) as caught:
        world.read()
    assert caught.value.status_code == 404


def test_a_conversation_that_is_gone_reads_as_deleted(world):
    with pytest.raises(world.access.ConversationAccessError) as caught:
        world.read()
    assert caught.value.status_code == 410


def test_a_very_long_conversation_says_it_was_cut(world, monkeypatch):
    monkeypatch.setattr(world.view, "MAX_MESSAGES_PER_VIEW", 2)
    world.add_conversation("c1", USER, answer(), USER)
    shown = world.read()
    assert len(shown["messages"]) == 2 and shown["truncated"] is True


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
