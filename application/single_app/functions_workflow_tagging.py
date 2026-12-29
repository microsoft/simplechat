# functions_workflow_tagging.py
"""One run of a workflow task that tags documents.

The sequence is fixed, so nothing plans it:

1. Choose the documents after the place the task got to, oldest first, up to the run's limit. Documents
   that an earlier run could not finish come first, and take at most half of the run while others wait.
2. Read each one and ask the model which of the task's tags apply. The code checks the answer. One that
   can't be used goes back to the model once, with what was wrong.
3. Add the tags. Nothing is ever removed.

Documents are worked through in batches. Each batch is one checkpoint, and each document's outcome is
saved as soon as it is known, so a run that is interrupted doesn't ask the model about it again. After a
batch the task's place moves past it, so a later failure doesn't send the next run back.

Before each batch the run checks that the person it runs as may still tag documents here and that the
workspace can still be changed. If not, it stops there.

``TaggingServices`` holds everything that reaches a model, a document or the workflow engine.
"""

import logging
import time
from dataclasses import dataclass
from typing import Callable

from functions_appinsights import log_event
from functions_workflow_tagging_policy import (
    BLOCKED_MESSAGES, BLOCKED_NO_TAGS, FAIL_MESSAGES, FAILED, OUTCOMES, SKIP_MESSAGES, SKIPPED, TAGGED, UNCHANGED,
    correction_messages, document_messages, read_answer, tag_handles, answer_schema,
)

DOCUMENTS_PER_BATCH = 25
# A document that fails is tried in this many runs, and then left for a person.
RUNS_PER_DOCUMENT = 3
# One that can't be read yet is looked at in this many runs.
LOOKS_PER_DOCUMENT = 30
# Skipped for a reason that can pass: it is looked at again.
SKIPPED_FOR_NOW = ('still_processing', 'not_available')
# The most unfinished documents a task remembers.
UNFINISHED_KEPT = 500
# After this many documents in a row without an answer, the model is taken to be down.
MODEL_FAILURES_IN_A_ROW = 3
RUN_MINUTES = 30
DOCUMENTS_IN_REPLY = 100

STOPPED_TIME = 'time'
STOPPED_MODEL = 'model_unavailable'


class TaggingBlocked(RuntimeError):
    """The run can't start or go on, for a reason in ``BLOCKED_MESSAGES``."""

    def __init__(self, code):
        super().__init__(BLOCKED_MESSAGES[code])
        self.code = code
        self.public_message = BLOCKED_MESSAGES[code]


class DocumentSkipped(Exception):
    """The document can't be tagged, for a reason in ``SKIP_MESSAGES``."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class DocumentFailed(Exception):
    """The document could not be finished, for a reason in ``FAIL_MESSAGES``."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class ModelUnavailable(Exception):
    """The model gave no answer."""


@dataclass(frozen=True)
class TaggingServices:
    """What a run needs from outside. The workflow runner supplies it."""

    unit: Callable  # unit(key, operation, inputs): run once, and return the saved value after a restart
    check: Callable  # check(): raise when the run was cancelled or another worker owns it
    refusal: Callable  # refusal(): why this run may not tag here now, or None
    existing_tags: Callable  # existing_tags(names): those of ``names`` the workspace has
    select: Callable  # select(limit): {'documents': [{'id', 'time', 'file_name'}], 'window', 'mark'}
    stored_mark: Callable  # stored_mark(): the task's mark as it is saved now, or None
    save_mark: Callable  # save_mark(mark)
    read: Callable  # read(document_id): what the model sees of it. Raises DocumentSkipped or DocumentFailed
    complete: Callable  # complete(messages, schema): (reply, usage). Raises ModelUnavailable
    add_tags: Callable  # add_tags(document_id, tags, why): the tags that were added. Raises as ``read`` does
    saved_outcome: Callable  # saved_outcome(document_id): this run's finished outcome for it, or None
    save_outcome: Callable  # save_outcome(outcome)


def _retries(mark, wanted):
    """Documents an earlier run didn't finish, as ``{id: [times failed, times skipped]}``.

    Another pass over the workspace starts without them.
    """
    if not isinstance(mark, dict) or mark.get('selection_digest') != wanted.get('selection_digest'):
        return {}
    retry = mark.get('retry')
    return {
        document_id: list(tried) for document_id, tried in (retry if isinstance(retry, dict) else {}).items()
        if isinstance(tried, (list, tuple)) and len(tried) == 2 and all(type(count) is int for count in tried)
        and _tried_again(tried)
    }


def _tried_again(tried):
    return tried[0] < RUNS_PER_DOCUMENT and tried[1] < LOOKS_PER_DOCUMENT


def _decide(complete, check, tagging, handles, document, usage):
    """The checked answer about one document."""
    schema = answer_schema(handles)
    messages = document_messages(tagging, handles, document)
    for attempt in range(2):
        reply, used = complete(messages, schema)
        check()
        usage.append(used)
        answer, findings = read_answer(reply, handles, tagging['max_tags_per_document'])
        if answer is not None:
            return answer
        if not attempt:
            messages = correction_messages(messages, reply, findings)
    log_event('[WORKFLOW_TAGGING] An answer could not be used', extra={
        'finding_codes': ','.join(finding['code'] for finding in findings),
    }, level=logging.WARNING)
    raise DocumentFailed('answer_not_usable')


def _tag_one(services, tagging, handles, item, usage):
    """Read, ask, check and add for one document. Returns its outcome."""
    outcome = {'document_id': item['id'], 'file_name': item.get('file_name') or '', 'tags': [], 'why': '', 'code': None}
    try:
        document = services.read(item['id'])
        outcome['file_name'] = document.get('file_name') or outcome['file_name']
        answer = _decide(services.complete, services.check, tagging, handles, document, usage)
        added = services.add_tags(item['id'], answer['tags'], answer['why']) if answer['tags'] else []
    except DocumentSkipped as skipped:
        return {**outcome, 'state': SKIPPED, 'code': skipped.code, 'tried': [item['tried'][0], item['tried'][1] + 1]}
    except DocumentFailed as failed:
        return {**outcome, 'state': FAILED, 'code': failed.code, 'tried': [item['tried'][0] + 1, item['tried'][1]]}
    except ModelUnavailable:
        return {**outcome, 'state': FAILED, 'code': 'model_unavailable', 'tried': [item['tried'][0] + 1, item['tried'][1]]}
    return {**outcome, 'state': TAGGED if added else UNCHANGED, 'tags': added, 'why': answer['why']}


def try_document(tagging, document_id, *, tags, read, complete):
    """What the task would do with one document, for its author. Asks the model as a run does and saves nothing."""
    if not tags:
        raise TaggingBlocked(BLOCKED_NO_TAGS)
    tried = {'document_id': document_id, 'file_name': '', 'state': UNCHANGED, 'tags': [], 'why': '', 'code': None, 'message': ''}
    try:
        document = read(document_id)
        tried['file_name'] = document['file_name']
        answer = _decide(complete, lambda: None, tagging, tag_handles(tags), document, [])
    except (DocumentSkipped, DocumentFailed) as problem:
        state = SKIPPED if isinstance(problem, DocumentSkipped) else FAILED
        return {**tried, 'state': state, 'code': problem.code, 'message': {**SKIP_MESSAGES, **FAIL_MESSAGES}[problem.code]}
    except ModelUnavailable:
        return {**tried, 'state': FAILED, 'code': 'model_unavailable', 'message': FAIL_MESSAGES['model_unavailable']}
    new = [tag for tag in answer['tags'] if tag not in document['tags_it_already_has']]
    return {
        **tried, 'state': TAGGED if new else UNCHANGED, 'tags': new, 'why': answer['why'],
        'already_has': [tag for tag in answer['tags'] if tag not in new],
    }


def retry_given_up(mark, outcomes):
    """``(mark, count)`` with the documents a run gave up on to be tried again, as if they never had been."""
    given_up = [
        outcome['document_id'] for outcome in outcomes
        if outcome['state'] == FAILED and outcome['tried'][0] >= RUNS_PER_DOCUMENT
    ]
    retry = {**{identity: [0, 0] for identity in given_up}, **{
        identity: tried for identity, tried in (mark.get('retry') or {}).items()
        if identity not in given_up or tried[0] < RUNS_PER_DOCUMENT
    }}
    return {**mark, 'retry': dict(list(retry.items())[:UNFINISHED_KEPT])}, len(given_up)


def _batch(services, tagging, handles, items):
    """The outcomes of one batch. It ends early when the model stopped answering."""
    outcomes, usage, silent = [], [], 0
    for item in items:
        services.check()
        outcome = services.saved_outcome(item['id'])
        if outcome is None:
            outcome = _tag_one(services, tagging, handles, item, usage)
            if outcome['code'] != 'model_unavailable':
                services.save_outcome(outcome)
        outcomes.append(outcome)
        silent = silent + 1 if outcome['code'] == 'model_unavailable' else 0
        if silent >= MODEL_FAILURES_IN_A_ROW:
            # It says nothing about these documents, so they stay to be read and don't count as tried.
            outcomes = outcomes[:-silent]
            break
    else:
        silent = 0
    for outcome in outcomes:
        if outcome['code'] == 'model_unavailable':
            services.save_outcome(outcome)
    return {
        # The reasons are on each document's own record. Here they would make the checkpoint large.
        'outcomes': [{name: value for name, value in outcome.items() if name != 'why'} for outcome in outcomes],
        'model_down': bool(silent), 'usage': _add_usage(usage),
    }


def _add_usage(values):
    names = ('prompt_tokens', 'completion_tokens', 'total_tokens')
    return {name: sum(int((value or {}).get(name) or 0) for value in values) for name in names}


def _mark_after(selected, retry, last=None):
    """The task's place after ``last``, or after everything the run selected."""
    mark = {name: value for name, value in selected['mark'].items() if name not in ('retry', 'blocked')}
    if last is not None:
        mark.update(timestamp=last['time'], document_id=last['id'])
    if retry:
        mark['retry'] = dict(list(retry.items())[:UNFINISHED_KEPT])
    return mark


def run_tagging_task(services, tagging, *, limit, now=time.monotonic):
    """Carry out one run. Returns what it did. Raises ``TaggingBlocked`` when it may not tag here."""
    ends_at = now() + RUN_MINUTES * 60

    def require_allowed():
        code = services.refusal()
        if code:
            raise TaggingBlocked(code)

    require_allowed()

    def plan():
        found, stored = services.select(limit), services.stored_mark()
        retry = _retries(stored, found['mark'])
        chosen = {document['id'] for document in found['documents']}
        waiting = [identity for identity in retry if identity not in chosen]
        again = max(limit - len(found['documents']), limit // 2)
        documents = found['documents'][:limit - len(waiting[:again])]
        tags = services.existing_tags(tagging['tags'])
        return {
            'retry': {identity: retry[identity] for identity in waiting[:again]},
            'not_retried': {identity: retry[identity] for identity in waiting[again:]},
            # Where the task is now. It is kept while only documents from earlier runs are done.
            'place': {'time': stored['timestamp'], 'id': stored['document_id']} if retry else None,
            'documents': documents, 'left': len(found['documents']) - len(documents),
            'window': found['window'], 'mark': found['mark'], 'tags': tags,
        }

    chosen = services.unit('tagging-plan', plan, {})
    if (chosen['retry'] or chosen['documents']) and not chosen['tags']:
        raise TaggingBlocked(BLOCKED_NO_TAGS)
    handles = tag_handles(chosen['tags'])
    items = [
        *({'id': identity, 'tried': tried} for identity, tried in chosen['retry'].items()),
        *({**document, 'tried': [0, 0]} for document in chosen['documents']),
    ]
    retry = dict(chosen['not_retried'])
    pending = dict(chosen['retry'])
    outcomes, usage, stopped_by, position = [], [], None, chosen['place']
    for start in range(0, len(items), DOCUMENTS_PER_BATCH):
        services.check()
        if start:
            require_allowed()
            if now() >= ends_at:
                stopped_by = STOPPED_TIME
                break
        batch = items[start:start + DOCUMENTS_PER_BATCH]
        done = services.unit(
            f'tagging-batch:{start // DOCUMENTS_PER_BATCH}', lambda batch=batch: _batch(services, tagging, handles, batch),
            {'documents': [item['id'] for item in batch]},
        )
        outcomes.extend(done['outcomes'])
        usage.append(done['usage'])
        for item, outcome in zip(batch, done['outcomes']):
            pending.pop(item['id'], None)
            # One the task gives up on isn't kept, so a later run with nothing new ends before it starts.
            if (outcome['state'] == FAILED or outcome['code'] in SKIPPED_FOR_NOW) and _tried_again(outcome['tried']):
                retry[item['id']] = outcome['tried']
            if 'time' in item:
                position = item
        if done['model_down']:
            stopped_by = STOPPED_MODEL
        everything = len(outcomes) == len(items) and not chosen['left']
        if everything or position is not None:
            services.save_mark(_mark_after(chosen, {**pending, **retry}, None if everything else position))
        if stopped_by:
            break
    if stopped_by == STOPPED_MODEL and not outcomes:
        raise ModelUnavailable('The model did not answer.')
    finished = len(outcomes) == len(items) and not chosen['left']
    mark = (
        _mark_after(chosen, {**pending, **retry}, None if finished else position) if finished or position is not None
        else None
    )
    return {**_summary(chosen, items, outcomes, stopped_by), 'mark': mark, 'usage': _add_usage(usage), 'outcomes': outcomes}


def _summary(chosen, items, outcomes, stopped_by):
    window = chosen['window']
    counts = {state: sum(outcome['state'] == state for outcome in outcomes) for state in OUTCOMES}
    by_tag = {}
    for outcome in outcomes:
        for tag in outcome['tags']:
            by_tag[tag] = by_tag.get(tag, 0) + 1
    codes = {}
    for outcome in outcomes:
        if outcome['code']:
            codes[outcome['code']] = codes.get(outcome['code'], 0) + 1
    return {
        'matched': len(outcomes), **counts,
        'tags_added': sum(by_tag.values()), 'by_tag': by_tag, 'codes': codes,
        'given_up': sum(outcome['state'] == FAILED and outcome['tried'][0] >= RUNS_PER_DOCUMENT for outcome in outcomes),
        'waiting': len(items) - len(outcomes) + chosen['left'] + (window.get('remaining') or 0),
        'waiting_exact': bool(window.get('remaining_exact', True)),
        'runs_per_document': RUNS_PER_DOCUMENT, 'passed_over': window.get('passed_over') or 0, 'stopped_by': stopped_by, 'window': window,
    }


def _documents(count):
    return '1 document' if count == 1 else f'{count:,} documents'


def tagging_reply(result):
    """What the task answers: the numbers in words, then the documents."""
    if not result['matched'] and not result['stopped_by']:
        return 'There were no new documents to tag.'
    parts = [
        f'tagged {result[TAGGED]:,}' if result[TAGGED] else '',
        f'added no tags to {result[UNCHANGED]:,}' if result[UNCHANGED] else '',
        f'skipped {result[SKIPPED]:,}' if result[SKIPPED] else '',
        f'failed on {result[FAILED]:,}' if result[FAILED] else '',
    ]
    parts = [part for part in parts if part]
    lines = [
        f'This run read {_documents(result["matched"])}.'
        + (f' It {", ".join(parts[:-1]) + " and " + parts[-1] if parts[1:] else parts[0]}.' if parts else ''),
    ]
    if result['stopped_by'] == STOPPED_MODEL:
        lines.append('It stopped because the model stopped answering. The next run will continue from there.')
    elif result['waiting']:
        count = f'{"" if result["waiting_exact"] else "At least "}{_documents(result["waiting"])}'
        lines.append(f'{count} {"is" if result["waiting"] == 1 else "are"} waiting for the next runs.')
    if result['given_up']:
        lines.append(
            f'{_documents(result["given_up"])} failed in {RUNS_PER_DOCUMENT} runs and won\'t be tried again on '
            f'{"its" if result["given_up"] == 1 else "their"} own.'
        )
    shown = [outcome for outcome in result['outcomes'] if outcome['state'] != UNCHANGED][:DOCUMENTS_IN_REPLY]
    if shown:
        lines.append('')
    for outcome in shown:
        name = outcome['file_name'] or 'A document'
        if outcome['state'] == TAGGED:
            lines.append(f'- {name}: {", ".join(outcome["tags"])}')
        else:
            message = {**SKIP_MESSAGES, **FAIL_MESSAGES}[outcome['code']]
            lines.append(f'- {name}: {"skipped" if outcome["state"] == SKIPPED else "failed"}. {message}')
    listed = sum(outcome['state'] != UNCHANGED for outcome in result['outcomes'])
    if listed > len(shown):
        lines.append(f'- And {_documents(listed - len(shown))} more. The run\'s documents list shows them all.')
    return '\n'.join(lines)
