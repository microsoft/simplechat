#!/usr/bin/env python3
# test_workspace_archive_transfers_refused.py
"""
Functional test for refusing restores and migrations into a group that is being archived.
Version: 1.0.441
Implemented in: 1.0.441

This test ensures that a Data Management restore or migration writes nothing while the archive of a
group it could write to is unfinished, that one that is already running stops when an archive starts,
that a migration of other groups goes on, that a check that can't be made refuses the transfer, and
that both can run again once the archive is finished or stopped.
"""

import sys
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_data_management_cosmos_migration_resilience as migration  # noqa: E402
import test_data_management_restore_workflow as restore  # noqa: E402


class Groups:
    """The destination's groups, which can change while a transfer runs."""

    def __init__(self, **states):
        self.states, self.reads, self.error = states, 0, None

    def query_items(self, query, parameters, enable_cross_partition_query):
        assert "ARRAY_CONTAINS(@unfinished, c.lifecycle.archive.state)" in query and enable_cross_partition_query
        self.reads += 1
        if self.error:
            raise self.error
        return iter([{"id": group_id, "name": f"Group {group_id}"} for group_id, state in self.states.items()
                     if state in parameters[0]["value"]])


class Target:
    """A destination container and its database. ``after`` runs after each write."""

    def __init__(self, after=lambda count: None):
        self.written, self.after = [], after

    def _write(self, document, **_options):
        self.written.append(document["id"])
        self.after(len(self.written))
        return document

    create_item = upsert_item = _write

    def create_container_if_not_exists(self, **_options):
        return self


@pytest.fixture
def engine(monkeypatch):
    module = restore.load_data_management_module(monkeypatch, restore.FakeJobContainer([restore.build_backup_job()]))
    module.groups = module.app_config.cosmos_groups_container = Groups()
    # Every write is checked, so that a test can place the start of an archive anywhere.
    monkeypatch.setattr(module, "ARCHIVING_GROUPS_RECHECK_SECONDS", 0)
    return module


def selected(mode, *ids):
    return {"groups": {"mode": mode, "ids": list(ids)}}


@pytest.mark.parametrize("state", ["archiving", "gaps"])
def test_an_unfinished_archive_refuses_the_transfers_that_could_write_to_the_group(engine, state):
    engine.groups.states = {"g1": state, "g2": None}
    for group_ids in (None, ["g1"], ["g2", "g1"]):
        with pytest.raises(engine.DataManagementGroupBeingArchivedError, match="Group g1.*finished or stopped"):
            engine._groups_being_archived_guard({}, group_ids)()
    engine._groups_being_archived_guard({}, ["g2"])()
    # Finished, stopped, or never archived.
    for other in ("archived", None):
        engine.groups.states = {"g1": other}
        engine._groups_being_archived_guard({})()


def test_a_migration_is_checked_against_the_groups_it_selected(engine):
    assert engine._migration_group_ids(selected("all")) is None
    assert engine._migration_group_ids(selected("selected", "g1")) == ["g1"]
    assert engine._migration_group_ids(selected("none", "g1")) == [] == engine._migration_group_ids({})
    engine.groups.states = {"g1": "archiving"}
    engine._groups_being_archived_guard({}, [])()
    assert engine.groups.reads == 0


def test_the_destination_is_what_is_checked(engine, monkeypatch):
    elsewhere = Groups(g9="archiving")
    database = type("Database", (), {"get_container_client": lambda self, name: elsewhere})()
    monkeypatch.setattr(engine, "_get_existing_target_cosmos_database", lambda settings: database)
    with pytest.raises(engine.DataManagementGroupBeingArchivedError, match="Group g9"):
        engine._groups_being_archived_guard({"target_cosmos_endpoint": "https://other.example"})()
    assert engine.groups.reads == 0
    # A destination that has no groups yet has none to protect.
    elsewhere.error = engine.ResourceNotFoundError("missing")
    engine._groups_being_archived_guard({"target_cosmos_endpoint": "https://other.example"})()


def test_a_check_that_fails_refuses_and_a_passed_one_is_not_repeated_at_once(engine, monkeypatch):
    monkeypatch.setattr(engine, "ARCHIVING_GROUPS_RECHECK_SECONDS", 10)
    now = [100.0]
    monkeypatch.setattr(engine.time, "monotonic", lambda: now[0])
    check = engine._groups_being_archived_guard({})
    check(), check()
    assert engine.groups.reads == 1
    engine.groups.states = {"g1": "archiving"}
    now[0] += 10
    with pytest.raises(engine.DataManagementGroupBeingArchivedError):
        check()
    engine.groups.error = ConnectionError("AccountKey=secret")
    with pytest.raises(engine.DataManagementArchivingGroupsUnknownError, match="could not be checked") as refused:
        engine._groups_being_archived_guard({})()
    assert "secret" not in str(refused.value)


PARTS = ("include_cosmos", "include_ai_search", "include_source_blobs")


def review_restore(engine, *included):
    plan = engine._normalize_data_management_restore_plan({
        "source_backup_id": "backup-restore-source", **{part: part in included for part in PARTS},
    })
    assert [part for part in PARTS if plan[part]] == list(included)
    manifest = {"schema_version": 2, "app": "SimpleChat", "failed_resource_names": [], "warnings": [], "artifacts": []}
    review = engine._run_data_management_restore_preflight({}, plan, restore.build_backup_job(), manifest)
    return review, next((check for check in review["checks"] if check["id"] == "groups_being_archived"), None)


@pytest.mark.parametrize("part", PARTS)
def test_the_review_of_a_restore_says_which_group_stops_it(engine, part):
    assert review_restore(engine, part)[1]["status"] == "pass"
    engine.groups.states = {"g1": "gaps"}
    review, check = review_restore(engine, part)
    assert review["ready"] is False and check["status"] == "block" and "Group g1" in check["message"]
    engine.groups.error = ConnectionError("AccountKey=secret")
    review, check = review_restore(engine, part)
    assert review["ready"] is False and check["status"] == "block" and "secret" not in str(review)
    assert "could not be checked" in check["message"] and check["message"] in review["blockers"]


@pytest.mark.parametrize("error", [None, ConnectionError("unreachable")])
def test_a_restore_that_writes_nothing_is_not_refused(engine, error):
    engine.groups.states, engine.groups.error = {"g1": "archiving"}, error
    review, check = review_restore(engine)
    assert review["ready"] is True and check is None and engine.groups.reads == 0


@pytest.mark.parametrize("included", [(), *((part,) for part in PARTS)])
def test_a_restore_job_that_is_refused_says_why(engine, monkeypatch, included):
    engine.groups.states = {"g1": "archiving"}
    plan = {"source_backup_id": "b", "source_backup_manifest_path": "m", **{part: part in included for part in PARTS}}
    for name, value in {
        "_normalize_data_management_restore_plan": lambda *args, **kwargs: plan, "_get_restore_backup_job": lambda job_id: {},
        "initialize_restore_state": lambda *args: {}, "start_restore_attempt": lambda *args: None,
        "_persist_restore_state": lambda job, state, *args, **kwargs: state,
        "_get_restore_backup_artifact_context": lambda *args: (None, None),
        # A backup with failed resources can't be restored, whatever is included.
        "_read_backup_json_artifact": lambda *args, **kwargs: {"failed_resource_names": ["cosmos:users"]},
    }.items():
        monkeypatch.setattr(engine, name, value)
    with pytest.raises(engine.DataManagementSettingsValidationError) as refused:
        engine.execute_restore_job({"id": "r"}, {})
    assert ("Group g1" in str(refused.value)) is bool(included)


@pytest.mark.parametrize("policy", ["create_only", "overwrite_existing"])
@pytest.mark.parametrize("written_before", [0, 2])
@pytest.mark.parametrize("check_fails", [False, True])
def test_a_restore_writes_nothing_more_once_an_archive_starts(engine, monkeypatch, policy, written_before, check_fails):
    def archive_starts(count):
        if count == written_before:
            engine.groups.states = {"g1": "archiving"}
            engine.groups.error = ConnectionError("unreachable") if check_fails else None
    target = Target(archive_starts)
    archive_starts(0)
    records = [{"id": f"p{number}", "group_id": "g1"} for number in range(4)]
    artifact = {"name": "group_prompts", "container_name_attr": "prompts_name", "partition_key_path": "/id"}
    for name, value in {
        "_get_target_cosmos_database": lambda settings: target, "_get_target_cosmos_container": lambda *args: target,
        "_group_restore_entries_by_resource": lambda *args: {"cosmos:group_prompts": [{}]},
        "_get_restore_cosmos_artifact_by_resource": lambda name: artifact, "start_restore_resource": lambda *args: None,
        "_iter_restore_records_from_entries": lambda *args: iter(records), "_assert_restore_job_lease": lambda job: None,
        "_complete_restore_resource_checkpoint": lambda *args, **kwargs: None,
    }.items():
        monkeypatch.setattr(engine, name, value)
    plan = {"include_cosmos": True, "source_backup_id": "b", "restore_policy": policy}
    write = lambda: engine._execute_restore_cosmos_resources({}, {}, {}, plan, None, None)
    # It ends the job, and is not one more warning about a container.
    with pytest.raises(engine.DataManagementArchivingGroupsError) as refused:
        write()
    assert ("could not be checked" in str(refused.value)) is check_fails
    assert target.written == [f"p{number}" for number in range(written_before)]
    # Once the archive is finished or stopped, the same restore runs.
    engine.groups.states, engine.groups.error = {"g1": "archived"}, None
    target.after, target.written = lambda count: None, []
    result = write()
    assert result[0]["status"] == "completed" and len(target.written) == 4


@pytest.mark.parametrize("writer", ["_execute_restore_search_resources", "_execute_restore_source_blob_resources"])
@pytest.mark.parametrize("check_fails", [False, True])
def test_the_search_index_and_files_are_not_restored_either(engine, monkeypatch, writer, check_fails):
    engine.groups.states = {"g1": "archiving"}
    engine.groups.error = ConnectionError("unreachable") if check_fails else None
    touched = []

    class Destination:
        """Any use of the destination is recorded."""
        def __getattr__(self, name):
            return lambda *args, **kwargs: touched.append(name) or self

    for name, value in {
        "_get_target_enhanced_citations_blob_client": lambda settings: Destination(),
        "_get_target_search_client": lambda *args: Destination(),
        "_group_restore_entries_by_resource": lambda *args: {"source_blobs:group-documents": [{"artifact_path": "a/b.raw"}]},
        "start_restore_resource": lambda *args: None, "_assert_restore_job_lease": lambda job: None,
        "_ensure_target_search_index": lambda *args: None,
        "_iter_restore_records_from_entries": lambda *args: iter([{"id": "c1", "group_id": "g1"}]),
    }.items():
        monkeypatch.setattr(engine, name, value)
    for name in [name for name in vars(engine) if name.startswith("_get_restore_") and name.endswith("_by_resource")]:
        monkeypatch.setattr(engine, name, lambda *args: {
            "name": "group", "index_name": "group", "schema_file": "group.json",
        })
    plan = {"include_ai_search": True, "include_source_blobs": True, "source_backup_id": "b", "restore_policy": "create_only"}
    with pytest.raises(engine.DataManagementArchivingGroupsError):
        getattr(engine, writer)({}, {}, {}, plan, None, None)
    assert not [name for name in touched if "upload" in name or "create" in name or "copy" in name]


def test_a_migration_is_refused_before_it_touches_the_destination(engine, monkeypatch):
    engine.groups.states = {"g1": "archiving"}
    touched = []
    monkeypatch.setattr(engine, "_persist_migration_state", lambda job, state, *args: state)
    monkeypatch.setattr(engine, "_assert_migration_job_lease", lambda job: None)
    for name in [name for name in vars(engine) if name.startswith("_preflight_target_")]:
        monkeypatch.setattr(engine, name, lambda *args, **kwargs: touched.append(args) or {})
    for plan in (selected("all"), selected("selected", "g1")):
        with pytest.raises(engine.DataManagementGroupBeingArchivedError):
            engine._run_data_management_migration_preflight({"id": "m"}, {}, {}, plan)
    assert not touched
    # Groups that are not being archived can be migrated.
    engine._run_data_management_migration_preflight({"id": "m"}, {}, {}, selected("selected", "g2"))
    assert touched


MIGRATION_ID = "11111111-1111-1111-1111-111111111111"


@pytest.mark.parametrize("ids, refused", [(["g1"], True), (["g2"], False)])
def test_a_running_migration_stops_before_its_next_records(monkeypatch, ids, refused):
    source = migration.FakeSourceContainer([{"id": "one", "group_id": ids[0], "_ts": 1},
                                            {"id": "two", "group_id": ids[0], "_ts": 1}])
    module = migration.load_data_management_module(monkeypatch, source, migration.FakeJobContainer())
    module.app_config.cosmos_groups_container = Groups(g1="archiving")
    module.DATA_MANAGEMENT_MIGRATION_COSMOS_CONTAINERS = {"users": [], "public_workspaces": [], "groups": [{
        "name": "group_prompts", "container_attr": "source_container", "container_name_attr": "target_container_name",
        "partition_key_path": "/id", "filter_field": "group_id",
    }]}
    target = migration.FakeTargetContainer(MIGRATION_ID)
    job = {"id": MIGRATION_ID, "migration_state": migration.initialize_migration_state(None, MIGRATION_ID, {"test": "archive"})}
    copy_groups = lambda: module._copy_cosmos_records_to_target(
        migration.FakeTargetDatabase(target), "groups", {"mode": "selected", "ids": ids, "include_documents": False}, job,
        job["migration_state"], migration.create_migration_provenance_context(
            migration_id=MIGRATION_ID, migrated_at_utc="2026-12-02T12:00:00+00:00"),
        {"migration_max_parallel_operations": 2, "migration_retry_count": 2, "data_management_job_lease_seconds": 900},
    )
    if refused:
        with pytest.raises(module.DataManagementGroupBeingArchivedError):
            copy_groups()
        assert target.written == []
    else:
        copy_groups()
        assert {document["id"] for document in target.written} == {"one", "two"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
