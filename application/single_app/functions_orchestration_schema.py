# functions_orchestration_schema.py

"""
The plan and elicitation contracts, and the validator that enforces them.

**Planner output is untrusted input.** That is the single most important property in this
framework and the reason this module exists as a hard boundary rather than a set of
convenience helpers. A plan arrives as JSON written by a language model. It may name a
capability that does not exist, one the administrator has switched off, or a document the
user is not allowed to read. It may contain a dependency cycle, or twenty steps when the
deployment allows eight. None of that is exceptional; it is the expected range of a
generative system, and every one of those cases has to be caught here, before an adapter
is reached.

The validator therefore *repairs where repair is honest and drops where it is not*, and
records what it did in ``validation.repairs`` so the plan card can show the user a plan
that differs from what the model proposed and say why. Silently executing a repaired plan
would be as bad as executing an invalid one.

Two contracts live here:

``plan``
    What the planner returns and the executor runs: Gather / Reason / Render steps that
    exchange typed, retained results. Every saved plan carries the schema marker
    ``planner_contract_version`` (``DEPENDENCY_PLAN_CONTRACT_VERSION``). A plan without it,
    or with the earlier value, was written by the removed legacy contract; it is recognised
    and refused with ``LegacyPlanError`` rather than misread.

``elicitation``
    What the planner returns *instead* when it cannot plan without more information. The
    schema half is deliberately MCP-elicitation-shaped -- a restricted JSON Schema of a
    flat object with primitive properties -- so a future MCP server asking a question can
    render through the very same card. Our own paging lives in a sibling ``ui_hints``
    field rather than inside the schema, which keeps the schema itself MCP-clean.

Version: 1.0.189
Missing signed-in session reported as its own step failure in: 0.261.209
Microsoft 365 step failures, with their sources, added in: 0.261.238
Microsoft 365 approval stops carry their pending approval id in: 0.261.304
Typed multi-file computation and document read purposes added in: 0.261.437
Question fields with a time format, numeric bounds and an applies_when condition added in: 1.0.179
"""

import hashlib
import json
import math
import re
import uuid
from copy import deepcopy

from azure.core.exceptions import ServiceRequestError
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from openai import APIConnectionError, APITimeoutError
from elicitation_choices import normalize_choice_hint, choice_answer_errors
from elicitation_shapes import admission_problem
from elicitation_typed_choices import (
    RULE_ACCEPTED_CHOICE_CONTRADICTED, accepted_choice_feedback, accepted_choice_findings, unchosen_source_ids,
)
from functions_orchestration_source_context import CLARIFICATION_REASONS

from agent_execution_context import AgentDelegationTimeout
import functions_orchestration_failures as orchestration_failures
from functions_model_catalog import ModelCatalogError
from functions_document_analysis_results import AnalysisOptionsError, normalize_analysis_options
from functions_action_manifest import is_document_search_action
from functions_native_audit import NATIVE_EVIDENCE_COLUMNS, NATIVE_EVIDENCE_KIND, NATIVE_EVIDENCE_OUTPUT
from functions_web_iq import WebIQError, get_web_search_provider, resolve_web_iq_types
from functions_schema_diagnostics import schema_error_location
# The approval modes and states are defined with the rest of the approval record in
# functions_orchestration_approval, which imports nothing of the application's.
from functions_orchestration_approval import (
    APPROVAL_MODE_AUTO, APPROVAL_MODE_MANUAL, APPROVAL_MODES, APPROVAL_STATE_APPROVED,
    APPROVAL_STATE_PENDING,
)
from functions_orchestration_registry import (
    APPROVAL_FLOOR_MANUAL,
    CAPABILITY_ACTION_INVOKE,
    CAPABILITY_COMPOSE,
    CAPABILITY_DOCUMENT_MERGE,
    CAPABILITY_DOCUMENT_SEARCH,
    CAPABILITY_GENERATE_IMAGE,
    CAPABILITY_TABULAR_ANALYZE,
    CAPABILITY_TABULAR_INSPECT,
    CAPABILITY_TABULAR_MERGE,
    COMPOSE_WORKFLOWS_ARGUMENT,
    DEPENDENCY_PLAN_CONTRACT_VERSION,
    GENERAL_KNOWLEDGE_BASES,
    KNOWLEDGE_BASIS_GENERAL,
    admitted_export_pairs,
    answer_without_when_unavailable_capability_ids,
    approval_floor_capability_ids,
    get_capability,
    get_capability_document_limit,
    get_capability_result_outputs,
    reach_follows,
    required_capability_ids,
    resolve_available_capability_ids,
)
from functions_orchestration_capability_allowlist import (
    CAPABILITY_WORKFLOW_HANDOFF,
    CAPABILITY_WORKFLOW_PROPOSE,
    CAPABILITY_CASE_CONVERSATION_SEARCH,
    CAPABILITY_OWN_CONVERSATION_SEARCH,
    CAPABILITY_WORKFLOW_RESULTS,
    CAPABILITY_WORKFLOW_RUN,
)
from functions_orchestration_result_contracts import (
    AVAILABLE_INFORMATION_POLICY, NARRATIVE_EXPORT_PROFILES, EXTERNAL_INVOCATION_UNRESOLVED_REASON,
    EXTERNAL_SESSION_UNAVAILABLE_REASON, IMAGE_ASSET_KIND, InputBinding, InputSpec, OutputSpec, RecordColumn,
    ResultContractError, StepBindings, TaskResult, canonical_bytes, output_name, validate_input_bindings,
    is_narrative_output, uses_available_information,
)
from functions_orchestration_deliverables import COMPLETED_WORK_ANSWER_ID, DeliverableError, compile_deliverables
from functions_orchestration_workflow_run_catalog import workflow_run_catalog_entry
from functions_orchestration_workflow_run_wait import compute_workflow_run_waits, run_result_choice_problem, stored_workflow_run_waits
from functions_orchestration_source_names import scope_continued, source_coverage, source_coverage_review
from functions_orchestration_step_preparers import require_workflow_step_preparers
from functions_orchestration_shown_outputs import CAPABILITY_SHOWN_OUTPUTS, LATER_CHANGE_BIND, step_maker
from functions_orchestration_acts_on import (
    RULE_ACTS_ON_NOT_READ, RULE_CHANGED_OUTPUT_NOT_REMADE, RULE_CHART_VALUES_NOT_BOUND, acts_on_findings,
)
from functions_orchestration_person_fields import (
    RULE_ALREADY_ASKED, RULE_NOT_ACCOUNTED, RULE_NOT_ANSWERED, RULE_NOT_TOLD_APART, RULE_NOT_WRITTEN, RULE_SOURCE_NOT_ALLOWED,
    normalize_person_fields, person_field_findings,
)
# The merge engine imports only the standard library; plan validation shares its option rules.
from functions_tabular_merge import (
    TABULAR_COLUMN_MAPPING_PROFILE, TabularMergeError, display_header_name,
    tabular_inspect_options_from_arguments, tabular_merge_options_from_arguments,
)

ORCHESTRATION_ELICITATION_CONTRACT_VERSION = 2
# The names one argument problem lists: what a capability's schema allows where a step departed
# from it (from 1.0.55). The calculation program a tabular_analyze step carries has 18 operations;
# at 12 (MAX_REPORTED_NAMES), a planner that misnamed one was shown twelve of them and none of
# distinct, window, unpivot, pivot, allocate_sequential or resolve_chain.
PLAN_ARGUMENT_REPORTED_NAMES = 32

# Shown wherever a saved plan from the removed legacy contract is opened, rerun, edited,
# restored or continued. Defined with the failure vocabulary (from 1.0.181).
LEGACY_PLAN_MESSAGE = orchestration_failures.LEGACY_PLAN_MESSAGE
LEGACY_PLAN_CODE = orchestration_failures.LEGACY_PLAN_CODE

# Plan lifecycle.
PLAN_STATUS_DRAFT = 'draft'
PLAN_STATUS_AWAITING_APPROVAL = 'awaiting_approval'
PLAN_STATUS_APPROVED = 'approved'
PLAN_STATUS_RUNNING = 'running'
PLAN_STATUS_WAITING = 'waiting'
PLAN_STATUS_COMPLETED = 'completed'
PLAN_STATUS_FAILED = 'failed'
PLAN_STATUS_CANCELLED = 'cancelled'
PLAN_STATUS_SUPERSEDED = 'superseded'

PLAN_STATUSES = (
    PLAN_STATUS_DRAFT,
    PLAN_STATUS_AWAITING_APPROVAL,
    PLAN_STATUS_APPROVED,
    PLAN_STATUS_RUNNING,
    PLAN_STATUS_WAITING,
    PLAN_STATUS_COMPLETED,
    PLAN_STATUS_FAILED,
    PLAN_STATUS_CANCELLED,
    PLAN_STATUS_SUPERSEDED,
)

TERMINAL_PLAN_STATUSES = (
    PLAN_STATUS_COMPLETED,
    PLAN_STATUS_FAILED,
    PLAN_STATUS_CANCELLED,
    PLAN_STATUS_SUPERSEDED,
)

# Step lifecycle.
STEP_STATUS_PENDING = 'pending'
STEP_STATUS_RUNNING = 'running'
STEP_STATUS_WAITING = 'waiting'
STEP_STATUS_PARTIAL = 'partial'
STEP_STATUS_COMPLETED = 'completed'
STEP_STATUS_FAILED = 'failed'
STEP_STATUS_SKIPPED = 'skipped'
STEP_STATUS_CANCELLED = 'cancelled'

STEP_STATUSES = (
    STEP_STATUS_PENDING,
    STEP_STATUS_RUNNING,
    STEP_STATUS_WAITING,
    STEP_STATUS_PARTIAL,
    STEP_STATUS_COMPLETED,
    STEP_STATUS_FAILED,
    STEP_STATUS_SKIPPED,
    STEP_STATUS_CANCELLED,
)


# Complexity, as reported by triage.
COMPLEXITY_TRIVIAL = 'trivial'
COMPLEXITY_SIMPLE = 'simple'
COMPLEXITY_COMPLEX = 'complex'
COMPLEXITIES = (COMPLEXITY_TRIVIAL, COMPLEXITY_SIMPLE, COMPLEXITY_COMPLEX)

# MCP elicitation response actions, named exactly as the specification names them.
ELICITATION_ACTION_ACCEPT = 'accept'
ELICITATION_ACTION_DECLINE = 'decline'
ELICITATION_ACTION_CANCEL = 'cancel'
ELICITATION_ACTIONS = (
    ELICITATION_ACTION_ACCEPT,
    ELICITATION_ACTION_DECLINE,
    ELICITATION_ACTION_CANCEL,
)

# MCP restricts elicitation schemas to a flat object of primitives so any client can render
# one without a general JSON Schema implementation. Enforced rather than assumed, because
# the planner writes these and a nested schema would reach a card that cannot draw it.
ELICITATION_PRIMITIVE_TYPES = ('string', 'number', 'integer', 'boolean')
ELICITATION_MAX_PROPERTIES = 12
ELICITATION_MAX_ENUM_VALUES = 40
# String formats a question field may declare: a time of day as HH:MM (from 1.0.179), and a date
# with its time of day as YYYY-MM-DDTHH:MM, in the turn's time zone (from 1.0.268).
ELICITATION_STRING_FORMATS = ('time', 'date-time')
ELICITATION_TIME_PATTERN = re.compile(r'^([01][0-9]|2[0-3]):[0-5][0-9]$')
ELICITATION_DATE_TIME_PATTERN = re.compile(r'^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d$')
ELICITATION_MAX_ARRAY_ITEMS = 100

# Hard ceilings, independent of the administrator's own limits. These bound what the
# validator will even consider, so a malformed plan cannot cost anything to reject.
PLAN_HARD_MAX_STEPS = 30


def effective_plan_step_limit(settings):
    """Return the same effective step cap used by planning and compilation."""
    try:
        return min(PLAN_HARD_MAX_STEPS, max(1, int((settings or {}).get('chat_orchestration_max_steps') or 8)))
    except (TypeError, ValueError):
        return 8


PLAN_MAX_TITLE_LENGTH = 200
PLAN_MAX_RATIONALE_LENGTH = 600
PLAN_MAX_SUMMARY_LENGTH = 600
PLAN_MAX_ASSUMPTIONS = 8
# The plan intent's ``delivery``: the request wants its result in this conversation now, or its
# work run later or without the person (from 1.0.208).
PLAN_DELIVERY_NOW = 'now'
PLAN_DELIVERY_LATER_OR_UNATTENDED = 'later_or_unattended'
PLAN_DELIVERY_VALUES = (PLAN_DELIVERY_NOW, PLAN_DELIVERY_LATER_OR_UNATTENDED)
# The steps that make work run later or without the person. A plan whose intent says
# later_or_unattended holds one of them, or the value means nothing.
PLAN_DELIVERY_UNATTENDED_CAPABILITIES = ('workflow_handoff', 'workflow_propose', 'workflow_run')


def _plan_delivery(intent):
    """The plan intent's delivery, from its closed values; refused when it is anything else.

    A plan that states none is read as ``now``, the value that admits nothing: a hand-off is
    then admitted only on the server's own limit facts.
    """
    value = intent.get('delivery', PLAN_DELIVERY_NOW) if isinstance(intent, dict) else PLAN_DELIVERY_NOW
    if value not in PLAN_DELIVERY_VALUES:
        raise PlanValidationError(
            'The plan intent states a delivery that is not one of its values.',
            code='plan_intent_invalid', rule='delivery_invalid',
            feedback={'delivery_values': list(PLAN_DELIVERY_VALUES)},
        )
    return value


def check_plan_delivery(plan):
    """Refuse a plan that says its work is for later or unattended and holds no such step."""
    intent = plan.get('intent') if isinstance(plan.get('intent'), dict) else {}
    if intent.get('delivery') != PLAN_DELIVERY_LATER_OR_UNATTENDED:
        return
    if not any(
        isinstance(step, dict) and step.get('enabled', True)
        and step.get('capability_id') in PLAN_DELIVERY_UNATTENDED_CAPABILITIES
        for step in plan.get('steps') or ()
    ):
        raise PlanValidationError(
            'The plan says its work is for later or unattended, and it holds no step that runs work '
            'later or without the person.',
            code='plan_intent_invalid', rule='delivery_inconsistent',
            feedback={'steps_that_run_work_later': list(PLAN_DELIVERY_UNATTENDED_CAPABILITIES)},
        )

# A workflow proposal whose blueprint breaks a draft rule, and a plan that feeds a proposal to
# another step or to the answer. The planner repairs either once, then drops the proposal.
WORKFLOW_BLUEPRINT_INVALID_CODE = 'workflow_blueprint_invalid'
WORKFLOW_PROPOSAL_NOT_CONSUMABLE_CODE = 'workflow_proposal_not_consumable'
# A workflow_run step that names no offered durable workflow, is not static, repeats a workflow,
# exceeds the per-plan limit, or is read by another step or the answer. The planner repairs it
# once, then drops the steps that still fail.
WORKFLOW_RUN_INVALID_CODE = 'workflow_run_invalid'
# A workflow_results step that is not static, names no offered workflow, repeats a read, exceeds
# the per-plan limit, reads a workflow this plan also starts, or is read by anything but an answer
# step. The planner repairs it once, then drops the steps that still fail.
WORKFLOW_RESULTS_INVALID_CODE = 'workflow_results_invalid'
# A workflow_handoff step whose blueprint breaks a hand-off rule, is not static, is read by another
# step, or shares a plan with a workflow proposal or run. The planner repairs it once, then drops it.
WORKFLOW_HANDOFF_INVALID_CODE = 'workflow_handoff_invalid'
# A plan over the step budget or the document limit while hand-off is available to the user. The
# planner repairs it once, by reducing the plan or by handing the work off. Without hand-off, the
# same plans keep their existing codes.
PLAN_BUDGET_EXCEEDED_CODE = 'plan_budget_exceeded'


class PlanValidationError(ValueError):
    """Raised when a plan cannot be repaired into something safe to run."""

    def __init__(self, message, *, code='plan_invalid', rule=None, diagnostics=None, feedback=None):
        self.code = code
        self.rule = rule
        self.diagnostics = diagnostics or {}
        # Names and values the planner itself wrote or was shown. It goes back only to that
        # planner in a correction request and is never logged; diagnostics stay content-free.
        self.feedback = deepcopy(feedback) if isinstance(feedback, dict) and feedback else None
        super().__init__(message)


def _step_contract_error(message, step, *, code, rule, feedback=None, **diagnostics):
    step_id = step.get('step_id')
    return PlanValidationError(message, code=code, rule=rule, feedback=feedback, diagnostics={
        **({'step_id_hash': hashlib.sha256(step_id.encode('utf-8')).hexdigest()}
           if isinstance(step_id, str) else {}),
        'capability_id': step.get('capability_id'),
        **diagnostics,
    })


PLAN_FEEDBACK_MAX_STEPS = 16
PLAN_FEEDBACK_MAX_PROBLEMS = 8
PLAN_FEEDBACK_MAX_TEXT = 300
STEP_FIELDS = frozenset({
    'step_id', 'capability_id', 'title', 'rationale', 'arguments', 'depends_on',
    'optional', 'enabled', 'estimated_cost', 'role', 'status', 'inputs', 'outputs',
    # Auto routing: the planner may name a task category; only the server assigns a binding.
    'model_task', 'model_binding',
    # Deliverables: the planner names what a step delivers; the server derives its brief.
    'delivers', 'deliverable_context', 'person_fields',
})


# What a JSON value is called, for a finding that says what stood where an object belongs.
_JSON_KIND = {
    list: 'array', str: 'string', int: 'number', float: 'number', bool: 'boolean', type(None): 'null',
}


def _misplaced_step_fields(raw, fields):
    """Describe unknown step fields for telemetry using the server's own vocabulary only.

    A name the planner invented is counted, never recorded. A name that is one of the step's
    capability arguments is recorded: it is registry vocabulary, and it shows that the planner
    wrote an argument beside ``arguments`` instead of inside it.
    """
    if type(raw) is not dict:
        return {'step_type_invalid': True, 'step_value_kind': _JSON_KIND.get(type(raw), type(raw).__name__)}
    unknown = set(raw) - fields
    capability = get_capability(raw.get('capability_id'), contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION)
    known = set((capability['inputs'].get('properties') or {})) if capability else set()
    misplaced = sorted(str(name) for name in unknown if name in known)
    return {
        'unknown_field_count': len(unknown),
        **({'capability_id': capability['id']} if capability else {}),
        # One name per key: telemetry keeps a closed code token, not a list.
        **({'misplaced_argument': misplaced[0], 'misplaced_argument_count': len(misplaced)} if misplaced else {}),
    }


def plan_argument_feedback(raw_steps):
    """Every step's argument problems, by name, for the planner that wrote them.

    The validator stops at the first failing step and its diagnostics name no argument, so a
    planner corrected one step at a time spends its corrections rediscovering the next one.
    This reports all steps at once. It is model-only: see ``PlanValidationError.feedback``.
    """
    reported = []
    for raw in raw_steps if type(raw_steps) is list else ():
        if type(raw) is not dict or type(raw.get('arguments', {})) is not dict:
            continue
        capability = get_capability(raw.get('capability_id'), contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION)
        if capability is None:
            continue
        arguments, schema = raw.get('arguments', {}), capability['inputs']
        problems = []
        unknown = sorted(str(name) for name in set(arguments) - set(schema.get('properties') or {}))
        if unknown:
            problems.append({
                'problem': 'unknown_argument', 'arguments': unknown,
                'allowed_arguments': sorted(schema.get('properties') or {}),
            })
        for error in Draft202012Validator(schema).iter_errors(arguments):
            if len(problems) >= PLAN_FEEDBACK_MAX_PROBLEMS:
                break
            if error.validator == 'additionalProperties' and not error.absolute_path:
                continue
            expected = error.validator_value
            problems.append({
                'problem': str(error.validator), 'path': [str(part) for part in error.absolute_path],
                **({'expected': expected} if isinstance(expected, (str, int, float, bool)) or (
                    isinstance(expected, list) and len(json.dumps(expected, default=str)) <= PLAN_FEEDBACK_MAX_TEXT
                ) else {}),
            })
        if problems:
            reported.append({
                'step_id': raw.get('step_id') if isinstance(raw.get('step_id'), str) else None,
                'capability_id': capability['id'], 'problems': problems,
            })
        if len(reported) >= PLAN_FEEDBACK_MAX_STEPS:
            break
    return {'steps': reported} if reported else None


def _narrow_tabular_requirement(step, steps, result_producers=None, result_documents=None):
    """Leave out of a compose step's tabular requirement the documents nothing feeding it reads.

    The one valid reading of such a requirement: a step cannot use complete rows of a
    document that no step before it reads. Refusing it cost a planner call in 16 turns of
    one test run. Nothing is changed when every named document is read, when none is (the
    validator says so), or when a search step upstream reads the selected sources by
    default, which this pass cannot name. Returns whether the requirement was narrowed.

    What feeds the step is read with ``step_input_sources`` (from 1.0.171): a document an
    earlier result bound to it was made from is read, and is kept. Before, the plan's own
    steps alone were counted, so a requirement naming a table only an earlier calculation
    held was cut or removed.
    """
    arguments = step.get('arguments')
    requirement = arguments.get('tabular_requirement') if type(arguments) is dict else None
    named = requirement.get('document_ids') if type(requirement) is dict else None
    if type(named) is not list or not named or not all(isinstance(item, str) for item in named):
        return False
    try:
        steps_by_id = {
            item['step_id']: item for item in steps
            if isinstance(item.get('step_id'), str) and item.get('enabled', True)
        }
        upstream = _distinct_sources(step_input_sources(
            step, steps_by_id, result_producers=result_producers, result_documents=result_documents,
        ))
        if any(
            source['origin'] == 'plan_step' and source.get('capability_id') == CAPABILITY_DOCUMENT_SEARCH
            and not source['document_ids']
            for source in upstream
        ):
            return False
        read = {document_id for source in upstream for document_id in _tabular_source_documents(source)}
    except Exception:
        # A proposal this pass cannot walk is reported by validation, not guessed around.
        return False
    kept = [document_id for document_id in named if document_id in read]
    if not kept and upstream and all(
        (source['origin'] == 'plan_step' and source.get('capability_id') == CAPABILITY_COMPOSE)
        or (source['origin'] == 'earlier_result' and not _tabular_source_documents(source))
        for source in upstream
    ):
        # Every input is a composed result: this step reads no table, so it has nothing
        # to declare about tables.
        del arguments['tabular_requirement']
        return True
    if not kept or len(kept) == len(named):
        return False
    requirement['document_ids'] = kept
    return True

def derive_plan_defaults(raw, *, result_producers=None, result_documents=None):
    """Fill what the server can determine from a new proposal, before it is validated.

    Three things a planner used to be rejected for, each with exactly one valid value:

    - a compose step that declares no outputs prepares one Markdown answer;
    - complete tabular composition never uses the available-information policy, so a declared
      one is removed (the stricter reading is kept);
    - when no answer is selected and exactly one enabled compose step leaves a single narrative
      output that no step reads, that output is the answer;
    - a compose step's tabular requirement names only documents a step feeding it reads (from
      0.261.514). A document it named and no such step reads is left out; a selected source
      the plan does not read is told to the planner by the selected-source check, once. The
      earlier results the turn holds (``result_producers``, ``result_documents``) count as
      read, as in every plan rule (from 1.0.171).

    Returns the plan and the names of the derivations applied. Stored plans are not passed here.
    """
    if type(raw) is not dict or type(raw.get('steps')) is not list:
        return raw, []
    plan, derived = deepcopy(raw), []
    steps = [step for step in plan['steps'] if type(step) is dict]
    for step in steps:
        if step.get('capability_id') != CAPABILITY_COMPOSE:
            continue
        if step.get('outputs') is None:
            step['outputs'] = [{'name': 'answer', 'kind': 'markdown-v1'}]
            derived.append('compose_outputs')
        for output in step['outputs'] if type(step['outputs']) is list else ():
            if (
                type(output) is dict and output.get('name') == NATIVE_EVIDENCE_OUTPUT
                and output.get('kind') == NATIVE_EVIDENCE_KIND and 'columns' not in output
            ):
                # The evidence records' columns are the server's; declared without them, they are
                # filled in (from 1.0.180).
                output['columns'] = deepcopy(list(NATIVE_EVIDENCE_COLUMNS))
                derived.append('native_evidence_columns')
        arguments = step.get('arguments')
        if (
            type(arguments) is dict and type(arguments.get('tabular_requirement')) is dict
            and arguments['tabular_requirement'].get('mode') in ('complete_records', 'calculation')
            and arguments.get('response_policy') == AVAILABLE_INFORMATION_POLICY
        ):
            del arguments['response_policy']
            derived.append('complete_tabular_policy')
        if _narrow_tabular_requirement(step, steps, result_producers, result_documents):
            derived.append('tabular_requirement_sources')
    if plan.get('final_response') in (None, {}):
        consumed = set()
        for step in steps:
            for value in (step.get('inputs') or {}).values() if type(step.get('inputs')) is dict else ():
                binding = value.get('binding') if type(value) is dict else None
                if type(binding) is dict and isinstance(binding.get('step_id'), str):
                    consumed.add((binding['step_id'], binding.get('output_name')))
        candidates = []
        for step in steps:
            if (
                step.get('capability_id') != CAPABILITY_COMPOSE or step.get('enabled', True) is not True
                or not isinstance(step.get('step_id'), str) or type(step.get('outputs')) is not list
            ):
                continue
            narrative = [
                output for output in step['outputs']
                if type(output) is dict and output.get('kind') in ('text-v1', 'markdown-v1')
                and isinstance(output.get('name'), str)
            ]
            unread = [output for output in narrative if (step['step_id'], output['name']) not in consumed]
            if len(narrative) == 1 and unread:
                candidates.append((step['step_id'], unread[0]['name']))
        if len(candidates) == 1:
            try:
                plan['final_response'] = InputBinding(
                    step_id=candidates[0][0], output_name=candidates[0][1],
                ).to_dict()
                derived.append('final_response')
            except ResultContractError:
                # An invalid identifier is reported by validation, not guessed around here.
                pass
    return plan, derived


class LegacyPlanError(PlanValidationError):
    """A saved plan from the removed legacy contract. It is never interpreted."""

    def __init__(self):
        super().__init__(LEGACY_PLAN_MESSAGE, code=LEGACY_PLAN_CODE)
        self.message = LEGACY_PLAN_MESSAGE


def is_legacy_plan(plan):
    """Whether a saved plan predates the current contract: no marker, or the earlier one.

    A missing marker is never read as the current contract, and a legacy plan is never
    interpreted, so every caller that finds one refuses it with ``LEGACY_PLAN_MESSAGE``.
    """
    if not isinstance(plan, dict):
        return True
    version = plan.get('planner_contract_version')
    return version is None or (type(version) is int and version == 1)


def plan_contract_version(plan):
    """The current contract marker of a saved plan, or a refusal.

    Raises ``LegacyPlanError`` for a plan written by the removed legacy contract and
    ``PlanValidationError`` for any other unrecognized marker.
    """
    if is_legacy_plan(plan):
        raise LegacyPlanError()
    version = plan['planner_contract_version']
    if type(version) is not int or version != DEPENDENCY_PLAN_CONTRACT_VERSION:
        raise PlanValidationError('Unsupported orchestration plan contract.', code='plan_version_unsupported')
    return version


def _text(value, limit=None):
    """Coerce to a trimmed string, optionally truncated."""
    if value is None:
        return ''
    text = str(value).strip()
    if limit is not None and len(text) > limit:
        text = text[:limit].rstrip()
    return text


def _string_list(value, limit=None):
    """Coerce to a list of non-empty trimmed strings, preserving order."""
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    seen = set()
    out = []
    for item in value:
        text = _text(item)
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
        if limit is not None and len(out) >= limit:
            break
    return out


def new_plan_id():
    return f"plan_{uuid.uuid4().hex}"


def new_run_id():
    return f"run_{uuid.uuid4().hex}"


def new_step_id(index):
    return f"step_{index + 1}"


def new_turn_id():
    """Identity for one user turn, stable across every re-plan of it.

    Distinct from ``plan_id`` and ``run_id``, both of which are minted afresh each time a
    turn is planned again -- after an elicitation is answered, or after a step asks for a
    re-plan. A client keying its card on either would lose track of the card it is already
    showing the moment the plan it describes is replaced.
    """
    return f"turn_{uuid.uuid4().hex}"


def build_request_fingerprint(user_message, seeds=None, revision=0):
    """A stable identity for "this request, planned this way".

    Used for idempotency, matching the ``request_fingerprint`` idea already proven in
    ``functions_tabular_orchestration.py``: a retried plan request for an unchanged
    question should be recognisable rather than producing a second run.
    """
    payload = json.dumps(
        {
            'message': _text(user_message),
            'seeds': seeds if isinstance(seeds, dict) else {},
            'revision': int(revision or 0),
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


# --------------------------------------------------------------------------------------
# Scalar coercion for elicitation answers
# --------------------------------------------------------------------------------------

def _coerce_scalar(value, expected_type):
    """Best-effort coercion of a submitted scalar.

    A form routinely returns "12" where the schema says integer. Rejecting that would
    discard an otherwise good answer over a quoting habit, so the narrow and unambiguous
    coercions are performed and anything else is refused.
    """
    if expected_type == 'string':
        return _text(value) if not isinstance(value, bool) else None
    if expected_type == 'integer':
        if isinstance(value, bool):
            return None
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            return None
    if expected_type == 'number':
        if isinstance(value, bool):
            return None
        try:
            return float(str(value).strip())
        except (TypeError, ValueError):
            return None
    if expected_type == 'boolean':
        if isinstance(value, bool):
            return value
        text = _text(value).lower()
        if text in ('true', 'yes', '1'):
            return True
        if text in ('false', 'no', '0'):
            return False
        return None
    return value


# --------------------------------------------------------------------------------------
# Plan validation
# --------------------------------------------------------------------------------------

def order_dependency_steps(steps):
    """Stable topological order that keeps every declared edge."""
    pending = list(steps)
    ordered = []
    completed = set()
    while pending:
        ready = next((
            step for step in pending if set(step.get('depends_on') or ()).issubset(completed)
        ), None)
        if ready is None:
            raise PlanValidationError('The plan has a cycle or missing dependency.', code='result_binding_cycle')
        ordered.append(ready)
        completed.add(ready['step_id'])
        pending.remove(ready)
    return ordered


def validate_inline_output_schema(schema):
    """Only self-contained JSON schemas; validation cannot fetch remote definitions."""
    if type(schema) is not dict or len(canonical_bytes(schema)) > 32768:
        raise PlanValidationError('The prepared output schema is invalid.')
    pending = [schema]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            if any(key in value for key in ('$ref', '$dynamicRef', '$recursiveRef')):
                raise PlanValidationError('Prepared output schemas must be self-contained.')
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise PlanValidationError('The prepared output schema is invalid.') from exc


def step_input_specs(step):
    capability = get_capability(step.get('capability_id'), contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION)
    if capability is None or type(step.get('inputs', {})) is not dict:
        raise _step_contract_error('The step has invalid named inputs.', step,
                                   code='plan_inputs_invalid', rule='inputs_object_required')
    accepted = capability['result_input_kinds']
    if not set(capability.get('required_result_inputs') or ()).issubset(step.get('inputs', {})):
        raise _step_contract_error('The capability requires an explicit named input.', step,
                                   code='plan_inputs_invalid', rule='required_input_missing')
    specs = []
    for name, value in step.get('inputs', {}).items():
        if type(value) is not dict or set(value) - {'binding', 'allow_partial', 'optional'} or 'binding' not in value:
            raise _step_contract_error('Each named input requires an explicit result binding.', step,
                                       code='plan_inputs_invalid', rule='input_binding_required')
        kinds = accepted.get(name, accepted.get('*'))
        if not kinds:
            raise _step_contract_error('This capability does not accept that named input.', step,
                                       code='plan_inputs_invalid', rule='input_name_unsupported')
        if value.get('allow_partial') is True and not capability['partial_inputs_supported']:
            raise _step_contract_error('This capability requires complete named inputs.', step,
                                       code='plan_inputs_invalid', rule='input_partial_unsupported')
        if (
            value.get('allow_partial') is True and step.get('capability_id') == 'render_file'
            and step.get('arguments', {}).get('profile') not in NARRATIVE_EXPORT_PROFILES
        ):
            raise _step_contract_error('This file profile requires complete source data.', step,
                                       code='plan_inputs_invalid', rule='input_partial_unsupported')
        if type(value.get('optional', False)) is not bool:
            raise _step_contract_error('Input optionality must be a boolean.', step,
                                       code='plan_inputs_invalid', rule='input_optionality_invalid')
        if value.get('optional') is True and not capability.get('optional_inputs_supported'):
            raise _step_contract_error('This capability cannot proceed without a named input.', step,
                                       code='plan_inputs_invalid', rule='input_optional_unsupported')
        try:
            specs.append(InputSpec(
                name, InputBinding.from_dict(value['binding']), tuple(kinds), value.get('allow_partial', False),
                value.get('optional', False),
            ))
        except ResultContractError as exc:
            raise _step_contract_error('The named input binding is malformed.', step,
                                       code='plan_inputs_invalid', rule='input_binding_invalid') from exc
    return tuple(specs)


def optional_input_producers(step):
    """Producers a step can run without, because every binding to them is optional."""
    required, optional = set(), set()
    for spec in step_input_specs(step):
        if spec.binding.step_id is not None:
            (optional if spec.optional else required).add(spec.binding.step_id)
    return optional - required


def step_result_bindings(step):
    return StepBindings(
        step['step_id'], step.get('enabled', True),
        tuple(OutputSpec(item['name'], item['kind']) for item in step['outputs']),
        step_input_specs(step), tuple(step.get('depends_on', [])),
    )


def available_information_plan(raw, *, step_ids=None):
    """Declare the new narrative policy before approval, never while restoring a plan."""
    if type(raw) is not dict:
        return raw
    plan = deepcopy(raw)
    if type(plan.get('steps')) is not list:
        return plan
    for step in plan['steps']:
        if type(step) is not dict or type(step.get('arguments')) is not dict:
            continue
        if step_ids is not None and step.get('step_id') not in step_ids:
            continue
        outputs = step.get('outputs')
        requirement = step['arguments'].get('tabular_requirement') or {}
        complete_tabular = requirement.get('mode') in ('complete_records', 'calculation')
        calculation_answer = requirement.get('mode') == 'calculation_answer'
        if (
            step.get('capability_id') == CAPABILITY_COMPOSE
            and type(outputs) is list and outputs and all(is_narrative_output(item) for item in outputs)
            and (calculation_answer or not complete_tabular)
        ):
            step['arguments'].setdefault('response_policy', AVAILABLE_INFORMATION_POLICY)
        narrative = uses_available_information(step) or (
            step.get('capability_id') == 'render_file'
            and step['arguments'].get('profile') in NARRATIVE_EXPORT_PROFILES
        )
        if narrative and type(step.get('inputs')) is dict:
            for value in step['inputs'].values():
                if (
                    type(value) is dict and 'binding' in value
                    and type(value.get('allow_partial', False)) is bool
                    and (calculation_answer or not complete_tabular)
                    and not (
                        calculation_answer
                        and (value.get('binding') or {}).get('output_name')
                        in {'context', 'records', 'lineage', 'coverage'}
                    )
                ):
                    value['allow_partial'] = True
    return plan


def completed_work_answer_plan(raw, *, retained):
    """The approved plan with a file's content written as the reply, or None where that does not apply.

    For an attempt in which everything was gathered and reasoned and only a file could not be
    made: the step that prepares the file's content failed its format check, or the file was
    refused when it was rendered. Running the same plan again fails the same way, and the
    person was left with no answer although the work behind it was complete (run 12: a deck
    of telemetry figures).

    The plan this returns is derived from the approved one and nothing else, so the same
    attempt always gives the same plan. Every completed step stays exactly as it was. The
    steps that did not complete are left out, and one compose step is added that reads what
    the failed content step read (or the prepared content, where only the rendering failed)
    and writes it as the reply. It uses the model the approved content step was given, if any, and
    adds no capability and no source. A file with no step left to make it is no longer a
    planned deliverable; it is kept as ``undelivered_files``, which the reply states.

    It never applies to a plan that writes an answer of its own: there the answer either was
    delivered or failed for a reason of reasoning, which this does not paper over. It applies
    to one content step and its files at a time.
    """
    if type(raw) is not dict or type(raw.get('steps')) is not list:
        return None
    steps = [step for step in raw['steps'] if type(step) is dict]
    by_id = {step.get('step_id'): step for step in steps}
    if COMPLETED_WORK_ANSWER_ID in by_id or (raw.get('final_response') or {}).get('step_id'):
        return None
    remaining = [step for step in steps if step.get('enabled', True) and step.get('step_id') not in retained]
    contents = [step for step in remaining if step.get('capability_id') == CAPABILITY_COMPOSE]
    renders = [step for step in remaining if step.get('capability_id') == 'render_file']
    if not renders or len(contents) + len(renders) != len(remaining) or len(contents) > 1:
        return None

    def source(step):
        binding = ((step.get('inputs') or {}).get('source') or {}).get('binding')
        binding = binding if type(binding) is dict else {}
        return binding.get('step_id'), binding.get('output_name')

    sources = {source(step) for step in renders}
    if contents:
        content = contents[0]
        requirement = (content.get('arguments') or {}).get('tabular_requirement') or {}
        if any(step_id != content['step_id'] for step_id, _name in sources) or requirement.get('mode') == 'complete_records':
            return None
        inputs, depends_on = deepcopy(content.get('inputs') or {}), list(content.get('depends_on') or [])
        arguments = {
            name: deepcopy(value) for name, value in (content.get('arguments') or {}).items() if name != 'instruction'
        }
    else:
        if len(sources) != 1:
            return None
        step_id, output_name = next(iter(sources))
        content = by_id.get(step_id)
        if (
            content is None or step_id not in retained or content.get('capability_id') != CAPABILITY_COMPOSE
            or not isinstance(output_name, str)
        ):
            return None
        inputs = {'prepared_content': {
            'allow_partial': False, 'binding': InputBinding(step_id=step_id, output_name=output_name).to_dict(),
        }}
        depends_on = [step_id]
        arguments = {
            'content_intent': 'substantive', 'response_policy': 'complete_inputs',
            'knowledge_basis': (content.get('arguments') or {}).get('knowledge_basis', 'sources'),
        }
    if type(inputs) is not dict or not inputs:
        return None
    for value in inputs.values():
        binding = value.get('binding') if type(value) is dict else None
        if type(binding) is not dict or (binding.get('step_id') not in retained and not binding.get('existing_result')):
            return None
    undelivered = sorted({value for step in renders for value in step.get('delivers') or () if isinstance(value, str)})
    if not undelivered:
        return None
    descriptions = [
        item['description'].strip().rstrip('.') for item in raw.get('deliverables') or ()
        if type(item) is dict and item.get('id') in undelivered
        and isinstance(item.get('description'), str) and item['description'].strip()
    ]
    arguments['instruction'] = ' '.join((
        'A file requested here could not be created. From the supplied results, write as the reply '
        'the content that file was to carry, and say that the file could not be created.',
        *(f'File not created: {text}.' for text in descriptions),
    ))
    plan = deepcopy(raw)
    left_out = {step['step_id'] for step in remaining}
    plan['steps'] = [step for step in plan['steps'] if step.get('step_id') not in left_out]
    plan['steps'].append({
        'step_id': COMPLETED_WORK_ANSWER_ID, 'capability_id': CAPABILITY_COMPOSE,
        'title': 'Answer from the completed work',
        'rationale': 'A requested file could not be created, so its content is written as the reply.',
        'role': content.get('role', 'reason'), 'enabled': True, 'optional': False, 'status': 'pending',
        'estimated_cost': content.get('estimated_cost', 'low'),
        'depends_on': depends_on, 'inputs': inputs,
        'outputs': [{'kind': 'markdown-v1', 'name': 'answer'}],
        'arguments': arguments, 'delivers': [COMPLETED_WORK_ANSWER_ID],
        **{name: deepcopy(content[name]) for name in ('model_binding', 'model_task') if name in content},
    })
    plan['deliverables'] = [
        *(
            item for item in plan.get('deliverables') or ()
            if type(item) is dict and item.get('implicit') is not True and item.get('id') not in undelivered
        ),
        {
            'id': COMPLETED_WORK_ANSWER_ID, 'kind': 'answer', 'requested': 'explicit', 'status': 'planned',
            'description': 'The content of a file that could not be created, written as the reply.',
        },
    ]
    plan['final_response'] = InputBinding(step_id=COMPLETED_WORK_ANSWER_ID, output_name='answer').to_dict()
    approval = deepcopy(plan.get('approval'))
    try:
        # The checks a saved plan gets before it runs, with nothing further edited.
        plan = apply_plan_edits(plan, {})
    except (PlanValidationError, ResultContractError, KeyError, TypeError, ValueError):
        return None
    if approval is None:
        plan.pop('approval', None)
    else:
        plan['approval'] = approval
    plan['outputs'] = build_plan_outputs(plan)
    plan['undelivered_files'] = [
        {'id': item['id'], 'description': item.get('description') or ''}
        for item in raw.get('deliverables') or () if type(item) is dict and item.get('id') in undelivered
    ]
    return plan


# What a compose step is told when steps it read stayed unavailable and were left out (1.0.89).
# The steps are named by their capabilities' labels, from the registry.
UNAVAILABLE_SOURCE_ANSWER_NOTE = (
    'These planned steps stayed unavailable after they were retried, so their results are not '
    'supplied: {labels}. Answer from the supplied results, and say that these results were not '
    'available for this answer.'
)


def completed_workflow_run(raw, retained):
    """Whether a step of the plan that starts a saved workflow is among the completed steps."""
    return any(
        type(step) is dict and step.get('enabled', True)
        and step.get('capability_id') == CAPABILITY_WORKFLOW_RUN and step.get('step_id') in retained
        for step in raw.get('steps') or ()
    )


def unavailable_gather_answer_plan(raw, *, retained, unavailable):
    """The approved plan answered without steps that stayed unavailable, or None.

    For an attempt whose only failed steps are of a capability an answer may be written
    without (``answer_without_when_unavailable``: web search), each failed on a provider
    condition that passes after its retries. In run 18 one web search failed on all three
    attempts of a turn, and the turn ended with no answer although the documents it was to
    be read with had been analyzed (OWEB-02).

    The plan this returns is derived from the approved one and nothing else, so the same
    attempt always gives the same plan. Every completed step stays exactly as it was. The
    unavailable steps are left out. Each compose step that read them reads its other inputs
    only, answers from what is available, and is told which planned steps were not available
    (by their capabilities' labels), so the answer says so. It adds no capability and no
    source. Every other step that did not complete must be a compose step or a file made
    from one; anything else gives None. A compose step that read nothing but the unavailable
    steps gives None too, unless a completed step started a saved workflow (from 1.0.328): each
    answer is told what became of that run (``workflow_run_answer_fact``), so it still has
    something to say. In run 26 "Run it now" started the workflow and ended with no answer,
    because the one search its answer read failed on every attempt (WF-09).
    """
    if type(raw) is not dict or type(raw.get('steps')) is not list:
        return None
    unavailable = {value for value in unavailable or () if isinstance(value, str)}
    retained = {value for value in retained or () if isinstance(value, str)}
    steps = [step for step in raw['steps'] if type(step) is dict]
    allowed = answer_without_when_unavailable_capability_ids()
    remaining = [step for step in steps if step.get('enabled', True) and step.get('step_id') not in retained]
    remaining_ids = {step.get('step_id') for step in remaining}
    if not unavailable or not unavailable <= remaining_ids or unavailable & retained:
        return None
    labels = []
    for step in remaining:
        if step.get('step_id') in unavailable:
            if step.get('capability_id') not in allowed:
                return None
            label = (get_capability(step['capability_id']) or {}).get('label') or step['capability_id']
            if label not in labels:
                labels.append(label)
        elif step.get('capability_id') not in (CAPABILITY_COMPOSE, 'render_file'):
            return None
    note = UNAVAILABLE_SOURCE_ANSWER_NOTE.format(labels='; '.join(labels))
    started_workflow = completed_workflow_run(raw, retained)
    plan = deepcopy(raw)
    plan['steps'] = [
        step for step in plan['steps'] if not (type(step) is dict and step.get('step_id') in unavailable)
    ]
    answered = set()
    for step in plan['steps']:
        if type(step) is not dict or step.get('step_id') not in remaining_ids:
            continue
        inputs = step.get('inputs') if type(step.get('inputs')) is dict else {}
        dropped = {
            name for name, value in inputs.items()
            if type(value) is dict and ((value.get('binding') or {}).get('step_id') in unavailable)
        }
        if dropped and step.get('capability_id') != CAPABILITY_COMPOSE:
            return None
        if dropped:
            kept = {name: value for name, value in inputs.items() if name not in dropped}
            if not kept and not started_workflow:
                return None
            step['inputs'] = kept
            arguments = step.get('arguments') if type(step.get('arguments')) is dict else {}
            instruction = str(arguments.get('instruction') or '').strip()
            step['arguments'] = {
                **arguments, 'instruction': f'{instruction} {note}'.strip(),
            }
            answered.add(step['step_id'])
        step['depends_on'] = [
            value for value in step.get('depends_on') or () if value not in unavailable
        ]
    if not answered:
        return None
    plan = available_information_plan(plan, step_ids=answered)
    approval = deepcopy(plan.get('approval'))
    try:
        # The checks a saved plan gets before it runs, with nothing further edited.
        plan = apply_plan_edits(plan, {})
    except (PlanValidationError, ResultContractError, KeyError, TypeError, ValueError):
        return None
    if approval is None:
        plan.pop('approval', None)
    else:
        plan['approval'] = approval
    plan['outputs'] = build_plan_outputs(plan)
    return plan


def _validate_native_evidence_output(raw, outputs):
    """A compose step's native_evidence output has the server's kind and columns (from 1.0.180).

    The step keeps those records when it reads a native inspection; a plan declares the output
    only to export them. The step still declares the answer its model writes.
    """
    if type(outputs) is not list:
        return
    declared = [item for item in outputs if isinstance(item, dict) and item.get('name') == NATIVE_EVIDENCE_OUTPUT]
    if not declared:
        return
    expected = [dict(column) for column in NATIVE_EVIDENCE_COLUMNS]
    item = declared[0]
    shape_ok = (
        set(item) == {'name', 'kind', 'columns'} and item.get('kind') == NATIVE_EVIDENCE_KIND
        and type(item.get('columns')) is list
        and [
            {'name': column.get('name'), 'value_type': column.get('value_type'), 'nullable': column.get('nullable', False)}
            if isinstance(column, dict) else None
            for column in item['columns']
        ] == expected
    )
    if not shape_ok or len(outputs) < 2:
        raise _step_contract_error(
            'The native evidence output is declared with a shape the server does not make.', raw,
            code='plan_outputs_invalid', rule='native_evidence_output_invalid',
            feedback={
                'correction': (
                    f'Declare {NATIVE_EVIDENCE_OUTPUT} as {{"name":"{NATIVE_EVIDENCE_OUTPUT}","kind":'
                    f'"{NATIVE_EVIDENCE_KIND}"}} with no columns, schema or profile; the server fills '
                    'its columns. Declare it only beside the answer this step writes, on a step that '
                    'reads a native document inspection, and only to export it with render_file.'
                ),
            },
        )


# What a records output written by a compose step lists (from 1.0.232). Each such output states
# it, so the server can count it: one row for every item of the named inputs ("all"), the items
# of those inputs a stated condition selects ("selected", with the condition recorded), or rows
# no input of the step holds, written by the step itself ("authored"). In run 24 the registers an
# answer step wrote changed row count between runs (OIG-10 13 against 27, FAA-10 2 against 16),
# and nothing stated what any of them had to cover. A register can list the rows of more than
# one table (run 23's OIG-10 register listed reconciled records and evidence findings), so a
# declaration names one or more inputs and counts their items together.
RECORDS_ENUMERATION_KEY = 'enumerates'
RECORDS_ENUMERATION_ALL = 'all'
RECORDS_ENUMERATION_SELECTED = 'selected'
RECORDS_ENUMERATION_AUTHORED = 'authored'
RECORDS_ENUMERATION_ROWS = (
    RECORDS_ENUMERATION_ALL, RECORDS_ENUMERATION_SELECTED, RECORDS_ENUMERATION_AUTHORED,
)
RECORDS_ENUMERATION_CONDITION_MAX = 300
# As many inputs as a step's contract admits (from 1.0.254): a register may read every one.
RECORDS_ENUMERATION_INPUTS_MAX = 32
# What the planner is told once about rows authored by a step that reads records (from 1.0.254).
RECORDS_AUTHORED_READS_RECORDS = 'records_authored_reads_records'
RECORDS_ENUMERATION_FORMS = {
    RECORDS_ENUMERATION_ALL: {'inputs': ['<an input of this step>'], 'rows': RECORDS_ENUMERATION_ALL},
    RECORDS_ENUMERATION_SELECTED: {
        'inputs': ['<an input of this step>'], 'rows': RECORDS_ENUMERATION_SELECTED,
        'condition': '<the condition that selects its rows, at most 300 characters>',
    },
    RECORDS_ENUMERATION_AUTHORED: {'rows': RECORDS_ENUMERATION_AUTHORED},
}


def records_enumeration_problem(enumerates, step):
    """What is wrong with an output's ``enumerates`` declaration, as a rule name, or None."""
    if type(enumerates) is not dict:
        return 'records_enumeration_invalid'
    rows = enumerates.get('rows')
    if rows not in RECORDS_ENUMERATION_ROWS:
        return 'records_enumeration_invalid'
    if rows == RECORDS_ENUMERATION_AUTHORED:
        return None if set(enumerates) == {'rows'} else 'records_enumeration_invalid'
    expected = {'inputs', 'rows'} | ({'condition'} if rows == RECORDS_ENUMERATION_SELECTED else set())
    if set(enumerates) != expected:
        return 'records_enumeration_invalid'
    if rows == RECORDS_ENUMERATION_SELECTED:
        condition = enumerates['condition']
        if type(condition) is not str or not condition.strip() or len(condition) > RECORDS_ENUMERATION_CONDITION_MAX:
            return 'records_enumeration_invalid'
    named = enumerates['inputs']
    if (
        type(named) is not list or not 1 <= len(named) <= RECORDS_ENUMERATION_INPUTS_MAX
        or any(type(name) is not str for name in named) or len(set(named)) != len(named)
    ):
        return 'records_enumeration_invalid'
    inputs = step.get('inputs') if type(step.get('inputs')) is dict else {}
    if any(name not in inputs for name in named):
        return 'records_enumeration_input_unknown'
    return None


def _records_enumeration_feedback(step, output_name, **facts):
    """What a records output's declaration must state, and the facts of this step, for its planner."""
    inputs = step.get('inputs') if type(step.get('inputs')) is dict else {}
    return {
        'step_id': step.get('step_id'), 'output': output_name,
        'inputs_this_step_has': sorted(name for name in inputs if type(name) is str)[:RECORDS_ENUMERATION_INPUTS_MAX],
        'enumerates_forms': deepcopy(RECORDS_ENUMERATION_FORMS),
        **facts,
        'correction': (
            'Each records-v1 output of a compose step declares enumerates. Use rows all when it lists one '
            'row for each item of the named records inputs, rows selected with the condition that picks '
            'its rows when it lists some of them, and rows authored when no input of the step holds its items.'
        ),
    }


def _records_outputs_written(step):
    """The records-v1 outputs a compose step's model writes: not the server's own, not Word provenance."""
    if step.get('capability_id') != CAPABILITY_COMPOSE or (step.get('arguments') or {}).get('annotation_provenance_input'):
        return []
    return [
        output for output in step.get('outputs') or ()
        if isinstance(output, dict) and output.get('kind') == 'records-v1'
        and output.get('name') != NATIVE_EVIDENCE_OUTPUT
    ]


def require_records_enumerations(steps):
    """Refuse a new plan with a records output that does not state what it enumerates (from 1.0.232).

    Applied to planner output only (``normalize_plan``). A plan saved before keeps running: an
    output without the declaration is read as not stated, and nothing counts its rows.
    """
    for step in steps or ():
        if not step.get('enabled', True):
            continue
        for output in _records_outputs_written(step):
            if RECORDS_ENUMERATION_KEY not in output:
                raise _step_contract_error(
                    'A records output states what it enumerates.', step,
                    code='plan_outputs_invalid', rule='records_enumeration_required',
                    feedback=_records_enumeration_feedback(step, output.get('name')),
                )


# How a file renders a table the plan already holds, by format: every column as it is, or the
# columns named in options.columns.
_TABLE_RENDER_PROFILES = {
    'csv': ('exact_tabular_records_v1', 'tabular_records_v1'),
    'xlsx': ('exact_tabular_workbook_v1', 'tabular_workbook_v1'),
}


def _enumerated_input(step, name, produced, existing_results):
    """The binding, kind and columns (or None) of one input a declaration names, or None."""
    named = (step.get('inputs') or {}).get(name)
    if not isinstance(named, dict) or not isinstance(named.get('binding'), dict):
        # Refused, with its rule, where the step's outputs are checked.
        return None
    binding = InputBinding.from_dict(named['binding'])
    if binding.existing_result is not None:
        reference = (existing_results or {}).get(binding.existing_result)
        return binding, getattr(reference, 'kind', None), [
            column.name for column in getattr(reference, 'columns', ())
        ] or None
    source = produced.get((binding.step_id, binding.output_name)) or {}
    return binding, source.get('kind'), [
        column.get('name') for column in source.get('columns') or () if isinstance(column, dict)
    ] or None


def authored_records_over_records(steps, existing_results=None):
    """The records outputs declared ``authored`` by a step that reads records, with those inputs.

    ``authored`` says no input of the step holds the rows' items, and nothing counts such rows.
    In run 25 (OIG-10 t3) an answer step read ten record results, 82 items, and declared its
    register authored. Only the step's own inputs are read: a composed answer made from records
    holds no rows. A fact for the plan's author, not a refusal (from 1.0.254): the planner is told
    once, and a plan returned unchanged stands.
    """
    produced = {
        (step['step_id'], output['name']): output for step in steps or () for output in step.get('outputs') or ()
        if isinstance(output, dict)
    }
    found = []
    for step in steps or ():
        if not step.get('enabled', True):
            continue
        for output in _records_outputs_written(step):
            if (output.get(RECORDS_ENUMERATION_KEY) or {}).get('rows') != RECORDS_ENUMERATION_AUTHORED:
                continue
            read = []
            for name in step.get('inputs') or {}:
                binding, kind, _ = _enumerated_input(step, name, produced, existing_results) or (None, None, None)
                if kind != 'records-v1':
                    continue
                reference = (existing_results or {}).get(binding.existing_result)
                read.append({
                    'input': name,
                    **({'existing_result': binding.existing_result} if binding.existing_result is not None else {
                        'step_id': binding.step_id, 'output_name': binding.output_name,
                    }),
                    **({'item_count': reference.item_count} if reference is not None else {}),
                })
            if read:
                found.append({
                    'step_id': step['step_id'], 'output': output.get('name'),
                    'records_inputs_this_step_reads': read[:RECORDS_ENUMERATION_INPUTS_MAX],
                })
    return found


def authored_records_observation(found):
    """What the planner is told, once, about records it declared ``authored`` over records inputs."""
    return (
        'An observation about that plan. It is not a refusal. '
        + json.dumps({'observation': {
            'code': RECORDS_AUTHORED_READS_RECORDS,
            'records_outputs': found[:PLAN_FEEDBACK_MAX_PROBLEMS],
            **({'records_outputs_not_listed': len(found) - PLAN_FEEDBACK_MAX_PROBLEMS}
               if len(found) > PLAN_FEEDBACK_MAX_PROBLEMS else {}),
            'enumerates_forms': RECORDS_ENUMERATION_FORMS,
            'plan_accepted_if_returned_unchanged': True,
        }}, sort_keys=True)
        + ' Each output listed declares rows authored, which says no input of its step holds its items, '
        'and its step reads the records inputs listed with it. Where its rows are items of those inputs, '
        'return the complete plan with rows all, or rows selected and its condition, naming the inputs '
        'they come from. Where they are not, return the same plan. Return one JSON object.'
    )


def _validate_records_enumerations(steps, existing_results):
    """The declarations checked against the plan: inputs are rows, and a copy is not rendered.

    A records output that enumerates ``all`` of one input and declares only columns that input
    holds lists that input again. A csv or xlsx file of it renders that input directly; the plan
    is refused and told which result to bind (from 1.0.232). In run 24 FAA-10's summary file was
    rendered from the rows an answer step copied from a calculation's 2 records.
    """
    produced = {
        (step['step_id'], output['name']): output for step in steps for output in step.get('outputs') or ()
        if isinstance(output, dict)
    }
    renders = {}
    for step in steps:
        if step.get('capability_id') != 'render_file' or not step.get('enabled', True):
            continue
        for spec in step_input_specs(step):
            if spec.binding.step_id is not None:
                renders.setdefault((spec.binding.step_id, spec.binding.output_name), []).append(step)
    for step in steps:
        for output in _records_outputs_written(step):
            enumerates = output.get(RECORDS_ENUMERATION_KEY)
            if not isinstance(enumerates, dict) or enumerates.get('rows') == RECORDS_ENUMERATION_AUTHORED:
                continue
            read = [
                (name, _enumerated_input(step, name, produced, existing_results))
                for name in enumerates.get('inputs') or ()
            ]
            if any(found is None for _, found in read):
                continue
            not_rows = {name: found[1] for name, found in read if found[1] != 'records-v1'}
            if not_rows:
                raise _step_contract_error(
                    'A records output enumerates the items of inputs that hold rows.', step,
                    code='plan_outputs_invalid', rule='records_enumeration_input_not_records',
                    feedback=_records_enumeration_feedback(
                        step, output.get('name'), inputs_that_are_not_records=not_rows,
                    ),
                )
            if enumerates['rows'] != RECORDS_ENUMERATION_ALL or len(read) != 1:
                continue
            name, (binding, _, columns) = read[0]
            names = [column.get('name') for column in output.get('columns') or () if isinstance(column, dict)]
            if columns is None or not set(names) <= set(columns):
                continue
            for render in renders.get((step['step_id'], output.get('name')), ()):
                profiles = _TABLE_RENDER_PROFILES.get((render.get('arguments') or {}).get('output_format'))
                if profiles is None:
                    continue
                render_with = (
                    {'profile': profiles[0]} if names == columns
                    else {'profile': profiles[1], 'options': {'columns': names}}
                )
                raise _step_contract_error(
                    'A file of every row of a table, in columns that table holds, renders that table.', render,
                    code='plan_outputs_invalid', rule='records_render_restates_its_input',
                    feedback={
                        'render_step_id': render.get('step_id'),
                        'renders': {'step_id': step['step_id'], 'output': output.get('name')},
                        'which_lists_every_row_of': {'input': name, 'columns': columns},
                        'bind_the_render_to': binding.to_dict(),
                        'with': render_with,
                        'correction': (
                            'Bind the file step\'s source to the table the output lists every row of, with '
                            'the profile and columns given here, and drop the output from the compose step '
                            'when nothing else reads it.'
                        ),
                    },
                )


def _dependency_outputs(raw, capability, composition_profiles, arguments):
    required, optional = get_capability_result_outputs(capability, arguments)
    fixed = [{'name': name, 'kind': kind} for name, kind in required.items()]
    outputs = raw.get('outputs', fixed)
    if capability['id'] in ('document_create_from_reference', 'document_refresh'):
        prepared = [{'name': 'transformation', 'kind': 'structured-v1', 'profile': 'document_transform_v1'}]
        if outputs not in (fixed, prepared) or 'document_transform_v1' not in (composition_profiles or {}):
            raise PlanValidationError('The document transformation output profile is unavailable or invalid.')
        return prepared
    if capability['role'] == 'render':
        if outputs != []:
            raise _step_contract_error('Render delivers files, not named retained data outputs.', raw,
                                       code='plan_outputs_invalid', rule='render_outputs_must_be_empty')
        return []
    if type(outputs) is not list or not 1 <= len(outputs) <= 32:
        raise _step_contract_error('Each step must declare its supported named outputs.', raw,
                                   code='plan_outputs_invalid', rule='outputs_list_required')
    if capability['id'] != CAPABILITY_COMPOSE:
        allowed = {**required, **optional}
        for output in outputs:
            if type(output) is not dict or set(output) != {'name', 'kind'}:
                raise _step_contract_error('The output declaration does not match the producing capability.', raw,
                                           code='plan_outputs_invalid', rule='fixed_output_shape_invalid')
            try:
                OutputSpec(output['name'], output['kind'])
            except ResultContractError as exc:
                raise _step_contract_error('The output declaration is invalid.', raw,
                                           code='plan_outputs_invalid', rule='output_name_or_kind_invalid') from exc
            if allowed.get(output['name']) != output['kind']:
                raise _step_contract_error('The output declaration does not match the producing capability.', raw,
                                           code='plan_outputs_invalid', rule='fixed_output_not_supported')
        if not set(required).issubset({output['name'] for output in outputs}):
            raise _step_contract_error('The output declaration omits a required producing-capability output.', raw,
                                       code='plan_outputs_invalid', rule='fixed_output_missing')
        return deepcopy(outputs)
    supported = capability['result_output_kinds']
    _validate_native_evidence_output(raw, outputs)
    # The outputs the step's model writes: a declared native_evidence output is the server's.
    written = [
        output for output in outputs
        if not (isinstance(output, dict) and output.get('name') == NATIVE_EVIDENCE_OUTPUT)
    ]
    tabular_requirement = arguments.get('tabular_requirement') or {}
    if (
        tabular_requirement.get('mode') == 'overview'
        and type(outputs) is list
        and not all(
            isinstance(output, dict) and is_narrative_output(output)
            for output in written
        )
    ):
        raise _step_contract_error(
            'Tabular overview work may prepare narrative outputs, not records or structured datasets.',
            raw, code='plan_outputs_invalid', rule='tabular_overview_output_invalid',
        )
    if (
        tabular_requirement.get('mode') in ('complete_records', 'calculation')
        and arguments.get('response_policy') == AVAILABLE_INFORMATION_POLICY
    ):
        raise _step_contract_error(
            'Complete tabular work cannot use an available-information response policy.',
            raw, code='plan_arguments_invalid', rule='tabular_complete_policy_required',
        )
    annotation_provenance = arguments.get('annotation_provenance_input')
    if annotation_provenance and (
        type(outputs) is not list or len(outputs) != 1
        or not isinstance(outputs[0], dict) or outputs[0].get('kind') != 'records-v1'
    ):
        raise _step_contract_error(
            'Native Word comment provenance requires exactly one records-v1 composition output.',
            raw, code='plan_outputs_invalid', rule='annotation_provenance_records_required',
            # What the step declared and what it may declare (from 0.261.514). Told only the
            # rule, a planner returned the same plan and the request could not be planned.
            feedback={
                'outputs_this_step_declares': [
                    {'name': item.get('name'), 'kind': item.get('kind')}
                    for item in (outputs if type(outputs) is list else ()) if isinstance(item, dict)
                ][:PLAN_FEEDBACK_MAX_PROBLEMS],
                'correction': (
                    'A compose step that sets annotation_provenance_input declares exactly one '
                    'output, and its kind is records-v1. Any other output this step declares, such '
                    'as a note or the content of a file, belongs on a separate compose step that '
                    'takes this step\'s records output as an input.'
                ),
            },
        )
    for item in outputs:
        if (
            type(item) is not dict
            or set(item) - {'name', 'kind', 'columns', 'schema', 'profile', RECORDS_ENUMERATION_KEY}
            or not {'name', 'kind'}.issubset(item)
        ):
            raise _step_contract_error('The composition output declaration is invalid.', raw,
                                       code='plan_outputs_invalid', rule='compose_output_shape_invalid')
        try:
            OutputSpec(item['name'], item['kind'])
        except ResultContractError as exc:
            raise _step_contract_error('The composition output declaration is invalid.', raw,
                                       code='plan_outputs_invalid', rule='output_name_or_kind_invalid') from exc
        if item['kind'] not in supported:
            raise _step_contract_error('The composition output kind is unsupported.', raw,
                                       code='plan_outputs_invalid', rule='compose_output_kind_unsupported')
        if item['kind'] == 'records-v1':
            columns = item.get('columns')
            if type(columns) is not list or not columns:
                raise _step_contract_error('Records require an explicit ordered column schema.', raw,
                                           code='plan_outputs_invalid', rule='record_columns_required')
            parsed = tuple(RecordColumn.from_dict(column) for column in columns)
            if len(parsed) > 256 or len({column.name for column in parsed}) != len(parsed):
                raise PlanValidationError('The record column schema is invalid.')
            if annotation_provenance:
                from functions_orchestration_excel import WORD_COMMENT_PROVENANCE_COLUMNS

                required = set(WORD_COMMENT_PROVENANCE_COLUMNS)
                if not required <= {column.name for column in parsed}:
                    raise _step_contract_error(
                        'The disposition records do not declare every native Word provenance column.',
                        raw, code='plan_outputs_invalid', rule='annotation_provenance_columns_required',
                    )
        elif 'columns' in item:
            raise PlanValidationError('Only records may declare columns.')
        if RECORDS_ENUMERATION_KEY in item:
            rule = (
                'records_enumeration_not_records' if item['kind'] != 'records-v1'
                else records_enumeration_problem(item[RECORDS_ENUMERATION_KEY], raw)
            )
            if rule is not None:
                raise _step_contract_error(
                    'A records output states what it enumerates in one of three forms.', raw,
                    code='plan_outputs_invalid', rule=rule,
                    feedback=_records_enumeration_feedback(raw, item['name']),
                )
        if 'schema' in item:
            if item['kind'] != 'structured-v1':
                raise PlanValidationError('An inline schema requires structured content.')
            validate_inline_output_schema(item['schema'])
        if 'profile' in item:
            if (
                item['kind'] != 'structured-v1' or type(item['profile']) is not str
                or item['profile'] not in (composition_profiles or {})
            ):
                raise PlanValidationError('The prepared-content profile is unavailable.')
    if (
        arguments.get('response_policy') == AVAILABLE_INFORMATION_POLICY
        and not all(is_narrative_output(item) for item in written)
    ):
        # Coded, so the planner is told and can correct it. Uncoded, this refusal ended a
        # turn on its first planning call (three turns in the 30 November 2026 run).
        raise _step_contract_error(
            'Available-information responses require narrative outputs, not datasets.', raw,
            code='plan_outputs_invalid', rule='available_information_outputs_must_be_narrative',
            feedback={
                'response_policy': AVAILABLE_INFORMATION_POLICY,
                'outputs_that_are_not_narrative': [
                    {'name': item.get('name'), 'kind': item.get('kind')}
                    for item in written if not is_narrative_output(item)
                ],
                'correction': (
                    'A step with this response_policy may declare narrative outputs only. Remove the '
                    'response_policy when the step must produce records or a dataset, or keep the '
                    'policy and declare only narrative outputs.'
                ),
            },
        )
    return deepcopy(outputs)


def _validate_render_requests(steps, existing_results, export_catalog=None):
    admitted_pairs = admitted_export_pairs(export_catalog) if export_catalog is not None else None
    renders = [step for step in steps if step['capability_id'] == 'render_file']
    if not renders:
        return
    # The shared registry validates representation compatibility without rendering.
    from functions_generated_file_exports import GeneratedFileExportError, GeneratedFileExportRequest
    from functions_generated_export_registry import resolve_generated_file_export_format

    produced = {
        (step['step_id'], output['name']): output['kind']
        for step in steps for output in step['outputs']
    }
    for step in renders:
        source = step_input_specs(step)[0].binding
        kind = (
            existing_results[source.existing_result].kind if source.existing_result is not None
            else produced[(source.step_id, source.output_name)]
        )
        capability = get_capability('render_file', contract_version=2)
        arguments = step['arguments']
        if admitted_pairs is not None and (arguments['output_format'], arguments['profile']) not in admitted_pairs:
            raise PlanValidationError(
                'The requested file format and profile are not admitted for this plan.',
                code='capability_unavailable',
            )
        options = deepcopy(arguments.get('options') or {})
        if 'columns' in options:
            options['columns'] = tuple(options['columns'])
        request = GeneratedFileExportRequest(
            output_format=arguments['output_format'], profile=arguments['profile'], **options,
        )
        try:
            resolve_generated_file_export_format(request, capability['render_source_kinds'][kind])
        except GeneratedFileExportError as exc:
            raise PlanValidationError(
                'The requested file representation does not support its bound source or options.',
                code='result_kind_incompatible',
            ) from exc


def _optional_input_kind(spec, produced, existing_results):
    if spec.binding.existing_result is not None:
        reference = (existing_results or {}).get(spec.binding.existing_result)
        return getattr(reference, 'kind', None)
    return produced.get((spec.binding.step_id, spec.binding.output_name))


def _apply_image_input_policy(steps, existing_results):
    """A generated image is illustrative: its consumer can always be written without it.

    Image inputs are therefore optional, so one failed image never blocks the answer or a
    file; the delivery notes report it. Only the answer basis rules the other inputs.
    """
    produced = {
        (step['step_id'], output['name']): output['kind'] for step in steps for output in step['outputs']
    }
    steps_by_id = {step['step_id']: step for step in steps}
    for step in steps:
        for value in step['inputs'].values():
            if type(value) is not dict or type(value.get('binding')) is not dict:
                continue
            binding = InputBinding.from_dict(value['binding'])
            if (
                step['capability_id'] in (CAPABILITY_COMPOSE, 'document_create_from_reference', 'document_refresh')
                and binding.step_id is not None
                and produced.get((binding.step_id, binding.output_name)) == IMAGE_ASSET_KIND
            ):
                value['optional'] = True
    for step in steps:
        specs = step_input_specs(step)
        knowledge_optional = [
            spec for spec in specs
            if spec.optional and _optional_input_kind(spec, produced, existing_results) != IMAGE_ASSET_KIND
        ]
        if knowledge_optional and step['arguments'].get('knowledge_basis') not in GENERAL_KNOWLEDGE_BASES:
            calculation_answer = False
            requirement_matches = (
                (step['arguments'].get('tabular_requirement') or {}).get('mode')
                == 'calculation_answer'
                and step['arguments'].get('knowledge_basis') == 'sources'
            )
            if requirement_matches:
                calculation_answer = all(
                    spec.binding.step_id is not None
                    and spec.binding.output_name in {'records', 'lineage', 'coverage'}
                    and (producer := steps_by_id.get(spec.binding.step_id)) is not None
                    and producer.get('capability_id') == CAPABILITY_TABULAR_ANALYZE
                    and (producer.get('arguments') or {}).get('native_operation') == 'relate'
                    and (producer.get('arguments') or {}).get('calculation_mode') == 'prepared-v1'
                    for spec in knowledge_optional
                )
            if not calculation_answer:
                raise PlanValidationError(
                    'An optional input requires an answer basis that allows general knowledge.',
                )


def _require_merge_mapping_producers(steps):
    """A merge's mapping input must come from a compose step that prepared a column mapping.

    A retained result named by alias is checked against the profile when the merge runs.
    """
    by_id = {step['step_id']: step for step in steps}
    for step in steps:
        if step['capability_id'] != CAPABILITY_TABULAR_MERGE:
            continue
        for spec in step_input_specs(step):
            if spec.name != 'mapping' or spec.binding.step_id is None:
                continue
            producer = by_id.get(spec.binding.step_id)
            if producer is None:
                # A missing producer is reported by the binding validation that follows.
                continue
            output = next(
                (item for item in producer['outputs'] if item.get('name') == spec.binding.output_name), None,
            )
            if (
                producer['capability_id'] != CAPABILITY_COMPOSE
                or (output or {}).get('profile') != TABULAR_COLUMN_MAPPING_PROFILE
            ):
                raise PlanValidationError(
                    f'Step "{step["step_id"]}" binds a "mapping" input that is not a prepared column '
                    'mapping. Bind the output of a compose step declared as structured-v1 with profile '
                    f'{TABULAR_COLUMN_MAPPING_PROFILE}.',
                    code='mapping_profile_required', rule='merge_mapping_profile',
                )


def _require_assembled_render_sources(steps, existing_results):
    """A merged file renders only from a document merge's assembly, in that merge's format.

    A retained assembly named by alias is checked against its format when the file renders.
    """
    # The profile and format names are plain constants; the export stack stays unloaded.
    from functions_document_merge_assembly import ASSEMBLED_OUTPUT_FORMATS
    from functions_generated_export_registry import ASSEMBLED_DOCUMENT_PROFILE

    by_id = {step['step_id']: step for step in steps}
    for step in steps:
        if step['capability_id'] != 'render_file' or step['arguments'].get('profile') != ASSEMBLED_DOCUMENT_PROFILE:
            continue
        sources = [spec.binding for spec in step_input_specs(step) if spec.name == 'source']
        if not sources:
            # A missing source input is reported by the binding validation that follows.
            continue
        source = sources[0]
        if source.existing_result is not None:
            reference = (existing_results or {}).get(source.existing_result)
            producer = getattr(getattr(reference, 'producer', None), 'capability_id', None)
            if producer == CAPABILITY_DOCUMENT_MERGE and getattr(reference, 'output_name', None) == 'assembly':
                continue
            producer_step = None
        else:
            if source.step_id not in by_id:
                # A missing producer is reported by the binding validation that follows.
                continue
            producer_step = by_id[source.step_id]
        if (
            producer_step is None or producer_step['capability_id'] != CAPABILITY_DOCUMENT_MERGE
            or source.output_name != 'assembly'
        ):
            raise PlanValidationError(
                f'Step "{step["step_id"]}" renders a merged file but does not bind the "assembly" output of '
                'a document_merge step. Bind that output, or use a profile that fits the bound source.',
                code='result_kind_incompatible', rule='assembled_render_source',
            )
        kind = producer_step['arguments'].get('kind')
        expected = ASSEMBLED_OUTPUT_FORMATS.get(kind)
        if step['arguments'].get('output_format') != expected:
            raise PlanValidationError(
                f'Step "{step["step_id"]}" renders a {kind} merge in another format. Use output_format '
                f'{expected} for a {kind} merge.',
                code='result_kind_incompatible', rule='assembled_render_format',
            )


def _require_document_transform_sources(steps, existing_results):
    by_id = {step['step_id']: step for step in steps}
    transformations = ('document_create_from_reference', 'document_refresh')
    for step in steps:
        transform = step['capability_id'] in transformations
        rendering = step['capability_id'] == 'render_file' and step['arguments'].get('profile') == 'document_transform_v1'
        if not transform and not rendering:
            continue
        name = 'inspection' if transform else 'source'
        spec = next((item for item in step_input_specs(step) if item.name == name), None)
        if spec is None:
            raise PlanValidationError('A document transformation requires its inspected reference.')
        binding = spec.binding
        if binding.existing_result is not None:
            reference = (existing_results or {}).get(binding.existing_result)
            producer = getattr(getattr(reference, 'producer', None), 'capability_id', None)
            output = getattr(reference, 'output_name', None)
        else:
            producer = (by_id.get(binding.step_id) or {}).get('capability_id')
            output = binding.output_name
        expected = ('document_inspect',) if transform else transformations
        if producer not in expected or output != ('inspection' if transform else 'transformation'):
            raise PlanValidationError(
                'Bind the document inspection to preparation, and its transformation to rendering.',
                code='result_kind_incompatible', rule='document_transform_source',
            )
        if spec.optional or spec.allow_partial:
            raise PlanValidationError('The inspected document and prepared edits must be complete.')


def _reject_workflow_proposal_consumers(steps, final_response):
    """A workflow proposal is reviewed on its own card, so no step and no answer may read it."""
    producers = {step['step_id'] for step in steps if step['capability_id'] == CAPABILITY_WORKFLOW_PROPOSE}
    if not producers:
        return
    for step in steps:
        if step['step_id'] in producers:
            continue
        named = set(step.get('depends_on') or ())
        named.update(spec.binding.step_id for spec in step_input_specs(step) if spec.binding.step_id is not None)
        if named & producers:
            raise PlanValidationError(
                'A workflow proposal is reviewed on its own card. Remove every dependency on the '
                'workflow_propose step and every input bound to its output.',
                code=WORKFLOW_PROPOSAL_NOT_CONSUMABLE_CODE, rule='workflow_proposal_consumed',
            )
    if isinstance(final_response, dict) and final_response.get('step_id') in producers:
        raise PlanValidationError(
            'A workflow proposal is reviewed on its own card. Bind the final response to an answer step instead.',
            code=WORKFLOW_PROPOSAL_NOT_CONSUMABLE_CODE, rule='workflow_proposal_consumed',
        )


def _workflow_proposals_first(steps):
    """Run each workflow proposal, then each workflow start, before every other step, keeping the rest in order.

    The answer that reports a proposal is given what its card will show, so the proposal must
    end before that answer starts (from 1.0.10). A proposal reads nothing and nothing reads it
    (``_reject_workflow_proposal_consumers``), so moving it keeps every declared edge.
    """
    proposals = [step for step in steps if step['capability_id'] == CAPABILITY_WORKFLOW_PROPOSE]
    # Starting a saved workflow comes next (run 26): every answer step is told what became of each
    # run (``workflow_run_answer_fact``), so the run steps end before any answer starts. A
    # workflow_run step depends on nothing, so moving it keeps every declared edge.
    runs = [step for step in steps if step['capability_id'] == CAPABILITY_WORKFLOW_RUN]
    first = {CAPABILITY_WORKFLOW_PROPOSE, CAPABILITY_WORKFLOW_RUN}
    return proposals + runs + [step for step in steps if step['capability_id'] not in first]


def _reject_workflow_run_consumers(steps, final_response, waits=None):
    """Starting a workflow only links to its run, so no step and no answer may read the step.

    The one exception is a step in ``waits``: the server decided that the plan waits for that run,
    and ``compute_workflow_run_waits`` already checked that only answer steps read it.
    """
    waited = set(waits) if isinstance(waits, dict) else set()
    producers = {
        step['step_id'] for step in steps
        if step['capability_id'] == CAPABILITY_WORKFLOW_RUN and step['step_id'] not in waited
    }
    if not producers:
        return
    named = set()
    for step in steps:
        if step['step_id'] in producers:
            continue
        named.update(step.get('depends_on') or ())
        named.update(spec.binding.step_id for spec in step_input_specs(step) if spec.binding.step_id is not None)
    if isinstance(final_response, dict):
        named.add(final_response.get('step_id'))
    if named & producers:
        raise PlanValidationError(
            'A workflow_run step only starts its workflow; the reply links to the run. Remove every '
            'dependency on it, every input bound to its output, and any final_response that selects it.',
            code=WORKFLOW_RUN_INVALID_CODE, rule='workflow_run_consumed',
        )


def _reject_answer_only_consumers(steps, final_response, capability_id, code):
    """What this capability reads reaches the answer only, so only answer steps may read it.

    A stored workflow result is masked wherever the answer is read, and what was said in a conversation
    stays with the person who asked. Any step that names such a step, or names a step that does,
    is tainted; only ``compose`` may name a tainted step, so no file export, analysis, agent or
    action can copy the text out.
    """
    producers = {step['step_id'] for step in steps if step['capability_id'] == capability_id}
    if not producers:
        return
    named = {}
    for step in steps:
        names = set(step.get('depends_on') or ())
        names.update(spec.binding.step_id for spec in step_input_specs(step) if spec.binding.step_id is not None)
        named[step['step_id']] = names
    tainted = set(producers)
    changed = True
    while changed:
        changed = False
        for step in steps:
            if step['step_id'] not in tainted and named[step['step_id']] & tainted:
                tainted.add(step['step_id'])
                changed = True
    for step in steps:
        if step['capability_id'] != CAPABILITY_COMPOSE and named[step['step_id']] & tainted:
            raise PlanValidationError(
                f'A {capability_id} step is read only by the answer. Bind its output to a compose '
                'step, and remove every other step that depends on it or on a step that reads it.',
                code=code, rule=f'{capability_id}_consumed',
            )
    if isinstance(final_response, dict) and final_response.get('step_id') in producers:
        raise PlanValidationError(
            f'A {capability_id} step gathers notes for the answer. Bind the final response to the '
            'compose step that reads it instead.',
            code=code, rule=f'{capability_id}_consumed',
        )


def _reject_workflow_handoff_consumers(steps, final_response):
    """A hand-off is reviewed on its own card and runs later, so no step and no answer may read it."""
    producers = {step['step_id'] for step in steps if step['capability_id'] == CAPABILITY_WORKFLOW_HANDOFF}
    if not producers:
        return
    named = set()
    for step in steps:
        if step['step_id'] in producers:
            continue
        named.update(step.get('depends_on') or ())
        named.update(spec.binding.step_id for spec in step_input_specs(step) if spec.binding.step_id is not None)
    if isinstance(final_response, dict):
        named.add(final_response.get('step_id'))
    if named & producers:
        raise PlanValidationError(
            'A workflow_handoff step only prepares the hand-off card; the work runs after the user '
            'approves it. Remove every dependency on it, every input bound to its output, and any '
            'final_response that selects it.',
            code=WORKFLOW_HANDOFF_INVALID_CODE, rule='workflow_handoff_consumed',
        )


def _reject_mixed_workflow_handoff(raw_steps):
    """A hand-off plan hands the whole job to one workflow, so it neither proposes nor starts another.

    Read from the planner's steps before any step is checked, so this is the first rule a mixed
    plan is told about.
    """
    capabilities = {
        raw['capability_id'] for raw in raw_steps
        if isinstance(raw, dict) and isinstance(raw.get('capability_id'), str)
    }
    if CAPABILITY_WORKFLOW_HANDOFF in capabilities and capabilities & {
        CAPABILITY_WORKFLOW_PROPOSE, CAPABILITY_WORKFLOW_RUN,
    }:
        raise PlanValidationError(
            'A plan with a workflow_handoff step hands the whole request to that workflow. Remove '
            'every workflow_propose and workflow_run step, or remove the workflow_handoff step.',
            code=WORKFLOW_HANDOFF_INVALID_CODE, rule='workflow_handoff_exclusive',
        )


def _offers_handoff(available_capability_ids):
    """Whether a request offered hand-off to its planner. Reads a concrete collection only."""
    if not isinstance(available_capability_ids, (list, tuple, set, frozenset)):
        return False
    return CAPABILITY_WORKFLOW_HANDOFF in available_capability_ids


_REFERENCE_IMAGE_FIELDS = ('reference_document_ids', 'reference_message_ids')


def _validate_reference_id_list(values, label):
    if not isinstance(values, list) or not values:
        raise PlanValidationError(f'{label} must be a nonempty list.')
    if any(not isinstance(value, str) or not value or value != value.strip() for value in values):
        raise PlanValidationError('Reference image IDs must be exact, nonempty identifiers.')
    if len(set(values)) != len(values):
        raise PlanValidationError('Reference image selections must not contain duplicates.')


def _validate_generate_image_references(arguments, seeds, settings):
    document_ids = arguments.get('reference_document_ids') or []
    message_ids = arguments.get('reference_message_ids') or []
    if not document_ids and not message_ids:
        return
    _validate_reference_id_list(document_ids, 'Reference document IDs') if document_ids else None
    _validate_reference_id_list(message_ids, 'Reference message IDs') if message_ids else None
    seed_data = seeds if isinstance(seeds, dict) else {}
    offered_documents = {
        item.get('document_id') for item in seed_data.get('image_reference_documents') or []
        if isinstance(item, dict)
    }
    offered_messages = {
        item.get('message_id') for item in seed_data.get('image_reference_messages') or []
        if isinstance(item, dict)
    }
    if set(document_ids) - offered_documents or set(message_ids) - offered_messages:
        raise PlanValidationError('A required reference image is unavailable.')
    if set(document_ids) & set(message_ids):
        raise PlanValidationError('Reference image selections must not contain duplicates.')
    try:
        from functions_image_edit_capability import resolve_image_edit_capability
        from functions_image_references import effective_max_reference_images

        limit = effective_max_reference_images(resolve_image_edit_capability(settings or {}))
    except Exception as exc:
        raise PlanValidationError('Reference images are unavailable for this image model.') from exc
    if limit <= 0:
        raise PlanValidationError('Reference images are unavailable for this image model.')
    if len(document_ids) + len(message_ids) > limit:
        raise PlanValidationError('The complete reference image selection exceeds the image model limit.')


def validate_dependency_plan(
    plan, *, settings=None, authorized_document_ids=None, available_capability_ids=None,
    agent_names=None, action_refs=None, existing_results=None, composition_profiles=None,
    export_catalog=None, deliverable_availability=None, image_selected=False, seeds=None,
    workflow_planning=None, actions=None, workflow_step_preparers,
):
    """Compile a plan without dropping required work, arguments, outputs, or dependencies.

    ``deliverable_availability`` is the server truth a new plan is checked against; see
    ``functions_orchestration_deliverables.compile_deliverables``. ``workflow_planning`` is the
    request's server-only workflow planning context; with it, a proposal's blueprint is also
    checked against the handles, limits and agents offered with the request, and a workflow_run
    step must name a durable workflow the request offered. A plan over the step budget fails
    with ``plan_budget_exceeded`` instead of its usual code only when ``available_capability_ids``
    offered ``workflow_handoff``, so the planner can hand the work off. A step over its own
    document limit fails with ``document_limit_exceeded`` and its measure either way: more steps
    of the same plan can share the documents (from 1.0.208). ``workflow_step_preparers`` is the
    ``WorkflowStepPreparers`` that checks workflow run, results, proposal and handoff steps.
    """
    require_workflow_step_preparers(workflow_step_preparers)
    settings = settings or {}
    canonical_bytes(composition_profiles or {})
    max_steps = effective_plan_step_limit(settings)
    raw_steps = plan.get('steps')
    if type(raw_steps) is not list or not raw_steps or len(raw_steps) > max_steps:
        if type(raw_steps) is list and raw_steps and _offers_handoff(available_capability_ids):
            raise PlanValidationError(
                'The complete plan exceeds the available step budget. Reduce the plan, or hand the '
                'work off with one workflow_handoff step.',
                code=PLAN_BUDGET_EXCEEDED_CODE, rule='plan_step_budget',
                # The raw list length and effective limit, which a count of dictionary steps cannot show.
                diagnostics={'plan_step_count': len(raw_steps), 'plan_step_limit': max_steps},
                # The measure, so a plan that came back smaller and still over is a new
                # finding (from 0.261.553). Without it the second refusal read the same as
                # the first, and planning stopped at two of six attempts on a plan that had
                # gone from 72 steps to 60.
                feedback={'steps_in_the_plan': len(raw_steps), 'steps_a_plan_may_have': max_steps},
            )
        raise PlanValidationError(
            'The complete plan exceeds the available step budget.', code='result_step_limit',
            diagnostics={
                'plan_step_count': len(raw_steps) if type(raw_steps) is list else 0,
                'plan_step_limit': max_steps,
            },
        )
    if available_capability_ids is None:
        available_capability_ids = resolve_available_capability_ids(
            settings, allowed_ids=settings.get('chat_orchestration_enabled_capabilities'),
            contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION,
            export_catalog=export_catalog,
        )
    available = set(available_capability_ids)
    if CAPABILITY_WORKFLOW_HANDOFF in available:
        _reject_mixed_workflow_handoff(raw_steps)
    accepted = []
    counts = {}
    # Workflows earlier run steps of this plan start; each may be started once.
    workflow_run_seen = set()
    # Reads earlier workflow_results steps of this plan make, and the workflows this plan starts:
    # a run is queued, so the same plan reading that workflow's results would read a stale run.
    workflow_results_seen = set()
    workflow_run_handles = {
        raw['arguments']['workflow'] for raw in raw_steps
        if isinstance(raw, dict) and raw.get('capability_id') == CAPABILITY_WORKFLOW_RUN
        and isinstance(raw.get('arguments'), dict) and isinstance(raw['arguments'].get('workflow'), str)
    }
    fields = STEP_FIELDS
    try:
        for step_index, raw in enumerate(raw_steps):
            if type(raw) is not dict or set(raw) - fields:
                raise PlanValidationError(
                    'The plan contains an invalid step field.',
                    code='plan_structure_invalid', rule='step_shape_invalid',
                    diagnostics={'step_index': step_index, **_misplaced_step_fields(raw, fields)},
                    feedback={
                        'step_index': step_index, 'allowed_step_fields': sorted(fields),
                        'unknown_step_fields': sorted(str(name) for name in set(raw) - fields)
                        if type(raw) is dict else [],
                        # A step that is not an object has no fields to name. Told only its kind
                        # and length, a planner wrote the same string step again and planning
                        # ended at its second attempt (from 1.0.2; FAA-02, 1.0.93). See 1.0.99.
                        **({} if type(raw) is dict else {
                            'step_is_not_an_object': True,
                            'step_value_kind': _JSON_KIND.get(type(raw), type(raw).__name__),
                            **step_value_feedback(raw),
                        }),
                    },
                )
            try:
                output_name(raw.get('step_id'))
            except ResultContractError as exc:
                raise PlanValidationError(
                    'Each step requires a valid unique identifier.',
                    code='plan_structure_invalid', rule='step_id_invalid',
                    diagnostics={'step_index': step_index},
                ) from exc
            capability = get_capability(raw.get('capability_id'), contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION)
            if capability is None or capability['id'] not in available or capability.get('runtime_unavailable_reason'):
                # What the step named and what this request offers, which the planner was
                # shown. From 1.0.158 this refusal goes back to the planner, so it is told which
                # step and which name.
                raise PlanValidationError(
                    'A required capability is unknown or disabled.', code='capability_unavailable',
                    feedback={
                        'step': raw.get('step_id'), 'capability_the_step_names': raw.get('capability_id'),
                        'capabilities_this_request_offers': sorted(available),
                    },
                )
            capability_id = capability['id']
            if 'role' in raw and raw['role'] != capability['role']:
                raise _step_contract_error('Capability purpose is server-owned.', raw,
                                           code='plan_structure_invalid', rule='step_role_invalid')
            if any(type(raw.get(key, default)) is not bool for key, default in (('enabled', True), ('optional', False))):
                raise _step_contract_error('Step enablement and optionality must be booleans.', raw,
                                           code='plan_structure_invalid', rule='step_flags_invalid')
            if type(raw.get('depends_on', [])) is not list:
                raise _step_contract_error('Dependencies must be a list of step IDs.', raw,
                                           code='plan_structure_invalid', rule='dependencies_list_required')
            if 'model_task' in raw and (type(raw['model_task']) is not str or not raw['model_task'].strip()):
                raise _step_contract_error('A model task must be a named task category.', raw,
                                           code='plan_structure_invalid', rule='model_task_invalid')
            if 'model_binding' in raw and type(raw['model_binding']) is not dict:
                raise _step_contract_error(
                    'A model binding is server-owned structured data.', raw,
                    code='plan_structure_invalid', rule='model_binding_object_required',
                )
            if capability_id == CAPABILITY_WORKFLOW_RUN:
                # Loaded only when a plan starts a workflow. It runs before the generic limit and
                # contract checks, so each problem with the step is reported with its own rule.
                prepare_workflow_run_arguments = workflow_step_preparers.load_workflow_run_preparer()
                prepare_workflow_run_arguments(
                    raw, raw.get('arguments', {}), workflow_planning=workflow_planning, seen=workflow_run_seen,
                )
            if capability_id == CAPABILITY_WORKFLOW_RESULTS:
                # Loaded only when a plan reads a workflow's results; checked before the generic
                # limit and contract checks, like a run step, so each problem has its own rule.
                prepare_workflow_results_arguments = workflow_step_preparers.load_workflow_results_preparer()
                prepare_workflow_results_arguments(
                    raw, raw.get('arguments', {}), workflow_planning=workflow_planning,
                    seen=workflow_results_seen, run_handles=workflow_run_handles,
                )
            counts[capability_id] = counts.get(capability_id, 0) + 1
            if capability['max_per_plan'] is not None and counts[capability_id] > capability['max_per_plan']:
                # The capability, its count and its limit (from 1.0.208). Until then the refusal
                # named none of them, and its correction spoke of the plan's step budget.
                raise PlanValidationError(
                    'The plan exceeds a capability work limit.', code='result_step_limit',
                    rule='capability_step_limit',
                    feedback={
                        'capability': capability_id,
                        'steps_of_this_capability_in_the_plan': counts[capability_id],
                        'steps_of_this_capability_a_plan_may_have': capability['max_per_plan'],
                    },
                )
            arguments = raw.get('arguments', {})
            if type(arguments) is not dict:
                raise _step_contract_error('Step arguments must be an object.', raw,
                                           code='plan_arguments_invalid', rule='arguments_object_required')
            canonical_bytes(arguments)
            analysis_options = None
            if capability_id == 'document_analyze' and 'analysis_options' in arguments:
                try:
                    analysis_options = normalize_analysis_options(arguments['analysis_options'])
                except ValueError as exc:
                    raise PlanValidationError(
                        'The declared Analyze semantics or field requirements are unsupported.',
                        code='analysis_options_invalid',
                        rule=exc.rule if isinstance(exc, AnalysisOptionsError) else 'analysis_options_invalid',
                    ) from exc
                option_schema = capability['inputs']['properties']['analysis_options']
                if not Draft202012Validator(option_schema).is_valid(arguments['analysis_options']):
                    raise PlanValidationError(
                        'The declared Analyze options do not match their contract.',
                        code='analysis_options_invalid', rule='analysis_options_schema_invalid',
                    )
            argument_problems = []
            for argument_error in Draft202012Validator(capability['inputs']).iter_errors(arguments):
                field = next(iter(argument_error.absolute_path), None)
                if field is None and argument_error.validator == 'required':
                    field = next((
                        name for name in capability['inputs'].get('required', ()) if name not in arguments
                    ), None)
                argument_problems.append({
                    'argument_field': field if field in capability['inputs']['properties'] else 'unknown',
                    'schema_keyword': argument_error.validator.lower(),
                    **schema_error_location(argument_error, limit=PLAN_ARGUMENT_REPORTED_NAMES),
                })
                if len(argument_problems) == 8:
                    break
            if argument_problems:
                if capability_id in (
                    CAPABILITY_WORKFLOW_PROPOSE, CAPABILITY_WORKFLOW_RUN,
                    CAPABILITY_WORKFLOW_RESULTS, CAPABILITY_WORKFLOW_HANDOFF,
                ):
                    # These owners have their own correction/drop policy; preserve its boundary.
                    raise PlanValidationError('Step arguments do not match the capability contract.')
                first = argument_problems[0]
                field = first['argument_field']
                keyword = first['schema_keyword']
                raise _step_contract_error(
                    'Step arguments do not match the capability contract.', raw,
                    code='plan_arguments_invalid',
                    rule='unknown_argument' if keyword == 'additionalproperties' else 'argument_schema_invalid',
                    schema_keyword=keyword, argument_field=field, argument_problems=argument_problems,
                    feedback=plan_argument_feedback(raw_steps),
                    **{
                        name: first[name]
                        for name in ('argument_keyword', 'argument_path', 'argument_branch', 'expected_type')
                        if first.get(name)
                    },
                )
            arguments = deepcopy(arguments)
            if analysis_options is not None:
                arguments['analysis_options'] = analysis_options
            if capability_id == CAPABILITY_COMPOSE and COMPOSE_WORKFLOWS_ARGUMENT in arguments:
                check_compose_workflows(raw, arguments, workflow_planning)
            if capability_id in ('web_search', 'deep_research') and 'result_types' in arguments:
                try:
                    if get_web_search_provider(settings) == 'web_iq':
                        resolve_web_iq_types(settings, arguments['result_types'])
                    elif arguments['result_types'] != ['web']:
                        raise WebIQError('result_type_disabled')
                    if not settings.get('enable_web_search'):
                        raise WebIQError('result_type_disabled')
                except WebIQError as exc:
                    raise PlanValidationError('A requested web discovery type is disabled.') from exc
            if capability_id == CAPABILITY_TABULAR_ANALYZE:
                # Native query/transform validators run only for explicitly admitted native work.
                from functions_orchestration_native_results_contracts import (
                    NativeOrchestrationBridgeError, validate_native_orchestration_arguments,
                )
                from functions_tabular_relational import native_error_diagnostics

                try:
                    arguments = validate_native_orchestration_arguments(arguments)
                except NativeOrchestrationBridgeError as exc:
                    raise _step_contract_error(
                        'The native computation arguments are unsupported. Correct the declared '
                        'operation and its query, transformation or relationship rules; do not '
                        'replace the calculation with source previews.',
                        raw, code='plan_arguments_invalid', rule=exc.rule, **native_error_diagnostics(exc),
                    ) from exc
            if capability_id == CAPABILITY_WORKFLOW_PROPOSE:
                # Loaded only when a plan proposes a workflow; the draft service is not needed otherwise.
                prepare_workflow_proposal_arguments = workflow_step_preparers.load_workflow_proposal_preparer()
                arguments = prepare_workflow_proposal_arguments(
                    raw, arguments, settings=settings, workflow_planning=workflow_planning,
                )
            if capability_id == CAPABILITY_WORKFLOW_HANDOFF:
                # Loaded only when a plan hands work off; the draft service is not needed otherwise.
                prepare_workflow_handoff_arguments = workflow_step_preparers.load_workflow_handoff_preparer()
                arguments = prepare_workflow_handoff_arguments(
                    raw, arguments, settings=settings, workflow_planning=workflow_planning, plan=plan,
                )
            if capability_id == 'conversation_read':
                from functions_conversation_references import (
                    ConversationReferenceError, normalize_conversation_references,
                )

                try:
                    references = normalize_conversation_references(arguments.get('conversation_references'))
                except ConversationReferenceError as exc:
                    raise PlanValidationError(exc.public_message) from exc
                if not references:
                    raise PlanValidationError('Select at least one conversation reference.')
                if plan.get('conversation_id') and any(
                    reference['id'] == plan['conversation_id'] for reference in references
                ):
                    raise PlanValidationError('Choose a different conversation as a source.')
                arguments['conversation_references'] = references
            if capability_id == 'conversation_send':
                from functions_conversation_references import ConversationReferenceError
                from functions_conversation_send_contract import normalize_conversation_send

                try:
                    arguments = normalize_conversation_send(arguments)
                except ConversationReferenceError as exc:
                    raise PlanValidationError(exc.public_message) from exc
                if plan.get('conversation_id') and arguments['destination_conversation_id'] == plan['conversation_id']:
                    raise PlanValidationError('Choose a different destination conversation.')
                if any(
                    reference['id'] == arguments['destination_conversation_id']
                    for reference in arguments.get('conversation_references') or []
                ):
                    raise PlanValidationError('A destination conversation cannot reference itself as a source.')
            if any(isinstance(value, str) and not value.strip() for value in arguments.values()):
                raise _step_contract_error(
                    'String arguments must not be empty or whitespace.', raw,
                    code='plan_arguments_invalid', rule='argument_string_empty',
                )
            for name, rule in capability['inputs']['properties'].items():
                if name not in arguments and 'default' in rule:
                    arguments[name] = deepcopy(rule['default'])
            # The agent or action a step names is the planner's own choice from the request's
            # catalog. The name it wrote and the names it was offered go back only to it.
            if 'agent_name' in arguments and arguments['agent_name'] not in (agent_names or ()):
                raise PlanValidationError(
                    'The selected agent is unavailable.',
                    code='capability_unavailable', rule='agent_unavailable',
                    feedback={
                        'step': raw.get('step_id'), 'agent_the_step_names': arguments['agent_name'],
                        'agents_this_request_offers': [
                            name for name in agent_names or () if isinstance(name, str)
                        ][:PLAN_FEEDBACK_MAX_STEPS],
                    },
                )
            if 'action_ref' in arguments and arguments['action_ref'] not in (action_refs or ()):
                raise PlanValidationError(
                    'The selected action is unavailable.',
                    code='capability_unavailable', rule='action_unavailable',
                    feedback={
                        'step': raw.get('step_id'), 'action_ref_the_step_names': arguments['action_ref'],
                        'action_refs_this_request_offers': [
                            ref for ref in action_refs or () if isinstance(ref, str)
                        ][:PLAN_FEEDBACK_MAX_STEPS],
                    },
                )
            if capability_id == CAPABILITY_ACTION_INVOKE and (
                'document_ids' in arguments or 'document_read_mode' in arguments
            ):
                action = next((
                    item for item in actions or ()
                    if isinstance(item, dict) and item.get('action_ref') == arguments['action_ref']
                ), None)
                # Whether the named action reads workspace documents is the catalog's own
                # fact (document_binding_supported), so the planner is told it with the
                # arguments it has to change (from 1.0.158; run 21, USFS-03: a map action given
                # a document read purpose and no documents).
                binds_documents = action is not None and is_document_search_action(action)
                binding_facts = {
                    'step': raw.get('step_id'),
                    'action_reads_workspace_documents': binds_documents,
                    'document_arguments_the_step_has': sorted(
                        name for name in ('document_ids', 'document_read_mode') if name in arguments
                    ),
                }
                if 'document_ids' in arguments and not binds_documents:
                    raise _step_contract_error(
                        'The selected action cannot bind workspace documents.', raw,
                        code='source_binding_invalid', rule='action_document_reader_required',
                        feedback={
                            **binding_facts,
                            'correction': (
                                'This action does not read workspace documents. Remove document_ids and '
                                'document_read_mode from the step, and read the documents with a '
                                'capability or action that does.'
                            ),
                        },
                    )
                if 'document_ids' not in arguments:
                    raise _step_contract_error(
                        'A document read purpose requires an exact document source binding.', raw,
                        code='source_binding_invalid', rule='source_binding_required',
                        feedback={
                            **binding_facts,
                            'correction': (
                                'document_read_mode applies only with document_ids. Add the exact '
                                'document IDs the step reads.'
                                if binds_documents else
                                'This action does not read workspace documents, so document_read_mode '
                                'does not apply to it. Remove document_read_mode from the step.'
                            ),
                        },
                    )
            limit = get_capability_document_limit(capability, settings=settings)
            for name in ('document_ids', 'right_document_ids'):
                if name in arguments:
                    if any(not value or value != value.strip() for value in arguments[name]):
                        raise _step_contract_error(
                            'Document IDs must be exact, nonempty identifiers.', raw,
                            code='plan_arguments_invalid', rule='document_id_invalid', argument_field=name,
                        )
                    if len(set(arguments[name])) != len(arguments[name]):
                        raise _step_contract_error(
                            'Document selections must not contain duplicates.', raw,
                            code='plan_arguments_invalid', rule='document_selection_duplicate', argument_field=name,
                        )
                    if limit and len(arguments[name]) > limit:
                        # A limit on one step, which more steps of the plan can share (from
                        # 1.0.208 it never names hand-off as the way out of it, whether or not the
                        # request offers hand-off). The measure, so a smaller step that is still
                        # over is a new finding (from 1.0.158).
                        raise _step_contract_error(
                            'The complete source selection exceeds the document limit of one step.', raw,
                            code='source_binding_invalid', rule='document_limit_exceeded', argument_field=name,
                            feedback={
                                'step': raw.get('step_id'), 'argument': name,
                                'documents_the_step_names': len(arguments[name]),
                                'documents_the_step_may_name': limit,
                                **({'steps_of_this_capability_a_plan_may_have': capability['max_per_plan']}
                                   if capability['max_per_plan'] is not None else {}),
                            },
                        )
                    if authorized_document_ids is not None and set(arguments[name]) - set(authorized_document_ids):
                        # The IDs go back only to the planner that wrote them, so it can name
                        # a document this request may read. Nothing says whether such a
                        # document exists or who may read it.
                        raise _step_contract_error(
                            'A step names a document that is not one of the documents available '
                            'to this request.', raw,
                            code='source_unavailable', rule='document_authorization_required',
                            feedback={
                                'argument': name,
                                'document_ids_not_available': sorted(
                                    set(arguments[name]) - set(authorized_document_ids)
                                )[:PLAN_FEEDBACK_MAX_STEPS],
                            },
                        )
            if 'reference_document_ids' in arguments:
                _validate_reference_id_list(arguments['reference_document_ids'], 'Reference document IDs')
                if authorized_document_ids is not None and set(arguments['reference_document_ids']) - set(authorized_document_ids):
                    raise PlanValidationError('A required reference image is unavailable.')
            if 'reference_message_ids' in arguments:
                _validate_reference_id_list(arguments['reference_message_ids'], 'Reference message IDs')
            if capability_id == CAPABILITY_GENERATE_IMAGE:
                _validate_generate_image_references(arguments, seeds, settings)
            if capability_id == 'document_inspect':
                reference = arguments['reference']
                if reference['kind'] == 'document' and authorized_document_ids is not None:
                    if reference['document_id'] not in authorized_document_ids:
                        raise PlanValidationError('The reference document is unavailable.')
                if reference['kind'] == 'artifact':
                    candidates = (seeds or {}).get('document_transform_references') or []
                    if not any(item.get('handle') == reference for item in candidates if isinstance(item, dict)):
                        raise PlanValidationError('The reference artifact is not available in this conversation.')
            if (
                'left_document_id' in arguments
                and arguments['left_document_id'] != arguments['left_document_id'].strip()
            ):
                raise PlanValidationError('Document IDs must be exact, nonempty identifiers.')
            if (
                'left_document_id' in arguments and authorized_document_ids is not None
                and arguments['left_document_id'] not in authorized_document_ids
            ):
                raise PlanValidationError('A required comparison source is unavailable.')
            if arguments.get('left_document_id') in arguments.get('right_document_ids', []):
                raise PlanValidationError('A comparison source and its targets must be distinct.')
            step = {
                'step_id': raw['step_id'], 'capability_id': capability_id,
                'title': _text(raw.get('title'), PLAN_MAX_TITLE_LENGTH) or capability['label'],
                'rationale': _text(raw.get('rationale'), PLAN_MAX_RATIONALE_LENGTH),
                'arguments': arguments, 'depends_on': list(raw.get('depends_on', [])),
                'inputs': deepcopy(raw.get('inputs', {})),
                'outputs': _dependency_outputs(raw, capability, composition_profiles, arguments),
                'optional': raw.get('optional', False), 'enabled': raw.get('enabled', True),
                'estimated_cost': capability['cost_class'], 'role': capability['role'],
                'status': STEP_STATUS_PENDING,
                **({'model_task': raw['model_task'].strip()} if 'model_task' in raw else {}),
                **({'model_binding': deepcopy(raw['model_binding'])} if 'model_binding' in raw else {}),
                **({'delivers': deepcopy(raw['delivers'])} if 'delivers' in raw else {}), **_person_fields(raw, capability_id),
            }
            step_input_specs(step)
            if capability_id == 'document_analyze' and not arguments.get('document_ids') and 'sources' not in step['inputs']:
                raise PlanValidationError(
                    'Analyze requires arguments.document_ids with the selected IDs, or an inputs.sources '
                    'source-set binding. Mentioning a filename in analysis_prompt is not a source binding.',
                    code='source_binding_required', rule='document_sources_required',
                )
            if capability_id == 'document_analyze' and arguments.get('document_ids') and 'sources' in step['inputs']:
                raise _step_contract_error(
                    'Use either explicit document IDs or a named source-set input.', raw,
                    code='plan_inputs_invalid', rule='source_binding_conflict',
                )
            if capability_id == CAPABILITY_TABULAR_MERGE:
                if not arguments.get('document_ids') and 'sources' not in step['inputs']:
                    raise PlanValidationError(
                        'Merge requires arguments.document_ids naming at least two CSV or Excel files in '
                        'merge order, or an inputs.sources source-set binding.',
                        code='source_binding_required', rule='merge_sources_required',
                    )
                if arguments.get('document_ids') and 'sources' in step['inputs']:
                    raise PlanValidationError('Use either explicit document IDs or a named source-set input.')
                try:
                    tabular_merge_options_from_arguments(arguments, mapping_bound='mapping' in step['inputs'])
                except TabularMergeError as exc:
                    raise PlanValidationError(
                        f'Step "{step["step_id"]}" has merge settings that cannot be used together: '
                        f'{exc.message}',
                        code='merge_options_invalid', rule='merge_options_invalid',
                    ) from exc
            if capability_id == CAPABILITY_DOCUMENT_MERGE:
                if not arguments.get('document_ids') and 'sources' not in step['inputs']:
                    raise PlanValidationError(
                        'Merge documents requires arguments.document_ids naming at least two files in merge '
                        'order, or an inputs.sources source-set binding.',
                        code='source_binding_required', rule='merge_sources_required',
                    )
                if arguments.get('document_ids') and 'sources' in step['inputs']:
                    raise PlanValidationError('Use either explicit document IDs or a named source-set input.')
                # The document merge engine and its option rules are standard-library only.
                from functions_document_merge import DocumentMergeError
                from functions_document_merge_assembly import document_merge_options_from_arguments

                try:
                    document_merge_options_from_arguments(arguments)
                except DocumentMergeError as exc:
                    raise PlanValidationError(
                        f'Step "{step["step_id"]}" has merge settings that cannot be used together: '
                        f'{exc.message}',
                        code='merge_options_invalid', rule='merge_options_invalid',
                    ) from exc
            if capability_id == CAPABILITY_TABULAR_INSPECT:
                if not arguments.get('document_ids') and 'sources' not in step['inputs']:
                    raise PlanValidationError(
                        'Inspect requires arguments.document_ids naming the CSV or Excel files, or an '
                        'inputs.sources source-set binding.',
                        code='source_binding_required', rule='inspect_sources_required',
                    )
                if arguments.get('document_ids') and 'sources' in step['inputs']:
                    raise PlanValidationError('Use either explicit document IDs or a named source-set input.')
                try:
                    tabular_inspect_options_from_arguments(arguments)
                except TabularMergeError as exc:
                    raise PlanValidationError(
                        f'Step "{step["step_id"]}" has inspection settings that cannot be used together: '
                        f'{exc.message}',
                        code='merge_options_invalid', rule='inspect_options_invalid',
                    ) from exc
            accepted.append(step)
        if not any(step['enabled'] for step in accepted):
            raise PlanValidationError('The plan contains no enabled work.')
        _require_merge_mapping_producers(accepted)
        _require_assembled_render_sources(accepted, existing_results)
        _require_document_transform_sources(accepted, existing_results)
        _apply_image_input_policy(accepted, existing_results)
        _reject_workflow_proposal_consumers(accepted, plan.get('final_response'))
        # Whether a run step waits is the server's decision: computed from the server-side planning
        # context when there is one, and otherwise kept from the stored plan only while it still fits.
        if workflow_planning is not None:
            waits = _new_plan_run_waits(accepted, plan.get('final_response'), workflow_planning)
        else:
            waits = stored_workflow_run_waits(plan.get('workflow_run_waits'), accepted, plan.get('final_response'))
        _reject_workflow_run_consumers(accepted, plan.get('final_response'), waits=waits)
        for capability_id, code in (
            (CAPABILITY_WORKFLOW_RESULTS, WORKFLOW_RESULTS_INVALID_CODE),
            (CAPABILITY_CASE_CONVERSATION_SEARCH, 'plan_invalid'),
            (CAPABILITY_OWN_CONVERSATION_SEARCH, 'plan_invalid'),
        ):
            _reject_answer_only_consumers(accepted, plan.get('final_response'), capability_id, code)
        _reject_workflow_handoff_consumers(accepted, plan.get('final_response'))
        bindings = [step_result_bindings(step) for step in accepted]
        dependencies = validate_input_bindings(bindings, existing_results=existing_results, max_steps=max_steps)
        _validate_render_requests(accepted, existing_results, export_catalog=export_catalog)
        _validate_records_enumerations(accepted, existing_results)
        final_binding = None
        if plan.get('final_response') is not None:
            final_binding = InputBinding.from_dict(plan['final_response'])
            validate_input_bindings(
                [*bindings, StepBindings(
                    '__final_response__', True, inputs=(
                        InputSpec('answer', final_binding, ('text-v1', 'markdown-v1'), allow_partial=True),
                    ),
                )],
                existing_results=existing_results, max_steps=max_steps + 1,
            )
        for step in accepted:
            step['depends_on'] = list(dependencies[step['step_id']])
        # A producer that only feeds optional inputs is not required work: its failure is
        # disclosed by the consumer instead of failing the whole plan. The final response and
        # any required binding keep it required.
        final_producer = final_binding.step_id if final_binding is not None else None
        consumers = {}
        required_optional_calculations = set()
        for step in accepted:
            for spec in step_input_specs(step):
                if spec.binding.step_id is not None:
                    consumers.setdefault(spec.binding.step_id, []).append(spec.optional)
                    if (
                        spec.optional
                        and (step.get('arguments') or {}).get('tabular_requirement', {}).get('mode')
                        == 'calculation_answer'
                        and spec.binding.output_name in {'records', 'lineage', 'coverage'}
                    ):
                        required_optional_calculations.add(spec.binding.step_id)
        for step in accepted:
            uses = consumers.get(step['step_id'])
            if (
                uses and all(uses) and step['step_id'] != final_producer
                and step['step_id'] not in required_optional_calculations
            ):
                step['optional'] = True
        deliverables = compile_deliverables(
            plan.get('deliverables'), accepted, final_response=plan.get('final_response'),
            availability=deliverable_availability, image_selected=image_selected,
        )
    except ResultContractError as exc:
        raise PlanValidationError(
            'The plan has an invalid or unavailable result binding.',
            code=exc.code, rule=exc.rule or exc.code, diagnostics=exc.diagnostics,
            feedback=getattr(exc, 'feedback', None),
        ) from exc
    except DeliverableError as exc:
        raise PlanValidationError(exc.message, code=exc.code, rule=exc.rule) from exc
    compiled = deepcopy(plan)
    if final_binding is None:
        compiled.pop('final_response', None)
    compiled.pop('workflow_run_waits', None)
    if waits:
        compiled['workflow_run_waits'] = waits
    compiled.update({
        'planner_contract_version': DEPENDENCY_PLAN_CONTRACT_VERSION,
        'deliverables': deliverables,
        'steps': _workflow_proposals_first(answer_after_independent_files(order_dependency_steps(accepted), final_binding)),
        'validation': {'ok': True, 'errors': [], 'repairs': []},
    })
    return compiled


def validate_plan(
    plan,
    settings=None,
    authorized_document_ids=None,
    available_capability_ids=None,
    agent_names=None,
    action_refs=None,
    *,
    existing_results=None,
    composition_profiles=None,
    export_catalog=None,
    contract_version=None,
    deliverable_availability=None,
    image_selected=False,
    seeds=None,
    workflow_planning=None, actions=None, workflow_step_preparers,
):
    """Make a planner-authored plan safe to run, or refuse it.

    ``authorized_document_ids`` is the set of documents this user may read *right now*. It
    is applied here and applied again before finalization in the executor, because the two
    moments are not the same moment and access can be revoked between them.

    ``agent_names`` and ``action_refs`` are the agents and actions this user can actually
    reach. A planner naming anything else is refused exactly like a planner naming an
    unknown capability, rather than handed to an adapter that would go looking for an
    integration nobody offered.

    Required work, arguments, outputs and dependencies are never dropped to make a plan
    fit: a plan that cannot run as written raises ``PlanValidationError``. A plan without
    the current schema marker was written by the removed legacy contract and raises
    ``LegacyPlanError``.
    """
    version = plan_contract_version(plan)
    if contract_version is not None and (type(contract_version) is not int or contract_version != version):
        raise PlanValidationError('The saved plan contract does not match the admitted contract.')
    return validate_dependency_plan(
        plan, settings=settings, authorized_document_ids=authorized_document_ids,
        available_capability_ids=available_capability_ids, agent_names=agent_names,
        action_refs=action_refs, existing_results=existing_results,
        composition_profiles=composition_profiles,
        export_catalog=export_catalog,
        deliverable_availability=deliverable_availability, image_selected=image_selected,
        seeds=seeds, workflow_planning=workflow_planning, actions=actions,
        workflow_step_preparers=workflow_step_preparers,
    )


def plan_document_ids(plan, *, include_disabled=False):
    """Read named sources before authorization, without treating their presence as access."""
    document_ids = []
    for step in (plan or {}).get('steps') or ():
        if not isinstance(step, dict) or (
            not include_disabled and not step.get('enabled', True)
        ):
            continue
        arguments = step.get('arguments')
        if not isinstance(arguments, dict):
            continue
        for field in ('document_ids', 'right_document_ids', 'left_document_id', 'reference_document_ids'):
            document_ids.extend(_string_list(arguments.get(field)))
        if step.get('capability_id') == 'document_inspect':
            reference = arguments.get('reference') or {}
            if isinstance(reference, dict) and reference.get('kind') == 'document':
                document_ids.extend(_string_list(reference.get('document_id')))
    return list(dict.fromkeys(document_ids))


def effective_plan_document_ids(plan, seeds=None, result_documents=None):
    """Include an implicit search filter supplied by the user's selected sources.

    ``result_documents`` maps an offered result's alias to the documents it was made from.
    A step that reads such a result reads those documents (from 0.261.524): before, a plan
    that reused an earlier calculation was told it left its selected sources unread.
    """
    document_ids = plan_document_ids(plan)
    if isinstance(result_documents, dict):
        # The same reading the tabular requirement rules use (from 1.0.171). Coverage counts
        # every document behind an earlier result, a composed one included: the answer was
        # written from it.
        for step in (plan or {}).get('steps') or ():
            if not isinstance(step, dict) or not step.get('enabled', True):
                continue
            for source in step_input_sources(step, {}, result_documents=result_documents):
                document_ids.extend(source['document_ids'])
    if any(
        step.get('enabled', True) and step.get('capability_id') == 'document_search'
        and not (step.get('arguments') or {}).get('document_ids')
        for step in (plan or {}).get('steps') or ()
    ):
        document_ids.extend(_string_list((seeds or {}).get('document_ids')))
    return list(dict.fromkeys(document_ids))


def validate_plan_document_source_kinds(
    plan, document_source_kinds, *, document_source_formats=None,
    selected_document_ids=None, required_capabilities=None, result_producers=None,
    result_documents=None,
):
    """Check known source kinds without treating model-supplied labels as authority."""
    if not isinstance(document_source_kinds, dict):
        raise PlanValidationError('Document type metadata is unavailable.', code='source_metadata_invalid')
    _validate_tabular_composition_requirements(
        plan, document_source_kinds, selected_document_ids=selected_document_ids,
        required_capabilities=required_capabilities, result_producers=result_producers,
        result_documents=result_documents,
    )
    steps_by_id = {
        step['step_id']: step for step in (plan.get('steps') or ())
        if isinstance(step, dict) and step.get('enabled', True)
    }
    for step in plan.get('steps') or []:
        provenance_input = (step.get('arguments') or {}).get('annotation_provenance_input')
        if step.get('enabled', True) and step.get('capability_id') == CAPABILITY_COMPOSE and provenance_input:
            named_input = (step.get('inputs') or {}).get(provenance_input) or {}
            binding = named_input.get('binding') or {}
            producer = steps_by_id.get(binding.get('step_id'))
            # A comments reader's result kept from an earlier turn was made from the
            # documents that turn read (from 0.261.540).
            read_documents = plan_document_ids({'steps': [producer]}) if producer else _string_list(
                (result_documents or {}).get(binding.get('existing_result'))
            )
            formats = [
                (document_source_formats or {}).get(document_id) for document_id in read_documents
            ]
            if not formats or any(item not in ('docx', 'docm', 'dotx') for item in formats):
                raise _step_contract_error(
                    'Native annotation provenance requires an authorized Word comment inventory.',
                    step, code='source_kind_invalid', rule='word_annotation_provenance_required',
                )
        if (
            step.get('enabled', True) and step.get('capability_id') == 'document_search'
            and (step.get('arguments') or {}).get('native_section') == 'comments'
            and any(
                (document_source_formats or {}).get(document_id) not in (
                    None, 'xlsx', 'xlsm', 'xls', 'docx', 'docm', 'dotx',
                )
                for document_id in plan_document_ids({'steps': [step]})
            )
        ):
            raise _step_contract_error(
                'Native comments require a supported Word or Excel source. Use another offered '
                'reader for this format without dropping the selected document.', step,
                code='source_kind_invalid', rule='native_comments_format_unsupported',
            )
        if step.get('enabled', True) and step.get('capability_id') in (
            CAPABILITY_TABULAR_MERGE, CAPABILITY_TABULAR_INSPECT,
        ):
            if any(
                document_source_kinds.get(document_id) not in (None, 'tabular')
                for document_id in plan_document_ids({'steps': [step]})
            ):
                action = 'merges' if step['capability_id'] == CAPABILITY_TABULAR_MERGE else 'inspects'
                raise PlanValidationError(
                    f'Step "{step["step_id"]}" {action} only CSV or Excel files, and a selected source is '
                    'another kind of document. Use only the tabular sources there, or prepare the others '
                    'with compatible offered capabilities. Keep every selected source.',
                    code='source_kind_invalid', rule='tabular_source_required',
                )
            continue
        if step.get('enabled', True) and step.get('capability_id') == CAPABILITY_DOCUMENT_MERGE:
            workbook = (step.get('arguments') or {}).get('kind') == 'workbook'
            kinds = [
                document_source_kinds.get(document_id) for document_id in plan_document_ids({'steps': [step]})
            ]
            if workbook and any(kind not in (None, 'tabular') for kind in kinds):
                raise PlanValidationError(
                    f'Step "{step["step_id"]}" puts CSV or Excel files on the sheets of one workbook, and a '
                    'selected source is another kind of document. Keep every selected source.',
                    code='source_kind_invalid', rule='tabular_source_required',
                )
            if not workbook and 'tabular' in kinds:
                raise PlanValidationError(
                    f'Step "{step["step_id"]}" merges documents, and a selected source is a CSV or Excel '
                    'file. Use tabular_merge to append spreadsheet rows, or kind workbook to keep each '
                    'one as a sheet. Keep every selected source.',
                    code='source_kind_invalid', rule='document_source_required',
                )
            continue
        if not step.get('enabled', True) or step.get('capability_id') not in (
            'document_analyze', 'document_compare',
        ):
            continue
        if any(
            document_source_kinds.get(document_id) in ('tabular', 'unsupported', 'unresolved')
            for document_id in plan_document_ids({'steps': [step]})
        ):
            raise PlanValidationError(
                f'Step "{step["step_id"]}" uses a source kind that narrative document analysis '
                'cannot process. Use offered tabular_analyze work for tabular sources, then '
                'compose across the prepared results. Keep every selected source.',
                code='source_kind_invalid', rule='narrative_source_required',
            )


PREPARATION_COLUMNS_NOT_FOUND = 'preparation_columns_not_found'


def preparation_columns_not_found(plan, header_of):
    """Each dataset of a preparation step that asks for a column its known header does not hold.

    ``header_of(dataset)`` is the dataset's complete header where the server knows it exactly,
    or None. The columns asked for are the dataset's ``context_columns`` and its key profiles'
    columns, compared as written. From 1.0.189: the same rule is read at planning time from the
    selection's inspection and, in a plan revision, from what a failed preparation observed.
    """
    found = []
    for step in (plan or {}).get('steps') or ():
        arguments = step.get('arguments') if isinstance(step, dict) and isinstance(step.get('arguments'), dict) else {}
        if (
            not isinstance(step, dict) or not step.get('enabled', True)
            or step.get('capability_id') != CAPABILITY_TABULAR_ANALYZE
            or arguments.get('native_operation') != 'prepare'
            or not isinstance(arguments.get('preparation_request'), dict)
        ):
            continue
        for dataset in arguments['preparation_request'].get('datasets') or ():
            if not isinstance(dataset, dict):
                continue
            header = header_of(dataset)
            if not isinstance(header, (list, tuple)):
                continue
            asked = [
                name for name in dataset.get('context_columns') or () if isinstance(name, str)
            ] + [
                name for profile in dataset.get('key_profiles') or () if isinstance(profile, dict)
                for name in profile.get('columns') or () if isinstance(name, str)
            ]
            missing = [name for name in dict.fromkeys(asked) if name not in header]
            if missing:
                found.append({
                    'step_id': step.get('step_id'), 'dataset': dataset.get('alias'),
                    'document_id': dataset.get('document_id'),
                    'columns_not_found': missing, 'columns_that_exist': list(header),
                })
    return found


def preparation_columns_refusal(plan, found, *, rule=PREPARATION_COLUMNS_NOT_FOUND):
    """The refusal of a plan whose preparation asks for columns a known header does not hold."""
    steps = {step.get('step_id'): step for step in (plan or {}).get('steps') or () if isinstance(step, dict)}
    return _step_contract_error(
        'A preparation step asks a table for a column the table does not have. Use the table\'s '
        'columns as they are named in columns_that_exist; keep the source and the calculation.',
        steps.get(found[0]['step_id']) or {}, code='plan_arguments_invalid', rule=rule,
        feedback={'datasets': found[:PLAN_FEEDBACK_MAX_STEPS]},
        dataset_count=len(found), missing_column_count=sum(len(item['columns_not_found']) for item in found),
    )


def _inspected_header(inspections, dataset):
    """A dataset's complete header from its source's inspection, or None when it is not known exactly.

    The table on the dataset's sheet and header row, when there is one, and only when every name
    is written as the calculation reader reads it. A range or named table is left to the run.
    """
    if dataset.get('cell_range') or dataset.get('table_id'):
        return None
    inspection = inspections.get(dataset.get('document_id')) or {}
    if inspection.get('status') != 'inspected':
        return None
    tables = [
        table for table in inspection.get('tables') or []
        if isinstance(table, dict)
        and table.get('header_row') == dataset.get('header_row', 1)
        and (not dataset.get('sheet') or table.get('sheet') == dataset['sheet'])
    ]
    if len(tables) != 1 or not isinstance(tables[0].get('columns'), list):
        return None
    columns = tables[0]['columns']
    if not all(isinstance(name, str) and name and display_header_name(name) == name for name in columns):
        return None
    return columns


def validate_plan_native_source_schemas(plan, selected_sources):
    """Check known complete headers, never infer a schema from samples or another table.

    A column no step can have, judged by the runtime's own propagation rules from a complete
    inspected header, is corrected at planning time. A dataset whose header is not known exactly,
    including one whose names the calculation reader spells differently from the planning
    preview (it collapses repeated spaces and normalizes Unicode), is left to the run, which
    checks the same references against the real table.
    """
    from functions_tabular_relational import (
        TabularRelationalError, check_relational_columns, native_error_diagnostics,
    )

    inspections = {
        source['document_id']: source.get('inspection') or {}
        for source in selected_sources or [] if isinstance(source, dict) and source.get('document_id')
    }
    # A preparation's columns against the inspected header (from 1.0.189). Before, only a
    # calculation's program was checked here, and a preparation that asked for a column the
    # table does not have failed when it ran.
    missing = preparation_columns_not_found(plan, lambda dataset: _inspected_header(inspections, dataset))
    if missing:
        raise preparation_columns_refusal(plan, missing)
    for step in plan.get('steps') or []:
        arguments = step.get('arguments') or {}
        if (
            not step.get('enabled', True) or step.get('capability_id') != CAPABILITY_TABULAR_ANALYZE
            or arguments.get('native_operation') != 'relate'
            # A prepared calculation carries no program at planning time: its native owner
            # authors one at run time and checks it against the real table there.
            or not isinstance(arguments.get('relational_spec'), dict)
        ):
            continue
        headers = {}
        for dataset in arguments['relational_spec']['datasets']:
            if dataset.get('cell_range') or dataset.get('table_id'):
                continue
            inspection = inspections.get(dataset['document_id'], {})
            if inspection.get('status') != 'inspected':
                continue
            tables = [
                table for table in inspection.get('tables') or []
                if isinstance(table, dict)
                and table.get('header_row') == dataset.get('header_row', 1)
                and (not dataset.get('sheet') or table.get('sheet') == dataset['sheet'])
            ]
            if len(tables) != 1 or not isinstance(tables[0].get('columns'), list):
                continue
            columns = tables[0]['columns']
            if dataset.get('columns') and columns != dataset['columns']:
                raise _step_contract_error(
                    f'Dataset "{dataset["alias"]}" declares a different header from the inspected '
                    'source. datasets[].columns asserts the complete ordered native header, including '
                    'unused columns; it is not a projection. Use that exact header or omit the '
                    'assertion, and use a project step to select calculation fields.',
                    step, code='plan_arguments_invalid', rule='relational_schema_mismatch',
                    expected_count=len(columns), actual_count=len(dataset['columns']),
                )
            if all(isinstance(name, str) and name and display_header_name(name) == name for name in columns):
                headers[dataset['alias']] = columns
        try:
            check_relational_columns(arguments['relational_spec'], headers)
        except TabularRelationalError as exc:
            raise _step_contract_error(
                'A join key, aggregate column, expression or output field uses a column that is not '
                'available at that step. Dataset columns are alias.header; a derive, project or '
                'aggregate step adds stepid.field or stepid.name, and project and aggregate drop every '
                'other column. Correct the listed step and role without removing a source or the '
                'calculation.',
                step, code='plan_arguments_invalid', rule=exc.code, **native_error_diagnostics(exc),
            ) from exc


def _step_ancestors(step, steps_by_id):
    """The enabled steps whose results ``step`` reads, directly or through other steps."""
    found = {}
    pending = [step]
    while pending:
        current = pending.pop()
        producers = list(current.get('depends_on') or ())
        for named in (current.get('inputs') or {}).values() if isinstance(current.get('inputs'), dict) else ():
            binding = named.get('binding') if isinstance(named, dict) else None
            if isinstance(binding, dict) and isinstance(binding.get('step_id'), str):
                producers.append(binding['step_id'])
        for step_id in producers:
            producer = steps_by_id.get(step_id)
            if producer is not None and step_id not in found:
                found[step_id] = producer
                pending.append(producer)
    return list(found.values())


def workflow_input_document_ids(plan, workflow_planning=None):
    """The documents the plan's enabled steps give a workflow to read when it runs.

    A ``workflow_propose`` step names them as document handles in its blueprint tasks' ``inputs``;
    a ``workflow_run`` step starts a saved workflow whose stored record lists the documents it
    reads. Both resolve through the server-side handle records only, never through anything the
    plan wrote, so a handle the request did not offer names nothing. Selected-source coverage
    counts these as accounted for, not as read (from 1.0.315; run 26, WF-05, WF-06, WF-10).
    """
    if not isinstance(workflow_planning, dict):
        return []
    handles = workflow_planning.get('handles')
    handles = handles if isinstance(handles, dict) else {}
    documents = handles.get('documents') if isinstance(handles.get('documents'), dict) else {}
    workflows = handles.get('workflows') if isinstance(handles.get('workflows'), dict) else {}
    found = []
    for step in (plan or {}).get('steps') or ():
        if not isinstance(step, dict) or not step.get('enabled', True):
            continue
        arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
        capability = step.get('capability_id')
        if capability == CAPABILITY_WORKFLOW_PROPOSE:
            blueprint = arguments.get('blueprint') if isinstance(arguments.get('blueprint'), dict) else {}
            for task in blueprint.get('tasks') or ():
                for handle in (task.get('inputs') or ()) if isinstance(task, dict) else ():
                    record = documents.get(handle) if isinstance(handle, str) else None
                    if isinstance(record, dict):
                        found.extend(_string_list(record.get('document_id')))
        elif capability == CAPABILITY_WORKFLOW_RUN:
            handle = arguments.get('workflow')
            if workflow_run_catalog_entry(workflow_planning, handle) is None:
                continue
            found.extend(_string_list((workflows.get(handle) or {}).get('document_ids')))
    return list(dict.fromkeys(found))


def named_workflow_unread_sources(plan, seeds=None, workflow_planning=None, result_documents=None):
    """Selected sources a saved workflow the answer names reads, that the answer is not given.

    A compose step that names a saved workflow in ``workflows`` answers from what that workflow
    does. When the workflow reads documents this turn selected, the answer shows them only if the
    step, or a step whose result it reads, reads them too (from 1.0.133). Before, the person chose
    their saved daily briefing and was told what it does, without the briefing read from the
    eight sources it uses (run 20, FAA-10). The workflow's documents come from the server-side
    handle record, never from the plan. Returns ``[{'step', 'workflow', 'document_ids'}]`` in
    plan order, one per compose step and workflow with sources left unread.
    """
    selected = set(_string_list((seeds or {}).get('document_ids')))
    if not selected or not isinstance(workflow_planning, dict):
        return []
    steps = [
        step for step in (plan or {}).get('steps') or ()
        if isinstance(step, dict) and step.get('enabled', True) and isinstance(step.get('step_id'), str)
    ]
    steps_by_id = {step['step_id']: step for step in steps}
    handles = workflow_planning.get('handles')
    records = handles.get('workflows') if isinstance(handles, dict) else None
    records = records if isinstance(records, dict) else {}
    findings = []
    for step in steps:
        if step.get('capability_id') != CAPABILITY_COMPOSE:
            continue
        named = (step.get('arguments') or {}).get(COMPOSE_WORKFLOWS_ARGUMENT) or ()
        if not named:
            continue
        given = set(effective_plan_document_ids(
            {'steps': [*_step_ancestors(step, steps_by_id), step]}, seeds, result_documents,
        ))
        for position, handle in enumerate(named):
            if workflow_run_catalog_entry(workflow_planning, handle) is None:
                continue
            record = records.get(handle) or {}
            unread = [
                document_id for document_id in _string_list(record.get('document_ids'))
                if document_id in selected and document_id not in given
            ]
            if unread:
                findings.append({'step': step['step_id'], 'workflow': position, 'document_ids': unread})
    return findings


def _accepted_choice_plan_facts(plan, seeds, result_documents):
    """What the accepted-choice checks read of a plan: its enabled steps, the documents it reads
    and whether it says its work is for later or unattended."""
    intent = plan.get('intent') if isinstance(plan.get('intent'), dict) else {}
    return {
        'steps': [
            step for step in plan.get('steps') or ()
            if isinstance(step, dict) and step.get('enabled', True) and isinstance(step.get('step_id'), str)
        ],
        'read_document_ids': set(effective_plan_document_ids(plan, seeds, result_documents)),
        'delivery_later': intent.get('delivery') == PLAN_DELIVERY_LATER_OR_UNATTENDED,
        'later_capabilities': PLAN_DELIVERY_UNATTENDED_CAPABILITIES,
    }


def validate_plan_requirements(
    plan, seeds=None, *, allow_changes=False, unused_sources_stand=False, coverage_names=None,
    result_documents=None, result_producers=None, workflow_planning=None, accepted_choices=None,
    acts_on=None, maker_is_available=None, standing_rules=frozenset(), person_fields=None,
):
    """Do not silently lose selected operations or sources during normalization.

    Editor revisions require explicit review and may change earlier selections. Make
    those changes visible rather than blocking a user's later narrowing instruction.

    ``unused_sources_stand`` accepts a plan that leaves selected documents unread, after its
    planner was told which. A selected operation the plan does not use is still refused.
    ``coverage_names`` are file names by document ID. When given, a plan accepted with
    selected documents unread carries ``source_coverage`` and says so for review.

    ``workflow_planning`` is the request's server-side workflow planning context. With it, an
    answer that names a saved workflow must be given the selected sources that workflow reads
    (``named_workflow_sources_unread``), whether or not unused sources otherwise stand: they are
    what the answer is about, not an optional extra read (from 1.0.133).

    ``accepted_choices`` are this turn's accepted typed choices (``accepted_choices_from``). A plan
    that contradicts one is refused (``accepted_choice_contradicted``) with the accepted value, its
    field and the condition that failed (from 1.0.231). Selected sources the person was offered
    and did not choose are not required reading. A plan the person edited is not held to them:
    the edit is their later instruction.

    ``acts_on`` is what the request acts on, as the resolver stated it and this turn offers it, and
    ``maker_is_available(maker)`` whether what made an output can run this turn. A plan is held to
    them (``validate_acts_on``; from 1.0.262). A plan the person edited is not, for the same reason,
    and neither is a revision that states a deliverable it does not deliver: what a failed
    attempt could not make is not asked of the plan that answers without it.

    ``standing_rules`` are the rules of ``STANDING_RULES`` this plan stands without meeting, after its
    planner was told. Every other rule is still checked.

    ``person_fields`` is what ``validate_person_fields`` needs to hold a new plan to the fields only
    a person gives (from 1.0.268). It is given for every plan a planner wrote, an edited one too.
    """
    seeds = seeds or {}
    if not allow_changes and accepted_choices:
        findings = accepted_choice_findings(
            accepted_choices, _accepted_choice_plan_facts(plan, seeds, result_documents), workflow_planning,
        )
        if findings:
            raise PlanValidationError(
                'The plan contradicts an answer the person accepted in this turn.',
                code='selected_requirements_missing', rule=RULE_ACCEPTED_CHOICE_CONTRADICTED,
                feedback=accepted_choice_feedback(findings, PLAN_FEEDBACK_MAX_PROBLEMS),
            )
    if not allow_changes:
        unread = named_workflow_unread_sources(plan, seeds, workflow_planning, result_documents)
        if unread:
            raise PlanValidationError(
                'An answer that names a saved workflow is not given the selected sources that '
                'workflow reads.',
                code='selected_requirements_missing', rule='named_workflow_sources_unread',
                feedback={
                    'answer_steps_missing_workflow_sources': [
                        {
                            'step': finding['step'],
                            'workflows_position': finding['workflow'],
                            'unread_selected_document_ids': finding['document_ids'][:PLAN_FEEDBACK_MAX_PROBLEMS],
                        }
                        for finding in unread[:PLAN_FEEDBACK_MAX_PROBLEMS]
                    ],
                    'correction': (
                        'Each listed compose step names a saved workflow in "workflows" that reads '
                        'these selected documents. Read them now, with the source-reading steps '
                        'the workflow\'s tasks need, and bind their results to that compose step, '
                        'so the answer gives what the workflow produces from today\'s data. Do not '
                        'start, create or change the workflow to do this.'
                    ),
                },
            )
    # Server-owned: stated again below for the plan as it now stands.
    plan.pop('source_coverage', None)
    steps = [step for step in plan.get('steps') or () if step.get('enabled', True)]
    used = {step.get('capability_id') for step in steps}
    missing = set(required_capability_ids(seeds)) - used
    # The person's answer to a which-source question says the sources they did not choose are
    # not used (from 1.0.231).
    selected_documents = set(_string_list(seeds.get('document_ids'))) - set(unchosen_source_ids(accepted_choices))
    used_documents = set(effective_plan_document_ids(plan, seeds, result_documents))
    # A selected source a step gives a workflow to read when it runs is accounted for: the
    # planner is not told it is unread and the person is not told it was left out (from 1.0.315).
    workflow_inputs = workflow_input_document_ids(plan, workflow_planning)
    unaccounted = selected_documents - used_documents - set(workflow_inputs)
    messages = [
        f"The plan does not use the selected {get_capability(value)['label']} operation."
        if get_capability(value) else 'A selected operation is not available.'
        for value in sorted(missing)
    ]
    if unaccounted:
        messages.append('The plan does not use all selected documents.')
    stands = unused_sources_stand is True and not missing
    # Recorded for every plan that is accepted, so a plan that hands its sources to a workflow
    # still says the answer did not read them (the earlier-turn facts count what was read).
    coverage = source_coverage(
        _string_list(seeds.get('document_ids')), used_documents, coverage_names,
        continued=scope_continued(seeds), workflow_input_ids=workflow_inputs,
    ) if coverage_names is not None and (allow_changes or stands or not messages) else None
    if coverage:
        plan['source_coverage'] = coverage
    if stands:
        # Only the review note that names the sources is added.
        messages = [message for message in [source_coverage_review(coverage) if coverage else ''] if message]
    if messages and not allow_changes and not stands:
        raise PlanValidationError(
            ' '.join(messages), code='selected_requirements_missing',
            feedback={
                'unused_selected_document_ids': sorted(unaccounted),
                'unused_selected_capabilities': sorted(missing),
            },
            rule=(
                'selected_documents_and_capabilities_missing' if missing and unaccounted
                else 'selected_capabilities_missing' if missing else 'selected_documents_missing'
            ),
        )
    if messages:
        repairs = plan.setdefault('validation', {}).setdefault('repairs', [])
        for message in messages:
            warning = message if stands else f'{message} Review this change before running.'
            if warning not in repairs:
                repairs.append(warning)
    _validate_tabular_composition_requirements(
        plan, required_capabilities=required_capability_ids(seeds), result_producers=result_producers,
        result_documents=result_documents,
    )
    validate_earlier_output_bindings(plan, result_producers)
    validate_chart_records(plan, result_producers, standing_rules)
    if not allow_changes and not plan.get('not_delivered') and not plan.get('undelivered_files'):
        validate_acts_on(plan, acts_on, result_producers, maker_is_available, standing_rules)
    if person_fields is not None:
        validate_person_fields(plan, standing_rules=standing_rules, **person_fields)
    return plan


EARLIER_OUTPUT_FEEDBACK_MAX = 8


def _earlier_output_lineage(aliases, result_producers):
    """The offered results ``aliases`` are, and every offered result they were made from."""
    found, pending = set(), list(aliases)
    while pending:
        alias = pending.pop()
        if alias in found or alias not in (result_producers or {}):
            continue
        found.add(alias)
        pending.extend(result_producers[alias].get('made_from') or ())
    return found


def _results_reaching(step, steps_by_id):
    """The earlier results a step reads: bound to it, or to any step of the plan it reads."""
    found, seen, pending = set(), set(), [step]
    while pending:
        current = pending.pop()
        if current['step_id'] in seen:
            continue
        seen.add(current['step_id'])
        for declared in (current.get('inputs') or {}).values():
            binding = declared.get('binding') if isinstance(declared, dict) else None
            if not isinstance(binding, dict):
                continue
            if isinstance(binding.get('existing_result'), str):
                found.add(binding['existing_result'])
            producer = steps_by_id.get(binding.get('step_id'))
            if producer is not None:
                pending.append(producer)
    return found


def validate_earlier_output_bindings(plan, result_producers):
    """A step that uses the maker of an offered earlier output reads that output (from 1.0.230).

    An earlier turn's map, chart or operation is offered to this turn as the result of the step
    that made it. A step of this plan with the same maker (the same action, the same agent)
    must have, among its inputs or the inputs of the plan steps it reads, one such result or a
    result one was made from. Run 24, USFS-03 turn 4: the label step ran the map action with no
    input and drew a map with one marker, though the map and the geometry it was drawn from
    were both offered.

    A binding check, never a reading of the step's task: it reads capability ids, the maker's
    typed argument, aliases and bindings. It holds only where the capability reads its inputs
    as context (``LATER_CHANGE_BIND``), and only for offered results that showed something
    (``shown_outputs``; a document read by the same action is not an output), so the planner can
    always satisfy it. A step that makes something unrelated is refused once and then reads the
    earlier output as one more input.
    """
    if not result_producers:
        return
    steps_by_id = {
        step['step_id']: step for step in (plan.get('steps') or ())
        if isinstance(step, dict) and isinstance(step.get('step_id'), str) and step.get('enabled', True)
    }
    for step in steps_by_id.values():
        row = CAPABILITY_SHOWN_OUTPUTS.get(step.get('capability_id'))
        if not row or row['later_change'] != LATER_CHANGE_BIND:
            continue
        maker = step_maker(step)
        if maker is None:
            continue
        values = {name: value for name, value in maker.items() if name != 'capability_id'}
        outputs = sorted(
            alias for alias, facts in result_producers.items()
            if isinstance(facts, dict) and facts.get('capability_id') == maker['capability_id']
            and facts.get('made_by') == values and facts.get('shown_outputs')
        )
        if not outputs:
            continue
        reached = _results_reaching(step, steps_by_id)
        if reached & _earlier_output_lineage(outputs, result_producers):
            continue
        raise _step_contract_error(
            'This step uses the maker of an earlier output it does not read.',
            step, code='plan_inputs_invalid', rule='earlier_output_not_bound',
            feedback={
                'step': step['step_id'],
                'made_by': values,
                'required': (
                    'Bind one of these earlier results, or a result it was made from, as a named '
                    'input of this step or of a step it reads.'
                ),
                'earlier_outputs': [
                    {
                        'alias': alias,
                        'shown_outputs': result_producers[alias].get('shown_outputs') or [],
                        'made_from': [
                            item for item in result_producers[alias].get('made_from') or ()
                            if item in result_producers
                        ][:EARLIER_OUTPUT_FEEDBACK_MAX],
                    }
                    for alias in outputs[:EARLIER_OUTPUT_FEEDBACK_MAX]
                ],
                'the_step_reads': sorted(reached)[:EARLIER_OUTPUT_FEEDBACK_MAX],
            },
            binding_problem='earlier_output_not_bound',
        )


def validate_acts_on(plan, acts_on, result_producers, maker_is_available=None, standing_rules=frozenset()):
    """The plan reads, and where asked changes, what the request acts on (from 1.0.262).

    The resolver stated which earlier outputs the request is about and whether it changes or
    reads each (functions_orchestration_acts_on). Run 25, USFS-03 turn 4: a request to label a
    plan and its map was planned as one sentence of text, with the map offered and unused.
    Read from aliases, bindings and makers, never from the request or a step's task.
    """
    if not acts_on:
        return
    reads = {
        binding['existing_result'] for step in plan.get('steps') or ()
        if isinstance(step, dict) and step.get('enabled', True)
        for binding in _step_bindings(step) if isinstance(binding.get('existing_result'), str)
    }
    findings = acts_on_findings(
        plan, acts_on, reads, lambda aliases: _earlier_output_lineage(aliases, result_producers),
        maker_is_available or (lambda maker: False),
    )
    findings = [found for found in findings if found[0] not in standing_rules]
    if not findings:
        return
    rules = {rule for rule, _facts in findings}
    listed = {
        rule: [facts for found, facts in findings if found == rule][:PLAN_FEEDBACK_MAX_PROBLEMS] for rule in rules
    }
    raise PlanValidationError(
        'The plan does not act on an earlier output the request is about.',
        code='selected_requirements_missing',
        rule=RULE_CHANGED_OUTPUT_NOT_REMADE if RULE_CHANGED_OUTPUT_NOT_REMADE in rules else RULE_ACTS_ON_NOT_READ,
        feedback={
            **({'outputs_to_change_no_step_makes_again': listed[RULE_CHANGED_OUTPUT_NOT_REMADE]}
               if RULE_CHANGED_OUTPUT_NOT_REMADE in rules else {}),
            **({'outputs_no_step_reads': listed[RULE_ACTS_ON_NOT_READ]} if RULE_ACTS_ON_NOT_READ in rules else {}),
            'correction': (
                'The request acts on each earlier output listed here. For one to change, add a step that '
                'makes it again with what made_by names, reading the earlier output. For one no step '
                'reads, bind one of its results, or one of made_from, as a named input of a step.'
            ),
        },
    )


def _step_bindings(step):
    for declared in (step.get('inputs') or {}).values():
        binding = declared.get('binding') if isinstance(declared, dict) else None
        if isinstance(binding, dict):
            yield binding


def _records_behind_answers(step, steps_by_id, output_kinds, result_producers):
    """The records the composed answers ``step`` reads were made from, as ``(step_id, name)`` or alias.

    Followed through answers only: an answer written from another answer is as far from the
    records as that one. Stops at the first records on each path.
    """
    found, seen, answers = {}, set(), [('reads', binding) for binding in _step_bindings(step)]
    while answers:
        origin, binding = answers.pop(0)
        alias, producer = binding.get('existing_result'), steps_by_id.get(binding.get('step_id'))
        key = alias if isinstance(alias, str) else (binding.get('step_id'), binding.get('output_name'))
        if key in seen:
            continue
        seen.add(key)
        if isinstance(alias, str):
            facts = (result_producers or {}).get(alias)
            if not isinstance(facts, dict):
                continue
            if facts.get('kind') == 'records-v1':
                if origin == 'behind':
                    found[key] = {'existing_result': alias, 'item_count': facts.get('item_count')}
            elif facts.get('capability_id') == CAPABILITY_COMPOSE:
                answers.extend(('behind', {'existing_result': item}) for item in facts.get('made_from') or ())
        elif producer is not None:
            if output_kinds.get(key) == 'records-v1':
                if origin == 'behind':
                    found[key] = {'step_id': key[0], 'output_name': key[1]}
            elif producer.get('capability_id') == CAPABILITY_COMPOSE:
                answers.extend(('behind', item) for item in _step_bindings(producer))
    return found


def validate_chart_records(plan, result_producers, standing_rules=frozenset()):
    """A chart drawn from an answer also reads the records that answer was made from (from 1.0.262).

    An answer step that draws a chart writes it from what it reads. Given only an earlier answer,
    it has that answer's sentences and not the rows behind them. Run 25, FDA-05 turn 3: the
    chart step read two answers, the 107 records behind the first were offered and unread, and
    no chart was made. Silent when no records are offered: a chart of three figures in an answer
    that came from no table is asked for nothing it could not be given.
    """
    steps_by_id = {
        step['step_id']: step for step in plan.get('steps') or ()
        if isinstance(step, dict) and isinstance(step.get('step_id'), str) and step.get('enabled', True)
    }
    output_kinds = {
        (step_id, output.get('name')): output.get('kind')
        for step_id, step in steps_by_id.items() for output in step.get('outputs') or () if isinstance(output, dict)
    }
    for step in steps_by_id.values():
        if 'chart' not in ((step.get('arguments') or {}).get('visuals') or ()):
            continue
        read = {
            binding['existing_result'] if isinstance(binding.get('existing_result'), str)
            else (binding.get('step_id'), binding.get('output_name'))
            for binding in _step_bindings(step)
        }
        missing = [
            facts for key, facts in _records_behind_answers(step, steps_by_id, output_kinds, result_producers).items()
            if key not in read
        ]
        if not missing or RULE_CHART_VALUES_NOT_BOUND in standing_rules:
            continue
        raise _step_contract_error(
            'A chart is drawn from an answer without the records the answer was made from.',
            step, code='plan_inputs_invalid', rule=RULE_CHART_VALUES_NOT_BOUND,
            feedback={
                'step': step['step_id'],
                'records_behind_the_answers_this_step_reads': missing[:PLAN_FEEDBACK_MAX_PROBLEMS],
                **({'records_not_listed': len(missing) - PLAN_FEEDBACK_MAX_PROBLEMS}
                   if len(missing) > PLAN_FEEDBACK_MAX_PROBLEMS else {}),
                'required': (
                    'Bind each of these records results as a named input of this step, beside the answer it '
                    'reads, so the values of the chart come from the records.'
                ),
            },
            binding_problem='chart_values_not_bound',
        )


def _input_producer_steps(step, steps_by_id):
    result = []
    for value in (step.get('inputs') or {}).values():
        binding = value.get('binding') if isinstance(value, dict) else None
        producer = steps_by_id.get(binding.get('step_id')) if isinstance(binding, dict) else None
        if producer is not None:
            result.append((producer, binding.get('output_name')))
    return result


def _tabular_upstream_producers(step, steps_by_id, visited=None):
    visited = set() if visited is None else visited
    producers = []
    for producer, output_name in _input_producer_steps(step, steps_by_id):
        if producer['step_id'] in visited:
            continue
        visited.add(producer['step_id'])
        producers.append((producer, output_name))
        if producer.get('capability_id') == CAPABILITY_COMPOSE:
            # A composed result is what this step reads, not the tables behind it (from
            # 0.261.524). The step that composed it declared how it used them, and at run
            # time this step holds only the composed text. Looking through it made a deck
            # written from a finished report declare a tabular requirement that its own
            # inputs could not meet.
            continue
        producers.extend(_tabular_upstream_producers(producer, steps_by_id, visited))
    return producers


def input_producer_facts(declared, steps_by_id, result_producers=None):
    """What produced a declared input: a step of this plan or a result an earlier turn kept.

    One reading for every plan rule that asks it (from 0.261.540). A rule that looked only at
    this plan's steps refused a plan that read the same reader's result from an earlier
    turn (run 10, TRE-16), which the planner had been told it may read. Returns None when
    the input names neither.
    """
    binding = declared.get('binding') if isinstance(declared, dict) else None
    if not isinstance(binding, dict):
        return None
    producer = steps_by_id.get(binding.get('step_id'))
    if producer is not None:
        arguments = producer.get('arguments') if isinstance(producer.get('arguments'), dict) else {}
        return {
            'origin': 'plan_step', 'capability_id': producer.get('capability_id'),
            'native_section': arguments.get('native_section'),
            'native_operation': arguments.get('native_operation'),
            'output_name': binding.get('output_name'), 'complete': True,
            'producer_key': f"plan_step:{producer['step_id']}",
        }
    earlier = (result_producers or {}).get(binding.get('existing_result'))
    if isinstance(earlier, dict):
        return {'origin': 'earlier_result', **earlier}
    return None


def retained_result_producers(existing_results, result_details):
    """What produced each result a turn holds, for the plan rules that ask what an input is.

    Server-side only, from the admitted references and the server's own description of each
    (``describe_result_aliases`` / ``discover_result_aliases``). ``producer_key`` names the
    step attempt that made the result, so the records, lineage and coverage of one earlier
    calculation are read as one calculation (from 1.0.171).
    """
    details = result_details if isinstance(result_details, dict) else {}
    producers = {}
    for alias, reference in (existing_results or {}).items():
        detail = details.get(alias)
        if not isinstance(detail, dict):
            continue
        producer = getattr(reference, 'producer', None)
        completeness = getattr(reference, 'completeness', None)
        producers[alias] = {
            'capability_id': detail.get('produced_by'),
            # What it holds and how many items (from 1.0.262): ``chart_values_not_bound`` reads them.
            'kind': getattr(reference, 'kind', None), 'item_count': getattr(reference, 'item_count', None),
            'native_section': detail.get('native_section'),
            'native_operation': detail.get('native_operation'),
            # What made an output a later turn may change, and the results it was made from
            # (from 1.0.230): ``earlier_output_not_bound`` reads them.
            'made_by': detail.get('made_by') if isinstance(detail.get('made_by'), dict) else None,
            'made_from': _string_list(detail.get('made_from')),
            'shown_outputs': _string_list(detail.get('shown_outputs')),
            'output_name': detail.get('output_name'),
            'complete': getattr(completeness, 'status', None) == 'complete',
            'producer_key': (
                f'earlier_result:{producer.run_id}:{producer.step_id}:{producer.attempt_index}'
                if producer is not None else f'earlier_result:{alias}'
            ),
        }
    return producers


def _source_documents(binding, producer, *, result_documents, selected_document_ids):
    """The documents one input source was made from, by the server's own facts."""
    if producer is not None:
        document_ids = plan_document_ids({'steps': [producer]})
        if producer.get('capability_id') == CAPABILITY_DOCUMENT_SEARCH and not document_ids:
            # A search that names no document reads the turn's selected sources.
            document_ids = list(selected_document_ids)
        return document_ids
    return _string_list((result_documents or {}).get(binding.get('existing_result')))


def step_input_sources(
    step, steps_by_id, *, result_producers=None, result_documents=None, selected_document_ids=None,
):
    """Where the inputs of ``step`` come from: this plan's steps and results earlier turns kept.

    One reading for every plan rule that asks which documents reach a step (from 1.0.171).
    The tabular requirement rules read only this plan's steps, so a plan that exported what
    an earlier turn calculated was told the table it named was not read (run 22, FAA-02),
    though its source coverage, the run time and the planner's own context all counted the
    earlier result. Returns one record per input binding, in plan order: those bound to
    ``step`` itself (``direct``) and those of the plan steps it reads, followed through every
    producer except a compose step, whose result is the composed text and not the sources
    behind it (from 0.261.524). An earlier result is not followed: its ``document_ids`` are
    already every document it was made from. Each record carries ``source_key`` (one per
    producing step or earlier result), the producer facts of ``input_producer_facts``,
    ``document_ids``, and for direct inputs ``input_name``, ``allow_partial`` and ``optional``.
    """
    selected_document_ids = _string_list(selected_document_ids)
    sources, visited = [], set()
    pending = [(step, True)]
    while pending:
        current, direct = pending.pop(0)
        inputs = current.get('inputs') if isinstance(current.get('inputs'), dict) else {}
        for name, declared in inputs.items():
            binding = declared.get('binding') if isinstance(declared, dict) else None
            if not isinstance(binding, dict):
                continue
            producer = steps_by_id.get(binding.get('step_id'))
            if producer is None and not isinstance(binding.get('existing_result'), str):
                continue
            facts = input_producer_facts(declared, steps_by_id, result_producers)
            if facts is None:
                # An offered result the server has not described: its documents are still known.
                facts = {
                    'origin': 'earlier_result', 'capability_id': None,
                    'output_name': binding.get('output_name'), 'complete': False,
                    'producer_key': f"earlier_result:{binding['existing_result']}",
                }
            record = {
                **facts,
                'source_key': (
                    f"plan_step:{producer['step_id']}" if producer is not None
                    else f"earlier_result:{binding['existing_result']}"
                ),
                'direct': direct,
                'step_id': producer['step_id'] if producer is not None else None,
                'alias': binding['existing_result'] if producer is None else None,
                'document_ids': _source_documents(
                    binding, producer, result_documents=result_documents,
                    selected_document_ids=selected_document_ids,
                ),
            }
            if direct:
                record.update(
                    input_name=name, allow_partial=declared.get('allow_partial'),
                    optional=declared.get('optional', False),
                )
            sources.append(record)
            if producer is not None and producer['step_id'] not in visited:
                visited.add(producer['step_id'])
                if reach_follows(producer.get('capability_id')):
                    pending.append((producer, False))
    return sources


def _distinct_sources(sources):
    """One record per producing step or earlier result, the first reading of each."""
    found = {}
    for source in sources:
        found.setdefault(source['source_key'], source)
    return list(found.values())


def _tabular_source_documents(source):
    """The documents a source gives a tabular requirement: none from composed text."""
    if source.get('origin') == 'earlier_result' and source.get('capability_id') in (None, CAPABILITY_COMPOSE):
        return []
    return source['document_ids']


TABULAR_NATIVE_CAPABILITIES = frozenset({
    CAPABILITY_TABULAR_ANALYZE, CAPABILITY_TABULAR_INSPECT, CAPABILITY_TABULAR_MERGE,
})


def _earlier_results_holding(document_ids, result_producers, result_documents, accepts):
    """For each listed document, the offered earlier results that hold it and that ``accepts``.

    What a correction names so the planner can bind one (from 1.0.171): told only that a step
    must read the document, the planner that had bound an earlier result returned the same plan.
    """
    held = {}
    for document_id in document_ids:
        aliases = sorted(
            alias for alias, facts in (result_producers or {}).items()
            if isinstance(facts, dict) and accepts(facts)
            and document_id in _string_list((result_documents or {}).get(alias))
        )
        held[document_id] = aliases[:PLAN_FEEDBACK_MAX_STEPS]
    return held


# Server vocabulary only: safe to return to the planner and to log.
ANNOTATION_PROVENANCE_SHAPE = {
    'required': (
        'The input named by annotation_provenance_input is the complete prepared output of one '
        'native comments reader: either a document_search step of this plan with '
        'native_section="comments", or a retained result that such a step produced.'
    ),
    'input': {'output_name': 'prepared', 'allow_partial': False},
}


def _annotation_provenance_problem(declared, facts):
    """Name the first way a Word provenance input fails its rule, or None."""
    if not isinstance(declared, dict) or not isinstance(declared.get('binding'), dict):
        return 'input_not_declared'
    if facts is None:
        return 'producer_not_found'
    if facts.get('capability_id') != CAPABILITY_DOCUMENT_SEARCH:
        return 'producer_not_document_search'
    if facts.get('native_section') != 'comments':
        return 'producer_not_a_comments_reader'
    if facts.get('output_name') != 'prepared':
        return 'output_not_prepared'
    if facts.get('complete') is not True:
        return 'earlier_result_not_complete'
    if declared.get('allow_partial') is not False:
        return 'allow_partial_not_false'
    return None


def earlier_calculation_record_inputs(step, required_ids, result_producers, result_documents):
    """The inputs of ``step`` that read an earlier turn's complete calculation records of
    every document in ``required_ids``, by input name (from 1.0.86).

    The answer step's run-time rule (``calculation_not_single``) counts these beside the
    plan's own calculation. What each earlier result is and the documents it was made from
    are the server's own facts about the aliases this turn holds.
    """
    names = []
    for name, value in (step.get('inputs') or {}).items():
        binding = value.get('binding') if isinstance(value, dict) else None
        alias = binding.get('existing_result') if isinstance(binding, dict) else None
        producer = (result_producers or {}).get(alias) if isinstance(alias, str) else None
        if (
            isinstance(producer, dict)
            and producer.get('capability_id') == CAPABILITY_TABULAR_ANALYZE
            and producer.get('output_name') == 'records'
            and producer.get('complete') is True
            and set(required_ids) <= set(_string_list((result_documents or {}).get(alias)))
        ):
            names.append(name)
    return sorted(names)


def _validate_tabular_composition_requirements(
    plan, document_source_kinds=None, *, selected_document_ids=None, required_capabilities=None,
    result_producers=None, result_documents=None,
):
    source_kind_validation = document_source_kinds is not None
    document_source_kinds = document_source_kinds or {}
    selected_document_ids = set(_string_list(selected_document_ids))
    required_capabilities = set(required_capabilities or ())
    steps_by_id = {
        step['step_id']: step for step in (plan.get('steps') or ())
        if isinstance(step, dict) and step.get('enabled', True)
    }
    for step in steps_by_id.values():
        if step.get('capability_id') != CAPABILITY_COMPOSE:
            continue
        provenance_input = (step.get('arguments') or {}).get('annotation_provenance_input')
        if provenance_input:
            binding = (step.get('inputs') or {}).get(provenance_input)
            problem = _annotation_provenance_problem(
                binding, input_producer_facts(binding, steps_by_id, result_producers),
            )
            if problem:
                # The finding names which condition failed (from 0.261.540): one sentence for
                # five conditions had the planner return the same plan.
                raise _step_contract_error(
                    'Word provenance must name the complete prepared output of one native comments reader.',
                    step, code='plan_arguments_invalid', rule='annotation_provenance_binding_invalid',
                    feedback={
                        **ANNOTATION_PROVENANCE_SHAPE, 'problem': problem,
                        # What the input names and what there is to name (from 0.261.553).
                        # "producer_not_found" alone came back to a planner revising a plan
                        # twice, and the revision ended there.
                        'input_name': provenance_input,
                        'the_input_names': {
                            name: (binding.get('binding') or {}).get(name)
                            for name in ('step_id', 'existing_result', 'output_name')
                        } if isinstance(binding, dict) and isinstance(binding.get('binding'), dict) else None,
                        'steps_of_this_plan': sorted(steps_by_id)[:40],
                        'earlier_results_offered': sorted(result_producers or {})[:40],
                    },
                    binding_problem=problem,
                )
        # One reading of what reaches this step (from 1.0.171): this plan's steps and the
        # results earlier turns kept, so "export what you already worked out" is judged by the
        # same documents the run time checks (``validate_tabular_requirement_readers``).
        sources = step_input_sources(
            step, steps_by_id, result_producers=result_producers, result_documents=result_documents,
            selected_document_ids=selected_document_ids,
        )
        upstream = _distinct_sources(sources)
        direct = [source for source in sources if source['direct']]
        native_tabular = [
            source for source in upstream if source.get('capability_id') in TABULAR_NATIVE_CAPABILITIES
        ]
        # Only this plan's own readers ask the step to declare a requirement: an earlier result
        # is credited where a requirement is declared and adds no obligation of its own.
        plan_native_tabular = [source for source in native_tabular if source['origin'] == 'plan_step']
        earlier_upstream = [source for source in upstream if source['origin'] == 'earlier_result']
        upstream_ids = {
            document_id for source in upstream for document_id in _tabular_source_documents(source)
        }
        search_source_ids = {
            document_id for source in upstream
            if source['origin'] == 'plan_step' and source.get('capability_id') == CAPABILITY_DOCUMENT_SEARCH
            for document_id in source['document_ids']
        }
        selected_tabular_ids = {
            document_id for document_id in search_source_ids
            if document_source_kinds.get(document_id) == 'tabular'
        }
        has_tabular_evidence = bool(native_tabular or selected_tabular_ids)
        if not source_kind_validation and not native_tabular:
            # Source-kind admission runs earlier in new-plan normalization; the later
            # generic requirements pass still protects native producer contracts.
            continue
        requirement = (step.get('arguments') or {}).get('tabular_requirement')
        if requirement is None:
            if plan_native_tabular or selected_tabular_ids:
                raise _step_contract_error(
                    'Composed tabular content must declare how complete rows or calculations are used.',
                    step, code='plan_arguments_invalid', rule='tabular_requirement_required',
                    feedback={
                        'tabular_document_ids_read_upstream_of_this_step': sorted(
                            {*selected_tabular_ids, *(
                                document_id for source in native_tabular
                                for document_id in _tabular_source_documents(source)
                            )}
                        )[:PLAN_FEEDBACK_MAX_STEPS],
                        'correction': (
                            'This compose step reads tabular content, so its arguments need '
                            'tabular_requirement: the document_ids it uses and a mode. Name only '
                            'documents listed here. A mode that needs complete rows also needs the '
                            'records output of a tabular step bound to this step with allow_partial false.'
                        ),
                    },
                )
            continue
        required_ids = set(requirement['document_ids'])
        if not required_ids <= upstream_ids:
            # Named, so the planner is told which ones. Told only the rule, it repeated the
            # plan (the most frequent planner correction in both 30 November 2026 runs).
            missing = sorted(required_ids - upstream_ids)
            raise _step_contract_error(
                'A tabular requirement may name only sources bound to this compose step.',
                step, code='plan_arguments_invalid', rule='tabular_requirement_sources_invalid',
                # Counts for the log (from 0.261.524): the derivation that narrows this
                # requirement did not apply in 13 turns of one run, and the record did not
                # say which of its three cases each was.
                named_document_count=len(required_ids), upstream_document_count=len(upstream_ids),
                named_and_read_count=len(required_ids & upstream_ids),
                upstream_producer_count=len(upstream) - len(earlier_upstream),
                upstream_earlier_result_count=len(earlier_upstream),
                upstream_search_without_documents=any(
                    source['origin'] == 'plan_step'
                    and source.get('capability_id') == CAPABILITY_DOCUMENT_SEARCH
                    and not plan_document_ids({'steps': [steps_by_id[source['step_id']]]})
                    for source in upstream
                ),
                feedback={
                    'tabular_requirement_document_ids_not_read_upstream': missing,
                    'document_ids_read_upstream_of_this_step': sorted(upstream_ids),
                    # Where each one is held already (from 1.0.171).
                    'earlier_results_holding_named_documents': _earlier_results_holding(
                        missing[:PLAN_FEEDBACK_MAX_STEPS], result_producers, result_documents,
                        lambda facts: facts.get('capability_id') not in (None, CAPABILITY_COMPOSE),
                    ),
                    'correction': (
                        'tabular_requirement.document_ids may name only documents that reach this '
                        'compose step: read by a step feeding it, or made into an earlier result bound '
                        'to it. For each document listed first, bind a step that reads it or one of the '
                        'earlier results listed for it, or remove it from the requirement. A composed '
                        'answer is its text, not the tables behind it.'
                    ),
                },
            )
        if not selected_tabular_ids <= required_ids:
            raise _step_contract_error(
                'A tabular requirement must declare every selected tabular source used by this compose step.',
                step, code='plan_arguments_invalid', rule='tabular_requirement_sources_incomplete',
                feedback={
                    'tabular_document_ids_missing_from_requirement': sorted(selected_tabular_ids - required_ids),
                    'tabular_requirement_document_ids': sorted(required_ids),
                    'correction': (
                        'Add each document listed first to tabular_requirement.document_ids: a search '
                        'step feeding this compose step reads it. Keep the requirement.'
                    ),
                },
            )
        if requirement['mode'] == 'calculation_answer':
            if (
                requirement.get('version') != 'tabular-calculation-answer-v1'
                or not any(
                    source.get('capability_id') == CAPABILITY_TABULAR_ANALYZE
                    and source.get('native_operation') == 'prepare'
                    and source.get('output_name') == 'context'
                    and source.get('complete') is True
                    and source['optional'] is False
                    and (source['allow_partial'] or False) is False
                    for source in direct
                )
            ):
                raise _step_contract_error(
                    'A calculation answer requires one complete native preparation input.',
                    step, code='plan_arguments_invalid', rule='tabular_preparation_required',
                )
            calculation_inputs = [
                source for source in direct
                if source.get('capability_id') == CAPABILITY_TABULAR_ANALYZE
                and source.get('native_operation') == 'relate'
                and source.get('output_name') in {'records', 'lineage', 'coverage'}
            ]
            calculation = {source['producer_key'] for source in calculation_inputs}
            calculation_outputs = {source['output_name'] for source in calculation_inputs}
            invalid_calculation_inputs = [
                source for source in calculation_inputs
                if source['optional'] is not True or source['allow_partial'] is not False
            ]
            if (
                len(calculation) != 1
                or calculation_outputs != {'records', 'lineage', 'coverage'}
                or invalid_calculation_inputs
            ):
                raise _step_contract_error(
                    'A calculation answer must bind all calculation members from one producer.',
                    step, code='plan_arguments_invalid', rule='tabular_calculation_bundle_invalid',
                )
            continue
        if requirement['mode'] == 'overview':
            if not has_tabular_evidence:
                raise _step_contract_error(
                    'Tabular overview work requires a named tabular reader input.',
                    step, code='plan_arguments_invalid', rule='tabular_requirement_producer_invalid',
                )
            if (
                required_capabilities
                & {CAPABILITY_TABULAR_ANALYZE, CAPABILITY_TABULAR_MERGE}
                and not native_tabular
            ):
                raise _step_contract_error(
                    'An explicitly selected complete tabular operation cannot be satisfied by Search previews.',
                    step, code='plan_arguments_invalid', rule='tabular_complete_operation_required',
                )
            continue
        complete_records = [
            source for source in direct
            if source.get('output_name') == 'records'
            and source.get('capability_id') in {CAPABILITY_TABULAR_ANALYZE, CAPABILITY_TABULAR_MERGE}
            and source.get('complete') is True
            and source['allow_partial'] is False
        ]
        record_coverage = {
            document_id for source in complete_records for document_id in source['document_ids']
        }
        if not required_ids <= record_coverage:
            missing = sorted(required_ids - record_coverage)
            raise _step_contract_error(
                'Complete tabular work must bind complete records from every declared source.',
                step, code='plan_arguments_invalid', rule='tabular_complete_records_required',
                # Which documents, and what would satisfy it (from 0.261.514). A planner told
                # only the rule moved between this rule and tabular_requirement_required.
                feedback={
                    'tabular_requirement_document_ids_without_complete_records': missing[:PLAN_FEEDBACK_MAX_STEPS],
                    'document_ids_whose_complete_records_are_bound': sorted(record_coverage)[:PLAN_FEEDBACK_MAX_STEPS],
                    'tabular_requirement_mode': requirement.get('mode'),
                    # The complete records earlier turns kept of each one (from 1.0.171).
                    'earlier_results_holding_named_documents': _earlier_results_holding(
                        missing[:PLAN_FEEDBACK_MAX_STEPS], result_producers, result_documents,
                        lambda facts: (
                            facts.get('output_name') == 'records' and facts.get('complete') is True
                            and facts.get('capability_id') in {CAPABILITY_TABULAR_ANALYZE, CAPABILITY_TABULAR_MERGE}
                        ),
                    ),
                    'correction': (
                        'For this mode, every document in tabular_requirement.document_ids must '
                        'reach this compose step through an input bound directly to the records '
                        'output of a tabular step that reads it, or to the complete records an earlier '
                        'turn kept of it (listed for each document), with allow_partial false. Bind '
                        'one for each document listed first, or name in tabular_requirement only '
                        'the documents whose complete records are bound. Keep tabular_requirement.'
                    ),
                },
            )
        if requirement['mode'] == 'calculation':
            calculation_inputs = [
                source for source in direct
                if source.get('capability_id') == CAPABILITY_TABULAR_ANALYZE
                and source.get('native_operation') == 'relate'
                and source.get('output_name') in {'records', 'lineage', 'coverage'}
            ]
            own = [source for source in calculation_inputs if source['origin'] == 'plan_step']
            # This plan's calculation is the answer's when there is one; an earlier turn's
            # calculation of the same sources answers alone (from 1.0.171), as at run time.
            chosen = own or calculation_inputs
            calculations = {source['producer_key'] for source in chosen}
            outputs = {source['output_name'] for source in chosen}
            if len(calculations) != 1 or not {'records', 'lineage', 'coverage'} <= outputs:
                raise _step_contract_error(
                    'A complete calculation must bind records, lineage and coverage from one '
                    'native tabular relate producer.',
                    step, code='plan_arguments_invalid', rule='tabular_calculation_required',
                )
            earlier = earlier_calculation_record_inputs(
                step, required_ids, result_producers, result_documents,
            ) if own else []
            if earlier:
                # The answer reads one calculation's records of these sources (from 1.0.86).
                # A saved calculation of an earlier turn bound beside this plan's own is a
                # second, and the answer step refuses it at run time (calculation_not_single).
                # Run 18A, TRE-14 t4: two revised plans bound both and no answer was written.
                calculation_inputs = sorted(
                    source['input_name'] for source in own if source['output_name'] == 'records'
                )
                raise _step_contract_error(
                    'A calculation answer reads the records of one calculation of its sources.',
                    step, code='plan_arguments_invalid', rule='tabular_calculation_not_single',
                    earlier_calculation_count=len(earlier),
                    feedback={
                        'tabular_requirement_mode': 'calculation',
                        'calculation_record_inputs_of_this_plan': calculation_inputs[:PLAN_FEEDBACK_MAX_STEPS],
                        'earlier_calculation_record_inputs': earlier[:PLAN_FEEDBACK_MAX_STEPS],
                        'correction': (
                            'Each input listed reads the complete records of a calculation of '
                            'every document in tabular_requirement.document_ids. In mode '
                            '"calculation" the answer reads exactly one. Bind one calculation\'s '
                            'records, lineage and coverage: this plan\'s step or the earlier result, '
                            'not both. To set the two side by side, use mode "complete_records".'
                        ),
                    },
                )

def _plan_workflow_inputs(plan, workflow_planning):
    """The saved workflows the plan's enabled run steps start, named for the approval card.

    Handles, names and triggers only: workflow ids stay in the server-side handle map.
    """
    run_steps = [
        step for step in (plan or {}).get('steps') or ()
        if step.get('enabled', True) and step.get('capability_id') == CAPABILITY_WORKFLOW_RUN
    ]
    if not run_steps:
        return []
    workflows = []
    for step in run_steps:
        handle = (step.get('arguments') or {}).get('workflow')
        entry = workflow_run_catalog_entry(workflow_planning, handle)
        if entry is None or any(workflow['handle'] == handle for workflow in workflows):
            continue
        workflows.append({
            'handle': handle,
            'name': _text(entry.get('name'), 200) or 'Workflow',
            'trigger_summary': _text(entry.get('trigger_summary'), 200),
            'paused': entry.get('enabled') is not True,
        })
    return workflows


def _plan_workflow_results_inputs(plan, workflow_planning):
    """The saved workflows the plan's enabled results steps read, named for the approval card.

    Handles and names only: workflow and run ids stay on the server, and nothing about a run.
    """
    workflows = []
    for step in (plan or {}).get('steps') or ():
        if not step.get('enabled', True) or step.get('capability_id') != CAPABILITY_WORKFLOW_RESULTS:
            continue
        handle = (step.get('arguments') or {}).get('workflow')
        entry = workflow_run_catalog_entry(workflow_planning, handle)
        if entry is None or any(workflow['handle'] == handle for workflow in workflows):
            continue
        workflows.append({'handle': handle, 'name': _text(entry.get('name'), 200) or 'Workflow'})
    return workflows


def plan_approval_floor(plan):
    """``{'mode': 'manual', 'reason': <capability id>}`` when an enabled step sets a floor, else None.

    A capability whose descriptor sets ``approval_floor`` makes its plan wait for the user to run
    it, whatever approval mode was asked for. Disabled steps never run, so they set no floor.
    """
    floors = approval_floor_capability_ids()
    for step in (plan or {}).get('steps') or ():
        if isinstance(step, dict) and step.get('enabled', True) and step.get('capability_id') in floors:
            return {'mode': APPROVAL_FLOOR_MANUAL, 'reason': step['capability_id']}
    return None


def build_plan_inputs(plan, seeds=None, document_labels=None, actions=None, workflow_planning=None):
    """Describe what the plan will actually act on, for the approval card.

    Derived from the validated steps rather than from what the planner claimed, because
    the two can differ: a step may have had unauthorized documents removed, or been
    dropped entirely. The card has to show the plan that will run, not the one proposed.

    ``document_labels`` maps ids to display names. It is optional because a plan is still
    describable without it -- an id is a poor label but an honest one, and failing to
    resolve a name is not a reason to refuse to show the plan.

    ``workflow_planning`` names the saved workflows the plan starts; ``workflows`` is present
    only when the plan starts one, and ``workflow_results`` only when it reads one's results, so
    every other plan's inputs are unchanged.
    """
    seeds = seeds if isinstance(seeds, dict) else {}
    labels = document_labels if isinstance(document_labels, dict) else {}

    document_ids = effective_plan_document_ids(plan, seeds)
    action_refs = []
    uses_web = False
    for step in (plan or {}).get('steps') or ():
        if not step.get('enabled', True):
            continue
        if step.get('capability_id') == 'web_search':
            uses_web = True
        arguments = step.get('arguments') or {}
        if step.get('capability_id') == CAPABILITY_ACTION_INVOKE:
            action_ref = arguments.get('action_ref')
            if action_ref and action_ref not in action_refs:
                action_refs.append(action_ref)
    selected = set(seeds.get('document_ids') or ())

    # Named, not quoted. The plan document is stored and shown, and the prompt's full wording
    # is already in the message the plan was built from; repeating it here would duplicate an
    # unbounded string into every plan that used a prompt.
    seed_prompt = seeds.get('prompt')
    prompt = None
    if isinstance(seed_prompt, dict):
        prompt = {'id': seed_prompt.get('id'), 'name': seed_prompt.get('name')}

    inputs = {
        'documents': [
            {
                'document_id': document_id,
                'display_name': labels.get(document_id) or document_id,
                'selected_by_user': document_id in selected,
            }
            for document_id in document_ids
        ],
        'conversation_references': deepcopy(seeds.get('conversation_references') or []),
        'image_reference_documents': deepcopy(seeds.get('image_reference_documents') or []),
        'image_reference_messages': deepcopy(seeds.get('image_reference_messages') or []),
        'web': uses_web,
        'required_capabilities': required_capability_ids(seeds),
        'actions': [
            {
                'action_ref': action['action_ref'],
                'display_name': _text(action.get('display_name') or action.get('name'), 200),
                'scope_label': _text(action.get('scope_label'), 200),
            }
            for action in actions or ()
            if isinstance(action, dict) and action.get('action_ref') in action_refs
        ],
        'agent': seeds.get('agent'),
        'model': seeds.get('model'),
        'prompt': prompt,
    }
    workflows = _plan_workflow_inputs(plan, workflow_planning)
    if workflows:
        inputs['workflows'] = workflows
    workflow_results = _plan_workflow_results_inputs(plan, workflow_planning)
    if workflow_results:
        inputs['workflow_results'] = workflow_results
    return inputs


def build_plan_outputs(plan):
    """What the run will produce: the answer, plus every enabled step's retained results."""
    return [{'kind': 'message'}] + [
        {'kind': 'retained_result', 'source_step_id': step['step_id'], **deepcopy(output)}
        for step in plan['steps'] if step.get('enabled', True) for output in step['outputs']
    ]


def generated_plan_admission_stamp(plan):
    """Server-owned admission facts for generated multi-file calculation plans."""
    prepared = []
    for step in (plan or {}).get('steps') or []:
        if not isinstance(step, dict) or step.get('capability_id') != CAPABILITY_TABULAR_ANALYZE:
            continue
        arguments = step.get('arguments') or {}
        if arguments.get('native_operation') == 'relate' and len(arguments.get('document_ids') or []) > 1:
            prepared.append({
                'step_id': step.get('step_id'),
                'policy': (
                    'prepared-v1'
                    if arguments.get('calculation_mode') == 'prepared-v1'
                    else 'legacy-explicit-v1'
                ),
            })
    return {
        'version': 'generated-tabular-admission-v1',
        'steps': sorted(prepared, key=lambda item: str(item.get('step_id'))),
    }


def validate_generated_plan_tabular_admission(plan):
    """Newly model-authored multi-source calculations require complete preparation."""
    for step in generated_plan_admission_stamp(plan)['steps']:
        if step['policy'] != 'prepared-v1':
            raise PlanValidationError(
                'Multi-file calculation must bind complete preparation before authoring a program.',
                code='plan_arguments_invalid', rule='prepared_calculation_required',
                feedback=PREPARED_CALCULATION_SHAPE,
            )
    steps = [step for step in (plan or {}).get('steps') or [] if isinstance(step, dict)]
    by_id = {step.get('step_id'): step for step in steps if isinstance(step.get('step_id'), str)}
    for step in steps:
        arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
        if (
            step.get('capability_id') != CAPABILITY_TABULAR_ANALYZE or step.get('enabled', True) is not True
            or arguments.get('native_operation') != 'relate'
            or arguments.get('calculation_mode') != 'prepared-v1'
        ):
            continue
        problem = _prepared_calculation_binding_problem(step, arguments, by_id)
        if problem:
            # The run refuses this shape before any work, when the planner can no longer correct it.
            raise PlanValidationError(
                'A prepared calculation must bind, as its only input named "preparation", the context '
                'output of a tabular_analyze step with native_operation="prepare" over the same '
                'document_ids in the same order.',
                code='plan_arguments_invalid', rule='prepared_calculation_binding_required',
                diagnostics={'binding_problem': problem},
                feedback={**PREPARED_CALCULATION_SHAPE, 'problem': problem},
            )


# Server vocabulary only: safe to return to the planner and to log.
PREPARED_CALCULATION_SHAPE = {
    'required_steps': [
        {
            'capability_id': CAPABILITY_TABULAR_ANALYZE, 'native_operation': 'prepare',
            'arguments': ['question', 'document_ids', 'preparation_request'],
            'outputs': ['context', 'coverage'],
        },
        {
            'capability_id': CAPABILITY_TABULAR_ANALYZE, 'native_operation': 'relate',
            'arguments': ['question', 'document_ids', 'calculation_mode'],
            'calculation_mode': 'prepared-v1',
            'inputs': {'preparation': {'output_name': 'context', 'allow_partial': False}},
            'outputs': ['records', 'lineage', 'coverage'],
        },
    ],
}


def _prepared_calculation_binding_problem(step, arguments, by_id):
    """Name the first way a prepared calculation fails the contract its run enforces."""
    inputs = step.get('inputs') if isinstance(step.get('inputs'), dict) else {}
    if set(inputs) != {'preparation'}:
        return 'preparation_input_missing' if 'preparation' not in inputs else 'other_inputs_bound'
    declared = inputs['preparation'] if isinstance(inputs['preparation'], dict) else {}
    binding = declared.get('binding') if isinstance(declared.get('binding'), dict) else {}
    producer = by_id.get(binding.get('step_id'))
    producer_arguments = (producer or {}).get('arguments')
    producer_arguments = producer_arguments if isinstance(producer_arguments, dict) else {}
    if (
        producer is None or producer is step or producer.get('enabled', True) is not True
        or producer.get('capability_id') != CAPABILITY_TABULAR_ANALYZE
        or producer_arguments.get('native_operation') != 'prepare'
    ):
        return 'preparation_producer_invalid'
    if binding.get('output_name') != 'context':
        return 'preparation_output_invalid'
    if declared.get('allow_partial') is True:
        return 'preparation_partial_not_allowed'
    request = producer_arguments.get('preparation_request')
    datasets = request.get('datasets') if isinstance(request, dict) else None
    if (
        producer_arguments.get('document_ids') != arguments.get('document_ids')
        or type(datasets) is not list
        or [item.get('document_id') if isinstance(item, dict) else None for item in datasets]
        != arguments.get('document_ids')
    ):
        return 'preparation_sources_differ'
    return None


def normalize_plan(
    plan,
    conversation_id,
    user_id,
    settings=None,
    approval_mode=None,
    authorized_document_ids=None,
    available_capability_ids=None,
    turn_id=None,
    seeds=None,
    document_labels=None,
    agent_names=None,
    actions=None,
    *,
    contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION,
    existing_results=None,
    composition_profiles=None,
    export_catalog=None,
    deliverable_availability=None,
    image_selected=False,
    workflow_planning=None,
    workflow_step_preparers,
):
    """Turn raw planner output into a complete, validated plan document.

    ``deliverable_availability`` and ``image_selected`` check a new plan's deliverables
    against what the server can produce right now; ``workflow_planning`` checks a workflow
    proposal against the handles and limits offered with the request. ``workflow_step_preparers``
    is required; see ``validate_dependency_plan``.
    """
    require_workflow_step_preparers(workflow_step_preparers)
    settings = settings if isinstance(settings, dict) else {}
    plan = dict(plan) if isinstance(plan, dict) else {}
    requested_version = plan.get('planner_contract_version', contract_version)
    if type(requested_version) is not int or requested_version != contract_version:
        raise PlanValidationError('A model cannot change the admitted plan contract.')
    plan_contract_version({'planner_contract_version': contract_version})

    # Bindings are server-owned. A planner response cannot authorize a deployment.
    plan.pop('model_routing', None)
    # So is waiting for a workflow run: the validator computes it from the server's planning context.
    plan.pop('workflow_run_waits', None)
    for step in plan.get('steps') or []:
        if isinstance(step, dict):
            step.pop('model_binding', None)
    validate_generated_plan_tabular_admission(plan)

    intent = plan.get('intent') if isinstance(plan.get('intent'), dict) else {}
    complexity = _text(intent.get('complexity')).lower()
    if complexity not in COMPLEXITIES:
        complexity = COMPLEXITY_SIMPLE

    mode = _text(approval_mode).lower()
    if mode not in APPROVAL_MODES:
        mode = _text(settings.get('chat_orchestration_default_approval_mode')).lower()
    if mode not in APPROVAL_MODES:
        mode = APPROVAL_MODE_MANUAL

    try:
        timeout_seconds = int(settings.get('chat_orchestration_timed_approval_seconds') or 10)
    except (TypeError, ValueError):
        timeout_seconds = 10

    plan.update({
        'plan_id': plan.get('plan_id') or new_plan_id(),
        'run_id': plan.get('run_id') or new_run_id(),
        # Identifies the user's turn rather than this attempt at planning it. Re-planning
        # after an elicitation mints a new plan_id and run_id, so a client keying anything
        # on those would lose track of the card it is already showing.
        'turn_id': _text(turn_id) or _text(plan.get('turn_id')) or new_turn_id(),
        'revision': int(plan.get('revision') or 0),
        'conversation_id': conversation_id,
        'user_id': user_id,
        'planner_contract_version': contract_version,
        'intent': {
            'summary': _text(intent.get('summary'), PLAN_MAX_SUMMARY_LENGTH),
            'complexity': complexity,
            'confidence': intent.get('confidence'),
            # When the request wants its work (from 1.0.208): the hand-off admission reads it.
            'delivery': _plan_delivery(intent),
        },
        'assumptions': _string_list(plan.get('assumptions'), limit=PLAN_MAX_ASSUMPTIONS),
        'approval': {
            'mode': mode,
            'timeout_seconds': max(3, min(timeout_seconds, 120)),
            'state': APPROVAL_STATE_PENDING,
            'approved_at': None,
            'approved_by': None,
            'edited': False,
        },
    })

    check_plan_delivery(plan)
    plan = validate_plan(
        plan,
        settings=settings,
        authorized_document_ids=authorized_document_ids,
        available_capability_ids=available_capability_ids,
        agent_names=agent_names,
        action_refs=[
            action.get('action_ref') for action in actions or () if isinstance(action, dict)
        ],
        actions=actions,
        existing_results=existing_results,
        composition_profiles=composition_profiles,
        export_catalog=export_catalog,
        contract_version=contract_version,
        deliverable_availability=deliverable_availability,
        image_selected=image_selected,
        seeds=seeds,
        workflow_planning=workflow_planning,
        workflow_step_preparers=workflow_step_preparers,
    )

    require_records_enumerations(plan['steps'])

    plan['inputs'] = build_plan_inputs(
        plan, seeds=seeds, document_labels=document_labels, actions=actions,
        workflow_planning=workflow_planning,
    )
    plan['outputs'] = build_plan_outputs(plan)

    # Some work always waits for the user, whatever mode was asked for: a plan that starts a
    # saved workflow is never approved on arrival or by a countdown. The floor is recorded so the
    # card can say why, and claim_plan_run refuses a saved plan that lost it.
    floor = plan_approval_floor(plan)
    if floor is not None:
        mode = APPROVAL_MODE_MANUAL
        plan['approval'].update(mode=mode, floor=floor)

    # A plan nobody has to look at is approved on arrival; everything else waits. Timed
    # mode waits too, because the countdown belongs to the browser -- a server that
    # pre-approved it would leave the user watching a countdown that could not be stopped.
    plan['status'] = (
        PLAN_STATUS_APPROVED if mode == APPROVAL_MODE_AUTO else PLAN_STATUS_AWAITING_APPROVAL
    )
    if mode == APPROVAL_MODE_AUTO:
        plan['approval']['state'] = APPROVAL_STATE_APPROVED

    return plan


def apply_plan_edits(
    plan, edits, *, existing_results=None, composition_profiles=None,
    export_catalog=None, contract_version=None,
):
    """Apply a user's edits to a plan before it runs.

    Edits disable steps, remove documents, or select optional semantic review.
    A user may not add a capability or
    a document through this path, because doing so would let the browser assemble a plan
    that never passed the planner's own reasoning or the authorization check that followed
    it. Widening belongs to re-planning, which goes back through validation.
    """
    if contract_version is not None and (
        type(contract_version) is not int or contract_version != plan_contract_version(plan)
    ):
        raise PlanValidationError('The saved plan contract does not match the admitted contract.')
    plan_contract_version(plan)
    if not isinstance(edits, dict):
        return plan
    original = plan
    plan = deepcopy(plan)

    disabled = set(_string_list(edits.get('disabled_step_ids')))
    removed_documents = edits.get('removed_document_ids')
    removed_documents = removed_documents if isinstance(removed_documents, dict) else {}
    semantic_review = edits.get('semantic_review', {})
    if type(semantic_review) is not dict or any(
        type(key) is not str or value not in ('auto', 'on', 'off')
        for key, value in semantic_review.items()
    ):
        raise PlanValidationError('The semantic review choice is invalid.')
    review_steps = {step['step_id'] for step in plan.get('steps') or () if step['capability_id'] == 'compose'}
    if set(semantic_review) - review_steps:
        raise PlanValidationError('Semantic review can only be changed for prepared content.')

    edited = False
    for step in plan.get('steps') or ():
        if step['step_id'] in semantic_review:
            step['arguments']['semantic_review'] = semantic_review[step['step_id']]
            edited = True
        if step['step_id'] in disabled and step.get('enabled', True):
            step['enabled'] = False
            edited = True
        drop = set(_string_list(removed_documents.get(step['step_id'])))
        if not drop:
            continue
        for field in ('document_ids', 'right_document_ids', *_REFERENCE_IMAGE_FIELDS):
            if field not in step.get('arguments', {}):
                continue
            kept = [value for value in step['arguments'][field] if value not in drop]
            if len(kept) != len(step['arguments'][field]):
                if not kept and field in _REFERENCE_IMAGE_FIELDS:
                    # With every reference removed, the image is generated from its prompt alone.
                    del step['arguments'][field]
                else:
                    step['arguments'][field] = kept
                edited = True

    if edited:
        plan.setdefault('approval', {})['edited'] = True
    try:
        if not any(step['enabled'] for step in plan['steps']):
            raise PlanValidationError('The plan contains no enabled work.')
        for step in plan['steps']:
            capability = get_capability(step['capability_id'])
            if not Draft202012Validator(capability['inputs']).is_valid(step['arguments']):
                raise PlanValidationError('This edit leaves a required source unavailable.')
            if step['capability_id'] == 'document_analyze' and 'analysis_options' in step['arguments']:
                try:
                    normalize_analysis_options(step['arguments']['analysis_options'])
                except ValueError as exc:
                    raise PlanValidationError('This edit has unsupported Analyze semantics.') from exc
            if composition_profiles is not None:
                _dependency_outputs(step, capability, composition_profiles, step['arguments'])
            if (
                step['enabled'] and step['capability_id'] == 'document_analyze'
                and not step['arguments'].get('document_ids') and 'sources' not in step['inputs']
            ):
                raise PlanValidationError('This edit leaves Analyze without a source.')
        validate_input_bindings(
            [step_result_bindings(step) for step in plan['steps']], existing_results=existing_results,
            max_steps=PLAN_HARD_MAX_STEPS,
        )
        _validate_render_requests(plan['steps'], existing_results, export_catalog=export_catalog)
        _validate_records_enumerations(plan['steps'], existing_results)
        if plan.get('final_response'):
            binding = InputBinding.from_dict(plan['final_response'])
            if binding.step_id and not next(
                step['enabled'] for step in plan['steps'] if step['step_id'] == binding.step_id
            ):
                raise PlanValidationError('The selected answer producer cannot be disabled.')
        # A step the user switched off changes what an answer step writes for, such as a
        # file it no longer feeds. The saved plan must describe exactly what will run, so
        # checkpoints and retries compare the same deliverable briefs the executor derives.
        plan['deliverables'] = compile_deliverables(
            plan.get('deliverables'), plan['steps'], final_response=plan.get('final_response'),
        )
    except ResultContractError as exc:
        raise PlanValidationError(
            'This edit leaves a required result unavailable.',
            code=exc.code, rule=exc.rule, diagnostics=exc.diagnostics,
        ) from exc
    except DeliverableError as exc:
        raise PlanValidationError(exc.message, code=exc.code, rule=exc.rule) from exc
    original.update(plan)
    return original


def summarize_plan(plan):
    """A compact description for the collapsed card, the ledger and message metadata."""
    steps = [step for step in (plan or {}).get('steps') or () if step.get('enabled', True)]
    return {
        'run_id': (plan or {}).get('run_id'),
        'plan_id': (plan or {}).get('plan_id'),
        'turn_id': (plan or {}).get('turn_id'),
        'intent_summary': ((plan or {}).get('intent') or {}).get('summary', ''),
        'step_count': len(steps),
        'capabilities_used': list(dict.fromkeys(
            step.get('capability_id') for step in steps if step.get('capability_id')
        )),
        'status': (plan or {}).get('status'),
    }


# --------------------------------------------------------------------------------------
# Step results
# --------------------------------------------------------------------------------------

# The failure vocabulary is defined in functions_orchestration_failures (from 1.0.181), which
# does not import the orchestration modules, so the provider-condition policy can read it
# without importing this schema. These names stay bound here for their readers.
FAILURE_CONTRACT_VERSION = orchestration_failures.FAILURE_CONTRACT_VERSION
ANSWER_STATES_GAP_CODE = orchestration_failures.ANSWER_STATES_GAP_CODE
FAILURE_MESSAGES = orchestration_failures.FAILURE_MESSAGES
M365_STEP_FAILURE_CODES = orchestration_failures.M365_STEP_FAILURE_CODES
EXCEPTION_FAILURE_CODES = orchestration_failures.EXCEPTION_FAILURE_CODES
INTEGRATION_CAPABILITIES = orchestration_failures.INTEGRATION_CAPABILITIES
CALCULATION_CAUSES = orchestration_failures.CALCULATION_CAUSES
build_failure = orchestration_failures.build_failure
safe_failure = orchestration_failures.safe_failure
TRANSIENT_FAILURE_CODES = orchestration_failures.TRANSIENT_FAILURE_CODES
RATE_LIMIT_FAILURE_CODES = orchestration_failures.RATE_LIMIT_FAILURE_CODES
RATE_LIMIT_RETRY_WAIT_SECONDS = orchestration_failures.RATE_LIMIT_RETRY_WAIT_SECONDS
TRANSIENT_PROVIDER_STATUSES = orchestration_failures.TRANSIENT_PROVIDER_STATUSES
MAX_PROVIDER_RETRY_AFTER_SECONDS = orchestration_failures.MAX_PROVIDER_RETRY_AFTER_SECONDS
failure_is_transient = orchestration_failures.failure_is_transient
transient_retry_wait_seconds = orchestration_failures.transient_retry_wait_seconds


def failure_from_exception(exc, *, answering=False, _depth=0):
    """Use types and structured status, never diagnostic prose or model content."""
    code = getattr(exc, 'orchestration_failure_code', None)
    if type(code) is str and code in EXCEPTION_FAILURE_CODES:
        return build_failure(
            code, m365_sources=getattr(exc, 'm365_sources', None),
            approval_id=getattr(exc, 'approval_id', None),
            action_calls=getattr(exc, 'orchestration_action_calls', None),
        )
    if isinstance(exc, ModelCatalogError):
        return build_failure('model_routing_changed')
    status = getattr(exc, 'status_code', None)
    if not isinstance(status, int):
        status = getattr(getattr(exc, 'response', None), 'status_code', None)
    if isinstance(status, int) and 400 <= status <= 599:
        return build_failure('provider_http_error', provider_status=status)
    if isinstance(exc, AgentDelegationTimeout):
        return build_failure('delegation_timeout')
    if isinstance(exc, (TimeoutError, APITimeoutError)):
        return build_failure('provider_timeout')
    if isinstance(exc, (ConnectionError, APIConnectionError, ServiceRequestError)):
        return build_failure('connection_failed')
    cause = getattr(exc, '__cause__', None)
    if cause is not None and cause is not exc and _depth < 3:
        return failure_from_exception(cause, answering=answering, _depth=_depth + 1)
    return build_failure('model_failed' if answering else 'step_failed')


def access_failure(exc, *, capability_id=None, _depth=0):
    """Explain a refused retained source, naming a missing signed-in session when that was why.

    Input readers report their own failures. A refusal from integration admission concerns
    the selected agent or action. Only stable reason codes are read, never exception text.
    """
    for reason in (getattr(exc, 'authority_reason', None), getattr(exc, 'code', None)):
        if type(reason) is str and reason == EXTERNAL_SESSION_UNAVAILABLE_REASON:
            return build_failure('external_session_required')
        if type(reason) is str and reason == EXTERNAL_INVOCATION_UNRESOLVED_REASON:
            # Not a refusal: one of the step's invocations has no closing record, so whether
            # it started a run is unknown. The step is retried (from 1.0.23).
            return build_failure('provider_outcome_unknown')
    cause = getattr(exc, '__cause__', None)
    if cause is not None and cause is not exc and _depth < 3:
        return access_failure(cause, capability_id=capability_id, _depth=_depth + 1)
    if capability_id in INTEGRATION_CAPABILITIES:
        return build_failure('integration_unavailable')
    return build_failure('result_unavailable')


# Failures in which a service declined or rejected the planned request itself. A checkpoint
# retry resends exactly the same request, so it would reproduce them.
REQUEST_REFUSAL_FAILURE_CODES = frozenset({
    'search_result_too_large', 'result_input_too_large',
    'image_content_refused', 'image_request_invalid', 'operation_recovery_required',
})


def failure_repeats_on_retry(failure):
    """Whether resending the same planned request would reproduce this failure.

    A calculation is authored again on each attempt, so its failure repeats only when the
    author has nothing to act on. An attempt that used its authoring calls while a finding was
    still being returned to the author (``calculation_revisable``) does not repeat: the next
    attempt authors the program again. Whether a second such attempt is a third is decided by
    the round limit and the stall check, not here.

    A file render refused for the content it was given is marked ``repeats_on_retry``. That
    mark stops only the attempt the server would start by itself (``automatic_continuation``);
    a retry the person asks for stays available.
    """
    failure = failure if isinstance(failure, dict) else {}
    return (
        failure.get('code') in REQUEST_REFUSAL_FAILURE_CODES
        or failure.get('calculation_cause') in CALCULATION_CAUSES and failure.get('calculation_revisable') is not True
    )


ANSWERED_PARTIAL_NOTE = 'Part of this request could not be completed, so this answer may be incomplete.'
# Failures that say what a delivered answer, or its file, was left without: its note states them.
ANSWER_STATED_FAILURE_CODES = frozenset({'calculation_inputs_left_out', 'workflow_run_file_not_made'})

# How the person takes a next step: through the run's Retry control, or by asking again.
NEXT_STEP_THROUGH_RETRY = 'retry'
NEXT_STEP_THROUGH_NEW_REQUEST = 'new_request'

# What the person can do about a failure, by code, and how they do it. It is said only in the
# reply of a failed attempt, never in the step's own failure (from 1.0.88), and only where the
# person can take it (``failed_reply_closing``; from 1.0.190). A step's failure is shown in the
# step list as it happens, before the server decides whether another attempt follows by itself.
# Run 23 saved "Retry delivers the answer as it stands." on 9 of 9 gap attempts the server then
# followed itself, where the person had no Retry to select. A chart or diagram the answer
# does not show states no step of its own: the same plan does not make it (from 1.0.190,
# after 1.0.189 delivered the answer with the note where its step finished).
FAILURE_NEXT_STEPS = {
    'calculation_rule_undefined': {
        'through': NEXT_STEP_THROUGH_NEW_REQUEST, 'text': 'Say which rule to use and ask again.',
    },
    ANSWER_STATES_GAP_CODE: {
        'through': NEXT_STEP_THROUGH_RETRY, 'text': 'Retry delivers the answer as it stands.',
    },
}

# Who acts next after a failed attempt (from 1.0.190). Saved on the run and on its message as
# ``turn_disposition``; the reply's last paragraph is written from it and from nothing else.
TURN_SERVER_CONTINUES = 'server_continues'
TURN_PERSON_MAY_ACT = 'person_may_act'
TURN_NOTHING_TO_DO = 'nothing_to_do'
TURN_DISPOSITIONS = (TURN_SERVER_CONTINUES, TURN_PERSON_MAY_ACT, TURN_NOTHING_TO_DO)
SERVER_CONTINUES_CLOSING = 'The next attempt follows on its own.'


def _stated_causes(failures):
    """The failures a reply states: a step skipped because an earlier one failed is left out."""
    stated = [safe_failure(value) for value in failures or []]
    return [failure for failure in stated if failure.get('code') != 'dependency_unavailable'] or stated


def failure_next_steps(failures, recovery):
    """The next steps the person can take now, in the order their failures are stated.

    A step taken through Retry is offered only while the attempt's recovery says Retry is
    available (``recovery.eligible``). A step taken by asking again is always open once the
    turn has ended.
    """
    retry_offered = isinstance(recovery, dict) and recovery.get('eligible') is True
    steps = []
    for failure in _stated_causes(failures):
        step = FAILURE_NEXT_STEPS.get(failure.get('code'))
        if step is None or step['through'] == NEXT_STEP_THROUGH_RETRY and not retry_offered:
            continue
        steps.append(step['text'])
    return list(dict.fromkeys(steps))


def turn_disposition(decision, recovery, failures):
    """Who acts next after this failed attempt: one of ``TURN_DISPOSITIONS``.

    ``decision`` is the server's own decision to follow the attempt (``_automatic_continuation``)
    or ``None``. Without one, the attempt offers the person something when its recovery offers
    Retry, continuing with what was completed, or a revised plan to approve, or when one of its
    failures names a step the person takes by asking again.
    """
    if decision is not None:
        return TURN_SERVER_CONTINUES
    recovery = recovery if isinstance(recovery, dict) else {}
    offered = (
        recovery.get('eligible') is True
        or recovery.get('can_use_available_information') is True
        or recovery.get('revised_plan_needs_approval') is True
        or any(
            (FAILURE_NEXT_STEPS.get(failure.get('code')) or {}).get('through') == NEXT_STEP_THROUGH_NEW_REQUEST
            for failure in _stated_causes(failures)
        )
    )
    return TURN_PERSON_MAY_ACT if offered else TURN_NOTHING_TO_DO


def failed_reply_closing(failures, disposition, recovery):
    """The last paragraph of a failed attempt's reply, written from who acts next. Pure.

    ``server_continues`` closes with one fixed sentence and states no next step: the person has
    nothing to do. ``person_may_act`` closes with the next steps that apply now, which may be
    none (the run's notice holds the controls). ``nothing_to_do`` and no disposition close with
    nothing.
    """
    if disposition == TURN_SERVER_CONTINUES:
        return SERVER_CONTINUES_CLOSING
    if disposition == TURN_PERSON_MAY_ACT:
        return ' '.join(failure_next_steps(failures, recovery))
    return ''


def failure_heading(*, partial=False, cancelled=False):
    """The one sentence that opens a reply whose run did not complete."""
    return 'The run was stopped.' if cancelled else (
        "I couldn't finish all of this request." if partial else "I couldn't complete this request."
    )


def failure_causes(failures):
    """What stopped the run, one line each, for the reply.

    A step that did not run because an earlier one failed is a consequence of that failure,
    not another cause, so it is left out wherever a cause is stated (from 0.261.549). Facts
    only: what the person can do is the reply's closing (``failed_reply_closing``; from 1.0.190).
    """
    return list(dict.fromkeys(failure['message'] for failure in _stated_causes(failures)))


def failure_explanation(
    failures, *, partial=False, cancelled=False, answered=False, disposition=None, recovery=None,
):
    """The fixed text a reply carries when its run did not complete.

    A reply that already holds an answer gets one plain sentence: the details and the retry
    controls belong to the run's own notice, not to the body of the answer.

    From 0.261.549 the text is the heading and the causes only. It used to end by sending
    the reader to the run details, list a skipped step beside the failure that skipped it,
    and say "partially completed" in the harness's own words. The run's notice, shown under
    the reply, holds the retry control and the details.

    From 1.0.190 a failed attempt's text ends with its closing as its own paragraph, written
    from ``disposition`` (who acts next) and ``recovery`` (``failed_reply_closing``). With no
    disposition (a stopped run, the executor's provisional summary) there is no closing.
    """
    closing = '' if cancelled else failed_reply_closing(failures, disposition, recovery)
    if answered and partial and not cancelled:
        # A cause that names what the delivered answer left out is stated with it (from 1.0.86).
        stated = [
            failure['message'] for failure in (safe_failure(value) for value in failures or [])
            if failure.get('code') in ANSWER_STATED_FAILURE_CODES
        ]
        text = '\n'.join([ANSWERED_PARTIAL_NOTE, *dict.fromkeys(stated)])
        return text + ('\n\n' + closing if closing else '')
    facts = failure_causes(failures)
    return failure_heading(partial=partial, cancelled=cancelled) + ''.join(
        '\n\n' + paragraph for paragraph in ('\n'.join(facts), closing) if paragraph
    )


def build_step_result(
    status=STEP_STATUS_COMPLETED,
    summary='',
    evidence=None,
    citations=None,
    artifacts=None,
    notes=None,
    error=None,
    replan_hint=None,
    message=None,
    failure=None,
    saved_analyses=None,
    analysis_consumption=None,
    task_result=None,
    wait=None,
    operation_receipts=None,
):
    """The single shape every capability adapter returns.

    Defined here rather than in the executor so that adapters and executor cannot drift:
    the adapters are the widest part of this framework and the easiest place for a
    divergent return shape to go unnoticed until a plan fails at runtime.

    ``evidence`` entries are mixed-source evidence envelopes, which is why nothing here
    tries to re-describe them -- ``functions_mixed_source_orchestration.build_evidence_envelope``
    already owns that contract, complete with its byte bounds.

    ``replan_hint`` is inert diagnostic context retained for run-summary metadata. Its summary
    cap never invokes a planner, tool or automatic revision.
    """
    if status not in STEP_STATUSES:
        status = STEP_STATUS_COMPLETED
    result = {
        'status': status,
        'summary': _text(summary, PLAN_MAX_SUMMARY_LENGTH),
        'evidence': list(evidence or ()),
        'citations': list(citations or ()),
        'artifacts': list(artifacts or ()),
        'notes': _string_list(notes),
        'error': _text(error) or None,
        'replan_hint': _text(replan_hint) or None,
        'message': message,
        'failure': safe_failure(failure) if failure else None,
    }
    if saved_analyses:
        result['saved_analyses'] = [dict(item) for item in saved_analyses]
    if analysis_consumption:
        result['analysis_consumption'] = dict(analysis_consumption)
    if task_result is not None:
        if type(task_result) is not TaskResult:
            raise ResultContractError('result_contract_invalid')
        result['task_result'] = task_result
    if operation_receipts:
        if type(operation_receipts) is not list or len(canonical_bytes(operation_receipts)) > 512000:
            raise ResultContractError('result_contract_invalid')
        result['operation_receipts'] = deepcopy(operation_receipts)
    if wait is not None:
        if type(wait) is not dict:
            raise ResultContractError('result_wait_invalid')
        if len(canonical_bytes(wait)) > 32768:
            raise ResultContractError('result_wait_invalid')
        result['wait'] = deepcopy(wait)
    return result


# --------------------------------------------------------------------------------------
# Elicitation
# --------------------------------------------------------------------------------------

_ELICITATION_PROBLEM_TEXT = {
    'fields_missing': 'The question set declared no fields.',
    'field_not_object': "Field '{field_name}' is not an object.",
    'array_items_not_primitive': "Field '{field_name}' is an array of a non-primitive type.",
    'field_type_unsupported': "Field '{field_name}' uses unsupported type '{field_type}'.",
    'fields_not_renderable': 'No renderable fields survived validation.',
}


def json_value_kind(value):
    """The JSON kind of a value, as a closed code that says nothing of its content."""
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'boolean'
    if isinstance(value, (int, float)):
        return 'number'
    if isinstance(value, str):
        return 'string'
    if isinstance(value, dict):
        return 'object' if value else 'empty_object'
    if isinstance(value, (list, tuple)):
        return 'array'
    return 'other'


def validate_elicitation_schema(requested_schema):
    """Enforce the MCP restriction: a flat object of primitive properties.

    Returns ``(schema, errors)``. MCP restricts elicitation schemas this way so that any
    client can render one without implementing JSON Schema in general, and this framework
    holds to the restriction rather than merely aiming at it -- the card is a paged form,
    and a nested object would arrive as something it cannot draw.
    """
    schema, problems = elicitation_schema_problems(requested_schema)
    return schema, [_ELICITATION_PROBLEM_TEXT[problem['rule']].format(**problem) for problem in problems]


def elicitation_problem_locations(problems, limit=8):
    """Where a question's schema departs from the restriction, without its author's text.

    Each entry names the rule, the field's position among the declared properties and the
    types the restriction allows there. A field's own name and the type it asked for are the
    author's words and stay out, so the result can be logged and returned to that author.
    """
    locations = []
    for problem in problems[:limit]:
        location = {'validation_rule': problem['rule']}
        if 'field_index' in problem:
            location['field_index'] = problem['field_index']
        if problem['rule'] == 'fields_missing':
            # Where the fields belong and what was there instead, as kinds: the rule alone
            # did not say which part of the specification to change.
            location.update({
                key: problem[key] for key in (
                    'argument_path', 'expected_type', 'minimum_properties',
                    'requested_schema_kind', 'properties_kind',
                ) if key in problem
            })
        if problem['rule'] == 'field_type_unsupported':
            location['allowed_values'] = [*ELICITATION_PRIMITIVE_TYPES, 'array']
        elif problem['rule'] == 'array_items_not_primitive':
            location['allowed_values'] = list(ELICITATION_PRIMITIVE_TYPES)
        elif problem['rule'] == 'field_not_object':
            location['expected_type'] = 'object'
        locations.append(location)
    return locations


def elicitation_schema_problems(requested_schema):
    """The one implementation of the restriction: ``(schema, problems)``.

    A problem is a rule and, for a field, its position, name and requested type. Callers that
    speak to a person render them as text (``validate_elicitation_schema``); callers that
    return a finding to the question's author use ``elicitation_problem_locations``.
    """
    errors = []
    written_schema = requested_schema
    requested_schema = requested_schema if isinstance(requested_schema, dict) else {}

    properties = requested_schema.get('properties')
    if not isinstance(properties, dict) or not properties:
        return None, [{
            'rule': 'fields_missing',
            'argument_path': 'requested_schema.properties', 'expected_type': 'object',
            'minimum_properties': 1,
            'requested_schema_kind': json_value_kind(written_schema),
            'properties_kind': (
                'missing' if 'properties' not in requested_schema else json_value_kind(properties)
            ),
        }]

    clean_properties = {}
    for field_index, (name, rules) in enumerate(list(properties.items())[:ELICITATION_MAX_PROPERTIES]):
        if not isinstance(rules, dict):
            errors.append({'rule': 'field_not_object', 'field_index': field_index, 'field_name': name})
            continue

        field_type = _text(rules.get('type')).lower() or 'string'
        is_array = field_type == 'array'
        item_type = 'string'

        if is_array:
            items = rules.get('items') if isinstance(rules.get('items'), dict) else {}
            item_type = _text(items.get('type')).lower() or 'string'
            if item_type not in ELICITATION_PRIMITIVE_TYPES:
                errors.append({
                    'rule': 'array_items_not_primitive', 'field_index': field_index, 'field_name': name,
                })
                continue
        elif field_type not in ELICITATION_PRIMITIVE_TYPES:
            errors.append({
                'rule': 'field_type_unsupported', 'field_index': field_index, 'field_name': name,
                'field_type': field_type,
            })
            continue

        clean = {'type': 'array' if is_array else field_type}
        if is_array:
            item_rules = {'type': item_type}
            source_items = rules.get('items') if isinstance(rules.get('items'), dict) else {}
            enum_values = source_items.get('enum')
            if isinstance(enum_values, list) and enum_values:
                item_rules['enum'] = enum_values[:ELICITATION_MAX_ENUM_VALUES]
            clean['items'] = item_rules
            for bound in ('minItems', 'maxItems'):
                value = rules.get(bound)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    clean[bound] = min(value, ELICITATION_MAX_ARRAY_ITEMS)
        else:
            enum_values = rules.get('enum')
            if isinstance(enum_values, list) and enum_values:
                clean['enum'] = enum_values[:ELICITATION_MAX_ENUM_VALUES]

        for passthrough in ('title', 'description', 'default'):
            if passthrough in rules:
                clean[passthrough] = rules[passthrough]
        # A time of day (HH:MM) and numeric bounds, which the card shows as a time input and a
        # bounded number input and the answer check enforces (from 1.0.179).
        if not is_array and field_type == 'string' and rules.get('format') in ELICITATION_STRING_FORMATS:
            clean['format'] = rules['format']
        if not is_array and field_type in ('number', 'integer'):
            for bound in ('minimum', 'maximum'):
                value = rules.get(bound)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                    clean[bound] = value

        clean_properties[_text(name)] = clean

    if not clean_properties:
        return None, errors or [{'rule': 'fields_not_renderable'}]

    required = [
        name for name in _string_list(requested_schema.get('required'))
        if name in clean_properties
    ]

    return (
        {'type': 'object', 'properties': clean_properties, 'required': required},
        errors,
    )


def _applies_when_hints(schema, fields):
    """Each field shown only for some answers of another field: ``{name: {'field', 'in'}}``.

    ``applies_when`` names a single-choice field of the same question (one with an enum) and the
    values of it that show this field. Such a field is required when it applies and is dropped
    from the answer when it does not, so it is never listed in ``required`` (from 1.0.179). A
    hint that does not fit is refused like any other question the planner wrote wrong.
    """
    properties = schema['properties']
    names = list(properties)
    conditions = {}
    for name, hint in fields.items():
        if name not in properties or not isinstance(hint, dict) or 'applies_when' not in hint:
            continue
        condition = hint['applies_when']
        controller = condition.get('field') if isinstance(condition, dict) else None
        values = condition.get('in') if isinstance(condition, dict) else None
        allowed = (properties.get(controller) or {}).get('enum') if isinstance(controller, str) else None
        if (
            controller == name or not isinstance(allowed, list) or (properties[controller] or {}).get('type') == 'array'
            or not isinstance(values, list) or not values or any(value not in allowed for value in values)
            or name in schema['required']
        ):
            raise PlanValidationError(
                'The planner supplied an invalid conditional question field.',
                rule='applies_when_invalid', diagnostics={'field_index': names.index(name)},
            )
        conditions[name] = {'field': controller, 'in': list(values)}
    return conditions


def elicitation_field_applies(elicitation, name, content):
    """Whether a question field applies to this answer: it has no condition, or its condition holds."""
    hint = (((elicitation or {}).get('ui_hints') or {}).get('fields') or {}).get(name) or {}
    condition = hint.get('applies_when') if isinstance(hint, dict) else None
    if not isinstance(condition, dict):
        return True
    return (content or {}).get(condition.get('field')) in (condition.get('in') or ())


def normalize_elicitation(elicitation, run_id, revision=0, candidate_references=None):
    """Normalize questions; resource suggestions come only from resolved candidates."""
    elicitation = elicitation if isinstance(elicitation, dict) else {}

    schema, errors = validate_elicitation_schema(elicitation.get('requested_schema'))
    if schema is None:
        raise PlanValidationError(
            'The planner asked a question that could not be rendered: ' + '; '.join(errors)
        )

    names = list(schema['properties'].keys())
    hints = elicitation.get('ui_hints') if isinstance(elicitation.get('ui_hints'), dict) else {}

    order = [name for name in _string_list(hints.get('order')) if name in schema['properties']]
    order += [name for name in names if name not in order]

    # Paging is ours, not MCP's, so it lives beside the schema rather than inside it. One
    # field per page reads as an interview rather than a form, which is the point of asking
    # in a card instead of in the thread.
    pages = []
    covered = set()
    raw_pages = hints.get('pages') if isinstance(hints.get('pages'), list) else []
    for page in raw_pages[:ELICITATION_MAX_PROPERTIES]:
        page_fields = [
            name for name in _string_list(page)
            if name in schema['properties'] and name not in covered
        ]
        if page_fields:
            pages.append(page_fields)
            covered.update(page_fields)
    remainder = [name for name in order if name not in covered]
    pages.extend([[name] for name in remainder])

    ui_hints = {'order': order, 'pages': pages}
    references = {
        reference['id']: reference
        for reference in (candidate_references or ())
        if isinstance(reference, dict)
        and reference.get('kind') in ('document', 'chat_attachment')
        and isinstance(reference.get('id'), str)
        and isinstance(reference.get('scope'), dict)
    }
    fields = hints.get('fields') if isinstance(hints.get('fields'), dict) else {}
    resource_fields = {}
    for name, hint in fields.items():
        if name not in schema['properties'] or not isinstance(hint, dict):
            continue
        if hint.get('input') == 'choices':
            try:
                resource_fields[name] = normalize_choice_hint(schema['properties'][name], hint)
            except ValueError as exc:
                # The validator names its rule and where; the field is located by position
                # among the declared properties, not by the name its author gave it.
                raise PlanValidationError(
                    'The planner supplied an invalid choice question.',
                    rule=getattr(exc, 'rule', None),
                    diagnostics={**getattr(exc, 'detail', {}), 'field_index': names.index(name)},
                ) from exc
            continue
        if hint.get('input') != 'files':
            continue
        rules = schema['properties'][name]
        value_rules = rules.get('items', {}) if rules['type'] == 'array' else rules
        if value_rules.get('type') != 'string':
            continue
        # File suggestions are deliberately not an exhaustive enum. An authorized file
        # selected elsewhere (including a new upload) is equally valid.
        value_rules.pop('enum', None)
        candidate_ids = hint.get('candidate_ids')
        if candidate_ids is None:
            candidate_ids = [
                item.get('id') for item in hint.get('candidates') or ()
                if isinstance(item, dict)
            ] if 'candidates' in hint else list(references)
        resource_fields[name] = {
            'input': 'files',
            'candidates': [
                references[document_id]
                for document_id in _string_list(candidate_ids, ELICITATION_MAX_ENUM_VALUES)
                if document_id in references
            ],
        }
    for name, condition in _applies_when_hints(schema, fields).items():
        resource_fields.setdefault(name, {})['applies_when'] = condition
    if resource_fields:
        ui_hints['fields'] = resource_fields

    # A field is asked only in a shape the page can collect to its minimum (from 1.0.224; run 24,
    # TRE-14 asked for exactly three free-text items on a control that gave two).
    for name, rules in schema['properties'].items():
        hint = resource_fields.get(name) or {}
        problem = admission_problem(
            rules, hint, required=name in schema['required'] or 'applies_when' in hint,
            array_limit=ELICITATION_MAX_ARRAY_ITEMS,
        )
        if problem is not None:
            rule, detail = problem
            raise PlanValidationError(
                'The planner asked a question the page cannot collect.',
                rule=rule, diagnostics={**detail, 'field_index': names.index(name)},
            )

    clarification = elicitation.get('clarification_context')
    reason = clarification.get('reason') if isinstance(clarification, dict) else None
    return {
        # The question's typed reason, kept so its answer records it (from 1.0.224).
        **({'clarification_reason': reason} if reason in CLARIFICATION_REASONS else {}),
        'elicitation_id': f"ask_{uuid.uuid4().hex}",
        'contract_version': ORCHESTRATION_ELICITATION_CONTRACT_VERSION,
        'run_id': run_id,
        'revision': int(revision or 0),
        'message': _text(elicitation.get('message'), PLAN_MAX_SUMMARY_LENGTH)
        or 'I need a little more information before I can plan this.',
        'requested_schema': schema,
        'ui_hints': ui_hints,
    }


def validate_elicitation_response(elicitation, response):
    """Validate an ``{action, content}`` response against the schema that was asked.

    The shape is MCP's verbatim, so the same validation serves an answer typed into our
    card and one that arrives from an MCP client.
    """
    response = response if isinstance(response, dict) else {}
    action = _text(response.get('action')).lower()
    if action not in ELICITATION_ACTIONS:
        return None, [f"'{action or 'missing'}' is not a valid response action."]

    if action != ELICITATION_ACTION_ACCEPT:
        # Declining or cancelling carries no content, and reading any would be a way to
        # smuggle answers past the user's refusal.
        return {'action': action, 'content': {}}, []

    schema = (elicitation or {}).get('requested_schema') or {}
    properties = schema.get('properties') or {}
    required = set(schema.get('required') or ())
    content = response.get('content') if isinstance(response.get('content'), dict) else {}

    cleaned = {}
    errors = [
        f"'{name}' is not a question field."
        for name in content if name not in properties
    ]
    if 'content' in response and not isinstance(response.get('content'), dict):
        errors.append('Answer content must be an object.')

    for name, rules in properties.items():
        if name not in content or content[name] is None:
            continue
        raw = content[name]
        if rules.get('type') == 'array':
            item_type = (rules.get('items') or {}).get('type', 'string')
            allowed = (rules.get('items') or {}).get('enum')
            values = raw if isinstance(raw, (list, tuple)) else [raw]
            maximum = min(rules.get('maxItems', ELICITATION_MAX_ARRAY_ITEMS), ELICITATION_MAX_ARRAY_ITEMS)
            if len(values) > maximum:
                errors.append(f"'{name}' allows at most {maximum} values.")
                continue
            coerced = []
            for item in values:
                if not isinstance(item, (str, int, float, bool)):
                    errors.append(f"'{name}' contains an invalid value.")
                    continue
                value = _coerce_scalar(item, item_type)
                if value is None or value == '' or (isinstance(value, float) and not math.isfinite(value)):
                    errors.append(f"'{name}' contains an invalid {item_type}.")
                    continue
                if allowed and value not in allowed:
                    errors.append(f"'{name}' contains a value that was not offered.")
                    continue
                coerced.append(value)
            cleaned[name] = coerced
            if len(coerced) < rules.get('minItems', 0):
                errors.append(f"'{name}' needs at least {rules['minItems']} values.")
            continue

        if not isinstance(raw, (str, int, float, bool)):
            errors.append(f"'{name}' must be a primitive value.")
            continue
        value = _coerce_scalar(raw, rules.get('type', 'string'))
        if value is None or value == '' or (isinstance(value, float) and not math.isfinite(value)):
            errors.append(f"'{name}' is not a valid {rules.get('type', 'string')}.")
            continue
        allowed = rules.get('enum')
        if allowed and value not in allowed:
            errors.append(f"'{name}' is not one of the offered choices.")
            continue
        if rules.get('format') == 'time' and not ELICITATION_TIME_PATTERN.match(str(value)):
            errors.append(f"'{name}' must be a time of day as HH:MM.")
            continue
        if rules.get('format') == 'date-time' and not ELICITATION_DATE_TIME_PATTERN.match(str(value)):
            errors.append(f"'{name}' must be a date and time as YYYY-MM-DDTHH:MM.")
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool) and (
            ('minimum' in rules and value < rules['minimum']) or ('maximum' in rules and value > rules['maximum'])
        ):
            errors.append(f"'{name}' must be between {rules.get('minimum')} and {rules.get('maximum')}.")
            continue
        cleaned[name] = value

    # A field shown only for some answers of another field is required when it applies and is
    # not part of the answer when it does not (from 1.0.179).
    for name in list(properties):
        hint = (((elicitation or {}).get('ui_hints') or {}).get('fields') or {}).get(name) or {}
        if not isinstance(hint, dict) or 'applies_when' not in hint:
            continue
        if elicitation_field_applies(elicitation, name, cleaned):
            required.add(name)
        else:
            cleaned.pop(name, None)

    for name in required:
        if name not in cleaned or cleaned[name] == []:
            errors.append(f"'{name}' is required.")

    errors.extend(choice_answer_errors(elicitation or {}, cleaned))
    if errors:
        return None, errors

    return {'action': action, 'content': cleaned}, []


def answer_after_independent_files(steps, final_response):
    """Run the answer step after every render step that does not read it (from 1.0.87).

    ``steps`` are in dependency order. A render step that neither reads the answer nor reads a
    step computed from it can run before the answer, so it does: the answer is then written
    with the files the run made, and is never written while they are still to be made. Before,
    an answer listed ahead of the export steps in the plan ran first and said "the export
    operation has not run, so the CSV files are not ready" while the same turn made both
    files (run 18A, FAA-02 and TRIB-04).

    The answer step moves to just after the last such render step, and every step computed
    from the answer that stood before that place moves with it, in its order. Every other step
    keeps its place, so every declared edge is kept: nothing that the moved steps read moves
    after them, and nothing that reads them moves before them. ``final_response`` is the plan's
    answer binding (``InputBinding``) or the answer step's id; this function sits at the end of
    the module so that the line numbers the planner fixtures pin stay where they were.
    """
    final_step_id = getattr(final_response, 'step_id', final_response)
    if not isinstance(final_step_id, str) or not any(step['step_id'] == final_step_id for step in steps):
        return steps
    after_answer = {final_step_id}
    for step in steps:
        if set(step.get('depends_on') or ()) & after_answer:
            after_answer.add(step['step_id'])
    independent = [
        index for index, step in enumerate(steps)
        if step['capability_id'] == 'render_file' and step['step_id'] not in after_answer
    ]
    answer_index = next(index for index, step in enumerate(steps) if step['step_id'] == final_step_id)
    if not independent or independent[-1] < answer_index:
        return steps
    last = independent[-1]
    moved = [step for step in steps[:last + 1] if step['step_id'] in after_answer]
    kept = [step for step in steps[:last + 1] if step['step_id'] not in after_answer]
    return kept + moved + steps[last + 1:]


def check_compose_workflows(step, arguments, workflow_planning=None):
    """Check the saved workflows a compose step names in its ``workflows`` argument (from 1.0.97).

    The step is given each named workflow as it is saved, and the check of its answer reads them
    as sources. Under ``knowledge_basis`` general_knowledge a stated source needs no supporting
    piece, so such a step is refused (``compose_workflows_general_knowledge``). With
    ``workflow_planning`` (a new plan or a plan revision), every handle must name a workflow the
    request's catalog offered (``compose_workflow_unknown``); without it (a stored plan checked
    again for execution), the step resolves its handles when it runs. Raises
    ``PlanValidationError`` with code ``plan_arguments_invalid``; neither the message nor the
    feedback repeats a handle, which carries a slug of the workflow's name.
    """
    handles = arguments.get(COMPOSE_WORKFLOWS_ARGUMENT) or ()
    if arguments.get('knowledge_basis') == KNOWLEDGE_BASIS_GENERAL:
        raise _step_contract_error(
            'A compose step that names saved workflows states them from what is saved.', step,
            code='plan_arguments_invalid', rule='compose_workflows_general_knowledge',
            feedback={
                'step': step.get('step_id'),
                'correction': (
                    'The answer check reads the workflows named in "workflows" as sources: set '
                    'knowledge_basis to sources or sources_and_general_knowledge, or name no workflows.'
                ),
            },
        )
    if workflow_planning is None:
        return
    unknown = [
        position for position, handle in enumerate(handles)
        if workflow_run_catalog_entry(workflow_planning, handle) is None
    ]
    if unknown:
        raise _step_contract_error(
            'A compose step names a workflow that is not in workflow_planning.catalog.workflows.', step,
            code='plan_arguments_invalid', rule='compose_workflow_unknown',
            unknown_workflow_count=len(unknown),
            feedback={
                'step': step.get('step_id'),
                'workflows_positions_not_in_catalog': unknown[:PLAN_FEEDBACK_MAX_PROBLEMS],
                'correction': (
                    'Name in "workflows" only handles from workflow_planning.catalog.workflows, '
                    'or name no workflows.'
                ),
            },
        )


# The bound on a step value shown back to the planner that wrote it.
PLAN_FEEDBACK_MAX_STEP_VALUE = 600

# The shape a plan step has, for a planner that wrote something else where a step belongs.
# Every field here is one the validator reads with this kind; the others in STEP_FIELDS are
# server-owned or rarely written, and ``allowed_step_fields`` names them all.
STEP_OBJECT_SHAPE = {
    'kind': 'object',
    'required_fields': ['capability_id', 'step_id'],
    'field_kinds': {
        'step_id': 'string', 'capability_id': 'string', 'title': 'string', 'rationale': 'string',
        'arguments': 'object', 'inputs': 'object', 'outputs': 'array', 'depends_on': 'array',
        'delivers': 'array', 'enabled': 'boolean', 'optional': 'boolean', 'model_task': 'string',
    },
}


def step_value_feedback(raw):
    """What a planner wrote where a step object belongs, bounded, and the shape a step has.

    Model-only: it is the planner's own output, returned in its correction request and never
    logged (see ``PlanValidationError.feedback``). Told only the value's kind and length, a
    planner that wrote ``steps[1]`` as a string wrote the same string on its next attempt and
    planning ended there (run 19, FAA-02, 1.0.93). A string is shown as written; any other
    value as its JSON text. This function sits at the end of the module so that the line
    numbers the planner fixtures pin stay where they were (from 1.0.99).
    """
    text = raw if type(raw) is str else json.dumps(raw, ensure_ascii=False, default=str)
    truncated = len(text) > PLAN_FEEDBACK_MAX_STEP_VALUE
    return {
        'step_value_written': text[:PLAN_FEEDBACK_MAX_STEP_VALUE],
        **({'step_value_truncated': True, 'step_value_length': len(text)} if truncated else {}),
        'step_object_shape': deepcopy(STEP_OBJECT_SHAPE),
    }


# ----------------------------------------------------------------------------------------
# Fields only a person gives (from 1.0.268; functions_orchestration_person_fields)
# ----------------------------------------------------------------------------------------

def _person_fields(raw, capability_id):
    """A step's readable ``person_fields``, for the kinds of step that state them.

    An action step, and from 1.0.325 an agent step: both may send email or create invites.
    """
    entries = normalize_person_fields(raw.get('person_fields')) if capability_id in (
        'action_invoke', 'agent_invoke',
    ) else None
    return {} if entries is None else {'person_fields': entries}


_PERSON_FIELD_CORRECTIONS = {
    RULE_NOT_ACCOUNTED: (
        'Each listed step may send or create something for other people. State in its person_fields '
        'where every needed field of each function it calls comes from. State "ask" for one nobody '
        'gave: the server asks for it before the step runs. State [] when the step calls none of them.'
    ),
    RULE_NOT_ANSWERED: (
        'No answer of this turn gives this field of this email or invite. An answer is only for the item '
        'with its subject, and "request" does not make it stand for another. State "request" only for a value '
        'the user wrote outside those answers, or "ask".'
    ),
    RULE_SOURCE_NOT_ALLOWED: (
        'This field cannot be taken from that source here. "found" needs delivery_mode draft_manual, and '
        'the directory or a named input this step reads. State "request" if the message gives the value, or "ask".'
    ),
    RULE_NOT_WRITTEN: (
        'The user did not give the addresses in people for this item, and it goes out without the user seeing '
        'it. The problem says which: nothing the user wrote has them, or the answer to a form has them and the '
        'subject of this item is not the one that form asked about. State "ask" for a needed field, and leave '
        'the others out. The reply tells the user who was left out.'
    ),
    RULE_ALREADY_ASKED: (
        'The person was already asked in this turn and is not asked again. Use a value in '
        'person_field_answers as "answer", for the item with its subject, or prepare the content without '
        'sending or creating it.'
    ),
    RULE_NOT_TOLD_APART: (
        'These emails or invites cannot be told apart, so a value asked for or looked up could reach the wrong '
        'one. State in "subject" the exact subject each will have, and a different one for each.'
    ),
}


def validate_person_fields(
    plan, *, actions, answers=(), asked=(), words=None, kept=frozenset(), standing_rules=frozenset(),
):
    """Return a plan that does not say where its person fields come from to its planner.

    Every finding of the plan goes back at once, under the first rule it does not meet. ``kept``
    are the finished steps of an earlier attempt, which nobody is asked to write again. Each of
    these rules is a standing rule: it is never what ends a turn.
    """
    findings = person_field_findings(
        plan, actions, answers, asked, words, kept,
    )
    unmet = [rule for rule in _PERSON_FIELD_CORRECTIONS if findings.get(rule) and rule not in standing_rules]
    if unmet:
        raise PlanValidationError(
            'The plan does not say where a field only a person gives comes from.',
            code='selected_requirements_missing', rule=unmet[0],
            feedback={
                'person_fields_not_settled': [
                    {'rule': rule, **finding} for rule in unmet for finding in findings[rule]
                ][:PLAN_FEEDBACK_MAX_PROBLEMS],
                'correction': ' '.join(_PERSON_FIELD_CORRECTIONS[rule] for rule in unmet),
            },
        )


def _new_plan_run_waits(steps, final_response, workflow_planning):
    """The waits of a new or edited plan, once its answer states what it does with a waited result.

    A step that reads a run the plan does not wait for is left to ``_reject_workflow_run_consumers``.
    A saved plan checked again (``standing_plan``) has no planner to ask, so it stands as it is.
    """
    waits = compute_workflow_run_waits(steps, final_response, workflow_planning)
    marker = workflow_planning.get('workflow_run_wait') if isinstance(workflow_planning, dict) else None
    if isinstance(marker, dict) and marker.get('standing_plan') is True:
        return waits
    runs = {step['step_id'] for step in steps if step['capability_id'] == CAPABILITY_WORKFLOW_RUN}
    if not waits and any(spec.binding.step_id in runs for step in steps for spec in step_input_specs(step)):
        return waits
    problem = run_result_choice_problem(steps, final_response, waits)
    if problem is None:
        return waits
    step, rule = problem
    raise _step_contract_error(
        "A compose step must state correctly what it does with a saved workflow's result.", step,
        code='plan_arguments_invalid', rule=rule,
        feedback={
            'step': step.get('step_id'),
            'correction': (
                'This step is the answer and its only input from this plan is the result of the workflow it '
                'waits for. Set arguments.saved_run_result: "as_is" delivers the final text of the run unchanged '
                'and ignores the instruction and any other input; "work_on" writes the answer from the result by following '
                'the instruction.'
                if rule == 'run_result_choice_missing' else
                'arguments.saved_run_result "as_is" is only for the final_response compose step whose one '
                'input from this plan is the required "run" output of a workflow it waits for, with one plain text '
                'or Markdown output and no visuals, workflows, tabular_requirement or '
                'annotation_provenance_input. Remove the argument, or set it to "work_on".'
            ),
        },
    )
