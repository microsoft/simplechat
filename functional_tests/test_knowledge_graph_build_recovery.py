#!/usr/bin/env python3
# test_knowledge_graph_build_recovery.py
"""
Functional test for knowledge graph builds that fail, report progress or are turned off.
Version: 1.0.442
Implemented in: 1.0.442

This test ensures that a failed build is tried again only when that can help, for a limited time and
with its reason shown; that an owner or administrator can start it again; that progress counts the
files that were really read and then names the step of the build; and that the files of a graph that
is turned off say nothing about it until it is turned on again.
"""

import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest
from azure.core.exceptions import HttpResponseError, ServiceRequestError
from azure.cosmos.exceptions import CosmosHttpResponseError

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_extraction as extraction
import functions_knowledge_graph_failures as failures
import functions_knowledge_graph_jobs as jobs
import functions_knowledge_graph_queue as queue
import functions_knowledge_graph_rebuild as rebuild
import functions_knowledge_graph_store as store
from functions_ai_connections import AIConnectionError
from functions_embeddings import EmbeddingInferenceError
from test_support.knowledge_graph_world import GROUP, SCOPE, USER, World

EXTRACT, BUILD, RELEASE = store.JOB_EXTRACT_SOURCE, store.JOB_BUILD_VERSION, store.JOB_RELEASE_SCOPE
ADA = "Ada | Person | Engineer"
CONTOSO = "Contoso | Company | Maker"
REQUEST = httpx.Request("POST", "https://test.invalid")


@pytest.fixture
def world(monkeypatch):
    return World(monkeypatch)


def summary(scope_key=SCOPE):
    return store.get_workspace_graph_summary(scope_key)


def model_error(status):
    return openai.APIStatusError("Private text", response=httpx.Response(status, request=REQUEST), body=None)


def embedding_error(code, cause=None):
    error = EmbeddingInferenceError("Private text", code)
    error.__cause__ = cause
    return error


def fail_builds(monkeypatch, error, times=1000):
    """Have the step that writes the graph fail."""
    write, remaining = jobs.write_graph_elements, [times]

    def fail(graph_key, items):
        write(graph_key, items)
        if remaining[0]:
            remaining[0] -= 1
            raise error

    monkeypatch.setattr(jobs, "write_graph_elements", fail)


def run_due_once(world):
    world.make_due()
    for job in jobs.claim_due_jobs(10):
        jobs.run_graph_job(job)


# --- Which failures are tried again -----------------------------------------------------------


@pytest.mark.parametrize("error, code, retried", [
    (model_error(429), "throttled", True),
    (openai.APITimeoutError(REQUEST), "timed_out", True),
    (openai.APIConnectionError(request=REQUEST), "provider_unavailable", True),
    (model_error(503), "provider_unavailable", True),
    (model_error(401), "model_unavailable", False),
    (model_error(404), "model_unavailable", False),
    (model_error(400), "call_refused", False),
    (ValueError("rate limit, try again"), "call_failed", True),
])
def test_a_model_call_is_typed_by_its_kind_and_status(error, code, retried):
    assert extraction.classify_model_error(error) == code
    assert (failures.retry_delay_seconds(BUILD, code, 0) is not None) is retried


@pytest.mark.parametrize("error, code, retried", [
    (extraction.KnowledgeGraphExtractionError("model_unavailable"), "model_unavailable", False),
    (extraction.KnowledgeGraphExtractionError("no_text"), "no_text", True),
    (embedding_error("embedding_rate_limited"), "throttled", True),
    (embedding_error("embedding_inference_failed", openai.APITimeoutError(REQUEST)), "timed_out", True),
    (embedding_error("embedding_inference_failed", model_error(404)), "embedding_unavailable", False),
    (embedding_error("embedding_response_invalid"), "embedding_failed", True),
    (AIConnectionError("Private text", "embedding_profile_mismatch"), "embedding_unavailable", False),
    (ServiceRequestError("Private text"), "storage_unavailable", True),
    (CosmosHttpResponseError(status_code=429, message="Private text"), "storage_unavailable", True),
    (CosmosHttpResponseError(status_code=403, message="Private text"), "storage_refused", False),
    (HttpResponseError("Private text"), "storage_unavailable", True),
    (store.KnowledgeGraphItemTooLargeError("Private text"), "element_too_large", False),
    (failures.KnowledgeGraphJobInterruptedError("Private text"), "interrupted", False),
    (KeyError("throttled"), "unexpected", True),
])
def test_a_failure_is_typed_and_says_nothing_private(error, code, retried):
    assert failures.classify_failure(error) == code
    assert (failures.retry_delay_seconds(BUILD, code, 0) is not None) is retried
    for job_type in store.JOB_TYPES:
        message = failures.describe_failure(job_type, code)
        assert message.endswith(".") and "Private" not in message


def test_a_build_waits_longer_each_time_and_then_gives_up(world, monkeypatch):
    world.upload("d1", ADA)
    run_due_once(world)
    fail_builds(monkeypatch, ServiceRequestError("Private outage"))
    for number, delay in enumerate(failures.BUILD_RETRY_DELAYS_SECONDS, start=1):
        run_due_once(world)
        job, failure = world.job(BUILD), summary()["failure"]
        assert (job["status"], job["failures"], summary()["status"]) == ("queued", number, "queued")
        waits = datetime.fromisoformat(job["not_before"]) - datetime.fromisoformat(job["failed_at"])
        assert abs(waits - timedelta(seconds=delay)) < timedelta(seconds=5)
        assert failure["code"] == "storage_unavailable" and failure["retry_at"] == job["not_before"]
    run_due_once(world)
    assert world.job(BUILD)["status"] == "failed" and not world.elements.items
    world.run()
    ended = summary()
    assert (ended["status"], ended["failure"]["retry_at"], ended["can_rebuild"]) == ("failed", None, True)
    assert ended["failure"]["message"] == failures.BUILD_MESSAGES["storage_unavailable"]


def test_a_failure_that_cannot_pass_is_not_tried_again(world, monkeypatch):
    world.upload("d1", ADA)
    run_due_once(world)
    fail_builds(monkeypatch, store.KnowledgeGraphItemTooLargeError("Private"))
    world.run()
    assert (world.job(BUILD)["attempts"], summary()["failure"]["code"]) == (1, "element_too_large")


@pytest.mark.parametrize("step, error, code, attempts", [
    ("list_node_clusters", ServiceRequestError("Private outage"), "storage_unavailable", 6),
    ("list_node_clusters", HttpResponseError("Private", response=SimpleNamespace(status_code=403, reason="")),
     "storage_refused", 1),
    ("detect_themes", KeyError("Private name"), "unexpected", 6),
])
def test_a_failure_while_grouping_themes_follows_the_same_rules(world, monkeypatch, step, error, code, attempts):
    world.upload("d1", ADA)
    world.run()
    published = summary()["published_version"]
    working = getattr(jobs, step)

    def fail(*args):
        raise error

    monkeypatch.setattr(jobs, step, fail)
    world.upload("d2", CONTOSO)
    world.run()
    failure = summary()["failure"]
    assert (failure["code"], world.job(BUILD)["attempts"]) == (code, attempts)
    assert "Private" not in str(failure)
    assert summary()["published_version"] == published, "The version people use stays."
    monkeypatch.setattr(jobs, step, working)
    queue.queue_graph_build(SCOPE)
    world.run()
    assert (summary()["status"], summary()["failure"]) == ("ready", None)


def test_a_build_that_succeeds_after_a_failure_forgets_it(world, monkeypatch):
    world.upload("d1", ADA)
    fail_builds(monkeypatch, ServiceRequestError("Private outage"), times=2)
    world.run()
    ended = summary()
    assert (ended["status"], ended["failure"], ended["can_rebuild"]) == ("ready", None, False)
    assert world.job(BUILD)["failures"] == 0


def test_a_change_in_the_workspace_starts_the_tries_over(world, monkeypatch):
    world.upload("d1", ADA)
    run_due_once(world)
    fail_builds(monkeypatch, ServiceRequestError("Private outage"))
    run_due_once(world)
    run_due_once(world)
    queue.queue_graph_build(SCOPE)
    assert (world.job(BUILD)["failures"], world.job(BUILD)["failure_code"]) == (0, None)


def test_a_build_that_takes_its_process_down_ends_and_leaves_no_version(world, monkeypatch):
    world.upload("d1", ADA)
    run_due_once(world)
    fail_builds(monkeypatch, ServiceRequestError("Private outage"), times=2)
    run_due_once(world)
    run_due_once(world)  # Two recorded failures do not count as interruptions.
    for _ in range(jobs.MAX_ATTEMPTS):
        world.make_due()
        assert [job["job_type"] for job in jobs.claim_due_jobs(1)] == [BUILD]
        # The process stops here, after it had begun the version.
        store.create_version(SCOPE)
        world.job(BUILD)["lease_expires_at"] = ""
    world.run()
    assert summary()["failure"]["code"] == "interrupted"
    assert store.list_versions(SCOPE) == [] and store.get_workspace_graph_state(SCOPE)["building_version"] is None


def test_a_newer_version_ends_a_build_without_a_failure(world, monkeypatch):
    world.upload("d1", ADA)

    def beaten(*args, **kwargs):
        raise store.KnowledgeGraphVersionSupersededError("Private")

    monkeypatch.setattr(jobs, "publish_version", beaten)
    world.run()
    assert (world.job(BUILD)["status"], world.job(BUILD)["outcome"]) == ("succeeded", "superseded")
    assert not world.elements.items


# --- Starting again -----------------------------------------------------------------------------


@pytest.fixture
def people(world, monkeypatch):
    """Who asks: ``role`` is what the workspace's access check answers."""
    people = SimpleNamespace(role="Owner", activity=[])
    monkeypatch.setattr(rebuild, "require_knowledge_graph_scope_access", lambda *args: people.role)
    monkeypatch.setattr(rebuild, "read_graph_status", lambda *args: summary())
    monkeypatch.setattr(rebuild, "is_knowledge_graph_enabled_for_scope", lambda *args: world.enabled)
    monkeypatch.setattr(rebuild, "log_knowledge_graph_activity", lambda *args: people.activity.append(args))
    return people


def refused(status, action, *args):
    with pytest.raises(rebuild.KnowledgeGraphReadError) as caught:
        action(*args)
    assert caught.value.code == status


def test_an_owner_starts_again_and_failed_files_are_read_again(world, people):
    world.upload("d1", ADA)
    world.upload("d2", "unreadable")
    world.model.failures["unreadable"] = 1000
    world.run()
    assert (summary()["status"], summary()["can_rebuild"]) == ("ready", True), "A version without the file is out."
    world.model.failures.clear()
    calls = len(world.model.calls)

    people.role = "DocumentManager"
    refused(403, rebuild.rebuild_graph, USER, "group", GROUP)
    people.role = "Admin"
    assert rebuild.rebuild_graph("user-2", "group", GROUP)["status"] == "queued"
    assert world.job(EXTRACT, "d2")["requested_by"] == "user-2" and world.document("d2")["graph_status"] == "queued"
    assert people.activity == [
        ("knowledge_graph_rebuild_requested", "user-2", "group", GROUP, "succeeded", {"document_count": 1}),
    ]
    world.run()
    assert world.document("d2")["graph_status"] == "in_graph"
    assert "Ada" not in "".join(content for _, content in world.model.calls[calls:]), "Files that were read are not again."
    refused(409, rebuild.rebuild_graph, "user-2", "group", GROUP)


def test_an_administrator_starts_a_waiting_build_now(world, people, monkeypatch):
    world.upload("d1", ADA)
    run_due_once(world)
    fail_builds(monkeypatch, ServiceRequestError("Private outage"), times=1)
    run_due_once(world)
    assert world.job(BUILD)["not_before"] > store._now_iso()
    people.role = None
    rebuild.rebuild_graph_as_administrator("admin-1", "group", GROUP)
    job = world.job(BUILD)
    assert job["not_before"] <= store._now_iso() and job["requested_by"] == USER, "A file is read as its own person."
    assert people.activity[0][1] == "admin-1"
    world.run()
    assert summary()["status"] == "ready"


def test_nothing_is_started_for_a_graph_that_is_off_or_a_workspace_that_is_none(world, people):
    refused(404, rebuild.rebuild_graph_as_administrator, "admin-1", "planet", GROUP)
    world.enabled = False
    refused(403, rebuild.rebuild_graph, USER, "group", GROUP)


# --- Progress -------------------------------------------------------------------------------------


def test_reading_counts_the_files_of_this_round_only(world):
    assert summary()["reading"] is None
    for number in range(4):
        world.upload(f"d{number}", ADA)
    world.make_due()
    assert summary()["reading"]["documents"] == {"total": 4, "completed": 0, "failed": 0}
    for job in jobs.claim_due_jobs(3):
        jobs.run_graph_job(job)
    assert summary()["reading"] == {"documents": {"total": 4, "completed": 3, "failed": 0}, "other": None}
    world.run()
    assert summary()["reading"] is None
    world.upload("d9", CONTOSO)
    assert summary()["reading"]["documents"] == {"total": 1, "completed": 0, "failed": 0}


def test_other_items_are_counted_in_a_personal_workspace_only(world):
    for scope_key in (f"personal:{USER}", SCOPE):
        store.queue_graph_job(scope_key, EXTRACT, source_id="conversation:c1", source_type="conversation")
    assert summary(f"personal:{USER}")["reading"] == {
        "documents": {"total": 0, "completed": 0, "failed": 0}, "other": {"total": 1, "completed": 0, "failed": 0},
    }
    assert summary()["reading"] is None and summary()["status"] == "queued"


def test_a_build_reports_its_steps_in_order(world, monkeypatch):
    world.upload("d1", f"{ADA}\n{CONTOSO}")
    world.upload("d2", "unreadable")
    world.model.failures["unreadable"] = 1000
    seen, record = [], jobs.set_build_progress
    monkeypatch.setattr(jobs, "set_build_progress", lambda key, progress: seen.append(progress) or record(key, progress))
    world.run()
    phases = [progress["phase"] for progress in seen if progress]
    assert list(dict.fromkeys(phases)) == list(jobs.BUILD_PHASES)
    for progress in seen[:-1]:
        assert (progress["total_documents"], progress["completed_documents"], progress["failed_documents"]) == (2, 1, 1)
        assert progress["phase_number"] == jobs.BUILD_PHASES.index(progress["phase"]) + 1
        assert progress["phase_completed"] is None or progress["phase_completed"] < progress["phase_total"]
    assert seen[-1] is None and summary()["build"] is None


def test_progress_is_written_now_and_then_and_never_stops_a_build(world, monkeypatch):
    clock, written = [0.0], []
    monkeypatch.setattr(jobs.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(jobs, "set_build_progress", lambda key, progress: written.append(progress["phase_completed"]))
    progress = jobs._BuildProgress(SCOPE, total_documents=1, completed_documents=1, failed_documents=0)
    for step in range(31):
        clock[0] = float(step)
        progress.report(jobs.PHASE_WRITING, step, 31)
    assert written == [0, 15, 30]

    def refuse(*args):
        raise ServiceRequestError("Private outage")

    monkeypatch.setattr(jobs, "set_build_progress", refuse)
    progress.report(jobs.PHASE_INDEXING)
    assert any("progress could not be recorded" in message for message, _ in world.logs)


# --- Turning a graph off and on --------------------------------------------------------------------


def graph_fields(world, document_id, scope_type="group"):
    document = world.document(document_id, scope_type)
    return tuple(document.get(name) for name in ("graph_status", "graph_version", "graph_error", "graph_reason"))


@pytest.mark.parametrize("scope_type, scope_id", [("group", GROUP), ("public", GROUP), ("personal", USER)])
def test_files_say_nothing_about_a_graph_that_is_off_and_come_back_unpaid(world, scope_type, scope_id):
    scope_key = f"{scope_type}:{scope_id}"
    world.upload("d1", ADA, scope_type=scope_type)
    world.upload("d2", "unreadable", scope_type=scope_type)
    world.upload("d3", "text", scope_type=scope_type, file_name="d3.newtype")
    world.model.failures["unreadable"] = 1000
    world.run()
    assert [graph_fields(world, name, scope_type)[0] for name in ("d1", "d2", "d3")] == ["in_graph", "failed", "not_included"]
    kept, calls = len(world.extractions.items), len(world.model.calls)

    world.enabled = False
    queue.notify_scope_disabled(scope_type, scope_id, USER)
    world.run()
    for name in ("d1", "d2", "d3"):
        assert graph_fields(world, name, scope_type) == (None, None, None, None)
    assert store.get_published_graph_key(scope_key) and len(world.extractions.items) == kept

    world.enabled = True
    world.model.failures.clear()
    queue.notify_scope_enabled(scope_type, scope_id, USER)
    world.run()
    version = store.get_workspace_graph_state(scope_key)["published_version"]
    assert graph_fields(world, "d1", scope_type) == ("in_graph", version, None, None) and version == 2
    assert graph_fields(world, "d2", scope_type)[0] == "in_graph"
    assert graph_fields(world, "d3", scope_type)[3]
    assert not any(ADA in content for name, content in world.model.calls[calls:] if name == "knowledge_graph_extraction")


def test_a_running_build_cannot_mark_files_after_the_graph_was_turned_off(world):
    world.upload("d1", ADA)
    run_due_once(world)
    world.make_due()
    build, = jobs.claim_due_jobs(1)
    world.enabled = False
    queue.notify_scope_disabled("group", GROUP, USER)
    world.make_due()
    assert jobs.claim_due_jobs(5) == [], "Clearing waits for the job that is running."
    lease, world.job(BUILD)["lease_expires_at"] = world.job(BUILD)["lease_expires_at"], "2020-01-01T00:00:00+00:00"
    assert not store.has_running_graph_jobs(SCOPE), "A job whose process is gone holds nothing up."
    world.job(BUILD)["lease_expires_at"] = lease
    world.enabled = True  # The build looked before the graph was turned off.
    jobs.run_graph_job(build)
    world.enabled = False
    assert graph_fields(world, "d1")[0] == "in_graph"
    world.run()
    assert graph_fields(world, "d1")[0] is None


def test_turning_it_on_again_first_cancels_the_clearing(world):
    world.upload("d1", ADA)
    world.run()
    queue.notify_scope_disabled("group", GROUP, USER)
    queue.notify_scope_enabled("group", GROUP, USER)
    assert world.job(RELEASE) is None
    # Also when the clearing had been picked up already.
    queue.notify_scope_disabled("group", GROUP, USER)
    world.run()
    assert graph_fields(world, "d1")[0] == "in_graph" and world.job(RELEASE) is None


def test_deleting_a_file_while_the_graph_is_off_deletes_what_was_read(world):
    world.upload("d1", ADA)
    world.run()
    world.enabled = False
    queue.notify_scope_disabled("group", GROUP, USER)
    world.run()
    queue.notify_document_deleted(world.documents["group"].items.pop("d1"), USER)
    assert not world.extractions.items


def test_an_administrator_turning_it_off_clears_every_workspace_once(world, monkeypatch):
    world.owners["group"].turned_on = [GROUP]
    world.upload("d1", ADA)
    ran, locks = [], []
    worker = jobs.KnowledgeGraphWorker(
        acquire_lock=lambda name, lease_seconds: locks.append(name) or {"id": name}, release_lock=lambda lock: None,
    )
    monkeypatch.setattr(jobs, "queue_due_source_scans", lambda settings: datetime.max.replace(tzinfo=jobs.timezone.utc))
    monkeypatch.setattr(worker, "_run", lambda job: ran.append(job["job_type"]) or jobs.run_graph_job(job))

    def settle():
        for _ in range(12):
            world.make_due()
            worker.tick()
            for thread in worker._threads:
                thread.join()

    settle()
    assert graph_fields(world, "d1")[0] == "in_graph"
    world.settings["enable_knowledge_graph"] = world.enabled = False
    ran.clear()
    settle()
    assert ran == [RELEASE] and graph_fields(world, "d1") == (None, None, None, None)
    locks.clear()
    worker.tick()
    assert not locks, "With nothing left to clear, the loop does nothing while the graph is off."
    world.settings["enable_knowledge_graph"] = world.enabled = True
    settle()
    assert graph_fields(world, "d1")[0] == "in_graph"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
