#!/usr/bin/env python3
# test_artifact_content_store.py
"""
Functional test for the versions of a saved chart or diagram, and how many are kept.
Version: 1.0.408
Implemented in: 1.0.408

This test ensures that a change is stored whole or not at all, that a change made on an older version is
refused with what is stored now, that trimming keeps the original and the current version at every
limit, and that the administrator's limit accepts 20 to 50 and nothing else.
"""

import json
import re
import sys
from pathlib import Path

import pytest

from test_support.saved_blocks_harness import World, saved_block_modules


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def world():
    return World()


@pytest.fixture
def modules(world):
    with saved_block_modules(world) as loaded:
        yield loaded


def revision(number, source=None):
    return {"id": f"r{number}", "source": source or f"source {number}", "origin": "manual"}


def stored(modules, count=1):
    head, created = modules.artifact_content.create_content(
        "item", artifact_type="chart", block_kind="simplechart", revisions=[revision(number) for number in range(count)],
        current_revision_id=f"r{count - 1}",
    )
    assert created
    return head


def append(modules, head, number, limit=30):
    return modules.artifact_content.commit_change(
        head, expected_version=head["version"], revisions=[revision(number)], current_revision_id=f"r{number}", limit=limit,
    )


def ids(modules, head):
    return [item["id"] for item in modules.artifact_content.read_history("item", head)]


def test_saving_twice_keeps_the_first(modules):
    first = stored(modules, 3)
    again, created = modules.artifact_content.create_content(
        "item", artifact_type="chart", block_kind="simplechart", revisions=[revision(9)], current_revision_id="r9",
    )
    assert not created and again["revision_ids"] == first["revision_ids"]


def test_the_second_of_two_editors_is_refused_and_told_what_is_there(modules):
    head = stored(modules)
    append(modules, head, 1)
    with pytest.raises(modules.artifact_content.ArtifactContentConflict) as refused:
        append(modules, head, 2)
    assert refused.value.head["current_revision_id"] == "r1"
    assert ids(modules, refused.value.head) == ["r0", "r1"], "nothing of the refused change is stored"


def test_a_change_that_lands_between_the_check_and_the_write_is_refused_too(modules, world):
    head = stored(modules)
    world.content.before_batch = lambda: append(modules, modules.artifact_content.read_head("item"), 1)
    with pytest.raises(modules.artifact_content.ArtifactContentConflict):
        append(modules, head, 2)


def test_restoring_raises_the_version_and_adds_none(modules):
    head = append(modules, stored(modules), 1)
    restored = modules.artifact_content.commit_change(
        head, expected_version=head["version"], current_revision_id="r0", limit=30,
    )
    assert restored["version"] == head["version"] + 1
    assert restored["current_revision_id"] == "r0" and ids(modules, restored) == ["r0", "r1"]


@pytest.mark.parametrize("limit", [20, 30, 50])
def test_trimming_keeps_the_original_and_the_current_version(modules, limit):
    head = stored(modules)
    for number in range(1, limit + 15):
        head = append(modules, head, number, limit)
    kept = ids(modules, head)
    assert len(kept) == limit
    assert kept[0] == "r0" and kept[-1] == f"r{limit + 14}"
    assert kept[1] == "r16", "the oldest edits went first"


def test_a_restored_old_version_survives_trimming(modules):
    head = stored(modules, 20)
    head = modules.artifact_content.commit_change(head, expected_version=head["version"], current_revision_id="r1", limit=20)
    head = modules.artifact_content.commit_change(
        head, expected_version=head["version"], revisions=[revision(20)], current_revision_id="r1", limit=20,
    )
    assert ids(modules, head)[:2] == ["r0", "r1"] and head["current_revision_id"] == "r1"


def test_a_lower_limit_applies_at_the_next_change_only(modules):
    head = stored(modules)
    for number in range(1, 30):
        head = append(modules, head, number, 30)
    assert len(ids(modules, head)) == 30
    head = append(modules, head, 30, 20)
    assert len(ids(modules, head)) == 20


def test_fifty_of_the_longest_versions_stay_under_the_size_of_one_item(modules, world):
    longest = "\u6f22" * modules.message_block_revisions.MAX_SOURCE_LENGTH
    head = stored(modules)
    for number in range(1, 50):
        head = modules.artifact_content.commit_change(
            head, expected_version=head["version"], revisions=[revision(number, longest)],
            current_revision_id=f"r{number}", limit=50,
        )
    sizes = [len(json.dumps(item, ensure_ascii=False).encode("utf-8")) for item in world.content.rows()]
    assert sum(sizes) > 2_000_000, "together they would not fit one item"
    assert max(sizes) < 100_000


def test_deleting_can_be_repeated(modules, world):
    stored(modules, 5)
    modules.artifact_content.delete_content("item")
    modules.artifact_content.delete_content("item")
    assert not world.content.items


# --- The administrator's limit --------------------------------------------------------------------


@pytest.mark.parametrize("value, stored_as", [(20, 20), (50, 50), ("30", 30), (35.0, 35)])
def test_the_limit_accepts_20_to_50(modules, value, stored_as):
    assert modules.artifact_revision_limit.validate_artifact_revision_limit(value) == stored_as


@pytest.mark.parametrize("value", [19, 51, 0, -1, "", "many", None, True, 30.5, [30]])
def test_the_limit_refuses_anything_else(modules, value):
    with pytest.raises(ValueError):
        modules.artifact_revision_limit.validate_artifact_revision_limit(value)
    assert modules.artifact_revision_limit.get_artifact_revision_limit({"artifact_revision_limit": value}) == 30


@pytest.mark.parametrize("value, held", [("5", 20), ("400", 50), ("42", 42), ("", 25), ("abc", 25)])
def test_the_classic_form_holds_the_value_to_the_range(modules, value, held):
    assert modules.artifact_revision_limit.clamp_artifact_revision_limit(value, {"artifact_revision_limit": 25}) == held


def test_both_admin_pages_offer_the_same_range():
    app = ROOT / "application" / "single_app"
    pane = (app / "templates" / "admin" / "_panes" / "workspace-types.html").read_text(encoding="utf-8")
    field = re.search(r'<input[^>]*id="artifact_revision_limit"[^>]*>', pane).group(0)
    assert 'min="20"' in field and 'max="50"' in field and 'name="artifact_revision_limit"' in field
    fields = (app / "admin_settings_fields.py").read_text(encoding="utf-8")
    entry = fields[fields.index('"key": "artifact_revision_limit"'):][:900]
    assert '"min": ARTIFACT_REVISION_LIMIT_MIN' in entry and '"max": ARTIFACT_REVISION_LIMIT_MAX' in entry


@pytest.mark.parametrize("path, partition", [
    ("application/single_app/config.py", 'path="/artifact_id"'),
    ("application/single_app/functions_data_management.py", '"/artifact_id"'),
    ("deployers/bicep/modules/cosmosDb.bicep", "partitionKeyPath: '/artifact_id'"),
    ("deployers/bicep/main.json", '"partitionKeyPath": "/artifact_id"'),
    ("deployers/terraform/main.tf", 'partition_key_path = "/artifact_id"'),
    ("deployers/azurecli/deploy-simplechat.ps1", 'PartitionKeyPath = "/artifact_id"'),
])
def test_the_container_is_created_backed_up_and_deployed_with_one_partition_key(path, partition):
    text = (ROOT / path).read_text(encoding="utf-8")
    assert "workspace_artifact_content" in text and partition in text


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
