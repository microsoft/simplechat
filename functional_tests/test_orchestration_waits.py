#!/usr/bin/env python3
# test_orchestration_waits.py
"""
Functional test for the one record of a wait, its looks, its end and who may continue a run.
Version: 1.0.381
Implemented in: 1.0.381

This test ensures that every wait has an owner, a next look time and an end; that the looks come
after 5, 10 and 20 seconds and then every 30; that opening the same wait again never extends it;
that only a wait on the run's own work gets a limit of its own; that a workflow's principal can
continue a run that needs roles and never one that needs its person; and that a workflow leaves
the chat run it started alone while that run waits on a calculation that is still running.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

# Import the wait module after adding the worktree modules.
import functions_orchestration_waits as waits
from functions_orchestration_failures import FAILURE_MESSAGES


NOW = datetime(2030, 1, 1, 12, tzinfo=timezone.utc)
AWAITED = {"kind": "tabular", "run_id": "job-1"}


def child(**changes):
    """WF-06's chat run as saved, with its ids replaced: one read waits on a calculation."""
    return {
        "id": "child-run", "status": "waiting", "continuation_requires_session": True,
        "workflow_execution": {"workflow_run_id": "workflow-run"},
        "pending_results": {"read": {"kind": waits.KIND_CALCULATION, "handle": {"job_id": "job-1"}}},
        "outputs": [], **changes,
    }


def verdict(run, *, ended=False, need=waits.NEEDS_ROLES, person=False, deadline=NOW + timedelta(hours=1), now=NOW):
    return waits.child_run_verdict(
        run, holder=waits.HOLDS_WORKFLOW_PRINCIPAL, need=need, person_wait_open=person,
        deadline_at=deadline, job_ended=lambda job_id: ended, now=now,
    )


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_an_ended_run_whose_reply_is_being_written_is_left_to_its_worker(status):
    live = {"token": "t", "expires_at": (NOW + timedelta(seconds=30)).isoformat()}
    ended = child(status=status, finalization_status="pending", execution_lease=live)
    assert verdict(ended).state == waits.NOT_READY
    # The lease ended, so the reply is this pass's to write. A completed run whose reply is written
    # needs nobody, and a failed one is asked about once its worker has let it go.
    assert verdict(ended, now=NOW + timedelta(minutes=1)).state == waits.READY
    written = verdict({**ended, "finalization_status": "saved"}).state
    assert written == (waits.READY if status == "completed" else waits.NOT_READY)


def test_looks_come_after_5_10_20_and_then_every_30_seconds():
    moment, gaps = NOW, []
    for _ in range(6):
        following = datetime.fromisoformat(waits.next_look_at(NOW, moment))
        gaps.append(int((following - moment).total_seconds()))
        moment = following
    assert gaps == [5, 10, 20, 30, 30, 30]


def test_a_look_is_never_later_than_the_end_of_its_wait():
    end = NOW + timedelta(seconds=3)
    assert datetime.fromisoformat(waits.next_look_at(NOW, NOW, ends_at=end)) == end


def test_a_servers_wait_ends_at_its_own_limit_or_after_24_hours():
    own = waits.open_wait(waits.KIND_CHILD_RUN, now=NOW, awaited=AWAITED, waits_on=waits.WAITS_ON_CALCULATION)
    assert datetime.fromisoformat(own["ends_at"]) == NOW + timedelta(hours=24)
    limit = (NOW + timedelta(hours=2)).isoformat()
    bounded = waits.open_wait(waits.KIND_CHILD_RUN, now=NOW, awaited=AWAITED, limit_at=limit)
    assert bounded["ends_at"] == limit
    assert not waits.wait_ended(bounded, NOW + timedelta(hours=1))
    assert waits.wait_ended(bounded, NOW + timedelta(hours=2))


def test_a_wait_on_the_person_gets_no_new_end():
    for kind, entry in waits.WAIT_KINDS.items():
        if entry.owner == waits.OWNER_SERVER:
            continue
        wait = waits.open_wait(kind, now=NOW, awaited={"id": "gate"})
        assert wait["ends_at"] is None and not waits.wait_ended(wait, NOW + timedelta(days=400))


def test_opening_the_same_wait_again_never_extends_it():
    first = waits.open_wait(waits.KIND_CHILD_RUN, now=NOW, awaited=AWAITED)
    again = waits.open_wait(waits.KIND_CHILD_RUN, now=NOW + timedelta(hours=5), awaited=AWAITED, previous=first)
    assert again == first and waits.is_wait(again)
    other = waits.open_wait(
        waits.KIND_CHILD_RUN, now=NOW + timedelta(hours=5), awaited={**AWAITED, "run_id": "job-2"}, previous=first,
    )
    assert other["opened_at"] != first["opened_at"] and other["ends_at"] != first["ends_at"]


def test_a_wait_names_what_it_is_on_without_an_id():
    wait = waits.open_wait(waits.KIND_CHILD_RUN, now=NOW, awaited={"run_id": "private-run-id"})
    assert "private-run-id" not in str(wait)


def test_a_turns_table_job_wait_carries_its_messages_and_references():
    wait = waits.open_wait(
        waits.KIND_TABLE_JOB, now=NOW, awaited=AWAITED,
        context={"message_ids": ["question", "answer"], "references": [{"handle": "h1"}]},
    )
    assert waits.is_wait(wait) and wait["context"]["message_ids"] == ["question", "answer"]
    assert datetime.fromisoformat(wait["ends_at"]) == NOW + timedelta(hours=24)
    with pytest.raises(ValueError):
        waits.open_wait(waits.KIND_TABLE_JOB, now=NOW, awaited=AWAITED, context={"prompt": "text"})


@pytest.mark.parametrize("broken", [
    {"owner": "person"}, {"kind": "unknown"}, {"ends_at": None}, {"opened_at": "soon"}, {"looks": 3}, {"waits_on": "luck"},
])
def test_a_record_that_open_wait_does_not_build_is_refused(broken):
    assert not waits.is_wait({**waits.open_wait(waits.KIND_CHILD_RUN, now=NOW, awaited=AWAITED), **broken})


def test_who_may_continue_is_a_comparison_of_what_is_held_and_needed():
    table = {
        waits.HOLDS_NOTHING: {waits.NEEDS_NOTHING},
        waits.HOLDS_WORKFLOW_PRINCIPAL: {waits.NEEDS_NOTHING, waits.NEEDS_ROLES},
        waits.HOLDS_SESSION: {waits.NEEDS_NOTHING, waits.NEEDS_ROLES, waits.NEEDS_PERSON_SESSION},
    }
    needs = (waits.NEEDS_NOTHING, waits.NEEDS_ROLES, waits.NEEDS_PERSON_SESSION)
    for holder, met in table.items():
        assert {need for need in needs if waits.can_continue(holder, need)} == met
    with pytest.raises(ValueError):
        waits.can_continue(waits.HOLDS_SESSION, "anything")


def test_a_chat_run_waiting_on_a_running_calculation_is_left_alone():
    assert verdict(child()) == waits.WaitVerdict(waits.NOT_READY)
    assert verdict(child(), ended=True) == waits.WaitVerdict(waits.READY)


def test_a_chat_run_that_needs_its_person_is_stuck_with_a_code_that_says_so():
    stuck = waits.WaitVerdict(waits.STUCK, waits.PERSON_NEEDED_CODE)
    assert verdict(child(), need=waits.NEEDS_PERSON_SESSION) == stuck
    assert verdict(child(), person=True) == stuck
    assert FAILURE_MESSAGES[waits.PERSON_NEEDED_CODE] and FAILURE_MESSAGES[waits.WAIT_LIMIT_CODE]


@pytest.mark.parametrize("run", [
    None, child(status="completed"), child(status="failed"), child(cancellation_requested_at=NOW.isoformat()),
    child(pending_results={}), child(outputs=[{"output_id": "file", "state": "queued"}]),
])
def test_a_run_that_is_over_or_needs_its_worker_is_continued(run):
    assert verdict(run).state == waits.READY


def test_a_run_past_its_deadline_is_continued_so_that_it_is_closed():
    assert verdict(child(), deadline=NOW - timedelta(seconds=1), need=waits.NEEDS_PERSON_SESSION).state == waits.READY


def test_a_run_another_worker_holds_is_left_to_it():
    lease = {"token": "t", "expires_at": (NOW + timedelta(seconds=30)).isoformat()}
    assert verdict(child(execution_lease=lease), ended=True).state == waits.NOT_READY
    lease["expires_at"] = (NOW - timedelta(seconds=30)).isoformat()
    assert verdict(child(execution_lease=lease), ended=True).state == waits.READY


def test_what_a_child_waits_on_is_named_for_the_person():
    assert waits.child_run_wait(child())[0] == waits.WAITS_ON_CALCULATION
    files = child(pending_results={}, outputs=[{"output_id": "file", "state": "queued"}])
    assert waits.child_run_wait(files)[0] == waits.WAITS_ON_FILE
    assert waits.child_run_wait(child(pending_results={}))[0] == waits.WAITS_ON_RUN


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
