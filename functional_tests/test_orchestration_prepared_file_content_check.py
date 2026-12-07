#!/usr/bin/env python3
# test_orchestration_prepared_file_content_check.py
"""
Functional test for Word and PDF content checked when it is written, and the record of a render.
Version: 1.0.51
Implemented in: 1.0.9

This test ensures that content prepared for a Word or PDF file is held to that file's own
rules when it is written (items 53 and 90 of the loop proposal): a refusal goes back to the
content's author with the file's format, the rule, where it is and the measurements, for the
same bounded correction a slide deck gets, and content still refused once the correction is
spent is kept and refused by its file step under the same rule. The rules live in the
renderer only: the check renders the content with the file step's own request and discards
the file. It also ensures that the setting turns the check off, that only enabled Word and
PDF steps that read the output are checked, that a stop or an unreadable image ends a check
without a finding, that a size rule is a refusal of the content, and that the record of each
check, each render attempt and each failed file step reaches the log with the rule, the
format, the step, the place, the phase times and the size as values (items 46 and 54).
"""

import ast
import hashlib
import importlib
import json
import os
import sys
from io import BytesIO
from types import SimpleNamespace

import pytest
from docx import Document

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding, render_step  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

CHECKED = "[ORCHESTRATION_OUTPUT] Prepared content was checked against its file's rules."
ATTEMPT = "A file render attempt finished."
STEP_FAILED = "did not produce its file"
REPORT = "prepared_report_v1"
SENTENCE = "Evaluation complete."


def _table(columns, label="c"):
    header = "| " + " | ".join(f"{label}{index}" for index in range(columns)) + " |"
    rule = "|" + "---|" * columns
    row = "| " + " | ".join("1" for _ in range(columns)) + " |"
    return f"# Status\n\n{SENTENCE}\n\n{header}\n{rule}\n{row}\n"


GOOD = f"# Status\n\n{SENTENCE}\n\n| a | b |\n|---|---|\n| 1 | 2 |\n"
WIDE = _table(70)
# Different from WIDE, so a correction that still breaks the rule is not one that changed nothing.
WIDER = _table(71, label="d")


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _satisfied():
    """The answer check's report that every requirement is met, quoting the content.

    Each judgment says what it is about, as the check returns it from 1.0.6.
    """
    return json.dumps({"requirements": [{
        "id": "details", "requirement": "Include the evaluation status.", "status": "satisfied",
        "reason": "", "evidence_refs": [], "answer_quote": SENTENCE, "aspect": "content",
    }]})


def _candidate(text):
    """A correction the answer check asked for, as its author returns it from 1.0.51."""
    return json.dumps({"candidate": text})


def _capture(monkeypatch):
    """Every log record of the composition, the executor and the late imports of the logger."""
    appinsights = importlib.import_module("functions_appinsights")
    events = []

    def record(message, **kwargs):
        events.append((message, kwargs.get("extra") or {}))

    for name in ("functions_orchestration_composition", "functions_orchestration_executor"):
        monkeypatch.setattr(importlib.import_module(name), "log_event", record)
    monkeypatch.setattr(appinsights, "log_event", record)
    return events


def _records(events, text):
    return [extra for message, extra in events if text in message]


def _compose_calls(harness):
    return [call for call in harness.model_calls if call["messages"][0]["content"].startswith("Prepare only")]


def _files(harness, extension):
    return [
        record["data"] for (_container, name), record in harness.blobs.records.items()
        if name.endswith(extension) and "/images/" not in name
    ]


def _steps(harness):
    return {row["step_id"]: row for row in harness.run_store.list_run_steps(harness.run_id, "owner", "conversation-1")}


def _logged(extra):
    """What the log keeps of one record's fields: the telemetry filter, applied for real."""
    return importlib.import_module("functions_appinsights")._build_logger_extra("message", extra)


def _plan(harness, output_format, replies):
    harness.create(
        [compose_step(), render_step("save", output_format, profile=REPORT)],
        replies=replies, final_response=input_binding("prepare", "answer"),
    )


def test_version_includes_the_check_when_content_is_written():
    assert_app_version_at_least("1.0.9")


# ------------------------------------------------------------------------------------------
# The check, end to end through the real harness and renderers
# ------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("output_format", "rule", "measured"), [
    ("docx", "table_has_more_columns_than_word_allows", {"column_count": 70, "column_limit": 63}),
    ("pdf", "text_not_laid_out", {"layouts_tried": 3}),
])
def test_a_refusal_goes_back_to_the_author_and_the_corrected_content_is_rendered(
    harness, monkeypatch, output_format, rule, measured,
):
    print(f"Testing a {output_format} refusal at preparation...")
    events = _capture(monkeypatch)
    _plan(harness, output_format, [WIDE, GOOD])

    harness.prepare().execute()

    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    calls = _compose_calls(harness)
    assert len(calls) == 2 and harness.replies == []
    correction = calls[1]["messages"][-1]["content"]
    assert "was refused by the Word or PDF file it is written for" in correction
    issues, _ = json.JSONDecoder().raw_decode(correction.split("Validation differences: ", 1)[1])
    assert len(issues) == 1
    assert issues[0]["output_format"] == output_format and issues[0]["rule"] == rule
    assert {name: issues[0][name] for name in measured} == measured
    assert correction.endswith("Return only the complete prepared text.")
    assert "JSON object" not in correction
    # Names and counts only: none of the content's text is in the finding.
    assert "c69" not in correction and SENTENCE not in correction

    # One check, of the first reply. The kept content is rendered by its file step.
    checks = _records(events, CHECKED)
    assert len(checks) == 1
    check = checks[0]
    assert check["outcome"] == "refused" and check["output_format"] == output_format
    assert check["stage"] == "file_content_check" and check["render_rule"] == rule
    assert check["step_id_hash"] == _hash("save") and check["producer_step_id_hash"] == _hash("prepare")
    assert type(check["check_ms"]) is int and type(check["content_check_ms"]) is int
    for name, value in measured.items():
        assert check[f"refusal_{name}"] == value
    assert "run_id" not in check and "step_id" not in check
    retries = [extra for message, extra in events if extra.get("reason") == "compose_file_content_retry"]
    assert len(retries) == 1

    files = _files(harness, f".{output_format}")
    assert len(files) == 1
    if output_format == "docx":
        text = "\n".join(paragraph.text for paragraph in Document(BytesIO(files[0])).paragraphs)
        assert SENTENCE in text and "c69" not in text

    # Item 54: the attempt's record says the format, the size, the counts and each phase.
    attempts = _records(events, ATTEMPT)
    assert len(attempts) == 1 and attempts[0]["status"] == "completed"
    facts = attempts[0]
    assert facts["output_format"] == output_format and facts["size_bytes"] == len(files[0])
    for phase in (
        "source_open_ms", "render_ms", "source_read_ms", "content_check_ms", "write_ms",
        "verify_ms", "intent_ms", "stage_ms", "reconcile_ms", "commit_ms", "claim_checks_ms",
    ):
        assert type(facts.get(phase)) is int, phase
    if output_format == "pdf":
        assert facts["page_count"] >= 1 and facts["layouts_tried"] >= 1 and type(facts["layout_ms"]) is int

    # Every field reaches the log as its value, never as a length (item 73).
    logged = _logged(check)
    assert logged["sc_outcome"] == "refused" and logged["sc_output_format"] == output_format
    assert logged["sc_render_rule"] == rule and logged["sc_stage"] == "file_content_check"
    for name, value in measured.items():
        assert logged[f"sc_refusal_{name}"] == value
    assert logged["sc_producer_step_id_hash"] == _hash("prepare")
    logged = _logged(facts)
    assert logged["sc_output_format"] == output_format and logged["sc_size_bytes"] == len(files[0])
    assert type(logged["sc_render_ms"]) is int
    print("Test passed!")


def test_content_refused_after_its_correction_is_refused_by_its_file_step_under_the_same_rule(
    harness, monkeypatch,
):
    print("Testing content still refused once the correction is spent...")
    events = _capture(monkeypatch)
    _plan(harness, "docx", [WIDE, WIDER])

    harness.prepare().execute()

    assert len(_compose_calls(harness)) == 2
    steps = _steps(harness)
    assert steps["prepare"]["status"] == "completed"
    assert steps["save"]["status"] == "failed"
    failure = steps["save"]["failure"]
    assert failure["repeats_on_retry"] is True
    assert failure["render_refusal"]["rule"] == "table_has_more_columns_than_word_allows"
    assert failure["render_refusal"]["column_count"] == 71
    assert _files(harness, ".docx") == []

    # Item 46: the rule, the format, the step and the place, from the log alone.
    attempts = _records(events, ATTEMPT)
    assert len(attempts) == 1
    attempt = attempts[0]
    assert attempt["output_format"] == "docx" and attempt["output_code"] == "size_limit"
    assert attempt["renderer_code"] == "limit_exceeded"
    assert attempt["render_rule"] == "table_has_more_columns_than_word_allows"
    assert attempt["refusal_column_count"] == 71 and attempt["refusal_block_number"] == 3
    assert attempt["step_id_hash"] == _hash("save")
    failed = _records(events, STEP_FAILED)
    assert len(failed) == 1
    assert failed[0]["render_rule"] == "table_has_more_columns_than_word_allows"
    assert failed[0]["refusal_column_count"] == 71 and failed[0]["output_format"] == "docx"
    logged = _logged(attempt)
    assert logged["sc_renderer_code"] == "limit_exceeded"
    assert logged["sc_render_rule"] == "table_has_more_columns_than_word_allows"
    assert logged["sc_refusal_column_count"] == 71
    print("Test passed!")


def test_the_answer_check_returns_a_file_refusal_while_a_correction_remains(harness, monkeypatch):
    print("Testing the file refusal inside the answer check...")
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    events = _capture(monkeypatch)
    _plan(harness, "docx", [WIDE, _candidate(GOOD), _satisfied()])

    harness.prepare().execute()

    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    assert len(harness.model_calls) == 3 and harness.replies == []
    correction = json.loads(harness.model_calls[1]["messages"][-1]["content"])
    finding = " ".join(item for item in correction["deficiencies"] if type(item) is str)
    assert "table_has_more_columns_than_word_allows" in finding
    assert finding.endswith("Return only the complete prepared text.")
    report = _steps(harness)["prepare"]["task_completeness"]
    assert report["corrections"] == 1
    # The first candidate was refused and the corrected one accepted, each checked once.
    assert [check["outcome"] for check in _records(events, CHECKED)] == ["refused", "accepted"]
    assert len(_files(harness, ".docx")) == 1
    print("Test passed!")


def test_the_answer_check_keeps_refused_content_once_its_corrections_are_spent(harness, monkeypatch):
    print("Testing the answer check once its corrections are spent...")
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    harness.settings["chat_orchestration_completeness_max_corrections"] = 1
    events = _capture(monkeypatch)
    _plan(harness, "docx", [WIDE, _candidate(WIDER), _satisfied()])

    harness.prepare().execute()

    assert len(harness.model_calls) == 3 and harness.replies == []
    steps = _steps(harness)
    # The content is kept, not failed as incomplete, and its file step refuses it.
    assert steps["prepare"]["status"] == "completed"
    assert steps["prepare"]["task_completeness"]["corrections"] == 1
    assert steps["save"]["failure"]["render_refusal"]["rule"] == "table_has_more_columns_than_word_allows"
    # The spent allowance asks for no second check of the corrected content.
    assert [check["outcome"] for check in _records(events, CHECKED)] == ["refused"]
    print("Test passed!")


def test_the_setting_off_leaves_the_rules_to_the_file_step(harness, monkeypatch):
    print("Testing the setting turns the check off...")
    rendering = importlib.import_module("functions_orchestration_rendering")
    harness.settings[rendering.FILE_CONTENT_CHECK_SETTING] = False
    events = _capture(monkeypatch)
    _plan(harness, "docx", [WIDE])

    harness.prepare().execute()

    assert len(_compose_calls(harness)) == 1 and _records(events, CHECKED) == []
    steps = _steps(harness)
    assert steps["prepare"]["status"] == "completed"
    assert steps["save"]["failure"]["render_refusal"]["rule"] == "table_has_more_columns_than_word_allows"
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# Which steps are checked, and what ends a check without a finding
# ------------------------------------------------------------------------------------------

class _Renderer:
    """The renderer the service calls: records each request, then renders or raises."""

    def __init__(self, *, raises=None, stop_after=None):
        self.requests = []
        self.raises = raises
        self.stop_after = stop_after

    def __call__(self, **kwargs):
        request = kwargs["export_request"]
        self.requests.append((request.output_format, request.profile, request.title))
        if kwargs.get("check") is not None:
            kwargs["check"]()
        if self.raises is not None:
            raise self.raises
        generated = importlib.import_module("functions_generated_file_exports")
        return generated.build_generated_file_export(**kwargs)


def _context(renderer, steps, *, monotonic=None):
    """A bound context with a real rendering service built around ``renderer``."""
    rendering = importlib.import_module("functions_orchestration_rendering")
    contracts = importlib.import_module("functions_generated_export_contracts")
    service = object.__new__(rendering.OrchestrationRenderingService)
    results = object()
    service.__dict__.update(
        results=results, renderer=renderer, max_output_bytes=8 * 1024 * 1024,
        limits=contracts.GeneratedFileExportLimits(), office_limits=None, image_resolver=None,
        image_asset_reader=None, full_check_interval=5.0, monotonic=monotonic or (lambda: 0.0),
    )
    return SimpleNamespace(
        rendering_service=service, result_service=results, plan_steps=steps,
        run_id="run-1", conversation_id="conversation-1", turn_id="turn-1",
    )


def _file_step(step_id, output_format, *, output="answer", source="prepare", enabled=True, title=None):
    step = render_step(step_id, output_format, source=source, output=output, profile=REPORT)
    if title is not None:
        step["arguments"]["options"] = {"title": title}
    return {**step, "enabled": enabled}


def _check(context, *, value=GOOD, kind="markdown-v1", settings=None, cancel_requested=None):
    rendering = importlib.import_module("functions_orchestration_rendering")
    return rendering.check_prepared_file_content(
        {"step_id": "prepare"}, {"name": "answer", "kind": kind}, value, context,
        settings=settings if settings is not None else {}, cancel_requested=cancel_requested,
    )


def test_only_enabled_word_and_pdf_steps_that_read_the_output_are_checked(monkeypatch):
    print("Testing which file steps are checked...")
    events = _capture(monkeypatch)
    renderer = _Renderer()
    steps = [
        _file_step("word", "docx", title="Quarterly report"),
        _file_step("pdf_off", "pdf", enabled=False),
        _file_step("pdf", "pdf"),
        _file_step("other_output", "docx", output="notes"),
        _file_step("other_step", "docx", source="elsewhere"),
        {**render_step("text", "md"), "enabled": True},
        {"step_id": "prepare", "capability_id": "compose", "inputs": {}},
    ]
    assert _check(_context(renderer, steps)) is None
    # The file step's own request, its title included, in plan order.
    assert renderer.requests == [("docx", REPORT, "Quarterly report"), ("pdf", REPORT, None)]
    assert [check["outcome"] for check in _records(events, CHECKED)] == ["accepted", "accepted"]
    accepted = _records(events, CHECKED)[0]
    assert accepted["block_count"] == 3 and accepted["table_count"] == 1 and accepted["size_bytes"] > 0

    # Nothing to check: another kind of output, no text, or a service bound to other results.
    renderer.requests.clear()
    assert _check(_context(renderer, steps), kind="records-v1", value=[{"a": 1}]) is None
    assert _check(_context(renderer, steps), value="   ") is None
    context = _context(renderer, steps)
    context.result_service = object()
    assert _check(context) is None
    assert renderer.requests == []
    print("Test passed!")


def test_the_setting_off_renders_nothing():
    rendering = importlib.import_module("functions_orchestration_rendering")
    renderer = _Renderer()
    off = {rendering.FILE_CONTENT_CHECK_SETTING: False}
    assert _check(_context(renderer, [_file_step("word", "docx")]), value=WIDE, settings=off) is None
    assert renderer.requests == []


def test_a_stop_ends_the_checks_without_a_finding(monkeypatch):
    print("Testing a stop during the check...")
    events = _capture(monkeypatch)
    renderer = _Renderer()
    steps = [_file_step("word", "docx"), _file_step("pdf", "pdf")]
    asked = []

    def stopped():
        asked.append(True)
        return True

    assert _check(_context(renderer, steps), value=WIDE, cancel_requested=stopped) is None
    assert asked == [True] and len(renderer.requests) == 1
    assert [check["outcome"] for check in _records(events, CHECKED)] == ["stopped"]

    # A probe that cannot answer stops the check the same way: the step's own checks report it.
    def broken():
        raise RuntimeError("PRIVATE probe failure")

    events.clear()
    assert _check(_context(_Renderer(), steps), value=WIDE, cancel_requested=broken) is None
    assert [check["outcome"] for check in _records(events, CHECKED)] == ["stopped"]
    assert "PRIVATE" not in repr(events)
    print("Test passed!")


def test_the_stop_probe_is_asked_at_most_once_per_interval():
    rendering = importlib.import_module("functions_orchestration_rendering")
    clock = SimpleNamespace(now=100.0)
    service = SimpleNamespace(monotonic=lambda: clock.now, full_check_interval=5.0)
    asked = []
    check = rendering._paced_stop(service, lambda: asked.append(clock.now) or False)
    for _ in range(50):
        check()
    clock.now += 4.75
    check()
    clock.now += 0.5
    check()
    assert asked == [100.0, 105.25]
    assert rendering._paced_stop(service, None) is None


@pytest.mark.parametrize("code", ["source_unavailable", "render_io", "access_denied"])
def test_an_unreadable_input_is_not_a_finding(monkeypatch, code):
    office = importlib.import_module("functions_office_file_renderers")
    events = _capture(monkeypatch)
    error = office.OfficeRenderError(code)
    # A rule on an error that is not a refusal of the content is still not a finding.
    error.detail = {"rule": "image_that_was_not_supplied", "block_number": 1}
    assert _check(_context(_Renderer(raises=error), [_file_step("word", "docx")])) is None
    checks = _records(events, CHECKED)
    assert len(checks) == 1 and checks[0]["outcome"] == "not_checked"
    assert checks[0]["renderer_code"] == code and "render_rule" not in checks[0]
    assert not any(name.startswith("refusal_") for name in checks[0])


def test_a_refusal_raises_one_finding_for_each_refused_file(monkeypatch):
    rendering = importlib.import_module("functions_orchestration_rendering")
    contracts = importlib.import_module("functions_orchestration_result_contracts")
    _capture(monkeypatch)
    steps = [_file_step("word", "docx"), _file_step("pdf", "pdf")]
    with pytest.raises(contracts.ResultContractError) as raised:
        _check(_context(_Renderer(), steps), value=WIDE)
    error = raised.value
    assert error.code == rendering.FILE_CONTENT_REFUSED
    assert [issue["output_format"] for issue in error.validation_issues] == ["docx", "pdf"]
    assert error.validation_issues[0] == {
        "output_format": "docx", "rule": "table_has_more_columns_than_word_allows",
        "column_count": 70, "column_limit": 63, "block_number": 3, "block_tag": "table",
    }
    assert error.validation_issues[1]["rule"] == "text_not_laid_out"
    assert "c69" not in json.dumps(error.validation_issues)


def test_a_size_rule_is_a_refusal_of_the_content():
    rendering = importlib.import_module("functions_orchestration_rendering")
    office = importlib.import_module("functions_office_file_renderers")
    assert rendering.output_failure(office.OfficeRenderError("limit_exceeded"))[0] == "size_limit"
    assert rendering.render_refuses_content("size_limit") is True
    assert rendering.render_refuses_content("render_io") is False


def test_a_correction_for_prepared_text_asks_for_the_text():
    composition = importlib.import_module("functions_orchestration_composition")
    contracts = importlib.import_module("functions_orchestration_result_contracts")
    error = contracts.ResultContractError("result_file_content_refused")
    error.validation_issues = [{"output_format": "pdf", "rule": "text_not_laid_out", "layouts_tried": 3}]
    outputs = [{"name": "answer", "kind": "markdown-v1"}]
    text = composition._compose_correction(error, outputs, plain_text=True)
    assert "was refused by the Word or PDF file it is written for" in text
    assert '"rule": "text_not_laid_out"' in text and text.endswith("Return only the complete prepared text.")
    assert "JSON object" not in text
    as_json = composition._compose_correction(error, outputs)
    assert "Reply again with only one JSON object whose keys are exactly" in as_json


# ------------------------------------------------------------------------------------------
# The record of a render
# ------------------------------------------------------------------------------------------

def test_every_refusal_fact_reaches_the_log_as_its_value():
    """Each place and measurement a renderer names is a count or a yes or no in the log."""
    rendering = importlib.import_module("functions_orchestration_rendering")
    appinsights = importlib.import_module("functions_appinsights")
    with open(os.path.join(str(APP_ROOT), "functions_office_file_renderers.py"), encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            function = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
            if function in {"_refused", "_require", "_located"}:
                names.update(keyword.arg for keyword in node.keywords if keyword.arg and keyword.arg != "rule")
    assert {"block_number", "line_number", "page_number", "column_count", "layouts_tried"} <= names
    for name in sorted(names):
        fields = rendering.refusal_log_fields({"rule": "a_rule", name: 7})
        assert fields == {f"refusal_{name}": 7}
        assert not appinsights._is_sensitive_log_key(f"refusal_{name}"), name
        assert appinsights._build_logger_extra("m", fields)[f"sc_refusal_{name}"] == 7, name
    # A name, such as a tag, and a list stay out of the log.
    assert rendering.refusal_log_fields({"rule": "a_rule", "tag": "details", "cell_counts_found": [1, 2]}) == {}
    assert rendering.refusal_log_fields(None) == {}
    # The new codes reach the log as their values.
    logged = appinsights._build_logger_extra("m", {
        "renderer_code": "limit_exceeded", "staging_check": "file_not_found",
        "read_kind": "answer_after_publish", "read_outcome": "not_found", "publish_operation": "create",
    })
    assert logged["sc_renderer_code"] == "limit_exceeded" and logged["sc_staging_check"] == "file_not_found"
    assert logged["sc_read_kind"] == "answer_after_publish" and logged["sc_read_outcome"] == "not_found"
    assert logged["sc_publish_operation"] == "create"


def test_phases_and_rendered_counts_are_numbers():
    rendering = importlib.import_module("functions_orchestration_rendering")
    clock = SimpleNamespace(now=10.0)
    phases = rendering._Phases(lambda: clock.now)

    def fail_in_stage():
        """A phase that ends in an error still counts its time."""
        with phases("stage"):
            clock.now += 0.25
            raise RuntimeError("the phase still counts")

    with phases("render"):
        clock.now += 1.25
    with phases("render"):
        clock.now += 0.5
    with pytest.raises(RuntimeError):
        fail_in_stage()
    assert phases.facts() == {"render_ms": 1750, "stage_ms": 250}
    rendered = SimpleNamespace(
        size_bytes=2048, metadata={"page_count": 3, "layouts_tried": 1, "title": "PRIVATE", "block_count": "4"},
    )
    assert rendering._rendered_counts(rendered) == {"page_count": 3, "layouts_tried": 1, "size_bytes": 2048}
    assert rendering._rendered_counts(SimpleNamespace()) == {}


def test_the_check_after_staging_says_what_it_did_not_find():
    """Item 46: a staged file that is not found says whether its message or its file is missing."""
    artifacts = importlib.import_module("functions_orchestration_artifacts")
    transport = object.__new__(artifacts.OrchestrationArtifactTransport)
    told = []

    assert transport.reconcile({"intent": None}, check=lambda: None, missing=told.append) is False
    assert told == ["no_intent"]
    # Without a listener the result is unchanged.
    assert transport.reconcile({"intent": None}, check=lambda: None) is False

    class _Stream:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    descriptor = {"name": "fixture"}
    transport.message = lambda record, committed=False: None
    transport._synthetic_message = lambda record, value: {"descriptor": value}
    transport.open_stream = lambda candidate, check: _Stream()
    told.clear()
    assert transport.reconcile({"intent": descriptor}, check=lambda: None, missing=told.append) is False
    assert told == ["message_not_found"]

    def gone(candidate, check):
        raise artifacts.ResourceNotFoundError("PRIVATE blob name")

    transport.open_stream = gone
    told.clear()
    assert transport.reconcile({"intent": descriptor}, check=lambda: None, missing=told.append) is False
    assert told == ["file_not_found"]
