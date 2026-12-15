#!/usr/bin/env python3
# test_orchestration_run12_findings.py
"""
Functional test for the findings of the eighth test run (build 0.261.546).
Version: 1.0.55
Implemented in: 0.261.549
Status columns of allocate_sequential and resolve_chain checked from evaluated rows, in: 1.0.55

This test ensures that a refused slide deck tells its author which slide and shape broke
which rule; that the engine states the values its status columns hold and refuses a
comparison with a value they never hold; that the author of a calculation is shown the
values and ranges its program produced; that a join with colliding date ranges or
unmatched rows says how many and why; that a planner that writes its own unavailable
reason is shown the reasons there are; that a paging argument sent for a format without a
paged inventory is refused as a request; that a source read by a calculation counts as
evidence and an unreported source does not make an answer partial; and that a result made
from an earlier result has that result's documents whichever order the runs are read in.
"""

import importlib
import io
import json
import os
import sys
import types

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.chat_sources import CHAT_SOURCES
from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_orchestration_result_contracts import ResultContractError  # noqa: E402
from functions_tabular_relational import (  # noqa: E402
    RELATIONAL_COLUMN_RULES, RELATIONAL_STATUS_VALUES, TabularRelationalError, check_relational_columns,
    normalize_relational_spec,
)
from test_tabular_relational_calculations import field, join_spec, run, transform  # noqa: E402

REPOSITORY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with io.open(os.path.join(REPOSITORY, *parts), encoding="utf-8") as handle:
        return handle.read()


def _text_box(left, top, width, height, text, font=18):
    return {
        "type": "text_box", "box": {"left": left, "top": top, "width": width, "height": height},
        "paragraphs": [{"text": text}], "font_size": font,
    }


def _deck(*shape_lists, title="Summary"):
    slides = [{"layout": "title_and_content", "title": title, "shapes": list(shapes)} for shapes in shape_lists]
    return {"schema_version": "prepared_slide_deck_v1", "slide_count": len(slides), "slides": slides}


def _deck_refusal(value):
    services = importlib.import_module("functions_orchestration_services")
    with pytest.raises(ResultContractError) as error:
        services.validate_composition_profile("prepared_slide_deck_v1", value)
    return error.value.code, error.value.validation_issues


def test_a_refused_slide_layout_names_the_slide_the_shape_and_the_rule():
    services = importlib.import_module("functions_orchestration_services")
    assert services.validate_composition_profile(
        "prepared_slide_deck_v1", _deck([_text_box(0.5, 1.6, 6, 2, "Readiness is on track.")]),
    ) is True

    # Second slide, first shape: wider than the slide.
    code, issues = _deck_refusal(_deck(
        [_text_box(0.5, 1.6, 6, 2, "one")], [_text_box(0.5, 1.6, 20, 2, "two")],
    ))
    assert code == "result_layout_invalid"
    assert issues == [{
        "slide_number": 2, "shape_number": 1, "rule": "box_extends_outside_the_slide",
        "box": {"left": 0.5, "top": 1.6, "width": 20, "height": 2},
        "slide_size": {"width": 13.333, "height": 7.5},
    }]

    # A shape placed in the rectangle the layout keeps for the title.
    code, issues = _deck_refusal(_deck([_text_box(0.5, 0.5, 6, 2, "one")]))
    assert issues[0]["rule"] == "box_overlaps_another" and issues[0]["overlaps"] == "the title rectangle"
    assert issues[0]["other_box"] == {"left": 0.5, "top": 0.25, "width": 12.333, "height": 1}

    # Two shapes over each other: the second is the one refused, and it names the first.
    code, issues = _deck_refusal(_deck([_text_box(0.5, 1.6, 6, 2, "one"), _text_box(1, 2, 6, 2, "two")]))
    assert (issues[0]["shape_number"], issues[0]["overlaps"]) == (2, "shape number 1")

    # Text that does not fit: how tall the box may grow and how tall the text is at the
    # smallest font, so the author knows by how much to cut or to enlarge the box.
    code, issues = _deck_refusal(_deck([_text_box(0.5, 1.6, 6, 0.3, "word " * 900)]))
    assert issues[0]["rule"] == "text_does_not_fit_its_box"
    assert issues[0]["smallest_font_size_tried"] == 8 and issues[0]["characters"] == 4500
    assert issues[0]["height_needed_at_that_font_size"] > issues[0]["tallest_height_this_box_may_grow_to"]

    code, issues = _deck_refusal(_deck([], title="Long " * 300))
    assert issues == [{
        "slide_number": 1, "rule": "title_does_not_fit_the_title_rectangle",
        "title_rectangle": {"left": 0.5, "top": 0.25, "width": 12.333, "height": 1},
        "title_characters": 1500, "title_lines": 1, "smallest_title_font_size_tried": 14,
    }]
    # No slide text is repeated in a finding.
    assert "word" not in json.dumps(issues) and "Long" not in json.dumps(issues)


def test_a_slide_deck_that_breaks_its_schema_is_told_where_and_how():
    # A shape kind the deck does not have: the kinds there are.
    code, issues = _deck_refusal(_deck([{
        "type": "chart", "box": {"left": 1, "top": 2, "width": 3, "height": 2}, "data": [],
    }]))
    assert code == "result_schema_invalid"
    assert issues == [{
        "path": ["slides", 0, "shapes", 0, "type"], "rule": "enum",
        "expected": ["text_box", "table", "image", "diagram"], "observed_type": "str",
    }]

    # A property the shape's own kind does not have: named, with the ones it has.
    code, issues = _deck_refusal(_deck([{**_text_box(0.5, 1.6, 6, 2, "one"), "color": "red"}]))
    assert issues[0]["path"] == ["slides", 0, "shapes", 0] and issues[0]["rule"] == "additionalProperties"
    assert issues[0]["properties_not_in_the_schema"] == ["color"]
    assert issues[0]["properties_in_the_schema"] == ["box", "font_size", "paragraphs", "type"]

    code, issues = _deck_refusal({**_deck([_text_box(0.5, 1.6, 6, 2, "one")]), "slide_count": 3})
    assert code == "result_count_mismatch"
    assert issues == [{"slide_count_declared": 3, "slides_prepared": 1}]

    # The author of the slides is given them with the refusal.
    composition = importlib.import_module("functions_orchestration_composition")
    error = ResultContractError("result_layout_invalid")
    error.output_name, error.validation_issues = "deck", [{"slide_number": 2, "rule": "box_overlaps_another"}]
    told = composition._compose_correction(error, [{"name": "deck", "kind": "structured-v1"}])
    assert 'Validation differences: [{"slide_number": 2, "rule": "box_overlaps_another"}]' in told


def _allocation_spec(compared):
    return {
        "version": "tabular-relate-v2",
        "datasets": [{"alias": "se", "document_id": "se"}, {"alias": "ld", "document_id": "ld"}],
        "steps": [{
            "id": "sa", "op": "allocate", "left": "se", "right": "ld",
            "on": [{"left": "se.posting", "right": "ld.posting"}], "event_key": "se.allocation",
            "detail_key": "ld.line", "detail_order": ["ld.line"], "amount": "se.amount",
            "weight": "ld.amount", "weight_mode": "absolute", "scale": 2, "rounding": "half_up",
        }, {
            "id": "ac", "op": "derive", "input": "sa", "transform": transform(field(
                "settled", value_type="number", expression={
                    "op": "case", "else": 0, "branches": [{"when": compared, "then": {"source": "sa.allocated_amount"}}],
                },
            )),
        }],
        "result": "ac",
        "output": transform(field("settled", "ac.settled", value_type="number")),
    }


def test_the_engine_states_its_status_values_and_refuses_one_they_never_hold():
    relational = _read("application", "single_app", "functions_tabular_relational.py")
    for operation, (column, values) in RELATIONAL_STATUS_VALUES.items():
        # Stated to the author, and the only values the runtime writes to the column.
        assert all(value in RELATIONAL_COLUMN_RULES for value in values)
        if operation in ("allocate_sequential", "resolve_chain"):
            # From 1.0.55: these write their status from a variable, so a line of the source
            # does not show it. test_tabular_relational_operations.py checks the values they
            # write from evaluated rows.
            continue
        written = {
            line.split('"')[-2] for line in relational.splitlines()
            if f'.{column}\': "' in line
        }
        assert written and written <= set(values), (column, written)
    assert '"unknown_missing_amount" if amount is None' in relational
    assert '"unknown_amount" if unknown else "complete"' in relational

    headers = {"se": ["posting", "allocation", "amount"], "ld": ["posting", "line", "amount"]}

    def findings(compared):
        found = []
        check_relational_columns(normalize_relational_spec(_allocation_spec(compared)), headers, findings=found)
        return found

    # The case of the test run: the program asked whether the status was ALLOCATED.
    found = findings({"op": "eq", "left": {"source": "sa.allocation_status"}, "right": {"value": "ALLOCATED"}})
    assert [(error.code, error.detail["check"], error.detail["step_index"]) for error in found] == [
        ("relational_expression_invalid", "status_value_never_held", 1),
    ]
    assert found[0].feedback == {
        "column": "sa.allocation_status",
        "values_this_column_holds": list(RELATIONAL_STATUS_VALUES["allocate"][1]),
        "value_the_program_compares_it_with": "ALLOCATED",
    }
    found = findings({"op": "in", "value": {"source": "sa.allocation_status"}, "values": ["complete", "DONE"]})
    assert [error.feedback["value_the_program_compares_it_with"] for error in found] == ["DONE"]
    # A value the column holds is not a finding, and neither is a comparison of another column.
    assert findings({"op": "eq", "left": {"source": "sa.allocation_status"}, "right": "complete"}) == []
    assert findings({"op": "eq", "left": {"source": "se.posting"}, "right": {"value": "ALLOCATED"}}) == []
    with pytest.raises(TabularRelationalError) as error:
        check_relational_columns(normalize_relational_spec(_allocation_spec(
            {"op": "ne", "left": {"source": "sa.allocation_status"}, "right": {"value": "ALLOCATED"}},
        )), headers)
    assert error.value.detail["check"] == "status_value_never_held"


def test_the_author_is_shown_the_values_and_ranges_its_program_produced():
    native = importlib.import_module("functions_orchestration_native_results")
    profile = native._result_profile({
        "records": [
            {"line": "PO04", "settled": "0.00", "status": "AMBIGUOUS", "note": "x" * 90},
            {"line": "PO07", "settled": 0, "status": "AMBIGUOUS", "note": None},
            {"line": "PO10", "settled": "0.00", "status": "AMBIGUOUS", "note": None},
        ],
        "columns": [{"name": "line"}, {"name": "settled"}, {"name": "status"}, {"name": "note"}],
        "coverage": {},
    })
    by_name = {entry["name"]: entry for entry in profile["output_fields"]}
    # The case of the test run: every amount zero and one label on every record.
    assert (by_name["settled"]["lowest"], by_name["settled"]["highest"]) == ("0", "0.00") or (
        by_name["settled"]["lowest"], by_name["settled"]["highest"]) == ("0.00", "0.00")
    assert by_name["status"]["values"] == [{"value": "AMBIGUOUS", "records": 3}]
    assert [item["records"] for item in by_name["line"]["values"]] == [1, 1, 1]
    # Long text is counted and not repeated.
    assert "values" not in by_name["note"] and by_name["note"]["records_without_a_value"] == 2
    many = native._field_values([f"value {index}" for index in range(native.RESULT_PROFILE_VALUES_MAX + 1)])
    assert many == {}


def _effective_spec():
    spec = join_spec()
    spec["steps"][0]["on"] = [{"left": "sales.currency", "right": "catalog.currency"}]
    spec["steps"][0]["effective"] = {
        "value": "sales.date", "start": "catalog.start", "end": "catalog.end", "end_inclusive": True,
    }
    spec["steps"][1]["transform"] = transform(field("amount", expression={
        "op": "multiply", "left": {"source": "sales.quantity"}, "right": {"source": "catalog.price"},
    }))
    spec["output"] = transform(field("rate", "catalog.id"), field("amount", "priced.amount"))
    return spec


def test_colliding_date_ranges_are_counted_for_the_whole_join():
    sources = {
        "sales": b"currency,date,quantity\nEUR,2026-03-01,1\n",
        "catalog": (
            b"currency,start,end,price,id\n"
            b"EUR,2026-03-01,2026-03-31,3,a\nEUR,2026-03-31,2026-04-30,6,b\n"
            b"USD,2026-01-01,2026-06-30,1,c\nUSD,2026-03-01,2026-12-31,1,d\n"
            b"GBP,2026-01-01,,1,e\nGBP,2026-02-01,2026-03-01,1,f\n"
            b"JPY,2026-01-01,2026-01-31,1,g\nJPY,2026-02-01,2026-02-28,1,h\n"
        ),
    }
    with pytest.raises(TabularRelationalError) as error:
        run(_effective_spec(), sources)
    assert error.value.code == "relational_match_ambiguous"
    assert error.value.detail["check"] == "effective_interval_overlap"
    assert error.value.feedback == {
        "join_declares": {"cardinality": "many_to_one", "end_inclusive": True},
        "right_key_columns": ["catalog.currency"],
        "interval_columns": {"start": "catalog.start", "end": "catalog.end"},
        "right_keys": 4, "right_keys_whose_intervals_collide": 3,
        "pairs_of_intervals_where": {
            "one_ends_on_the_date_the_next_starts": 1, "one_ends_after_the_next_starts": 1,
            "one_has_no_end_and_another_follows": 1,
        },
        # From 1.0.95 (run 19, TRE-14) the colliding right rows are named too.
        "colliding_right_rows": [
            {"right_key_values": {"catalog.currency": "EUR"}, "how": "one_ends_on_the_date_the_next_starts",
             "rows": [{"right_row_position": 0, "start": "2026-03-01", "end": "2026-03-31"},
                      {"right_row_position": 1, "start": "2026-03-31", "end": "2026-04-30"}]},
            {"right_key_values": {"catalog.currency": "USD"}, "how": "one_ends_after_the_next_starts",
             "rows": [{"right_row_position": 2, "start": "2026-01-01", "end": "2026-06-30"},
                      {"right_row_position": 3, "start": "2026-03-01", "end": "2026-12-31"}]},
            {"right_key_values": {"catalog.currency": "GBP"}, "how": "one_has_no_end_and_another_follows",
             "rows": [{"right_row_position": 4, "start": "2026-01-01", "end": None},
                      {"right_row_position": 5, "start": "2026-02-01", "end": "2026-03-01"}]},
        ],
        "colliding_pairs_not_listed": 0,
        "right_row_position_is": "the row's position in the join's right input, counted from 0",
    }
    # With an exclusive end, a range that ends on the day the next begins is not a collision.
    spec = _effective_spec()
    spec["steps"][0]["effective"]["end_inclusive"] = False
    with pytest.raises(TabularRelationalError) as error:
        run(spec, sources)
    assert error.value.feedback["right_keys_whose_intervals_collide"] == 2
    assert error.value.feedback["pairs_of_intervals_where"]["one_ends_on_the_date_the_next_starts"] == 0


def test_unmatched_rows_say_why_they_have_no_match():
    spec = _effective_spec()
    spec["steps"][0]["unmatched"] = "error"
    sources = {
        "sales": (
            b"currency,date,quantity\nEUR,2026-03-05,1\nEUR,2027-01-01,1\nCHF,2026-03-05,1\n,2026-03-05,1\n"
        ),
        "catalog": b"currency,start,end,price,id\nEUR,2026-03-01,2026-03-31,3,a\n",
    }
    with pytest.raises(TabularRelationalError) as error:
        run(spec, sources)
    assert error.value.code == "relational_match_missing" and error.value.detail["check"] == "left_unmatched"
    feedback = error.value.feedback
    assert feedback["rows_without_a_match"] == {"side": "left", "count": 3}
    assert feedback["left_rows_without_a_match_because"] == {
        "empty_key": 1, "key_in_no_right_row": 1, "no_interval_holds_the_effective_date": 1,
    }
    assert feedback["kinds_of_the_left_key_cells"] == {"sales.currency": {"text": 3, "empty": 1}}
    assert feedback["kinds_of_the_right_key_cells"] == {"catalog.currency": {"text": 1}}
    assert feedback["join_declares"] == {"unmatched": "error", "normalization": "exact"}


def test_a_planner_that_writes_its_own_unavailable_reason_is_shown_the_reasons_there_are():
    deliverables = importlib.import_module("functions_orchestration_deliverables")
    entry = {
        "id": "annotated_memo", "kind": "file", "format": "docx", "description": "The memo with comments attached",
        "requested": "explicit", "status": "unavailable", "unavailable_reason": "source_edit_unavailable",
    }
    with pytest.raises(deliverables.DeliverableError) as error:
        deliverables._parse_deliverables([entry])
    told = str(error.value)
    assert error.value.rule == "invalid_unavailable_reason"
    assert 'has unavailable_reason "source_edit_unavailable", which is not one of' in told
    assert all(reason in told for reason in deliverables.UNAVAILABLE_REASONS)
    # Workflow reasons are stated only where a workflow may be proposed.
    assert "workflow_proposals_disabled" not in told
    assert "A deliverable that none of them describes has status planned." in told
    with pytest.raises(deliverables.DeliverableError) as error:
        deliverables._parse_deliverables([{**entry, "unavailable_reason": ""}], workflow_allowed=True)
    assert "has no unavailable_reason; it needs one of" in str(error.value)
    assert "workflow_proposals_disabled" in str(error.value)
    # A listed reason is accepted as before.
    parsed = deliverables._parse_deliverables([{**entry, "unavailable_reason": "format_not_supported"}])
    assert parsed[0]["unavailable_reason"] == "format_not_supported"


def test_paging_a_format_without_a_paged_inventory_is_refused_as_a_request():
    evidence = importlib.import_module("native_document_evidence")
    error = evidence.NativeInspectionRequestError(
        "native_paging_arguments_unsupported", field="native_cursor",
        rule="native_paging_arguments_unsupported", refused_arguments=["native_cursor"],
    )
    # A request refusal with a closed code: the action that sent it is asked again once.
    assert error.code in evidence.NATIVE_INSPECTION_ERROR_MESSAGES
    assert "This does not mean the source is missing." in error.public_message
    service = _read("application", "single_app", "functions_search_service.py")
    refusal = service[service.index("elif (native_cursor or cell_range) and native_inspection is None:"):]
    refusal = refusal[:refusal.index("raise LookupError(")]
    assert 'if extension not in (".pdf", ".pptx", ".xlsx", ".xlsm", ".xls"):' in refusal
    assert '"native_paging_arguments_unsupported", field=refused[0]' in refusal
    plugin = _read("application", "single_app", "semantic_kernel_plugins", "document_search_plugin.py")
    returned = plugin[plugin.index('"[DOCUMENT_METADATA] Native inspection request rejected."'):]
    returned = returned[:returned.index("except ScreeningError")]
    assert '"unsupported_arguments": list(error.refused_arguments)' in returned
    assert '"source_read_performed": False' in returned
    actions = _read("application", "single_app", "functions_orchestration_actions.py")
    assert "invocation.result.value.get('error_code') in NATIVE_INSPECTION_ERROR_MESSAGES" in actions


def test_an_unreported_source_does_not_make_the_returned_evidence_partial():
    runtime = _read("application", "single_app", "functions_orchestration_result_runtime.py")
    assert "_SOURCE_READING_CAPABILITIES = frozenset({" in runtime
    reading = runtime[runtime.index("_SOURCE_READING_CAPABILITIES = frozenset({"):]
    reading = reading[:reading.index("})")]
    for capability in ("tabular_analyze", "tabular_inspect", "document_analyze", "document_compare"):
        assert f"'{capability}'" in reading
    assert "read_state = 'complete' if current.completeness.status == 'complete' else 'partial'" in runtime
    assert "source_outcomes.setdefault(source_key(source), {})[key] = read_state" in runtime

    status = importlib.import_module("functions_evidence_status")
    searched = {"name": "memo.docx", "state": "complete", "evidence_count": 3}
    calculated = {"name": "ledger.csv", "state": "complete"}
    unreported = {"name": "Selected source 2", "state": "unknown"}
    # A searched file and a calculated one are complete evidence together.
    assert status.evidence_status_from_sources([searched, calculated])["state"] == "complete"
    # The rule the result reader applies when a source has no report: the known ones decide.
    rows = [searched, unreported]
    known = [row for row in rows if row["state"] != "unknown"]
    assert status.evidence_status_from_sources(rows)["state"] == "partial"
    assert status.evidence_status_from_sources(known)["state"] == "complete"
    assert 'known = [row for row in rows if row["state"] != "unknown"]' in runtime
    assert 'status["state"] = evidence_status_from_sources(' in runtime
    # A source that was searched and returned nothing still makes the evidence partial.
    assert status.evidence_status_from_sources([searched, {"name": "b", "state": "missing"}])["state"] == "partial"


def _run_record(created_at, step_id, arguments=None, inputs=None, aliases=None, digest_tag="a"):
    reference = {"tag": digest_tag, "step": step_id}
    return {
        "created_at": created_at,
        "plan": {"steps": [{"step_id": step_id, "arguments": arguments or {}, "inputs": inputs or {}}]},
        "result_aliases": aliases or {},
        "task_results": {step_id: reference},
    }, reference


def test_a_result_made_from_an_earlier_result_has_its_documents_in_any_order(monkeypatch):
    services = importlib.import_module("functions_orchestration_services")

    class _Output:
        def __init__(self, value):
            self.value = value

        def to_dict(self):
            return self.value

    class _Task:
        def __init__(self, value):
            self.outputs = [_Output(value)]

    monkeypatch.setattr(services.TaskResult, "from_dict", staticmethod(_Task))
    first, first_reference = _run_record(
        "2026-12-03T00:01:00", "compare", arguments={"document_ids": ["doc-1", "doc-2"]}, digest_tag="first",
    )
    second, second_reference = _run_record(
        "2026-12-03T00:02:00", "summarize",
        inputs={"prior": {"binding": {"existing_result": "saved_first"}}},
        aliases={"saved_first": first_reference}, digest_tag="second",
    )
    third, third_reference = _run_record(
        "2026-12-03T00:03:00", "export",
        inputs={"prior": {"binding": {"existing_result": "saved_second"}}},
        aliases={"saved_second": second_reference}, digest_tag="third",
    )
    digest = services.canonical_digest
    expected = {digest(reference): ["doc-1", "doc-2"] for reference in (first_reference, second_reference, third_reference)}
    # The runs are stored newest first; the documents are the same in that order and in any other.
    assert services.result_documents_by_digest([third, second, first]) == expected
    assert services.result_documents_by_digest([first, third, second]) == expected
    # Narrowed to the newest run alone, its result has no documents of its own to show: the
    # caller works the documents out before it narrows the runs.
    assert services.result_documents_by_digest([third]) == {digest(third_reference): []}
    route = _read("application", "single_app", "route_backend_orchestration.py")
    listed = route.index("retained_runs = list_conversation_runs(resolved_conversation_id, user_id, limit=50, strict=True)")
    narrowed = route.index("retained_runs = retained_runs[-10:]")
    assert listed < route.index("documents_by_result = result_documents_by_digest(retained_runs)") < narrowed
    assert "retained_runs, services.results, documents_by_result=documents_by_result," in route


def _attempt(run_id, attempt_index, failure, retry_of=None):
    return {
        "id": run_id, "status": "failed", "attempt_index": attempt_index,
        **({"retry_of_run_id": retry_of} if retry_of else {}),
        "plan": {"steps": [
            {"step_id": "header_image", "capability_id": "generate_image"},
            {"step_id": "article", "capability_id": "compose"},
        ]},
        "execution_steps": [
            {"step_id": "header_image", "status": "failed", "failure": failure},
            {"step_id": "article", "status": "failed", "failure": {"code": "dependency_unavailable"}},
        ],
    }


def test_a_transient_provider_failure_met_twice_is_not_a_stall():
    progress = importlib.import_module("functions_orchestration_progress")
    settings = {progress.REACTIVE_LOOP_SETTING: True}
    recovery = {"eligible": True, "requires_confirmation": False, "retry_step_ids": ["header_image", "article"]}
    limited = {"code": "provider_http_error", "provider_status": 429}
    first = _attempt("run-1", 1, limited)
    second = _attempt("run-2", 2, limited, retry_of="run-1")
    # The case of the test run: rate limited on two attempts, and no third was made.
    decision, reason = progress.automatic_continuation(second, recovery, settings, parent=first)
    assert reason is None and decision["kind"] == "retry" and (decision["round"], decision["round_limit"]) == (2, 2)
    # The round limit still ends it.
    third = _attempt("run-3", 3, limited, retry_of="run-2")
    assert progress.automatic_continuation(third, recovery, settings, parent=second) == (
        None, progress.OUTCOME_ROUND_LIMIT,
    )
    # The same refusal of the request itself, twice, is still a stall.
    refused = {"code": "step_failed"}
    assert progress.automatic_continuation(
        _attempt("run-2", 2, refused, retry_of="run-1"), recovery, settings, parent=_attempt("run-1", 1, refused),
    ) == (None, progress.OUTCOME_STALLED)
    # A provider error that does not pass by itself is not transient.
    denied = {"code": "provider_http_error", "provider_status": 403}
    assert progress.automatic_continuation(
        _attempt("run-2", 2, denied, retry_of="run-1"), recovery, settings, parent=_attempt("run-1", 1, denied),
    ) == (None, progress.OUTCOME_STALLED)


def test_a_reply_without_an_answer_says_so_plainly_and_states_causes_only():
    schema = importlib.import_module("functions_orchestration_schema")
    failures = [
        schema.build_failure("completeness_incomplete", step_id="prepare_deck", capability_id="compose"),
        schema.build_failure("dependency_unavailable", step_id="render_deck", capability_id="render_file"),
    ]
    text = schema.failure_explanation(failures, partial=True)
    assert text == (
        "I couldn't finish all of this request.\n\n"
        "Part of the response did not pass its final check and was held back."
    )
    # The step that only waited on the failed one is not listed as a second failure, and
    # the reader is not sent to the run details: the notice under the reply holds them.
    assert "dependency" not in text and "run details" not in text and "progress is saved" not in text
    assert schema.failure_explanation(failures[1:]).startswith("I couldn't complete this request.")
    assert schema.failure_causes(failures[1:]) == [schema.FAILURE_MESSAGES["dependency_unavailable"]]
    assert schema.failure_explanation([], cancelled=True) == "The run was stopped."
    assert schema.failure_explanation(failures, partial=True, answered=True) == schema.ANSWERED_PARTIAL_NOTE
    execution = _read("application", "single_app", "functions_orchestration_execution.py")
    opening = execution[execution.index('heading, _, causes = explanation.partition("\\n\\n")'):]
    assert "content.insert(0, heading)" in opening[:200]


def test_a_run_detail_reads_each_file_once_inside_one_bounded_read(monkeypatch):
    rendering = importlib.import_module("functions_orchestration_rendering")
    monkeypatch.setattr(rendering, "committed_artifact_card", lambda record: {"card": record["id"]})
    monkeypatch.setattr(
        rendering, "public_output",
        lambda record, unavailable_code=None: {
            "output_id": record["id"], "available": unavailable_code is None, "state": record["state"],
        },
    )
    monkeypatch.setattr(rendering, "_source_visibility_code", lambda error: "output_source_unavailable")
    events = []
    stored = {
        "a": {"id": "a", "state": "completed"}, "b": {"id": "b", "state": "rendering"},
        "c": {"id": "c", "state": "completed"}, "d": {"id": "d", "state": "waiting"},
    }

    class _Operation:
        def __enter__(self):
            events.append("read begins")

        def __exit__(self, *exc):
            events.append("read ends")
            return False

    def authorize(record):
        events.append(f"authorize {record['id']}")
        if record["id"] == "c":
            raise PermissionError("source access was withdrawn")
        return record

    def fail(output_id, **kwargs):
        events.append(f"close {output_id}")
        return {"id": output_id, "state": "failed"}

    service = rendering.OrchestrationRenderingService.__new__(rendering.OrchestrationRenderingService)
    service.store = types.SimpleNamespace(
        list_outputs=lambda run_id: [dict(stored[name]) for name in "abcd"],
        get=lambda output_id: dict(stored[output_id]), fail=fail,
    )
    service.results = types.SimpleNamespace(read_operation=_Operation)
    service._authorize_read_record = authorize
    service._pending_deadline_exceeded = lambda record: record["id"] == "d"
    outputs, artifacts = service.public_outputs_and_artifacts("run-1")
    # Every file is authorized once, inside one bounded read; the file past its deadline is
    # closed after that read has ended, because the bounded read never spans a write.
    assert events == [
        "read begins", "authorize a", "authorize b", "authorize c", "authorize d", "read ends", "close d",
    ]
    # One file that cannot be read does not hide the others.
    assert [(item["output_id"], item["available"], item["state"]) for item in outputs] == [
        ("a", True, "completed"), ("b", True, "rendering"), ("c", False, "completed"), ("d", True, "failed"),
    ]
    assert artifacts == [{"card": "a"}]
    source = _read("application", "single_app", "functions_orchestration_rendering.py")
    listing = source[source.index("def public_outputs_and_artifacts("):source.index("def claim_due(")]
    assert "with self.results.read_operation():" in listing
    # Nothing is kept from one poll to the next.
    assert "cache" not in listing.replace("fresh\n        authority", "")
    route = _read("application", "single_app", "route_backend_orchestration.py")
    row = route[route.index("def _run_summary_row("):route.index("def _run_detail_row(")]
    assert "services.rendering.public_outputs_and_artifacts(" in row
    assert "services.rendering.committed_artifacts(" not in row


def test_an_agent_that_writes_nothing_is_not_saved_as_an_empty_answer():
    chats = CHAT_SOURCES.read_text(encoding="utf-8")
    contracts = _read("application", "single_app", "agent_interaction_contracts.py")
    assert "AGENT_EMPTY_REPLY_NOTE = 'The agent finished without writing a reply." in contracts
    assert "from agent_interaction_contracts import AGENT_EMPTY_REPLY_NOTE" in chats
    guard = chats[chats.index('"[STREAMING] Agent stream returned no assistant content."') - 700:]
    guard = guard[:1600]
    assert "if not accumulated_content.strip():" in guard
    assert "accumulated_content = AGENT_EMPTY_REPLY_NOTE" in guard
    # The note is sent to the page as the reply's content, and the agent is not invoked again.
    assert "yield f\"data: {json.dumps({'content': accumulated_content})}\\n\\n\"" in guard
    assert "invoke_stream" not in guard


def test_a_finding_with_nothing_to_act_on_is_counted_and_logged(monkeypatch):
    ledger_module = importlib.import_module("functions_orchestration_turn_ledger")
    logged = []
    monkeypatch.setattr(ledger_module, "log_event", lambda message, **kwargs: logged.append((message, kwargs)))
    has_detail = ledger_module.finding_has_detail
    # Codes and positions name a rule; an observation gives something to act on.
    assert has_detail({"category": "relational_match_ambiguous", "check": "left_reuse", "step_index": 3}) is False
    assert has_detail({"category": "x", "location": {"step_op": "join"}, "program": {"steps": [1]}}) is False
    assert has_detail({"category": "x", "feedback": {"left_rows": 4}}) is True
    assert has_detail({"error_code": "x", "unsupported_arguments": ["native_cursor"]}) is True
    # Text does not say by its shape.
    assert has_detail("The plan must name a selected document.") is None

    ledger = ledger_module.TurnLedger()
    author = ledger_module.Exchange(ledger, "step", "program_author", 4, run_id="run-1", step_id="calculate")
    author.call()
    author.told({"category": "relational_match_ambiguous", "check": "effective_interval_overlap"},
                code="relational_match_ambiguous", rule="effective_interval_overlap")
    author.call()
    author.told({"category": "relational_match_missing", "feedback": {"left_rows": 4}}, code="relational_match_missing")
    ledger.append("step", "server", "ended", run_id="run-1", step_id="calculate", outcome="failed", code="result_invalid")
    # A step that failed and whose author was never asked again, and one that only waited.
    ledger.append("step", "server", "ended", run_id="run-1", step_id="read", outcome="failed", code="step_failed")
    ledger.append("step", "server", "ended", run_id="run-1", step_id="write", outcome="failed", code="dependency_unavailable")
    summary = ledger.summary()
    assert (summary["finding_count"], summary["finding_without_detail_count"]) == (2, 1)
    assert summary["failed_step_without_correction_count"] == 1
    bare = [extra for message, extra in logged if message.endswith("A finding was returned without detail.")]
    assert len(bare) == 1
    assert bare[0]["extra"]["ledger_author"] == "program_author"
    assert bare[0]["extra"]["finding_code"] == "relational_match_ambiguous"
    assert bare[0]["extra"]["finding_rule"] == "effective_interval_overlap"
    # The log keeps the code and rule of such a finding.
    appinsights = _read("application", "single_app", "functions_appinsights.py")
    assert '"findingcode", "findingrule",' in appinsights


def test_a_directly_made_web_search_that_fails_is_made_again():
    chats = CHAT_SOURCES.read_text(encoding="utf-8")
    # From 1.0.162 the wait is the one provider-condition policy's, not a fixed 3 and 10
    # seconds (run 21: four searches spent those 13 seconds inside a three-minute limit).
    assert "WEB_SEARCH_RETRY_WAIT_SECONDS" not in chats
    search = chats[chats.index("def perform_web_search("):]
    retry = search[search.index("def search_with_provider_wait(search):"):]
    retry = retry[:retry.index("def search_gave_up(")]
    # Only a search made directly; one inside an orchestration step is that step's single invocation.
    assert "direct_search = invocation_capture is None and _execution_control is None" in search
    assert "if not direct_search:\n            return search()" in retry
    assert "call_after_provider_wait(\n                search, failure_of=search_condition_of, stage='web_search'," in retry
    assert "budget=provider_wait.budget, cancel_requested=provider_wait.cancel_requested," in retry
    # A refusal of the request itself is not made again: the policy types a 4xx that is not
    # a limit, and a request the provider says it will not run, as failures that do not pass.
    conditions = importlib.import_module("functions_provider_conditions")
    for facts in ({"status": 400}, {"status": 403}, {"provider_code": "invalid_prompt"}):
        refused = conditions.provider_condition(conditions.provider_facts(**facts))
        assert conditions.ProviderWaitBudget().next_wait(refused) is None
    assert "time.sleep(" not in retry


def test_a_listed_source_takes_the_name_its_run_holds():
    runtime = importlib.import_module("functions_orchestration_result_runtime")
    status = {"state": "complete", "sources": [
        {"name": "memo.docx", "document_id": "doc-1", "state": "complete"},
        {"name": "Selected source 2", "document_id": "doc-2", "state": "complete"},
        {"name": "Selected source 3", "document_id": "doc-3", "state": "unknown"},
    ]}
    context = types.SimpleNamespace(
        execution_manifest=[{"document_id": "doc-2", "file_name": "ledger.csv"}], source_manifest=[],
        seeds={"document_labels": {"doc-1": "Another name", "doc-3": "bank.csv"}},
    )
    runtime._name_unnamed_sources(context, status)
    # A name a citation gave is kept; the others come from the run's manifest and labels.
    assert [row["name"] for row in status["sources"]] == ["memo.docx", "ledger.csv", "bank.csv"]
    runtime._name_unnamed_sources(context, None)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
