# functions_orchestration_checkpoints.py
"""Private, immutable step-boundary checkpoints in the run-steps partition.

Version: 0.261.446
Settings fingerprints ignore storage metadata and runtime state in: 0.261.303
Publication comparisons tolerate lossless Cosmos numeric round trips in: 0.261.380
Prepared program call reservation state added in: 0.261.446
The lifecycle row fences every batch, including uncommitted chunks. It survives
cleanup, so an old worker cannot recreate payloads after conversation deletion.
Checkpoints record Gather / Reason / Render state only. A checkpoint written by the
removed legacy contract is invalid and is never restored.
"""

import base64
import hashlib
import json
import math
import re
import uuid
from copy import deepcopy
from datetime import datetime

from azure.core import MatchConditions
from azure.cosmos import exceptions

from functions_control_center_dashboard import CONTROL_CENTER_ACTION_TYPE
from functions_orchestration_checkpoint_errors import CheckpointError
from functions_orchestration_schema import step_input_specs
from functions_orchestration_registry import (
    COMPOSE_RUN_RESULT_ARGUMENT, COMPOSE_WORKFLOWS_ARGUMENT, build_planner_capability_projection, get_capability,
)
from functions_orchestration_result_contracts import (
    ProducerIdentity, ResultContractError, ResultRef, TaskResult, canonical_bytes, digest as validate_result_digest,
)
from functions_orchestration_result_runtime import encode_step_result
from functions_settings_runtime_state import execution_settings


CHECKPOINT_VERSION = 1
CHUNK_BYTES = 128 * 1024
MAX_DOCUMENT_BYTES = 256 * 1024
MAX_CHECKPOINT_BYTES = 8 * 1024 * 1024
MAX_CHUNKS = 64
LIFECYCLE_ID = 'checkpoint:lifecycle'
STATE_FIELDS = (
    'evidence', 'citations', 'artifacts', 'notes', 'documents_touched',
    'step_documents', 'execution_manifest', 'source_manifest',
)
# Absent/empty Analyze references must retain pre-Analyze checkpoint fingerprints.
OPTIONAL_STATE_FIELDS = ('saved_analyses',)
DEPENDENCY_STATE_FIELDS = (
    'plan_contract_version', 'task_results', 'result_aliases', 'pending_results', 'execution_deadline_at',
)
INPUT_FIELDS = (
    'user_message', 'user_message_id', 'resolved_message', 'answered_questions',
    'elicitation_references', 'selected_document_ids', 'original_seeds',
    'conversation_context', 'context_message_ids', 'allowed_user_urls',
    'chat_type', 'selection_mode', 'doc_scope', 'tags', 'document_filter_mode',
    'active_group_ids', 'active_group_id', 'active_public_workspace_ids',
    'gpt_model', 'public_workspace_selection',
)
# The one input that is not part of the request: the deployment the run's model was resolved to.
RESOLVED_MODEL_FIELD = 'gpt_model'


# Must equal functions_orchestration_native_results.LOWERING_MAX_CALLS. It bounds what one
# saved state may hold; how many calls a step's author gets is the turn's budget (0.261.514).
LOWERING_STATE_MAX_CALLS = 24


def _check_json(value, depth=0):
    if depth > 64:
        raise CheckpointError('checkpoint_invalid')
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float and math.isfinite(value):
        return
    if isinstance(value, list):
        for item in value:
            _check_json(item, depth + 1)
        return
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        for item in value.values():
            _check_json(item, depth + 1)
        return
    raise CheckpointError('checkpoint_invalid')


def json_bytes(value):
    _check_json(value)
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    except (ValueError, UnicodeError, TypeError) as exc:
        raise CheckpointError('checkpoint_invalid') from exc


def fingerprint(value):
    return hashlib.sha256(json_bytes(value)).hexdigest()


def publication_documents_match(expected, saved):
    """Compare reply JSON without mistaking an integral float round trip for damage."""
    _check_json(expected)
    _check_json(saved)

    def canonical_numbers(value):
        if type(value) is float and value.is_integer():
            return int(value)
        if isinstance(value, dict):
            return {key: canonical_numbers(item) for key, item in value.items()}
        if isinstance(value, list):
            return [canonical_numbers(item) for item in value]
        return value

    # Keep all stored fingerprints unchanged; only publication equality uses this form.
    return json_bytes(canonical_numbers(expected)) == json_bytes(canonical_numbers(saved))


def orchestration_answer_message_id(run_id):
    """The id of the assistant message an orchestration run publishes as its answer.

    Deterministic, so a planned image generated before the answer exists can already be
    tied to the message that will show it.
    """
    return f"assistant_orchestration_{fingerprint(run_id)[:40]}"


def _execution_settings_fingerprint(settings):
    """The settings a saved attempt's work was approved and executed under.

    Storage metadata and the runtime state background tasks write are not policy. They
    change on every save, so including them failed waiting runs and retries with
    ``recovery_changed`` whenever anything saved settings. The settings that only shape what
    the pages show are not either (from 1.0.61): a branding change refused two retries in
    run 17.
    """
    return fingerprint(execution_settings(settings) if isinstance(settings, dict) else settings)


def _memory_fingerprint(memory):
    """What saved memory said, not when it was read.

    A recall citation records the time of the read, and each recalled fact a similarity scored
    against a query embedding generated for that read. Neither is memory content, and both
    differ between two reads of unchanged memory, so with them in the fingerprint no run that
    had recalled anything could be resumed or retried. Memory with no citations fingerprints
    exactly as before.
    """
    if not isinstance(memory, dict) or not memory.get('citations'):
        return fingerprint(memory or {})
    citations = []
    for citation in memory['citations']:
        if isinstance(citation, dict):
            citation = {key: value for key, value in citation.items() if key != 'timestamp'}
            result = citation.get('function_result')
            if isinstance(result, dict) and isinstance(result.get('facts'), list):
                citation['function_result'] = {**result, 'facts': [
                    {key: value for key, value in fact.items() if key != 'similarity'}
                    if isinstance(fact, dict) else fact
                    for fact in result['facts']
                ]}
        citations.append(citation)
    return fingerprint({**memory, 'citations': citations})


def _manifest_address(step_id, *, waiting=False, input_only=False):
    if waiting and input_only:
        raise CheckpointError('checkpoint_invalid')
    if input_only:
        prefix, kind = 'checkpoint-input', 'checkpoint_input_manifest'
    elif waiting:
        prefix, kind = 'checkpoint-wait', 'checkpoint_wait_manifest'
    else:
        prefix, kind = 'checkpoint', 'checkpoint_manifest'
    return f'{prefix}:{fingerprint(step_id)}', kind


def effective_plan(plan):
    """Each step's identity: what it runs, what it reads and writes, and what it delivers."""
    return [
        {
            **{key: deepcopy(step.get(key)) for key in (
                'step_id', 'capability_id', 'arguments', 'depends_on', 'enabled', 'optional',
            )},
            **({'model_binding': deepcopy(step['model_binding'])} if 'model_binding' in step else {}),
            'plan_contract_version': 2,
            **{key: deepcopy(step.get(key)) for key in ('role', 'inputs', 'outputs')},
            # What a step delivers shapes its work, such as an answer written as a file.
            # Where its person fields come from shapes it too (from 1.0.268; absent before).
            **{key: deepcopy(step[key]) for key in ('delivers', 'deliverable_context', 'person_fields') if key in step},
        }
        for step in plan.get('steps') or []
    ]


def context_state(context):
    state = {key: deepcopy(getattr(context, key, None)) for key in STATE_FIELDS}
    for key in OPTIONAL_STATE_FIELDS:
        value = getattr(context, key, None)
        if value:
            state[key] = deepcopy(value)
    # Steps exchange retained results, never shared accumulators, so only their references,
    # the source snapshot and the deadline are part of saved progress.
    for key in ('evidence', 'citations', 'artifacts', 'notes', 'documents_touched', 'saved_analyses'):
        if key in state:
            state[key] = []
    state['step_documents'] = {}
    for key in ('execution_manifest', 'source_manifest'):
        state[key] = [
            {field: source[field] for field in (
                'document_id', 'scope', 'scope_id', 'source_version', 'source_revision',
                'content_sha256', 'authorization_status',
            ) if field in source}
            for source in state[key] or []
        ]
    state.update({
        'plan_contract_version': 2,
        'task_results': {name: task.to_dict() for name, task in context.task_results.items()},
        'result_aliases': {name: reference.to_dict() for name, reference in context.result_aliases.items()},
        'pending_results': deepcopy(context.pending_results),
        'execution_deadline_at': context.execution_deadline_at,
    })
    json_bytes(state)
    return state


def role_gated_action(action):
    """Whether the action catalog lists this action only for a caller holding an app role.

    The same test the catalog applies before it checks the caller's roles
    (``_is_control_center_action`` in functions_action_catalog.py).
    """
    action_type = action.get('type') if isinstance(action, dict) else None
    return isinstance(action_type, str) and action_type.strip().lower() == CONTROL_CENTER_ACTION_TYPE


def bound_action_catalog(context):
    """The actions a run is bound to: those whose listing does not depend on a role claim.

    A run that waits is resumed by a background worker, which holds no role claims and so is
    never offered a role-gated action. Binding to those entries refused every such resume for a
    caller who holds the role, whatever the plan used. The gate itself is unchanged: a plan
    step naming an action its context does not list is rejected when the plan is validated
    for execution, before any step runs.

    ``file_formats`` is left out (from 1.0.478): it only tells the planner what an action can save, and
    a run that waited while the server was upgraded was bound to entries without it.
    """
    return [
        {key: value for key, value in action.items() if key != 'file_formats'}
        for action in (getattr(context, 'action_catalog', None) or [])
        if not role_gated_action(action)
    ]


# What a saved run is bound to (from 1.0.423). Contract 1 bound it to everything around it when it
# started: the text of the person's memories, every agent and action they could use. So a memory
# saved in another conversation ended every waiting run. Contract 2 binds a run to what it is (its
# plan and request) and to what it holds (``run_holdings``). Whatever else exists around it is read
# when a step uses it. A run saved before 1.0.423 keeps contract 1: it recorded one hash, which
# cannot say what changed.
BINDING_CONTRACT = 2

HOLDING_MODEL = 'model'
HOLDING_AGENT = 'agent'
HOLDING_ACTION = 'action'
HOLDING_SETTINGS = 'settings'

# The code a run ends with when something it holds was changed or taken away. Raised by
# ``check_run_binding`` and nowhere else, so a run with one of them was ended by that comparison.
HOLDING_FAILURE_CODES = {
    HOLDING_MODEL: 'model_changed',
    HOLDING_AGENT: 'agent_changed',
    HOLDING_ACTION: 'action_changed',
    HOLDING_SETTINGS: 'settings_changed',
}
HOLDING_REPLACED = 'replaced'
HOLDING_WITHDRAWN = 'withdrawn'

# Every capability whose step names an agent or an action, and the argument that names it.
# ``test_orchestration_waiting_run_holdings.py`` compares this with the capability registry.
HOLDING_ARGUMENTS = {
    'agent_invoke': (HOLDING_AGENT, 'agent_name'),
    'action_invoke': (HOLDING_ACTION, 'action_ref'),
}
# A catalog entry holds what an agent or action is and how lists show it. A run holds the first.
# The same test compares both sets with the entries the catalogs build, so a new field is placed.
AGENT_DEFINITION_FIELDS = frozenset({
    'id', 'name', 'description', 'instructions', 'agent_type', 'is_global', 'is_group',
    'scope_type', 'scope_id', 'group_id', 'model_id', 'model_endpoint_id', 'model_provider',
    'model_deployment', 'actions_to_load', 'assigned_knowledge', 'catalog_key',
})
AGENT_LABEL_FIELDS = frozenset({
    'display_name', 'scope_name', 'group_name', 'tags', 'icon', 'model_label', 'action_labels',
})
ACTION_DEFINITION_FIELDS = frozenset({
    'action_ref', 'id', 'name', 'description', 'type', 'scope_type', 'scope_id', 'operations_digest',
})
ACTION_LABEL_FIELDS = frozenset({'display_name', 'scope_label'})
# What the caller who reads the catalog may use. A request and the scheduler can read it
# differently, and it is judged when the step runs, so it is no part of what a run holds.
ACTION_CALLER_FIELDS = frozenset({'operation_capabilities'})
# Fields the entries have only since contract 2. Contract 1 hashed whole entries as they were.
ENTRY_FIELDS_SINCE_CONTRACT_2 = frozenset({'model_deployment', 'operations_digest'})


def _step_holding(step, context):
    """The agent or action one step names, as ``{kind, ref, digest}``, or None when it names none.

    ``digest`` is None when the name is not offered to this person, or no longer means one entry:
    the step refuses to choose between two agents of one name.
    """
    declared = HOLDING_ARGUMENTS.get(step.get('capability_id'))
    if declared is None:
        return None
    kind, argument = declared
    ref = (step.get('arguments') or {}).get(argument)
    if kind == HOLDING_AGENT:
        entries, key, fields = getattr(context, 'agent_catalog', None) or [], 'name', AGENT_DEFINITION_FIELDS
    else:
        entries, key, fields = bound_action_catalog(context), 'action_ref', ACTION_DEFINITION_FIELDS
    named = [entry for entry in entries if entry.get(key) == ref]
    digest = fingerprint({
        name: value for name, value in named[0].items() if name in fields
    }) if len(named) == 1 else None
    return {'kind': kind, 'ref': ref, 'digest': digest}


def run_holdings(context, plan, settings):
    """What a run holds that somebody else can change: its model, the agents and actions its steps
    name, and the settings it runs under. References and hashes only.
    """
    model = getattr(context, 'model_context', None) or {}
    named = {}
    for step in plan.get('steps') or []:
        holding = _step_holding(step, context) if step.get('enabled', True) else None
        if holding is not None:
            named[(holding['kind'], str(holding['ref']))] = holding
    return [
        {'kind': HOLDING_MODEL, 'ref': HOLDING_MODEL, 'digest': fingerprint({
            **{key: model.get(key) for key in ('model_id', 'endpoint_id', 'provider', 'model_deployment')},
            'answer_deployment': getattr(context, RESOLVED_MODEL_FIELD, None),
        })},
        *(named[key] for key in sorted(named)),
        {'kind': HOLDING_SETTINGS, 'ref': HOLDING_SETTINGS, 'digest': _execution_settings_fingerprint(settings)},
    ]


def record_binding_contract(record):
    """The contract a saved run is bound by. One that is not bound yet takes the current contract.

    A version that adds a contract 3 has to keep reading the records saved under contract 2, as
    this one keeps reading contract 1: a run can wait across the upgrade.
    """
    contract = record.get('binding_contract')
    if contract is not None:
        if type(contract) is not int or contract != BINDING_CONTRACT:
            raise CheckpointError('checkpoint_invalid')
        return contract
    return 1 if record.get('execution_binding') or record.get('continuation_source_binding') else BINDING_CONTRACT


def _bound_contract(context):
    return getattr(context, 'binding_contract', None) or BINDING_CONTRACT


def bound_to_everything_around(context):
    """Whether this run was saved before 1.0.423, so a change to anything around it is a change to it."""
    return _bound_contract(context) == 1


def _entries_as_contract_1_saw_them(entries):
    return [
        {key: value for key, value in entry.items() if key not in ENTRY_FIELDS_SINCE_CONTRACT_2}
        if isinstance(entry, dict) else entry for entry in entries or []
    ]


def _context_binding_payload(context, plan, settings):
    if bound_to_everything_around(context):
        return _everything_around_payload(context, plan, settings)
    return {
        'binding_contract': BINDING_CONTRACT,
        'plan': effective_plan(plan),
        # The resolved model is one of the holdings, so a changed model is named as that.
        'inputs': {key: value for key, value in _bound_inputs(context).items() if key != RESOLVED_MODEL_FIELD},
        'plan_contract_version': 2,
        'final_response': plan.get('final_response'),
        'holdings': run_holdings(context, plan, settings),
    }


def _bound_inputs(context):
    inputs = {key: getattr(context, key, None) for key in INPUT_FIELDS}
    if getattr(context, 'analysis_result_contexts', None):
        inputs['analysis_result_contexts'] = context.analysis_result_contexts
    # Only when a workflow set it, so every other run keeps its fingerprint (from 1.0.93).
    if getattr(context, 'web_search_request', None):
        inputs['web_search_request'] = context.web_search_request
    return inputs


def _everything_around_payload(context, plan, settings):
    """Contract 1, for runs saved before 1.0.423. Its hash must never change."""
    model = getattr(context, 'model_context', None) or {}
    return {
        'plan': effective_plan(plan),
        'inputs': _bound_inputs(context),
        'model': {key: model.get(key) for key in ('model_id', 'endpoint_id', 'provider', 'model_deployment')},
        'memory_digest': _memory_fingerprint(getattr(context, 'memory_context', None)),
        'agent_catalog_digest': fingerprint(_entries_as_contract_1_saw_them(getattr(context, 'agent_catalog', None))),
        'action_catalog_digest': fingerprint(_entries_as_contract_1_saw_them(bound_action_catalog(context))),
        'settings_digest': _execution_settings_fingerprint(settings),
        'plan_contract_version': 2,
        'final_response': plan.get('final_response'),
    }


def context_binding(context, plan, settings):
    """Hash runtime bindings; never persist identity, credentials or memory prompts."""
    return fingerprint(_context_binding_payload(context, plan, settings))


def holding_changes(saved, current):
    """Each thing a run held that is no longer the same, as ``{kind, change}``, in the order held."""
    now = {(holding['kind'], holding['ref']): holding['digest'] for holding in current}
    changes = []
    for holding in saved:
        digest = now.get((holding['kind'], holding['ref']))
        if digest != holding['digest']:
            changes.append({
                'kind': holding['kind'], 'change': HOLDING_WITHDRAWN if digest is None else HOLDING_REPLACED,
            })
    return changes


def check_run_binding(record, context, plan, settings, *, stage):
    """The one comparison of a saved run with the present, for every driver (from 1.0.423).

    Returns the binding. Raises when the run is not the one that was saved (``recovery_changed``),
    or when something it holds was changed or taken away (``HOLDING_FAILURE_CODES``). The error's
    ``holding_changes`` lists what changed, by kind.
    """
    context.binding_contract = record_binding_contract(record)
    payload = _context_binding_payload(context, plan, settings)
    binding = fingerprint(payload)
    saved = record.get('execution_binding')
    if saved == binding:
        return binding
    held = record.get('execution_holdings')
    # The saved holdings with the present plan and request give the saved hash only when the plan
    # and request are the saved ones, and the holdings are those the hash was made from.
    if context.binding_contract == BINDING_CONTRACT and isinstance(held, list) and saved == fingerprint(
        {**payload, 'holdings': held}
    ):
        changes = holding_changes(held, payload['holdings'])
        if changes:
            error = CheckpointError(
                HOLDING_FAILURE_CODES[changes[0]['kind']], rule='run_holding_changed', stage=stage,
            )
            error.holding_changes = changes
            raise error
    raise CheckpointError('recovery_changed', rule='execution_binding_changed', stage=stage)


def context_binding_parts(context, plan, settings):
    """A short hash of each part of the binding, so a changed binding can name its part.

    The binding is one hash; when it differs nothing says what differed. These are hashes of
    the same values the binding covers, one per part and one per request input. No content.
    """
    # Reported for either contract, so that what changed around a run can be seen too.
    payload = _everything_around_payload(context, plan, settings)
    parts = {
        f'binding_part_{name}': value for name, value in payload.items()
        if name not in ('inputs', 'plan_contract_version')
    }
    parts.update({f'binding_input_{name}': value for name, value in payload['inputs'].items()})
    return {
        name: (value if name.endswith('_digest') else fingerprint(value))[:12]
        for name, value in parts.items()
    }


# The per-plan count each capability had when step fingerprints were recorded. A count is a plan
# rule, not an input of the step, and 1.0.208 and 1.0.209 removed it from every capability that
# only reads, searches, inspects, calculates or merges; the fingerprint keeps these recorded
# values, so a checkpoint saved before still matches its step after the upgrade.
CHECKPOINT_RECORDED_MAX_PER_PLAN = {
    'document_inspect': 4,
    'document_search': 3,
    'document_analyze': 2,
    'document_compare': 1,
    'tabular_analyze': 2,
    'tabular_inspect': 2,
    'tabular_merge': 2,
    'document_merge': 2,
    'web_search': 2,
    'url_fetch': 1,
    'deep_research': 1,
    'workflow_results': 2,
    'conversation_search': 2,
    'conversation_read': 2,
}


def _legacy_tabular_capability_inputs(schema):
    """Project new preparation-only schema members out of a legacy saved step."""
    projected = deepcopy(schema)
    properties = projected.get('properties') or {}
    properties.pop('calculation_mode', None)
    properties.pop('preparation_request', None)
    operation = properties.get('native_operation') or {}
    if type(operation.get('enum')) is list:
        operation['enum'] = [value for value in operation['enum'] if value != 'prepare']
    relational = properties.get('relational_spec') or {}
    description = relational.get('description')
    if isinstance(description, str):
        relational['description'] = description.replace(
            'allocate preserves both inputs and adds stepid.allocated_amount and '
            'stepid.allocation_status; cumulative_sum preserves its input and adds '
            'stepid.cumulative_value and stepid.cumulative_status. ',
            '',
        ).replace(
            # The split operation is of the second format too (from 0.261.554).
            ' A split step outputs its input columns and stepid.name: one row for each value of '
            'the cell at column, cut at delimiter and trimmed, so a cell that lists several '
            'values can be joined, filtered and counted value by value. A row whose cell is '
            'empty is kept once with no value.',
            '',
        )
    version = (relational.get('properties') or {}).get('version')
    if isinstance(version, dict):
        relational['properties']['version'] = {'const': 'tabular-relate-v1'}
    steps = ((relational.get('properties') or {}).get('steps') or {}).get('items') or {}
    if type(steps.get('oneOf')) is list:
        steps['oneOf'] = [
            item for item in steps['oneOf']
            if (
                (item.get('properties') or {}).get('op') or {}
            ).get('const') not in {'allocate', 'cumulative_sum', 'split'}
        ]
    variants = projected.get('oneOf')
    if type(variants) is list:
        retained = []
        for variant in variants:
            variant_properties = variant.get('properties') or {}
            operation_name = (variant_properties.get('native_operation') or {}).get('const')
            required = variant.get('required') or []
            if operation_name == 'prepare' or 'calculation_mode' in required:
                continue
            restrictions = (variant.get('not') or {}).get('anyOf')
            if type(restrictions) is list:
                variant['not']['anyOf'] = [
                    item for item in restrictions
                    if set(item.get('required') or ())
                    - {'preparation_request', 'calculation_mode'}
                ]
            retained.append(variant)
        projected['oneOf'] = retained
    return projected


def _legacy_compose_capability_inputs(schema):
    """Keep the prior compose argument contract for saved non-calculation-answer steps."""
    projected = deepcopy(schema)
    requirement = ((projected.get('properties') or {}).get('tabular_requirement') or {})
    requirement_properties = requirement.get('properties') or {}
    mode = requirement_properties.get('mode') or {}
    if type(mode.get('enum')) is list:
        mode['enum'] = [value for value in mode['enum'] if value != 'calculation_answer']
    requirement_properties.pop('version', None)
    return projected


def _compose_inputs_without(schema, argument):
    """Compose's argument contract without ``argument``, for a step that does not use it.

    "workflows" is from 1.0.97 and "saved_run_result" from 1.0.331. Leaving one out keeps the fingerprint of a compose step saved by
    an earlier version, so a run that waits across the upgrade still resumes.
    """
    projected = deepcopy(schema)
    (projected.get('properties') or {}).pop(argument, None)
    return projected


def step_input_fingerprint(step, context, binding, *, settings=None):
    """The exact inputs, request, model, settings and capability one step ran with."""
    references = {}
    try:
        for spec in step_input_specs(step):
            if spec.binding.existing_result is not None:
                reference = context.result_aliases[spec.binding.existing_result]
            elif spec.optional and spec.binding.step_id not in context.task_results:
                references[spec.name] = {'missing_optional_producer': spec.binding.step_id}
                continue
            else:
                reference = context.task_results[spec.binding.step_id].output(spec.binding.output_name)
            references[spec.name] = reference.to_dict()
    except (KeyError, ResultContractError) as exc:
        raise CheckpointError('result_unavailable') from exc
    arguments = step.get('arguments') or {}
    document_ids = (
        set(arguments.get('document_ids') or [])
        | set(arguments.get('right_document_ids') or [])
        | set(arguments.get('reference_document_ids') or [])
    )
    if arguments.get('left_document_id'):
        document_ids.add(arguments['left_document_id'])
    if step['capability_id'] == 'document_search' and not document_ids:
        document_ids.update(context.selected_document_ids)
    model = getattr(context, 'model_context', None) or {}
    capability = get_capability(step['capability_id'], contract_version=2)
    capability_binding = {
        **build_planner_capability_projection([capability])[0], 'adapter': capability['adapter'],
    }
    if step['capability_id'] in CHECKPOINT_RECORDED_MAX_PER_PLAN:
        capability_binding['max_per_plan'] = CHECKPOINT_RECORDED_MAX_PER_PLAN[step['capability_id']]
    if (
        step['capability_id'] == 'tabular_analyze'
        and arguments.get('native_operation') != 'prepare'
        and arguments.get('calculation_mode') != 'prepared-v1'
    ):
        capability_binding['result_input_kinds'] = {}
    native_variants = capability_binding.get('result_output_variants')
    if native_variants is not None:
        operation = arguments.get('native_operation')
        if operation == 'prepare' or arguments.get('calculation_mode') == 'prepared-v1':
            native_variants = [
                value for value in native_variants
                if value.get('native_operation') == operation
            ]
        else:
            # Legacy steps retain the exact projection captured before preparation existed.
            native_variants = [
                value for value in native_variants
                if value.get('native_operation') != 'prepare'
            ]
    legacy_tabular = (
        step['capability_id'] == 'tabular_analyze'
        and arguments.get('native_operation') != 'prepare'
        and arguments.get('calculation_mode') != 'prepared-v1'
    )
    if legacy_tabular:
        capability_binding['inputs'] = _legacy_tabular_capability_inputs(
            capability_binding.get('inputs'),
        )
    if (
        step['capability_id'] == 'compose'
        and ((arguments.get('tabular_requirement') or {}).get('mode') != 'calculation_answer')
    ):
        capability_binding['inputs'] = _legacy_compose_capability_inputs(
            capability_binding.get('inputs'),
        )
    for argument in (COMPOSE_WORKFLOWS_ARGUMENT, COMPOSE_RUN_RESULT_ARGUMENT):
        if step['capability_id'] == 'compose' and argument not in arguments:
            capability_binding['inputs'] = _compose_inputs_without(capability_binding.get('inputs'), argument)
    around = bound_to_everything_around(context)
    holding = None if around else _step_holding(step, context)
    return fingerprint({
        'plan_contract_version': 2,
        'step': effective_plan({'planner_contract_version': 2, 'steps': [step]})[0],
        'inputs': references,
        'request': {
            key: getattr(context, key, None) for key in INPUT_FIELDS if around or key != RESOLVED_MODEL_FIELD
        },
        'model': {key: model.get(key) for key in ('model_id', 'endpoint_id', 'provider', 'model_deployment')},
        **({'memory_digest': _memory_fingerprint(getattr(context, 'memory_context', None))} if around else {}),
        'settings_digest': _execution_settings_fingerprint(settings or {}),
        'capability': {key: capability_binding.get(key) for key in (
            'id', 'plan_contract_version', 'result_contract_version', 'role', 'adapter', 'inputs',
            'result_input_kinds', 'result_outputs', 'optional_result_outputs',
            'result_output_kinds', 'partial_inputs_supported', 'max_per_plan',
        )},
        **({'native_output_variants': native_variants} if native_variants is not None else {}),
        'output_profiles': {
            output['profile']: context.composition_profiles.get(output['profile'])
            for output in step['outputs'] if 'profile' in output
        },
        'capability_catalog': ([holding] if holding is not None else []) if not around else _entries_as_contract_1_saw_them([
            entry for entry in (getattr(context, 'agent_catalog', None) or [])
            if step['capability_id'] == 'agent_invoke' and entry.get('name') == arguments.get('agent_name')
        ] + [
            entry for entry in (getattr(context, 'action_catalog', None) or [])
            if step['capability_id'] == 'action_invoke' and entry.get('action_ref') == arguments.get('action_ref')
        ]),
        'sources': sorted(
            [
                {key: source.get(key) for key in (
                    'document_id', 'scope', 'scope_id', 'source_version', 'source_revision', 'content_sha256',
                )}
                for source in getattr(context, 'execution_manifest', []) if source.get('document_id') in document_ids
            ],
            key=lambda source: source['document_id'],
        ),
    })


def _ended_attempt_waits(tasks, run_id):
    """Steps whose saved result is a wait that an earlier attempt left unfinished.

    A checkpoint saves every result its attempt held, including the pending result of a step
    that was still waiting. A new attempt runs that step again, so the old wait is not restored:
    it has no outputs that anything could have read, and only its own attempt could finish it.
    """
    if type(run_id) is not str:
        return set()
    return {
        name for name, task in tasks.items()
        if task.status == 'pending' and not task.outputs and task.producer.run_id != run_id
    }


def restore_context(context, payload):
    state = payload.get('state')
    allowed = set(STATE_FIELDS) | set(OPTIONAL_STATE_FIELDS) | set(DEPENDENCY_STATE_FIELDS)
    # A legacy checkpoint carries no contract marker and is never restored.
    if (
        not isinstance(state, dict) or not set(STATE_FIELDS).issubset(state)
        or set(state) - allowed
        or state.get('plan_contract_version') != 2
        or getattr(context, 'plan_contract_version', None) != 2
    ):
        raise CheckpointError('checkpoint_invalid')
    json_bytes(state)
    for key in STATE_FIELDS:
        if key == 'artifacts':
            continue
        setattr(context, key, deepcopy(state[key]))
    for key in OPTIONAL_STATE_FIELDS:
        value = state.get(key, [])
        if not isinstance(value, list):
            raise CheckpointError('checkpoint_invalid')
        setattr(context, key, deepcopy(value))
    try:
        ended_waits = set()
        for field, descriptor_type in (('task_results', TaskResult), ('result_aliases', ResultRef)):
            values = state.get(field)
            if type(values) is not dict:
                raise CheckpointError('checkpoint_invalid')
            restored = {name: descriptor_type.from_dict(value) for name, value in values.items()}
            current = getattr(context, field)
            if field == 'task_results' and any(name != value.producer.step_id for name, value in restored.items()):
                raise CheckpointError('checkpoint_invalid')
            if field == 'task_results':
                ended_waits = _ended_attempt_waits(restored, getattr(context, 'run_id', None))
            for name, value in restored.items():
                if field == 'task_results' and (
                    name in getattr(context, '_failed_result_step_ids', ()) or name in ended_waits
                ):
                    continue
                previous = current.get(name)
                if previous is not None and previous != value:
                    if (
                        field != 'task_results' or previous.producer != value.producer
                        or previous.role != value.role
                    ):
                        raise CheckpointError(
                            'recovery_changed', rule='task_result_producer_changed',
                            stage='checkpoint_result_restore',
                            producer_capability_id=(
                                previous.producer.capability_id
                                if field == 'task_results' else value.producer.capability_id
                            ),
                        )
                    if value.status == 'pending' and not value.outputs and previous.status in ('complete', 'partial'):
                        continue
                    if not (
                        previous.status == 'pending' and not previous.outputs
                        and value.status in ('complete', 'partial')
                    ):
                        raise CheckpointError(
                            'recovery_changed', rule='task_result_state_transition_changed',
                            stage='checkpoint_result_restore',
                            producer_capability_id=value.producer.capability_id,
                        )
                current[name] = value
        if type(state.get('pending_results')) is not dict:
            raise CheckpointError('checkpoint_invalid')
        for step_id, wait in state['pending_results'].items():
            task = context.task_results.get(step_id)
            if (
                (task is not None and task.status in ('complete', 'partial'))
                or step_id in getattr(context, '_completed_result_step_ids', ())
                or step_id in getattr(context, '_failed_result_step_ids', ())
                or step_id in ended_waits
            ):
                continue
            if step_id in context.pending_results and context.pending_results[step_id] != wait:
                current = context.pending_results[step_id]
                if (
                    type(current) is dict and type(wait) is dict
                    and current.get('kind') == wait.get('kind') == 'orchestration_output'
                    and current.get('output_id') and current.get('output_id') == wait.get('output_id')
                    and all(
                        current[key] == wait[key]
                        for key in ('step_id', 'file_name', 'output_format', 'profile')
                        if key in current and key in wait
                    )
                ):
                    continue
                raise CheckpointError(
                    'recovery_changed', rule='pending_result_reference_changed',
                    stage='checkpoint_wait_restore',
                    producer_capability_id=(
                        task.producer.capability_id if task is not None else None
                    ),
                )
            context.pending_results[step_id] = deepcopy(wait)
        for step_id, task in context.task_results.items():
            if task.status in ('complete', 'partial'):
                context.pending_results.pop(step_id, None)
        saved_deadline = state.get('execution_deadline_at')
        if type(saved_deadline) is not str or datetime.fromisoformat(saved_deadline).tzinfo is None:
            raise CheckpointError('checkpoint_invalid')
        if context.execution_deadline_at is None:
            context.execution_deadline_at = saved_deadline
    except CheckpointError:
        raise
    except ResultContractError as exc:
        raise CheckpointError('checkpoint_invalid') from exc
    except ValueError as exc:
        raise CheckpointError('checkpoint_invalid') from exc


class CheckpointStore:
    def __init__(
        self, container, *, run_id, user_id, conversation_id, turn_id, authorize,
        token=None, claim_id=None, plan_contract_version=2, prior_run_id=None, authorize_write=None,
    ):
        if type(plan_contract_version) is not int or plan_contract_version != 2:
            raise CheckpointError('checkpoint_invalid')
        self.container = container
        # The attempt this run retries, when it is one. Read-only, and only for what the next
        # attempt of the same turn is told about its predecessor.
        self.prior_run_id = prior_run_id if type(prior_run_id) is str and prior_run_id else None
        self.identity = {
            'run_id': run_id, 'user_id': user_id, 'conversation_id': conversation_id,
            'turn_id': turn_id, 'schema_version': CHECKPOINT_VERSION,
        }
        self.authorize = authorize
        # The check before a write (from 1.0.165). An attempt's ``authorize`` may accept a
        # confirmation of the last second (``ExecutionLease.confirmed``); a write is checked by
        # a read made now (``ExecutionLease.read``). Without one, writes use ``authorize``.
        self.authorize_write = authorize if authorize_write is None else authorize_write
        self.token = token
        self.claim_id = claim_id
        self._storage_error_code = 'checkpoint_storage_unavailable'

    def _authorized(self, *, writable=False):
        authorize = self.authorize_write if writable else self.authorize
        if not callable(authorize) or authorize() is False:
            raise CheckpointError('context_unavailable')

    def _verify(self, document):
        if not isinstance(document, dict) or any(document.get(key) != value for key, value in self.identity.items()):
            raise CheckpointError('checkpoint_invalid')
        return document

    def _read(self, item_id):
        self._authorized()
        try:
            return self._verify(self.container.read_item(item=item_id, partition_key=self.identity['run_id']))
        except CheckpointError:
            raise
        except exceptions.CosmosResourceNotFoundError as exc:
            raise CheckpointError() from exc
        except Exception as exc:
            raise CheckpointError(self._storage_error_code) from exc

    def initialize(self):
        self._authorized(writable=True)
        if not self.token:
            raise CheckpointError('ownership_lost')
        document = {
            **self.identity, 'id': LIFECYCLE_ID, 'record_type': 'checkpoint_lifecycle',
            'token': self.token, 'deleted': False,
            **({'claim_id': self.claim_id} if self.claim_id is not None else {}),
        }
        try:
            self.container.create_item(body=document)
        except exceptions.CosmosResourceExistsError:
            existing = self._read(LIFECYCLE_ID)
            if (
                existing.get('deleted') or existing.get('token') != self.token
                or existing.get('claim_id') != self.claim_id
            ):
                raise CheckpointError('ownership_lost') from None
        except Exception as exc:
            raise CheckpointError() from exc

    def adopt_claim(self, previous_claim_id):
        """Fence prior execution writers without changing the producer's lifecycle token."""
        if not self.token or not self.claim_id:
            raise CheckpointError('ownership_lost')
        for _ in range(8):
            self._authorized(writable=True)
            guard = self._read(LIFECYCLE_ID)
            if guard.get('deleted') or guard.get('token') != self.token:
                raise CheckpointError('ownership_lost')
            if guard.get('claim_id') == self.claim_id:
                return
            if guard.get('claim_id') != previous_claim_id:
                raise CheckpointError('ownership_lost')
            replacement = {key: value for key, value in guard.items() if not key.startswith('_')}
            replacement['claim_id'] = self.claim_id
            try:
                self.container.replace_item(
                    item=LIFECYCLE_ID, body=replacement, etag=guard['_etag'],
                    match_condition=MatchConditions.IfNotModified,
                )
                self._authorized()
                return
            except exceptions.CosmosAccessConditionFailedError:
                continue
        raise CheckpointError('ownership_lost')

    def _write(self, document, *, immutable=True):
        document = {**document, **self.identity}
        if len(json_bytes(document)) > MAX_DOCUMENT_BYTES:
            raise CheckpointError('checkpoint_invalid')
        for _ in range(8):
            # Each attempt at the batch is a write, so each is checked on a read made now: the
            # lifecycle's etag guards the checkpoint, not the conversation's access.
            self._authorized(writable=True)
            guard = self._read(LIFECYCLE_ID)
            if (
                guard.get('deleted') or guard.get('token') != self.token or not self.token
                or guard.get('claim_id') != self.claim_id
            ):
                raise CheckpointError('ownership_lost')
            replacement = {key: value for key, value in guard.items() if not key.startswith('_')}
            replacement['write_id'] = uuid.uuid4().hex
            operations = [
                ('replace', (LIFECYCLE_ID, replacement), {'if_match_etag': guard['_etag']}),
                ('create' if immutable else 'upsert', (document,)),
            ]
            try:
                self.container.execute_item_batch(batch_operations=operations, partition_key=self.identity['run_id'])
                return
            except (exceptions.CosmosBatchOperationError, exceptions.CosmosHttpResponseError) as exc:
                if exc.status_code == 412:
                    continue
                if immutable and exc.status_code == 409:
                    saved = self._read(document['id'])
                    if all(saved.get(key) == value for key, value in document.items()):
                        return
                raise CheckpointError() from exc
            except Exception as exc:
                raise CheckpointError() from exc
        raise CheckpointError()

    def save_step(self, record):
        self._write({
            **deepcopy(record), 'id': f"{self.identity['run_id']}:{record['step_id']}",
            'record_type': 'step',
        }, immutable=False)

    def save_completeness(self, step_id, state, *, binding):
        """Use chunked, lifecycle-fenced private storage for each checked candidate."""
        key = f'completeness:{step_id}'
        return self._commit_payload(key, {
            'schema_version': CHECKPOINT_VERSION, 'binding': binding,
            'input_fingerprint': state['identity'], 'step_id': key,
            'state': {'plan_contract_version': 2},
            'result': {'status': 'waiting'}, 'completeness': deepcopy(state),
        }, waiting=True)

    def load_completeness(self, step_id, *, binding):
        key = f'completeness:{step_id}'
        if not self.has_manifest(key, waiting=True):
            return None
        payload = self.load(key, waiting=True)
        if payload['binding'] != binding:
            raise CheckpointError('recovery_changed')
        return payload['completeness']

    def save_lowering_state(self, step_id, state, *, binding, input_fingerprint):
        """Persist bounded prepared-calculation call state under the current claim."""
        if (
            type(step_id) is not str or not step_id
            or type(state) is not dict or type(binding) is not str
            or not isinstance(state.get('calls_used'), int)
            or not 0 <= state['calls_used'] <= LOWERING_STATE_MAX_CALLS
            or state.get('version') != 'tabular-program-lowering-v1'
            or state.get('phase') not in {
                'context_checked', 'call_reserved', 'program_saved',
                'evaluating', 'failure_saved', 'retained',
            }
        ):
            raise CheckpointError('checkpoint_invalid')
        validate_result_digest(input_fingerprint)
        self._validate_lowering_state(state)
        json_bytes(state)
        self._write({
            'id': f'lowering:{fingerprint(step_id)}',
            'record_type': 'lowering_state',
            'step_id': step_id,
            'binding': binding,
            'input_fingerprint': input_fingerprint,
            'state': deepcopy(state),
        }, immutable=False)
        return deepcopy(state)

    def load_lowering_state(self, step_id, *, binding, input_fingerprint):
        """Restore only state owned by this exact step, claim binding and inputs."""
        if type(step_id) is not str:
            raise CheckpointError('checkpoint_invalid')
        document = self._read(f'lowering:{fingerprint(step_id)}')
        if (
            document.get('record_type') != 'lowering_state'
            or document.get('step_id') != step_id
            or document.get('binding') != binding
            or document.get('input_fingerprint') != input_fingerprint
            or type(document.get('state')) is not dict
        ):
            raise CheckpointError('recovery_changed')
        json_bytes(document['state'])
        self._validate_lowering_state(document['state'])
        return deepcopy(document['state'])

    def read_authoring_record(self, step_id):
        """What this run's calculation step saved of its authoring, for its owner to read.

        Returns ``{'phase', 'calls_used', 'program', 'last_finding', 'findings_given'}`` or
        None. Read only and never state for a run: the binding and inputs are not checked,
        so nothing executes from it. The record must be this user's, in this conversation,
        turn and run. Added in 0.261.514: the program a calculation ran and what its author
        was told could not be read back by any route.
        """
        if type(step_id) is not str or not step_id:
            return None
        self._authorized()
        try:
            document = self.container.read_item(
                item=f'lowering:{fingerprint(step_id)}', partition_key=self.identity['run_id'],
            )
        except exceptions.CosmosResourceNotFoundError:
            return None
        except Exception as exc:
            raise CheckpointError(self._storage_error_code) from exc
        if (
            not isinstance(document, dict)
            or any(document.get(key) != value for key, value in self.identity.items())
            or document.get('record_type') != 'lowering_state'
            or document.get('step_id') != step_id
            or type(document.get('state')) is not dict
        ):
            return None
        state = document['state']
        try:
            json_bytes(state)
            self._validate_lowering_state(state)
        except CheckpointError:
            return None
        last = state.get('last_failure')
        return {
            'phase': state['phase'], 'calls_used': state['calls_used'],
            'program': deepcopy(state.get('program')),
            'last_finding': {
                key: deepcopy(value) for key, value in last.items() if key != 'program'
            } if isinstance(last, dict) else None,
            'findings_given': deepcopy(state.get('told') or []),
        }

    def load_prior_attempt_lowering(self, step_id):
        """The previous attempt's last program for this step and the finding it ended on.

        Returns ``{'program', 'last_failure', 'told'}`` or None. The record must belong to the same
        user, conversation and turn. It is never state for this run: its binding and inputs
        are the previous attempt's, so the caller may only show it to the author.
        """
        if self.prior_run_id is None or type(step_id) is not str or not step_id:
            return None
        self._authorized()
        try:
            document = self.container.read_item(
                item=f'lowering:{fingerprint(step_id)}', partition_key=self.prior_run_id,
            )
        except exceptions.CosmosResourceNotFoundError:
            return None
        except Exception as exc:
            raise CheckpointError(self._storage_error_code) from exc
        identity = {**self.identity, 'run_id': self.prior_run_id}
        if (
            not isinstance(document, dict)
            or any(document.get(key) != value for key, value in identity.items())
            or document.get('record_type') != 'lowering_state'
            or document.get('step_id') != step_id
            or type(document.get('state')) is not dict
        ):
            return None
        state = document['state']
        try:
            json_bytes(state)
            self._validate_lowering_state(state)
        except CheckpointError:
            return None
        if state['phase'] != 'failure_saved' or state.get('completion_confirmed') is not True:
            return None
        failure = {key: deepcopy(value) for key, value in state['last_failure'].items() if key != 'program'}
        return {
            'program': deepcopy(state['program']), 'last_failure': failure,
            'told': deepcopy(state.get('told') or []),
        }

    def _validate_lowering_state(self, state):
        if (
            type(state) is not dict
            or state.get('version') != 'tabular-program-lowering-v1'
            or state.get('completion_contract_version') != 'harness-stop-v1'
            or state.get('phase') not in {
                'context_checked', 'call_reserved', 'program_saved',
                'evaluating', 'failure_saved', 'retained',
            }
            or type(state.get('calls_used')) is not int
            or isinstance(state.get('calls_used'), bool)
            or not 0 <= state['calls_used'] <= LOWERING_STATE_MAX_CALLS
            or set(state) - {
                'version', 'phase', 'calls_used', 'completion_contract_version',
                'program', 'program_sha256', 'completion_confirmed', 'last_failure',
                'token_usage', 'findings', 'finding_repeated', 'reply_tokens', 'told',
                'statement_at_review',
            }
            # The ledger of findings given to the author (one more than the calls when a
            # previous attempt's finding was carried in), whether the last one was a repeat,
            # and the output budget of the next call. Each is absent in a state saved before
            # 0.261.500, which reads as an empty ledger and the default budget.
            or not (
                'findings' not in state or type(state['findings']) is list
                and len(state['findings']) <= 2 * (LOWERING_STATE_MAX_CALLS + 1)
                and all(
                    type(item) is str and re.fullmatch(r'[a-f0-9]{64}', item) is not None
                    for item in state['findings']
                )
            )
            or type(state.get('finding_repeated', False)) is not bool
            # What those findings said, without their programs, so each correction carries
            # every one the author of this step has been given (from 0.261.509).
            or not (
                'told' not in state or type(state['told']) is list
                and len(state['told']) <= 4 * (LOWERING_STATE_MAX_CALLS + 1)
                and all(
                    type(item) is dict and type(item.get('category')) is str
                    and not set(item) - {'category', 'check', 'location', 'feedback'}
                    for item in state['told']
                )
            )
            or not (
                'reply_tokens' not in state
                or type(state['reply_tokens']) is int and state['reply_tokens'] > 0
            )
            # The statement an author answered its result's review with, where that reply
            # kept the result (from 1.0.229): its kind, the name and the reason, each bounded.
            or not (
                'statement_at_review' not in state
                or type(state['statement_at_review']) is dict
                and not set(state['statement_at_review']) - {'kind', 'name', 'reason'}
                and all(type(value) is str for value in state['statement_at_review'].values())
                and len(state['statement_at_review'].get('name', '')) <= 200
                and len(state['statement_at_review'].get('reason', '')) <= 800
            )
        ):
            raise CheckpointError('checkpoint_invalid')
        executable = state['phase'] in {'program_saved', 'evaluating', 'retained'}
        correction_candidate = (
            state['phase'] == 'failure_saved'
            and state.get('completion_confirmed') is True
        )
        if executable or correction_candidate:
            program = state.get('program')
            digest = state.get('program_sha256')
            if (
                not isinstance(program, dict)
                or re.fullmatch(r'[a-f0-9]{64}', digest or '') is None
                or digest != hashlib.sha256(canonical_bytes(program)).hexdigest()
                or state.get('completion_confirmed') is not True
            ):
                raise CheckpointError('checkpoint_invalid')
        elif state.get('program') is not None or state.get('program_sha256') is not None:
            raise CheckpointError('checkpoint_invalid')
        if state['phase'] == 'failure_saved' and (
            not isinstance(state.get('last_failure'), dict)
            or not isinstance(state['last_failure'].get('category'), str)
        ):
            raise CheckpointError('checkpoint_invalid')
        if correction_candidate and (
            not isinstance(state['last_failure'].get('program'), dict)
            or state['last_failure']['program'] != state['program']
        ):
            raise CheckpointError('checkpoint_invalid')

    def commit(self, step, result, context, *, input_fingerprint, binding, provenance=None, artifact_versions=None):
        if (
            getattr(context, 'plan_contract_version', None) != 2
            or result.get('status') not in ('completed', 'partial', 'waiting')
        ):
            raise CheckpointError('checkpoint_invalid')
        waiting = result.get('status') == 'waiting'
        payload = {
            'schema_version': CHECKPOINT_VERSION, 'binding': binding,
            'input_fingerprint': input_fingerprint, 'step_id': step['step_id'],
            'result': encode_step_result(result, retained_only=True),
            'state': context_state(context),
            'usage': deepcopy(getattr(context, 'step_token_usage', {}) or {}),
            'provenance': provenance or {'run_id': self.identity['run_id'], 'step_id': step['step_id']},
            'artifact_versions': artifact_versions or {},
        }
        return self._commit_payload(step['step_id'], payload, waiting=waiting)

    def commit_input(self, step, context, *, input_fingerprint, binding):
        """Fence the exact producer/input state before starting producer work."""
        if getattr(context, 'plan_contract_version', None) != 2:
            raise CheckpointError('checkpoint_invalid')
        validate_result_digest(input_fingerprint)
        payload = {
            'schema_version': CHECKPOINT_VERSION, 'binding': binding,
            'input_fingerprint': input_fingerprint, 'step_id': step['step_id'],
            'result_producer': context.result_producer(step).to_dict(),
            'state': context_state(context),
            'provenance': {'run_id': self.identity['run_id'], 'step_id': step['step_id']},
        }
        return self._commit_payload(step['step_id'], payload, input_only=True)

    def _commit_payload(self, step_id, payload, *, waiting=False, input_only=False):
        raw = json_bytes(payload)
        if not raw or len(raw) > MAX_CHECKPOINT_BYTES:
            raise CheckpointError('checkpoint_invalid')
        digest = hashlib.sha256(raw).hexdigest()
        prefix, record_type = _manifest_address(step_id, waiting=waiting, input_only=input_only)
        chunks = [raw[offset:offset + CHUNK_BYTES] for offset in range(0, len(raw), CHUNK_BYTES)]
        if len(chunks) > MAX_CHUNKS:
            raise CheckpointError('checkpoint_invalid')
        for index, data in enumerate(chunks):
            self._write({
                'id': f'{prefix}:{digest}:{index}', 'record_type': 'checkpoint_chunk',
                'step_id': step_id, 'index': index, 'digest': digest,
                'data': base64.b64encode(data).decode('ascii'),
            })
        manifest = {
            'id': prefix, 'record_type': record_type, 'step_id': step_id,
            'digest': digest, 'bytes': len(raw), 'chunks': len(chunks),
            'binding': payload['binding'], 'input_fingerprint': payload['input_fingerprint'],
        }
        self._write(manifest, immutable=not waiting)
        return payload

    def load(self, step_id, *, waiting=False, input_only=False):
        guard = self._read(LIFECYCLE_ID)
        if guard.get('deleted'):
            raise CheckpointError('context_unavailable')
        prefix, record_type = _manifest_address(step_id, waiting=waiting, input_only=input_only)
        manifest = self._read(prefix)
        count, size, digest = manifest.get('chunks'), manifest.get('bytes'), manifest.get('digest')
        if (
            manifest.get('record_type') != record_type
            or manifest.get('step_id') != step_id
            or type(count) is not int or not 1 <= count <= MAX_CHUNKS
            or type(size) is not int or not 1 <= size <= MAX_CHECKPOINT_BYTES
            or not isinstance(digest, str) or len(digest) != 64
        ):
            raise CheckpointError('checkpoint_invalid')
        parts = []
        for index in range(count):
            chunk = self._read(f'{prefix}:{digest}:{index}')
            if (
                chunk.get('record_type') != 'checkpoint_chunk' or chunk.get('index') != index
                or chunk.get('step_id') != step_id or chunk.get('digest') != digest
                or len(json_bytes(chunk)) > MAX_DOCUMENT_BYTES
            ):
                raise CheckpointError('checkpoint_invalid')
            try:
                part = base64.b64decode(chunk['data'], validate=True)
            except (KeyError, ValueError, TypeError) as exc:
                raise CheckpointError('checkpoint_invalid') from exc
            if not part or len(part) > CHUNK_BYTES:
                raise CheckpointError('checkpoint_invalid')
            parts.append(part)
        raw = b''.join(parts)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
            raise CheckpointError('checkpoint_invalid')
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise CheckpointError('checkpoint_invalid') from exc
        # A checkpoint without the current contract marker was written by the removed
        # legacy contract; it is refused rather than restored.
        accepted = ('waiting',) if waiting else ('completed', 'partial')
        if (
            (payload.get('state') or {}).get('plan_contract_version') != 2
            or payload.get('schema_version') != CHECKPOINT_VERSION or payload.get('step_id') != step_id
            or payload.get('binding') != manifest.get('binding')
            or payload.get('input_fingerprint') != manifest.get('input_fingerprint')
            or (not input_only and (payload.get('result') or {}).get('status') not in accepted)
        ):
            raise CheckpointError('checkpoint_invalid')
        if input_only:
            try:
                producer = ProducerIdentity.from_dict(payload.get('result_producer'))
                validate_result_digest(payload['input_fingerprint'])
                if (
                    any(getattr(producer, key) != self.identity[key] for key in (
                        'user_id', 'conversation_id', 'run_id',
                    ))
                    or producer.step_id != step_id
                    or payload.get('provenance') != {'run_id': producer.run_id, 'step_id': step_id}
                ):
                    raise CheckpointError('checkpoint_invalid')
            except ResultContractError as exc:
                raise CheckpointError('checkpoint_invalid') from exc
        self._authorized()
        return payload

    def has_manifest(self, step_id, *, waiting=False, input_only=False):
        self._authorized()
        prefix, _ = _manifest_address(step_id, waiting=waiting, input_only=input_only)
        try:
            self.container.read_item(
                item=prefix,
                partition_key=self.identity['run_id'],
            )
            return True
        except exceptions.CosmosResourceNotFoundError:
            return False
        except Exception as exc:
            raise CheckpointError(self._storage_error_code) from exc

    def fence(self, *, deleted=False, allow_missing=False):
        """Revoke the partition writer before recovery publication or cleanup."""
        for _ in range(8):
            self._authorized(writable=True)
            try:
                guard = self._verify(self.container.read_item(
                    item=LIFECYCLE_ID, partition_key=self.identity['run_id'],
                ))
            except exceptions.CosmosResourceNotFoundError:
                if not allow_missing:
                    raise CheckpointError('checkpoint_unavailable') from None
                try:
                    self.container.create_item(body={
                        **self.identity, 'id': LIFECYCLE_ID, 'record_type': 'checkpoint_lifecycle',
                        'token': None, 'deleted': deleted,
                    })
                    return
                except exceptions.CosmosResourceExistsError:
                    continue
                except Exception as exc:
                    raise CheckpointError('checkpoint_unavailable') from exc
            except CheckpointError:
                raise
            except Exception as exc:
                raise CheckpointError('checkpoint_unavailable') from exc
            replacement = {key: value for key, value in guard.items() if not key.startswith('_')}
            replacement.update({'token': None, 'deleted': deleted or guard.get('deleted', False)})
            try:
                self.container.replace_item(
                    item=LIFECYCLE_ID, body=replacement, etag=guard['_etag'],
                    match_condition=MatchConditions.IfNotModified,
                )
                return
            except exceptions.CosmosAccessConditionFailedError:
                continue
        raise CheckpointError()

    def delete_payloads(self):
        self.fence(deleted=True)
        rows = list(self.container.query_items(
            query=(
                'SELECT * FROM c WHERE c.run_id = @partition_run AND c.turn_id = @turn_id'
            ),
            parameters=[
                {'name': '@partition_run', 'value': self.identity['run_id']},
                {'name': '@turn_id', 'value': self.identity['turn_id']},
            ],
            partition_key=self.identity['run_id'],
        ))
        for row in rows:
            # Native/result lifecycle fences share this partition but have their
            # own cleanup owner and must survive a checkpoint payload sweep.
            if row.get('id') == LIFECYCLE_ID or row.get('record_type') not in {
                'step', 'checkpoint_chunk', 'checkpoint_manifest',
                'checkpoint_wait_manifest', 'checkpoint_input_manifest', 'lowering_state',
            }:
                continue
            self._verify(row)
            self.container.delete_item(
                item=row['id'], partition_key=self.identity['run_id'],
                etag=row['_etag'], match_condition=MatchConditions.IfNotModified,
            )
