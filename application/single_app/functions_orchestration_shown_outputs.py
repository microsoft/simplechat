# functions_orchestration_shown_outputs.py
"""What a step showed the person that a later turn can change, and what it was made from.

Version: 1.0.262
Implemented in: 1.0.230

A map an action drew, a chart, an operation in an outside service, a generated image and a
rendered file are each shown to the person. A later turn that changes one ("label the whole
plan") has to start from it. Before 1.0.230 nothing said which earlier result held such an
output or what it was made from, so a planner could plan the change with no input at all:
run 24, USFS-03 turn 4, an action asked in words to "update the existing plan" and given
nothing to update drew a map with one marker.

This module holds one table and these readers:

- ``CAPABILITY_SHOWN_OUTPUTS``: every capability of the registry, by how a completed step of it
  yields outputs, which typed argument names the thing that made them, and what a later turn
  that uses the same maker is held to. A test fails when a capability is added without a row.
- ``step_shown_outputs``: a completed step's outputs as ``{kind, digest, key}``, read from typed
  results (a tool's ``render_type``, a chart block, operation receipts, an image result, a
  committed file), never from text. The shape is the turn ledger's ``artifact`` field.
- ``step_maker``: what made a step's outputs, as the plan's own typed values.
- ``step_made_from``: the earlier results a step read, by the alias a later turn offers them as.
- ``earlier_output_facts``: the planner's facts about an offered earlier result.
- ``run_named_outputs``: everything one run gave the person that a later request can act on, its
  answer included, with the results that hold each and its maker (from 1.0.262).

Content is never copied: it stays in the step's retained result, the image store or the file
store. Only kinds, digests, keys and aliases are recorded.
"""

import hashlib
import json

from functions_orchestration_result_contracts import ResultRef, TaskResult, canonical_digest
from functions_orchestration_visuals import is_inline_chart_citation


OUTPUT_KIND_MAP = 'map'
OUTPUT_KIND_SHARED_MAP = 'shared_map'
OUTPUT_KIND_CHART = 'chart'
OUTPUT_KIND_OPERATION = 'operation'
OUTPUT_KIND_IMAGE = 'image'
OUTPUT_KIND_FILE = 'file'
# The answer itself: not a shown output of a step (``compose`` has no row below), but something a
# later request can act on (``run_named_outputs``; from 1.0.262).
OUTPUT_KIND_ANSWER = 'answer'
SHOWN_OUTPUT_KINDS = (
    OUTPUT_KIND_MAP, OUTPUT_KIND_SHARED_MAP, OUTPUT_KIND_CHART, OUTPUT_KIND_OPERATION,
    OUTPUT_KIND_IMAGE, OUTPUT_KIND_FILE,
)

# Every ``render_type`` a tool of this application returns, by the kind of output it shows.
# The values are the plugins' own constants (functions_azure_maps.AZURE_MAPS_RENDER_TYPE and
# functions_shared_maps.SHARED_MAP_CHANGE_RENDER_TYPE), written here so this module stays
# below those Cosmos- and settings-bound modules. A test fails when a plugin adds a render
# type that has no kind.
RENDER_TYPE_KINDS = {
    'azure_maps_openlayers': OUTPUT_KIND_MAP,
    'shared_map_change': OUTPUT_KIND_SHARED_MAP,
    # A list of scenes is shown but is not an output a later turn changes in place. With a kind, the
    # next search, however unrelated, would be held to the list before it
    # (functions_planetary_computer.PLANETARY_COMPUTER_SCENES_RENDER_TYPE).
    'imagery_search_results': None,
}

# How a later turn that uses the same maker is held to an earlier output.
# ``bind``: the step reads its inputs as context beside its own task, so the plan must bind the
# earlier output, or a result it was made from. A step that makes something unrelated is
# refused once and then reads the earlier output as one more input.
# ``facts``: the step's inputs become the new output's content (an image's prompt, a file's
# rows). Binding an unrelated earlier output would put it into the new one, so the planner is
# given the facts and no rule holds the plan to them.
LATER_CHANGE_BIND = 'bind'
LATER_CHANGE_FACTS = 'facts'

_TOOL_RESULTS = 'tool_results'
_IMAGE = 'image'
_FILE = 'file'

# One row per registry capability. ``None``: the capability shows nothing a later turn changes
# in place. A compose step's answer is marked as shown by ``shown_to_the_user_as_an_answer``
# (services); the results files are rendered from are named by ``rendered_as``; a workflow's
# proposal, run, results and hand-off are never offered to a later plan
# (``discover_result_aliases``), so nothing here could bind them.
CAPABILITY_SHOWN_OUTPUTS = {
    'action_invoke': {'reader': _TOOL_RESULTS, 'maker_argument': 'action_ref', 'later_change': LATER_CHANGE_BIND},
    'agent_invoke': {'reader': _TOOL_RESULTS, 'maker_argument': 'agent_name', 'later_change': LATER_CHANGE_BIND},
    'generate_image': {'reader': _IMAGE, 'maker_argument': None, 'later_change': LATER_CHANGE_FACTS},
    'render_file': {'reader': _FILE, 'maker_argument': 'output_format', 'later_change': LATER_CHANGE_FACTS},
    'document_search': None,
    'document_analyze': None,
    'document_compare': None,
    'tabular_analyze': None,
    'tabular_inspect': None,
    'tabular_merge': None,
    'document_merge': None,
    'document_inspect': None,
    'document_create_from_reference': None,
    'document_refresh': None,
    'web_search': None,
    'url_fetch': None,
    'deep_research': None,
    'compose': None,
    'workflow_propose': None,
    'workflow_run': None,
    'workflow_results': None,
    'workflow_handoff': None,
    'conversation_search': None,
    'conversation_read': None,
    'conversation_send': None,
}

# Bounds on what one step or one fact names.
MAX_OUTPUTS_PER_STEP = 20
MAX_MADE_FROM = 8
MAX_RENDERED_AS = 4
MAX_NAMED_OUTPUTS = 12
OUTPUT_NAME_MAX = 120
FILE_NAME_MAX = 120
RESULT_ALIAS_PREFIX = 'saved_'


def result_alias(reference):
    """The alias a later turn offers a result as: one name for one result in every turn."""
    value = reference.to_dict() if isinstance(reference, ResultRef) else reference
    return f'{RESULT_ALIAS_PREFIX}{canonical_digest(value)[:48]}'


def answer_as_saved(run, message):
    """Whether a reply still shows the text its run saved, its notes included.

    An edited, masked or removed answer does not. The kept original must then never be read in
    its place, so no plan is given it or told to read it.
    """
    saved = run.get('message')
    return isinstance(saved, str) and message is not None and (
        saved.strip() == str(message.get('content') or '').strip()
    )


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, default=str).encode('utf-8'),
    ).hexdigest()


def _function_result(citation):
    value = citation.get('function_result') if isinstance(citation, dict) else None
    if isinstance(value, str) and value[:1] == '{':
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def _tool_output_kind(citation):
    result = _function_result(citation)
    if result is None:
        return None
    kind = RENDER_TYPE_KINDS.get(result.get('render_type'))
    if kind is not None:
        return kind
    if is_inline_chart_citation({**citation, 'function_result': result}):
        return OUTPUT_KIND_CHART
    return None


def step_shown_outputs(step, result):
    """The outputs a completed step showed, as ``[{kind, digest, key}]``, at most 20.

    ``key`` is ``<step_id>/<n>``: the output's place in its step. ``digest`` is the SHA-256 of
    the typed result the output was read from, so the same map read again has the same digest.
    """
    row = CAPABILITY_SHOWN_OUTPUTS.get((step or {}).get('capability_id'))
    if not row or not isinstance(result, dict):
        return []
    found = []
    if row['reader'] == _TOOL_RESULTS:
        for citation in result.get('citations') or ():
            kind = _tool_output_kind(citation)
            if kind is not None:
                found.append((kind, _digest(_function_result(citation))))
        receipts = result.get('operation_receipts')
        if isinstance(receipts, list) and receipts:
            found.append((OUTPUT_KIND_OPERATION, _digest(receipts)))
    elif row['reader'] == _IMAGE:
        task = result.get('task_result')
        for reference in getattr(task, 'outputs', None) or ():
            if reference.output_name == 'image':
                found.append((OUTPUT_KIND_IMAGE, canonical_digest(reference.to_dict())))
    elif row['reader'] == _FILE:
        for card in result.get('artifacts') or ():
            if isinstance(card, dict) and card.get('output_id'):
                found.append((OUTPUT_KIND_FILE, _digest([card.get('output_id'), card.get('output_format')])))
    step_id = step.get('step_id')
    return [
        {'kind': kind, 'digest': digest, 'key': f'{step_id}/{position}'}
        for position, (kind, digest) in enumerate(found[:MAX_OUTPUTS_PER_STEP], 1)
    ]


def step_maker(step):
    """What makes a step's outputs, as the plan's typed values, or None.

    ``{"capability_id": "action_invoke", "action_ref": "<ref>"}``: two steps with the same maker
    make the same kind of thing in the same place.
    """
    if not isinstance(step, dict):
        return None
    row = CAPABILITY_SHOWN_OUTPUTS.get(step.get('capability_id'))
    if not row:
        return None
    maker = {'capability_id': step['capability_id']}
    name = row['maker_argument']
    if name:
        arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
        value = arguments.get(name)
        if not isinstance(value, str) or not value:
            return None
        maker[name] = value
    return maker


def _bindings(step):
    inputs = step.get('inputs') if isinstance(step.get('inputs'), dict) else {}
    for declared in inputs.values():
        binding = declared.get('binding') if isinstance(declared, dict) else None
        if isinstance(binding, dict):
            yield binding


def _task_output_alias(run, step_id, output_name):
    """The alias of one output of a step of ``run``, from the run's own saved results."""
    tasks = run.get('task_results') if isinstance(run.get('task_results'), dict) else {}
    value = tasks.get(step_id)
    if value is None:
        return None
    try:
        task = TaskResult.from_dict(value)
    except Exception:
        # A result that cannot be read names nothing; it is refused where results are admitted.
        return None
    for reference in task.outputs:
        if output_name is None or reference.output_name == output_name:
            return result_alias(reference)
    return None


def step_made_from(run, step_id):
    """The earlier results one step of ``run`` read, by their aliases, in plan order.

    Read from the run's saved plan: a binding to an earlier result names its alias; a binding
    to another step of the run names that step's output. Every alias is the one a later turn
    offers the same result as (``result_alias``).
    """
    steps = {
        step.get('step_id'): step for step in (run.get('plan') or {}).get('steps') or ()
        if isinstance(step, dict)
    }
    step = steps.get(step_id)
    if step is None:
        return []
    found = []
    for binding in _bindings(step):
        alias = binding.get('existing_result')
        if isinstance(alias, str) and alias.startswith(RESULT_ALIAS_PREFIX):
            found.append(alias)
        elif isinstance(binding.get('step_id'), str):
            alias = _task_output_alias(run, binding['step_id'], binding.get('output_name'))
            if alias is not None:
                found.append(alias)
    return list(dict.fromkeys(found))


def _execution_step(run, step_id):
    for record in run.get('execution_steps') or ():
        if isinstance(record, dict) and record.get('step_id') == step_id:
            return record
    return None


def recorded_output_kinds(run, step_id):
    """The kinds of output a step of ``run`` showed, as its step record keeps them."""
    record = _execution_step(run, step_id)
    outputs = record.get('shown_outputs') if isinstance(record, dict) else None
    return list(dict.fromkeys(
        item['kind'] for item in outputs or () if isinstance(item, dict) and item.get('kind') in SHOWN_OUTPUT_KINDS
    ))


def _rendered_as(run, step_id, output_name, alias):
    """The files ``run`` rendered from one result, as ``{output_format, file_name}``."""
    found = []
    for step in (run.get('plan') or {}).get('steps') or ():
        if not isinstance(step, dict) or step.get('capability_id') != 'render_file':
            continue
        for binding in _bindings(step):
            if (
                (binding.get('step_id') == step_id and binding.get('output_name') in (None, output_name))
                or (alias is not None and binding.get('existing_result') == alias)
            ):
                arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
                found.append({
                    'output_format': str(arguments.get('output_format') or '')[:16],
                    'file_name': str(arguments.get('file_name') or '')[:FILE_NAME_MAX],
                })
                break
    return found[:MAX_RENDERED_AS]


def earlier_output_facts(run, reference):
    """What the planner is told about an offered earlier result as an output a turn may change.

    Flat optional members, each present only when its fact exists:

    - ``made_by``: the maker's typed value (``action_ref`` or ``agent_name``) for a result of a
      capability that shows outputs;
    - ``shown_outputs``: the kinds of output the person was shown from that step (map, chart,
      operation, image). Absent for steps recorded before 1.0.230;
    - ``made_from``: the aliases of the earlier results that step read, at most 8, and
      ``made_from_not_listed`` for the rest. For a result of any capability from 1.0.250;
    - ``rendered_as``: the files the run rendered from this result.
    """
    producer = reference.producer
    steps = {
        step.get('step_id'): step for step in (run.get('plan') or {}).get('steps') or ()
        if isinstance(step, dict)
    }
    step = steps.get(producer.step_id) or {'capability_id': producer.capability_id, 'step_id': producer.step_id}
    facts = {}
    if CAPABILITY_SHOWN_OUTPUTS.get(producer.capability_id):
        maker = step_maker(step)
        if maker is not None:
            values = {name: value for name, value in maker.items() if name != 'capability_id'}
            if values:
                facts['made_by'] = values
        kinds = recorded_output_kinds(run, producer.step_id)
        if kinds:
            facts['shown_outputs'] = kinds
    # Every result, an answer included (from 1.0.250): an answer written from records is offered
    # beside them, and only this says which of them it was written from.
    made_from = step_made_from(run, producer.step_id)
    if made_from:
        facts['made_from'] = made_from[:MAX_MADE_FROM]
        if len(made_from) > MAX_MADE_FROM:
            facts['made_from_not_listed'] = len(made_from) - MAX_MADE_FROM
    rendered = _rendered_as(run, producer.step_id, reference.output_name, result_alias(reference))
    if rendered:
        facts['rendered_as'] = rendered
    return facts


def run_shown_outputs(run, limit=8):
    """The outputs one run showed, for the run ledger: kind, the step's title, the result that
    holds it and the results it was made from."""
    found = []
    steps = {
        step.get('step_id'): step for step in (run.get('plan') or {}).get('steps') or ()
        if isinstance(step, dict)
    }
    for record in run.get('execution_steps') or ():
        if not isinstance(record, dict) or not record.get('shown_outputs'):
            continue
        step_id = record.get('step_id')
        if record.get('capability_id') == 'render_file':
            # A file is in the run's ``artifacts`` already, with its name.
            continue
        holder = _task_output_alias(run, step_id, None)
        made_from = step_made_from(run, step_id)[:MAX_MADE_FROM]
        title = str((steps.get(step_id) or {}).get('title') or record.get('title') or '')[:120]
        for kind in recorded_output_kinds(run, step_id):
            found.append({
                'kind': kind, 'name': title,
                **({'result': holder} if holder else {}),
                **({'made_from': made_from} if made_from else {}),
            })
    return found[:limit]

def run_named_outputs(run):
    """What one run gave the person that a later request can act on (from 1.0.262).

    Its answer, then each output its steps showed, files included, as ``{kind, name, results,
    maker}``. ``results`` are the aliases a later turn offers it by: the result that holds it or,
    for a file, the results it was rendered from. ``maker`` is ``step_maker``'s, absent for an
    answer. An output no kept result stands behind is left out: nothing could be bound for it.
    """
    steps = {
        step.get('step_id'): step for step in (run.get('plan') or {}).get('steps') or ()
        if isinstance(step, dict)
    }
    found = []
    try:
        answer = ResultRef.from_dict(run['final_response']) if run.get('final_response') else None
    except Exception:
        # A saved final response that cannot be read as a reference names no answer.
        answer = None
    if answer is not None:
        step = steps.get(answer.producer.step_id) or {}
        found.append({
            'kind': OUTPUT_KIND_ANSWER, 'name': str(step.get('title') or '')[:OUTPUT_NAME_MAX],
            'results': [result_alias(answer)],
        })
    for record in run.get('execution_steps') or ():
        if not isinstance(record, dict) or not record.get('shown_outputs'):
            continue
        step = steps.get(record.get('step_id')) or {}
        maker = step_maker(step)
        name = str(step.get('title') or '')
        if record.get('capability_id') == 'render_file':
            results = step_made_from(run, record.get('step_id'))[:MAX_MADE_FROM]
            arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
            name = str(arguments.get('file_name') or name)
        else:
            holder = _task_output_alias(run, record.get('step_id'), None)
            results = [holder] if holder else []
        if maker is None or not results:
            continue
        found.extend(
            {'kind': kind, 'name': name[:OUTPUT_NAME_MAX], 'results': list(results), 'maker': dict(maker)}
            for kind in recorded_output_kinds(run, record.get('step_id'))
        )
    return found[:MAX_NAMED_OUTPUTS]
