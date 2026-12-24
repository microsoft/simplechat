# functions_orchestration_result_runtime.py
"""Typed runtime handoffs; no clients, model calls, publication, or new storage.

Version: 0.261.472
"""

from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import logging
import re

from content_screening.contracts import DocumentHeldError, ScreeningError
from functions_action_manifest import is_document_search_action
from functions_appinsights import is_debug_enabled, log_event, workflow_log_context
from functions_analysis_access import analysis_source_snapshot
from functions_evidence_status import STATUS_SUGGESTIONS, evidence_status_from_sources
from functions_native_audit import NATIVE_EVIDENCE_KIND, NATIVE_EVIDENCE_OUTPUT
from functions_orchestration_invocation_capture import (
    OrchestrationInvocationCancelledError, OrchestrationInvocationControlError, OrchestrationInvocationServiceError,
)
from functions_orchestration_registry import (
    CAPABILITY_ACTION_INVOKE, DEPENDENCY_PLAN_CONTRACT_VERSION, get_capability, get_capability_result_outputs,
    reach_follows,
)
from functions_orchestration_result_contracts import (
    IMAGE_ASSET_KIND, MAX_DESCRIPTOR_BYTES, MAX_EXTERNAL_SOURCES, Completeness, Coverage, ExternalSourceRef,
    InputBinding, PartialInputNotAcceptedError, NARRATIVE_READY_CHECK, ResultContractError, ResultNotReadyError,
    ResultRef, TaskResult, canonical_bytes, canonical_digest, narrative_result_ready, output_name,
)
from functions_orchestration_failures import answer_preparation_observation
from functions_orchestration_progress import partial_input_accepted
from functions_orchestration_results import (
    MAX_LINEAGE_RESULTS, MAX_VALUE_BYTES, NamedOutput, OrchestrationResults, ResultUnavailableError, _reference,
)
from functions_orchestration_schema import step_input_specs


def raise_source_service_failure(error):
    """Preserve typed authority, cancellation and lifecycle controls, not a definite hold."""
    if isinstance(error, (
        OrchestrationInvocationServiceError, OrchestrationInvocationCancelledError, OrchestrationInvocationControlError,
    )):
        raise error
    if isinstance(error, ScreeningError) and not isinstance(error, DocumentHeldError):
        raise error


def require_result_service(context):
    service = getattr(context, 'result_service', None)
    if not isinstance(service, OrchestrationResults):
        raise ResultContractError('result_service_required')
    return service


def reuse_alias(reference):
    return f'reused_{canonical_digest(reference.to_dict())[:48]}'


def _bound_reference(spec, context):
    """The already-admitted reference a binding names, for diagnostics only."""
    binding = spec.binding
    if binding.existing_result is not None:
        reference = (getattr(context, 'result_aliases', None) or {}).get(binding.existing_result)
        return reference if type(reference) is ResultRef else None
    task = context.task_results.get(binding.step_id)
    if type(task) is not TaskResult:
        return None
    try:
        return task.output(binding.output_name)
    except ResultContractError:
        return None


def resolve_step_inputs(step, context):
    """Only declared, authorized inputs; a recovered old attempt needs an admitted alias."""
    service = require_result_service(context)
    consumer = context.result_producer(step)
    readers = {}
    for spec in step_input_specs(step):
        if spec.optional and spec.binding.step_id is not None and spec.binding.step_id not in context.task_results:
            # The optional producer did not complete. Its consumer runs without a reader and
            # discloses the gap; a failed or partial result is never made readable.
            continue
        producer_step_id = spec.binding.step_id
        if spec.binding.step_id is not None:
            task = context.task_results.get(spec.binding.step_id)
            if isinstance(task, TaskResult) and (
                task.producer.run_id != consumer.run_id or task.producer.attempt_index != consumer.attempt_index
            ):
                reference = task.output(spec.binding.output_name)
                alias = reuse_alias(reference)
                if context.result_aliases.get(alias) != reference:
                    raise ResultContractError('result_attempt_mismatch')
                spec = replace(spec, binding=InputBinding(existing_result=alias))
        if not spec.allow_partial and partial_input_accepted(context, step['step_id'], producer_step_id):
            # A recorded recovery: the step reads the partial result and discloses its limits.
            spec = replace(spec, allow_partial=True)
        try:
            reader = service.resolve_input(
                spec, consumer=consumer, task_results=context.task_results,
                existing_results=context.result_aliases,
            )
            reader = service.open_result(
                reader.reference, allow_partial=spec.allow_partial, require_current_sources=True,
            )
        except ResultNotReadyError as exc:
            # A complete-only input is never opened on a partial result; say which producer.
            if exc.status == 'partial' and not exc.preview and not spec.allow_partial:
                raise PartialInputNotAcceptedError(
                    _bound_reference(spec, context), producer_step_id=producer_step_id,
                ) from exc
            raise
        reader.recheck()
        readers[spec.name] = reader
    return readers


CALCULATION_OUTPUTS = ('records', 'lineage', 'coverage')
# Observation codes a step record keeps for a plan revision (from 1.0.86): an answer step
# given more than one calculation of its sources, and one that left an earlier one out.
CALCULATION_INPUTS_NOT_SINGLE = 'calculation_inputs_not_single'
CALCULATION_INPUTS_LEFT_OUT = 'calculation_inputs_left_out'


def _calculation_incomplete(
    rule, reader=None, *, output_name=None, outputs_not_produced=None, qualifying_inputs=None, **counts,
):
    """A calculation a compose step cannot answer from, with which input and why (from 1.0.8).

    ``rule`` is a closed code. The input is named by its output and its producer's step and
    attempt, so the run's log can say which attempt of which calculation left it incomplete
    (loop proposal, item 14). The step is hashed where it is logged.
    """
    diagnostics = {key: value for key, value in counts.items() if type(value) is int}
    if output_name is None and reader is not None:
        output_name = reader.reference.output_name
    if output_name:
        # ``''`` when no one input is incomplete: the outputs that were not produced say which.
        diagnostics['calculation_input'] = output_name
    if reader is not None:
        producer = reader.reference.producer
        diagnostics.update(
            calculation_step_id=producer.step_id, calculation_attempt_index=producer.attempt_index,
        )
    if outputs_not_produced:
        diagnostics['outputs_not_produced'] = ','.join(sorted(outputs_not_produced))
    if qualifying_inputs:
        # The answer step's own input names, which each read one of the calculations it
        # counted (from 1.0.86). The step decides from them which to leave out on a last
        # attempt, and a plan revision is told them.
        diagnostics['qualifying_inputs'] = tuple(sorted(qualifying_inputs))
    return ResultContractError('result_tabular_calculation_incomplete', rule=rule, diagnostics=diagnostics)


def _lineage_ids(reader):
    return {
        source.get('document_id') for source in reader.lineage_sources()
        if isinstance(source, dict)
    }


def _reached_document_ids(readers, service, plan_producers, required_ids):
    """The documents that reach a step through its inputs, by the saved results' lineage.

    The run-time reading of ``step_input_sources`` (from 1.0.248). A result's own sources are
    only what its step read itself: an agent or action result names none and holds what it was
    given as ``upstream``. Until 1.0.248 only a direct input's own sources were counted, so a
    table read by an agent's input did not reach the answer, though the plan rule had required
    the answer to declare it (run 25, OAGT-04: four attempts, no answer).

    A composed answer read by a step of this plan is not followed (``reach_follows``). Inside an
    earlier turn's result every parent is, as plan time counts every document such a result was
    made from. ``plan_producers`` are the producers of this plan's results, kept ones included.
    Lineage is read only while a required document has not been reached.
    """
    reached, pending = set(), []
    for reader in readers.values():
        reached |= _lineage_ids(reader) - {None, ''}
        # (reader, whether a step of this plan reads it)
        pending.append((reader, True))
    visited = set()
    while pending and not required_ids <= reached:
        reader, read_by_this_plan = pending.pop(0)
        producer = reader.reference.producer
        if read_by_this_plan and not reach_follows(producer.capability_id):
            continue
        for parent in reader.upstream_references():
            key = parent.producer, parent.manifest_sha256, producer in plan_producers
            if key in visited:
                continue
            if len(visited) >= MAX_LINEAGE_RESULTS:
                raise ResultContractError('result_lineage_limit')
            visited.add(key)
            opened = service.open_result(parent, allow_partial=True)
            reached |= _lineage_ids(opened) - {None, ''}
            pending.append((opened, producer in plan_producers))
    return reached


def answer_preparation_refusal(step, readers, error):
    """The observation of an answer step refused for what its inputs are (from 1.0.248).

    What each input reads is the server's own: from the step's binding and, for an input that
    was opened, its saved result. No content and no identity of a run or a person.
    """
    readers = readers if isinstance(readers, dict) else {}
    inputs_read = []
    for name, declared in ((step or {}).get('inputs') or {}).items():
        binding = declared.get('binding') if isinstance(declared, dict) else None
        binding = binding if isinstance(binding, dict) else {}
        read = {'reads': 'earlier_result' if binding.get('existing_result') else 'plan_step'}
        reader = readers.get(name)
        if reader is not None:
            read.update(
                capability_id=reader.reference.producer.capability_id,
                output_name=reader.reference.output_name,
                completeness=reader.completeness.status,
            )
        elif binding.get('output_name'):
            read.update(output_name=binding['output_name'], completeness='not_opened')
        inputs_read.append((name, read))
    requirement = ((step or {}).get('arguments') or {}).get('tabular_requirement')
    facts = {
        'required_document_ids': (requirement or {}).get('document_ids'), 'rule': error.rule,
        **(error.diagnostics if isinstance(error.diagnostics, dict) else {}),
    }
    return answer_preparation_observation(error.code, facts=facts, inputs_read=inputs_read)


def validate_tabular_requirement_readers(step, readers, service, *, plan_producers=frozenset()):
    requirement = (step.get('arguments') or {}).get('tabular_requirement')
    if requirement is None:
        return
    required_ids = set(requirement['document_ids'])
    complete_record_ids = set()
    calculation_records = []
    calculation_outputs = {}
    preparation_readers = []
    input_names = {id(reader): name for name, reader in readers.items()}
    for reader in readers.values():
        source_ids = {
            source.get('document_id') for source in reader.lineage_sources()
            if isinstance(source, dict) and source.get('document_id')
        }
        producer = reader.reference.producer
        if (
            reader.result_kind == 'records-v1'
            and reader.reference.output_name == 'records'
            and reader.completeness.status == 'complete'
            and producer.capability_id in ('tabular_analyze', 'tabular_merge')
        ):
            complete_record_ids.update(source_ids)
            if producer.capability_id == 'tabular_analyze':
                calculation_records.append((reader, source_ids))
        if producer.capability_id == 'tabular_analyze':
            calculation_outputs.setdefault(producer.step_id, set()).add(reader.reference.output_name)
            if (
                reader.reference.output_name == 'context'
                and reader.result_kind == 'structured-v1'
                and reader.completeness.status == 'complete'
            ):
                preparation_readers.append((reader, source_ids))
    covered_ids = _reached_document_ids(readers, service, plan_producers, required_ids)
    if not required_ids <= covered_ids:
        raise ResultContractError('result_tabular_sources_incomplete', diagnostics={
            'covered_document_ids': sorted(covered_ids),
            'document_ids_not_reached': sorted(required_ids - covered_ids),
        })
    if requirement['mode'] == 'overview':
        return
    if requirement['mode'] == 'calculation_answer':
        if (
            requirement.get('version') != 'tabular-calculation-answer-v1'
            or len(preparation_readers) != 1
            or not required_ids <= preparation_readers[0][1]
        ):
            raise ResultContractError('result_tabular_preparation_incomplete', rule='preparation_not_single')
        preparation_reader, preparation_sources = preparation_readers[0]
        if preparation_sources != required_ids:
            raise ResultContractError('result_tabular_preparation_incomplete', rule='preparation_sources_differ')
        preparation = read_complete_input(preparation_reader)
        if (
            type(preparation) is not dict
            or preparation.get('version') != 'tabular-calculation-context-v1'
            or preparation.get('complete') is not True
            or not isinstance(preparation.get('analytical_request_sha256'), str)
            or not re.fullmatch(r'[a-f0-9]{64}', preparation['analytical_request_sha256'])
            or type(preparation.get('datasets')) is not list
            or {
                item.get('document_id') for item in preparation['datasets']
                if isinstance(item, dict)
            } != required_ids
            or any(
                not isinstance(item, dict)
                or not re.fullmatch(r'[a-f0-9]{64}', item.get('content_sha256') or '')
                for item in preparation['datasets']
            )
        ):
            raise ResultContractError('result_tabular_preparation_incomplete', rule='preparation_context_invalid')
        authoritative_sources = []
        for source in preparation.get('source_snapshots') or []:
            if not isinstance(source, dict):
                raise ResultContractError('result_tabular_preparation_incomplete', rule='preparation_snapshots_invalid')
            authoritative_sources.append({
                key: value for key, value in source.items() if key != 'content_sha256'
            })
        if (
            authoritative_sources != analysis_source_snapshot(
                preparation_reader.lineage_sources(),
            )
            or {
                source.get('document_id') for source in authoritative_sources
            } != required_ids
        ):
            raise ResultContractError('result_tabular_preparation_incomplete', rule='preparation_snapshots_differ')
        expected_profile = hashlib.sha256(canonical_bytes({
            'datasets': preparation['datasets'],
            'source_snapshots': preparation.get('source_snapshots'),
            'analytical_request_sha256': preparation['analytical_request_sha256'],
        })).hexdigest()
        if preparation.get('profile_sha256') != expected_profile:
            raise ResultContractError('result_tabular_preparation_incomplete', rule='preparation_profile_differs')
        calculation_readers = [
            reader for reader in readers.values()
            if reader.reference.producer.capability_id == 'tabular_analyze'
            and reader.reference.output_name in {'records', 'lineage', 'coverage'}
        ]
        if not calculation_readers:
            return
        present = [reader.reference.output_name for reader in calculation_readers]
        if set(present) != set(CALCULATION_OUTPUTS):
            raise _calculation_incomplete(
                'calculation_outputs_missing', calculation_readers[0], output_name='',
                outputs_not_produced=set(CALCULATION_OUTPUTS) - set(present),
            )
        if len(calculation_readers) != 3:
            raise _calculation_incomplete(
                'calculation_outputs_repeated', calculation_readers[0], output_name='',
                calculation_input_count=len(calculation_readers),
            )
        producer = calculation_readers[0].reference.producer
        by_name = {reader.reference.output_name: reader for reader in calculation_readers}
        for reader in calculation_readers:
            if reader.reference.producer != producer:
                raise _calculation_incomplete('calculation_producers_differ', reader)
            if reader.completeness.status != 'complete':
                raise _calculation_incomplete('calculation_input_partial', reader)
            if _lineage_ids(reader) != required_ids:
                raise _calculation_incomplete('calculation_sources_differ', reader)
        values = {
            reader.reference.output_name: read_complete_input(reader)
            for reader in calculation_readers
        }
        coverage = values.get('coverage')
        if type(values.get('records')) is not list:
            raise _calculation_incomplete('calculation_records_invalid', by_name['records'])
        if type(values.get('lineage')) is not list:
            raise _calculation_incomplete('calculation_lineage_invalid', by_name['lineage'])
        if len(values['records']) != len(values['lineage']):
            raise _calculation_incomplete('calculation_lineage_count_differs', by_name['lineage'])
        if type(coverage) is not dict or coverage.get('complete') is not True:
            raise _calculation_incomplete('calculation_coverage_incomplete', by_name['coverage'])
        if (coverage.get('operation_spec') or {}).get('version') not in {'tabular-relate-v1', 'tabular-relate-v2'}:
            raise _calculation_incomplete('calculation_operation_unknown', by_name['coverage'])
        if coverage.get('source_snapshots') != preparation.get('source_snapshots'):
            raise _calculation_incomplete('calculation_snapshots_differ', by_name['coverage'])
        if coverage.get('preparation_profile_sha256') != preparation.get('profile_sha256'):
            raise _calculation_incomplete('calculation_profile_differs', by_name['coverage'])
        manifest = service._load_manifest(calculation_readers[0].reference)
        outputs = manifest.get('outputs') or {}
        for name, kind in (('records', 'records-v1'), ('lineage', 'records-v1'), ('coverage', 'structured-v1')):
            if (
                outputs.get(name, {}).get('kind') != kind
                or (outputs.get(name, {}).get('completeness') or {}).get('status') != 'complete'
            ):
                raise _calculation_incomplete('calculation_manifest_incomplete', by_name[name])
        return
    if not required_ids <= complete_record_ids:
        raise ResultContractError('result_tabular_records_incomplete', diagnostics={
            'document_ids_with_complete_records': sorted(complete_record_ids),
            'document_ids_without_complete_records': sorted(required_ids - complete_record_ids),
        })
    if requirement['mode'] == 'complete_records':
        return
    qualifying = [
        (reader, source_ids) for reader, source_ids in calculation_records
        if required_ids <= source_ids
    ]
    if len(qualifying) != 1:
        raise _calculation_incomplete(
            'calculation_not_single', qualifying[0][0] if qualifying else None, output_name='records',
            calculation_input_count=len(qualifying),
            qualifying_inputs=[input_names[id(reader)] for reader, _ids in qualifying],
        )
    reader = qualifying[0][0]
    produced = calculation_outputs.get(reader.reference.producer.step_id, set())
    if not set(CALCULATION_OUTPUTS) <= produced:
        raise _calculation_incomplete(
            'calculation_outputs_missing', reader, output_name='',
            outputs_not_produced=set(CALCULATION_OUTPUTS) - produced,
        )
    manifest = service._load_manifest(reader.reference)
    outputs = manifest.get('outputs') or {}
    for name, kind in (('records', 'records-v1'), ('lineage', 'records-v1'), ('coverage', 'structured-v1')):
        if (
            not isinstance(outputs.get(name), dict)
            or outputs[name].get('kind') != kind
            or (outputs[name].get('completeness') or {}).get('status') != 'complete'
        ):
            raise _calculation_incomplete('calculation_manifest_incomplete', reader, output_name=name)
    coverage_reader = next((
        candidate for candidate in readers.values()
        if candidate.reference.producer == reader.reference.producer
        and candidate.reference.output_name == 'coverage'
    ), None)
    if coverage_reader is None:
        raise _calculation_incomplete('calculation_coverage_missing', reader, output_name='coverage')
    coverage = read_complete_input(coverage_reader)
    if type(coverage) is not dict or coverage.get('complete') is not True:
        raise _calculation_incomplete('calculation_coverage_incomplete', coverage_reader)
    if (coverage.get('operation_spec') or {}).get('version') not in {'tabular-relate-v1', 'tabular-relate-v2'}:
        raise _calculation_incomplete('calculation_operation_unknown', coverage_reader)
    if {
        snapshot.get('document_id')
        for snapshot in coverage.get('source_snapshots') or []
        if isinstance(snapshot, dict) and snapshot.get('document_id')
    } != required_ids:
        raise _calculation_incomplete('calculation_sources_differ', coverage_reader)


def calculation_inputs_left_out(step, readers, error):
    """The inputs an answer step leaves out to answer from its plan's own calculation, or ().

    Read only from ``calculation_not_single`` (from 1.0.86): the step counted more than one
    calculation's complete records of its sources. When exactly one of them is bound to a
    step of this plan and each other is a result an earlier turn kept, the earlier results
    are left out, with every input that reads the same earlier calculation (its lineage and
    coverage). Anything else, such as two calculations of this plan, leaves nothing out.
    The step's inputs say which is which; nothing is read from content.
    """
    diagnostics = getattr(error, 'diagnostics', None)
    if (
        not isinstance(error, ResultContractError)
        or error.code != 'result_tabular_calculation_incomplete'
        or error.rule != 'calculation_not_single'
        or not isinstance(diagnostics, dict)
    ):
        return ()
    qualifying = diagnostics.get('qualifying_inputs')
    if type(qualifying) is not tuple or len(qualifying) < 2:
        return ()
    declared = (step or {}).get('inputs') if isinstance((step or {}).get('inputs'), dict) else {}

    def binding(name):
        value = declared.get(name)
        found = value.get('binding') if isinstance(value, dict) else None
        return found if isinstance(found, dict) else {}

    own = [name for name in qualifying if binding(name).get('step_id')]
    earlier = [name for name in qualifying if binding(name).get('existing_result')]
    if len(own) != 1 or len(own) + len(earlier) != len(qualifying):
        return ()
    producers = {readers[name].reference.producer for name in earlier if name in readers}
    if len(producers) != len(earlier) or readers[own[0]].reference.producer in producers:
        return ()
    return tuple(sorted(
        name for name, reader in readers.items()
        if reader.reference.producer in producers and binding(name).get('existing_result')
    ))


def read_complete_input(reader, *, max_bytes=MAX_VALUE_BYTES):
    """Exhaust the authoritative reader, including its final integrity/access checks."""
    if reader.reference.size_bytes > max_bytes:
        raise ResultContractError('result_requires_streaming')
    kind = reader.result_kind
    if kind in ('text-v1', 'markdown-v1'):
        return reader.read_text(max_bytes=max_bytes)
    if kind in ('structured-v1', 'comparison-v1', IMAGE_ASSET_KIND):
        return reader.read_value(max_bytes=max_bytes)
    values = []
    size = 2
    iterator = reader.iter_records() if kind == 'records-v1' else reader.iter_items()
    for item in iterator:
        size += len(canonical_bytes(item)) + int(bool(values))
        if size > max_bytes:
            raise ResultContractError('result_requires_streaming')
        values.append(item)
    return values


def qualified_calculation_answer_ready(plan, reference, execution_steps):
    """A partial narrative may replace only its one failed prepared calculation's prose."""
    if (
        type(plan) is not dict or not isinstance(reference, ResultRef)
        or not narrative_result_ready(reference) or reference.completeness.status != 'partial'
        or type(execution_steps) is not list
        or NARRATIVE_READY_CHECK not in reference.completeness.checks
    ):
        return False
    final_binding = plan.get('final_response')
    if type(final_binding) is not dict:
        return False
    try:
        final_binding = InputBinding.from_dict(final_binding)
    except ResultContractError:
        return False
    steps = [
        value for value in plan.get('steps') or []
        if type(value) is dict and value.get('enabled', True)
    ]
    by_id = {step.get('step_id'): step for step in steps}
    final_step = by_id.get(final_binding.step_id)
    if (
        final_step is None
        or final_step.get('capability_id') != 'compose'
        or (final_step.get('arguments') or {}).get('tabular_requirement', {}).get('mode')
        != 'calculation_answer'
        or reference.producer.step_id != final_binding.step_id
        or reference.output_name != final_binding.output_name
    ):
        return False
    calculation_step_ids = {
        spec.binding.step_id for spec in step_input_specs(final_step)
        if spec.binding.step_id is not None
        and spec.binding.output_name in {'records', 'lineage', 'coverage'}
        and (by_id.get(spec.binding.step_id, {}).get('arguments') or {}).get('native_operation') == 'relate'
        and (by_id.get(spec.binding.step_id, {}).get('arguments') or {}).get('calculation_mode') == 'prepared-v1'
    }
    if len(calculation_step_ids) != 1:
        return False
    statuses = {
        item.get('step_id'): item.get('status') for item in execution_steps
        if isinstance(item, dict)
    }
    calculation_step_id = next(iter(calculation_step_ids))
    if (
        statuses.get(final_binding.step_id) != 'partial'
        or statuses.get(calculation_step_id) not in {'failed', 'skipped', 'cancelled'}
    ):
        return False
    return all(
        step['step_id'] in {final_binding.step_id, calculation_step_id}
        or statuses.get(step['step_id']) == 'completed'
        for step in steps
    )


# Capabilities whose result is excerpts of documents, kept by retain_document_search_result.
EXCERPT_CAPABILITIES = ('document_search', 'graph_query')


def _search_evidence_citations(reader, prepared):
    """Associate the selected excerpts with locators from their exact producer sidecar."""
    if 'search_results' not in prepared:
        # Older bounded envelopes did not retain the hit-to-excerpt association.
        return []
    hits = prepared['search_results']
    citations = prepared['citations']
    if type(hits) is not list or len(hits) != len(citations):
        raise ResultContractError('result_citations_invalid')
    evidence = read_complete_input(reader)
    if len(evidence) != len(hits):
        raise ResultContractError('result_citations_invalid')
    associated = []
    for index, (excerpt, hit, citation) in enumerate(zip(evidence, hits, citations)):
        if (
            type(hit) is not dict or type(citation) is not dict
            or excerpt['evidence_id'] != f'excerpt-{index}'
            or excerpt['source']['document_id'] != hit.get('document_id')
            or excerpt['text'] != hit.get('chunk_text')
            or citation.get('document_id') != hit.get('document_id')
            or citation.get('citation_id') != (hit.get('id') or hit.get('chunk_id'))
            or any(
                citation.get(field) != hit.get(field)
                for field in ('page_number', 'chunk_sequence')
            )
        ):
            raise ResultContractError('result_citations_invalid')
        associated.append({**citation, 'evidence_id': excerpt['evidence_id']})
    return associated


# Capabilities that read their sources themselves, so their own completeness says what was read.
_SOURCE_READING_CAPABILITIES = frozenset({
    'tabular_analyze', 'tabular_inspect', 'document_analyze', 'document_compare', CAPABILITY_ACTION_INVOKE,
})


def _name_unnamed_sources(context, status):
    """Give a listed source the file name its run already holds for it (from 0.261.549).

    Only a citation named a source, so a table read by a calculation was listed as
    "Selected source 2". The names are the run's own: its source manifest and its labels.
    """
    if not isinstance(status, dict):
        return
    names = {}
    for attribute in ('execution_manifest', 'source_manifest'):
        for item in getattr(context, attribute, None) or ():
            name = (item.get('file_name') or item.get('display_name')) if isinstance(item, dict) else None
            if isinstance(name, str) and name.strip() and isinstance(item.get('document_id'), str):
                names.setdefault(item['document_id'], name.strip())
    labels = (getattr(context, 'seeds', None) or {}).get('document_labels')
    for document_id, label in (labels.items() if isinstance(labels, dict) else ()):
        if isinstance(label, str) and label.strip():
            names.setdefault(document_id, label.strip())
    for row in status.get('sources') or ():
        if (
            isinstance(row, dict) and str(row.get('name') or '').startswith('Selected source ')
            and row.get('document_id') in names
        ):
            row['name'] = names[row['document_id']][:160]


def read_result_document_citations(context, reference, *, evidence_status_out=None):
    """Project document provenance from the exact final result, never ambient work."""
    service = require_result_service(context)
    with service.read_operation():
        citations = _read_result_document_citations(service, reference, evidence_status_out=evidence_status_out)
    if evidence_status_out is not None:
        _name_unnamed_sources(context, evidence_status_out.get('value'))
    if is_debug_enabled():
        producer = reference.producer
        consumer = workflow_log_context(run_id=getattr(context, 'run_id', None))
        log_event('[ORCHESTRATION_EXECUTOR] Retained document citation projection verified.', extra={
            **workflow_log_context(
                conversation_id=producer.conversation_id, run_id=producer.run_id, step_id=producer.step_id,
            ),
            **({'consumer_run_id_hash': consumer['run_id_hash']} if consumer else {}),
            'stage': 'retained_citation_projection', 'capability_id': producer.capability_id,
            'citation_count': len(citations),
            'located_citation_count': sum(
                bool(citation.get('citation_id')) and citation.get('location_value', citation.get('page_number'))
                not in (None, '') for citation in citations
            ),
        })
    return citations


def read_result_evidence_status(context, reference):
    """Read returned Search evidence from the answer's verified lineage, not ambient work."""
    service = require_result_service(context)
    outcome = {}
    with service.read_operation():
        _read_result_document_citations(service, reference, evidence_status_out=outcome)
    _name_unnamed_sources(context, outcome.get("value"))
    return outcome.get("value")


def read_result_source_coverage(context, reference):
    """Project bounded source/page coverage from the exact producer manifest when available."""
    service = require_result_service(context)
    producer = getattr(reference, 'producer', None)
    capability_id = getattr(producer, 'capability_id', None)
    if capability_id not in (*EXCERPT_CAPABILITIES, 'document_analyze', 'document_compare'):
        return None
    if getattr(reference, 'output_name', None) in ('prepared', 'coverage'):
        return None
    try:
        manifest = service._load_manifest(reference)
        if manifest.get('producer') != producer.to_dict():
            return None
        if capability_id in EXCERPT_CAPABILITIES:
            descriptor = (manifest.get('outputs') or {}).get('prepared')
            if descriptor is None:
                return None
            prepared_reader = service.open_result(
                _reference(producer, 'prepared', descriptor, reference.manifest_sha256),
                allow_partial=True, require_current_sources=True,
            )
            prepared = read_complete_input(prepared_reader)
            if type(prepared) is dict and type(prepared.get('coverage')) is dict:
                return deepcopy(prepared['coverage'])
        elif capability_id in ('document_analyze', 'document_compare'):
            descriptor = (manifest.get('outputs') or {}).get('coverage')
            if descriptor is None:
                return None
            coverage_reader = service.open_result(
                _reference(producer, 'coverage', descriptor, reference.manifest_sha256),
                allow_partial=True, require_current_sources=True,
            )
            coverage_payload = read_complete_input(coverage_reader)
            if type(coverage_payload) is dict:
                summary = {}
                if type(coverage_payload.get('coverage')) is dict:
                    raw_cov = coverage_payload['coverage']
                    summary['coverage'] = {
                        key: deepcopy(raw_cov[key])
                        for key in (
                            'document_count', 'total_windows', 'processed_windows', 'failed_windows',
                            'total_chunks', 'processed_chunks', 'window_unit',
                            'assigned_sources', 'completed_sources', 'assigned_work_units', 'completed_work_units',
                        )
                        if key in raw_cov
                    }
                    if isinstance(raw_cov.get('documents'), list):
                        summary['documents'] = [
                            {
                                key: doc.get(key)
                                for key in (
                                    'document_id', 'file_name', 'document_name', 'total_pages',
                                    'total_windows', 'processed_windows', 'total_chunks', 'processed_chunks', 'status',
                                )
                                if isinstance(doc, dict) and doc.get(key) is not None
                            }
                            for doc in raw_cov['documents'] if isinstance(doc, dict)
                        ]
                if type(coverage_payload.get('validation')) is dict:
                    val_cov = coverage_payload['validation'].get('coverage')
                    if type(val_cov) is dict and 'coverage' not in summary:
                        summary['coverage'] = {
                            key: deepcopy(val_cov[key])
                            for key in (
                                'assigned_sources', 'completed_sources',
                                'assigned_work_units', 'completed_work_units', 'failed_work_units',
                            )
                            if key in val_cov
                        }
                if isinstance(coverage_payload.get('sources'), list):
                    summary['sources'] = [
                        {
                            key: src.get(key)
                            for key in ('document_id', 'file_name', 'scope')
                            if isinstance(src, dict) and src.get(key) is not None
                        }
                        for src in coverage_payload['sources'] if isinstance(src, dict)
                    ]
                return summary or None
    except Exception:
        return None
    return None


def _native_inventory_evidence_state(prepared, document_id):
    """An inspected empty inventory is evidence of absence, not missing excerpts."""
    coverage = prepared.get('coverage')
    inventories = coverage.get('native_inspection') if type(coverage) is dict else None
    if type(inventories) is not list:
        return 'unknown'
    matches = [
        item for item in inventories
        if type(item) is dict and item.get('document_id') == document_id
    ]
    if len(matches) != 1:
        return 'unknown'
    inventory = matches[0]
    if inventory.get('execution_mode') != 'native_inspection' or inventory.get('section') != 'comments':
        return 'unknown'
    total, returned = inventory.get('total_records'), inventory.get('returned_records')
    if type(total) is not int or type(returned) is not int or not 0 <= returned <= total:
        return 'unknown'
    flags = ('partial', 'has_more', 'limit_reached')
    if returned < total or any(inventory.get(flag) is True for flag in flags):
        return 'partial'
    if inventory.get('inventory_complete') is True and all(inventory.get(flag) is False for flag in flags):
        return 'complete'
    return 'unknown'


def _read_result_document_citations(service, reference, *, evidence_status_out=None):
    root = service.open_result(reference, allow_partial=True, require_current_sources=True)
    if root.metadata()['source_count'] == 0:
        return []
    sources, citations, visited, expanded = {}, {}, set(), set()
    coverage_values = {}
    search_counts, source_names, source_outcomes = {}, {}, {}
    citation_fields = (
        'citation_id', 'chunk_id', 'file_name', 'title', 'page_number', 'chunk_sequence',
        'sheet_name', 'location_label', 'location_value', 'classification', 'document_classification', 'score',
        'evidence_id',
        'annotation_id', 'evidence_kind', 'cell', 'sheet',
    )

    def source_key(source):
        return source['scope'], source['scope_id'], source['document_id']

    def project(source, citation=None):
        value = {
            key: deepcopy(citation[key]) for key in citation_fields
            if citation is not None and key in citation
        }
        value.update({
            'source_type': 'document', 'document_id': source['document_id'],
            'scope': {'type': source['scope'], 'id': source['scope_id']},
            'group_id': source['scope_id'] if source['scope'] == 'group' else None,
            'public_workspace_id': source['scope_id'] if source['scope'] == 'public' else None,
        })
        return value

    def visit(current):
        if current in visited:
            return
        visited.add(current)
        reader = service.open_result(current, allow_partial=True, require_current_sources=True)
        producer = current.producer
        # Reuse only this operation's verified manifest, still checking each output descriptor.
        manifest = service._load_manifest(current)
        reader.recheck()
        if manifest['producer'] != producer.to_dict():
            raise ResultContractError('result_reference_mismatch')
        lineage = manifest['lineage']
        key = producer, current.manifest_sha256
        if key not in expanded:
            expanded.add(key)
            if len(expanded) > MAX_LINEAGE_RESULTS:
                raise ResultContractError('result_lineage_limit')
            for source in lineage['sources']:
                sources.setdefault(source_key(source), source)
            for parent in lineage['upstream']:
                visit(ResultRef.from_dict(parent))
        retained_citations = []
        native_reference = None
        producer_counts = {}
        if (
            producer.capability_id in EXCERPT_CAPABILITIES
            and (current.output_name, current.kind) in (
                ('prepared', 'structured-v1'), ('evidence', 'evidence-set-v1'),
            )
        ):
            descriptor = manifest['outputs'].get('prepared')
            if descriptor is not None:
                # Like native coverage, this sidecar belongs to the selected producer
                # and digest, not an undeclared sibling task or a newer search result.
                prepared_reader = reader if current.output_name == 'prepared' else service.open_result(
                    _reference(producer, 'prepared', descriptor, current.manifest_sha256),
                    allow_partial=True, require_current_sources=True,
                )
                prepared = read_complete_input(prepared_reader)
                if (
                    prepared_reader.result_kind != 'structured-v1'
                    or type(prepared) is not dict
                    or prepared.get('version') != 'orchestration-gathered-content-v1'
                    or prepared.get('capability_id') != producer.capability_id
                    or prepared.get('content_scope') not in (
                        'returned_excerpts', 'native_excel_annotations', 'native_document_annotations',
                    )
                    or type(prepared.get('citations')) is not list
                ):
                    raise ResultContractError('result_citations_invalid')
                retained_citations = (
                    _search_evidence_citations(reader, prepared)
                    if current.output_name == 'evidence' else prepared['citations']
                )
                if prepared['content_scope'] in ('native_excel_annotations', 'native_document_annotations'):
                    native_reference = prepared_reader.reference.to_dict()
                for source in lineage['sources']:
                    identity = source_key(source)
                    search_counts.setdefault(identity, set())
                    producer_counts[identity] = set()
        elif producer.capability_id == CAPABILITY_ACTION_INVOKE and lineage['sources']:
            prepared = read_complete_input(reader)
            if (
                current.output_name != 'prepared' or current.kind != 'structured-v1'
                or type(prepared) is not dict
                or prepared.get('version') != 'orchestration-gathered-content-v1'
                or prepared.get('capability_id') != CAPABILITY_ACTION_INVOKE
                or type(prepared.get('citations')) is not list
            ):
                raise ResultContractError('result_citations_invalid')
            # The tool citation adapter reads config defaults; keep it out of bootstrap.
            from functions_agent_document_citations import build_document_citations_from_agent_citations

            retained_citations = build_document_citations_from_agent_citations(prepared['citations'])
        elif producer.capability_id in ('document_analyze', 'document_compare'):
            # Coverage is this producer's citation sidecar, not an implicit input from
            # another task. Reopen the exact committed digest, including after recovery.
            descriptor = manifest['outputs'].get('coverage')
            if descriptor is not None:
                if key not in coverage_values:
                    coverage_reader = service.open_result(
                        _reference(producer, 'coverage', descriptor, current.manifest_sha256),
                        allow_partial=True, require_current_sources=True,
                    )
                    coverage_values[key] = read_complete_input(coverage_reader)
                coverage = coverage_values[key]
                if type(coverage) is not dict or type(coverage.get('citations', [])) is not list:
                    raise ResultContractError('result_citations_invalid')
                retained_citations = coverage.get('citations', [])
        if producer.capability_id in _SOURCE_READING_CAPABILITIES:
            # A step that reads its sources itself (a calculation over whole tables, an
            # analysis, a native read) states what it read by its own completeness (from
            # 0.261.549). Only a search reported a state before, so an answer that searched
            # one file and calculated over another was labelled partial evidence.
            read_state = 'complete' if current.completeness.status == 'complete' else 'partial'
            for source in lineage['sources']:
                source_outcomes.setdefault(source_key(source), {})[key] = read_state
        for citation in retained_citations:
            if type(citation) is not dict or citation.get('source_type') not in (None, 'document'):
                raise ResultContractError('result_citations_invalid')
            matches = [
                source for source in lineage['sources']
                if source['document_id'] == citation.get('document_id')
                and (not citation.get('group_id') or (
                    source['scope'] == 'group' and source['scope_id'] == citation['group_id']
                ))
                and (not citation.get('public_workspace_id') or (
                    source['scope'] == 'public' and source['scope_id'] == citation['public_workspace_id']
                ))
            ]
            if len(matches) != 1:
                raise ResultContractError('result_citation_source_invalid')
            projected = project(matches[0], citation)
            if native_reference is not None:
                projected.update({
                    'native_evidence': deepcopy(native_reference),
                    'source_version': matches[0]['source_version'],
                    'source_revision': matches[0].get('source_revision'),
                })
            identity_key = source_key(matches[0])
            if isinstance(citation.get('file_name'), str) and citation['file_name'].strip():
                source_names[identity_key] = citation['file_name'].strip()
            if (
                producer.capability_id in EXCERPT_CAPABILITIES and identity_key in search_counts
                and citation.get('evidence_kind') != 'native_annotation_coverage'
            ):
                evidence_key = (
                    producer, current.manifest_sha256,
                    canonical_digest({name: value for name, value in projected.items() if name != 'evidence_id'}),
                )
                search_counts[identity_key].add(evidence_key)
                producer_counts[identity_key].add(evidence_key)
            identity = {key: value for key, value in projected.items() if key != 'evidence_id'}
            citations.setdefault(source_key(matches[0]), {}).setdefault(
                canonical_digest(identity), projected,
            )
        for identity, counts in producer_counts.items():
            state = _native_inventory_evidence_state(prepared, identity[2]) if native_reference is not None else (
                'complete' if counts else 'missing'
            )
            source_outcomes.setdefault(identity, {})[key] = state
        reader.recheck()

    visit(reference)
    projected = []
    for key, source in sources.items():
        projected.extend(citations[key].values() if key in citations else [project(source)])
    if len(canonical_bytes(projected)) > MAX_DESCRIPTOR_BYTES:
        # More citations than one answer's list holds. Before 0.261.540 this refused the
        # whole step, and the next attempt met the same list (run 10, FDA-05: four attempts).
        # The list is now filled one citation per source in turn, in the order they were
        # kept, so every source stays cited; how many are left out is logged and counted.
        total = len(projected)
        queues = [
            list(citations[key].values()) if key in citations else [project(source)]
            for key, source in sources.items()
        ]
        projected, used, depth = [], 2, 0
        while any(depth < len(queue) for queue in queues):
            for queue in queues:
                if depth < len(queue):
                    size = len(canonical_bytes(queue[depth])) + 1
                    if used + size <= MAX_DESCRIPTOR_BYTES:
                        projected.append(queue[depth])
                        used += size
            depth += 1
        if len(projected) < len(queues):
            raise ResultContractError('result_citations_too_large')
        log_event(
            '[ORCHESTRATION_RESULTS] An answer cites more passages than its citation list holds.',
            level=logging.WARNING,
            extra={
                'stage': 'result_citations', 'citation_count': total,
                'listed_citation_count': len(projected),
                'citations_not_listed_count': total - len(projected),
                'source_count': len(queues), 'limit_bytes': MAX_DESCRIPTOR_BYTES,
            },
        )
    root.recheck()
    if evidence_status_out is not None:
        rows = []
        for index, (identity, source) in enumerate(sources.items(), start=1):
            count = len(search_counts[identity]) if identity in search_counts else None
            outcome = evidence_status_from_sources([
                {'state': state} for state in source_outcomes.get(identity, {}).values()
            ])
            row = {
                "name": str(source_names.get(identity) or source.get("file_name") or f"Selected source {index}")[:160],
                "document_id": source["document_id"],
                "state": outcome["state"] if outcome is not None else "unknown",
            }
            if count is not None:
                row["evidence_count"] = count
            rows.append(row)
        status = evidence_status_from_sources(rows, partial=root.completeness.status == 'partial')
        known = [row for row in rows if row["state"] != "unknown"]
        if status is not None and known and len(known) != len(rows):
            # A source no step reported on is listed as unknown; it does not make the
            # evidence that was returned partial. The sources an answer did not use are
            # stated by the selected-sources note.
            status["state"] = evidence_status_from_sources(
                known, partial=root.completeness.status == 'partial',
            )["state"]
            status["suggestions"] = list(STATUS_SUGGESTIONS.get(status["state"], ()))
        evidence_status_out["value"] = status
    return projected


def read_native_citation_evidence(service, reference, *, citation_id, document_id):
    """Resolve an exact committed annotation, with current source access and version.

    Unlike ordinary retained-result inspection, a source citation also authorizes the
    document it offers to preview. Never search a current inventory by location or decode
    a document identity from the synthetic citation ID.
    """
    if (
        type(reference) is not ResultRef or reference.producer.capability_id != 'document_search'
        or reference.output_name != 'prepared' or reference.kind != 'structured-v1'
    ):
        raise ResultContractError('native_citation_reference_invalid')
    reader = service.open_result(reference, allow_partial=True, require_current_sources=True)
    prepared = read_complete_input(reader)
    if (
        type(prepared) is not dict or prepared.get('content_scope') not in (
            'native_excel_annotations', 'native_document_annotations',
        )
        or type(prepared.get('citations')) is not list or type(prepared.get('search_results')) is not list
    ):
        raise ResultContractError('native_citation_reference_invalid')
    citations = [
        item for item in prepared['citations']
        if type(item) is dict and item.get('citation_id') == citation_id and item.get('document_id') == document_id
    ]
    hits = [
        item for item in prepared['search_results']
        if type(item) is dict and item.get('id') == citation_id and item.get('document_id') == document_id
    ]
    manifest = service._load_manifest(reference)
    sources = [item for item in manifest['lineage']['sources'] if item['document_id'] == document_id]
    if len(citations) != 1 or len(hits) != 1 or len(sources) != 1:
        raise ResultUnavailableError('native_citation_unavailable')
    service.access.authorize_input_sources(sources, require_snapshot=True)
    try:
        value = json.loads(hits[0]['chunk_text'])
    except (KeyError, TypeError, ValueError):
        raise ResultContractError('native_citation_evidence_invalid') from None
    if type(value) is not dict:
        raise ResultContractError('native_citation_evidence_invalid')
    annotation = value.get('excel_annotation')
    word_annotation = value.get('word_annotation')
    coverage = value.get('native_coverage')
    if type(annotation) is dict:
        citation = citations[0]
        if any(citation.get(field) != annotation.get(record_field) for field, record_field in (
            ('annotation_id', 'id'), ('sheet', 'sheet'), ('cell', 'cell'),
        )):
            raise ResultContractError('native_citation_evidence_invalid')
        response = {'native_annotation': deepcopy(annotation), 'cited_text': annotation.get('text') or ''}
    elif type(word_annotation) is dict:
        if (
            citations[0].get('annotation_id') != word_annotation.get('id')
            or citations[0].get('evidence_kind') != 'native_word_annotation'
        ):
            raise ResultContractError('native_citation_evidence_invalid')
        response = {'native_annotation': deepcopy(word_annotation), 'cited_text': word_annotation.get('text') or ''}
    elif type(coverage) is dict:
        response = {'native_coverage': deepcopy(coverage), 'cited_text': ''}
    else:
        raise ResultContractError('native_citation_evidence_invalid')
    reader.recheck()
    service.access.authorize_input_sources(sources, require_snapshot=True)
    return {
        **response, 'citation_id': citation_id, 'document_id': document_id,
        'file_name': hits[0].get('file_name') or '', 'source_version': sources[0]['source_version'],
        'evidence_kind': (
            'native_word_annotation' if type(word_annotation) is dict
            else 'native_excel_annotation' if type(annotation) is dict else 'native_annotation_coverage'
        ),
    }


def _authorize_task_result(step, context, task, *, reused=False):
    if type(task) is not TaskResult:
        raise ResultContractError('result_contract_invalid')
    capability = get_capability(step['capability_id'], contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION)
    expected = context.result_producer(step)
    if task.role != capability['role'] or (not reused and task.producer != expected):
        raise ResultContractError('result_producer_mismatch')
    if reused and any(
        getattr(task.producer, field) != getattr(expected, field)
        for field in ('user_id', 'conversation_id', 'step_id', 'capability_id', 'contract_version')
    ):
        raise ResultContractError('result_producer_mismatch')
    if reused and (task.producer.run_id, task.producer.attempt_index) != (expected.run_id, expected.attempt_index):
        if any(context.result_aliases.get(reuse_alias(reference)) != reference for reference in task.outputs):
            raise ResultContractError('result_attempt_mismatch')
    service = require_result_service(context)
    service.access.authorize_producer(task.producer)
    return capability, service


def _allowed_task_outputs(step, capability):
    if capability['id'] == 'compose':
        # An answer step that read a native inspection also keeps its evidence records, under a
        # name and kind the server fixes, whether or not the plan declares them (from 1.0.180).
        return {
            **{output['name']: output['kind'] for output in step['outputs']},
            NATIVE_EVIDENCE_OUTPUT: NATIVE_EVIDENCE_KIND,
        }
    required, optional = get_capability_result_outputs(capability, step.get('arguments') or {})
    return {**required, **optional}


def validate_task_diagnostics(step, context, task):
    """Authorize a failed descriptor without treating its references as readable results."""
    capability, _ = _authorize_task_result(step, context, task)
    if task.status != 'failed':
        raise ResultContractError('result_contract_invalid')
    allowed = _allowed_task_outputs(step, capability)
    if any(allowed.get(reference.output_name) != reference.kind for reference in task.outputs):
        raise ResultContractError('result_output_missing')
    return task


def validate_task_outputs(step, context, task, *, reused=False):
    capability, service = _authorize_task_result(step, context, task, reused=reused)
    if task.status in ('complete', 'partial'):
        declared = {output['name']: output['kind'] for output in step['outputs']}
        actual = {reference.output_name: reference.kind for reference in task.outputs}
        allowed = _allowed_task_outputs(step, capability)
        if any(actual.get(name) != kind for name, kind in declared.items()) or any(
            allowed.get(name) != kind for name, kind in actual.items()
        ):
            # Which named output is at fault. Output names and kinds are fixed by the capability
            # contract, never by content, so they are safe to record.
            log_event('[ORCHESTRATION_EXECUTOR] Step outputs do not match the plan.', extra={
                **workflow_log_context(
                    run_id=getattr(context, 'run_id', None),
                    conversation_id=getattr(context, 'conversation_id', None),
                    step_id=step.get('step_id'),
                ),
                'stage': 'task_output_validation', 'capability_id': step.get('capability_id'),
                'task_status': task.status, 'reused': bool(reused),
                'declared_outputs': ','.join(sorted(declared)),
                'produced_outputs': ','.join(sorted(actual)),
                'outputs_not_produced': ','.join(sorted(name for name in declared if name not in actual)),
                'outputs_of_another_kind': ','.join(sorted(
                    name for name, kind in declared.items() if name in actual and actual[name] != kind
                )),
                'outputs_not_allowed': ','.join(sorted(
                    name for name, kind in actual.items() if allowed.get(name) != kind
                )),
            }, level=logging.WARNING)
            raise ResultContractError('result_output_missing')
        for reference in task.outputs:
            service.open_result(
                reference, allow_partial=task.status == 'partial', require_current_sources=True,
            ).recheck()
    elif task.status != 'pending' or task.outputs:
        raise ResultContractError('result_not_ready')
    return task


def encode_step_result(result, *, retained_only=False):
    encoded = deepcopy(result)
    task = encoded.get('task_result')
    if task is not None:
        if type(task) is not TaskResult:
            raise ResultContractError('result_contract_invalid')
        encoded['task_result'] = task.to_dict()
    if retained_only:
        for key in ('evidence', 'notes', 'citations'):
            encoded[key] = []
        encoded.pop('message', None)
    return encoded


def decode_step_result(result):
    decoded = deepcopy(result)
    if 'task_result' in decoded:
        decoded['task_result'] = TaskResult.from_dict(decoded['task_result'])
    return decoded


def _complete(count, limitations=(), *, partial=False):
    return Completeness(
        'partial' if partial else 'complete', count, count,
        Coverage(None if partial else 1, 0 if partial else 1, 'work_units'),
        'partial' if partial else 'valid', ('retained_adapter_output',), tuple(limitations),
    )


def retain_document_search_result(
    step, context, results, *, source_manifest, citations, search_scope, capability_id='document_search', graph=None,
    request_coverage=None,
):
    """Commit returned hits before any presentation envelope can shorten them.

    A graph query returns the same hits with the graph elements that cite them; ``graph`` is
    kept beside them in the prepared output.

    Completion covers the returned response and its discovered identities, not every
    match in an index or the complete contents of the discovered documents.
    """
    service = require_result_service(context)
    sources = analysis_source_snapshot(source_manifest)
    by_id = {source['document_id']: source for source in sources}
    if (
        len(by_id) != len(sources)
        or any(source.get('authorization_status') != 'authorized' for source in source_manifest)
        or set(by_id) != {hit.get('document_id') for hit in results}
    ):
        raise ResultUnavailableError('result_source_unavailable')
    prior = {source['document_id']: source for source in context.execution_manifest}
    for source in sources:
        original = prior.get(source['document_id'])
        if original and any(
            original.get(key) != source.get(key)
            for key in ('scope', 'scope_id', 'source_version', 'source_revision', 'content_sha256')
        ):
            raise ResultUnavailableError('result_source_snapshot_changed')
    limitations = (
        'Complete only for the returned search response and its discovered source identities.',
        'Top-N retrieval is not exhaustive corpus discovery or whole-document coverage.',
    )
    native_coverage = search_scope.get('native_inspection')
    partial = bool(native_coverage and any(item.get('partial') for item in native_coverage))
    if native_coverage:
        limitations = (
            'Native annotation evidence contains saved document records, not inferred or recalculated data.',
            'Reviewer feedback is distinct from document text or a saved cell value; missing metadata must not be inferred.',
        )
        if partial:
            limitations += ('The native annotation inventory is partial; remaining records were not inspected.',)
    retained, grouped = [], {}
    for index, hit in enumerate(results):
        if type(hit) is not dict or type(hit.get('chunk_text')) is not str:
            raise ResultContractError('result_evidence_invalid')
        source = by_id[hit['document_id']]
        retained.append({'evidence_id': f'excerpt-{index}', 'source': source, 'text': hit['chunk_text']})
        grouped.setdefault(hit['document_id'], []).append({
            key: deepcopy(hit.get(key)) for key in ('chunk_text', 'page_number', 'chunk_sequence', 'score')
        })
    returned_pages = []
    seen_pages = set()
    for hit in results:
        page_num = hit.get('page_number') if type(hit) is dict else None
        if page_num is not None and page_num != '' and not isinstance(page_num, bool) and page_num not in seen_pages:
            seen_pages.add(page_num)
            returned_pages.append(page_num)
    prepared = {
        'version': 'orchestration-gathered-content-v1', 'capability_id': capability_id,
        'content_scope': 'returned_excerpts',
        'evidence': [
            {'document_id': document_id, 'status': 'completed', 'evidence': hits}
            for document_id, hits in grouped.items()
        ],
        'notes': [], 'citations': deepcopy(citations), 'limitations': list(limitations),
        'search_results': deepcopy(results),
        'search_scope': deepcopy(search_scope),
        'coverage': {
            'returned_excerpt_count': len(results), 'discovered_source_count': len(sources),
            'returned_page_count': len(returned_pages),
            'pages_in_returned_excerpts': returned_pages,
            'whole_document_coverage': False, 'exhaustive_corpus_coverage': False,
        },
    }
    if graph is not None:
        prepared['graph'] = deepcopy(graph)
    if request_coverage:
        # What the search covered (functions_call_outcomes, from 1.0.414).
        prepared['request_coverage'] = deepcopy(request_coverage)
    if native_coverage:
        prepared['content_scope'] = (
            'native_excel_annotations' if all(
                item.get('format') in (None, 'xlsx', 'xlsm', 'xls') for item in native_coverage
            ) else 'native_document_annotations'
        )
        prepared['coverage']['native_inspection'] = deepcopy(native_coverage)
    return service.persist_task_result(
        producer=context.result_producer(step), role='gather', status='partial' if partial else 'complete',
        outputs=[
            NamedOutput('evidence', 'evidence-set-v1', retained, Completeness(
                'partial' if partial else 'complete', len(retained), len(retained),
                Coverage(len(retained), len(retained), 'items'),
                'partial' if partial else 'valid', ('lossless_search_response',), limitations,
            )),
            NamedOutput('sources', 'source-set-v1', sources, Completeness(
                'complete', len(sources), len(sources), Coverage(len(sources), len(sources), 'sources'),
                'valid', ('authorized_discovered_source_identities',), limitations,
            )),
            NamedOutput('prepared', 'structured-v1', prepared, _complete(1, limitations, partial=partial)),
        ],
        sources=sources, origin='grounded' if sources else 'generated',
        guard_token=context.result_guard_token_for_step(step['step_id']),
        input_fingerprint=context.result_input_fingerprint_for_step(step['step_id']),
    )


def source_selection_provenance(context):
    """Keep a search-selected Analyze scoped to those sources, not an entire corpus."""
    reader = getattr(context, 'source_selection_reader', None)
    if reader is None:
        return (), ()
    if reader.result_kind != 'source-set-v1':
        raise ResultContractError('result_input_kind_mismatch')
    reader.completeness.require_readable()
    reader.recheck()
    return (reader.reference,), reader.completeness.limitations


def retain_step_statement(step, context, notes):
    """Retain what the server itself says of a gather step that called nothing (from 1.0.268).

    It names no document and no external source. The results the step read stay its lineage.
    """
    service = require_result_service(context)
    readers = getattr(context, 'integration_input_readers', None) or {}
    for reader in readers.values():
        reader.recheck()
    limitations = ['The server wrote this. The step called no function.']
    prepared = {
        'version': 'orchestration-gathered-content-v1', 'capability_id': step['capability_id'],
        'content_scope': 'reported_external_content', 'evidence': [], 'notes': list(notes), 'citations': [],
        'limitations': limitations,
    }
    upstream = tuple(dict.fromkeys(reader.reference for reader in readers.values()))
    return service.persist_task_result(
        producer=context.result_producer(step), role='gather', status='complete',
        outputs=[NamedOutput('prepared', 'structured-v1', prepared, _complete(1, limitations))],
        sources=[], origin='grounded' if upstream else 'generated',
        # The step may read an input that is only partly complete, as its plan allowed.
        allow_partial_inputs=bool(upstream),
        guard_token=context.result_guard_token_for_step(step['step_id']),
        input_fingerprint=context.result_input_fingerprint_for_step(step['step_id']),
        upstream=upstream,
    )


def retain_gather_result(step, context, result, *, source_manifest):
    """Retain exact returned excerpts/notes, never relabel them whole-document data."""
    if type(result) is not dict or result.get('status') not in ('completed', 'partial'):
        raise ResultContractError('result_not_ready')
    service = require_result_service(context)
    capability_id = step['capability_id']
    sources = analysis_source_snapshot(source_manifest)
    producer = context.result_producer(step)
    trace = workflow_log_context(
        conversation_id=producer.conversation_id, turn_id=getattr(context, 'turn_id', None),
        run_id=producer.run_id, step_id=producer.step_id,
    )
    if is_debug_enabled():
        log_event('[ORCHESTRATION_EXECUTOR] Gather retention started.', extra={
            **trace, 'stage': 'gather_retention', 'capability_id': capability_id,
            'workspace_source_count': len(sources),
            'document_binding_declared': 'document_ids' in (step.get('arguments') or {}),
        })
    evidence = deepcopy(result.get('evidence') or [])
    citations = deepcopy(result.get('citations') or [])
    notes = deepcopy(result.get('notes') or [])
    partial = result.get('status') == 'partial' or any(
        entry.get('status') != 'completed'
        or (entry.get('coverage') or {}).get('evidence_envelope_truncated')
        or (entry.get('coverage') or {}).get('coverage_truncated')
        for entry in evidence
    )
    limitations = [
        'These are the returned search excerpts or integration findings, not whole-source coverage.',
    ]
    if partial:
        limitations.append('The producing service returned a bounded or incomplete evidence subset.')
    prepared = {
        'version': 'orchestration-gathered-content-v1',
        'capability_id': capability_id,
        'content_scope': 'returned_excerpts' if capability_id == 'document_search' else 'reported_external_content',
        'evidence': evidence, 'notes': notes, 'citations': citations,
        'limitations': limitations,
    }
    if result.get('operation_receipts'):
        prepared['operation_receipts'] = deepcopy(result['operation_receipts'])
    if isinstance(result.get('request_coverage'), dict):
        # What each search or call covered, kept with what it returned (from 1.0.414): an empty
        # result says whether its source was asked, and a later turn's answer reads the same.
        prepared['request_coverage'] = deepcopy(result['request_coverage'])
    readers = getattr(context, 'integration_input_readers', {})
    for reader in readers.values():
        reader.recheck()
    outputs = []
    external_sources = ()
    if capability_id == 'document_search':
        by_id = {source['document_id']: source for source in sources}
        retained = []
        for envelope_index, envelope in enumerate(evidence):
            source = by_id.get(envelope.get('document_id'))
            if source is None:
                raise ResultContractError('result_source_not_in_lineage')
            for item_index, item in enumerate(envelope.get('evidence') or []):
                if type(item) is not dict or type(item.get('chunk_text')) is not str:
                    raise ResultContractError('result_evidence_invalid')
                retained.append({
                    'evidence_id': f'excerpt-{envelope_index}-{item_index}',
                    'source': source, 'text': item['chunk_text'],
                })
        outputs.extend((
            NamedOutput('evidence', 'evidence-set-v1', retained, _complete(len(retained), limitations, partial=partial)),
            NamedOutput('sources', 'source-set-v1', sources, _complete(len(sources), limitations, partial=partial)),
        ))
    else:
        admission = getattr(context, 'external_source_admission', None)
        arguments = step.get('arguments') or {}
        bound_action = (
            capability_id == CAPABILITY_ACTION_INVOKE
            and bool(arguments.get('document_ids'))
            and arguments['document_ids'] == [source['document_id'] for source in sources]
            and all(source.get('scope') in ('personal', 'group', 'public') for source in sources)
            and any(
                action.get('action_ref') == arguments.get('action_ref') and is_document_search_action(action)
                for action in (getattr(context, 'action_catalog', None) or ()) if isinstance(action, dict)
            )
        )
        if (
            ((sources or (capability_id == CAPABILITY_ACTION_INVOKE and 'document_ids' in arguments))
             and not bound_action)
            or not callable(admission)
            or not callable(service.access.external_source_authorizer)
        ):
            raise ResultContractError('result_external_lineage_unsupported')
        admitted = admission(producer=context.result_producer(step), prepared=deepcopy(prepared))
        if type(admitted) is not dict or not admitted:
            raise ResultContractError('result_external_catalog_invalid')
        catalog = dict(service.access.external_source_catalog)
        for alias, reference in admitted.items():
            output_name(alias)
            if type(reference) is not ExternalSourceRef:
                raise ResultContractError('result_external_reference_untrusted')
            if alias in catalog and catalog[alias] != reference:
                raise ResultContractError('result_external_catalog_invalid')
            catalog[alias] = reference
        if len(catalog) > MAX_EXTERNAL_SOURCES:
            raise ResultContractError('result_external_catalog_invalid')
        service.access.external_source_catalog.update(admitted)
        external_sources = tuple(admitted)
    outputs.append(NamedOutput('prepared', 'structured-v1', prepared, _complete(1, limitations, partial=partial)))
    task = service.persist_task_result(
        producer=producer, role='gather', status='partial' if partial else 'complete',
        outputs=outputs, sources=sources, origin='grounded' if sources or external_sources else 'generated',
        guard_token=context.result_guard_token_for_step(step['step_id']),
        input_fingerprint=context.result_input_fingerprint_for_step(step['step_id']),
        upstream=tuple(dict.fromkeys(reader.reference for reader in readers.values())),
        **({'external_sources': external_sources} if external_sources else {}),
    )
    if is_debug_enabled():
        log_event('[ORCHESTRATION_EXECUTOR] Gather result retained.', extra={
            **trace, 'stage': 'gather_retained', 'capability_id': capability_id,
            'workspace_source_count': len(sources), 'external_source_count': len(external_sources),
            'output_count': len(outputs), 'upstream_input_count': len(readers), 'partial': partial,
        })
    return task
