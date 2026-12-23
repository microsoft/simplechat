#!/usr/bin/env python3
# test_request_coverage_is_not_source_content.py
"""
Functional test for keeping the record of what was asked apart from what a source holds.
Version: 1.0.411
Implemented in: 1.0.411

This test ensures that the record beside a step's result (the query as sent, the link asked for, the
time a search was made) is never read as something its source said: an invite's time or a recipient
is still asked for when a search answered in prose, a search's own time or query is never accepted
as one, the operation's fingerprint does not move with the record, and neither a file, a copied
citation nor the content of an item that was not made takes anything from it.
"""

import importlib
import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_m365_actions import CONVERSATION, STEP, USER, env, world  # noqa: E402,F401 (fixtures)
from test_orchestration_operation_runtime import operations  # noqa: E402,F401 (fixture)

outcomes = importlib.import_module("functions_call_outcomes")
fields = importlib.import_module("functions_orchestration_person_fields")

SEARCHED_AT = "2026-12-22T10:00:00"
ADDRESS = "events@example.test"
PROSE = "The vendor has announced a webinar for early next year."


def _saved(query="vendor webinar date"):
    """A web search step's saved result: an answer in prose, and the record of the search."""
    record = outcomes.request_record(
        "returned", label="Web search", capability_id="web_search", request={"query": query}, count=1,
        current=outcomes.as_of(retrieved_at=SEARCHED_AT),
    )
    return {
        "version": "orchestration-gathered-content-v1", "capability_id": "web_search", "notes": [PROSE],
        "citations": [{"title": "Webinars", "url": "https://vendor.example/webinars"}],
        "request_coverage": outcomes.request_coverage([record]),
    }


def _inputs(recorded, query="vendor webinar date"):
    value = _saved(query)
    if not recorded:
        del value["request_coverage"]
    return {"webinar": outcomes.value_for_reader(value)}


def _gate(function, names, named_inputs):
    return fields.PersonFieldGate([{
        "function": function, "item": 1, "fields": {}, "reason": None, "missing": [],
        "found": [{"field": name, "source": "webinar"} for name in names],
    }], named_inputs=named_inputs, modes={function: fields.REVIEWED_MODE}, time_zone="UTC", zone_name=lambda name: name)


INVITE = {"subject": "Vendor webinar", "start_datetime": SEARCHED_AT, "end_datetime": SEARCHED_AT, "timezone": "UTC"}


@pytest.mark.parametrize("recorded", [False, True], ids=["without a record", "with its record"])
def test_an_invite_whose_time_the_search_did_not_give_is_asked_for(recorded):
    """"Find when the vendor webinar is and put it on my calendar", answered in prose."""
    gate = _gate("create_calendar_invite", ("start_datetime", "end_datetime"), _inputs(recorded))
    points, _names = gate.open_points("create_calendar_invite", INVITE)
    assert [point["field"] for point in points] == ["start_datetime", "end_datetime"]
    # Nobody to ask: the time the search was made is not the webinar's.
    refusal = gate.check("create_calendar_invite", INVITE)
    assert refusal["error"] == "person_field_changed"
    (left,) = gate.not_made()
    assert left["reason"] == fields.NOT_FOUND


@pytest.mark.parametrize("recorded", [False, True], ids=["without a record", "with its record"])
def test_an_address_that_was_only_searched_for_is_not_a_recipient_the_source_gave(recorded):
    gate = _gate("send_mail", ("to_recipients",), _inputs(recorded, query=ADDRESS))
    call = {"to_recipients": ADDRESS, "subject": "Hello"}
    points, _names = gate.open_points("send_mail", call)
    assert [point["field"] for point in points] == ["to_recipients"]
    assert gate.check("send_mail", call)["error"] == "person_field_changed"


def test_the_models_copy_keeps_the_record():
    given = _inputs(True)["webinar"]
    assert given["request_coverage"]["requests"][0]["as_of"]["value"] == SEARCHED_AT
    assert "request_coverage" not in outcomes.source_value(given)
    assert "request_coverage" not in outcomes.source_value(_saved())
    # Only the record's own shape is taken out.
    for value in ([1], "text", None, {"request_coverage": "a column"}, {"request_coverage": {"rows": 3}}):
        assert outcomes.source_value(value) is value


def test_the_fingerprint_of_an_operation_does_not_move_with_the_record(operations, monkeypatch):  # noqa: F811
    runtime = operations[0]
    monkeypatch.setattr(sys.modules["config"], "cosmos_orchestration_run_steps_container", None, raising=False)
    step = {"step_id": STEP, "capability_id": "action_invoke", "arguments": {"execution_intent": "operate"}}
    context = SimpleNamespace(run_id="run-2", conversation_id=CONVERSATION)

    def fingerprint(named_inputs):
        with runtime.operation_step_scope(step, context, USER, named_inputs) as journal:
            return journal.fingerprint

    before = fingerprint(_inputs(False))
    assert fingerprint(_inputs(True)) == before
    assert fingerprint({"webinar": _saved("another query")}) == before
    assert fingerprint({"webinar": {**_inputs(True)["webinar"], "notes": ["Another answer."]}}) != before


def test_a_file_a_citation_and_unsent_content_take_nothing_from_the_record():
    exports = importlib.import_module("functions_orchestration_export_sources")
    source = SimpleNamespace(
        recheck=lambda: None, _max_value_bytes=1, _reader=SimpleNamespace(read_value=lambda max_bytes: _saved()),
    )
    written = exports._ValueExportSource.read_value(source)
    assert written["notes"] == [PROSE] and "request_coverage" not in written

    content = fields.prepared_content(_inputs(True))
    assert PROSE in content and "vendor webinar date" not in content

    gathering = importlib.import_module("functions_answer_gathering")
    piece = {"updates": {"kind": "structured-v1", "value": _inputs(True)["webinar"]}}

    def cited(text):
        return json.dumps({"statements": [{"piece": "updates", "statement": "A webinar.", "citations": [text]}]})

    assert gathering.normalize_statements(cited("https://vendor.example/webinars"), piece)
    with pytest.raises(gathering.StatementsError, match="citation_not_in_piece"):
        gathering.normalize_statements(cited("vendor webinar date"), piece)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
