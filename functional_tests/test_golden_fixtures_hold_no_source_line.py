#!/usr/bin/env python3
# test_golden_fixtures_hold_no_source_line.py
"""
Functional test for golden fixtures that do not depend on source line numbers.
Version: 1.0.252
Implemented in: 1.0.252

This test ensures that no JSON fixture pins a line number of an application source file, so that
adding a line above a function cannot fail a golden. It also ensures that the log field
``error_site`` keeps its line numbers in telemetry, that its reader reads what its writer wrote,
and that the form a golden stores drops the line and nothing else.
"""

import importlib
import json
import os
import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
APPLICATION = Path(__file__).resolve().parents[1] / "application" / "single_app"
if str(APPLICATION) not in sys.path:
    sys.path.insert(0, str(APPLICATION))

from test_support.golden_records import (  # noqa: E402
    REPO_ROOT,
    SOURCE_POSITION_FIELDS,
    application_file_names,
    error_site_frames,
    golden_log_record,
    json_fixtures,
    source_lines_held,
)

HANDOFF_GOLDEN = Path(__file__).resolve().parent / "test_support" / "orchestration_workflow_handoff_off_golden.json"
SITE = (
    "functions_orchestration_schema.py:validate_plan:2487 < "
    "functions_orchestration_schema.py:<lambda>:12 < functions_orchestration_planner.py:plan_request:3245"
)
STORED_SITE = (
    "functions_orchestration_schema.py:validate_plan < "
    "functions_orchestration_schema.py:<lambda> < functions_orchestration_planner.py:plan_request"
)


def _first_log_with_a_site(golden):
    for variant in golden["variants"].values():
        for plan in variant["plans"].values():
            for record in plan["logs"]:
                if "error_site" in record["extra"]:
                    return record
    raise AssertionError("The hand-off golden records no error_site.")


def test_no_json_fixture_pins_a_source_line():
    file_names = application_file_names()
    assert {"functions_orchestration_schema.py", "functions_orchestration_planner.py"} <= file_names
    fixtures = json_fixtures()
    assert HANDOFF_GOLDEN in fixtures
    held = [
        f"{path.relative_to(REPO_ROOT).as_posix()} {where}: {text[:300]}"
        for path in fixtures
        for where, text in source_lines_held(json.loads(path.read_text(encoding="utf-8-sig")), file_names)
    ]
    assert not held, (
        "These fixtures pin a source line number, which moves when the file is edited. Record log "
        "entries through test_support.golden_records.golden_log_record:\n" + "\n".join(held)
    )


def test_a_raw_error_site_in_the_golden_is_found():
    golden = json.loads(HANDOFF_GOLDEN.read_text(encoding="utf-8"))
    _first_log_with_a_site(golden)["extra"]["error_site"] = SITE
    held = source_lines_held(golden, application_file_names())
    assert [text for _where, text in held] == [SITE]
    assert held[0][0].startswith("$.variants.") and held[0][0].endswith(".extra.error_site")


@pytest.mark.parametrize("value", [
    "config.py:12",
    "functions_orchestration_schema.py:validate_plan:2487",
    "/app/functions_orchestration_schema.py:2487 in validate_plan",
    'Traceback:\n  File "/app/route_backend_chats.py", line 24413, in stream',
])
def test_a_source_line_in_any_other_field_is_found(value):
    file_names = application_file_names()
    assert source_lines_held({"records": [{"fault_location": value}]}, file_names) == [
        ("$.records[0].fault_location", value),
    ]
    assert source_lines_held({value: 1}, file_names) == [("$", value)]


@pytest.mark.parametrize("value", [
    STORED_SITE, "config.py", "See config.py: 3 settings", "not_an_application_file.py:12", "10:30:00", "a.docx:2",
])
def test_other_text_is_not_a_source_line(value):
    assert source_lines_held({"text": value}, application_file_names()) == []


@pytest.mark.parametrize("value", ["config.py:12", SITE, "free text", "", None, 3])
def test_a_listed_field_must_hold_its_stored_form(value):
    assert source_lines_held({"error_site": value}, frozenset()) == [("$.error_site", str(value))]


def test_a_golden_record_drops_the_line_and_nothing_else():
    extra = {"error_site": SITE, "reason": "plan_invalid", "attempt": 1, "detail": "kept :12", "missing": None}
    before = deepcopy(extra)
    record = golden_log_record("Planning failed.", 30, extra)
    assert record == {
        "message": "Planning failed.", "level": 30, "extra": {**before, "error_site": STORED_SITE},
    }
    assert extra == before
    assert golden_log_record("Planned.", 20, None) == {"message": "Planned.", "level": 20, "extra": {}}


def test_a_moved_line_compares_equal_and_every_other_difference_does_not():
    recorded = golden_log_record("m", 30, {"error_site": SITE})
    assert golden_log_record("m", 30, {"error_site": SITE.replace(":2487", ":2498")}) == recorded
    for changed in (
        SITE.replace("validate_plan", "normalize_plan"),
        SITE.replace("functions_orchestration_planner.py", "functions_orchestration_composition.py"),
        SITE.split(" < ", 1)[1],
        " < ".join(reversed(SITE.split(" < "))),
    ):
        assert golden_log_record("m", 30, {"error_site": changed}) != recorded


@pytest.mark.parametrize("value", ["config.py:12", STORED_SITE, "", "a.py:f:1 <b.py:g:2", None])
def test_a_value_that_is_not_an_error_site_is_refused(value):
    with pytest.raises(ValueError):
        golden_log_record("m", 30, {"error_site": value})


def test_telemetry_keeps_the_line_and_the_reader_reads_the_writer(monkeypatch):
    telemetry = importlib.import_module("functions_appinsights")
    monkeypatch.setattr(telemetry, "_APPLICATION_ROOT", os.path.dirname(os.path.abspath(__file__)))

    def fail():
        raise KeyError("PRIVATE_COLUMN_NAME")

    try:
        fail()
    except KeyError as exc:
        error = exc
    name = os.path.basename(__file__)
    here = error.__traceback__
    expected = (
        (name, "fail", here.tb_next.tb_lineno),
        (name, "test_telemetry_keeps_the_line_and_the_reader_reads_the_writer", here.tb_lineno),
    )
    logged = telemetry.exception_log_fields(error)["error_site"]
    assert logged == " < ".join(f"{file}:{function}:{line}" for file, function, line in expected)
    assert telemetry.error_site_frames(logged) == error_site_frames(logged) == expected


def test_the_listed_fields_are_the_ones_a_golden_projects():
    assert set(SOURCE_POSITION_FIELDS) == {"error_site"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
