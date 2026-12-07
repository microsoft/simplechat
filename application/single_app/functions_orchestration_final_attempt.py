# functions_orchestration_final_attempt.py

"""
The turn's last attempt delivers its best answer when only the answer's check failed.

An answer step whose check does not pass fails the step, and the files that depend on the
answer are not made. The server then starts another attempt, up to the round limit. Before
1.0.85 an attempt with no attempt after it failed the same way, and the turn ended with no
answer at all: in test run 18A two turns failed their check three times each and the person
got nothing, while the run before had answered both.

From 1.0.85 the turn's last attempt is known before its steps run (``attempt_is_final``),
from typed state only: the round limit and the attempt's index. On that attempt an answer
whose check did not pass is delivered when its format rules passed and no recheck of it
follows in the attempt, with the existing delivered-with-gaps path: the step completes, the files that depend on it
are made, and the reply's note says what the check could not confirm. The check's state is
marked with ``FINAL_ATTEMPT_KEY``; ``answer_deliverable_with_gaps`` reads that mark. A broken
format still withholds the answer, because the files cannot be made from it.

Version: 1.0.85
Implemented in: 1.0.85
"""

import logging

from functions_appinsights import log_event, workflow_log_context
from functions_orchestration_progress import round_limit
from functions_task_completeness import (
    FINAL_ATTEMPT_KEY, UNMET_NOTE_LINES, _NOTED_STATUSES, answer_deliverable_with_gaps, fails_content_check,
)

FINAL_ATTEMPT_NOTE_HEADING = "This answer was delivered without passing its final check:"
# What the note says for a verdict the delivered-with-gaps note does not list. Closed words:
# the check's own reason is its working and stays in the run details.
FINAL_ATTEMPT_STATUS_LINES = {
    "conflicting": "Some statements may differ from what the answer was written from.",
}
CHECK_UNFINISHED_LINE = "The final check of this answer could not be completed."
FINAL_ATTEMPT_NOTE_LINE_LIMIT = 8


def attempt_is_final(settings, *, attempt_index):
    """Whether no attempt of the turn will follow this one by itself.

    The server follows a failed attempt only until ``round_limit`` attempts have followed the
    first (``automatic_continuation``), so the attempt that reaches that limit is the turn's
    last. The same index marks it when the person starts the attempts by hand, as they do
    while the reactive loop is off. An earlier attempt is never the last: another may follow.
    """
    index = attempt_index if type(attempt_index) is int and attempt_index > 0 else 1
    return index - 1 >= round_limit(settings)


def deliver_on_final_attempt(state, report, context, step, *, retained=False):
    """Mark a check that did not pass so the turn's last attempt delivers its answer.

    ``state`` is the check's state and ``report`` its public report, both changed in place.
    Nothing changes unless the context says this is the last attempt and the check did not
    pass. Returns whether the mark changed the outcome: an answer the delivered-with-gaps rule
    alone would have withheld is now delivered. Only then are the state and report marked, so
    the reply's note adds what that rule does not list, and the change is logged in codes and
    counts.

    A composed answer whose failed check would still be checked once more in this attempt
    (the progress ledger's ``recheck_answer``) is not marked: the step fails as before and the
    recheck runs; the answer is delivered when nothing more follows. A retained final answer is
    never checked again, so ``retained`` skips that question.
    """
    if (
        getattr(context, 'final_attempt', False) is not True or not isinstance(state, dict)
        or state.get('status') not in ('incomplete', 'verification_unavailable')
        or answer_deliverable_with_gaps(state)
        or not answer_deliverable_with_gaps({**state, FINAL_ATTEMPT_KEY: True})
    ):
        return False
    ledger = getattr(context, 'progress_ledger', None)
    if not retained and callable(getattr(ledger, 'would_recover', None)) and ledger.would_recover(step, {
        'failure': {
            'code': 'completeness_incomplete' if state['status'] == 'incomplete' else 'completeness_unavailable',
        },
        # The observation the failed step would carry (adapter_compose), so the answer is the
        # ledger's own: a report without a preparation status admits no recheck.
        'observation': {'preparation_status': (report or {}).get('preparation_status')},
    }):
        return False
    state[FINAL_ATTEMPT_KEY] = True
    if isinstance(report, dict):
        report[FINAL_ATTEMPT_KEY] = True
    requirements = [item for item in state.get('requirements') or () if isinstance(item, dict)]
    log_event(
        '[ORCHESTRATION_EXECUTOR] Answer delivered on the turn\'s last attempt without passing its check.',
        level=logging.WARNING, extra={
            **workflow_log_context(
                run_id=getattr(context, 'run_id', None), conversation_id=getattr(context, 'conversation_id', None),
                turn_id=getattr(context, 'turn_id', None), step_id=(step or {}).get('step_id'),
            ),
            'stage': 'task_completeness', 'attempt_index': getattr(context, 'attempt_index', None),
            'check_status': state.get('status'), 'reason_code': state.get('reason_code'),
            'retained_final_answer': retained is True,
            **{
                f'requirement_{status}_count': sum(1 for item in requirements if item.get('status') == status)
                for status in ('missing', 'unsupported', 'conflicting', 'uncertain')
            },
        },
    )
    return True


def final_attempt_note(reports):
    """What the reply adds after an answer the turn's last attempt delivered, or ''.

    ``reports`` are public completeness reports of the turn's steps. Only a report marked by
    ``deliver_on_final_attempt`` counts. It lists what ``unmet_requirements_note`` does not: a
    check that could not finish, and each verdict outside the statuses that note lists. Each
    line is closed words, or the claim check's ``shown`` line, never the check's reasoning.
    """
    lines = []
    for report in reports or ():
        if (
            not isinstance(report, dict) or report.get(FINAL_ATTEMPT_KEY) is not True
            or report.get('delivered_with_gaps') is not True
        ):
            continue
        if report.get('status') == 'verification_unavailable' and CHECK_UNFINISHED_LINE not in lines:
            lines.append(CHECK_UNFINISHED_LINE)
        for item in report.get('requirements') or ():
            if (
                not isinstance(item, dict) or item.get('status') in ('satisfied', *_NOTED_STATUSES)
                or not fails_content_check(item)
            ):
                continue
            text = (
                (item.get('shown') if isinstance(item.get('shown'), str) else '')
                or FINAL_ATTEMPT_STATUS_LINES.get(item.get('status'))
                or UNMET_NOTE_LINES.get(item.get('id'))
                or ''
            )
            text = ' '.join(text.split()).replace('`', "'").replace('[', '(').replace(']', ')')[:400]
            if text and text not in lines:
                lines.append(text)
    if not lines:
        return ''
    return FINAL_ATTEMPT_NOTE_HEADING + '\n' + '\n'.join(f'- {line}' for line in lines[:FINAL_ATTEMPT_NOTE_LINE_LIMIT])
