# functions_orchestration_conversation_capabilities.py
"""Private, typed conversation capabilities and exact approved send boundaries.

Version: 1.0.425
Runtime owners are imported at operation boundaries, after application bootstrap.
"""

import hashlib
import json

from functions_call_outcomes import REQUEST_LABELS, request_coverage, request_record, search_outcome
from functions_conversation_reference_runtime import resolve_conversation_snapshot
from functions_conversation_references import ConversationReferenceError, normalize_conversation_references
from functions_conversation_send_contract import conversation_request_allowed, normalize_conversation_send


def _retain_result(step, context, value, summary):
    # Result services depend on initialized authority owners; contract parsing above does not.
    from functions_orchestration_result_contracts import Completeness, Coverage
    from functions_orchestration_result_runtime import require_result_service
    from functions_orchestration_results import NamedOutput
    from functions_orchestration_schema import build_step_result

    service = require_result_service(context)
    task = service.persist_task_result(
        producer=context.result_producer(step), role=step['role'], status='complete',
        outputs=[NamedOutput('result', 'structured-v1', value,
                             Completeness('complete', 1, 1, Coverage(1, 1, 'items'), 'valid', ('conversation_reference',), ()))],
        sources=[], origin='generated', upstream=(),
        guard_token=context.result_guard_token_for_step(step['step_id']),
        input_fingerprint=context.result_input_fingerprint_for_step(step['step_id']),
    )
    return build_step_result(status='completed', summary=summary, task_result=task)


def run_conversation_capability(step, context, *, settings, user_id, emit=None, cancel_requested=None):
    from functions_conversation_reference_runtime import authorize_private_conversation, search_conversation_references

    authorize_private_conversation(user_id, context.conversation_id)
    if user_id != context.user_id:
        raise ConversationReferenceError('conversation_reference_unavailable', 'Conversation source unavailable.', 404)
    if callable(cancel_requested) and cancel_requested():
        from functions_orchestration_schema import build_step_result

        return build_step_result(status='cancelled')
    arguments = step.get('arguments') or {}
    capability = step['capability_id']
    if capability == 'conversation_search':
        if not conversation_request_allowed({'user_message': context.user_message, **(context.seeds or {})}):
            raise ConversationReferenceError(public_message='Ask to search conversations before using this capability.')
        value = search_conversation_references(
            user_id, arguments.get('query', ''), offset=arguments.get('offset', 0), limit=arguments.get('limit', 10),
            search_content=arguments.get('search_content', False), exclude_conversation_id=context.conversation_id,
        )
        result = _retain_result(step, context, value, 'Searched eligible private conversations; coverage may be partial.')
        found = value.get('conversations') if isinstance(value, dict) else None
        count = len(found) if isinstance(found, list) else None
        # What the search came to (functions_call_outcomes, from 1.0.425).
        result['request_coverage'] = request_coverage([request_record(
            search_outcome(count), label=REQUEST_LABELS[capability], capability_id=capability,
            request={'query': arguments.get('query', '')}, count=count,
        )])
        return result
    if capability == 'conversation_read':
        references = normalize_conversation_references(arguments.get('conversation_references'))
        cache = getattr(context, 'conversation_reference_snapshots', None)
        if cache is None:
            cache = context.conversation_reference_snapshots = {}
        key = json.dumps(references, sort_keys=True)
        value = resolve_conversation_snapshot(
            user_id, references, query=arguments.get('query', ''), destination_id=context.conversation_id,
            snapshot=cache.get(key),
        )
        cache[key] = value
        return _retain_result(step, context, value, 'Read bounded private conversation evidence.')
    if capability != 'conversation_send':
        raise ConversationReferenceError(public_message='Unsupported conversation capability.')
    from functions_conversation_handoff_runtime import enqueue_conversation_handoff

    configured = normalize_conversation_send(arguments)
    approval = {
        'kind': 'orchestration', 'run_id': context.run_id,
        'revision': context.conversation_send_plan_revision, 'step_id': step['step_id'],
    }
    request_id = hashlib.sha256(f'{context.attempt_root_run_id}:{step["step_id"]}'.encode()).hexdigest()
    handoff = enqueue_conversation_handoff(
        user_id, context.conversation_id, configured['destination_conversation_id'], configured['instruction'],
        references=configured['conversation_references'], request_id=request_id, approval=approval,
        origin={'kind': 'orchestration', 'run_id': context.run_id,
                'visited_conversation_ids': [context.conversation_id], 'hop_count': 0},
    )
    return _retain_result(step, context, {'kind': 'conversation_handoff', **handoff}, 'Destination AI work was queued.')
