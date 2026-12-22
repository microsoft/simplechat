#!/usr/bin/env python3
# test_artifact_summary_indexing.py
"""
Functional test for the search summary of a shared map in Documents.
Version: 1.0.367
Implemented in: 1.0.367

This test ensures that a map is searchable through one chunk of text that names its phases and places
within a fixed size, that a burst of edits costs one rebuild, that the record follows the map's title
without overwriting what a person typed, and that a map deleted meanwhile leaves no chunk behind.
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_map_artifacts import make_map, record_of, world  # noqa: E402
from test_support.shared_map_harness import DOCUMENTS, STATE, points  # noqa: E402

PAST = "2020-01-01T00:00:00Z"


def make_due(record):
    DOCUMENTS["group" if record.get("group_id") else "user"].records[record["id"]]["artifact_refresh_after"] = PAST


def test_a_burst_of_edits_is_indexed_once_and_only_when_quiet():
    with world() as (modules, session):
        action, map_id, record = make_map(modules, session, features=2)
        jobs = modules.functions_map_artifact_jobs
        for index in range(4):
            assert action.add_to_map(features_json=json.dumps(points(1, prefix=f"Extra{index}")))["success"]
        assert jobs.refresh_due_map_records() == {"due": 0, "refreshed": 0, "failed": 0}, "still being edited"
        make_due(record)
        assert jobs.refresh_due_map_records() == {"due": 1, "refreshed": 1, "failed": 0}
        assert STATE["chunk_saves"] == 1
        saved = record_of(modules, map_id)
        assert saved["artifact_indexed_version"] == saved["artifact_version"]
        make_due(record)
        assert jobs.refresh_due_map_records()["due"] == 0, "nothing changed since"


def test_the_summary_names_the_phases_and_places():
    with world() as (modules, session):
        action, map_id, record = make_map(modules, session, features=3)
        action.start_phase(name="Follow-up", description="What the second pass found")
        action.add_to_map(features_json=json.dumps(points(1, prefix="Hotel")))
        make_due(record)
        modules.functions_map_artifact_jobs.refresh_due_map_records()
        chunk = STATE["chunks"][record["id"]]
        for text in ("Map: Case 42", "4 places, routes and areas", "- Follow-up: What the second pass found",
                     "vehicle (1)", "Hotel 0", "[Follow-up]", "Extent: latitude"):
            assert text in chunk["text"], (text, chunk["text"])
        assert (chunk["page"], chunk["user_id"], chunk["group_id"]) == (1, "user-1", None)
        assert record_of(modules, map_id)["keywords"] == ["Initial", "Follow-up"]


def test_a_long_map_is_cut_to_size_and_says_how_many_more():
    with world() as (modules, _session):
        jobs = modules.functions_map_artifact_jobs
        features = [{"label": f"Place {index}", "description": "x" * 200, "geometry": {"coordinates": [1.0, 2.0]}}
                    for index in range(jobs.SUMMARY_FEATURE_LIMIT)]
        text = jobs.build_map_summary({"title": "Big", "phases": []}, features, 5000)
        assert len(text) <= jobs.SUMMARY_TEXT_LIMIT
        listed = text.count("- Place ")
        assert 0 < listed < 300 and text.endswith(f"{5000 - listed} more on the map.")
        layered = jobs.build_map_summary(
            {"title": "Imagery", "layers": [{"title": "Flood", "acquired_at": "2026-05-01"}]}, [], 0)
        assert "- Flood (2026-05-01)" in layered


def test_the_record_follows_the_map_but_keeps_what_a_person_typed():
    with world() as (modules, session):
        action, map_id, record = make_map(modules, session)
        jobs, artifacts = modules.functions_map_artifact_jobs, modules.functions_map_artifacts
        make_due(record)
        jobs.refresh_due_map_records()
        DOCUMENTS["user"].records[record["id"]]["keywords"] = ["mine"]
        access = artifacts.resolve_map_access("user-1", map_id, document_id=record["id"])
        client = artifacts.MapServerClient(artifacts.require_shared_map_server_config())
        client.update_map(access.actor, map_id, {"title": "New title", "description": "Now described"})
        action.start_phase(name="Second")
        make_due(record)
        jobs.refresh_due_map_records()
        saved = record_of(modules, map_id)
        assert (saved["title"], saved["abstract"], saved["keywords"]) == ("New title", "Now described", ["mine"])


def test_a_failed_rebuild_is_tried_again_later():
    with world() as (modules, session):
        _action, map_id, record = make_map(modules, session)
        jobs = modules.functions_map_artifact_jobs
        real = jobs.save_chunks

        def broken(*args, **kwargs):
            raise RuntimeError("Search is down")

        jobs.save_chunks = broken
        make_due(record)
        assert jobs.refresh_due_map_records() == {"due": 1, "refreshed": 0, "failed": 1}
        saved = record_of(modules, map_id)
        assert saved["artifact_indexed_version"] == 0 and saved["artifact_refresh_after"] > PAST
        jobs.save_chunks = real
        make_due(record)
        assert jobs.refresh_due_map_records()["refreshed"] == 1


def test_a_map_deleted_during_the_rebuild_leaves_no_chunk():
    with world() as (modules, session):
        _action, _map_id, record = make_map(modules, session)
        jobs = modules.functions_map_artifact_jobs
        real = jobs.save_chunks

        def deleted_meanwhile(*args, **kwargs):
            real(*args, **kwargs)
            DOCUMENTS["user"].records.pop(record["id"])

        jobs.save_chunks = deleted_meanwhile
        make_due(record)
        jobs.refresh_due_map_records()
        assert record["id"] not in STATE["chunks"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
