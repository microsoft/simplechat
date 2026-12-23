# functions_orchestration_plan_shape.py
"""One record per accepted plan: each step's capability and the kinds of its sources, as counts.

Version: 1.0.19
Implemented in: 1.0.19

Item 45 of docs/explanation/features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md. A test run showed
how each plan ended, but not what the planner had chosen to read: which steps it planned, and
whether each step read documents, tables, results kept from earlier turns or an action. This
module writes that once, when the planner's plan has passed validation and is returned for review
or for its run, from the plan alone. A revised plan is a new accepted plan and gets its own record.

Each enabled step is one closed token, in plan order: ``<capability>_d<n>_t<n>_r<n>_a<n>_s<n>``,
the documents it reads, how many of them are tables, the earlier results it reads, the actions it
invokes, and its inputs bound to another step of this plan. A search that names no document reads
the selected ones, so those are its documents. Totals count each document, table and earlier
result once per plan. Only registry codes and counts are logged: no document name or identifier,
no argument text and no message. Nothing here changes the plan, and a record never raises.
"""

import logging
import re

from functions_appinsights import log_event, workflow_log_context
from functions_orchestration_registry import CAPABILITY_ACTION_INVOKE
from functions_orchestration_schema import plan_document_ids


_LOG_PREFIX = '[ORCHESTRATION_PLANNER]'
STAGE_PLAN_ACCEPTED = 'plan_accepted'
# A token must stay one logged code (at most 80 characters) with five counts after it.
_CAPABILITY = re.compile(r'[a-z][a-z0-9_]{0,49}')
UNKNOWN_CAPABILITY = 'unknown_capability'
TABULAR_SOURCE_KIND = 'tabular'
# The logged list holds at most 32 codes; a plan holds at most PLAN_HARD_MAX_STEPS (30) steps.
_MAX_TOKENS = 32


def _texts(value):
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str) and item]
    return []


def _bindings(step):
    inputs = step.get('inputs')
    if not isinstance(inputs, dict):
        return []
    return [
        named['binding'] for named in inputs.values()
        if isinstance(named, dict) and isinstance(named.get('binding'), dict)
    ]


def step_shape(step, *, seeds=None, document_source_kinds=None):
    """What one step reads: its capability, documents, tables, earlier results, actions, step inputs."""
    capability = step.get('capability_id')
    documents = plan_document_ids({'steps': [step]}, include_disabled=True)
    if not documents and capability in ('document_search', 'graph_query'):
        documents = list(dict.fromkeys(_texts((seeds or {}).get('document_ids'))))
    kinds = document_source_kinds if isinstance(document_source_kinds, dict) else {}
    bindings = _bindings(step)
    arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
    return {
        'capability': (
            capability if isinstance(capability, str) and _CAPABILITY.fullmatch(capability)
            else UNKNOWN_CAPABILITY
        ),
        'documents': documents,
        'tables': [document_id for document_id in documents if kinds.get(document_id) == TABULAR_SOURCE_KIND],
        'earlier_results': list(dict.fromkeys(
            binding['existing_result'] for binding in bindings
            if isinstance(binding.get('existing_result'), str) and binding['existing_result']
        )),
        'actions': int(capability == CAPABILITY_ACTION_INVOKE and bool(_texts(arguments.get('action_ref')))),
        'step_inputs': sum(
            1 for binding in bindings
            if isinstance(binding.get('step_id'), str) and binding['step_id'] and not binding.get('existing_result')
        ),
    }


def shape_token(shape):
    """One step as a closed code: its capability and its five source counts."""
    return (
        f"{shape['capability']}_d{len(shape['documents'])}_t{len(shape['tables'])}"
        f"_r{len(shape['earlier_results'])}_a{shape['actions']}_s{shape['step_inputs']}"
    )


def accepted_plan_facts(plan, *, seeds=None, document_source_kinds=None):
    """The counts one accepted plan is recorded with."""
    steps = [step for step in (plan or {}).get('steps') or () if isinstance(step, dict)]
    enabled = [step for step in steps if step.get('enabled', True)]
    shapes = [
        step_shape(step, seeds=seeds, document_source_kinds=document_source_kinds) for step in enabled
    ]
    return {
        'step_count': len(enabled),
        'disabled_step_count': len(steps) - len(enabled),
        'document_count': len({document_id for shape in shapes for document_id in shape['documents']}),
        'table_count': len({document_id for shape in shapes for document_id in shape['tables']}),
        'earlier_result_count': len({alias for shape in shapes for alias in shape['earlier_results']}),
        'action_count': sum(shape['actions'] for shape in shapes),
        'step_input_count': sum(shape['step_inputs'] for shape in shapes),
        'step_shapes': ','.join(shape_token(shape) for shape in shapes[:_MAX_TOKENS]),
    }


def log_accepted_plan(
    plan, *, conversation_id=None, turn_id=None, revision=None, attempt=None, seeds=None,
    document_source_kinds=None,
):
    """Write the one record of an accepted plan. Never raises: a record never changes a plan."""
    try:
        run_id = (plan or {}).get('run_id')
        log_event(
            f'{_LOG_PREFIX} A plan was accepted.',
            extra={
                **workflow_log_context(
                    conversation_id=conversation_id, turn_id=turn_id,
                    run_id=run_id if isinstance(run_id, str) else None,
                ),
                'stage': STAGE_PLAN_ACCEPTED,
                'revision': revision if type(revision) is int else None,
                'attempt': attempt if type(attempt) is int else None,
                **accepted_plan_facts(plan, seeds=seeds, document_source_kinds=document_source_kinds),
            },
        )
    except Exception as exc:
        try:
            log_event(
                f'{_LOG_PREFIX} An accepted plan could not be described.', level=logging.WARNING,
                extra={'stage': STAGE_PLAN_ACCEPTED, 'error_type': type(exc).__name__},
            )
        except Exception:
            # Telemetry only: when even this record cannot be written it is dropped, so
            # the accepted plan goes on exactly as it would without it.
            pass
