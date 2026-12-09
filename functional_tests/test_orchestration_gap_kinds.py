#!/usr/bin/env python3
# test_orchestration_gap_kinds.py
"""
Functional test for what would fill a gap an answer states, and for what the answer check checks.
Version: 1.0.132
Implemented in: 1.0.132

This test ensures that:

- a gap an answer states has a kind the check types: a chart, diagram, image or file the
  request asks to be made (``deliverable_missing``), information only the person can supply
  (``person_only``), or information a source could hold (``information_missing``). It is read
  from the items, the deliverables of the approved plan and the labels call, never the wording;
- only an information gap holds the answer to gather again, and only while there is something the
  attempt did not read: a document the person selected that its plan does not read, or the web
  when its plan read none of it and the turn may use it. With nothing new, the answer is delivered
  at once with the gap stated. A missing deliverable is made by its own step: a render step runs
  (OWEB-02), and a missing chart is drawn again by the answer step (W-09). A gap only the person
  can fill is delivered at once, with nothing gathered and no other attempt, and the reply's note
  names what only the person can give (OWEB-06);
- a plan that follows a held answer must read what the attempt did not;
- the citation markers the server wrote are taken out of what the claim check labels and checks
  (OIG-08), and the check is given the turn's own context, so a line naming who an answer was
  prepared for is checked against who asked (USFS-08).

In run 20, 14 answers were held to gather again, all on the first attempt; three closed their
gap and a held turn took a median of 503 s. In the full turns the models are the only stubs on the
request's path; storage is in memory and the network is blocked.
"""

import importlib
import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_gather_again import (  # noqa: E402
    ANSWER, FACTS, ON, _admit_as_if_the_plan_gathered, _check_reply,
)
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.orchestration_harness_execution import (  # noqa: E402
    compose_step, input_binding, render_step,
)

claims = importlib.import_module("functions_claim_check")
completeness = importlib.import_module("functions_task_completeness")
composition = importlib.import_module("functions_orchestration_composition")
deliverables = importlib.import_module("functions_orchestration_deliverables")
progress = importlib.import_module("functions_orchestration_progress")
successor = importlib.import_module("functions_orchestration_plan_successor")

PERSON = "Example Person"
MARKER = "(Source: interview-planning.md, Page: 1) [#doc_1_1]"


def _source(*parts):
    """The text of a file of the application, read and closed."""
    with open(os.path.join(str(APP_ROOT), *parts), encoding="utf-8") as handle:
        return handle.read()


class Checker:
    """The claim check's model, answering each call from what the test gives it.

    ``labels`` maps an answer part's text to its ``(role, addresses)``; ``person_only`` are the
    texts of the parts the labels call names as what only the person can supply; ``supports``
    maps a part's text to the piece that supports it. Every other claim is silent.
    """

    def __init__(self, items, labels, *, person_only=(), supports=None):
        self.items, self.labels, self.person_only = items, labels, set(person_only)
        self.supports = supports or {}
        self.calls = []

    def __call__(self, messages, stage, *, response_format=None):
        payload = json.loads(messages[-1]["content"])
        self.calls.append((stage, payload, response_format))
        if stage == "completeness_claim_items":
            return json.dumps({"items": self.items})
        if stage == "completeness_claim_labels":
            texts = self._texts(payload)
            return json.dumps({
                "labels": {
                    unit_id: {
                        "role": self.labels[texts[unit_id]][0], "addresses": list(self.labels[texts[unit_id]][1]),
                        "rests_on": [],
                    }
                    for unit_id in payload["label"]
                },
                "person_only": [unit_id for unit_id in payload["label"] if texts[unit_id] in self.person_only],
            })
        if stage == "completeness_claim_evidence":
            verdicts = {}
            for claim in payload["claims"]:
                piece = self.supports.get(claim["text"])
                verdicts[claim["id"]] = {
                    "verdict": "supports" if piece in payload["evidence"] else "silent",
                    "piece": piece if piece in payload["evidence"] else "", "wording": "",
                }
            return json.dumps({"verdicts": verdicts})
        if stage == "completeness_claim_conclusions":
            return json.dumps({"conclusions": {
                item["id"]: {"follows": True, "reason": ""} for item in payload["conclusions"]
            }})
        raise AssertionError(f"Unexpected stage {stage}")

    @staticmethod
    def _texts(payload):
        """Each part's text by its id, read from the numbered answer the labels call is given."""
        texts, marked = {}, payload["answer"]
        for piece in marked.split("⟦")[1:]:
            unit_id, _, rest = piece.partition("⟧")
            texts[unit_id] = rest.split("\n")[0].strip()
        return texts

    def stage(self, name):
        return [(payload, response_format) for stage, payload, response_format in self.calls if stage == name]


def _assess(answer, checker, *, request, delivers=(), evidence=None, **options):
    requirements, record = claims.assess_claims(
        answer, instruction={"approved_request": request, "this_step_delivers": list(delivers)},
        contract={"knowledge_basis": "sources"}, evidence=evidence or {"results": "FY2024 deficit: $1.8 trillion."},
        invoke=checker, obligations=completeness.NARRATIVE_OBLIGATIONS, stated_gaps=True, **options,
    )
    return {item["id"]: item for item in requirements}, record


# ------------------------------------------------------------------------------------------
# What would fill a gap is the check's own typed outcome
# ------------------------------------------------------------------------------------------

CHART_DELIVERS = [
    {"id": "answer", "relation": "delivers", "kind": "answer", "description": "The answer."},
    {"id": "deficit_chart", "relation": "delivers", "kind": "chart", "description": "A chart of the deficits."},
]
FOUND = "The FY2024 deficit was $1.8 trillion."
NO_CHART = "The chart is not included because the results do not give the later years."


def test_a_gap_is_typed_from_the_items_the_deliverables_and_the_labels():
    print("Testing what would fill a gap an answer states...")
    kinds = {"answer": "answer", "deficit_chart": "chart", "word_report": "file"}
    # An item only a chart or a file provides is a missing deliverable, with its id (W-09, OWEB-02).
    assert claims.gap_of({"deliverables": ["deficit_chart"]}, [{}], kinds) == ("deliverable_missing", ["deficit_chart"])
    assert claims.gap_of({"deliverables": ["word_report"]}, [{}], kinds) == ("deliverable_missing", ["word_report"])
    # An item the text answer provides as well is information, and so is one with no deliverable.
    assert claims.gap_of({"deliverables": ["answer", "deficit_chart"]}, [{}], kinds) == ("information_missing", [])
    assert claims.gap_of({"deliverables": ["elsewhere"]}, [{}], kinds) == ("information_missing", [])
    assert claims.gap_of({}, [{}], kinds) == ("information_missing", [])
    # What only the person can supply, as the labels call says of a part that states the gap (OWEB-06).
    assert claims.gap_of({}, [{}, {"person_only": True}], kinds) == ("person_only", [])

    # The W-09 shape, through the check: the chart the request asks for is what is missing.
    checker = Checker(
        [
            {"what": "The deficits for FY2024 to FY2026", "request_parts": ["r1"], "deliverables": ["answer"]},
            {"what": "A chart of the deficits", "request_parts": ["r2"], "deliverables": ["deficit_chart"]},
        ],
        {FOUND: ("source", ["i1"]), NO_CHART: ("absence", ["i2"])}, supports={FOUND: "results"},
    )
    requirements, record = _assess(
        f"{FOUND} {NO_CHART}", checker, delivers=CHART_DELIVERS,
        request="What were the deficits for FY2024 to FY2026? Show them in a chart.",
    )
    requested = requirements["requested_content"]
    assert (requested["status"], requested["met_by"]) == ("satisfied", "stated_gap")
    assert (requested["gap_kinds"], requested["gap_deliverables"]) == (["deliverable_missing"], ["deficit_chart"])
    assert record["counts"]["person_only_claim_count"] == 0
    assert "person_only_shown" not in requested
    # The labels call says which parts only the person can supply, from the parts it may name.
    [(_payload, labels_format)] = checker.stage("completeness_claim_labels")
    schema = labels_format["json_schema"]["schema"]
    assert schema["required"] == ["labels", "person_only"]
    assert schema["properties"]["person_only"]["items"]["enum"] == ["u1", "u2"]

    # The OWEB-06 shape: where the person is, which no source holds.
    rule = "Flights within five miles of an airport need an authorization."
    where = "Your location was not given, so the answer cannot say whether that applies to you."
    checker = Checker(
        [{"what": "Whether the person may fly where they are", "request_parts": ["r1"]}],
        {rule: ("source", ["i1"]), where: ("absence", ["i1"])}, person_only=(where,),
        supports={rule: "results"},
    )
    requirements, record = _assess(
        f"{rule} {where}", checker, request="Can I fly my drone where I am today?",
        evidence={"results": "Flights within five miles of an airport need an authorization."},
    )
    requested = requirements["requested_content"]
    assert (requested["met_by"], requested["gap_kinds"], requested["gap_deliverables"]) == (
        "stated_gap", ["person_only"], [],
    )
    assert record["person_only"] and record["counts"]["person_only_claim_count"] == 1
    # What the reply's note asks for: the requested item and the answer's own words for what is missing.
    assert requested["person_only_shown"] == [f'For "Whether the person may fly where they are": "{where}"']

    # A part named that is not labeled absence is not one; a reply without the list is not used.
    units = [{"id": "u1", "text": rule}, {"id": "u2", "text": where}]
    labels = {"u1": {"role": "source"}, "u2": {"role": "absence"}}
    assert claims.normalize_person_only({"person_only": ["u1", "u2"]}, units, labels) == ["u2"]
    with pytest.raises(claims.ClaimCheckError) as refused:
        claims.normalize_person_only({}, units, labels)
    assert refused.value.details == {"reply_rule": "person_only_invalid"}
    print("Test passed!")


def test_a_stated_gap_saved_before_its_kinds_is_read_as_information():
    print("Testing a stated gap a check saved before 1.0.132...")
    state = {"status": "complete", "requirements": [{
        "id": "requested_content", "requirement": "Answer what was asked.", "status": "satisfied",
        "met_by": "stated_gap", "reason": "The answer says the figure is not in the register.",
    }]}
    [gap] = completeness.stated_gap_requirements(state)
    assert (gap["gap_kinds"], gap["gap_deliverables"]) == (["information_missing"], [])
    print("Test passed!")


def test_the_reply_asks_the_person_for_what_only_they_can_give():
    """OWEB-06: no form follows a run, so the reply's note is the ask."""
    print("Testing the note for a gap only the person can fill...")
    line = 'For "The local forecast for the exercise area": "No location for the exercise is named."'
    state = {"version": 2, "status": "complete", "policy": {}, "requirements": [
        {"id": "requested_content", "requirement": "Answer what was asked.", "status": "satisfied",
         "met_by": "stated_gap", "reason": "", "gap_kinds": ["person_only"], "gap_deliverables": [],
         "person_only_shown": [line]},
        {"id": "supported_claims", "requirement": "Every claim holds.", "status": "satisfied",
         "met_by": "answer", "reason": ""},
    ]}
    report = completeness.public_completeness_report(state)
    assert report["requirements"][0]["person_only_shown"] == [line]
    assert completeness.person_only_note([report]) == completeness.PERSON_ONLY_NOTE_HEADING + "\n- " + line
    # The whole-answer check has no item lines: the requirement is named instead.
    whole = {"requirements": [{
        "id": "where", "requirement": "Say where the exercise takes place.", "status": "satisfied",
        "met_by": "stated_gap", "gap_kinds": ["person_only"],
    }]}
    assert completeness.person_only_note([whole]) == (
        completeness.PERSON_ONLY_NOTE_HEADING + "\n- Say where the exercise takes place."
    )
    # A gap of any other kind, and a requirement the answer met, ask nothing.
    for changed in (
        {"gap_kinds": ["information_missing"]}, {"gap_kinds": ["deliverable_missing"]},
        {"met_by": "answer"}, {"status": "missing"},
    ):
        other = {"requirements": [{**whole["requirements"][0], **changed}]}
        assert completeness.person_only_note([other]) == ""
    assert completeness.person_only_note([None, {}, {"requirements": None}]) == ""
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# Only an information gap holds the answer, and only while there is something new to read
# ------------------------------------------------------------------------------------------

def _gap(*kinds):
    return {"id": "requested_content", "gap_kinds": list(kinds)}


NOTHING_NEW = {"unread_sources": [], "unused_capabilities": []}


def test_what_would_fill_a_gap_decides_whether_the_answer_is_held():
    print("Testing the hold decision for each kind of gap...")
    unread = {"unread_sources": ["doc-brief"], "unused_capabilities": []}
    unused = {"unread_sources": [], "unused_capabilities": ["deep_research"]}
    decide = progress.gap_not_held_reason
    # A missing chart or file is made by its own step, whatever there is to read (W-09, OWEB-02).
    assert decide([_gap("deliverable_missing")], unread) == progress.GAP_NOT_HELD_DELIVERABLE
    assert progress.GAP_NOT_HELD_DELIVERABLE == "deliverable_made_by_its_step"
    # Only the person can say where they are (OWEB-06).
    assert decide([_gap("person_only")], unread) == progress.GAP_NOT_HELD_PERSON_ONLY == "person_only"
    assert decide([_gap("person_only"), _gap("deliverable_missing")], unread) == "person_only"
    # Information is held for another gather only while there is something the attempt did not read.
    assert decide([_gap("information_missing")], NOTHING_NEW) == progress.GAP_NOT_HELD_NOTHING_NEW
    assert progress.GAP_NOT_HELD_NOTHING_NEW == "nothing_new_to_gather"
    assert decide([_gap("information_missing")], None) == "nothing_new_to_gather"
    assert decide([_gap("information_missing")], unread) is None
    assert decide([_gap("information_missing")], unused) is None
    assert decide([_gap("information_missing", "person_only")], unread) is None
    assert decide([_gap("deliverable_missing"), _gap("information_missing")], NOTHING_NEW) == "nothing_new_to_gather"
    # A stated gap without kinds, as a check saved it before 1.0.132, is information.
    assert decide([{"id": "requested_content"}], unread) is None

    # What the attempt did not read: the selected documents its plan does not read, and the web
    # when its plan read none of it. A capability that reads no source of the question is always
    # offered, so it never counts; nor does a deeper read of the web after a web search.
    assert progress.public_web_capability_ids() == {"web_search", "url_fetch", "deep_research"}
    offered = [
        "web_search", "deep_research", "document_search", "document_analyze", "tabular_inspect",
        "conversation_search", "conversation_read", "document_inspect", "action_invoke", "compose",
    ]
    documents_only = [
        {"step_id": "find", "capability_id": "document_search", "enabled": True},
        {"step_id": "off", "capability_id": "web_search", "enabled": False},
        {"step_id": "write", "capability_id": "compose", "enabled": True},
    ]
    assert progress.gather_again_new(
        documents_only, selected_document_ids=["doc-plan", "doc-brief"], read_document_ids=["doc-plan"],
        available_capability_ids=offered,
    ) == {"unread_sources": ["doc-brief"], "unused_capabilities": ["deep_research", "web_search"]}
    # A web capability the turn may not use is not new.
    assert progress.gather_again_new(
        documents_only, selected_document_ids=["doc-plan"], read_document_ids=["doc-plan"],
        available_capability_ids=["document_search", "conversation_search"],
    ) == NOTHING_NEW
    # A plan that searched the web has read it (W-09, OWEB-01): deep research is not new.
    searched = [{"step_id": "look", "capability_id": "web_search", "enabled": True}, documents_only[2]]
    assert progress.gather_again_new(searched, available_capability_ids=offered) == NOTHING_NEW
    researched = [{"step_id": "dig", "capability_id": "deep_research", "enabled": True}, documents_only[2]]
    assert progress.gather_again_new(researched, available_capability_ids=offered) == NOTHING_NEW
    assert progress.gather_again_new(documents_only) == NOTHING_NEW
    print("Test passed!")


def test_a_missing_chart_is_drawn_again_by_the_answer_step_not_gathered_for():
    """W-09: the chart is redrawn by the answer step once the answer is delivered."""
    print("Testing the chart a delivered answer did not show...")
    plan = {
        "deliverables": [{
            "id": "deficit_chart", "kind": "chart", "requested": "explicit", "status": "planned",
            "description": "A chart of the deficits.",
        }],
        "steps": [
            {"step_id": "find_deficits", "capability_id": "web_search", "enabled": True, "role": "gather",
             "inputs": {}, "arguments": {"query": "federal deficit by year"}, "outputs": []},
            {"step_id": "draft_answer", "capability_id": "compose", "enabled": True, "delivers": ["deficit_chart"],
             "outputs": [{"name": "answer", "kind": "markdown-v1"}], "inputs": {}, "arguments": {}},
        ],
        "final_response": input_binding("draft_answer"),
    }
    prose = f"{FOUND} {NO_CHART}"
    # Held, the answer step has not completed, so nothing draws the chart: it waits for a gather.
    states, redraw = deliverables.visual_delivery(plan, {"find_deficits": "completed", "draft_answer": "failed"}, "", {})
    assert states[0]["state"] == "not_delivered" and redraw == []
    # Delivered, the step that makes the chart is the one a retry runs again.
    states, redraw = deliverables.visual_delivery(plan, {"find_deficits": "completed", "draft_answer": "completed"}, prose, {})
    assert states[0]["state"] == "not_delivered" and redraw == ["draft_answer"]
    assert progress.gap_not_held_reason(
        [_gap("deliverable_missing")], {"unread_sources": [], "unused_capabilities": ["deep_research"]},
    ) == "deliverable_made_by_its_step"
    print("Test passed!")


def _reply(kind):
    reply = json.loads(_check_reply("stated_gap"))
    reply["requirements"][0]["gap_kind"] = kind
    return json.dumps(reply)


def _facts_and_answer(harness, *, kind, extra_steps=(), **turn):
    facts = compose_step("facts")
    facts["arguments"] = {
        "instruction": "State what the register holds.", "knowledge_basis": "general_knowledge",
        "semantic_review": "off",
    }
    return harness.create(
        [facts, compose_step(inputs={"facts": {"binding": input_binding("facts"), "allow_partial": False}}),
         *extra_steps],
        replies=[FACTS, ANSWER, _reply(kind)], final_response=input_binding("prepare"), **turn,
    )


def _first_attempt(harness):
    execution = harness.prepare()
    execution.context.failure_followed = True
    execution.execute()
    saved = harness.read()
    return saved, {step["step_id"]: step for step in saved["execution_steps"]}


def test_a_missing_file_is_made_by_its_render_step_on_the_first_attempt(harness, monkeypatch):
    """OWEB-02: holding the answer skipped the step that makes the Word file."""
    print("Testing a file the answer says is missing...")
    harness.settings.update({**ON, "enable_chat_orchestration_completeness_check": True})
    _admit_as_if_the_plan_gathered(monkeypatch)
    _facts_and_answer(harness, kind="deliverable_missing", extra_steps=(render_step("export", "md"),))
    saved, rows = _first_attempt(harness)
    assert saved["status"] == "completed", saved.get("failure")
    assert saved["message"].startswith(ANSWER)
    assert (rows["prepare"]["status"], rows["export"]["status"]) == ("completed", "completed")
    report = rows["prepare"]["task_completeness"]
    assert (report["gather_again"], report["gather_again_skipped"]) == ("delivered", "deliverable_made_by_its_step")
    assert report["requirements"][0]["gap_kinds"] == ["deliverable_missing"]
    # No planner call and no other attempt: the answer, its check and the file.
    assert len(harness.model_calls) == 3
    print("Test passed!")


@pytest.mark.parametrize("kind, unused, reason", [
    # OWEB-06: only the person can say where they are.
    ("person_only", ("deep_research",), "person_only"),
    # A gap a source could fill, with nothing the attempt did not read.
    ("information_missing", (), "nothing_new_to_gather"),
])
def test_a_gap_no_gather_can_fill_is_delivered_at_once(harness, monkeypatch, kind, unused, reason):
    print(f"Testing a {kind} gap that no gather can fill...")
    harness.settings.update({**ON, "enable_chat_orchestration_completeness_check": True})
    _admit_as_if_the_plan_gathered(monkeypatch, unused=unused)
    _facts_and_answer(harness, kind=kind)
    saved, rows = _first_attempt(harness)
    assert saved["status"] == "completed", saved.get("failure")
    assert saved["message"].startswith(ANSWER)
    report = rows["prepare"]["task_completeness"]
    assert (report["gather_again"], report["gather_again_skipped"]) == ("delivered", reason)
    assert "gather_again_new" not in report
    assert len(harness.model_calls) == 3
    # Nothing is gathered, and no other attempt follows the one that found the gap.
    assert set(rows) == {"facts", "prepare"}
    projection = harness.recovery.recovery_projection(saved)
    assert progress.automatic_continuation(saved, projection, harness.settings) == (None, "not_failed")
    # The reply's note asks the person for what only they can give, from the typed gap.
    asked = completeness.PERSON_ONLY_NOTE_HEADING + "\n- Give the 2025 figure."
    assert (asked in saved["message"]) is (kind == "person_only")
    assert (completeness.PERSON_ONLY_NOTE_HEADING in saved["message"]) is (kind == "person_only")
    print("Test passed!")


def test_an_information_gap_with_an_unread_selected_source_gathers_it(harness, monkeypatch):
    print("Testing an information gap with a selected source the plan did not read...")
    harness.settings.update({**ON, "enable_chat_orchestration_completeness_check": True})
    _admit_as_if_the_plan_gathered(monkeypatch, unused=())
    _facts_and_answer(harness, kind="information_missing", seeds={"document_ids": ["document-1"]})
    parent, rows = _first_attempt(harness)
    assert parent["status"] == "failed", parent.get("failure")
    assert (rows["prepare"]["status"], rows["prepare"]["failure"]["code"]) == ("failed", "answer_states_gap")
    report = rows["prepare"]["task_completeness"]
    assert report["gather_again"] == "held"
    assert report["gather_again_new"] == {"unread_sources": ["document-1"], "unused_capabilities": []}
    assert len(harness.model_calls) == 3

    # The planner is told what the attempt did not read, and only a plan that reads it runs.
    steps, kept = harness.recovery.revision_basis(parent)
    revision = successor.PlanRevision(parent, steps, kept)
    assert revision.context()["held_answer"]["something_new"] == report["gather_again_new"]
    plan = parent["plan"]
    read = {"step_id": "read_brief", "capability_id": "document_search", "role": "gather", "enabled": True,
            "arguments": {"query": "register", "document_ids": ["document-1"]}, "inputs": {}}
    query = {"step_id": "look", "capability_id": "web_search", "role": "gather", "enabled": True,
             "arguments": {"query": "2025 figure"}, "inputs": {}}
    assert revision.require_gather({**plan, "steps": [*plan["steps"], read]}) is None
    with pytest.raises(Exception) as refused:
        revision.require_gather({**plan, "steps": [*plan["steps"], query]})
    assert getattr(refused.value, "rule", None) == "gather_reads_nothing_new"
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# What the claim check checks: the answer's own text, against the turn as well as its sources
# ------------------------------------------------------------------------------------------

ADVICE = "Use open-ended questions."
NOTES = "Keep notes brief."


def test_the_servers_citation_markers_are_not_checked_as_claims():
    """OIG-08: a citation marker was labeled and checked as a claim."""
    print("Testing the citation markers the server wrote...")
    answer = f"{ADVICE} {MARKER} {NOTES}"
    units, marked = claims.number_answer(answer, markers=(MARKER,))
    assert [unit["text"] for unit in units] == [ADVICE, NOTES]
    assert marked == f"⟦u1⟧{ADVICE} ⟦u2⟧{NOTES}"
    # Each marker is the one the server built, exactly as written; text that only resembles one
    # is the answer's own.
    assert [unit["text"] for unit in claims.number_answer(answer)[0]] == [ADVICE, f"{MARKER} {NOTES}"]

    # The answer step gives the check the markers of its inputs.
    inputs = {
        "planning_notes": {"document_citations": [{"citation": MARKER}, {"citation": MARKER}, {"citation": ""}]},
        "web": {"document_citations": []}, "plain": {"value": "text"},
    }
    assert composition._citation_markers(inputs) == (MARKER,)

    # Through the check: no call is given the marker, and no claim is made of it.
    checker = Checker(
        [{"what": "How to plan the interviews", "request_parts": ["r1"]}],
        {ADVICE: ("source", ["i1"]), NOTES: ("source", ["i1"])},
        supports={ADVICE: "planning_notes", NOTES: "planning_notes"},
    )
    _answer, state = completeness.check_and_correct(
        answer, instruction={"approved_request": "How should I plan the interviews?"},
        contract={"knowledge_basis": "sources"}, evidence={"planning_notes": "Use open-ended questions. Keep notes brief."},
        policy=completeness.completeness_policy({"enable_chat_orchestration_claim_check": True}, "chat_orchestration"),
        invoke=checker, validate=lambda candidate: [], citation_markers=(MARKER,),
    )
    assert state["status"] == "complete", state.get("reason_code")
    assert MARKER not in json.dumps([payload for _stage, payload, _format in checker.calls])
    assert state["claim_counts"]["marker_count"] == 1
    print("Test passed!")


def test_a_line_about_the_person_is_checked_against_the_turn():
    """USFS-08: "prepared for" the person was checked against the sources and found unsupported."""
    print("Testing the turn's own context in the answer check...")
    context = SimpleNamespace(
        user_display_name=PERSON, turn_started_at="2026-12-08T19:30:00+00:00", time_zone="America/New_York",
    )
    turn = {
        "person": PERSON, "local_date": "2026-12-08", "weekday": "Tuesday", "local_time": "14:30",
        "time_zone": "America/New_York",
    }
    assert composition._turn_context_piece(context) == turn
    assert composition._turn_context_piece(SimpleNamespace()) == {}
    assert composition._turn_context_piece(SimpleNamespace(turn_started_at="2026-12-08T03:00:00Z")) == {
        "local_date": "2026-12-08", "weekday": "Tuesday", "local_time": "03:00", "time_zone": "UTC",
    }

    # A statement about the run's work is asked with the run's record and the turn; one about the
    # sources with the sources and the turn.
    prepared = f"This review was prepared for {PERSON}."
    finding = "The exercise runs on Friday."
    checker = Checker(
        [{"what": "A review of the exercise plan", "request_parts": ["r1"]}],
        {prepared: ("work", ["i1"]), finding: ("source", ["i1"])},
        supports={prepared: claims.TURN_PIECE, finding: "plan"},
    )
    requirements, _record = _assess(
        f"{prepared} {finding}", checker, request="Review the exercise plan for me.",
        evidence={"plan": "The exercise runs on Friday.", claims.TURN_PIECE: turn},
        run_record={"steps": [{"step_id": "write", "state": "this_step"}]},
    )
    asked = {
        claim["text"]: sorted(payload["evidence"])
        for payload, _format in checker.stage("completeness_claim_evidence") for claim in payload["claims"]
    }
    assert claims.TURN_PIECE in asked[prepared] and claims.RUN_RECORD_PIECE in asked[prepared]
    assert claims.TURN_PIECE in asked[finding] and "plan" in asked[finding]
    assert requirements["supported_claims"]["status"] == "satisfied"
    print("Test passed!")


def test_the_turn_keeps_the_persons_display_name_for_every_attempt(harness):
    print("Testing where the person's display name and the turn's start are kept...")
    route = _source("route_backend_orchestration.py")
    captured = route[route.index("request_time_zone = validated_request_time_zone"):]
    captured = captured[:captured.index("prior_elicitation")]
    assert "turn_context['user_display_name'] = user_display_name" in captured
    restore = route[route.index("def _restore_turn_selections("):route.index("def _regeneration_input_fingerprint(")]
    assert "'user_display_name'" in restore and "'turn_started_at'" in restore
    editing = importlib.import_module("functions_orchestration_plan_editing")
    revisions = importlib.import_module("functions_orchestration_plan_revisions")
    assert {"user_display_name", "turn_started_at"} <= set(editing.TURN_CONTEXT_FIELDS)
    assert {"user_display_name", "turn_started_at"} <= set(revisions._OPTIONAL_TURN_FIELDS)

    harness.create(user_display_name=PERSON, time_zone="America/New_York")
    stored = harness.read()
    assert stored["user_display_name"] == PERSON
    execution = harness.prepare()
    assert execution.context.user_display_name == PERSON
    # The turn began when its first attempt was created.
    assert stored["turn_started_at"] == stored["created_at"]
    assert execution.context.turn_started_at == stored["turn_started_at"]
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
