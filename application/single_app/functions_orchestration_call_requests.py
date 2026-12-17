# functions_orchestration_call_requests.py
"""What one action or agent step asks its person at a call, and what it then makes of the answer.

Version: 1.0.269
Implemented in: 1.0.269

A plan states the recipient or the time of an email or invite it foresees, and the form for one
nobody gave comes before the step (functions_orchestration_field_requests). A step can also find
out at a call that it lacks something only the person has. ``StepCalls`` is that step's side of it:

- A call to ``send_mail`` or ``create_calendar_invite`` without a value the person has to give
  stops there. The server writes the form, the call is recorded as paused, and the step goes on
  from that call with the answer put into a copy of it. The step's model never retypes the answer.
- A call without a required argument goes back to the model, as it always did. The second time the
  same function comes without the same argument, a declared person field is asked for. Any other
  argument is named in a typed result, with the function the model can ask with.
- The model can state what it needs itself: a function, one of its parameters, and a few words for
  which email, invite or action it is for.

An answer belongs to the one call it was asked for, and is put into no other: not into a second
email of the step, whatever it lacks. That call is known by its place in the step's thread. Where
the step starts again there is no such place. Then it is the call with the exact subject of the planned
item that was asked about, or, where the plan had none, one written exactly as that call was.
Otherwise nothing is filled. What the model asked for itself is returned to it, and it
writes the value into its own call.

No form is raised once the step has made a call that can write, or one that does not say it only
reads: the step could not be sure of continuing from there. What such a step lacks is not made,
and the reply says so. The same holds where what the step had done cannot be read back.

``functions_operation_journal_context`` holds the running step's object. Everything outside an
orchestrated action or agent step finds none there and behaves as it did.
"""

import json
import logging
from copy import deepcopy

from agent_interaction_contracts import UserInputRequired, agent_tool_call_id
from functions_appinsights import log_event, workflow_log_context
from functions_m365_operations import M365_ACTION_DEFINITIONS
from functions_operation_journal_context import current_operation_journal
from functions_orchestration_operations import call_can_write, called_plugin
from functions_orchestration_person_fields import (
    AFTER_WRITE, ASKED_BEFORE, FIELD_FLAG, FIELD_INTEGER, FIELD_LIST, FIELD_NUMBER, FIELD_TEXT, LEFT_EMPTY,
    LIMIT_REACHED, PERSON_FIELDS, POINT_REQUESTED, REFUSAL_CODE, WrittenAddressGate, answer_texts, call_content, call_digest,
    exact_subject, field_definition, item_label, step_digest,
)


PERSON_REQUEST_PLUGIN_NAME = 'PersonRequest'
PERSON_REQUEST_FUNCTION_NAME = 'ask_person'
# The question function a local agent already has.
_AGENT_REQUEST = ('UserInput', 'request_user_input')

ARGUMENT_MISSING_AGAIN = 'argument_missing_again'
# The same argument missing from the same function this many times in one step.
_MISSES_BEFORE_ASKING = 2
_STATE_VERSION = 1
_MAX_REQUESTED_FIELDS = 12
_MAX_FORM_VALUES = 40
_MAX_DESCRIPTION = 300

_SCHEMA_TYPES = {
    'string': FIELD_TEXT, 'integer': FIELD_INTEGER, 'number': FIELD_NUMBER, 'boolean': FIELD_FLAG,
}
_SEND_MODES = {'send_mail': '_mail_send_mode', 'create_calendar_invite': '_calendar_send_mode'}


def _is_m365(plugin):
    return getattr(plugin, '_action_type', None) in {'msgraph', *M365_ACTION_DEFINITIONS}


def _named(arguments):
    """A call's arguments by name, with those of a function of any arguments taken out of ``kwargs``."""
    arguments = dict(arguments or {})
    inner = arguments.get('kwargs')
    if isinstance(inner, dict):
        arguments.pop('kwargs')
        return {**arguments, **inner}
    return arguments


def _form_field(name, schema):
    """How a form shows one parameter, from its own definition, or None when it cannot.

    A value its definition calls a password, or that is only ever written, is never asked for.
    """
    schema = schema if isinstance(schema, dict) else {}
    if schema.get('writeOnly') is True or schema.get('format') == 'password':
        return None
    kind = schema.get('type')
    values = schema.get('enum')
    if kind == 'array' and (schema.get('items') or {}).get('type') == 'string':
        kind, values = FIELD_LIST, None
    elif kind in _SCHEMA_TYPES:
        kind = _SCHEMA_TYPES[kind]
    else:
        return None
    words = ' '.join(name.replace('_', ' ').replace('-', ' ').split())
    closed = kind == FIELD_TEXT and isinstance(values, list) and 0 < len(values) <= _MAX_FORM_VALUES and all(
        isinstance(value, str) and value for value in values
    )
    description = schema.get('description')
    return {
        'type': kind, 'title': words[:1].upper() + words[1:],
        **({'values': list(values)} if closed else {}),
        **({'description': description.strip()[:_MAX_DESCRIPTION]}
           if isinstance(description, str) and description.strip() else {}),
    }


class StepCalls:
    """One running step: what it lacks at a call, what was answered, and what it did not make.

    ``gate`` holds its emails and invites: the plan's own (``PersonFieldGate``) or, for a step whose
    plan cannot state them, the person's words (``WrittenAddressGate``). ``requests`` is the run's
    ``FieldRequests``, which writes the form and keeps its outcome.
    """

    def __init__(self, step, context, requests, *, descriptor, gate=None):
        self.step, self.context, self.requests = step, context, requests
        self.descriptor, self.gate = descriptor, gate
        self.digest = step_digest(step)
        self.misses = {}
        # The model reply each miss was last counted in: calls written together are one miss.
        self._missed_in = {}
        self.paused = None
        # Whether each call this step made can write, where no operation journal says so.
        self.writes = []
        # An action step's own records of its calls, and the thread ids of those that returned.
        self.call_records = []
        self.returned = []
        self.answers = []
        # ``{(function, item, field): outcome}``, and the number of each item the model named itself.
        self.outcomes = {}
        self.named = {}
        self.unmet = []
        # The fields each call was asked for, by its place in the thread, as ``[function, item, field]``.
        # ``_asked`` has them by the call as it was written, for a step that starts again.
        self.bound = {}
        self._asked = {}
        self._facts = {}
        self._blocked = {}
        # Emails and invites that went back to the model for a needed field and did not come again.
        self.unfinished = []
        # Whether what the step did before it stopped could not be read back.
        self.state_unknown = False
        self._restored = False
        for point, outcome in requests.outcomes_at_call(step):
            self._settle(point, outcome)
            places = [self._place(point.get('planned_subject'), point['function']), point.get('call')]
            bound = next((self._asked[place] for place in places if place in self._asked), [])
            bound.append([point['function'], point['item'], point['field']])
            self._asked.update({place: bound for place in places if place})

    # --- what the step did ------------------------------------------------------------

    def note_call(self, can_write):
        """Record a call before it is made. Anything but a plain False means that it can write."""
        self.writes.append(can_write is not False)

    def note_result(self, plugin_name, function_name, succeeded):
        """Record that a call came back. One that did its work lacked nothing, and is no miss."""
        if succeeded:
            # A call that worked without a value it could do without needed none.
            self.unmet = [entry for entry in self.unmet if entry['function'] != function_name or entry['required']]
            own = f'{plugin_name}.{function_name}.'
            self.misses = {key: count for key, count in self.misses.items() if not key.startswith(own)}

    def keep_returned(self):
        """Keep the place of an action step's result in its thread, to read it again after a wait."""
        if agent_tool_call_id.get():
            self.returned.append(agent_tool_call_id.get())

    async def function_filter(self, invocation, next):
        """Record an agent's calls: before each is made, and whether it did its work."""
        from action_credential_contracts import SafeCredentialPause

        if not isinstance(called_plugin(invocation.function), SafeCredentialPause):
            # The calls a delegated agent makes are recorded one by one, in its own kernel.
            self.note_call(call_can_write(invocation.function, invocation.arguments))
        await next(invocation)
        value = invocation.result.value if invocation.result is not None else None
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                # A result that is not JSON is kept as the text it is.
                pass
        self.note_result(invocation.function.plugin_name, invocation.function.name, not (
            isinstance(value, dict) and (value.get('success') is False or value.get('error'))
        ))

    def may_have_written(self):
        """Whether this step made, or may have made, a call that changes something."""
        if self.state_unknown:
            return True
        journal = current_operation_journal()
        return journal.write_may_have_been_made() if journal is not None else any(self.writes)

    # --- continuing the step ----------------------------------------------------------

    @property
    def resumes_form(self):
        """Whether the step goes on after a form of the server's, whose thread may be gone by now."""
        wait = (getattr(self.context, 'pending_results', None) or {}).get(self.step['step_id'])
        return isinstance(wait, dict) and self.requests.owns(wait.get('request_id'), self.step['step_id'])

    def saved_state(self):
        """What the rules here need once the step goes on, kept with its thread."""
        return json.loads(json.dumps({
            'version': _STATE_VERSION, 'writes': self.writes, 'misses': self.misses, 'paused': self.paused,
            'unfinished': self.unfinished, 'returned': self.returned, 'call_records': self.call_records, 'answers': self.answers,
            'directory': self.gate.directory_state() if self.gate is not None else None,
            'told_to_search': sorted(getattr(self.gate, 'told_to_search', ())),
        }, default=str))

    def restore(self, state):
        """Take up the saved state, once. Without one that can be read, the step may have written."""
        if self._restored:
            return
        self._restored = True
        try:
            if state['version'] != _STATE_VERSION:
                raise ValueError('version')
            writes = [item is not False for item in state['writes']]
            misses = {str(key): int(count) for key, count in state['misses'].items()}
            records, returned = [dict(item) for item in state['call_records']], list(state['returned'])
            answers = [item for item in state['answers'] if isinstance(item, str)]
            paused = dict(state['paused']) if state['paused'] else None
            unfinished = [dict(item) for item in state['unfinished']]
            if self.gate is not None:
                self.gate.restore_directory(state['directory'])
                if hasattr(self.gate, 'told_to_search'):
                    self.gate.told_to_search.update(state['told_to_search'])
        except (KeyError, TypeError, ValueError, AttributeError):
            self.state_unknown = True
            log_event(
                '[ORCHESTRATION_CALL_REQUESTS] A continued step has no readable record of its calls; it raises no form.',
                level=logging.WARNING, extra=self._log_facts(),
            )
            return
        self.writes, self.misses, self.paused, self.unfinished = writes, misses, paused, unfinished
        if paused and paused.get('call_id'):
            # The thread says which call it was, so a call that only reads the same is another.
            self.bound, self._asked = {paused['call_id']: paused['fields']}, {}
        self.call_records.extend(records)
        self.returned = returned
        self._keep_answers(answers)

    def _keep_answers(self, texts):
        self.answers.extend(texts)
        if isinstance(self.gate, WrittenAddressGate) and texts:
            self.gate.words().texts.extend(texts)

    def note_answer(self, content):
        """Keep what the person answered to an agent's own question: it is their words."""
        self._keep_answers(answer_texts([{'value': value} for value in (content or {}).values()]))

    def _log_facts(self, **facts):
        return {
            **workflow_log_context(
                run_id=getattr(self.context, 'run_id', None),
                conversation_id=getattr(self.context, 'conversation_id', None), step_id=self.step['step_id'],
            ),
            'stage': 'call_request', **facts,
        }

    # --- asking -----------------------------------------------------------------------

    @property
    def can_ask(self):
        """Whether anybody can answer a form of this step at all."""
        return self.requests.can_ask

    @staticmethod
    def _place(subject, function):
        """How a planned item is known once its step starts again, or None without its own subject."""
        return f'{function}:{subject}' if subject else None

    def _settle(self, point, outcome):
        key = (point['function'], point['item'], point['field'])
        if key in self.outcomes:
            return
        if point.get('label'):
            self.named.setdefault((point['function'], point['label'].casefold()), point['item'])
        if self.gate is not None and point['function'] in PERSON_FIELDS:
            outcome = self.gate.settle_at_call(point, outcome)
        elif 'reason' in outcome:
            entry = next((
                entry for entry in self.unmet if (entry['function'], entry['item']) == (point['function'], point['item'])
            ), None)
            if entry is None:
                entry = {
                    'function': point['function'], 'item': point['item'], 'reason': outcome['reason'], 'fields': [],
                    'titles': {}, 'required': False, **({'label': point['label']} if point.get('label') else {}),
                }
                self.unmet.append(entry)
            entry['required'] = entry['required'] or point.get('required') is True
            entry['fields'].append(point['field'])
            entry['titles'][point['field']] = point.get('title') or point['field']
        self.outcomes[key] = outcome

    def _call(self):
        """What is known of the call being made: its place, how it was written, and what it was asked for."""
        call_id = agent_tool_call_id.get()
        facts = {**self._facts.get(call_id, {}), 'id': call_id, 'bound': bool(call_id and call_id in self.bound)}
        if facts['bound'] and self.bound[call_id]:
            facts['item'] = self.bound[call_id][0][1]
        return facts

    def _ask(self, points, modes, facts):
        """Settle every point: by what the turn already knows, or by stopping here for the form.

        Returns once each has a value or a closed reason. Raises ``UserInputRequired`` otherwise.
        Each point is kept with the call it was asked for, so no other call can take its answer.
        """
        kept = {key: facts[key] for key in ('call', 'content', 'label', 'subject') if facts.get(key)}

        def identity(point):
            planned = self.gate.planned_subject(point['function'], point['item']) if self.gate is not None else None
            return {**kept, **({'subject': planned, 'label': item_label(planned), 'planned_subject': planned}
                               if planned else {})}

        points = [{
            **point, **identity(point), 'step_id': self.step['step_id'],
            'key': f"{self.digest}:{point['function']}:{point['item']}:{point['field']}:{facts.get('call') or ''}",
        } for point in points]
        resolved = self.requests.resolve_points(points)
        waiting = [point for point in points if point['key'] not in resolved]
        if waiting and self.may_have_written():
            self.requests.refuse(self.context, waiting, AFTER_WRITE)
        elif waiting and self.paused and self.paused['call_id'] != facts.get('id'):
            # Another call of the same reply, while the step already waits for this one's answer.
            self.requests.refuse(self.context, waiting, LIMIT_REACHED)
        elif waiting:
            question = self.requests.ask_at_call(
                self.step, self.context, waiting, descriptor=self.descriptor, modes=modes,
            )
            if question is not None:
                self.paused = {
                    'call_id': facts.get('id'),
                    'fields': [[point['function'], point['item'], point['field']] for point in points],
                }
                raise UserInputRequired(question)
        resolved = self.requests.resolve_points(points)
        for point in points:
            self._settle(point, resolved[point['key']])

    def check_person_fields(self, plugin, function, parameters):
        """``(parameters, refusal, left_out)`` for one email or invite, before it is claimed or leaves."""
        facts = self.gate.call = self._call()
        self._came_again(function, facts)
        if isinstance(self.gate, WrittenAddressGate):
            mode = getattr(plugin, _SEND_MODES[function], None) if function in _SEND_MODES else None
            points, kept, left_out = self.gate.review(function, parameters, mode)
            if points:
                if not facts['bound']:
                    facts['item'] = self.gate.new_item(function)
                    self._ask([{**point, 'item': facts['item']} for point in points], {function: mode}, facts)
                    points, kept, left_out = self.gate.review(function, parameters, mode)
                if points:
                    return parameters, self.gate.refuse(function, parameters, points), []
            return kept, None, left_out
        points, names = self.gate.open_points(function, parameters)
        if names:
            return parameters, self.gate.search_refusal(function, names), []
        if points:
            facts['item'] = points[0]['item']
            self._ask(points, self.gate.modes, facts)
        return parameters, self.gate.check(function, parameters), []

    def not_made(self):
        """Everything this step did not do for want of a value, with the closed reason."""
        return [*(self.gate.not_made() if self.gate is not None else ()), *deepcopy(self.unmet), *({
            'function': entry['function'], 'item': 0, 'reason': LEFT_EMPTY, 'fields': list(entry['fields']),
            **({'label': entry['label']} if entry.get('label') else {}),
        } for entry in self.unfinished)]

    def _came_again(self, function, facts):
        """Forget a call that lacked a field once the same email or invite is called for again."""
        self.unfinished = [
            entry for entry in self.unfinished if entry['function'] != function or not any(
                entry.get(key) and entry[key] == facts.get(key) for key in ('content', 'label')
            )
        ]

    def left_out(self):
        """Whom an agent's emails and invites went without."""
        return deepcopy(getattr(self.gate, 'left_out', None) or [])

    # --- a call, before the kernel reads its arguments --------------------------------

    def _definitions(self, function, arguments):
        """The parameters of one call by name, from the stored definition or the function's own."""
        states = getattr(called_plugin(function), 'call_parameters', None)
        stated = states(function.name, arguments) if callable(states) else None
        own = {
            parameter.name: {'required': bool(parameter.is_required), 'schema': parameter.schema_data or {}}
            for parameter in function.parameters
            if parameter.name and parameter.name != 'kwargs' and parameter.include_in_function_choices
        }
        return {**own, **(stated or {})}, stated is not None

    def _missing(self, function, arguments):
        definitions, stated = self._definitions(function, arguments)
        if stated:
            return called_plugin(function).missing_parameters(function.name, arguments)
        return [name for name, parameter in definitions.items() if parameter['required'] and name not in arguments]

    def _asking_function(self, kernel):
        for plugin_name, function_name in (
            (PERSON_REQUEST_PLUGIN_NAME, PERSON_REQUEST_FUNCTION_NAME), _AGENT_REQUEST,
        ):
            if plugin_name in kernel.plugins:
                return f'{plugin_name}-{function_name}'
        return None

    def prepare(self, kernel, call, reply=None):
        """``(call, answer)``: the call to make, or the typed result that answers it without one.

        The call returned is a copy wherever it differs, so the step's thread keeps what its model
        wrote and what the person gave is never recorded as the model's. ``reply`` numbers the
        model's reply the call is in, where the kernel says so.
        """
        try:
            function = kernel.get_function(call.plugin_name, call.function_name)
            written = call.parse_arguments() or {}
        except Exception:
            # An unknown function or unreadable arguments: the kernel tells the model itself.
            return call, None
        if not isinstance(written, dict):
            return call, None
        name, plugin = function.name, called_plugin(function)
        arguments, changed = _named(written), {}
        facts = {
            'call': call_digest(name, arguments), 'content': call_content(name, arguments),
            'reply': -1 if reply is None else reply,
            **({
                'label': item_label(arguments.get('subject')), 'subject': exact_subject(arguments.get('subject')),
            } if name in PERSON_FIELDS else {}),
        }
        if call.id:
            self._facts[call.id] = facts
            place = next((
                place for place in (self._place(facts.get('subject'), name), facts['call']) if place in self._asked
            ), None)
            if call.id not in self.bound and place:
                # The step started again and its model called for the same item: it is that one, once.
                self.bound[call.id] = taken = self._asked[place]
                self._asked = {name: bound for name, bound in self._asked.items() if bound is not taken}
        for owner, item, field in self.bound.get(call.id) or () if call.id else ():
            outcome = self.outcomes.get((owner, item, field)) or {}
            if owner == name and 'value' in outcome:
                changed[field] = deepcopy(outcome['value'])
        given = self._withheld(name, arguments, facts)
        supplied = {field: outcome for field, outcome in given.items() if arguments.get(field) not in (None, '', [])}
        if supplied:
            return call, self._not_given(name, supplied)
        missing = self._missing(function, {**arguments, **changed})
        if missing:
            counts = []
            for field in missing:
                key = f'{call.plugin_name}.{name}.{field}'
                if reply is None or self._missed_in.get(key) != reply:
                    self.misses[key] = self.misses.get(key, 0) + 1
                    self._missed_in[key] = reply
                counts.append(self.misses[key])
            again = [field for field, count in zip(missing, counts) if count >= _MISSES_BEFORE_ASKING]
            personal = self.gate is not None and _is_m365(plugin) and all(
                (field_definition(name, field) or {}).get('needed') for field in missing
            )
            if personal and not again:
                self._came_again(name, facts)
                self.unfinished.append({
                    'function': name, 'fields': missing, 'content': facts['content'], 'label': facts['label'],
                })
            if again and personal:
                # The check before the call finds these empty, and asks or says what was stated.
                changed.update({field: '' for field in missing})
            elif again:
                refused = {field: given[field] for field in again if field in given}
                if refused:
                    return call, self._not_given(name, refused)
                return call, self._missing_again(kernel, name, again)
        if not changed:
            return call, None
        if 'kwargs' in written or any(parameter.name == 'kwargs' for parameter in function.parameters):
            inner = written.get('kwargs') if isinstance(written.get('kwargs'), dict) else {}
            merged = {**written, 'kwargs': {**inner, **changed}}
        else:
            merged = {**written, **changed}
        return call.model_copy(update={'arguments': merged}), None

    def _withheld(self, function, arguments, facts):
        """``{field: outcome}`` of what the person was asked for an action and did not give.

        A value they did give for another of its calls may be written by the model. Emails and
        invites are held by their gate. A further call that lacks the same is another action, and
        is stated too.
        """
        if function in PERSON_FIELDS:
            return {}
        withheld = {}
        for (owner, _item, field), outcome in self.outcomes.items():
            if owner == function and 'reason' in outcome and not any(
                key[0] == function and key[2] == field and other.get('value') == arguments.get(field)
                for key, other in self.outcomes.items() if 'value' in other
            ):
                withheld[field] = outcome
        supplied = [field for field in withheld if arguments.get(field) not in (None, '', [])]
        if supplied:
            calls = self._blocked.setdefault(function, [])
            asked = [entry for entry in self.unmet if entry['function'] == function and entry['reason'] != ASKED_BEFORE]
            if facts['content'] not in calls:
                calls.append(facts['content'])
                if len(calls) > len(asked):
                    titles = {key: value for entry in asked for key, value in entry['titles'].items()}
                    self.unmet.append({
                        'function': function, 'item': 0, 'reason': ASKED_BEFORE, 'fields': supplied,
                        'titles': {field: titles.get(field, field) for field in supplied}, 'required': True,
                    })
        return withheld

    def _missing_again(self, kernel, function, fields):
        asking = self._asking_function(kernel)
        log_event(
            '[ORCHESTRATION_CALL_REQUESTS] A call came again without a required argument.', level=logging.WARNING,
            extra=self._log_facts(argument_count=len(fields)),
        )
        return {
            'error': ARGUMENT_MISSING_AGAIN, 'error_type': 'invalid_argument', 'operation': function,
            'arguments': fields, 'call_made': False, 'request_function': asking,
            'message': (
                'This function was called again without these required arguments. Take each from the task, the '
                'named inputs or a function result' + (
                    ', or ask the user with request_function if only they can give it.' if asking
                    else '. Nobody can be asked in this step.'
                )
            ),
        }

    @staticmethod
    def _not_given(function, outcomes):
        return {
            'error': REFUSAL_CODE, 'error_type': 'invalid_argument', 'operation': function, 'call_made': False,
            'not_given': [{'field': field, 'reason': outcome['reason']} for field, outcome in outcomes.items()],
            'message': 'The user was asked for these fields and did not give them. Do not supply them yourself.',
        }

    # --- what the step's model asks for -----------------------------------------------

    def _requested(self, kernel, entry, numbers):
        """``(told, point or None, refusal or None)`` for one stated need.

        ``told`` is its function, field, item and label. ``numbers`` keeps one item for the fields
        of one request that are for the same thing.
        """
        told = {'function': None, 'field': None}
        function_name = entry.get('function') if isinstance(entry, dict) else None
        field = entry.get('field') if isinstance(entry, dict) else None
        if not isinstance(function_name, str) or not isinstance(field, str):
            return told, None, 'function_and_field_required'
        function_name = function_name.replace('.', '-').rsplit('-', 1)[-1]
        label = item_label(entry.get('for')) if isinstance(entry.get('for'), str) else ''
        told = {'function': function_name, 'field': field, **({'for': label} if label else {})}
        functions = [
            plugin.functions[function_name] for name, plugin in kernel.plugins.items()
            if name != PERSON_REQUEST_PLUGIN_NAME and function_name in plugin.functions
        ]
        if len(functions) != 1:
            return told, None, 'function_not_offered'
        personal = function_name in PERSON_FIELDS and _is_m365(called_plugin(functions[0]))
        asked_field = None
        if personal:
            definition = field_definition(function_name, field)
            if not definition or not definition['needed'] or self.gate is None:
                return told, None, 'field_is_never_asked'
        else:
            definitions, _stated = self._definitions(functions[0], {})
            if field not in definitions:
                return told, None, 'field_not_a_parameter'
            shown = _form_field(field, definitions[field]['schema'])
            if shown is None:
                return told, None, 'field_cannot_be_asked'
            asked_field = {'required': definitions[field]['required'] is True, **shown}
        key = (function_name, label.casefold())
        if key not in numbers:
            numbers[key] = self.gate.requested_item(function_name, entry.get('for')) if personal else (
                self._named_item(*key)
            )
        told['item'], problem = numbers[key]
        if problem:
            return {name: value for name, value in told.items() if name != 'item'}, None, problem
        if personal and self.gate.subject_of(function_name, told['item']):
            told['for'] = item_label(self.gate.subject_of(function_name, told['item']))
        point = None if asked_field is None else {
            'function': function_name, 'item': told['item'], 'field': field, 'reason': POINT_REQUESTED,
            'label': label, **asked_field,
        }
        return told, point, None

    def _named_item(self, function, label):
        """``(number, problem)``: the item of an action its model names, by that name."""
        if not label:
            return None, 'for_required'
        taken = [number for (owner, _label), number in self.named.items() if owner == function]
        return self.named.setdefault((function, label), max([0, *taken]) + 1), None

    def request(self, kernel, fields):
        """The step's model asks for fields of its functions. Returns what each came to."""
        if isinstance(fields, str):
            try:
                fields = json.loads(fields)
            except ValueError:
                fields = None
        fields = [fields] if isinstance(fields, dict) else fields
        if not isinstance(fields, list) or not 0 < len(fields) <= _MAX_REQUESTED_FIELDS:
            return {
                'error': 'person_request_invalid', 'error_type': 'invalid_argument', 'form_shown': False,
                'message': f'fields is a list of 1 to {_MAX_REQUESTED_FIELDS} objects, each {{"function", "field", "for"}}.',
            }
        points, personal, asked, refused, numbers = [], {}, [], [], {}
        for entry in fields:
            told, point, problem = self._requested(kernel, entry, numbers)
            if problem is not None:
                refused.append({**told, 'problem': problem})
                continue
            key = (told['function'], told['item'], told['field'])
            if key in {(item['function'], item['item'], item['field']) for item in asked}:
                continue
            asked.append(told)
            if key in self.outcomes:
                continue
            if point is not None:
                points.append(point)
            elif self.gate.item_value(*key) is None:
                personal.setdefault(key[:2], (told.get('for'), []))[1].append(told['field'])
        for (function, number), (label, names) in personal.items():
            points.extend(
                {**point, 'reason': POINT_REQUESTED, **({'label': label} if label else {})}
                for point in self.gate.requested_points(function, number, names)
            )
        if points:
            facts = self._call()
            self._ask(points, getattr(self.gate, 'modes', None) or {}, {'id': facts['id']})
        values, not_given = [], []
        for told in asked:
            key = (told['function'], told['item'], told['field'])
            outcome = self.outcomes.get(key) or {'value': self.gate.item_value(*key)}
            told = {name: told[name] for name in ('function', 'field', 'for') if name in told}
            if 'value' in outcome:
                values.append({**told, 'value': deepcopy(outcome['value'])})
            else:
                not_given.append({**told, 'reason': outcome['reason']})
        return {
            'person_values': values, 'not_given': not_given, 'refused': refused,
            **({'use': 'Write each value into the call it is for, and into no other.'} if values else {}),
            **({'message': 'Do not make a call that needs a field in not_given, and do not supply it yourself.'}
               if not_given else {}),
        }
