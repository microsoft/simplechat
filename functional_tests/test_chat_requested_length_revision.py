#!/usr/bin/env python3
# test_chat_requested_length_revision.py
"""
Functional test for the requested reply length in classic chat.
Version: 1.0.114
Implemented in: 1.0.114

This test ensures that classic chat reads a typed requested length ``{unit, value, bound}``
through one strict-schema model call, that the server counts the reply deterministically, that a
reply outside the accepted range (the K-01 shape: 1,388 words for "about 1,000") gets one
revision pass that is given the count and the target, that an in-range reply (the K-10 shape:
683 words for "around 600") and a request with no length are left unchanged with no revision
call, and that the chat routes start the read, tell the reply model the target, revise before
saving, and replace the streamed text on the page.
"""

import json
import os
import sys
import types

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.versioning import assert_app_version_at_least  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_ROOT = os.path.join(REPO_ROOT, "application", "single_app")
CHAT_ROUTE = os.path.join(APP_ROOT, "route_backend_chats.py")
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

import functions_requested_length as requested_length  # noqa: E402


def _response(content, usage=None):
    message = types.SimpleNamespace(content=content)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)], usage=usage)


class _RecordingCompletion:
    def __init__(self, contents):
        self.contents = list(contents)
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return _response(self.contents.pop(0))


def _words(count, word="lorem"):
    return " ".join([word] * count)


def _paragraphs(total_words, per_paragraph=100):
    paragraphs = []
    remaining = total_words
    while remaining > 0:
        size = min(per_paragraph, remaining)
        paragraphs.append(_words(size))
        remaining -= size
    return "## Heading words\n\n" + "\n\n".join(paragraphs)


def _length(value, bound="about", unit="words"):
    return {
        "contract_version": requested_length.REQUESTED_LENGTH_CONTRACT_VERSION,
        "unit": unit,
        "value": value,
        "bound": bound,
    }


def test_read_uses_strict_schema_and_returns_typed_length():
    """The read is one strict-schema call, and its answer becomes a typed length."""
    completion = _RecordingCompletion([json.dumps({
        "length_requested": True, "unit": "words", "value": 1000, "bound": "about",
    })])
    result = requested_length.read_requested_length(
        completion, "test-model", "Write me an essay of about a thousand words on river ecology.",
    )
    assert result == _length(1000)
    assert len(completion.calls) == 1
    response_format = completion.calls[0]["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    assert response_format["json_schema"]["schema"] == requested_length.REQUESTED_LENGTH_SCHEMA


def test_read_without_length_or_with_uncountable_unit_is_none():
    for answer in (
        {"length_requested": False, "unit": "other", "value": 0, "bound": "about"},
        {"length_requested": True, "unit": "other", "value": 2, "bound": "about"},
        {"length_requested": True, "unit": "words", "value": 0, "bound": "about"},
    ):
        completion = _RecordingCompletion([json.dumps(answer)])
        assert requested_length.read_requested_length(completion, "test-model", "Tell me about rivers.") is None


def test_read_failure_is_none():
    def failing(**_kwargs):
        raise TimeoutError("slow")

    assert requested_length.read_requested_length(failing, "test-model", "Write 500 words.") is None
    assert requested_length.read_requested_length(None, "test-model", "Write 500 words.") is None


def test_background_read_is_collected_once():
    completion = _RecordingCompletion([json.dumps({
        "length_requested": True, "unit": "words", "value": 600, "bound": "about",
    })])
    read = requested_length.start_requested_length_read(completion, "test-model", "Around 600 words, please.")
    assert read.result() == _length(600)
    assert read.result() == _length(600)
    assert len(completion.calls) == 1
    assert requested_length.RequestedLengthRead().result() is None


def test_count_is_deterministic_and_leaves_out_code_and_markdown_marks():
    text = "# Title here\n\n- one two\n\n| a | b |\n|---|---|\n\n```mermaid\ngraph TD; A-->B\n```\n\n**bold** words."
    # Title, here, one, two, a, b, **bold**, words.
    assert requested_length.count_reply_units(text, "words") == 8
    assert requested_length.count_reply_units("ab  cd\n\nef", "characters") == len("ab cd ef")


def test_accepted_ranges():
    assert requested_length.accepted_range(_length(1000)) == (800, 1200)
    assert requested_length.accepted_range(_length(600)) == (480, 720)
    assert requested_length.accepted_range(_length(200, "at_most")) == (0, 200)
    assert requested_length.accepted_range(_length(300, "at_least")) == (300, None)


def test_k01_shape_is_revised_into_range():
    """1,388 words for about 1,000 gets one revision given the count and the target."""
    reply = _paragraphs(1388)
    revised = _paragraphs(1010)
    completion = _RecordingCompletion([revised])
    text, record, _usage = requested_length.fit_reply_to_requested_length(
        reply, _length(1000), create_completion=completion, model="test-model",
        user_message="Write an essay of about 1,000 words on river ecology.",
    )
    assert text == revised
    assert len(completion.calls) == 1
    payload = json.loads(completion.calls[0]["messages"][1]["content"])
    assert payload["counted"] == requested_length.count_reply_units(reply, "words")
    assert payload["counted"] > 1200
    assert payload["target"] == 1000
    assert payload["accepted_range"] == {"low": 800, "high": 1200}
    assert payload["reply"] == reply
    assert record["revised"] is True
    assert record["status"] == requested_length.STATUS_REVISED
    assert 800 <= record["final_count"] <= 1200


def test_k10_shape_in_range_is_untouched():
    """683 words for around 600 is inside 480-720: no revision call, same text."""
    reply = _paragraphs(681)
    assert requested_length.count_reply_units(reply, "words") == 683
    completion = _RecordingCompletion([])
    text, record, usage = requested_length.fit_reply_to_requested_length(
        reply, _length(600), create_completion=completion, model="test-model",
        user_message="Write an article of around 600 words.",
    )
    assert text == reply
    assert completion.calls == []
    assert usage is None
    assert record["status"] == requested_length.STATUS_IN_RANGE
    assert record["revised"] is False


def test_no_length_is_untouched():
    """A request with no length gets no record, no revision call and no system message."""
    reply = _paragraphs(1388)
    completion = _RecordingCompletion([])
    text, record, usage = requested_length.fit_reply_to_requested_length(
        reply, None, create_completion=completion, model="test-model", user_message="Tell me about rivers.",
    )
    assert (text, record, usage) == (reply, None, None)
    assert completion.calls == []
    assert requested_length.build_requested_length_system_message(None) is None


def test_revision_farther_from_range_keeps_original():
    reply = _paragraphs(1300)
    completion = _RecordingCompletion([_paragraphs(1600)])
    text, record, _usage = requested_length.fit_reply_to_requested_length(
        reply, _length(1000), create_completion=completion, model="test-model", user_message="About 1,000 words.",
    )
    assert text == reply
    assert record["revised"] is False
    assert record["status"] == requested_length.STATUS_REVISION_OUT_OF_RANGE


def test_failed_revision_keeps_original_and_says_so():
    def failing(**_kwargs):
        raise TimeoutError("slow")

    reply = _paragraphs(1388)
    text, record, _usage = requested_length.fit_reply_to_requested_length(
        reply, _length(1000), create_completion=failing, model="test-model", user_message="About 1,000 words.",
    )
    assert text == reply
    assert record["status"] == requested_length.STATUS_REVISION_FAILED


def test_system_message_gives_target_and_range():
    message = requested_length.build_requested_length_system_message(_length(1000))
    assert message["role"] == "system"
    assert "about 1,000 words" in message["content"]
    assert "between 800 and 1,200 words" in message["content"]


def test_chat_routes_wire_the_requested_length():
    with open(CHAT_ROUTE, encoding="utf-8") as handle:
        source = handle.read()
    assert source.count("requested_length_read = start_chat_turn_requested_length_read(") == 2
    assert source.count("maybe_append_requested_length_system_message(\n") == 3
    assert source.count("fit_chat_reply_to_requested_length(\n") == 2
    assert "{'replace_content': True, 'full_content': accumulated_content}" in source
    assert source.count("{'requested_length': requested_length_record} if requested_length_record else {}") == 2


def test_version():
    assert_app_version_at_least("1.0.114")


def run_all():
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    failures = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as error:
            failures += 1
            print(f"FAIL {test.__name__}: {error}")
            import traceback
            traceback.print_exc()
    return failures == 0


if __name__ == "__main__":
    sys.exit(0 if run_all() else 1)
