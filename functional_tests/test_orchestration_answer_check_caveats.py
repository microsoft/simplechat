#!/usr/bin/env python3
# test_orchestration_answer_check_caveats.py
"""
Functional test for the caveats the final answer check put on correct answers.
Version: 1.0.262
Implemented in: 1.0.56

This test ensures, with a case built from each answer of test run 17 that ended "A final check
of this answer could not confirm all of it" although it was correct, that:

- only the content fields of a structured output are parts of the answer, as the output's own
  schema declares them, and no JSON path or field name is shown to the person (OAGT-07, a
  slide deck whose schema version, slide count and box measurements were listed as
  unconfirmed statements, with their paths);
- the answer's own proposal rests on the claims it uses, as a conclusion does (ARMY-06);
- a statement about the run's own work is checked against the run's own record, never the
  sources (TRIB-08 turn 3);
- a sentence the planner told the step to state is still the answer's claim, which the step's
  evidence has to hold (FEMA-02: it came from the planner's instruction, not the server);
- an image, chart or file the run delivers with the answer provides the item it is (K-09);
- a part written for the reader, such as a question to ask next, provides the item it is
  (OIG-02 turn 1, whose requested questions were all there);
- the compose step gives the check what the run delivers and the run's own record.
"""
import importlib
import json
import os
import sys

from jsonschema import Draft202012Validator

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_orchestration_dependency_runtime import runtime  # noqa: E402,F401

sys.path.insert(0, str(APP_ROOT))

claims = importlib.import_module("functions_claim_check")
completeness = importlib.import_module("functions_task_completeness")
registry = importlib.import_module("functions_generated_export_registry")

DECK_SCHEMA = registry.get_prepared_slide_deck_schema()
DECK_CONTRACT = {
    "knowledge_basis": "sources",
    "outputs": [
        {"name": "deck", "kind": "structured-v1", "profile": registry.PREPARED_SLIDE_DECK_VERSION},
        {"name": "answer", "kind": "markdown-v1"},
    ],
    "profiles": {registry.PREPARED_SLIDE_DECK_VERSION: DECK_SCHEMA},
}
DECK = {
    "schema_version": registry.PREPARED_SLIDE_DECK_VERSION, "slide_count": 2, "size": "wide",
    "title": "Orbit-1 Last Pass Battery Performance",
    "slides": [
        {"layout": "title_and_content", "title": "Pass summary", "notes": "", "shapes": [
            {"type": "text_box", "box": {"left": 0.65, "top": 1.5, "width": 5, "height": 3}, "font_size": 18,
             "paragraphs": [{"text": "Voltage fell from 28.1 V to 27.4 V. The drain was 0.2 points a minute.",
                             "list_kind": "bullet"}]},
            {"type": "table", "box": {"left": 6, "top": 1.5, "width": 5, "height": 3},
             "rows": [["Measure", "Value"], ["Duration", "12 min"]]},
        ]},
        {"layout": "title_and_content", "title": "Trend", "shapes": [
            {"type": "diagram", "box": {"left": 1, "top": 1.5, "width": 8, "height": 4},
             "source": "xychart-beta\n  line [28.1, 27.9, 27.4]", "alt": "Voltage over the pass"},
        ]},
    ],
}
DECK_ANSWER = json.dumps({"deck": DECK, "answer": "The deck is ready."})
REQUEST = "Make me a three-slide deck on the last pass with a trend chart."
INSTRUCTION = {"approved_request": REQUEST}
CLAIM_POLICY = completeness.completeness_policy({}, "chat_orchestration")


def _asks_awaits(response_format):
    """Whether an evidence call asks which later step a verdict rests on (from 1.0.147): one
    that holds the run's record while a step of it runs after the answer step."""
    schema = ((response_format or {}).get("json_schema") or {}).get("schema") or {}
    return "awaits" in ((schema.get("$defs") or {}).get("verdict") or {}).get("properties", {})


class Model:
    """A model that answers each kind of call from what the test gives it.

    ``labels(units)`` returns ``{part id: (role, addresses, rests_on)}`` for the parts of a call.
    ``verdicts`` maps a part id to ``{piece name: verdict}``; anything not named is silent.
    """

    def __init__(self, labels, items=(), verdicts=None, follows=True):
        self.labels = labels
        self.items = list(items)
        self.verdicts = verdicts or {}
        self.follows = follows
        self.payloads = []
        self.formats = []

    def __call__(self, messages, stage, *, response_format=None):
        payload = json.loads(messages[-1]["content"])
        self.payloads.append((stage, payload))
        self.formats.append((stage, response_format))
        if stage == "completeness_claim_items":
            return json.dumps({"items": self.items})
        if stage == "completeness_claim_labels":
            labels = self.labels(payload)
            return json.dumps({"labels": {
                unit_id: {"role": labels[unit_id][0], "addresses": labels[unit_id][1], "rests_on": labels[unit_id][2]}
                for unit_id in payload["label"]
            }, "person_only": []})
        if stage == "completeness_claim_evidence":
            answer = {}
            for claim in payload["claims"]:
                said = self.verdicts.get(claim["id"], {})
                hit = next((piece for piece in payload["evidence"] if piece in said), None)
                answer[claim["id"]] = {
                    "verdict": said[hit] if hit else "silent", "piece": hit or "",
                    "wording": "It says otherwise." if hit and said[hit] == "contradicts" else "",
                    # None of these verdicts rests on a step that runs after the answer step.
                    **({"awaits": ""} if _asks_awaits(response_format) else {}),
                }
            return json.dumps({"verdicts": answer})
        if stage == "completeness_claim_conclusions":
            return json.dumps({"conclusions": {
                item["id"]: {"follows": self.follows, "reason": "" if self.follows else "It does not follow."}
                for item in payload["conclusions"]
            }})
        raise AssertionError(f"Unexpected stage {stage}")

    def stage(self, name):
        return [payload for stage, payload in self.payloads if stage == name]


def every(role, addresses=()):
    """Labels giving every part of a call one role."""
    return lambda payload: {unit_id: (role, list(addresses), []) for unit_id in payload["label"]}


def _assess(model, answer, *, contract, evidence, instruction=INSTRUCTION, obligations=(), **options):
    requirements, record = claims.assess_claims(
        answer, instruction=instruction, contract=contract, evidence=evidence, invoke=model,
        obligations=obligations, **options,
    )
    return {item["id"]: item for item in requirements}, record


def test_only_the_content_fields_of_a_slide_deck_are_parts_of_the_answer():
    """OAGT-07: a deck's schema version, counts, layout and box measurements are no claims."""
    print("Testing that a slide deck is divided at its content fields only...")
    # The deck's own schema marks its content, and the mark leaves validation unchanged.
    Draft202012Validator(DECK_SCHEMA).validate(DECK)
    assert claims.answer_content(DECK_CONTRACT)["answer"] == {claims.CONTENT_KEY: claims.CONTENT_TEXT}
    content = claims.answer_content(DECK_CONTRACT)
    units, marked = claims.number_answer(DECK_ANSWER, json_text=True, content=content)
    assert [unit["text"] for unit in units] == [
        "Orbit-1 Last Pass Battery Performance", "Pass summary", "Voltage fell from 28.1 V to 27.4 V.",
        "The drain was 0.2 points a minute.", "Measure", "Value", "Duration", "12 min", "Trend",
        "xychart-beta\n  line [28.1, 27.9, 27.4]", "Voltage over the pass", "The deck is ready.",
    ]
    # The diagram's source is one part, as a fenced block is.
    assert units[9]["where"] == {"path": "deck.slides[1].shapes[0].source", "fenced": claims.CONTENT_BLOCK}
    for field in ("prepared_slide_deck_v1", "wide", "title_and_content", "0.65", "bullet"):
        assert all(unit["text"] != field for unit in units), field
    assert "schema_version" not in marked and "slide_count" not in marked and ".box." not in marked
    # Before 1.0.56 every value was a part: 30 of them for this small deck.
    assert len(claims.number_answer(DECK_ANSWER, json_text=True)[0]) > 2 * len(units)

    # A claim no piece supports is shown in its own words, without its path (the caveat read
    # "(deck.slide_count)" before 1.0.56). The answer step is still given the path.
    model = Model(every("source"), verdicts={unit["id"]: {"telemetry": "supports"} for unit in units[:3]})
    requirements, record = _assess(model, DECK_ANSWER, contract=DECK_CONTRACT, evidence={"telemetry": "..."})
    shown = requirements["claims_hold"]["shown"]
    assert shown.startswith(f'{claims.SHOWN_UNSUPPORTED}: "The drain was 0.2 points a minute."; "Measure"; ')
    assert "deck." not in shown and "(answer)" not in shown and "slide_count" not in shown
    assert record["counts"]["unit_count"] == len(units)
    handed = claims.answer_findings(record["findings"])
    assert handed[0]["where"] == {"path": "deck.slides[0].shapes[0].paragraphs[0].text"}

    # An output whose schema marks no field is content throughout, as before.
    records = json.dumps({"rows": [{"firm": "Acme", "rank": 1}]})
    plain = {"outputs": [{"name": "rows", "kind": "records-v1"}]}
    units, _marked = claims.number_answer(records, json_text=True, content=claims.answer_content(plain))
    assert [unit["text"] for unit in units] == ["Acme", "1"]
    # A structure the correction empties is found among the content fields only.
    emptied = json.loads(DECK_ANSWER)
    emptied["deck"]["slides"][0]["shapes"][0]["paragraphs"][0]["text"] = ""
    emptied["deck"]["slide_count"] = 0
    found = claims.emptied_structures(DECK_ANSWER, json.dumps(emptied), json_text=True, content=content)
    assert [(item["structure"], item["name"]) for item in found] == [
        ("value", "deck.slides[].shapes[].paragraphs[].text"),
    ]
    print("Test passed!")


def test_a_proposal_rests_on_the_claims_it_uses():
    """ARMY-06: the answer's own proposal is not a fact the sources have to state."""
    print("Testing that a proposal is decided as a conclusion is...")
    answer = (
        "Admin is at [0,0] to [20,20] and supplies at [60,0] to [80,20]. "
        "Organize the site as a west-to-east band, with admin in the west and supplies in the east."
    )

    def labels(payload):
        return {"u1": ("source", [], []), "u2": ("proposal", [], ["u1"])}

    model = Model(labels, verdicts={"u1": {"regions": "supports"}})
    requirements, record = _assess(model, answer, contract={"knowledge_basis": "sources"}, evidence={"regions": "..."})
    assert requirements["claims_hold"]["status"] == "satisfied" and record["findings"] == []
    assert record["counts"]["proposal_claim_count"] == 1
    # The proposal is judged for following from what it rests on, with no evidence.
    (judged,) = model.stage("completeness_claim_conclusions")
    assert judged["conclusions"] == [{"id": "u2", "text": answer.split(". ", 1)[1], "rests_on": [answer.split(". ")[0] + "."]}]
    assert "proposal" in claims.LABEL_POLICY and "proposal" in claims.FOLLOWS_POLICY
    # A proposal resting on a claim that does not hold does not hold either.
    model = Model(labels)
    requirements, record = _assess(model, answer, contract={"knowledge_basis": "sources"}, evidence={"regions": "..."})
    assert {finding["part"] for finding in record["findings"]} == {"u1", "u2"}
    print("Test passed!")


RUN_RECORD = {
    "record": "Every step of this run's approved plan, in order, and the files the run has made.",
    "steps": [
        {"step_id": "revise_council_briefing", "capability_id": "compose", "state": "this_step",
         "delivers": ["Revised council briefing"]},
        {"step_id": "render_revised_council_briefing", "capability_id": "render_file",
         "state": claims.STATE_BEFORE_DELIVERY, "delivers": []},
    ],
    "files": [],
}
TRIB_CONTRACT = {
    "knowledge_basis": "sources",
    "outputs": [{"name": "report", "kind": "markdown-v1"}, {"name": "answer", "kind": "markdown-v1"}],
}
TRIB_ANSWER = json.dumps({
    "report": "The community center opens in March.",
    "answer": "The revised council briefing was prepared. The separate internal working memo was left unchanged.",
})


def test_a_statement_about_the_runs_own_work_is_checked_against_its_record():
    """TRIB-08 turn 3: what the run did is in its record, not in the sources."""
    print("Testing that a work statement is asked with the run's record alone...")

    def labels(payload):
        return {"u1": ("source", [], []), "u2": ("work", [], []), "u3": ("work", [], [])}

    model = Model(labels, verdicts={
        "u1": {"briefing": "supports"},
        "u2": {claims.RUN_RECORD_PIECE: "supports"}, "u3": {claims.RUN_RECORD_PIECE: "supports"},
    })
    requirements, record = _assess(
        model, TRIB_ANSWER, contract=TRIB_CONTRACT, evidence={"briefing": "..."}, run_record=RUN_RECORD,
    )
    assert requirements["claims_hold"]["status"] == "satisfied" and record["findings"] == []
    asked = model.stage("completeness_claim_evidence")
    assert [(sorted(payload["evidence"]), [claim["id"] for claim in payload["claims"]]) for payload in asked] == [
        (["briefing"], ["u1"]), ([claims.RUN_RECORD_PIECE], ["u2", "u3"]),
    ]
    assert asked[1]["evidence"][claims.RUN_RECORD_PIECE] == RUN_RECORD
    assert record["counts"]["work_claim_count"] == 2

    # Without the run's record a work statement holds under no basis, and the person is told it
    # was checked against the run's record, in its own words, without the output's name.
    model = Model(labels, verdicts={"u1": {"briefing": "supports"}})
    for basis in ("sources", "general_knowledge", "sources_and_general_knowledge"):
        requirements, record = _assess(
            model, TRIB_ANSWER, contract={**TRIB_CONTRACT, "knowledge_basis": basis}, evidence={"briefing": "..."},
        )
        assert requirements["claims_hold"]["shown"] == (
            f'{claims.SHOWN_UNSUPPORTED_WORK}: "The revised council briefing was prepared."; '
            '"The separate internal working memo was left unchanged.".'
        ), basis
    # A source that holds a work statement says nothing about it: the sources are not asked.
    model = Model(labels, verdicts={
        "u1": {"briefing": "supports"}, "u2": {"briefing": "supports"}, "u3": {"briefing": "supports"},
    })
    _requirements, record = _assess(model, TRIB_ANSWER, contract=TRIB_CONTRACT, evidence={"briefing": "..."})
    assert {finding["part"] for finding in record["findings"]} == {"u2", "u3"}
    print("Test passed!")


def test_a_sentence_the_planner_told_the_step_to_state_is_still_checked():
    """FEMA-02: the sentence came from the planner's instruction, which is not the server's text."""
    print("Testing that an instructed sentence is the answer's claim...")
    stated = "The source materials are synthetic exercise material, not government records."
    answer = f"FE-S1 has 15 usable beds. {stated}"
    instruction = {
        "instruction": f"Answer which shelters have usable space. State that {stated[0].lower()}{stated[1:]}",
        "approved_request": "Which shelters have usable space tonight?",
    }
    model = Model(every("source"), verdicts={"u1": {"calculated_records": "supports"}})
    _requirements, record = _assess(
        model, answer, contract={"knowledge_basis": "sources"}, instruction=instruction,
        evidence={"calculated_records": "FE-S1 usable_beds 15"},
    )
    # The step's inputs hold no such label, so the claim stays unsupported: the server wrote
    # none of it, and only text the server writes is left out of the check.
    assert [finding["sentence"] for finding in record["findings"]] == [stated]
    assert record["counts"]["claim_count"] == 2
    print("Test passed!")


def test_a_delivered_image_provides_the_item_it_is():
    """K-09: the illustration was delivered, so the request is covered."""
    print("Testing that what the run delivers provides its item...")
    request = "Can you make a simple flat-style illustration of a small team planning around a whiteboard?"
    answer = "Here is a flat-style illustration. It has a transparent background."
    delivered = [{"kind": "image", "description": "Flat-style team planning around a whiteboard"}]
    items = [{"what": "A flat-style illustration of a team planning", "request_parts": ["r1"], "delivered": ["d1"]}]

    def labels(payload):
        return {"u1": ("address", [], []), "u2": ("general", [], [])}

    contract = {"knowledge_basis": "general_knowledge", "response_policy": "available_information"}
    model = Model(labels, items=items)
    requirements, record = _assess(
        model, answer, contract=contract, evidence={}, instruction={"approved_request": request},
        obligations=completeness.NARRATIVE_OBLIGATIONS, delivered=delivered,
    )
    assert requirements["requested_content"]["status"] == "satisfied", requirements
    assert record["findings"] == [] and record["items"][0]["delivered"] == ["d1"]
    assert record["counts"]["delivered_count"] == 1 and record["counts"]["delivered_item_count"] == 1
    (items_payload,) = model.stage("completeness_claim_items")
    assert items_payload["delivered"] == [{"id": "d1", "kind": "image", "description": delivered[0]["description"]}]
    _stage, items_format = model.formats[0]
    item_schema = items_format["json_schema"]["schema"]["properties"]["items"]["items"]
    assert item_schema["properties"]["delivered"]["items"]["enum"] == ["d1"]
    assert "delivered" in item_schema["required"]
    # Without what the run delivers, the same answer ended with the request shown as not covered.
    model = Model(labels, items=[{**items[0], "delivered": []}])
    requirements, record = _assess(
        model, answer, contract=contract, evidence={}, instruction={"approved_request": request},
        obligations=completeness.NARRATIVE_OBLIGATIONS,
    )
    assert requirements["requested_content"]["shown"] == f'{claims.SHOWN_MISSING}: "{request}".'
    # Each item's own requirement says what provided it.
    model = Model(labels, items=items)
    requirements, _record = _assess(
        model, answer, contract={"knowledge_basis": "general_knowledge"}, evidence={},
        instruction={"approved_request": request}, delivered=delivered,
    )
    assert requirements["i1"]["status"] == "satisfied" and "delivers" in requirements["i1"]["reason"]
    print("Test passed!")


def test_questions_written_for_the_reader_provide_the_item_they_are():
    """OIG-02 turn 1: the questions to ask next were there, so that item was covered."""
    print("Testing that a part written for the reader can provide an item...")
    request = "These invoices look duplicated. Reconcile them with the payments and credits before we decide what to ask about."
    answer = (
        "## Reconciliation\n\nEach invoice has settled cash equal to its amount.\n\n"
        "## Focused questions to ask next\n\n"
        "1. What record resolves the fourth unit of EX-INV-02?\n"
        "2. Which acceptance records support EX-INV-03?\n"
    )
    items = [
        {"what": "A reconciliation of the invoices", "request_parts": ["r2"]},
        {"what": "Focused questions to ask next", "request_parts": ["r2"]},
    ]

    def labels(payload):
        # The heading names the item, and states nothing: it provides nothing.
        return {
            "u1": ("heading", ["i1"], []), "u2": ("source", ["i1"], []), "u3": ("heading", ["i2"], []),
            "u4": ("address", ["i2"], []), "u5": ("address", ["i2"], []),
        }

    model = Model(labels, items=items, verdicts={"u2": {"records": "supports"}})
    requirements, record = _assess(
        model, answer, contract={"knowledge_basis": "sources"}, evidence={"records": "..."},
        instruction={"approved_request": request},
    )
    assert requirements["i2"]["status"] == "satisfied" and record["findings"] == [], requirements
    # A heading alone does not provide an item.
    def heading_only(payload):
        return {**labels(payload), "u4": ("address", [], []), "u5": ("address", [], [])}

    model = Model(heading_only, items=items, verdicts={"u2": {"records": "supports"}})
    requirements, record = _assess(
        model, answer, contract={"knowledge_basis": "sources"}, evidence={"records": "..."},
        instruction={"approved_request": request},
    )
    assert requirements["i2"]["status"] == "missing"
    assert [finding["kind"] for finding in record["findings"]] == ["missing"]
    print("Test passed!")


def test_the_answer_check_passes_what_the_run_delivers_and_its_record():
    """check_and_correct gives the claim check both, and its log keeps the new counts."""
    print("Testing that the answer check passes the delivered outputs and the run's record...")

    def labels(payload):
        return {"u1": ("work", [], [])}

    model = Model(labels, verdicts={"u1": {claims.RUN_RECORD_PIECE: "supports"}})
    _answer, state = completeness.check_and_correct(
        "The deck file was made.", instruction=INSTRUCTION, contract={"knowledge_basis": "sources"},
        evidence={"telemetry": "..."}, policy=CLAIM_POLICY, invoke=model, validate=lambda candidate: [],
        delivered=[{"kind": "file", "description": "deck.pptx pptx"}], run_record=RUN_RECORD,
    )
    assert state["status"] == "complete", state
    measures = completeness.check_measures(state)
    assert measures["work_claim_count"] == 1 and measures["delivered_count"] == 1
    print("Test passed!")


def test_the_compose_step_builds_what_the_run_delivers_and_its_record(runtime):
    """The compose step reads both from the run, never from the answer's text."""
    print("Testing the delivered outputs and the run's record the compose step builds...")
    composition = runtime.composition

    class Context:
        plan_steps = [
            {"step_id": "make_image", "capability_id": "generate_image", "title": "Make the image", "enabled": True,
             "deliverable_context": [{"description": "A flat-style illustration"}]},
            {"step_id": "present", "capability_id": "compose", "title": "Present it", "enabled": True},
            {"step_id": "old", "capability_id": "compose", "enabled": False},
            {"step_id": "render", "capability_id": "render_file", "title": "Render the deck", "enabled": True},
        ]
        task_results = {"make_image": object()}
        failures = []
        artifacts = [{"file_name": "earlier.docx", "output_format": "docx", "profile": "prepared_report_v1"}]

    step = {"step_id": "present"}
    record = composition._run_record(step, Context)
    assert [(entry["step_id"], entry["state"]) for entry in record["steps"]] == [
        ("make_image", "completed"), ("present", "this_step"), ("old", "disabled"),
        # A step that runs after the answer step runs before the answer is delivered (1.0.147).
        ("render", claims.STATE_BEFORE_DELIVERY),
    ]
    # What the plan intended a step to deliver is not what the run did (from 1.0.262).
    assert "A flat-style illustration" not in json.dumps(record)
    assert record["files"] == [{"file_name": "earlier.docx", "output_format": "docx"}]
    delivered = composition._delivered_outputs(
        Context, images=[{"asset_id": "a1", "title": "Team at a whiteboard"}],
        charts=[{"chart_id": "c1", "title": "Voltage", "chart_markdown": "..."}],
    )
    assert delivered == [
        {"kind": "image", "description": "Team at a whiteboard"}, {"kind": "chart", "description": "Voltage"},
        {"kind": "file", "description": "earlier.docx docx"},
    ]
    assert claims.delivered_outputs(delivered)[2] == {"id": "d3", "kind": "file", "description": "earlier.docx docx"}
    print("Test passed!")


if __name__ == "__main__":
    tests = [
        test_only_the_content_fields_of_a_slide_deck_are_parts_of_the_answer,
        test_a_proposal_rests_on_the_claims_it_uses,
        test_a_statement_about_the_runs_own_work_is_checked_against_its_record,
        test_a_sentence_the_planner_told_the_step_to_state_is_still_checked,
        test_a_delivered_image_provides_the_item_it_is,
        test_questions_written_for_the_reader_provide_the_item_they_are,
        test_the_answer_check_passes_what_the_run_delivers_and_its_record,
    ]
    results = []
    for test in tests:
        try:
            test()
            results.append(True)
        except Exception as error:  # noqa: BLE001
            print(f"Test failed: {error}")
            import traceback

            traceback.print_exc()
            results.append(False)
    sys.exit(0 if all(results) else 1)
