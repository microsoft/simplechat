# functions_answer_delivery.py

"""
What an answer's check does to the answer, for a chat turn and a saved workflow's task alike.

The check is made by ``functions_task_completeness.check_and_correct``, and which findings an
answer is delivered with is its ``answer_deliverable_with_gaps``. This module holds the rest of
what both do with the outcome, so the two cannot drift apart:

- the last attempt's rule (``last_attempt_delivers``, ``mark_last_attempt``): with no attempt to
  follow, an answer that passed its format rules is delivered even when its check did not finish;
- the notes the reply carries below the answer (``answer_check_notes``), and the server's lines
  about what was checked for it (``answer_coverage_note``);
- the local date and time the check is given (``local_time_piece``).

Each caller says when an attempt is its last. A chat turn counts its attempts
(``functions_orchestration_final_attempt``). A workflow task's check is always the last, because
no attempt follows one that did not pass (``functions_workflow_answer_check``).

Version: 1.0.273
Implemented in: 1.0.273
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from functions_call_outcomes import answer_inputs, coverage_note
from functions_task_completeness import (
    FINAL_ATTEMPT_KEY, PERSON_ONLY_NOTE_HEADING, answer_deliverable_with_gaps, person_only_note,
    unmet_requirements_note,
)

FINAL_ATTEMPT_NOTE_HEADING = "This answer was delivered without passing its final check:"
# The delivered-with-gaps note lists every verdict the check gave (from 1.0.83 a difference
# too). What it cannot say is that the check never finished.
CHECK_UNFINISHED_LINE = "The final check of this answer could not be completed."


def last_attempt_delivers(state):
    """Whether only being the last attempt delivers this answer.

    True for a check that did not pass, whose answer the delivered-with-gaps rule alone withholds
    and whose format rules passed. A broken format is never delivered.
    """
    return (
        isinstance(state, dict) and state.get("status") in ("incomplete", "verification_unavailable")
        and not answer_deliverable_with_gaps(state)
        and answer_deliverable_with_gaps({**state, FINAL_ATTEMPT_KEY: True})
    )


def mark_last_attempt(state, report):
    """Mark a check's state and public report, in place, as delivered by the last attempt's rule."""
    state[FINAL_ATTEMPT_KEY] = True
    if isinstance(report, dict):
        report[FINAL_ATTEMPT_KEY] = True


def final_attempt_note(reports):
    """What the reply adds after an answer the last attempt delivered, or ''.

    ``reports`` are public completeness reports. Only a report marked by ``mark_last_attempt`` and
    delivered counts. ``unmet_requirements_note`` lists every verdict its check gave; this note
    adds the one thing it cannot: a check that never finished, whose requirements were never all
    assessed. Closed words only.
    """
    unfinished = any(
        isinstance(report, dict) and report.get(FINAL_ATTEMPT_KEY) is True
        and report.get("delivered_with_gaps") is True and report.get("status") == "verification_unavailable"
        for report in reports or ()
    )
    return f"{FINAL_ATTEMPT_NOTE_HEADING}\n- {CHECK_UNFINISHED_LINE}" if unfinished else ""


def answer_check_notes(reports, *, person_heading=PERSON_ONLY_NOTE_HEADING):
    """The notes a reply carries below its answer, in order, without the empty ones.

    What the check could not confirm, that it did not finish (from 1.0.85), and what only the
    person can give, which the answer says it is missing (from 1.0.132); ``person_heading`` says where
    they give it. Deterministic, model-free.
    """
    notes = (unmet_requirements_note(reports), final_attempt_note(reports), person_only_note(reports, person_heading))
    return [note for note in notes if note]


def without_absence_notes(reports):
    """``reports`` without the line of an absence nothing was checked for (from 1.0.405).

    For the chat run of a saved workflow's task, whose whole reply is the task's output: the task
    states the finding, once, below the workflow's reply (``absence_reports``).
    """
    kept = []
    for report in reports or ():
        if isinstance(report, dict) and any(
            isinstance(item, dict) and item.get('absence_shown') for item in report.get('requirements') or ()
        ):
            requirements = []
            for item in report['requirements']:
                absence = item.get('absence_shown') if isinstance(item, dict) else None
                if absence:
                    item = {**item, 'shown': (item.get('shown') or '').replace(absence, '').strip()}
                    if not item['shown'] and not item.get('differences'):
                        continue
                requirements.append(item)
            report = {**report, 'requirements': requirements}
        kept.append(report)
    return kept


def absence_reports(reports):
    """What ``without_absence_notes`` leaves out of delivered answers: reports holding only that line.

    The task a chat run was made for states them unless its own check states the finding: that
    check may be turned off, is not made of content written for a file, and counts what the task
    was given beside its chat run (``functions_workflow_answer_check.task_answer_note``).
    """
    kept = []
    for report in reports or ():
        if not isinstance(report, dict) or report.get('delivered_with_gaps') is not True:
            continue
        requirements = [
            {**{name: value for name, value in item.items() if name != 'differences'}, 'shown': item['absence_shown']}
            for item in report.get('requirements') or () if isinstance(item, dict) and item.get('absence_shown')
        ]
        if requirements:
            kept.append({'status': report.get('status'), 'delivered_with_gaps': True, 'requirements': requirements})
    return kept


def _steps_coverage(execution_steps):
    return {
        row.get('step_id'): row['request_coverage'] for row in execution_steps or ()
        if isinstance(row, dict) and isinstance(row.get('request_coverage'), dict)
    }


def final_answer_inputs(plan, execution_steps):
    """What a run's final answer was to read and what each came to, by the run's own records.

    A saved workflow's task takes these from the chat run that did its work, so its check and its
    lines know what was searched (from 1.0.405).
    """
    plan = plan if isinstance(plan, dict) else {}
    steps = [step for step in plan.get('steps') or () if isinstance(step, dict)]
    final_step = (plan.get('final_response') or {}).get('step_id')
    done = {
        row.get('step_id') for row in execution_steps or ()
        if isinstance(row, dict) and row.get('status') in ('completed', 'partial')
    }
    final = next((step for step in steps if step.get('step_id') == final_step), {})
    held = [
        name for name, value in (final.get('inputs') or {}).items()
        if isinstance(value, dict) and (value.get('binding') or {}).get('step_id') in done
    ]
    return answer_inputs(steps, final_step, _steps_coverage(execution_steps), held=held)


def answer_coverage_note(plan, execution_steps):
    """What was checked for a delivered answer, by the server's records of it (from 1.0.405).

    One line for each search or read the answer was to use that returned nothing, was not made or
    failed, and for each source that states how current its data is. Deterministic, model-free.
    """
    plan = plan if isinstance(plan, dict) else {}
    coverage = _steps_coverage(execution_steps)
    final_step = (plan.get('final_response') or {}).get('step_id')
    read = answer_inputs(plan.get('steps'), final_step, coverage)
    return coverage_note([record for entry in read for record in entry['requests']])


def local_time_piece(moment, zone):
    """``moment``, an ISO time, as the local date, weekday and time in ``zone``; {} when unreadable."""
    try:
        started = datetime.fromisoformat(moment.replace("Z", "+00:00"))
        local_zone = ZoneInfo(zone)
    except (AttributeError, TypeError, ValueError, OSError, KeyError):
        return {}
    local = (started if started.tzinfo else started.replace(tzinfo=timezone.utc)).astimezone(local_zone)
    return {
        "local_date": local.date().isoformat(), "weekday": local.strftime("%A"),
        "local_time": local.strftime("%H:%M"), "time_zone": zone,
    }
