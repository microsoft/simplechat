# functions_workflow_assist_steps.py
"""Ask AI's step operations: adding, moving and removing steps and setting up decisions and loops.

Each operation does what the task builder does for the same gesture, through
``functions_workflow_assist_structure``. A plain list of tasks is converted to a flow the first
time an operation needs a decision or a loop; the editor asks the author before it applies such a
change, because a saved conversion cannot be undone.

``StepOperations`` is mixed into the operations applier. It reads the applier's candidate, handles
and bookkeeping, raises through ``self._error`` and checks model text through ``self._clean``.
The schemas here join the operation catalog the model is shown. Every message is server-authored
and never repeats what the model wrote.
"""

import uuid

from functions_workflow_assist_editor import create_workflow_task
from functions_workflow_assist_structure import (
    DECISION_COMPARISONS,
    FLOW_ALIAS_PATTERN,
    MAX_LOOP_ITEMS,
    MAX_REPEAT_ITERATIONS,
    REPEAT_STATE_KINDS,
    StructureError,
    add_step,
    answers_of,
    convert_to_structured,
    decision_sources,
    flow_binding,
    flow_output,
    flow_producers,
    flow_targets,
    flow_task_ids,
    is_flow_region,
    move_step,
    remove_step,
    replace_step,
    set_region_outputs,
    step_title,
    with_answer_check,
    with_decision_condition,
    with_decision_source,
)


STEP_HANDLE_PATTERN = r'^(task|node|new)_[1-9][0-9]{0,2}$'
NEW_STEP_KEY_PATTERN = r'^new_[1-9][0-9]{0,2}$'
# A check step is named after its question, with a question mark, within the task name limit.
ASSIST_QUESTION_MAX_LENGTH = 119
ASSIST_CHOICE_MAX_LENGTH = 100
ASSIST_MAX_CHOICES = 20
ASSIST_MAX_REPEAT_STATE = 10
ASSIST_MAX_RESULT_FIELDS = 30
_PATHS = ('yes', 'no', 'loop')
_COMPARISONS = ('eq', 'ne', 'gt', 'gte', 'lt', 'lte')
_ANSWER_TYPES = ('yes_no', 'number', 'choice')
_FIELD_TYPES = ('text', 'number', 'yes_no', 'choice')
_SCHEMA_TYPES = {'text': 'string', 'number': 'number', 'yes_no': 'boolean'}


def _schema_handle(pattern):
    return {'type': 'string', 'pattern': pattern}


_STEP = _schema_handle(STEP_HANDLE_PATTERN)
_KEY = _schema_handle(NEW_STEP_KEY_PATTERN)
_ALIAS = {'type': 'string', 'pattern': FLOW_ALIAS_PATTERN.pattern}
_SCALAR = {'type': ['boolean', 'number', 'string']}
_TEXT = {'type': 'string', 'minLength': 1, 'maxLength': ASSIST_QUESTION_MAX_LENGTH, 'pattern': r'\S'}
_CHOICES = {
    'type': 'array', 'minItems': 2, 'maxItems': ASSIST_MAX_CHOICES, 'uniqueItems': True,
    'items': {'type': 'string', 'minLength': 1, 'maxLength': ASSIST_CHOICE_MAX_LENGTH, 'pattern': r'\S'},
}


def _only(*fields):
    """Exactly these place fields, and no other."""
    others = [field for field in ('after', 'before', 'inside', 'path', 'at') if field not in fields]
    return {'required': list(fields), 'not': {'anyOf': [{'required': [field]} for field in others]}}


# Where a step goes: after or before a step, at the start or end of a decision's path or a loop
# (inside, path, and optionally at), or at the start or end of the whole workflow.
_PLACE = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'after': _STEP, 'before': _STEP, 'inside': _STEP,
        'path': {'enum': list(_PATHS)}, 'at': {'enum': ['start', 'end']},
    },
    'oneOf': [_only('after'), _only('before'), _only('inside', 'path'), _only('inside', 'path', 'at'), _only('at')],
}


def _operation(name, properties, required=(), all_of=()):
    schema = {
        'type': 'object', 'additionalProperties': False, 'required': ['op', *required],
        'properties': {'op': {'const': name}, **properties},
    }
    if all_of:
        schema['allOf'] = list(all_of)
    return schema


def _together(*fields):
    """All of these fields, or none."""
    return {'anyOf': [{'required': list(fields)}, {'not': {'anyOf': [{'required': [field]} for field in fields]}}]}


def step_operation_schemas(name_limit, instructions_limit, document_pattern, max_documents):
    """The step operations' schemas, with the task text limits and document handles of the catalog."""
    task_text = {
        'name': {'type': 'string', 'minLength': 1, 'maxLength': name_limit, 'pattern': r'\S'},
        'instructions': {'type': 'string', 'minLength': 1, 'maxLength': instructions_limit, 'pattern': r'\S'},
    }
    return {
        'add_step': _operation('add_step', {
            'key': _KEY, 'kind': {'enum': ['task', 'if', 'route', 'for_each', 'repeat_until', 'collect']},
            'place': _PLACE, **task_text,
        }, ['key', 'kind', 'place'], [
            {'if': {'properties': {'kind': {'const': 'task'}}}, 'then': {'required': ['name', 'instructions']},
             'else': {'not': {'anyOf': [{'required': ['name']}, {'required': ['instructions']}]}}},
        ]),
        'move_step': _operation('move_step', {'step': _STEP, 'place': _PLACE}, ['step', 'place']),
        'remove_step': _operation('remove_step', {'step': _STEP}, ['step']),
        'set_decision': _operation('set_decision', {
            'step': _STEP, 'look_at': _STEP, 'answer': {'type': 'string', 'minLength': 1, 'maxLength': 200},
            'is': {'enum': list(_COMPARISONS)}, 'value': _SCALAR,
        }, ['step', 'look_at'], [_together('answer', 'value')]),
        'add_answer_check': _operation('add_answer_check', {
            'key': _KEY, 'step': _STEP, 'look_at': _STEP, 'question': _TEXT,
            'answer_type': {'enum': list(_ANSWER_TYPES)}, 'choices': _CHOICES,
        }, ['step', 'look_at', 'question', 'answer_type'], [
            {'if': {'properties': {'answer_type': {'const': 'choice'}}},
             'then': {'required': ['choices']}, 'else': {'not': {'required': ['choices']}}},
        ]),
        'set_skip_target': _operation('set_skip_target', {
            'step': _STEP, 'to': {'anyOf': [_STEP, {'const': 'end_of_path'}]},
        }, ['step', 'to']),
        'set_for_each': _operation('set_for_each', {
            'step': _STEP, 'over': _STEP,
            'documents': {'type': 'array', 'minItems': 1, 'maxItems': max_documents, 'uniqueItems': True,
                          'items': {'type': 'string', 'pattern': document_pattern}},
            'max_items': {'type': 'integer', 'minimum': 1, 'maximum': MAX_LOOP_ITEMS},
        }, ['step'], [{'oneOf': [{'required': ['over']}, {'required': ['documents']}]}]),
        'set_gather': _operation('set_gather', {'step': _STEP, 'from': _STEP}, ['step', 'from']),
        'set_repeat': _operation('set_repeat', {
            'step': _STEP,
            'max_rounds': {'type': 'integer', 'minimum': 1, 'maximum': MAX_REPEAT_ITERATIONS},
            'state': {'type': 'array', 'minItems': 1, 'maxItems': ASSIST_MAX_REPEAT_STATE, 'items': {
                'type': 'object', 'additionalProperties': False, 'required': ['name', 'start', 'next'],
                'properties': {'name': _ALIAS, 'start': _STEP, 'next': _STEP},
            }},
            'stop_when': {
                'type': 'object', 'additionalProperties': False, 'required': ['state', 'value'],
                'properties': {
                    'state': _ALIAS, 'answer': {'type': 'string', 'minLength': 1, 'maxLength': 200},
                    'is': {'enum': list(_COMPARISONS)}, 'value': _SCALAR,
                },
            },
            'results': {'type': 'array', 'maxItems': ASSIST_MAX_REPEAT_STATE, 'uniqueItems': True, 'items': _ALIAS},
        }, ['step', 'max_rounds', 'state', 'stop_when']),
        'set_task_result': _operation('set_task_result', {
            'task': _STEP, 'kind': {'enum': ['text', 'answers', 'list']},
            'fields': {'type': 'array', 'minItems': 1, 'maxItems': ASSIST_MAX_RESULT_FIELDS, 'items': {
                'type': 'object', 'additionalProperties': False, 'required': ['name', 'type'],
                'properties': {'name': _ALIAS, 'type': {'enum': list(_FIELD_TYPES)}, 'choices': _CHOICES},
                'allOf': [{'if': {'properties': {'type': {'const': 'choice'}}},
                           'then': {'required': ['choices']}, 'else': {'not': {'required': ['choices']}}}],
            }},
        }, ['task', 'kind'], [
            {'if': {'properties': {'kind': {'const': 'text'}}},
             'then': {'not': {'required': ['fields']}}, 'else': {'required': ['fields']}},
        ]),
    }


def step_kinds(options):
    """``builderStepKinds``: the steps this server can hold."""
    options = options if isinstance(options, dict) else {}
    kinds = options.get('supported_node_kinds')
    limits = options.get('flow_limits') if isinstance(options.get('flow_limits'), dict) else {}
    ceiling = limits.get('max_repeat_iterations')
    repeat = (
        isinstance(kinds, list) and 'repeat_until' in kinds
        and 'repeat_state' in (options.get('supported_binding_sources') or [])
        and limits.get('hard_repeat_iterations') == MAX_REPEAT_ITERATIONS
        and isinstance(ceiling, int) and not isinstance(ceiling, bool) and 1 <= ceiling <= MAX_REPEAT_ITERATIONS
    )
    result = []
    for kind in ('task', 'if', 'route', 'for_each', 'repeat_until', 'collect'):
        if kind == 'repeat_until':
            allowed = repeat
        elif kind in ('for_each', 'collect'):
            allowed = isinstance(kinds, list) and kind in kinds
        else:
            allowed = not isinstance(kinds, list) or kind in kinds
        if allowed:
            result.append(kind)
    return result


def repeat_round_limit(options):
    """The most rounds a Repeat until may run here: the administrator's limit, which runs enforce."""
    limits = (options or {}).get('flow_limits') if isinstance(options, dict) else None
    ceiling = limits.get('max_repeat_iterations') if isinstance(limits, dict) else None
    if isinstance(ceiling, int) and not isinstance(ceiling, bool) and 1 <= ceiling <= MAX_REPEAT_ITERATIONS:
        return ceiling
    return None


def can_convert(options):
    versions = (options or {}).get('supported_definition_versions') if isinstance(options, dict) else None
    return isinstance(versions, list) and 3 in versions


def _output_for_state(output_list):
    """The output a Repeat value keeps: the whole result when it has a kind a value can hold, else its text."""
    by_name = {item['name']: item for item in output_list}
    whole = by_name.get('authoritative')
    if whole and whole.get('kind') in REPEAT_STATE_KINDS:
        return whole
    return by_name.get('text')


def _field_schema(field):
    if field['type'] == 'choice':
        return {'type': 'string', 'enum': list(field['choices'])}
    return {'type': _SCHEMA_TYPES[field['type']]}


class StepOperations:
    """The step operations, mixed into the applier."""

    # -- bookkeeping ------------------------------------------------------

    def _steps_init(self):
        self.new_steps = {}
        self.removed_steps = set()
        self.converted = False

    def _structure(self, fn, *args):
        try:
            return fn(*args)
        except StructureError as exc:
            self._error(exc.message, 'structure_invalid')
        return None

    def _flow(self):
        return self.candidate.get('flow') if self.structured else None

    def _ensure_structured(self):
        """Convert a plain list the first time a step needs a decision or a loop."""
        if self.structured:
            return
        if not can_convert(self.handles.options):
            self._error('This workspace cannot hold decisions or loops yet. Explain that the steps stay a plain list.',
                        'unsupported_step')
        root_id = f'root-{uuid.uuid4()}'
        self.candidate = self._structure(convert_to_structured, self.candidate, root_id)
        self.structured = True
        self.converted = True

    def _step_kind(self, kind):
        if kind not in step_kinds(self.handles.options):
            self._error('This workspace cannot hold that kind of step.', 'unsupported_step')

    def _step_id(self, handle):
        """The flow step a handle names in the candidate as it stands."""
        if handle.startswith('new_'):
            step_id = self.new_steps.get(handle)
            if step_id is None:
                task_id = self.new_tasks.get(handle)
                if task_id is None:
                    self._error('It names a new step that no earlier operation created.', 'handle_invalid')
                step_id = self._task_step(task_id)
        else:
            target = self.handles.resolve(handle)
            if target is None or target[0] not in ('task', 'node'):
                self._error('It names a step that is not in the draft.', 'handle_invalid')
            step_id = target[1] if target[0] == 'node' else self._task_step(target[1])
        if step_id is None or step_id in self.removed_steps:
            self._error('It names a step that an earlier operation removed.', 'handle_invalid')
        target = flow_targets(self.candidate).get(step_id)
        if target is None or target['kind'] != 'node':
            self._error('It names a step that is not in the workflow.', 'handle_invalid')
        return step_id

    def _task_step(self, task_id):
        if task_id in self.removed_tasks:
            self._error('It names a task that an earlier operation removed.', 'handle_invalid')
        flow = self._flow()
        if flow is None:
            return None
        for target in flow_targets(self.candidate).values():
            if target['kind'] == 'node' and target['node']['kind'] == 'task' and target['node']['task_id'] == task_id:
                return target['id']
        return None

    def _node(self, step_id, kinds=None, message='That step cannot be set up this way.'):
        node = flow_targets(self.candidate)[step_id]['node']
        if kinds is not None and node['kind'] not in kinds:
            self._error(message, 'step_kind')
        return node

    def _producer(self, step_id):
        """The result a step hands on: a decision's is its join."""
        node = self._node(step_id)
        return node['join']['id'] if node['kind'] == 'if' else step_id

    def _place(self, place, moving=None):
        """``(region_id, before_id)`` for a place in the flow."""
        targets = flow_targets(self.candidate)
        if 'after' in place or 'before' in place:
            anchor = self._step_id(place.get('after') or place.get('before'))
            if anchor == moving:
                self._error('A step cannot be placed next to itself.', 'task_self_reference')
            target = targets[anchor]
            nodes = [node for node in target['region']['nodes'] if node['id'] != moving]
            if 'before' in place:
                return target['region_id'], anchor
            index = next(position for position, node in enumerate(nodes) if node['id'] == anchor)
            return target['region_id'], nodes[index + 1]['id'] if index + 1 < len(nodes) else None
        if 'inside' in place:
            owner = self._node(self._step_id(place['inside']))
            path = place['path']
            if owner['kind'] == 'if' and path in ('yes', 'no'):
                region = owner['then' if path == 'yes' else 'else']
            elif owner['kind'] in ('for_each', 'repeat_until') and path == 'loop':
                region = owner['body']
            else:
                self._error('Use path yes or no inside a decision, and path loop inside a For each or Repeat until.',
                            'place_invalid')
        else:
            region = self.candidate['flow']
        nodes = [node for node in region['nodes'] if node['id'] != moving]
        first = place.get('at') == 'start' and nodes
        return region['id'], nodes[0]['id'] if first else None

    def _list_position(self, place, moving=None):
        """Where a task goes in a plain list, or None when the place needs a decision or a loop."""
        if 'inside' in place:
            return None
        tasks = [task for task in self.candidate['tasks'] if task['id'] != moving]
        if 'at' in place:
            return 0 if place['at'] == 'start' else len(tasks)
        anchor = self._task_id(place.get('after') or place.get('before'))
        if anchor == moving:
            self._error('A step cannot be placed next to itself.', 'task_self_reference')
        index = next((position for position, task in enumerate(tasks) if task['id'] == anchor), -1)
        if index < 0:
            self._error('It names a task that is not in the draft.', 'handle_invalid')
        return index + 1 if 'after' in place else index

    def _new_key(self, key):
        if key in self.new_tasks or key in self.new_steps:
            self._error('Each new step needs its own key.', 'new_task_key_repeated')

    def _room_for_task(self):
        if len(self.candidate['tasks']) >= self.max_tasks:
            self._error(f'A workflow can have at most {self.max_tasks} tasks.', 'task_limit')

    # -- adding, moving and removing -----------------------------------

    def op_add_step(self, op):
        key = op['key']
        kind = op['kind']
        self._new_key(key)
        self._step_kind(kind)
        name = instructions = None
        if kind == 'task':
            self._room_for_task()
            name = self._clean(op['name'], 'The task name', self.task_name_limit)
            instructions = self._clean(op['instructions'], 'The instructions', self.task_instructions_limit, multiline=True)
        position = self._list_position(op['place']) if not self.structured and kind == 'task' else None
        if position is not None:
            task = self._new_list_task(position)
            step_id = task['id']
        else:
            self._ensure_structured()
            region_id, before_id = self._place(op['place'])
            task_id = str(uuid.uuid4())
            self.candidate, step_id = self._structure(
                add_step, self.candidate, region_id, op['kind'], before_id, task_id, self.handles.options,
            )
            task = next((item for item in self.candidate['tasks'] if item['id'] == task_id), None)
        if name is not None:
            task['name'] = name
            task['instructions'] = instructions
            self.new_tasks[key] = task['id']
            self.added_tasks.append(task['id'])
            self.touched_tasks.add(task['id'])
        self.new_steps[key] = step_id

    def _new_list_task(self, position):
        task = create_workflow_task(len(self.candidate['tasks']))
        task['id'] = str(uuid.uuid4())
        self.candidate['tasks'].insert(position, task)
        self._renumber()
        return task

    def op_move_step(self, op):
        if not self.structured:
            task_id = self._task_id(op['step'])
            position = self._list_position(op['place'], moving=task_id)
            if position is not None:
                tasks = self.candidate['tasks']
                task = tasks.pop(next(index for index, item in enumerate(tasks) if item['id'] == task_id))
                tasks.insert(position, task)
                self._renumber()
                return
            self._ensure_structured()
        step_id = self._step_id(op['step'])
        region_id, before_id = self._place(op['place'], moving=step_id)
        self.candidate = self._structure(move_step, self.candidate, step_id, region_id, before_id)

    def op_remove_step(self, op):
        if not self.structured:
            self.op_remove_task({'op': 'remove_task', 'task': op['step']})
            return
        step_id = self._step_id(op['step'])
        task_ids = set(flow_task_ids(self._node(step_id)))
        tasks = self.candidate['tasks']
        if task_ids and len(tasks) - len(task_ids) < 1:
            self._error('A workflow needs at least one task.', 'task_required')
        if any(task.get('approval') is not None for task in tasks if task['id'] in task_ids):
            self._error('A task in that step has an approval step, which only the user can remove.', 'protected_workflow')
        self.candidate = self._structure(remove_step, self.candidate, step_id)
        self.removed_steps.add(step_id)
        self.removed_tasks.update(task_ids)
        self.touched_tasks.difference_update(task_ids)

    # -- decisions -------------------------------------------------------

    def _decision_source(self, step_id, look_at):
        producer = self._producer(self._step_id(look_at))
        source = next((item for item in decision_sources(self.candidate, step_id) if item['node_id'] == producer), None)
        if source is None:
            self._error('A decision can only look at a step that always runs before it.', 'decision_source')
        return source

    def op_set_decision(self, op):
        step_id = self._step_id(op['step'])
        node = self._node(step_id, ('if', 'route'), 'Only a decision or a Skip ahead step has a condition.')
        source = self._decision_source(step_id, op['look_at'])
        node = with_decision_source(self.candidate, node, source)
        if 'answer' in op:
            wanted = op['answer'] if op['answer'].startswith('/') else f"/{op['answer']}"
            answer = next((item for item in source['answers'] if wanted in (item['path'], f"/{item['label']}")), None)
            if answer is None:
                self._error('Choose one of the answers the draft lists for that step.', 'decision_answer')
            comparison = op.get('is', 'eq')
            if comparison not in DECISION_COMPARISONS[answer['type']]:
                self._error('That comparison does not fit this answer: yes or no answers use is, '
                            'choices use is or is not.', 'decision_comparison')
            value = op['value']
            if answer['type'] == 'boolean' and not isinstance(value, bool) \
                    or answer['type'] == 'number' and (isinstance(value, bool) or not isinstance(value, (int, float))) \
                    or answer['type'] == 'string' and not isinstance(value, str) \
                    or answer.get('values') and value not in answer['values']:
                self._error('The value does not fit this answer. Use true or false, a number, or one of its choices.',
                            'decision_value')
            node = with_decision_condition(node, answer['path'], comparison, value)
        elif not source['answers']:
            self._error('That step\'s result has no answers to check. Use add_answer_check to put a check step '
                        'before the decision.', 'decision_answer')
        self.candidate = self._structure(replace_step, self.candidate, node)

    def op_add_answer_check(self, op):
        key = op.get('key')
        if key is not None:
            self._new_key(key)
        self._room_for_task()
        step_id = self._step_id(op['step'])
        self._node(step_id, ('if', 'route'), 'Only a decision or a Skip ahead step has a condition.')
        source = self._decision_source(step_id, op['look_at'])
        if not source['checkable']:
            self._error('That step\'s result already has answers. Use set_decision with one of them.', 'decision_answer')
        question = self._clean(op['question'], 'The question', ASSIST_QUESTION_MAX_LENGTH)
        choices = [self._clean(item, 'A choice', ASSIST_CHOICE_MAX_LENGTH) for item in op.get('choices') or []]
        answer_type = {'yes_no': 'boolean', 'number': 'number', 'choice': 'choice'}[op['answer_type']]
        label = step_title(self.candidate, source['node_id']) or 'the step before'
        task_id = str(uuid.uuid4())
        self.candidate, check_id = self._structure(
            with_answer_check, self.candidate, step_id, source['node_id'], label, question, answer_type, choices, task_id,
        )
        self.added_tasks.append(task_id)
        if key is not None:
            self.new_steps[key] = check_id
            self.new_tasks[key] = task_id

    def op_set_skip_target(self, op):
        step_id = self._step_id(op['step'])
        node = self._node(step_id, ('route',), 'Only a Skip ahead step has a target.')
        target = flow_targets(self.candidate)[step_id]
        if op['to'] == 'end_of_path':
            if target['region_id'] == self.candidate['flow']['id']:
                self._error('Skip to the end of a path works only inside a decision\'s path.', 'skip_target')
            if flow_targets(self.candidate)[target['region_id']].get('owner', {}).get('kind') in ('for_each', 'repeat_until'):
                self._error('Skip to the end of a path cannot be used inside a loop. Skip to a later step in the '
                            'loop instead.', 'skip_target')
            destination = {'exit_region_id': target['region_id']}
        else:
            to_id = self._step_id(op['to'])
            nodes = [item['id'] for item in target['region']['nodes']]
            if to_id not in nodes or nodes.index(to_id) <= nodes.index(step_id):
                self._error('Skip ahead can only go to a later step in the same path.', 'skip_target')
            destination = {'node_id': to_id}
        self.candidate = self._structure(replace_step, self.candidate, {**node, 'target': destination})

    # -- loops -------------------------------------------------------------

    def op_set_for_each(self, op):
        step_id = self._step_id(op['step'])
        node = dict(self._node(step_id, ('for_each',), 'Only a For each step loops over items.'))
        if 'over' in op:
            producer = self._producer(self._step_id(op['over']))
            output = flow_output(self.candidate, producer, 'authoritative')
            if output is None or output.get('kind') not in ('records', 'document_results'):
                self._error('A For each can loop over a step whose result is a list. Use set_task_result with kind '
                            'list on that step first.', 'loop_source')
            node['inputs'] = [{**flow_binding('items', producer), 'expected_kind': output['kind']}]
            node['iterable'] = {'kind': 'input', 'name': 'items'}
        else:
            documents = []
            for handle in op['documents']:
                identity, _reference, _label = self._document(handle)
                scope_type, scope_id, document_id = self._known_scope(identity)
                self.placed.add(identity)
                entry = {'scope_type': scope_type, 'document_id': document_id}
                if scope_type != 'personal':
                    entry['scope_id'] = scope_id
                documents.append(entry)
            node['inputs'] = []
            node['iterable'] = {'kind': 'documents', 'documents': documents}
        if 'max_items' in op:
            node['max_items'] = op['max_items']
        self.candidate = self._structure(replace_step, self.candidate, node)

    def op_set_gather(self, op):
        step_id = self._step_id(op['step'])
        node = self._node(step_id, ('collect',), 'Only a Gather results step gathers.')
        from_id = self._step_id(op['from'])
        targets = flow_targets(self.candidate)
        owner = targets[targets[from_id]['region_id']]['owner']
        while owner is not None and owner['kind'] == 'if':
            owner = targets[targets[owner['id']]['region_id']]['owner']
        here = targets[step_id]
        nodes = [item['id'] for item in here['region']['nodes']]
        if owner is None or owner['kind'] != 'for_each' or owner['id'] not in nodes \
                or nodes.index(owner['id']) > nodes.index(step_id):
            self._error('Gather results takes a step inside a For each that comes before it in the same path.',
                        'gather_source')
        producer = self._producer(from_id)
        output = flow_output(self.candidate, producer, 'authoritative')
        if output is None or output.get('kind') not in ('records', 'document_results'):
            self._error('Gather results needs a step whose result is a list. Use set_task_result with kind list '
                        'on that step first.', 'gather_source')
        body = owner['body']
        outputs = list(body.get('outputs') or [])
        existing = next((item for item in outputs if item.get('source') == flow_binding('', producer)['source']), None)
        if existing is None:
            taken = {item.get('name') for item in outputs}
            name = 'results'
            number = 2
            while name in taken:
                name = f'results_{number}'
                number += 1
            existing = {**flow_binding(name, producer), 'expected_kind': output['kind']}
            outputs.append(existing)
            self.candidate = self._structure(set_region_outputs, self.candidate, body['id'], outputs)
        contract = dict(node.get('output_contract') or {})
        contract['kind'] = output['kind']
        self.candidate = self._structure(replace_step, self.candidate, {
            **self._node(step_id), 'source': {'loop_id': owner['id'], 'output': existing['name']},
            'output_contract': contract,
        })

    def op_set_repeat(self, op):
        step_id = self._step_id(op['step'])
        node = dict(self._node(step_id, ('repeat_until',), 'Only a Repeat until step repeats.'))
        limit = repeat_round_limit(self.handles.options)
        if limit is None or op['max_rounds'] > limit:
            # Saving would pass, but every run would then be refused for going over the limit.
            self._error(f'A Repeat until can run at most {limit or 0} rounds here (choices.max_repeat_rounds). '
                        'Use that many or fewer, and say so in the reply if the user asked for more.', 'repeat_limit')
        names = [item['name'] for item in op['state']]
        if len(set(names)) != len(names):
            self._error('Give each repeated value its own name.', 'repeat_state')
        producers = {item['id']: item for item in flow_producers(self.candidate)}
        outputs = [item for item in node['body'].get('outputs') or [] if item.get('name') not in {f'{name}_next' for name in names}]
        state = []
        for entry in op['state']:
            start = producers.get(self._producer(self._step_id(entry['start'])))
            following = producers.get(self._producer(self._step_id(entry['next'])))
            start_output = _output_for_state(start['outputs']) if start else None
            next_output = _output_for_state(following['outputs']) if following else None
            if start_output is None or next_output is None or start_output['kind'] != next_output['kind']:
                self._error('The step that starts a repeated value and the step that updates it must give the same '
                            'kind of result.', 'repeat_state')
            kind = start_output['kind']
            contract = {'kind': kind, 'allow_partial': False, 'require_complete_coverage': False}
            if kind == 'json':
                if start_output.get('schema') is None:
                    self._error('A repeated answer needs a step whose result lists its answers. Use set_task_result '
                                'with kind answers first.', 'repeat_state')
                contract['schema'] = start_output['schema']
            state.append({
                'name': entry['name'],
                'initial': flow_binding('', start['id'], start_output['name'])['source'],
                'next': f"{entry['name']}_next",
                'output_contract': contract,
            })
            outputs.append({**flow_binding(f"{entry['name']}_next", following['id'], next_output['name']),
                            'expected_kind': kind})
        stop = op['stop_when']
        slot = next((item for item in state if item['name'] == stop['state']), None)
        if slot is None:
            self._error('stop_when names a repeated value that state does not list.', 'repeat_state')
        path = ''
        if 'answer' in stop:
            path = stop['answer'] if stop['answer'].startswith('/') else f"/{stop['answer']}"
            if path not in {answer['path'] for answer in answers_of(slot['output_contract'].get('schema'))}:
                self._error('Choose one of the answers the repeated value\'s result lists.', 'repeat_state')
        for name in op.get('results') or []:
            if name not in names:
                self._error('results names a repeated value that state does not list.', 'repeat_state')
        node['max_iterations'] = op['max_rounds']
        node['state'] = state
        node['until'] = {'op': stop.get('is', 'eq'), 'left': {'input': stop['state'], 'path': path},
                         'right': {'literal': stop['value']}}
        node['exports'] = [{'name': name, 'output': f'{name}_next'} for name in op.get('results') or []]
        self.candidate = self._structure(set_region_outputs, self.candidate, node['body']['id'], outputs)
        node['body'] = {**node['body'], 'outputs': outputs}
        self.candidate = self._structure(replace_step, self.candidate, node)

    # -- a task's result -------------------------------------------------

    def op_set_task_result(self, op):
        _index, task = self._task(op['task']) if not op['task'].startswith('node_') else (None, None)
        if task is None:
            step_id = self._step_id(op['task'])
            node = self._node(step_id, ('task',), 'Only a task has a result format.')
            task = next(item for item in self.candidate['tasks'] if item['id'] == node['task_id'])
        if task.get('publication') is not None:
            self._error('A publication task\'s result cannot change.', 'protected_workflow')
        if op['kind'] == 'text':
            if 'output_contract' in task:
                del task['output_contract']
                self.touched_tasks.add(task['id'])
            return
        fields = op['fields']
        names = [field['name'] for field in fields]
        if len(set(names)) != len(names):
            self._error('Give each field its own name.', 'result_fields')
        for field in fields:
            for choice in field.get('choices') or []:
                self._clean(choice, 'A choice', ASSIST_CHOICE_MAX_LENGTH)
        record = {'type': 'object', 'additionalProperties': False, 'required': names,
                  'properties': {field['name']: _field_schema(field) for field in fields}}
        schema = record if op['kind'] == 'answers' else {'type': 'array', 'items': record}
        contract = {'kind': 'json' if op['kind'] == 'answers' else 'records',
                    'require_complete_coverage': False, 'allow_partial': False, 'schema': schema}
        if task.get('output_contract') != contract:
            task['output_contract'] = contract
            self.touched_tasks.add(task['id'])


# ---------------------------------------------------------------------------
# The steps as the model sees them
# ---------------------------------------------------------------------------

def _condition_view(node, handle_of):
    """What a decision or a Skip ahead step checks, in the terms set_decision uses."""
    inputs = node.get('inputs') or []
    condition = node.get('condition') or {}
    view = {}
    if len(inputs) == 1 and (inputs[0].get('source') or {}).get('kind') == 'node_output':
        looked = handle_of(inputs[0]['source']['node_id'])
        if looked:
            view['looks_at'] = looked
    left = condition.get('left') if isinstance(condition.get('left'), dict) else {}
    right = condition.get('right') if isinstance(condition.get('right'), dict) else {}
    if condition.get('op') in _COMPARISONS and 'input' in left and 'literal' in right:
        if left.get('path'):
            view['answer'] = left['path']
            view['is'] = condition['op']
            view['value'] = right['literal']
        else:
            view['condition'] = 'not set'
    else:
        view['condition'] = 'set in the editor'
    return view


def flow_steps_view(draft, handles):
    """Each step in the order it runs, with where it sits and how it is set up, for the model."""
    flow = draft.get('flow')
    if not is_flow_region(flow):
        return []
    try:
        targets = flow_targets(draft)
    except StructureError:
        return []
    joins = {target['id']: target['node']['id'] for target in targets.values() if target['kind'] == 'join'}

    def handle_of(node_id):
        return handles.node_handles.get(joins.get(node_id, node_id))

    producers = {item['id']: item for item in flow_producers(draft)}
    steps = []
    for target in targets.values():
        if target['kind'] != 'node':
            continue
        node = target['node']
        entry = {'node': handles.node_handles.get(node['id']), 'kind': node['kind']}
        if node['kind'] == 'task' and node.get('task_id') in handles.task_handles:
            entry['task'] = handles.task_handles[node['task_id']]
        owner = targets[target['region_id']]['owner']
        if owner is not None:
            entry['inside'] = handles.node_handles.get(owner['id'])
            entry['path'] = 'loop' if owner['kind'] != 'if' else 'yes' if owner['then']['id'] == target['region_id'] else 'no'
        if node['kind'] == 'task':
            output = (producers.get(node['id']) or {}).get('outputs') or []
            answers = answers_of(output[0].get('schema')) if output else []
            kind = output[0].get('kind') if output else 'any'
            if kind == 'json':
                entry['result'] = 'answers'
            elif kind in ('records', 'document_results'):
                entry['result'] = 'list'
            if answers:
                entry['answers'] = [{'answer': item['path'], 'type': item['type'], **(
                    {'choices': item['values']} if item.get('values') else {})} for item in answers]
            if node.get('run_when') is not None:
                entry['runs_only_when'] = 'set in the editor'
        elif node['kind'] in ('if', 'route'):
            entry.update(_condition_view(node, handle_of))
            if node['kind'] == 'route':
                destination = node.get('target') or {}
                entry['to'] = 'end_of_path' if 'exit_region_id' in destination else handle_of(destination.get('node_id')) or 'not set'
        elif node['kind'] == 'for_each':
            iterable = node.get('iterable') or {}
            if iterable.get('kind') == 'input':
                binding = next((item for item in node.get('inputs') or [] if item.get('name') == iterable.get('name')), None)
                entry['over'] = handle_of(((binding or {}).get('source') or {}).get('node_id')) or 'not set'
            elif iterable.get('kind') == 'documents':
                entry['documents'] = len(iterable.get('documents') or [])
            else:
                entry['over'] = 'matching documents, set in the editor'
            entry['max_items'] = node.get('max_items')
        elif node['kind'] == 'repeat_until':
            entry['max_rounds'] = node.get('max_iterations')
            entry['state'] = [slot.get('name') for slot in node.get('state') or []]
            until = node.get('until') or {}
            left = until.get('left') if isinstance(until.get('left'), dict) else {}
            right = until.get('right') if isinstance(until.get('right'), dict) else {}
            if left.get('input') and 'literal' in right:
                entry['stop_when'] = {'state': left['input'], 'is': until.get('op'), 'value': right['literal'],
                                      **({'answer': left['path']} if left.get('path') else {})}
        elif node['kind'] == 'collect':
            source = node.get('source') or {}
            loop = targets.get(source.get('loop_id'))
            binding = next((item for item in ((loop or {}).get('node') or {}).get('body', {}).get('outputs') or []
                            if item.get('name') == source.get('output')), None)
            entry['from'] = handle_of(((binding or {}).get('source') or {}).get('node_id')) or 'not set'
        steps.append(entry)
    return steps

