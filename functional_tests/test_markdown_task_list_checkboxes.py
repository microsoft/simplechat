#!/usr/bin/env python3
# test_markdown_task_list_checkboxes.py
"""
Functional test for clickable, saved markdown checklist checkboxes.
Version: 0.261.545
Implemented in: 0.261.545

A reply that contains a markdown task list (``- [ ]`` / ``- [x]``) showed read-only
checkboxes in chat. This test ensures that:

* ticking a box saves the state into the message markdown through
  ``POST /api/message/<id>/task-item``, matching the item by position, label and count and
  refusing a request that names no item;
* the rewrite keeps the content's length, so stored masked-range offsets stay valid;
* fenced code is never treated as a checklist;
* the Word export carries each item as a Word checkbox content control, and PowerPoint and
  PDF carry it as a ballot box glyph;
* the classic chat client enables the checkboxes and posts to the save route;
* the V2 client numbers the boxes, makes them clickable only for a saved reply in a personal
  conversation and saves through the same route (its numbering and markdown matching run in
  ``test_v2_markdown_task_list_logic.mjs``).

The route and export checks run in a fresh process with the real application modules and
in-memory Cosmos containers (``test_support.offline_bootstrap``). Checks raise rather than
assert, so they also run under optimized Python.
"""

import io
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / "application" / "single_app"
sys.path.insert(0, str(ROOT / "functional_tests"))
sys.path.insert(0, str(APP_ROOT))

from functions_markdown_task_lists import (  # noqa: E402
    TASK_CHECKED_GLYPH,
    TASK_LIST_ERROR_MESSAGES,
    TASK_UNCHECKED_GLYPH,
    TaskListItemError,
    find_task_list_items,
    normalize_task_label,
    render_task_list_markers_as_glyphs,
    set_task_list_item_state,
)
from test_support.versioning import assert_app_version_at_least  # noqa: E402

IMPLEMENTED_IN = "0.261.545"
PROBE_FLAG = "--probe"
PROBE_OK = "TASK_LIST_PROBE_OK"

USER = "user-owner"
CONVERSATION = "conversation-1"
MESSAGE = "conversation-1_assistant"

SAMPLE = (
    "## Launch checklist\n\n"
    "- [ ] Draft outline\n"
    "- [x] Book room\n"
    "  - [ ] Order **snacks**\n\n"
    "```markdown\n- [ ] not a task\n```\n"
    "> - [X] Quoted item\n\n"
    "1. [ ] Numbered item\n"
    "- [ ]\n"
)


def check(condition, message):
    """Raise rather than assert, so the check survives python -O."""
    if not condition:
        raise AssertionError(message)


def test_version_is_at_least_the_implementing_release():
    assert_app_version_at_least(IMPLEMENTED_IN)


def test_items_outside_code_fences_are_found():
    items = find_task_list_items(SAMPLE)
    labels = [item["label"] for item in items]
    check(
        labels == ["Draft outline", "Book room", "Order **snacks**", "Quoted item", "Numbered item"],
        f"Unexpected items: {labels}",
    )
    check([item["checked"] for item in items] == [False, True, False, True, False], "Wrong states")
    for item in items:
        check(SAMPLE[item["state_offset"]] in " xX", "state_offset must point between the brackets")


def test_setting_an_item_keeps_length_and_changes_only_that_item():
    updated = set_task_list_item_state(SAMPLE, 0, True, "Draft outline", 5)
    check(len(updated) == len(SAMPLE), "The rewrite must keep the content length")
    check("- [x] Draft outline" in updated, "The first item was not ticked")
    check("- [x] Book room" in updated and "```markdown\n- [ ] not a task" in updated, "Other text changed")

    cleared = set_task_list_item_state(SAMPLE, 1, False, "Book room", 5)
    check("- [ ] Book room" in cleared, "The second item was not cleared")


def test_rendered_label_text_matches_markdown_label():
    # The browser sends the visible text, without the markdown emphasis.
    updated = set_task_list_item_state(SAMPLE, 2, True, "Order snacks", 5)
    check("  - [x] Order **snacks**" in updated, "Label match ignored markdown formatting")


def test_label_decides_when_positions_disagree():
    # The chat saw one fewer checkbox before this item than the markdown holds.
    updated = set_task_list_item_state(SAMPLE, 2, True, "Quoted item", 4)
    check("> - [x] Quoted item" in updated, "The label did not pick the item")


def test_count_decides_when_the_label_was_transformed():
    updated = set_task_list_item_state(SAMPLE, 4, True, "Numbered item [1]", 5)
    check("1. [x] Numbered item" in updated, "A matching count did not pick the item by position")


def test_a_request_that_names_no_item_is_refused():
    for args, code in (
        ((SAMPLE, 7, True, "Nothing", 9), "task_item_not_found"),
        (("No list here", 0, True, "x", 1), "no_task_items"),
        ((SAMPLE, -1, True, "Draft outline", 5), "invalid_index"),
        ((SAMPLE, 0, "yes", "Draft outline", 5), "invalid_checked"),
    ):
        try:
            set_task_list_item_state(*args)
        except TaskListItemError as error:
            check(error.code == code, f"Expected {code}, got {error.code}")
        else:
            raise AssertionError(f"Expected {code} for {args[1:]}")


def test_deeply_quoted_lines_parse_in_linear_time():
    # A run of block quote markers with whitespace between them once backtracked
    # exponentially (CodeQL: inefficient regular expression).
    import time

    hostile = ">" + "\t>" * 5000 + " not a list"
    started = time.perf_counter()
    check(find_task_list_items(hostile) == [], "A quoted line without a marker is not an item")
    check(find_task_list_items("> >\t> - [x] Deep item\n")[0]["label"] == "Deep item", "Nested quotes still match")
    check(time.perf_counter() - started < 1.0, "Quote prefixes must parse in linear time")


def test_label_normalization_strips_links_in_linear_time():
    # A link pattern once backtracked over long runs of brackets (CodeQL: polynomial regex).
    import time

    check(normalize_task_label("See [the plan](https://x.test/a) **now**!") == "seetheplannow",
          "Link text must be kept and the target dropped")
    check(normalize_task_label("[a] [b](c") == "abc", "Unclosed links leave their text")
    started = time.perf_counter()
    for hostile in ("[" + "[\\" * 50000, "[](" * 50000, "[" * 100000):
        normalize_task_label(hostile)
    check(time.perf_counter() - started < 1.0, "Label normalization must run in linear time")


def test_glyph_rendering_for_exports():
    rendered = render_task_list_markers_as_glyphs(SAMPLE)
    check(f"- {TASK_UNCHECKED_GLYPH} Draft outline" in rendered, "Unchecked glyph missing")
    check(f"- {TASK_CHECKED_GLYPH} Book room" in rendered, "Checked glyph missing")
    check("```markdown\n- [ ] not a task\n```" in rendered, "Fenced code must stay as written")


def test_route_and_client_wiring():
    chats_source = (APP_ROOT / "route_backend_chats.py").read_text(encoding="utf-8")
    route_match = re.search(
        r"@bp\.route\('/api/message/<message_id>/task-item', methods=\['POST'\]\)\s*\n"
        r"\s*@swagger_route\(security=get_auth_security\(\)\)\s*\n"
        r"\s*@login_required\s*\n\s*@user_required",
        chats_source,
    )
    check(route_match, "The task-item route must carry swagger_route, login_required and user_required")

    messages_source = (APP_ROOT / "static" / "js" / "chat" / "chat-messages.js").read_text(encoding="utf-8")
    check("from './chat-task-lists.js'" in messages_source, "chat-messages.js must import chat-task-lists.js")
    check(messages_source.count("enableTaskListCheckboxes(messageDiv)") >= 2, "Both render paths must enable checkboxes")

    task_source = (APP_ROOT / "static" / "js" / "chat" / "chat-task-lists.js").read_text(encoding="utf-8")
    check("/task-item`" in task_source, "The client must post to the task-item route")
    check("isCollaborationConversation" in task_source, "Shared conversations must stay read-only")


def test_v2_client_wiring():
    v2_src = ROOT / "application" / "v2_ui" / "src"
    markdown_source = (v2_src / "components" / "chat" / "AssistantMarkdown.tsx").read_text(encoding="utf-8")
    check("rehypeTaskListItems" in markdown_source, "AssistantMarkdown must number checklist boxes")
    check("readTaskItem(node)" in markdown_source, "The input renderer must read the stamped item")
    check("onToggleTaskItem={streaming ? undefined : onToggleTaskItem}" in markdown_source,
          "A streaming reply must keep its boxes read-only")

    list_source = (v2_src / "components" / "chat" / "MessageList.tsx").read_text(encoding="utf-8")
    check("onToggleTaskItem={taskItemsEditable ? toggleTaskItem : undefined}" in list_source,
          "MessageList must pass the toggle only where boxes can be saved")
    check(re.search(r"taskItemsEditable = personalConversation\s*&& message\.role === 'assistant'", list_source),
          "Only assistant replies in personal conversations are editable")

    endpoints_source = (v2_src / "lib" / "endpoints.ts").read_text(encoding="utf-8")
    check("/task-item`" in endpoints_source, "The V2 client must post to the task-item route")

    store_source = (v2_src / "stores" / "chatStore.ts").read_text(encoding="utf-8")
    check("setTaskListItem: async" in store_source, "The chat store must save checklist changes")
    check("updateContent(!checked);" in store_source, "A refused save must put the box back")


# --------------------------------------------------------------------------------------
# Probe: real modules, in-memory Cosmos
# --------------------------------------------------------------------------------------

def _container(items):
    """The shared in-memory container, which answers point reads as the SDK does."""
    from test_support.offline_bootstrap import OfflineContainer

    container = OfflineContainer()
    for item in items:
        container.upsert_item(item)
    return container


def run_probe():
    from contextlib import ExitStack
    from unittest.mock import patch

    from flask import Flask

    from test_support.offline_bootstrap import offline_app_imports

    sys.path.insert(0, str(ROOT / "functional_tests"))

    with offline_app_imports(), ExitStack() as stack:
        import route_backend_chats as chats
        import functions_personal_conversation_access as conversation_access
        import route_backend_conversation_export as export

        messages = _container([
            {"id": MESSAGE, "conversation_id": CONVERSATION, "role": "assistant", "content": SAMPLE},
            {"id": "user-msg", "conversation_id": CONVERSATION, "role": "user", "content": "- [ ] mine"},
        ])
        conversations = _container([{"id": CONVERSATION, "user_id": USER}])

        for decorator in ("login_required", "user_required"):
            stack.enter_context(patch.object(chats, decorator, lambda function: function))
        for name, value in {
            "get_current_user_id": lambda: USER,
            "cosmos_messages_container": messages,
            "cosmos_conversations_container": conversations,
            "persist_chat_reply": lambda container, document, *a, **k: container.upsert_item(document),
        }.items():
            stack.enter_context(patch.object(chats, name, value))
        stack.enter_context(patch.object(conversation_access.config, "cosmos_conversations_container", conversations))

        app = Flask("task-list-probe")
        app.config["TESTING"] = True
        chats.register_route_backend_chats(app)
        client = app.test_client()

        def post(message_id, **body):
            return client.post(f"/api/message/{message_id}/task-item", json={"conversation_id": CONVERSATION, **body})

        response = post(MESSAGE, index=0, checked=True, label="Draft outline", total=5)
        check(response.status_code == 200, f"Save failed: {response.status_code} {response.get_data(as_text=True)}")
        check("- [x] Draft outline" in messages.items[MESSAGE]["content"], "The tick was not stored")

        response = post(MESSAGE, index=1, checked=False, label="Book room", total=5)
        check(response.status_code == 200, "Clearing failed")
        check("- [ ] Book room" in messages.items[MESSAGE]["content"], "The clear was not stored")

        response = post(MESSAGE, index=9, checked=True, label="Nothing", total=12)
        check(response.status_code == 409, f"An unknown item must be refused, got {response.status_code}")
        check(
            response.get_json() == {
                "error": TASK_LIST_ERROR_MESSAGES["task_item_not_found"],
                "code": "task_item_not_found",
            },
            "A refusal must send the fixed message for its code",
        )

        response = post("user-msg", index=0, checked=True, label="mine", total=1)
        check(response.status_code == 400, "A user's own message must not be rewritten")

        response = client.post(f"/api/message/{MESSAGE}/task-item", json={"index": 0, "checked": True})
        check(response.status_code == 400, "conversation_id is required")

        stored = dict(messages.items[MESSAGE], timestamp="2026-12-02")

        docx_bytes = export._message_to_docx_bytes(stored)
        document_xml = zipfile.ZipFile(io.BytesIO(docx_bytes)).read("word/document.xml").decode("utf-8")
        states = re.findall(r'<w14:checked w14:val="(\d)"/>', document_xml)
        # Word flattens a block quote to text, so the quoted item keeps its glyph instead.
        check(states == ["1", "0", "0", "0"], f"Word checkbox states were {states}")
        check(f"{TASK_CHECKED_GLYPH} Quoted item" in document_xml, "The quoted item lost its checkbox")
        check('xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"' in document_xml,
              "The w14 namespace must be declared")

        bullets = export._extract_structured_powerpoint_bullets(export._render_message_export_content(stored), 12)
        check(f"{TASK_CHECKED_GLYPH} Draft outline" in bullets, f"PowerPoint bullets were {bullets}")
        check(f"{TASK_UNCHECKED_GLYPH} Book room" in bullets, f"PowerPoint bullets were {bullets}")

        import fitz

        pdf_bytes = export._conversation_to_pdf_bytes({
            "conversation": {"title": "Checklist"},
            "messages": [{
                "is_transcript_message": True, "role": "assistant", "label": "Assistant",
                "speaker_label": "AI", "content_text": stored["content"],
            }],
        })
        pdf_text = "".join(page.get_text() for page in fitz.open(stream=pdf_bytes, filetype="pdf"))
        check(f"{TASK_CHECKED_GLYPH} Draft outline" in pdf_text, "PDF lost the checked box")
        check(f"{TASK_UNCHECKED_GLYPH} Book room" in pdf_text, "PDF lost the unchecked box")

    print(PROBE_OK)


def test_save_route_and_exports_with_real_modules():
    environment = dict(os.environ, PYTHONIOENCODING="utf-8")
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), PROBE_FLAG],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
        env=environment,
    )
    if result.returncode != 0 or PROBE_OK not in result.stdout:
        raise AssertionError(
            f"Probe failed (exit={result.returncode}).\nSTDOUT tail:\n{result.stdout[-4000:]}\n"
            f"STDERR tail:\n{result.stderr[-6000:]}"
        )


if __name__ == "__main__":
    if PROBE_FLAG in sys.argv:
        run_probe()
        sys.exit(0)

    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as error:  # noqa: BLE001 - report every failure
            failed += 1
            print(f"FAIL {test.__name__}: {error}")
    sys.exit(1 if failed else 0)
