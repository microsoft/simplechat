# test_generated_file_several_named_results.py
#!/usr/bin/env python3
"""
Functional test for a file made from several named action results.
Version: 1.0.319
Implemented in: 1.0.261

In run 25 (NASA-02 turn 3) a person asked an agent to put the exceptions in a CSV. The exceptions
were rows of three functions (a history read once per parameter, the alarms and the events), and
GeneratedFile.use_action_result took the rows of one. The agent named a function it had called,
with the plugin name of its own tool list; the call's record carried the plugin's class label
only, so the server answered that the function was not called, and no file was made.

The saved turn's calls are rebuilt here with invented names: the same calls, rows, columns and
values. This test ensures that:
- either plugin name of a call names it, and a wrong one says so (plugin_not_matched);
- several results make one file: every row says its result, the columns are the union, an
  argument of the calls can be a column, and the row count is the sum of the results' rows;
- a typed condition keeps the rows the request is about, and what it left out is stated;
- rows dropped as repeats and the arguments the calls differ by are stated;
- a refused name selects nothing and returns what can be named, with counts and columns;
- the file step reads the same selection after the reply, for each format;
- a call made through an agent's kernel records the name it was called under.
"""

import ast
import asyncio
import csv
from dataclasses import replace
import importlib
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SINGLE_APP_DIR = ROOT / "application" / "single_app"
sys.path.insert(0, str(SINGLE_APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from semantic_kernel.connectors.ai.function_calling_utils import (  # noqa: E402
    kernel_function_metadata_to_function_call_format,
)
from semantic_kernel.contents import ChatMessageContent, FunctionCallContent  # noqa: E402
from semantic_kernel.functions import kernel_function  # noqa: E402

import functions_generated_file_exports as exports  # noqa: E402
# Loaded before the question runtime's fixtures lay stub logging modules over the app's.
import semantic_kernel_plugins.generated_file_plugin as generated_file_plugin  # noqa: E402

# The real local-agent question runtime: a Semantic Kernel agent with a scripted model.
from test_action_credentials_sk_continuation import continuation_services, runtime  # noqa: E402,F401
from test_guided_user_input import input_runtime  # noqa: E402,F401
from test_support.versioning import assert_app_version_at_least  # noqa: E402

IMPLEMENTED_VERSION = "1.0.261"
REQUEST = "Put the exceptions in a CSV so the engineer can review them."
REPLY = "The exceptions are the warning samples, alarms and events of the exercise window."
LABEL = "YamcsPlugin"
CALLED = "DemoTelemetryReadOnly"
MINUTES = ("55", "50", "45", "40", "35", "30", "25", "20", "15", "10", "05", "00")
# Values and the samples marked as warnings, one history read per parameter.
HISTORY = {
    "/Demo/Unit-1/voltage": ((27.8, 27.1, 26.4, 25.8, 25.2, 25.4, 25.9, 26.6, 27.2, 27.7, 28.0, 28.2), range(2, 7)),
    "/Demo/Unit-1/charge": ((76, 62, 49, 40, 34, 38, 48, 61, 71, 79, 83, 86), range(4, 6)),
    "/Demo/Unit-1/margin": ((13, 9, 5, 2, 0.5, 1, 3, 7, 10, 13, 15, 16), range(3, 6)),
    "/Demo/Unit-1/contact": ((0, 1, 1, 1, 0, 0, 0, 1, 1, 1, 0, 0), None),
    "/Demo/Unit-1/link": ((0, 91, 76, 55, 0, 0, 0, 60, 88, 92, 0, 0), None),
}
HISTORY_COLUMNS = ["generation_time", "reception_time", "eng_value", "monitoring_result", "validity_status"]


def _at(minute):
    return f"2026-01-05T00:{minute}:00+00:00"


def _citation(function_name, rows, arguments=None, *, label=LABEL, called=CALLED, **payload):
    return {
        "plugin_name": label, "function_name": function_name, "success": True,
        "function_arguments": arguments or {},
        "function_result": {"success": True, "row_count": len(rows), "rows": rows, "truncated": False, **payload},
        **({"called_plugin_name": called} if called else {}),
    }


def _samples(values, warnings):
    return [
        {
            "generation_time": _at(minute), "reception_time": _at(minute), "eng_value": value, "raw_value": None,
            "monitoring_result": None if warnings is None else "WARNING" if index in warnings else "IN_LIMITS",
            "validity_status": "ACQUIRED",
        }
        for index, (minute, value) in enumerate(zip(MINUTES, values))
    ]


ALARMS = [
    {"name": f"/Demo/Unit-1/{name}", "severity": "WARNING", "trigger_time": _at(start), "update_time": _at(stop),
     "is_acknowledged": False, "acknowledged_by": None, "violation_count": violations, "count": count}
    for name, start, stop, violations, count in (
        ("margin", "30", "45", 3, 4), ("event/MARGIN_LOW", "30", "30", 1, 1), ("charge", "30", "40", 2, 3),
        ("voltage", "25", "50", 5, 6), ("event/LINK_DEGRADED", "20", "20", 1, 1),
    )
]
EVENTS = [
    {"generation_time": _at(minute), "reception_time": _at(minute), "severity": severity, "message": f"Demo {kind}",
     "event_type": kind, "source": "DEMO/Unit-1", "sequence_number": number}
    for minute, severity, kind, number in (
        ("50", "INFO", "MARGIN_RECOVERY", 5), ("30", "WARNING", "MARGIN_LOW", 3), ("30", "INFO", "CONTACT_START", 4),
        ("20", "WARNING", "LINK_DEGRADED", 2), ("10", "INFO", "CONTACT_START", 1), ("00", "INFO", "CONTACT_START", 0),
    )
]
WINDOW = {"start": "2026-01-05T00:00:00Z", "stop": "2026-01-05T01:00:00Z"}
REGISTER = {
    "plugin_name": "TabularProcessingPlugin", "function_name": "filter_rows", "success": True,
    "function_result": json.dumps({"filename": "register.csv", "data": [{"contact_id": "C-1"}], "has_more": False}),
}
# The turn: what the chat ran before the agent, then the agent's seven calls.
TURN = [
    REGISTER,
    *(_citation("list_parameter_history", _samples(values, warnings), {"parameter": parameter, **WINDOW})
      for parameter, (values, warnings) in HISTORY.items()),
    _citation("list_alarms", ALARMS, dict(WINDOW)),
    _citation("list_events", EVENTS, dict(WINDOW)),
]
HISTORY_NAMED = {"function_name": "list_parameter_history", "argument_columns": ["parameter"]}
THREE_RESULTS = [HISTORY_NAMED, {"function_name": "list_alarms"}, {"function_name": "list_events"}]
EXCEPTIONS = [
    {**HISTORY_NAMED, "rows_where": {"column": "monitoring_result", "values": ["WARNING"]}},
    {"function_name": "list_alarms", "plugin_name": CALLED, "rows_where": {"column": "severity", "values": ["WARNING"]}},
    {"function_name": "list_events", "rows_where": {"column": "severity", "values": ["WARNING"]}},
]


def resolve(named, calls=TURN):
    return exports.resolve_named_action_results(calls, named)


def selection(resolved):
    """The citation the tool leaves: the resolved selection without its rows."""
    assert "finding" not in resolved, resolved
    return {
        "plugin_name": "GeneratedFile", "function_name": "use_action_result", "success": True,
        "function_result": json.dumps({"selected": True, **{key: value for key, value in resolved.items() if key != "rows"}}),
    }


def _csv(text):
    return list(csv.DictReader(io.StringIO(text)))


def _source_function(file_name, name, namespace):
    """One function of a module too large to import here, run from its own source."""
    source = (SINGLE_APP_DIR / file_name).read_text(encoding="utf-8")
    node = next(item for item in ast.parse(source).body if isinstance(item, ast.FunctionDef) and item.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), file_name, "exec"), namespace)
    return namespace[name]


@pytest.fixture(autouse=True)
def _version():
    assert_app_version_at_least(IMPLEMENTED_VERSION)


# --- Naming a result ---------------------------------------------------------------------------


def test_the_saved_call_resolves_by_the_name_the_agent_knows():
    """Run 25: list_alarms, with the action's name on the agent's kernel, was "not called"."""
    for plugin in (CALLED, LABEL, "", None):
        resolved = resolve([{"function_name": "list_alarms", "plugin_name": plugin}])
        assert resolved["row_count"] == 5, plugin
        assert resolved["results"][0]["plugin_name"] == CALLED
    # One result and no condition: the rows as before, with no source column.
    assert "source_column" not in resolved and "source_result" not in resolved["columns"]


def test_a_plugin_that_did_not_make_the_call_is_not_matched():
    refused = resolve([{"function_name": "list_alarms", "plugin_name": "AnotherAction"}])
    assert refused["finding"] == "plugin_not_matched"
    assert refused["refused_results"] == [{
        "index": 0, "error_code": "plugin_not_matched", "function_name": "list_alarms",
        "plugin_name": "AnotherAction", "plugin_names": [CALLED],
    }]


def test_two_actions_of_one_type_are_told_apart():
    """Both record the same class label; only the names they were called under differ."""
    two = [
        _citation("list_events", EVENTS[:2], called="PrimaryTelemetry"),
        _citation("list_events", EVENTS[2:], called="BackupTelemetry"),
    ]
    refused = resolve([{"function_name": "list_events"}], two)
    assert refused["refused_results"][0]["plugin_names"] == ["PrimaryTelemetry", "BackupTelemetry"]
    assert refused["finding"] == "function_ambiguous"
    assert resolve([{"function_name": "list_events", "plugin_name": LABEL}], two)["finding"] == "function_ambiguous"
    both = resolve([
        {"function_name": "list_events", "plugin_name": "PrimaryTelemetry"},
        {"function_name": "list_events", "plugin_name": "BackupTelemetry"},
    ], two)
    assert both["row_count"] == 6
    assert [row["source_result"] for row in both["rows"]] == (
        ["PrimaryTelemetry.list_events"] * 2 + ["BackupTelemetry.list_events"] * 4
    )


def test_calls_of_one_plugin_with_and_without_a_called_name_stay_one_result():
    """The chat's analysis and the agent may call one function; the selection resolves to both again."""
    calls = [_citation("filter_rows", [{"id": 1}], called=None), _citation("filter_rows", [{"id": 2}])]
    resolved = resolve([{"function_name": "filter_rows"}], calls)
    assert resolved["row_count"] == 2 and resolved["results"][0]["plugin_name"] == LABEL
    assert resolve(resolved["results"], calls)["rows"] == resolved["rows"]


# --- Several results ---------------------------------------------------------------------------


def test_three_named_results_make_one_file_with_the_sum_of_their_rows():
    resolved = resolve(THREE_RESULTS)
    assert [item["row_count"] for item in resolved["results"]] == [60, 5, 6]
    assert resolved["row_count"] == len(resolved["rows"]) == 71
    assert resolved["source_column"] == "source_result"
    assert [row["source_result"] for row in resolved["rows"]] == (
        ["list_parameter_history"] * 60 + ["list_alarms"] * 5 + ["list_events"] * 6
    )
    assert resolved["columns"] == [
        "source_result", "parameter", *HISTORY_COLUMNS,
        "name", "severity", "trigger_time", "update_time", "is_acknowledged", "violation_count", "count",
        "message", "event_type", "source", "sequence_number",
    ]
    # Every row has every column; a cell is empty where its result has no such column.
    assert all(list(row) == resolved["columns"] for row in resolved["rows"])
    alarm = resolved["rows"][60]
    assert alarm["name"] == "/Demo/Unit-1/margin" and alarm["parameter"] is None and alarm["eng_value"] is None
    sources = {item["column"]: item["supplied_by"] for item in resolved["column_sources"]}
    assert sources["parameter"] == ["list_parameter_history"]
    assert sources["severity"] == ["list_alarms", "list_events"]
    assert sources["generation_time"] == ["list_parameter_history", "list_events"]
    # Each sample says which parameter it is of.
    assert [row["parameter"] for row in resolved["rows"][:60:12]] == list(HISTORY)


def test_the_exceptions_are_the_rows_that_meet_each_results_condition():
    """The file the request asked for: 10 warning samples, 5 alarms and 2 events."""
    resolved = resolve(EXCEPTIONS)
    assert resolved["row_count"] == 17
    assert [(item["rows_held"], item["row_count"], item["rows_left_out"]) for item in resolved["results"]] == [
        (60, 10, 50), (5, 5, 0), (6, 2, 4),
    ]
    assert resolved["results"][0]["rows_where"] == {"column": "monitoring_result", "values": ["WARNING"]}
    assert all("WARNING" in (row["monitoring_result"], row["severity"]) for row in resolved["rows"])

    export = exports.build_generated_file_export(REQUEST, REPLY, function_results=[*TURN, selection(resolved)])
    rows = _csv(export["file_content"])
    assert len(rows) == export["row_count"] == 17
    assert {"source_result", "parameter"} <= set(rows[0])
    assert [row["parameter"] for row in rows[:10]] == (
        ["/Demo/Unit-1/voltage"] * 5 + ["/Demo/Unit-1/charge"] * 2 + ["/Demo/Unit-1/margin"] * 3
    )
    assert rows[10]["source_result"] == "list_alarms" and rows[10]["parameter"] == "" and rows[10]["eng_value"] == ""


def test_calls_that_differ_by_an_unnamed_argument_are_reported():
    """Without the parameter, six samples of two parameters read alike and are dropped as repeats."""
    resolved = resolve([{"function_name": "list_parameter_history"}])
    assert resolved["row_count"] == 54
    assert resolved["results"][0]["rows_dropped_as_repeats"] == 6
    assert resolved["results"][0]["calls_differ_by"] == ["parameter"]
    with_parameter = resolve([HISTORY_NAMED])
    assert with_parameter["row_count"] == 60 and with_parameter["results"][0]["rows_dropped_as_repeats"] == 0


def test_pages_of_one_read_are_still_merged_once():
    pages = [
        _citation("list_events", EVENTS[:4], {"start_row": 0}), _citation("list_events", EVENTS[2:], {"start_row": 2}),
    ]
    resolved = resolve([{"function_name": "list_events"}], pages)
    assert resolved["rows"] == [{k: v for k, v in row.items() if v is not None} for row in EVENTS]
    assert resolved["results"][0]["rows_dropped_as_repeats"] == 2


def test_an_added_column_never_overwrites_a_results_own():
    calls = [
        _citation("read", [{"parameter": "own", "source_result": "own"}], {"parameter": "asked"}),
        _citation("list_events", EVENTS),
    ]
    resolved = resolve([{"function_name": "read", "argument_columns": ["parameter"]}, {"function_name": "list_events"}], calls)
    first = resolved["rows"][0]
    assert resolved["source_column"] == "source_result_2" and first["source_result_2"] == "read"
    assert first["parameter"] == "own" and first["source_result"] == "own" and first["call_parameter"] == "asked"
    assert resolved["results"][0]["argument_columns_renamed"] == {"parameter": "call_parameter"}


def test_one_partial_result_makes_the_file_partial():
    calls = [_citation("list_alarms", ALARMS), _citation("list_events", EVENTS, truncated=True)]
    resolved = resolve([{"function_name": "list_alarms"}, {"function_name": "list_events"}], calls)
    assert resolved["rows_truncated"] is True
    assert [item["rows_truncated"] for item in resolved["results"]] == [False, True]


@pytest.mark.parametrize("error", [
    # The shapes plugins return without marking the call as failed (typed from 1.0.249).
    {"error": "Query failed.", "error_type": "query_failed"},
    {"error": "No rows found.", "error_type": "not_found", "reads_only": True},
    {"success": False, "error_type": "validation", "operation": "read"},
])
def test_an_error_a_call_returned_is_no_row(error):
    failed = {**_citation("read", [], {"page": 2}), "function_result": error}
    refused = resolve([{"function_name": "read"}], [failed])
    assert refused["finding"] == "result_has_no_rows" and refused["nameable_results"] == []
    beside_rows = resolve([{"function_name": "read"}], [_citation("read", [{"id": 1}], {"page": 1}), failed])
    assert beside_rows["rows"] == [{"id": 1}]


# --- Conditions --------------------------------------------------------------------------------


def test_a_condition_compares_cells_by_their_type():
    calls = [_citation("read", [
        {"n": 27.0, "flag": False, "text": "a"}, {"n": 27.5, "flag": True, "text": "A"}, {"n": 3, "flag": True},
    ])]

    def kept(column, *values):
        return resolve([{"function_name": "read", "rows_where": {"column": column, "values": list(values)}}], calls)

    assert kept("n", "27")["row_count"] == 1 and kept("n", "27", "3.0")["row_count"] == 2
    assert kept("flag", "false")["row_count"] == 1
    # Text is compared exactly, and the empty text is an empty cell.
    assert kept("text", "a")["rows"][0]["n"] == 27.0 and kept("text", "a")["row_count"] == 1
    assert kept("text", "")["rows"] == [{"n": 3, "flag": True}]
    partly = kept("text", "a", "b")
    assert partly["row_count"] == 1 and partly["results"][0]["values_without_rows"] == ["b"]
    # An argument kept as a column can be the condition's column.
    one = resolve([{**HISTORY_NAMED, "rows_where": {"column": "parameter", "values": ["/Demo/Unit-1/link"]}}])
    assert one["row_count"] == 12


@pytest.mark.parametrize("condition, code, detail", [
    ({"column": "severity_level", "values": ["WARNING"]}, "condition_column_unknown", {"column": "severity_level"}),
    ({"column": "severity", "values": ["Warning"]}, "condition_keeps_no_rows",
     {"column_values": ["INFO", "WARNING"], "column_value_count": 2, "values": ["Warning"]}),
    ({"column": "severity", "values": []}, "condition_incomplete", {}),
    ({"column": "", "values": ["WARNING"]}, "condition_incomplete", {}),
    ({"column": "severity", "values": [str(index) for index in range(51)]}, "condition_has_too_many_values", {"max_values": 50}),
])
def test_a_condition_the_result_cannot_meet_is_returned(condition, code, detail):
    refused = resolve([{"function_name": "list_alarms"}, {"function_name": "list_events", "rows_where": condition}])
    assert refused["finding"] == code and "rows" not in refused
    entry = refused["refused_results"][0]
    assert entry["index"] == 1 and entry["function_name"] == "list_events"
    assert {key: entry[key] for key in detail} == detail


# --- Findings ----------------------------------------------------------------------------------


def test_one_refused_name_selects_nothing_and_says_what_can_be_named():
    refused = resolve([
        {"function_name": "list_alarms"}, {"function_name": "list_samples"}, {"function_name": " "},
        {"function_name": "list_events", "argument_columns": ["parameter"]}, {"function_name": "list_alarms"},
    ])
    assert "rows" not in refused and refused["finding"] == "function_not_called"
    assert [(item["index"], item["error_code"]) for item in refused["refused_results"]] == [
        (1, "function_not_called"), (2, "function_name_missing"), (3, "argument_not_in_call"), (4, "result_named_twice"),
    ]
    assert refused["refused_results"][2]["arguments"] == ["start", "stop"]
    nameable = {item["function_name"]: item for item in refused["nameable_results"]}
    assert list(nameable) == ["filter_rows", "list_parameter_history", "list_alarms", "list_events"]
    assert nameable["list_parameter_history"] == {
        "turn": 0, "function_name": "list_parameter_history", "plugin_name": CALLED, "call_count": 5, "row_count": 54,
        "columns": HISTORY_COLUMNS, "calls_differ_by": ["parameter"],
    }
    # What is listed resolves as it is listed.
    for item in refused["nameable_results"]:
        assert resolve([item])["row_count"] == item["row_count"]


def test_a_selection_names_at_least_one_result_and_at_most_ten():
    assert resolve([])["finding"] == "results_missing" and resolve(None)["finding"] == "results_missing"
    many = resolve([{"function_name": "list_alarms"}] * 11)
    assert many["finding"] == "too_many_results" and many["max_results"] == 10


def test_an_argument_that_may_hold_a_secret_is_never_a_column():
    calls = [_citation("read", [{"id": 1}], {"api_key": "hidden", "site": "A"})]
    refused = resolve([{"function_name": "read", "argument_columns": ["api_key"]}], calls)
    assert refused["finding"] == "argument_not_in_call" and "hidden" not in json.dumps(refused)
    assert refused["refused_results"][0]["arguments"] == ["site"]


# --- The file step, after the reply ------------------------------------------------------------


def test_the_file_step_reads_the_same_selection_for_every_format():
    resolved = resolve(EXCEPTIONS)
    citations = [*TURN, selection(resolved)]
    assert exports.find_named_action_result(citations)["rows"] == resolved["rows"]
    as_json = json.loads(exports.build_structured_artifact_rows_payload("json", citations)["file_content"])
    assert len(as_json) == 17 and as_json[10]["source_result"] == "list_alarms" and as_json[10]["parameter"] is None
    as_xml = exports.build_structured_artifact_rows_payload("xml", citations)["file_content"]
    assert as_xml.count("<source_result>") == 17
    for output_format in ("docx", "pdf"):
        export = exports.build_generated_file_export(
            f"Put the exceptions in a {output_format}.", REPLY, function_results=citations, pending_output_format=output_format,
        )
        assert export["row_count"] == 17 and export["output_format"] == output_format
    # A later refused selection replaces nothing; one that no longer resolves makes no file.
    refused = {**selection(resolved), "function_result": json.dumps({"finding": {"selected": False}})}
    assert exports.find_named_action_result([*citations, refused])["row_count"] == 17
    without_events = [call for call in citations if call["function_name"] != "list_events"]
    assert exports.build_generated_file_export(REQUEST, REPLY, function_results=without_events) is None


# --- The tool, as an agent calls it ------------------------------------------------------------


def test_the_tools_schema_states_every_field():
    kernel_module = importlib.import_module("semantic_kernel")
    kernel = kernel_module.Kernel()
    name, plugin = generated_file_plugin.create_generated_file_plugin()
    kernel.add_plugin(plugin, plugin_name=name)
    function = kernel_function_metadata_to_function_call_format(kernel.plugins[name]["use_action_result"].metadata)["function"]
    named = function["parameters"]["properties"]["results"]
    assert function["parameters"]["required"] == ["results"] and named["type"] == "array"
    fields = named["items"]["properties"]
    assert set(fields) == {"function_name", "plugin_name", "argument_columns", "rows_where", "turn"}
    assert named["items"]["required"] == ["function_name"]
    assert set(fields["rows_where"]["properties"]) == {"column", "values"}
    assert all(field.get("description") for field in [*fields.values(), *fields["rows_where"]["properties"].values()])


def test_an_agents_call_records_its_called_name_and_the_tool_resolves_it(input_runtime, monkeypatch):
    """The whole path: the kernel call, its record, its citation, the selection and the file."""
    env = input_runtime
    logger = importlib.import_module("semantic_kernel_plugins.plugin_invocation_logger")
    records = []
    monkeypatch.setattr(generated_file_plugin, "log_event", lambda message, **kwargs: records.append(kwargs["extra"]))
    agent_citations = _source_function("functions_orchestration_adapters.py", "_agent_citations", {
        "_text": lambda value: str(value or ""), "build_failure": lambda: {"message": "failed"},
    })

    class Telemetry:
        @logger.plugin_function_logger(LABEL)
        @kernel_function(name="list_events")
        def list_events(self) -> dict:
            self.inner()
            return {"success": True, "rows": EVENTS}

        @logger.plugin_function_logger(LABEL)
        @kernel_function(name="inner")
        def inner(self) -> dict:
            return {"rows": [{"id": 1}]}

    env.kernel.add_plugin(Telemetry(), plugin_name=CALLED)
    env.descriptor["owed_file_format"] = "csv"

    def capture(frame):
        return agent_citations(
            None, frame.identity.user_id, frame.identity.conversation_id, set(),
            root_id=frame.budget.root_id, scoped_invocations=frame.budget.invocations(),
        )

    monkeypatch.setattr(env.owner, "_services", replace(env.owner._services, capture_citations=capture))
    captured = []

    def call(name, arguments, call_id):
        return ChatMessageContent(role="assistant", items=[
            FunctionCallContent(id=call_id, name=name, arguments=json.dumps(arguments)),
        ])

    turn_results = generated_file_plugin.turn_action_results
    monkeypatch.setattr(generated_file_plugin, "turn_action_results", lambda: captured.append(turn_results()) or captured[-1])
    named = {"function_name": "list_events", "plugin_name": CALLED,
             "rows_where": {"column": "severity", "values": ["WARNING"]}}
    env.runtime.replies = [
        call(f"{CALLED}-list_events", {}, "read-1"),
        call("GeneratedFile-use_action_result", {"results": [{**named, "plugin_name": "Other"}]}, "name-1"),
        call("GeneratedFile-use_action_result", {"results": [named]}, "name-2"),
    ]
    asyncio.run(env.invoke())

    calls = {item["function_name"]: item for item in captured[0]}
    assert calls["list_events"]["plugin_name"] == LABEL and calls["list_events"]["called_plugin_name"] == CALLED
    # A function the plugin called itself was not called under a kernel name.
    assert "called_plugin_name" not in calls["inner"]
    assert '"error_code": "plugin_not_matched"' in env.runtime.requests[2]
    assert '"selected": true' in env.runtime.requests[3] and '"rows_left_out": 4' in env.runtime.requests[3]
    # Counts and codes only: no function, column, value or plugin name.
    assert [record["selected"] for record in records] == [False, True]
    assert records[0]["finding_codes"] == ["plugin_not_matched"] and records[1]["condition_count"] == 1
    assert not any(text in str(records) for text in ("list_events", "severity", "WARNING", CALLED))


def test_the_chat_routes_citation_carries_the_called_name():
    """Both citation builders give the record's name, so the file step resolves what the tool did."""
    build = _source_function("route_backend_chats.py", "_build_plugin_invocation_agent_citation", {
        "sanitize_plugin_invocation_value": lambda value: value, "make_json_serializable": lambda value: value,
        "build_agent_citation_tool_label": lambda *args: "label", "_m365_items_field": lambda invocation: {},
    })
    invocation = SimpleNamespace(plugin_name=LABEL, function_name="list_events", result={}, success=True)
    assert "called_plugin_name" not in build(invocation)
    invocation.called_plugin_name = CALLED
    assert build(invocation)["called_plugin_name"] == CALLED and build(invocation)["plugin_name"] == LABEL


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
