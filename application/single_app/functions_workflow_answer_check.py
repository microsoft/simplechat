# functions_workflow_answer_check.py

"""
What a saved workflow task's answer check is given, and what its outcome does to the task.

The check itself is the one a chat answer has (``functions_task_completeness``,
``functions_claim_check``). From 1.0.201 it is made claim by claim for workflow tasks too, but
three things a chat step does around it were missing, so every daily run of a briefing ended
incomplete with its answer withheld:

- An answer the check left findings on was never delivered. Here it is, by chat's own rule
  (``answer_deliverable_with_gaps``), and the reply states the findings (``task_answer_note``).
- A statement about the run itself, such as when it was prepared, is judged only against the
  run's record and the turn's context. A workflow gave neither, so none could ever hold. Here
  the run's clock (``run_clock_piece``) and record (``task_run_record``) are built.

Version: 1.0.273
Implemented in: 1.0.273
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from functions_task_completeness import answer_deliverable_with_gaps, unmet_requirements_note

# The run's start and time zone on a run's prepared workflow copy. Never part of a definition.
RUN_CLOCK_FIELD = "_run_clock"
# In a check's saved policy: the check was given the run's clock. A check saved without it goes on
# with the evidence it was made with, which its saved identity names.
RUN_CLOCK_POLICY_KEY = "run_clock"

_RUN_RECORD_TEXT = (
    "The tasks of this workflow run up to the one that writes this answer, in order, with the state "
    "of each and what this task reads. Tasks that run after this one are not listed."
)


def run_clock_piece(clock):
    """When the run started, in its own time zone, in the fields a chat turn's context has.

    The start is the run record's, which a resumed run keeps, so a saved check is given the same
    piece again. Empty when the start or the zone cannot be read.
    """
    clock = clock if isinstance(clock, dict) else {}
    try:
        started = datetime.fromisoformat(clock["started_at"].replace("Z", "+00:00"))
        zone = ZoneInfo(clock["time_zone"])
    except (KeyError, AttributeError, TypeError, ValueError, OSError):
        return {}
    local = (started if started.tzinfo else started.replace(tzinfo=timezone.utc)).astimezone(zone)
    return {
        "local_date": local.date().isoformat(), "weekday": local.strftime("%A"),
        "local_time": local.strftime("%H:%M"), "time_zone": clock["time_zone"],
    }


def task_run_record(task, earlier=(), reads=()):
    """The run's own record as it stands when ``task`` writes its answer.

    ``earlier`` are the tasks that ran before it, each ``{"task", "completed"}``, and ``reads`` the
    names of the pieces of evidence this task was given. A task that has not run yet is left out:
    the answer is read after the run has ended, when a state of "not run" would be wrong.
    """
    def entry(value, state, **more):
        name = value.get("name")
        return {
            "step_id": str(value.get("id") or ""),
            **({"title": name} if isinstance(name, str) and name else {}), "state": state, **more,
        }

    steps = [
        entry(item["task"], "completed" if item["completed"] else "failed")
        for item in earlier if str(item["task"].get("id") or "") != str(task.get("id") or "")
    ]
    steps.append(entry(task, "this_step", **({"reads": list(reads)} if reads else {})))
    return {"record": _RUN_RECORD_TEXT, "steps": steps, "files": []}


def mark_delivered(state, report):
    """Mark ``report`` when the check's findings leave an answer that is still delivered.

    Chat's rule decides: the answer passed its format rules, the check finished on this exact
    answer, and every finding is one the reply can state. A broken format, or a check that could
    not finish, still withholds it. Returns whether the answer is delivered with its findings.
    """
    delivered = (
        isinstance(state, dict) and state.get("status") == "incomplete" and answer_deliverable_with_gaps(state)
    )
    if delivered:
        report["delivered_with_gaps"] = True
    return delivered


def check_withholds(report):
    """Whether a task's check report keeps its answer from being the task's result."""
    return bool(report) and report.get("status") != "complete" and report.get("delivered_with_gaps") is not True


def task_answer_note(result):
    """The findings a delivered task answer states below it, or ''.

    Read from the task's saved summary. The note is the reply's, never the saved output's, so a
    later task and a file made from the output are given the answer alone.
    """
    summary = result.get("workflow_result") if isinstance(result, dict) else None
    report = summary.get("task_completeness") if isinstance(summary, dict) else None
    return unmet_requirements_note([report]) if isinstance(report, dict) else ""
