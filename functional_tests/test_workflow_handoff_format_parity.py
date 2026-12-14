#!/usr/bin/env python3
# test_workflow_handoff_format_parity.py
"""
Functional test for format parity between chat files and hand-off files.
Version: 1.0.212
Implemented in: 1.0.212

This test ensures that a workflow hand-off can make every file a chat turn can make, through the
same export registry. It fails when chat gains a file format or profile the hand-off path cannot
make: for every format and profile in the registry catalogue, the hand-off draft service accepts
an output of that pair and the built workflow compiles, unless the profile reads workspace
documents (a document merge or transform), which a hand-off file is never made from. It also
ensures that every chat composition profile that is a file profile can be written for its file by
a workflow task, and that a new registry format, whether it reads records or a structured value
with a schema of its own, is made by a hand-off with no change to hand-off code.
"""

import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

from test_workflow_handoff_builder import DOC_HANDLES, DOCS, _dry_run  # noqa: E402
from test_workflow_draft_service import DraftHarness  # noqa: E402
import functions_generated_export_registry as registry  # noqa: E402
import functions_workflow_deliverables as deliverables  # noqa: E402
from functions_generated_export_registry import (  # noqa: E402
    ASSEMBLED_DOCUMENT_PROFILE,
    DOCUMENT_TRANSFORM_PROFILE,
    GeneratedFileExportFormat,
    GeneratedFileExportProfile,
    PREPARED_SLIDE_DECK_VERSION,
    get_generated_file_export_catalog,
)
from functions_workflow_definitions import normalize_workflow_output_contract  # noqa: E402


OPTION_VALUES = {"columns": ["project", "status"], "sheet_name": "Tracker"}


def _catalogue_pairs():
    return [
        (entry["format_id"], profile["profile"], tuple(profile["required_options"]))
        for entry in get_generated_file_export_catalog() for profile in entry["profiles"]
    ]


def _output(harness, output_format, profile, required_options):
    output = {
        "deliverable": "file", "description": "The requested file", "output_format": output_format,
        "profile": profile, **{name: OPTION_VALUES[name] for name in required_options},
    }
    if harness.drafts.handoff_output_source(output) != "records":
        output["instructions"] = "Write the file's content from the reviews."
    return output


@pytest.fixture
def harness():
    return DraftHarness()


def test_the_only_profiles_a_hand_off_does_not_make_read_workspace_documents():
    assert set(deliverables.WORKFLOW_FILE_DOCUMENT_PROFILES) == {ASSEMBLED_DOCUMENT_PROFILE, DOCUMENT_TRANSFORM_PROFILE}
    readable = {kind for kinds in deliverables.WORKFLOW_FILE_INPUT_KINDS.values() for kind in kinds}
    for output_format, profile, _options in _catalogue_pairs():
        entry = next(item for item in registry.GENERATED_FILE_EXPORT_REGISTRY if item.format_id == output_format)
        kinds = next(item.source_kinds for item in entry.profiles if item.profile == profile)
        # Every registry profile reads a kind a workflow node output can hold.
        assert set(kinds) & readable, (output_format, profile, kinds)


@pytest.mark.parametrize(("output_format", "profile", "required_options"), _catalogue_pairs())
def test_a_hand_off_makes_every_file_chat_can_make(harness, output_format, profile, required_options):
    output = _output(harness, output_format, profile, required_options)
    result = _dry_run(harness, {**DOCS, "outputs": [output]}, DOC_HANDLES)
    if profile in deliverables.WORKFLOW_FILE_DOCUMENT_PROFILES:
        assert result["ok"] is False
        assert [error["code"] for error in result["errors"]] == ["handoff_output_profile_unsupported"]
        return
    assert result["ok"] is True, (output_format, profile, result["errors"])
    files = [task for task in result["workflow"]["tasks"] if task.get("file_output")]
    assert [(task["file_output"]["output_format"], task["file_output"]["profile"]) for task in files] == [
        (output_format, profile),
    ]
    content = [
        task for task in result["workflow"]["tasks"]
        if (task.get("output_contract") or {}).get("prepared_for") is not None
    ]
    if harness.drafts.handoff_output_source(output) == "json":
        # A structured value is written for its file and held to the profile's own checks.
        assert [task["output_contract"]["prepared_for"] for task in content] == [
            {"output_format": output_format, "profile": profile},
        ]
    else:
        assert content == []


def test_every_chat_composition_file_profile_can_be_written_for_its_file():
    # Chat's composition profiles (functions_orchestration_services.composition_profiles) that
    # are registry file profiles: a workflow task can write each for its file, unless it reads
    # workspace documents.
    from functions_orchestration_services import composition_profiles

    file_profiles = {
        (entry["format_id"], profile["profile"])
        for entry in get_generated_file_export_catalog() for profile in entry["profiles"]
        if "structured_value" in profile["source_kinds"]
    }
    written = [pair for pair in file_profiles if pair[1] in composition_profiles()]
    assert ("pptx", PREPARED_SLIDE_DECK_VERSION) in written
    for output_format, profile in written:
        contract = {"kind": "json", "prepared_for": {"output_format": output_format, "profile": profile}}
        if profile in deliverables.WORKFLOW_FILE_DOCUMENT_PROFILES:
            with pytest.raises(ValueError):
                normalize_workflow_output_contract(contract)
        else:
            assert normalize_workflow_output_contract(contract)["prepared_for"] == contract["prepared_for"]


def test_a_new_registry_format_needs_no_hand_off_change(monkeypatch):
    added = (
        GeneratedFileExportFormat(
            "deckx", ("deckx",), "deckx", "application/x-test-deck",
            (GeneratedFileExportProfile(PREPARED_SLIDE_DECK_VERSION, ("structured_value",)),),
            "office", streaming=False, rich_media=True,
        ),
        GeneratedFileExportFormat(
            "tsvx", ("tsvx",), "tsv", "text/tab-separated-values",
            (GeneratedFileExportProfile("exact_tabular_records_v1", ("records",)),), "csv",
        ),
    )
    extended = registry.GENERATED_FILE_EXPORT_REGISTRY + added
    for module in (registry, deliverables):
        monkeypatch.setattr(module, "GENERATED_FILE_EXPORT_REGISTRY", extended)
    # The draft service builds its blueprint schema from the registry when it loads, as the
    # application does on start, so it is loaded with the new formats in place.
    harness = DraftHarness()
    outputs = [
        {"deliverable": "deck", "description": "Briefing deck", "output_format": "deckx",
         "profile": PREPARED_SLIDE_DECK_VERSION, "instructions": "Make a briefing deck from the report."},
        {"deliverable": "rows", "description": "Review rows", "output_format": "tsvx",
         "profile": "exact_tabular_records_v1"},
    ]
    result = _dry_run(harness, {**DOCS, "outputs": outputs}, DOC_HANDLES)
    assert result["ok"] is True, result["errors"]
    files = [task["file_output"]["output_format"] for task in result["workflow"]["tasks"] if task.get("file_output")]
    assert files == ["deckx", "tsvx"]
    content = [
        task["output_contract"]["prepared_for"] for task in result["workflow"]["tasks"]
        if (task.get("output_contract") or {}).get("prepared_for") is not None
    ]
    assert content == [{"output_format": "deckx", "profile": PREPARED_SLIDE_DECK_VERSION}]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
