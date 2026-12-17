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
- The model can state what it needs itself, as a function and one of its parameters, never as text.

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
    AFTER_WRITE, FIELD_FLAG, FIELD_INTEGER, FIELD_LIST, FIELD_NUMBER, FIELD_TEXT, PERSON_FIELDS, POINT_REQUESTED,
    REFUSAL_CODE, WrittenAddressGate, answer_texts, field_definition, step_digest,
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
        self.outcomes = {}
        self.unmet = {}
        # Whether what the step did before it stopped could not be read back.
        self.state_unknown = False
        self._restored = False
        for point, outcome in requests.outcomes_at_call(step):
            self._settle(point, outcome)

    # --- what the step did ------------------------------------------------------------

    def note_call(self, can_write):
        """Record a call before it is made. Anything but a plain False means that it can write."""
        self.writes.append(can_write is not False)

    def note_result(self, plugin_name, function_name, succeeded):
        """Record that a call came back. One that did its work lacked nothing, and is no miss."""
        if succeeded:
            self.unmet.pop(function_name, None)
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
            'returned': self.returned, 'call_records': self.call_records, 'answers': self.answers,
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
        self.writes, self.misses, self.paused = writes, misses, paused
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

    def _settle(self, point, outcome):
        key = (point['function'], point['field'])
        if key in self.outcomes:
            return
        if self.gate is not None and point['function'] in PERSON_FIELDS:
            outcome = self.gate.settle_at_call(point, outcome)
        elif 'reason' in outcome:
            entry = self.unmet.setdefault(point['function'], {
                'function': point['function'], 'item': 1, 'reason': outcome['reason'], 'fields': [], 'titles': {},
            })
            entry['fields'].append(point['field'])
            entry['titles'][point['field']] = point.get('title') or point['field']
        self.outcomes[key] = outcome

    def _ask(self, points, modes):
        """Settle every point: by what the turn already knows, or by stopping here for the form.

        Returns once each has a value or a closed reason. Raises ``UserInputRequired`` otherwise.
        """
        points = [{
            **point, 'step_id': self.step['step_id'],
            'key': f"{self.digest}:{point['function']}:{point['item']}:{point['field']}",
        } for point in points]
        resolved = self.requests.resolve_points(points)
        waiting = [point for point in points if point['key'] not in resolved]
        if waiting and self.may_have_written():
            self.requests.refuse(self.context, waiting, AFTER_WRITE)
        elif waiting:
            question = self.requests.ask_at_call(
                self.step, self.context, waiting, descriptor=self.descriptor, modes=modes,
            )
            if question is not None:
                self.paused = {
                    'call_id': agent_tool_call_id.get(),
                    'fields': [[point['function'], point['field']] for point in points],
                }
                raise UserInputRequired(question)
        resolved = self.requests.resolve_points(points)
        for point in points:
            self._settle(point, resolved[point['key']])

    def check_person_fields(self, plugin, function, parameters):
        """``(parameters, refusal, left_out)`` for one email or invite, before it is claimed or leaves."""
        if isinstance(self.gate, WrittenAddressGate):
            mode = getattr(plugin, _SEND_MODES[function], None) if function in _SEND_MODES else None
            points, kept, left_out = self.gate.review(function, parameters, mode)
            if points:
                self._ask(points, {function: mode})
                points, kept, left_out = self.gate.review(function, parameters, mode)
                if points:
                    return parameters, self.gate.refuse(function, parameters, points), []
            return kept, None, left_out
        points, names = self.gate.open_points(function, parameters)
        if names:
            return parameters, self.gate.search_refusal(function, names), []
        if points:
            self._ask(points, self.gate.modes)
        return parameters, self.gate.check(function, parameters), []

    def not_made(self):
        """Everything this step did not do for want of a value, with the closed reason."""
        return [*(self.gate.not_made() if self.gate is not None else ()), *deepcopy(list(self.unmet.values()))]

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
        given = {field: outcome for (owner, field), outcome in self.outcomes.items() if owner == name}
        arguments, changed = _named(written), {}
        is_paused = bool(self.paused and call.id and self.paused['call_id'] == call.id)
        for field, outcome in given.items():
            if 'value' in outcome and (is_paused or arguments.get(field) in (None, '', [])):
                changed[field] = deepcopy(outcome['value'])
            elif 'reason' in outcome and name not in PERSON_FIELDS and arguments.get(field) not in (None, '', []):
                return call, self._not_given(name, {field: outcome})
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
            if again and personal:
                # The check before the call finds these empty, and asks or says what was stated.
                changed.update({field: '' for field in missing})
            elif again:
                refused = {field: given[field] for field in again if 'reason' in given.get(field, {})}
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

    def _requested(self, kernel, entry):
        """``(function name, field, point or None, refusal or None)`` for one stated need."""
        function_name = entry.get('function') if isinstance(entry, dict) else None
        field = entry.get('field') if isinstance(entry, dict) else None
        if not isinstance(function_name, str) or not isinstance(field, str):
            return None, None, None, 'function_and_field_required'
        function_name = function_name.replace('.', '-').rsplit('-', 1)[-1]
        functions = [
            plugin.functions[function_name] for name, plugin in kernel.plugins.items()
            if name != PERSON_REQUEST_PLUGIN_NAME and function_name in plugin.functions
        ]
        if len(functions) != 1:
            return function_name, field, None, 'function_not_offered'
        if function_name in PERSON_FIELDS and _is_m365(called_plugin(functions[0])):
            definition = field_definition(function_name, field)
            return function_name, field, None, None if definition and definition['needed'] else 'field_is_never_asked'
        definitions, _stated = self._definitions(functions[0], {})
        if field not in definitions:
            return function_name, field, None, 'field_not_a_parameter'
        shown = _form_field(field, definitions[field]['schema'])
        if shown is None:
            return function_name, field, None, 'field_cannot_be_asked'
        return function_name, field, {
            'function': function_name, 'item': 1, 'field': field, 'reason': POINT_REQUESTED, **shown,
        }, None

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
                'message': f'fields is a list of 1 to {_MAX_REQUESTED_FIELDS} objects, each {{"function", "field"}}.',
            }
        points, personal, asked, refused = [], {}, [], []
        for entry in fields:
            function, field, point, problem = self._requested(kernel, entry)
            if problem is not None:
                refused.append({'function': function, 'field': field, 'problem': problem})
                continue
            asked.append((function, field))
            if point is not None:
                points.append(point)
            elif (function, field) not in self.outcomes and (
                self.gate is None or self.gate.stated_value(function, field) is None
            ):
                personal.setdefault(function, []).append(field)
        if self.gate is not None:
            for function, names in personal.items():
                points.extend(
                    {**point, 'reason': POINT_REQUESTED} for point in self.gate.requested_points(function, names)
                )
        if points:
            self._ask(points, getattr(self.gate, 'modes', None) or {})
        values, not_given = [], []
        for function, field in dict.fromkeys(asked):
            outcome = self.outcomes.get((function, field))
            if outcome is None and self.gate is not None:
                outcome = {'value': self.gate.stated_value(function, field)}
            if outcome and 'value' in outcome:
                values.append({'function': function, 'field': field, 'value': deepcopy(outcome['value'])})
            elif outcome:
                not_given.append({'function': function, 'field': field, 'reason': outcome['reason']})
        return {
            'person_values': values, 'not_given': not_given, 'refused': refused,
            **({'message': 'Do not make a call that needs a field in not_given, and do not supply it yourself.'}
               if not_given else {}),
        }
