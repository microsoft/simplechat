#!/usr/bin/env python3
# test_artifact_search_setting.py
"""
Functional test for choosing which kinds of saved item workspace search can find.
Version: 1.0.475
Implemented in: 1.0.475

This test ensures that every kind is found by default, that a kind an administrator clears loses its search
chunks and gets them back when it is chosen again, that an item saved or changed meanwhile never becomes
searchable, and that both admin pages offer the same choice.
"""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_map_artifacts import make_map, record_of, world as map_world  # noqa: E402
from test_saved_block_artifacts import due, edit_saved, modules, personal, save, world  # noqa: E402, F401
from test_support.saved_blocks_harness import CHART  # noqa: E402
from test_support.shared_map_harness import DOCUMENTS, STATE  # noqa: E402

ALL = ["map", "chart", "diagram", "image"]
PAST = "2020-01-01T00:00:00Z"


def run(modules, world):  # noqa: F811
    due(world)
    return modules.saved_block_jobs.refresh_due_block_records()


# --- The setting ----------------------------------------------------------------------------------


@pytest.mark.parametrize("settings", [None, {}, {"artifact_search_types": None}, {"artifact_search_types": ["film"]}])
def test_a_missing_or_damaged_setting_includes_every_kind(modules, settings):  # noqa: F811
    assert modules.artifact_search.get_artifact_search_types(settings) == ALL


def test_an_empty_choice_is_kept_and_the_order_is_fixed(modules):  # noqa: F811
    setting = modules.artifact_search
    assert setting.get_artifact_search_types({"artifact_search_types": []}) == []
    assert setting.validate_artifact_search_types(["image", "map"]) == ["map", "image"]
    for value in ("map", ["film"], None, [["map"]]):
        with pytest.raises(ValueError):
            setting.validate_artifact_search_types(value)


def test_the_admin_page_offers_every_kind():
    fields = (ROOT / "application" / "single_app" / "admin_settings_fields.py").read_text(encoding="utf-8")
    entry = fields[fields.index('"key": "artifact_search_types"'):].split('"options": [')[1].split("]")[0]
    assert re.findall(r'"value": "(\w+)"', entry) == ALL


def test_saving_the_classic_admin_page_leaves_the_setting_alone():
    """The classic page doesn't offer it, so its save must not write it: an absent box would read as cleared."""
    route = (ROOT / "application" / "single_app" / "route_frontend_admin_settings.py").read_text(encoding="utf-8")
    assert "artifact_search" not in route


# --- Charts, diagrams and images ------------------------------------------------------------------


def test_a_cleared_kind_leaves_search_and_comes_back(modules, personal):  # noqa: F811
    document_id = save(modules)["document_id"]
    run(modules, personal)
    assert document_id in personal.chunks

    personal.settings["artifact_search_types"] = ["map", "diagram", "image"]
    result = run(modules, personal)
    assert result == {"due": 1, "refreshed": 1, "failed": 0}
    assert document_id not in personal.chunks
    result = run(modules, personal)
    assert result["due"] == 0, "removed once"
    assert personal.documents.one(document_id)["title"], "the item itself stays"

    personal.settings["artifact_search_types"] = ALL
    result = run(modules, personal)
    assert result["refreshed"] == 1
    assert "Revenue by region" in personal.chunks[document_id]["text"]
    result = run(modules, personal)
    assert result["due"] == 0


def test_an_item_saved_or_changed_while_its_kind_is_cleared_is_never_searchable(modules, personal):  # noqa: F811
    personal.settings["artifact_search_types"] = []
    document_id = save(modules)["document_id"]
    run(modules, personal)
    edit_saved(modules, personal, CHART.replace('"Region"', '"Sales zone"'))
    result = run(modules, personal)
    assert result["refreshed"] == 1
    assert document_id not in personal.chunks
    personal.settings["artifact_search_types"] = ["chart"]
    run(modules, personal)
    assert "Sales zone" in personal.chunks[document_id]["text"], "the current version is what comes back"


# --- Maps -----------------------------------------------------------------------------------------


def make_due(record):
    DOCUMENTS["user"].records[record["id"]]["artifact_refresh_after"] = PAST


def test_a_cleared_map_leaves_search_but_keeps_following_the_maps_title():
    with map_world() as (map_modules, session):
        action, map_id, record = make_map(map_modules, session)
        jobs, artifacts = map_modules.functions_map_artifact_jobs, map_modules.functions_map_artifacts
        make_due(record)
        jobs.refresh_due_map_records()
        assert record["id"] in STATE["chunks"]

        STATE["settings"]["artifact_search_types"] = ["chart"]
        make_due(record)
        result = jobs.refresh_due_map_records()
        assert result == {"due": 1, "refreshed": 1, "failed": 0}
        assert record["id"] not in STATE["chunks"]

        access = artifacts.resolve_map_access("user-1", map_id, document_id=record["id"])
        client = artifacts.MapServerClient(artifacts.require_shared_map_server_config())
        client.update_map(access.actor, map_id, {"title": "New title"})
        action.start_phase(name="Second")
        make_due(record)
        jobs.refresh_due_map_records()
        assert record_of(map_modules, map_id)["title"] == "New title" and record["id"] not in STATE["chunks"]

        STATE["settings"]["artifact_search_types"] = ALL
        make_due(record)
        jobs.refresh_due_map_records()
        assert "Map: New title" in STATE["chunks"][record["id"]]["text"]
        result = jobs.refresh_due_map_records()
        assert result["due"] == 0


def test_maps_can_leave_search_while_the_map_server_is_off():
    with map_world() as (map_modules, session):
        _action, _map_id, record = make_map(map_modules, session)
        jobs = map_modules.functions_map_artifact_jobs
        make_due(record)
        jobs.refresh_due_map_records()
        STATE["settings"]["artifact_search_types"] = []
        jobs.get_shared_map_server_config = lambda: None
        assert jobs.remove_excluded_map_summaries() == 1
        assert record["id"] not in STATE["chunks"]
        assert jobs.remove_excluded_map_summaries() == 0
        STATE["settings"]["artifact_search_types"] = ALL
        assert jobs.remove_excluded_map_summaries() == 0


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
