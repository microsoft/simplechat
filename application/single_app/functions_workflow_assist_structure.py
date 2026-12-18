# functions_workflow_assist_structure.py
"""The task builder's step rules, for Ask AI.

Ask AI adds, moves and removes steps and sets up decisions and loops with the same results as the
task builder, so a step it places is wired like one placed by hand. This module is the Python form
of the builder's edits:

- ``applyWorkflowEdit`` (``workflowAuthoring.ts``): add, move and remove a step.
- ``applyWorkflowBuilderEdit`` (``workflowBuilder.ts``): a step just added reads the result before
  it, and inputs named "previous" follow the line when steps move.
- ``withDecisionSource``, ``withDecisionCondition`` and ``withAnswerCheck`` (``workflowDecision.ts``):
  a decision in plain terms, and the small check step that answers a question about a result.
- ``convertToStructuredWorkflow`` (``workflowFlow.ts``): a plain list of tasks becomes a flow.

``functional_tests/test_workflow_assist_structure_parity.py`` runs the same edits through the
TypeScript and requires identical results. Everything here works on copies and never changes its
arguments. Whether the result can run is left to the server compiler, which checks every
candidate Ask AI returns.
"""

import copy
import math
import re

from functions_workflow_assist_editor import same_editor_value


PREVIOUS_INPUT = 'previous'
DEFAULT_FLOW_LIMITS = {'max_executions': 5000, 'deadline_seconds': 86400}
DEFAULT_LOOP_MAX_ITEMS = 500
MAX_LOOP_ITEMS = 5000
MAX_REPEAT_ITERATIONS = 1000
STEP_KINDS = ('task', 'if', 'route', 'for_each', 'repeat_until', 'collect')
REPEAT_STATE_KINDS = ('text', 'json', 'records', 'document_results')
FLOW_ALIAS_PATTERN = re.compile(r'^[A-Za-z][A-Za-z0-9_-]{0,63}$')
DECISION_COMPARISONS = {
    'boolean': ('eq',),
    'string': ('eq', 'ne'),
    'number': ('eq', 'ne', 'gt', 'gte', 'lt', 'lte'),
}
_LOOP_KINDS = ('for_each', 'repeat_until')


class StructureError(Exception):
    """An edit the builder would refuse, with the reason in plain words."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


# ---------------------------------------------------------------------------
# Reading the outline
# ---------------------------------------------------------------------------

def _rows(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def is_flow_region(value):
    return isinstance(value, dict) and isinstance(value.get('id'), str) and isinstance(value.get('nodes'), list)


def is_flow_binding(value):
    """``isFlowBinding``: an input that names its source, rather than a classic task input."""
    if not isinstance(value, dict) or not isinstance(value.get('source'), dict):
        return False
    source = value['source']
    if source.get('scope') != 'current' or not isinstance(value.get('name'), str):
        return False
    kind = source.get('kind')
    if kind == 'node_output':
        return isinstance(source.get('node_id'), str) and isinstance(source.get('output'), str)
    if kind == 'loop_item':
        return isinstance(source.get('loop_id'), str) and value.get('expected_kind') in ('json', 'any')
    if kind == 'repeat_state':
        return isinstance(source.get('loop_id'), str) and isinstance(source.get('state_name'), str)
    return False


def _children(node):
    if node.get('kind') == 'if':
        return [node['then'], node['else']]
    if node.get('kind') in _LOOP_KINDS:
        return [node['body']]
    return []


def flow_targets(workflow):
    """``indexWorkflowDraft``: every region, step and join by ID, in the order the builder walks them.

    Each entry is ``{kind, id, region, region_id}``, plus ``owner`` (the step holding a region, or
    None for the root) for a region and ``node`` for a step or a join.
    """
    flow = workflow.get('flow')
    if not is_flow_region(flow):
        raise StructureError('This workflow has no steps the builder can read.')
    targets = {}

    def add(entry):
        if entry['id'] in targets:
            raise StructureError(f"The workflow uses the ID {entry['id']} twice.")
        targets[entry['id']] = entry

    def walk(region, owner):
        add({'kind': 'region', 'id': region['id'], 'region': region, 'region_id': region['id'], 'owner': owner})
        for node in region['nodes']:
            add({'kind': 'node', 'id': node['id'], 'node': node, 'region': region, 'region_id': region['id']})
            if node['kind'] == 'if':
                add({'kind': 'join', 'id': node['join']['id'], 'node': node, 'region': region, 'region_id': region['id']})
                walk(node['then'], node)
                walk(node['else'], node)
            elif node['kind'] in _LOOP_KINDS:
                walk(node['body'], node)

    walk(flow, None)
    return targets


def update_region(flow, region_id, update):
    """``updateFlowRegion``: the flow with one region replaced by ``update(region)``."""
    if flow['id'] == region_id:
        return update(flow)
    nodes = []
    for node in flow['nodes']:
        if node['kind'] == 'if':
            node = {**node, 'then': update_region(node['then'], region_id, update),
                    'else': update_region(node['else'], region_id, update)}
        elif node['kind'] in _LOOP_KINDS:
            body = update_region(node['body'], region_id, update)
            outputs = body.get('outputs')
            node = {**node, 'body': {**body, 'outputs': outputs if outputs is not None else []}}
        nodes.append(node)
    return {**flow, 'nodes': nodes}


def flow_task_ids(node):
    """``flowTaskIds``: the tasks a step holds, itself included."""
    if node['kind'] == 'task':
        return [node['task_id']]
    if node['kind'] in ('route', 'collect'):
        return []
    ids = []
    for region in _children(node):
        for child in region['nodes']:
            ids.extend(flow_task_ids(child))
    return ids


def map_steps(workflow, change):
    """``mapSteps``: change every step, inner ones first."""
    if not is_flow_region(workflow.get('flow')):
        return workflow

    def walk(region):
        nodes = []
        for node in region['nodes']:
            if node['kind'] in _LOOP_KINDS:
                node = {**node, 'body': walk(node['body'])}
            elif node['kind'] == 'if':
                node = {**node, 'then': walk(node['then']), 'else': walk(node['else'])}
            nodes.append(change(node))
        return {**region, 'nodes': nodes}

    return {**workflow, 'flow': walk(workflow['flow'])}


def flow_binding(name, node_id, output='authoritative'):
    return {
        'name': name,
        'source': {'kind': 'node_output', 'node_id': node_id, 'output': output, 'scope': 'current'},
        'required': True, 'expected_kind': 'any', 'allow_partial': False,
    }


def loop_item_binding(name, loop_id):
    return {
        'name': name, 'source': {'kind': 'loop_item', 'loop_id': loop_id, 'scope': 'current'},
        'expected_kind': 'json', 'required': True, 'allow_partial': False,
    }


def default_predicate(name=''):
    return {'op': 'eq', 'left': {'input': name, 'path': ''}, 'right': {'literal': True}}


def _task_by_id(workflow, task_id):
    return next((task for task in _rows(workflow.get('tasks')) if task.get('id') == task_id), None)


def flow_producers(workflow):
    """``flowProducers``: each step whose result later steps can read, and its outputs."""
    if not is_flow_region(workflow.get('flow')):
        return []
    result = []
    repeats = {}

    def find(producer_id):
        return next((item for item in result if item['id'] == producer_id), None)

    def resolve(source):
        if source.get('kind') == 'node_output':
            producer = find(source.get('node_id'))
            return next((item for item in producer['outputs'] if item['name'] == source.get('output')), None) if producer else None
        if source.get('kind') == 'repeat_state':
            repeat = repeats.get(source.get('loop_id'))
            slot = next((item for item in repeat['state'] if item.get('name') == source.get('state_name')), None) if repeat else None
            if slot is None:
                return None
            contract = slot['output_contract']
            schema = contract.get('schema') if contract.get('schema') is not None else (
                {'type': 'string'} if contract.get('kind') == 'text' else None
            )
            return {'name': slot['name'], 'kind': contract.get('kind'), 'required': True, 'schema': schema}
        return None

    def walk(region):
        for node in region['nodes']:
            kind = node['kind']
            if kind == 'task':
                task = _task_by_id(workflow, node.get('task_id'))
                if task is None:
                    continue
                contract = task.get('output_contract') if isinstance(task.get('output_contract'), dict) else None
                output_kind = (contract or {}).get('kind') or 'any'
                required = node.get('run_when') is None
                schema = (contract or {}).get('schema')
                outputs = [
                    {'name': 'authoritative', 'kind': output_kind, 'required': required, 'schema': schema},
                    {'name': 'text', 'kind': 'text', 'required': required, 'schema': schema if output_kind == 'text' else None},
                ]
                if output_kind in ('json', 'records', 'document_results'):
                    outputs.append({
                        'name': 'documents' if output_kind == 'document_results' else output_kind,
                        'kind': output_kind, 'required': required, 'schema': schema,
                    })
                result.append({'id': node['id'], 'outputs': outputs})
            elif kind == 'for_each':
                walk(node['body'])
            elif kind == 'repeat_until':
                repeats[node['id']] = node
                walk(node['body'])
                outputs = []
                for item in node.get('exports') or []:
                    binding = next((output for output in node['body'].get('outputs') or [] if output.get('name') == item.get('output')), None)
                    output = resolve(binding['source']) if binding else None
                    outputs.append({
                        'name': item.get('name'),
                        'kind': (output or {}).get('kind') or (binding or {}).get('expected_kind') or 'any',
                        'required': bool(binding and binding.get('required') is True),
                        'schema': (output or {}).get('schema'),
                    })
                result.append({'id': node['id'], 'outputs': outputs})
            elif kind == 'collect':
                contract = node.get('output_contract') or {}
                result.append({'id': node['id'], 'outputs': [
                    {'name': name, 'kind': contract.get('kind'), 'required': True, 'schema': contract.get('schema')}
                    for name in ('authoritative', 'documents' if contract.get('kind') == 'document_results' else 'records')
                ]})
            elif kind == 'if':
                walk(node['then'])
                walk(node['else'])
                outputs = []
                for item in node['join'].get('exports') or []:
                    then_output = resolve({'kind': 'node_output', **(item.get('then') or {})})
                    else_output = resolve({'kind': 'node_output', **(item.get('else') or {})})
                    same_kind = (then_output or {}).get('kind') == (else_output or {}).get('kind')
                    then_schema = (then_output or {}).get('schema')
                    outputs.append({
                        'name': item.get('name'),
                        'kind': ((then_output or {}).get('kind') or item.get('expected_kind')) if same_kind else item.get('expected_kind'),
                        'required': item.get('required'),
                        'schema': then_schema if then_schema is not None and same_editor_value(
                            then_schema, (else_output or {}).get('schema')) else None,
                    })
                result.append({'id': node['join']['id'], 'outputs': outputs})

    walk(workflow['flow'])
    return result


def flow_output(workflow, node_id, output):
    producer = next((item for item in flow_producers(workflow) if item['id'] == node_id), None)
    return next((item for item in producer['outputs'] if item['name'] == output), None) if producer else None


def flow_definite(workflow):
    """``analyzeWorkflowFlow(...).definite``: for each step and region, the steps that always ran before it.

    A Skip ahead step's later target also counts the paths that skip to it, and a branch's end
    counts the paths that skip to the end of that branch.
    """
    definite = {}
    if not is_flow_region(workflow.get('flow')):
        return definite
    tasks = {task.get('id') for task in _rows(workflow.get('tasks'))}

    def combine(paths):
        result = set(paths[0]) if paths else set()
        for path in paths[1:]:
            result &= path
        return result

    def walk(region, incoming, branch=False):
        arriving = {}
        exits = []
        current = incoming
        for index, node in enumerate(region['nodes']):
            current = combine([current, *arriving.get(index, [])])
            definite[node['id']] = set(current)
            kind = node['kind']
            if kind == 'task':
                if node.get('task_id') not in tasks:
                    continue
                current = current | {node['id']} if node.get('run_when') is None else set(current)
            elif kind in _LOOP_KINDS:
                walk(node['body'], current)
                current = current | {node['id']}
            elif kind == 'collect':
                current = current | {node['id']}
            elif kind == 'route':
                target = node.get('target') or {}
                if 'exit_region_id' in target:
                    if branch and target.get('exit_region_id') == region['id']:
                        exits.append(set(current))
                else:
                    position = next((place for place, item in enumerate(region['nodes'])
                                     if item['id'] == target.get('node_id')), -1)
                    if position > index:
                        arriving.setdefault(position, []).append(set(current))
            elif kind == 'if':
                walk(node['then'], current, True)
                walk(node['else'], current, True)
                current = current | {node['join']['id']}
        end = combine([current, *exits])
        definite[region['id']] = end
        return end

    walk(workflow['flow'], set())
    return definite


# ---------------------------------------------------------------------------
# What a step reads: the line before it
# ---------------------------------------------------------------------------

class _Outline:
    def __init__(self, workflow):
        self.targets = flow_targets(workflow)
        self.definite = flow_definite(workflow)


def _decision_result(outline, node):
    """``decisionResult``: what a decision hands on, the last result of the path that ran."""
    ends = []
    for branch in (node['then'], node['else']):
        end = _result_before(outline, branch['id'], len(branch['nodes']))
        source = end['binding']['source'] if isinstance(end, dict) else None
        if (source is not None and source['kind'] == 'node_output'
                and source['node_id'] in outline.definite.get(branch['id'], set())):
            ends.append({'joins': end['joins'], 'source': {'node_id': source['node_id'], 'output': source['output']}})
        else:
            ends.append(None)
    yes, no = ends
    if yes is None or no is None:
        return None
    # Neither path has a step, so the decision hands on what it was given.
    if same_editor_value(yes['source'], no['source']):
        return {'binding': flow_binding(PREVIOUS_INPUT, yes['source']['node_id'], yes['source']['output']), 'joins': yes['joins']}
    return {
        'binding': flow_binding(PREVIOUS_INPUT, node['join']['id'], PREVIOUS_INPUT),
        'joins': {**yes['joins'], **no['joins'], node['id']: {'then': yes['source'], 'else': no['source']}},
    }


def _result_before(outline, region_id, index):
    """``resultBefore``: the result just before a place; ``'none'`` at the start, None when there is no single one."""
    target = outline.targets.get(region_id)
    if target is None or target['kind'] != 'region':
        return None
    nodes = target['region']['nodes']
    for position in range(index - 1, -1, -1):
        node = nodes[position]
        if node['kind'] == 'route':
            continue
        if node['kind'] == 'if':
            return _decision_result(outline, node)
        if (node['kind'] == 'task' and node.get('run_when') is None) or node['kind'] == 'collect':
            return {'binding': flow_binding(PREVIOUS_INPUT, node['id']), 'joins': {}}
        return None
    owner = target['owner']
    if owner is None:
        return 'none'
    if owner['kind'] == 'for_each':
        return {'binding': loop_item_binding('item', owner['id']), 'joins': {}}
    owner_target = outline.targets.get(owner['id'])
    return _result_before_step(outline, owner_target) if owner_target and owner_target['kind'] == 'node' else None


def _result_before_step(outline, target):
    nodes = target['region']['nodes']
    index = next((place for place, node in enumerate(nodes) if node['id'] == target['id']), -1)
    return _result_before(outline, target['region_id'], index)


def _follows_the_line(workflow, node):
    """``followsTheLine``: the input named "previous" that reads a step's whole result."""
    task = _task_by_id(workflow, node.get('task_id')) if node['kind'] == 'task' else None
    if node['kind'] == 'task' and (node.get('run_when') is not None or (task is not None and task.get('publication') is not None)):
        return None
    if task is not None:
        inputs = [item for item in (task.get('inputs') or []) if is_flow_binding(item)]
    elif node['kind'] in ('if', 'route'):
        inputs = node.get('inputs') or []
    else:
        inputs = []
    binding = next((item for item in inputs if item.get('name') == PREVIOUS_INPUT), None)
    if (binding is not None and binding['source'].get('kind') == 'node_output'
            and binding['source'].get('output') in ('authoritative', PREVIOUS_INPUT) and binding.get('expected_kind') == 'any'):
        return binding
    return None


def _with_joins(workflow, joins):
    """``withJoins``: decisions hand on the results in ``joins``, through an output named "previous"."""
    if not joins:
        return workflow

    def change(node):
        sources = joins.get(node['id']) if node['kind'] == 'if' else None
        if sources is None:
            return node
        output = {'name': PREVIOUS_INPUT, 'expected_kind': 'any', 'required': True, **sources}
        exports = node['join'].get('exports') or []
        known = any(item.get('name') == PREVIOUS_INPUT for item in exports)
        exports = [output if item.get('name') == PREVIOUS_INPUT else item for item in exports] if known else [*exports, output]
        return {**node, 'join': {**node['join'], 'exports': exports}}

    return map_steps(workflow, change)


def _follow_lines(before, after):
    """``followLines``: inputs named "previous" stay on the step before them after a move."""
    joins = {}
    old = _Outline(before)
    current = _Outline(after)
    for target in current.targets.values():
        previous = old.targets.get(target['id'])
        if (target['kind'] != 'node' or target['node']['kind'] != 'if' or previous is None
                or previous['kind'] != 'node' or previous['node']['kind'] != 'if'):
            continue
        kept = next((item for item in previous['node']['join'].get('exports') or [] if item.get('name') == PREVIOUS_INPUT), None)
        was = _decision_result(old, previous['node']) if kept is not None else None
        sources = was['joins'].get(target['id']) if isinstance(was, dict) else None
        if kept is None or sources is None or not same_editor_value(sources, {'then': kept.get('then'), 'else': kept.get('else')}):
            continue
        now = _decision_result(current, target['node'])
        if isinstance(now, dict):
            joins.update(now['joins'])
    changed = {}
    for target in current.targets.values():
        previous = old.targets.get(target['id'])
        if target['kind'] != 'node' or previous is None or previous['kind'] != 'node':
            continue
        binding = _follows_the_line(after, target['node'])
        was = _result_before_step(old, previous) if binding is not None else None
        if binding is None or not isinstance(was, dict) or not same_editor_value(was['binding']['source'], binding['source']):
            continue
        now = _result_before_step(current, target)
        if now is None:
            continue
        if now == 'none':
            # A decision still has to look at something, so it keeps its choice and shows the problem.
            if target['node']['kind'] == 'task':
                changed[target['id']] = (binding, None)
            continue
        source = now['binding']['source']
        if same_editor_value(source, binding['source']) or (
                source['kind'] == 'node_output' and source['node_id'] not in current.definite.get(target['id'], set())):
            continue
        joins.update(now['joins'])
        changed[target['id']] = (
            binding, {**binding, 'source': source} if source['kind'] == 'node_output' else {**now['binding'], 'name': binding['name']},
        )
    if not changed:
        return _with_joins(after, joins)

    def rewrite(step_id, inputs):
        old_binding, new_binding = changed[step_id]
        result = []
        for item in inputs:
            if item is not old_binding:
                result.append(item)
            elif new_binding is not None:
                result.append(new_binding)
        return result

    step_of = {
        target['node']['task_id']: target['id'] for target in current.targets.values()
        if target['kind'] == 'node' and target['node']['kind'] == 'task'
    }
    tasks = [
        {**task, 'inputs': rewrite(step_of[task.get('id')], task.get('inputs') or [])}
        if step_of.get(task.get('id')) in changed else task
        for task in after.get('tasks') or []
    ]
    moved = map_steps({**after, 'tasks': tasks}, lambda node: (
        {**node, 'inputs': rewrite(node['id'], node.get('inputs') or [])}
        if node['kind'] in ('if', 'route') and node['id'] in changed else node
    ))
    return _with_joins(moved, joins)


def _with_starting_inputs(workflow, node_id):
    """``withStartingInputs``: a step just added reads the result it would be expected to read."""
    targets = flow_targets(workflow)
    target = targets.get(node_id)
    if target is None or target['kind'] != 'node':
        return workflow
    nodes = target['region']['nodes']
    index = next(place for place, node in enumerate(nodes) if node['id'] == node_id)

    def replace(value):
        return {**workflow, 'flow': update_region(workflow['flow'], target['region_id'], lambda region: {
            **region, 'nodes': [value if node['id'] == node_id else node for node in region['nodes']],
        })}

    node = target['node']
    if node['kind'] == 'collect':
        loop = next((item for item in reversed(nodes[:index]) if item['kind'] == 'for_each'), None)
        if loop is None:
            return workflow
        outputs = loop['body'].get('outputs') or []
        return replace({**node, 'source': {'loop_id': loop['id'], 'output': outputs[0].get('name', '') if outputs else ''}})
    outline = _Outline(workflow)
    before = _result_before_step(outline, target)
    if not isinstance(before, dict):
        return workflow
    binding, joins = before['binding'], before['joins']
    source = binding['source']
    if source['kind'] == 'node_output' and source['node_id'] not in outline.definite.get(node_id, set()):
        return workflow
    if node['kind'] == 'task':
        return _with_joins({**workflow, 'tasks': [
            {**task, 'inputs': [binding]} if task.get('id') == node['task_id'] else task for task in workflow['tasks']
        ]}, joins)
    if node['kind'] in ('if', 'route'):
        return _with_joins(replace({**node, 'inputs': [binding], 'condition': default_predicate(binding['name'])}), joins)
    if node['kind'] == 'for_each' and source['kind'] == 'node_output':
        producer = targets.get(source['node_id'])
        contract = None
        if producer is not None and producer['kind'] == 'node':
            if producer['node']['kind'] == 'collect':
                contract = producer['node'].get('output_contract')
            elif producer['node']['kind'] == 'task':
                contract = (_task_by_id(workflow, producer['node']['task_id']) or {}).get('output_contract')
        if isinstance(contract, dict) and contract.get('kind') in ('records', 'document_results') and not contract.get('allow_partial'):
            return replace({
                **node, 'inputs': [{**binding, 'name': 'items', 'expected_kind': contract['kind']}],
                'iterable': {'kind': 'input', 'name': 'items'},
            })
    return workflow


# ---------------------------------------------------------------------------
# Edits
# ---------------------------------------------------------------------------

def loop_limit(options):
    """``workflowLoopLimit``: the administrator's default number of items a For each takes."""
    limit = ((options or {}).get('flow_limits') or {}).get('max_loop_items')
    return limit if isinstance(limit, int) and not isinstance(limit, bool) and 1 <= limit <= MAX_LOOP_ITEMS else DEFAULT_LOOP_MAX_ITEMS


def new_task(workflow, task_id):
    """``createWorkflowTask``, with the ID it is given."""
    index = len(workflow.get('tasks') or [])
    return {
        'id': task_id, 'type': 'instructions', 'name': f'Task {index + 1}', 'instructions': '',
        'order': index + 1, 'runner': {'type': 'inherit'},
    }


def _new_step(kind, task, options):
    step_id = task['id'] if kind == 'task' else f"{kind}-{task['id']}"
    if kind == 'task':
        return {'id': step_id, 'kind': 'task', 'task_id': task['id']}
    if kind == 'if':
        return {
            'id': step_id, 'kind': 'if', 'inputs': [], 'condition': default_predicate(),
            'then': {'id': f"then-{task['id']}", 'nodes': []}, 'else': {'id': f"else-{task['id']}", 'nodes': []},
            'join': {'id': f"join-{task['id']}", 'exports': []},
        }
    if kind == 'route':
        return {'id': step_id, 'kind': 'route', 'inputs': [], 'condition': default_predicate(), 'target': {'node_id': ''}}
    if kind == 'for_each':
        return {
            'id': step_id, 'kind': 'for_each', 'inputs': [], 'iterable': {'kind': 'documents', 'documents': []},
            'item_key': 'source_identity', 'max_items': loop_limit(options),
            'body': {'id': f"body-{task['id']}", 'nodes': [], 'outputs': []},
        }
    if kind == 'repeat_until':
        # The builder leaves the rounds unset (NaN, saved as null) until the author chooses them.
        return {
            'id': step_id, 'kind': 'repeat_until', 'max_iterations': None, 'state': [],
            'body': {'id': f"body-{task['id']}", 'nodes': [], 'outputs': []}, 'until': default_predicate(), 'exports': [],
        }
    return {
        'id': step_id, 'kind': 'collect', 'source': {'loop_id': '', 'output': ''},
        'output_contract': {'kind': 'records', 'require_complete_coverage': True, 'allow_partial': False},
    }


def _insert(nodes, node, before_id):
    nodes = list(nodes)
    position = len(nodes) if before_id is None else next(place for place, item in enumerate(nodes) if item['id'] == before_id)
    nodes.insert(position, node)
    return nodes


def add_step(workflow, region_id, kind, before_id, task_id, options=None):
    """Add a step the way the builder does. Returns ``(workflow, step_id)``.

    ``task_id`` is the new task's ID; every kind takes one, and other steps build their IDs from it.
    """
    if kind not in STEP_KINDS:
        raise StructureError('Choose a kind of step the builder has.')
    targets = flow_targets(workflow)
    destination = targets.get(region_id)
    if destination is None or destination['kind'] != 'region':
        raise StructureError('That place is no longer in the workflow.')
    if before_id is not None and not any(node['id'] == before_id for node in destination['region']['nodes']):
        raise StructureError('That place is no longer in the workflow.')
    task = {**new_task(workflow, task_id), 'inputs': [],
            'reference_ids': [reference.get('id') for reference in _rows(workflow.get('reference_inputs'))]}
    node = _new_step(kind, task, options)
    added = {
        **workflow,
        'tasks': [*workflow['tasks'], task] if kind == 'task' else workflow['tasks'],
        'flow': update_region(workflow['flow'], region_id, lambda region: {
            **region, 'nodes': _insert(region['nodes'], node, before_id),
        }),
    }
    return _follow_lines(workflow, _with_starting_inputs(added, node['id'])), node['id']


def move_step(workflow, step_id, region_id, before_id):
    """Move a step the way the builder does; its "previous" inputs and the ones after it follow the line."""
    targets = flow_targets(workflow)
    target = targets.get(step_id)
    if target is None or target['kind'] != 'node':
        raise StructureError('That step is no longer in the workflow.')
    destination = targets.get(region_id)
    if destination is None or destination['kind'] != 'region':
        raise StructureError('That place is no longer in the workflow.')
    if before_id == step_id and target['region_id'] == destination['id']:
        return workflow
    ancestor = destination
    while ancestor is not None:
        if ancestor['id'] == step_id:
            raise StructureError('A step cannot be moved inside itself.')
        if ancestor['kind'] == 'region':
            ancestor = targets.get(ancestor['owner']['id']) if ancestor['owner'] is not None else None
        else:
            ancestor = targets.get(ancestor['region_id'])
    if before_id is not None and not any(node['id'] == before_id for node in destination['region']['nodes']):
        raise StructureError('That place is no longer in the workflow.')
    removed = update_region(workflow['flow'], target['region_id'], lambda region: {
        **region, 'nodes': [node for node in region['nodes'] if node['id'] != step_id],
    })
    moved = {**workflow, 'flow': update_region(removed, destination['id'], lambda region: {
        **region, 'nodes': _insert(region['nodes'], target['node'], before_id),
    })}
    if same_editor_value(workflow, moved):
        return workflow
    return _follow_lines(workflow, moved)


def remove_step(workflow, step_id):
    """Remove a step and every task inside it; the steps after it follow the line."""
    targets = flow_targets(workflow)
    target = targets.get(step_id)
    if target is None or target['kind'] != 'node':
        raise StructureError('That step is no longer in the workflow.')
    task_ids = set(flow_task_ids(target['node']))
    removed = {
        **workflow,
        'tasks': [task for task in workflow['tasks'] if task.get('id') not in task_ids],
        'flow': update_region(workflow['flow'], target['region_id'], lambda region: {
            **region, 'nodes': [node for node in region['nodes'] if node['id'] != step_id],
        }),
    }
    return _follow_lines(workflow, removed)


def replace_step(workflow, value):
    """Change a step's own settings, keeping its place, kind and the steps inside it."""
    target = flow_targets(workflow).get(value['id'])
    if target is None or target['kind'] != 'node':
        raise StructureError('That step is no longer in the workflow.')
    return {**workflow, 'flow': update_region(workflow['flow'], target['region_id'], lambda region: {
        **region, 'nodes': [value if node['id'] == value['id'] else node for node in region['nodes']],
    })}


def set_region_outputs(workflow, region_id, outputs):
    """What a loop's steps hand on to the steps after it."""
    target = flow_targets(workflow).get(region_id)
    if target is None or target['kind'] != 'region' or (target['owner'] or {}).get('kind') == 'if':
        raise StructureError('Only a loop or the whole workflow hands on results.')
    return {**workflow, 'flow': update_region(workflow['flow'], region_id, lambda region: {**region, 'outputs': outputs})}


def convert_to_structured(workflow, root_id):
    """``convertToStructuredWorkflow``: a plain list of tasks becomes a flow with the same meaning."""
    if (workflow.get('definition_version') or 0) > 2:
        raise StructureError('Only a plain list of tasks can be converted.')
    tasks = workflow.get('tasks') or []
    strategy = (workflow.get('error_handling') or {}).get('strategy')
    if strategy == 'continue' and any(index > 0 and task.get('inputs') is None for index, task in enumerate(tasks)):
        raise StructureError(
            'Choose explicit task inputs before converting a continue-on-error workflow. Automatic previous-successful '
            'bindings cannot be converted without changing their meaning.'
        )
    converted = copy.deepcopy(workflow)
    inherited = None
    action = converted.get('document_action')
    if isinstance(action, dict):
        if action.get('type') not in ('none', 'search', 'analyze', 'comparison', 'merge'):
            raise StructureError('Choose an explicit supported document action before converting this workflow.')
        inherited = copy.deepcopy(action)
    references = [reference.get('id') for reference in _rows(converted.get('reference_inputs'))]
    result = []
    for index, task in enumerate(converted.get('tasks') or []):
        previous = converted['tasks'][index - 1] if index > 0 else None
        inputs = task.get('inputs')
        if inputs is None:
            inputs = [{
                'name': 'previous', 'task_id': previous['id'], 'output': 'authoritative',
                'required': True, 'expected_kind': 'any',
            }] if previous else []
        bindings = []
        for binding in inputs:
            if is_flow_binding(binding):
                bindings.append(binding)
                continue
            producer = _task_by_id(converted, binding.get('task_id')) or {}
            bindings.append({
                **flow_binding(binding.get('name'), binding.get('task_id'), binding.get('output')),
                'required': binding.get('required'),
                'expected_kind': binding.get('expected_kind'),
                'allow_partial': (producer.get('output_contract') or {}).get('allow_partial') is True,
            })
        document_action = task.get('document_action')
        if document_action is None:
            document_action = inherited if index == 0 and inherited is not None else {'type': 'none'}
        result.append({
            **task, 'inputs': bindings,
            'reference_ids': task['reference_ids'] if task.get('reference_ids') is not None else list(references),
            'document_action': document_action,
        })
    converted['tasks'] = result
    converted['definition_version'] = 3
    converted['durable_execution'] = True
    converted['limits'] = dict(DEFAULT_FLOW_LIMITS)
    converted['flow'] = {
        'id': root_id, 'nodes': [{'id': task['id'], 'kind': 'task', 'task_id': task['id']} for task in result], 'outputs': [],
    }
    return converted


# ---------------------------------------------------------------------------
# Decisions in plain terms (workflowDecision.ts)
# ---------------------------------------------------------------------------

def scalar_schema_fields(schema):
    """``scalarSchemaFields``: the plain values a result declares, as JSON pointers."""
    fields = []

    def walk(value, path, depth):
        if depth > 12:
            return
        types = value.get('type') if isinstance(value.get('type'), list) else [value.get('type')]
        if types and all(str(item) in ('boolean', 'number', 'integer', 'string', 'null') for item in types if item is not None) \
                and all(item is not None for item in types):
            field = {'path': path, 'type': ' | '.join(str(item) for item in types)}
            if isinstance(value.get('enum'), list):
                field['values'] = [
                    item for item in value['enum']
                    # Number.isFinite: a number that is neither NaN nor infinite.
                    if item is None or isinstance(item, (str, bool)) or isinstance(item, int) or (isinstance(item, float) and math.isfinite(item))
                ]
            fields.append(field)
        properties = value.get('properties')
        if isinstance(properties, dict):
            for name, child in properties.items():
                if isinstance(child, dict):
                    walk(child, f"{path}/{name.replace('~', '~0').replace('/', '~1')}", depth + 1)

    if isinstance(schema, dict):
        walk(schema, '', 0)
    return fields


def answer_label(path):
    """``builderAnswerLabel``: `/risky_clauses` reads "risky clauses"."""
    return path[1:].replace('/', ' · ').replace('~1', '/').replace('~0', '~').replace('_', ' ')


_COMPARISON_WORDS = {'eq': 'is', 'ne': 'is not', 'gt': 'is more than', 'gte': 'is at least', 'lt': 'is less than', 'lte': 'is at most'}


def _simple_condition_text(condition):
    """``builderConditionText`` for a comparison of one answer, or '' for anything longer."""
    if not isinstance(condition, dict):
        return ''
    left = condition.get('left') if isinstance(condition.get('left'), dict) else {}
    right = condition.get('right') if isinstance(condition.get('right'), dict) else {}
    if 'input' not in left or not left.get('path') or 'literal' not in right or condition.get('op') not in _COMPARISON_WORDS:
        return ''
    literal = right['literal']
    value = 'yes' if literal is True else 'no' if literal is False else 'empty' if literal is None else (
        str(literal) if not isinstance(literal, float) or not literal.is_integer() else str(int(literal)))
    return f"{answer_label(left['path'])} {_COMPARISON_WORDS[condition['op']]} {value}"


def step_title(workflow, node_id):
    """``builderStepTitle`` for the step a result comes from (a decision's join is the decision)."""
    targets = flow_targets(workflow)
    target = targets.get(node_id)
    if target is not None and target['kind'] == 'join':
        target = targets.get(target['node']['id'])
    if target is None or target['kind'] != 'node':
        return ''
    node = target['node']
    kind = node['kind']
    if kind == 'task':
        task = _task_by_id(workflow, node.get('task_id'))
        return ((task or {}).get('name') or '').strip() or 'Untitled task'
    if kind == 'if':
        text = _simple_condition_text(node.get('condition'))
        if not text:
            return 'New decision'
        text = text[:-len(' is yes')] if text.endswith(' is yes') else text
        return f'{text[:1].upper()}{text[1:]}?'
    if kind == 'route':
        destination = node.get('target') or {}
        if 'exit_region_id' in destination:
            return 'Skip to the end of this path'
        title = step_title(workflow, destination.get('node_id'))
        return f'Skip ahead to "{title}"' if title else 'Skip ahead'
    if kind == 'collect':
        return 'Gather results'
    if kind == 'repeat_until':
        text = _simple_condition_text(node.get('until'))
        return f'Repeat until {text}' if text else 'Repeat until'
    iterable = node.get('iterable') or {}
    if iterable.get('kind') == 'workspace_query':
        return 'For each matching document'
    if iterable.get('kind') == 'documents':
        count = len(iterable.get('documents') or [])
        return f"For each of {count} {'document' if count == 1 else 'documents'}" if count else 'For each'
    binding = next((item for item in node.get('inputs') or [] if item.get('name') == iterable.get('name')), None)
    source = (binding or {}).get('source') or {}
    title = step_title(workflow, source.get('node_id')) if source.get('kind') == 'node_output' else ''
    return f'For each result of "{title}"' if title else 'For each'


def answers_of(schema):
    answers = []
    for field in scalar_schema_fields(schema):
        kind = 'number' if field['type'] == 'integer' else field['type']
        if not field['path'] or kind not in ('boolean', 'number', 'string'):
            continue
        answer = {'path': field['path'], 'type': kind, 'label': answer_label(field['path'])}
        values = [value for value in field.get('values') or [] if isinstance(value, str)]
        if values:
            answer['values'] = values
        answers.append(answer)
    return answers


def decision_sources(workflow, step_id):
    """``decisionSources``: the results a decision can look at, those of steps that always run before it."""
    if not is_flow_region(workflow.get('flow')):
        return []
    definite = flow_definite(workflow).get(step_id, set())
    sources = []
    for producer in flow_producers(workflow):
        if producer['id'] not in definite:
            continue
        output = next((item for item in producer['outputs'] if answers_of(item.get('schema'))), None) or (
            producer['outputs'][0] if producer['outputs'] else None)
        if output is None:
            continue
        answers = answers_of(output.get('schema'))
        sources.append({'node_id': producer['id'], 'output': output['name'], 'answers': answers, 'checkable': not answers})
    return sources


def decision_value_for(answer):
    if answer['type'] == 'boolean':
        return True
    if answer['type'] == 'number':
        return 0
    return (answer.get('values') or [''])[0]


def with_decision_source(workflow, node, source):
    """``withDecisionSource``: point a decision at a result, and at its first answer when it has one."""
    inputs = node.get('inputs') or []
    name = inputs[0]['name'] if len(inputs) == 1 else PREVIOUS_INPUT
    binding = flow_binding(name, source['node_id'], source['output'])
    output = flow_output(workflow, source['node_id'], source['output'])
    if source['output'] != 'authoritative' and output is not None and output.get('kind'):
        binding = {**binding, 'expected_kind': output['kind']}
    answers = source['answers']
    condition = {
        'op': 'eq', 'left': {'input': name, 'path': answers[0]['path']}, 'right': {'literal': decision_value_for(answers[0])},
    } if answers else default_predicate(name)
    return {**node, 'inputs': [binding], 'condition': condition}


def with_decision_condition(node, path, op, value):
    """``withDecisionCondition``: what the decision checks in the result it looks at."""
    inputs = node.get('inputs') or []
    if len(inputs) != 1:
        return node
    return {**node, 'condition': {'op': op, 'left': {'input': inputs[0]['name'], 'path': path}, 'right': {'literal': value}}}


def answer_field_name(text):
    """``answerFieldName``: "Risky clauses?" is saved as `risky_clauses`."""
    name = re.sub(r'[^a-z0-9]+', '_', text.strip().lower())
    name = re.sub(r'^[^a-z]+|_+$', '', name)[:64]
    name = re.sub(r'_+$', '', name)
    return name if FLOW_ALIAS_PATTERN.match(name) else ''


def with_answer_check(workflow, decision_id, source_id, source_label, question, answer_type, choices, task_id):
    """``withAnswerCheck``: a small check step, just before the decision, that answers a question about a result.

    The step it reads is left as it was. Returns ``(workflow, check_step_id)``.
    """
    name = answer_field_name(question)
    if not name:
        raise StructureError('Ask the question in words, such as "Risky clauses found?".')
    targets = flow_targets(workflow)
    decision = targets.get(decision_id)
    if decision is None or decision['kind'] != 'node' or decision['node']['kind'] not in ('if', 'route'):
        raise StructureError('Only a decision or a Skip ahead step checks an answer.')
    base = new_task(workflow, task_id)
    asked = re.sub(r'[?.!\s]+$', '', question.strip())
    kind_text = 'yes or no' if answer_type == 'boolean' else 'a number' if answer_type == 'number' else f"one of: {', '.join(choices)}"
    check = {
        **base, 'name': f'{asked}?', 'inputs': [flow_binding('result', source_id, 'authoritative')],
        'instructions': f'Read the result of "{source_label}" and answer: {asked}? Answer with {kind_text} in {name}, and nothing else.',
        # It reads only the result it is given: no shared documents, no document action and no tools.
        'reference_ids': [], 'document_action': {'type': 'none'},
        'chat_execution': {'version': 1, 'mode': 'off', 'required_capabilities': [], 'visual_requirements': []},
        'output_contract': {
            'kind': 'json', 'require_complete_coverage': False, 'allow_partial': False,
            'schema': {'type': 'object', 'additionalProperties': False, 'required': [name], 'properties': {
                name: {'type': 'string', 'enum': list(choices)} if answer_type == 'choice' else {'type': answer_type},
            }},
        },
    }
    answer = {'path': f'/{name}', 'label': answer_label(f'/{name}'), 'type': 'string' if answer_type == 'choice' else answer_type}
    if answer_type == 'choice':
        answer['values'] = list(choices)
    looking = with_decision_source(workflow, decision['node'], {
        'node_id': base['id'], 'output': 'json', 'answers': [answer], 'checkable': False,
    })
    looking = {**looking, 'inputs': [{**item, 'expected_kind': 'json'} for item in looking['inputs']]}
    return {
        **workflow, 'tasks': [*workflow['tasks'], {**check, 'order': len(workflow['tasks']) + 1}],
        'flow': update_region(workflow['flow'], decision['region_id'], lambda region: {
            **region, 'nodes': [
                replacement for item in region['nodes'] for replacement in (
                    [{'id': base['id'], 'kind': 'task', 'task_id': base['id']}, looking] if item['id'] == decision_id else [item]
                )
            ],
        }),
    }, base['id']
