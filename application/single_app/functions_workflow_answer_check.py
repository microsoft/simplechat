# functions_workflow_answer_check.py

"""
What a saved workflow task's answer check is given, and what its outcome does to the task.

The check itself is the one a chat answer has (``functions_task_completeness``,
``functions_claim_check``). From 1.0.201 it is made claim by claim for workflow tasks too, but
some of what a chat step does around it was missing, so every daily run of a briefing ended
incomplete with its answer withheld:

- An answer the check left findings on was never delivered. Here it is, by chat's own rule
  (``answer_deliverable_with_gaps``, ``functions_answer_delivery``), and the reply carries chat's
  notes (``task_answer_note``). What chat and workflows share is in those modules, not here.
- A statement about the run itself, such as when it was prepared, is judged only against the
  run's record and the turn's context. A workflow gave neither, so none could ever hold. Here
  the run's clock (``run_clock_piece``) and record (``task_run_record``) are built.

Version: 1.0.425
Implemented in: 1.0.273
Run-level count of answers delivered with points to confirm: 1.0.320
"""

from functions_answer_delivery import answer_check_notes, last_attempt_delivers, local_time_piece, mark_last_attempt
from functions_call_outcomes import answer_input
from functions_claim_check import TURN_PIECE
from functions_task_completeness import answer_deliverable_with_gaps

# The run's start and time zone on a run's prepared workflow copy. Never part of a definition.
RUN_CLOCK_FIELD = "_run_clock"
# In a check's saved policy: the check was given the run's clock. A check saved without it goes on
# with the evidence it was made with, which its saved identity names.
RUN_CLOCK_POLICY_KEY = "run_clock"
# A run has no next message: what only the person can give goes in the task.
PERSON_ONLY_HEADING = (
    "Only you can give what this answer is missing. You can add it to the task's instructions and run "
    "the workflow again:"
)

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
    return local_time_piece(clock.get("started_at"), clock.get("time_zone"))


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
    """Mark ``report`` when the answer is delivered although its check did not pass.

    Chat's rules decide (``answer_deliverable_with_gaps``, ``functions_answer_delivery``). No
    attempt follows a task's check that did not pass, so it is always the last one, and an answer
    whose check could not finish is delivered too. A broken format still withholds it. Returns
    whether the answer is delivered.
    """
    if last_attempt_delivers(state):
        mark_last_attempt(state, report)
    delivered = answer_deliverable_with_gaps(state)
    if delivered:
        report["delivered_with_gaps"] = True
    return delivered


def check_withholds(report):
    """Whether a task's check report keeps its answer from being the task's result."""
    return bool(report) and report.get("status") != "complete" and report.get("delivered_with_gaps") is not True


def task_answer_note(result):
    """The notes a task's answer carries below it, the ones a chat answer has, or ''.

    Read from the task's saved summary. The note is the reply's, never the saved output's, so a
    later task and a file made from the output are given the answer alone.
    """
    summary = result.get("workflow_result") if isinstance(result, dict) else None
    if not isinstance(summary, dict):
        return ""
    report = summary.get("task_completeness")
    checked = summary.get("coverage_note")
    return "\n\n".join([
        *(answer_check_notes([report], person_heading=PERSON_ONLY_HEADING) if isinstance(report, dict) else ()),
        # What was searched and returned nothing, what was not checked, and the sources' dates.
        *([checked] if isinstance(checked, str) and checked else ()),
    ])


def answer_reads(inputs, evidence, earlier=()):
    """The results a task's answer was to read, with what each came to (from 1.0.425).

    ``inputs`` are those its searches, reads and calls state. Anything else it was given was read:
    each kind of ``evidence`` that is not a tool call, its prompt or the run's clock, and the result
    of an ``earlier`` task that completed. "Nothing was found" is then a finding only when no input
    of the task was checked.
    """
    kinds = {name.partition(":")[0] for name in evidence} - {"tool", "submitted_task_context", TURN_PIECE}
    return [
        *(item for item in inputs or () if isinstance(item, dict)),
        *(answer_input(name, None) for name in sorted(kinds)),
        *([answer_input("earlier_tasks", None)] if any(item["completed"] for item in earlier) else []),
    ]


def delivered_with_points_to_confirm(summary):
    """Whether a task's saved result summary holds an answer delivered with points to confirm.

    ``summary`` is a task's ``workflow_result``. Its check report did not pass and its answer was
    delivered by chat's rule (``mark_delivered``), with notes saying what was not confirmed.
    """
    report = summary.get("task_completeness") if isinstance(summary, dict) else None
    return isinstance(report, dict) and report.get("status") == "incomplete" and report.get("delivered_with_gaps") is True


def run_points_to_confirm(task_results):
    """How many of a run's task answers were delivered with points to confirm (from 1.0.320).

    The run's status stays what its tasks make it: such an answer is a result, as in chat. Before,
    the run carried nothing that said so, and a run whose only claim no evidence supported read as
    a plain success in its list, its alert and what chat read of it (run 26, WF-09).
    """
    return sum(
        1 for item in task_results or ()
        if isinstance(item, dict) and delivered_with_points_to_confirm(
            item.get("workflow_result") or (item.get("result") or {}).get("workflow_result")
        )
    )
