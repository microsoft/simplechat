# functions_orchestration_turn_ledger.py
"""The turn ledger: the ordered record of what was done to answer one message.

Version: 0.261.501
Implemented in: 0.261.501

A turn is one message from the person and everything done to answer it: reading the request,
planning, every attempt at running the plan, and the answer. Each loop that corrects a model
kept its own count in its own place, so nothing could say what a turn had cost or what its
models had been told. This module is the one record, and the one place the correction rule is
applied.

- An entry holds server codes, counts, identifiers and digests. It holds no part of a
  message, a file, a plan or an answer.
- Entries are appended in order and never rewritten.
- Recording never fails a turn. An entry the vocabulary does not allow is left out and
  logged. A ledger that cannot be read or saved is logged, and the turn goes on with what
  this process holds in memory.
- An ``Exchange`` is one author's calls and corrections on one piece of work. It applies the
  rule of ``functions_orchestration_correction`` and records every call and every finding.
  A loop that resumes from a checkpoint keeps the exchange's state in that checkpoint; the
  ledger is the record, not the authority a resumed step depends on.

The ledger is saved only while ``enable_chat_orchestration_turn_ledger`` is set. Without it
the same code records into memory, so there is one path.

Design: section 7.3 of docs/explanation/features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md.
"""

import json
import logging
import re
import threading
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timezone

from azure.core import MatchConditions
from azure.core.exceptions import AzureError
from azure.cosmos import exceptions

from functions_appinsights import log_event, workflow_log_context
from functions_orchestration_correction import finding_identity, may_ask_again, record_finding

TURN_LEDGER_SETTING = 'enable_chat_orchestration_turn_ledger'
TURN_LEDGER_RECORD_TYPE = 'turn_ledger'
TURN_LEDGER_PREFIX = 'oledger_'
TURN_LEDGER_VERSION = 1
# A bound on one record, not an expectation. A turn that reaches it stops recording and says so.
TURN_LEDGER_MAX_ENTRIES = 600

PHASES = ('resolve', 'plan', 'attempt', 'step', 'answer')
AUTHORS = (
    'planner', 'resolver', 'program_author', 'action_model', 'agent', 'answer', 'checker', 'server',
)
KINDS = ('call', 'finding', 'observation', 'recovery', 'started', 'ended', 'budget')
# What an author was told. A finding refuses a reply; an observation lets it stand.
_TOLD_KINDS = ('finding', 'observation')

# What happened to a finding. Only the first sends it to its author.
FINDING_ASKED_AGAIN = 'asked_again'
FINDING_REPEATED = 'repeated'
FINDING_CEILING = 'ceiling'
FINDING_NOT_CORRECTABLE = 'not_correctable'
# The completed results a failed attempt's reply lists: one observation for each state.
COMPLETED_RESULTS_LISTED = 'completed_results_listed'

_LOG_PREFIX = '[ORCHESTRATION_LEDGER]'
_CODE = re.compile(r'[a-z][a-z0-9_]{0,79}')
_DIGEST = re.compile(r'[a-f0-9]{64}')
# ``approval_run_id`` and ``approval_mode``: the run whose approval an attempt runs under, and
# that approval's mode. An attempt the server started itself runs under the approval a person
# gave an earlier attempt, and records ``automatic_continuation`` (from 1.0.50).
_IDENTIFIER_FIELDS = (
    'run_id', 'step_id', 'capability_id', 'follows_run_id', 'producer_step_id', 'producer_capability_id',
    'approval_run_id',
    # The run of a result a step read, beside ``producer_step_id`` (from 1.0.230): an output
    # entry names every result it was made from, earlier turns' included.
    'producer_run_id',
)
_CODE_FIELDS = ('code', 'rule', 'outcome', 'recovery', 'approval_mode')
_COUNT_FIELDS = ('calls', 'reply_budget', 'attempt', 'round', 'round_limit', 'count', 'ceiling')
# ``detail``: whether what an author was told held more than the rule it broke.
# ``closer_look``: the finding went back with more of the place it names, because its author
# had been given it before or it held nothing to act on (from 1.0.161).
_FLAG_FIELDS = ('new', 'reused', 'detail', 'closer_look')
_ARTIFACT_FIELDS = {'kind', 'digest', 'key'}
_SYSTEM_FIELDS = ('_rid', '_self', '_etag', '_attachments', '_ts')


# Parts of a finding that say where it is or carry other things, not what was observed.
_NOT_AN_OBSERVATION = frozenset({'location', 'program', 'reviewed_program', 'also'})


def finding_has_detail(finding):
    """Whether what an author is told says more than which rule it broke.

    A finding made of codes and positions names a rule. One that also holds an observation
    (counts by name, the values there are, the paths that differ, the arguments refused)
    gives its author something to act on. Judged by shape, so it holds for every author's
    findings and for checks that do not exist yet. ``None`` for a finding that is text:
    its shape does not say.

    From 0.261.549. Until then a check that returned only a code was found one test run at
    a time, when a step ended on a finding its author had been told twice.
    """
    if not isinstance(finding, dict):
        return None
    return any(
        isinstance(value, (dict, list, tuple)) and len(value) > 0
        for name, value in finding.items() if name not in _NOT_AN_OBSERVATION
    )


def turn_ledger_enabled(settings):
    return (settings or {}).get(TURN_LEDGER_SETTING) is True


def turn_ledger_id(conversation_id, user_id, turn_id):
    if not conversation_id or not user_id or not turn_id:
        raise ValueError('Conversation, user, and turn IDs are required.')
    identity = json.dumps([conversation_id, user_id, turn_id], separators=(',', ':'))
    return f'{TURN_LEDGER_PREFIX}{uuid.uuid5(uuid.NAMESPACE_URL, identity).hex}'


def _fact_allowed(name, value):
    """Whether a value fits its field. ``None`` for a field the ledger does not define."""
    if name in _IDENTIFIER_FIELDS:
        return isinstance(value, str) and 0 < len(value) <= 128
    if name in _CODE_FIELDS:
        return isinstance(value, str) and _CODE.fullmatch(value) is not None
    if name == 'identity':
        return isinstance(value, str) and _DIGEST.fullmatch(value) is not None
    if name in _FLAG_FIELDS:
        return isinstance(value, bool)
    if name in _COUNT_FIELDS:
        return type(value) is int and 0 <= value <= 10_000_000
    if name == 'artifact':
        return (
            isinstance(value, dict) and set(value) <= _ARTIFACT_FIELDS
            and isinstance(value.get('kind'), str) and _CODE.fullmatch(value['kind']) is not None
            and isinstance(value.get('digest'), str) and _DIGEST.fullmatch(value['digest']) is not None
            and ('key' not in value or isinstance(value['key'], str) and 0 < len(value['key']) <= 256)
        )
    return None


def ledger_entry(phase, author, kind, *, strict=True, **facts):
    """One entry, checked against the closed vocabulary.

    That keeps content out by construction: a field is a server code, a count, an identifier,
    a flag or a digest, and nothing else fits. An unknown phase, author or kind raises
    ``ValueError``. So does a fact the vocabulary does not allow, unless ``strict`` is false:
    then the fact is left out and ``unrecorded`` counts it.
    """
    if phase not in PHASES or author not in AUTHORS or kind not in KINDS:
        raise ValueError('The ledger entry names an unknown phase, author or kind.')
    entry = {'phase': phase, 'author': author, 'kind': kind}
    unrecorded = 0
    for name, value in facts.items():
        if value is None or value == '':
            # No value. An empty code is how some records say "none", not a fact to record.
            continue
        allowed = _fact_allowed(name, value)
        if allowed is True:
            entry[name] = dict(value) if name == 'artifact' else value
        elif strict:
            raise ValueError(
                'The ledger entry has a field the ledger does not define.' if allowed is None
                else 'The ledger entry has a value its field does not allow.'
            )
        else:
            unrecorded += 1
    if unrecorded:
        entry['unrecorded'] = unrecorded
    return entry


def _now():
    return datetime.now(timezone.utc).isoformat()


def _own(record, conversation_id, user_id, turn_id):
    return (
        isinstance(record, dict)
        and record.get('record_type') == TURN_LEDGER_RECORD_TYPE
        and record.get('conversation_id') == conversation_id
        and record.get('user_id') == user_id
        and record.get('turn_id') == turn_id
        and isinstance(record.get('entries'), list)
    )


class TurnLedger:
    """One turn's entries, in the order they happened.

    With no container the ledger lives in this process only. That is what a caller with no
    storage, a deployment with the setting off, or a ledger whose record could not be opened
    is left with.
    """

    def __init__(self, conversation_id=None, user_id=None, turn_id=None, *, container=None):
        self.conversation_id, self.user_id, self.turn_id = conversation_id, user_id, turn_id
        self.container = container if conversation_id and user_id and turn_id else None
        self.item_id = turn_ledger_id(conversation_id, user_id, turn_id) if self.container is not None else None
        self.truncated = False
        self._entries = []
        self._saved_count = 0
        self._record = None
        self._lock = threading.RLock()

    @classmethod
    def open(cls, conversation_id, user_id, turn_id, *, container=None):
        """The turn's ledger: its saved record when there is one, a new one otherwise."""
        ledger = cls(conversation_id, user_id, turn_id, container=container)
        if ledger.container is not None:
            ledger._open()
        return ledger

    @property
    def saved(self):
        """Whether this ledger is kept in the store, not only in this process."""
        return self.container is not None and self._record is not None

    # --- storage ---------------------------------------------------------------------

    def _log_storage(self, message, error=None, **facts):
        log_event(
            f'{_LOG_PREFIX} {message}',
            level=logging.WARNING,
            extra={
                **workflow_log_context(conversation_id=self.conversation_id, turn_id=self.turn_id),
                'stage': 'turn_ledger', 'entry_count': len(self._entries),
                'error_type': type(error).__name__ if error is not None else None, **facts,
            },
        )

    def _adopt(self, record):
        """Take a saved record as this ledger's. False when it is not this turn's own."""
        if not _own(record, self.conversation_id, self.user_id, self.turn_id):
            self.container = None
            self._log_storage('A saved turn ledger did not belong to its turn and is not used.')
            return False
        self._record = record
        self.truncated = record.get('truncated') is True
        return True

    def _open(self):
        try:
            try:
                record = self.container.read_item(item=self.item_id, partition_key=self.conversation_id)
            except exceptions.CosmosResourceNotFoundError:
                now = _now()
                try:
                    record = self.container.create_item(body={
                        'id': self.item_id, 'record_type': TURN_LEDGER_RECORD_TYPE,
                        'version': TURN_LEDGER_VERSION, 'conversation_id': self.conversation_id,
                        'user_id': self.user_id, 'turn_id': self.turn_id, 'entries': [],
                        'created_at': now, 'updated_at': now,
                    })
                except exceptions.CosmosResourceExistsError:
                    # Another request of the same turn created it first.
                    record = self.container.read_item(item=self.item_id, partition_key=self.conversation_id)
            if self._adopt(record):
                self._entries = [deepcopy(entry) for entry in record['entries'] if isinstance(entry, dict)]
                self._saved_count = len(self._entries)
        except AzureError as error:
            self.container = None
            self._log_storage('The turn ledger could not be opened. Recording in memory only.', error)

    def _body(self):
        body = {key: value for key, value in self._record.items() if key not in _SYSTEM_FIELDS}
        body.update(entries=deepcopy(self._entries), updated_at=_now())
        if self.truncated:
            body['truncated'] = True
        return body

    def _save(self):
        """Write the whole record under its ETag. A newer saved record is merged once."""
        if self.container is None or self._record is None:
            return False
        try:
            for _try in range(2):
                try:
                    self._record = self.container.replace_item(
                        item=self.item_id, body=self._body(), etag=self._record.get('_etag'),
                        match_condition=MatchConditions.IfNotModified,
                    )
                    self._saved_count = len(self._entries)
                    return True
                except exceptions.CosmosHttpResponseError as conflict:
                    if conflict.status_code != 412:
                        raise
                    # Another writer of this turn saved first. Its entries come first, then
                    # the ones only this process holds, and the record is written again.
                    newer = self.container.read_item(item=self.item_id, partition_key=self.conversation_id)
                    if not self._adopt(newer):
                        return False
                    unsaved = self._entries[self._saved_count:]
                    saved = [deepcopy(entry) for entry in newer['entries'] if isinstance(entry, dict)]
                    self._entries = saved + [
                        {**entry, 'seq': len(saved) + position}
                        for position, entry in enumerate(unsaved, 1)
                    ]
                    self._saved_count = len(saved)
            self._log_storage('The turn ledger changed twice while it was being saved.')
        except AzureError as error:
            self._log_storage('The turn ledger could not be saved. The entry is kept in memory.', error)
        return False

    # --- recording -------------------------------------------------------------------

    def append(self, phase, author, kind, **facts):
        """Record one entry. Returns it, or ``None`` when nothing was recorded.

        Never raises: a turn is not failed by its own record. An entry outside the vocabulary
        is logged and left out, and so is every entry after the ledger is full.
        """
        try:
            entry = ledger_entry(phase, author, kind, strict=False, **facts)
        except ValueError as error:
            self._log_storage('An entry outside the ledger vocabulary was not recorded.', error)
            return None
        if entry.get('unrecorded'):
            self._log_storage(
                'A ledger entry was recorded without a fact its field does not allow.',
                ledger_phase=phase, ledger_author=author, ledger_kind=kind,
                unrecorded=entry['unrecorded'],
            )
        with self._lock:
            if len(self._entries) >= TURN_LEDGER_MAX_ENTRIES:
                if not self.truncated:
                    self.truncated = True
                    self._log_storage('The turn ledger is full. No further entry is recorded.')
                    self._save()
                return None
            entry.update(seq=len(self._entries) + 1, at=_now())
            self._entries.append(entry)
            self._save()
            # Read back from the list: a merge with another writer's entries moves its place.
            return dict(self._entries[-1])

    def exchange(self, phase, author, ceiling, **where):
        """One author's calls and corrections on one piece of work in this turn."""
        return Exchange(self, phase, author, ceiling, **where)

    # --- reading ---------------------------------------------------------------------

    def entries(self, *, kind=None, run_id=None):
        with self._lock:
            return [
                dict(entry) for entry in self._entries
                if (kind is None or entry['kind'] == kind) and (run_id is None or entry.get('run_id') == run_id)
            ]

    def calls(self, author=None):
        with self._lock:
            return sum(
                1 for entry in self._entries
                if entry['kind'] == 'call' and (author is None or entry['author'] == author)
            )

    def summary(self):
        """Counts for one telemetry record. Codes and numbers only."""
        with self._lock:
            entries = [dict(entry) for entry in self._entries]
        # An entry with an ``artifact`` records an output a step made (from 1.0.230); no
        # author was told it.
        told = [entry for entry in entries if entry['kind'] in _TOLD_KINDS and 'artifact' not in entry]
        by_author = {}
        for entry in entries:
            if entry['kind'] == 'call':
                by_author[entry['author']] = by_author.get(entry['author'], 0) + 1
        steps = [entry for entry in entries if entry['kind'] == 'ended' and entry['phase'] == 'step']
        attempts = [entry for entry in entries if entry['kind'] == 'ended' and entry['phase'] == 'attempt']
        corrected = {
            (entry.get('run_id'), entry.get('step_id')) for entry in entries
            if (entry['kind'] in _TOLD_KINDS and entry.get('outcome') == FINDING_ASKED_AGAIN)
            or (entry['kind'] == 'recovery' and entry.get('outcome') == 'applied')
        }
        return {
            'entry_count': len(entries), 'call_count': sum(by_author.values()),
            **{f'{author}_call_count': count for author, count in sorted(by_author.items())},
            # Every model request made inside a step, which includes its correction calls.
            'step_request_count': sum(entry.get('calls', 0) for entry in steps),
            'finding_count': sum(1 for entry in told if entry['kind'] == 'finding'),
            'observation_count': sum(1 for entry in told if entry['kind'] == 'observation'),
            'new_finding_count': sum(1 for entry in told if entry.get('new') is True),
            'repeated_finding_count': sum(1 for entry in told if entry.get('new') is False),
            'asked_again_count': sum(1 for entry in told if entry.get('outcome') == FINDING_ASKED_AGAIN),
            'ceiling_count': sum(1 for entry in told if entry.get('outcome') == FINDING_CEILING),
            # Findings that went back with a closer look at the place they name (from 1.0.161).
            'closer_look_count': sum(1 for entry in told if entry.get('closer_look') is True),
            # Findings that named a rule and held nothing to act on, and failed steps whose
            # author was never asked again: where the loop had nothing to work with.
            'finding_without_detail_count': sum(
                1 for entry in told if entry['kind'] == 'finding' and entry.get('detail') is False
            ),
            'failed_step_without_correction_count': sum(
                1 for entry in steps
                if entry.get('outcome') == 'failed' and entry.get('code') != 'dependency_unavailable'
                and (entry.get('run_id'), entry.get('step_id')) not in corrected
            ),
            'output_count': sum(1 for entry in entries if entry.get('code') == 'output_made'),
            'attempt_count': sum(
                1 for entry in entries if entry['kind'] == 'started' and entry['phase'] == 'attempt'
            ),
            'step_count': len(steps),
            'failed_step_count': sum(1 for entry in steps if entry.get('outcome') == 'failed'),
            # A recovery is entered when it is applied and again when it settles.
            'recovery_count': sum(
                1 for entry in entries if entry['kind'] == 'recovery' and entry.get('outcome') == 'applied'
            ),
            'recovered_count': sum(
                1 for entry in entries if entry['kind'] == 'recovery' and entry.get('outcome') == 'recovered'
            ),
            # A turn that ended failed, and the completed results its last reply lists, by state
            # (from 1.0.255).
            **{
                f'ended_failed_results_{state}_count': sum(
                    entry.get('count', 0) for entry in entries
                    if entry.get('code') == COMPLETED_RESULTS_LISTED and entry.get('outcome') == state
                    and attempts and entry.get('run_id') == attempts[-1].get('run_id')
                ) for state in ('shown', 'withheld', 'not_readable')
            },
            'last_attempt_outcome': attempts[-1].get('outcome') if attempts else None,
            'last_attempt_code': attempts[-1].get('code') if attempts else None,
            'ledger_truncated': self.truncated, 'ledger_saved': self._saved_count == len(entries),
        }

    def log_summary(self, outcome=None):
        """One record for the turn so far: what it cost and what its models were told."""
        log_event(
            f'{_LOG_PREFIX} Turn recorded.',
            extra={
                **workflow_log_context(conversation_id=self.conversation_id, turn_id=self.turn_id),
                'stage': 'turn_ledger', **self.summary(),
                **({'turn_outcome': outcome} if isinstance(outcome, str) and _CODE.fullmatch(outcome) else {}),
                # Whether the turn had ended when this was written (from 0.261.554). A turn that
                # paused for a file is recorded while it waits; the scheduler's record of the run
                # says how it ended.
                **({'turn_final': outcome not in ('waiting', 'running', 'pending')}
                   if isinstance(outcome, str) else {}),
            },
        )


def _log_finding_without_detail(ledger, author, code, rule, new):
    """One record for each finding that named a rule and held nothing to act on.

    Codes only. Grouped by author, code and rule over a run, these are the checks whose
    findings need an observation added, before a step ends on one of them.
    """
    log_event(
        f'{_LOG_PREFIX} A finding was returned without detail.', level=logging.WARNING,
        extra={
            **workflow_log_context(
                conversation_id=getattr(ledger, 'conversation_id', None), turn_id=getattr(ledger, 'turn_id', None),
            ),
            'stage': 'turn_ledger', 'ledger_author': author,
            'finding_code': code if isinstance(code, str) else None,
            'finding_rule': rule if isinstance(rule, str) else None,
            'finding_new': new if isinstance(new, bool) else None,
        },
    )


class Exchange:
    """One author's calls and corrections on one piece of work: where the correction rule applies.

    The author is asked again only while what it is told is new to this exchange, and never
    past ``ceiling`` calls. ``calls`` and ``given`` restore an exchange a checkpoint saved, and
    ``state()`` is what a checkpoint keeps.
    """

    def __init__(self, ledger, phase, author, ceiling, *, calls=0, given=(), **where):
        self.ledger = ledger if isinstance(ledger, TurnLedger) else TurnLedger()
        self.phase, self.author, self.ceiling = phase, author, ceiling
        self.calls = calls if type(calls) is int and calls > 0 else 0
        self.given = [value for value in given or () if isinstance(value, str)]
        self.where = {name: value for name, value in where.items() if value is not None}

    def call(self, *, calls=None, reply_budget=None):
        """Record one call to the author. ``calls`` is the count a checkpoint already holds."""
        self.calls = calls if type(calls) is int and calls > 0 else self.calls + 1
        self.ledger.append(
            self.phase, self.author, 'call', attempt=self.calls, ceiling=self.ceiling,
            reply_budget=reply_budget, **self.where,
        )
        return self.calls

    def finding(
        self, finding, *, code=None, rule=None, kind='finding', correctable=True, identity=None, detail=None,
        closer_look=None,
    ):
        """Enter what the author would be told. Returns ``(new, again)``.

        ``new`` says whether this exchange had not been given it. ``again`` says whether the
        author is asked again: only for something new, only below the ceiling, and only when
        the finding is one its author can act on. ``closer_look`` records that the finding
        was entered with more of the place it names.
        """
        identity = identity or finding_identity(finding)
        new = record_finding(self.given, identity)
        again = correctable is True and may_ask_again(self.calls, self.ceiling, new)
        detail = finding_has_detail(finding) if detail is None else bool(detail)
        if kind == 'finding' and detail is False:
            _log_finding_without_detail(self.ledger, self.author, code, rule, new)
        self.ledger.append(
            self.phase, self.author, kind, identity=identity, new=new, code=code, rule=rule,
            attempt=self.calls, ceiling=self.ceiling, detail=detail if kind == 'finding' else None,
            closer_look=True if closer_look is True else None,
            outcome=(
                FINDING_ASKED_AGAIN if again else FINDING_NOT_CORRECTABLE if correctable is not True
                else FINDING_CEILING if new else FINDING_REPEATED
            ),
            **self.where,
        )
        return new, again

    def told(self, finding, **facts):
        """Enter a finding. Returns whether its author is asked again."""
        return self.finding(finding, **facts)[1]

    def carried(self, finding, *, code=None, rule=None, identity=None):
        """A finding from earlier in the turn that this exchange's first message already holds."""
        identity = identity or finding_identity(finding)
        if record_finding(self.given, identity):
            self.ledger.append(
                self.phase, self.author, 'observation', identity=identity, new=False, code=code, rule=rule,
                outcome='carried', **self.where,
            )
        return identity

    def state(self):
        return {'calls': self.calls, 'given': list(self.given)}


# The ledger of the attempt running in this context, and where in it the work is: its run
# and, while a step runs, that step. Code deep inside a step records through it.
_scope = ContextVar('orchestration_turn_ledger_scope', default=None)


def bind_ledger_scope(ledger, **where):
    """Make ``ledger`` the one this context records in. Returns the scope's place, to update."""
    place = {name: value for name, value in where.items() if value is not None}
    _scope.set((ledger, place))
    return place


@contextmanager
def ledger_scope(ledger, **where):
    """``bind_ledger_scope`` for a block, restoring what the context held before it."""
    token = _scope.set((ledger, {name: value for name, value in where.items() if value is not None}))
    try:
        yield ledger
    finally:
        _scope.reset(token)


def current_ledger():
    """``(ledger, place)`` of the work running in this context.

    With no scope bound it is a ledger in memory and no place, so a caller records the
    same way whether or not anything keeps the record.
    """
    scope = _scope.get()
    if scope is None:
        return TurnLedger(), {}
    return scope[0], dict(scope[1])


def record_in_step(context, author, kind, finding=None, **facts):
    """Record an entry from inside a running step, at the place its executor bound.

    ``finding`` is what an author is told. Only its identity is recorded.
    """
    place = getattr(context, 'ledger_place', None)
    if finding is not None:
        facts.setdefault('identity', finding_identity(finding))
    if kind == 'finding' and facts.get('detail') is None and finding is not None:
        facts['detail'] = finding_has_detail(finding)
    if kind == 'finding' and facts.get('detail') is False:
        _log_finding_without_detail(
            ledger_of(context), author, facts.get('code'), facts.get('rule'), facts.get('new'),
        )
    return ledger_of(context).append(
        'step', author, kind, **{**(place if isinstance(place, dict) else {}), **facts},
    )


def ledger_of(holder):
    """The turn ledger a run context carries, or one in memory for a context that has none."""
    ledger = getattr(holder, 'turn_ledger', None)
    if not isinstance(ledger, TurnLedger):
        ledger = TurnLedger()
        try:
            holder.turn_ledger = ledger
        except (AttributeError, TypeError):
            # A holder that cannot carry an attribute still gets a ledger for this call;
            # it is only not kept on the holder.
            pass
    return ledger


def open_turn_ledger(settings, container, conversation_id, user_id, turn_id):
    """The turn's ledger: saved while the setting is on and the turn is known, in memory otherwise."""
    if not turn_ledger_enabled(settings) or container is None or not (conversation_id and user_id and turn_id):
        return TurnLedger(conversation_id, user_id, turn_id)
    try:
        return TurnLedger.open(conversation_id, user_id, turn_id, container=container)
    except Exception as error:
        # A record this code cannot read is not a reason to fail the turn it describes.
        ledger = TurnLedger(conversation_id, user_id, turn_id)
        ledger._log_storage('The turn ledger could not be opened. Recording in memory only.', error)
        return ledger


def delete_turn_ledgers(container, conversation_id, user_id, rows):
    """Remove a deleted conversation's turn ledgers. ``rows`` are that conversation's records.

    A ledger holds no content, so one that cannot be removed is logged and left. It never
    stops a conversation from being deleted. Returns how many were removed.
    """
    removed = 0
    for row in rows or ():
        if (
            not isinstance(row, dict) or row.get('record_type') != TURN_LEDGER_RECORD_TYPE
            or row.get('user_id') != user_id or row.get('conversation_id') != conversation_id
            or not isinstance(row.get('id'), str)
        ):
            continue
        try:
            container.delete_item(item=row['id'], partition_key=conversation_id)
            removed += 1
        except exceptions.CosmosResourceNotFoundError:
            continue
        except AzureError as error:
            log_event(
                f'{_LOG_PREFIX} A turn ledger of a deleted conversation could not be removed.',
                level=logging.WARNING,
                extra={
                    **workflow_log_context(conversation_id=conversation_id),
                    'stage': 'turn_ledger_cleanup', 'error_type': type(error).__name__,
                },
            )
    return removed


def read_turn_ledger(container, conversation_id, user_id, turn_id):
    """The saved ledger of one of this person's turns, for that person, or ``None``."""
    try:
        record = container.read_item(
            item=turn_ledger_id(conversation_id, user_id, turn_id), partition_key=conversation_id,
        )
    except exceptions.CosmosResourceNotFoundError:
        return None
    if not _own(record, conversation_id, user_id, turn_id):
        return None
    return {
        'turn_id': record['turn_id'], 'conversation_id': record['conversation_id'],
        'version': record.get('version'), 'created_at': record.get('created_at'),
        'updated_at': record.get('updated_at'), 'truncated': record.get('truncated') is True,
        'entries': [dict(entry) for entry in record['entries'] if isinstance(entry, dict)],
    }
