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
follows in the attempt, with the existing delivered-with-gaps path: the step completes, the
files that depend on it are made, and the reply's note says what the check could not confirm. The check's state is
marked with ``FINAL_ATTEMPT_KEY``; ``answer_deliverable_with_gaps`` reads that mark. A broken
format still withholds the answer, because the files cannot be made from it. From 1.0.273 the
rule, its mark and its note are shared with a saved workflow's tasks (``functions_answer_delivery``);
this module holds what is the turn's own: which attempt is its last, and the ledger's recheck.

Version: 1.0.273
Implemented in: 1.0.85
"""

import logging

from functions_answer_delivery import last_attempt_delivers, mark_last_attempt
from functions_appinsights import log_event, workflow_log_context
from functions_orchestration_progress import round_limit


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
        getattr(context, 'final_attempt', False) is not True or not last_attempt_delivers(state)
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
    mark_last_attempt(state, report)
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

