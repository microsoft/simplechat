# functions_orchestration_source_manifest.py
"""The authorized source manifest a plan step reads, resolved from its execution context.

``resolve_context_source_manifest`` and the small context readers it uses. The gather adapters,
the compose step, the document inspection and transformation steps and the executors all resolve
a step's documents through it. It reads only the step's context and the analysis access
resolver, so it sits below the adapters and the steps they load on demand.
"""

from functions_mixed_source_orchestration import SELECTION_MODE_SELECTED


def _ctx(context, name, default=None):
    return getattr(context, name, default)


def _text(value, limit=None):
    if value is None:
        return ''
    text = str(value).strip()
    if limit is not None and len(text) > limit:
        text = text[:limit].rstrip()
    return text


def _string_list(value):
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    out = []
    seen = set()
    for item in value:
        text = _text(item)
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _public_workspace_ids(context):
    return _ctx(context, 'active_public_workspace_ids', None) or _ctx(context, 'active_public_workspace_id', None)


def _document_scope(context, arguments):
    if (_ctx(context, 'seeds', {}) or {}).get('public_workspace_selection'):
        return 'public'
    standing_scope = _ctx(context, 'doc_scope', 'all')
    if _ctx(context, 'elicitation_references', None) and standing_scope in ('personal', 'group', 'public'):
        return standing_scope
    return _text(arguments.get('doc_scope')) or standing_scope


def _selection_mode(context):
    return _text(_ctx(context, 'selection_mode', None)) or SELECTION_MODE_SELECTED


def resolve_context_source_manifest(
    context,
    document_ids,
    *,
    settings=None,
    user_id=None,
    cancel_requested=None,
    selection_mode=None,
):
    """Resolve document ids into an authorized source manifest.

    A resolver injected on the context wins, which is how the route hands in a pre-scoped
    resolver and how the executor's tests simulate access being revoked mid-run without an
    Azure round trip. Only when none is present does this fall back to the real resolver,
    imported lazily so this module stays importable without config.
    """
    ids = _string_list(document_ids)
    if not ids:
        return []
    seeds = _ctx(context, 'seeds', {}) or {}
    resolved_ids = set(seeds.get('resolved_attachment_ids') or [])
    for attachment in seeds.get('conversation_attachments') or []:
        if attachment['document_id'] in resolved_ids.intersection(ids):
            # Attachment masks/deletions can change independently of workspace revisions.
            from functions_orchestration_context import validate_conversation_attachment

            message = validate_conversation_attachment(
                attachment['message_id'], user_id or _ctx(context, 'user_id'),
                _ctx(context, 'conversation_id'),
            )
            linked = message.get('workspace_document_id') or (message.get('metadata') or {}).get('workspace_document_id')
            if (linked or message['id']) != attachment['document_id']:
                raise PermissionError('The selected attachment changed.')

    # Source readers run both before execution and in independent worker threads.
    from public_chat_scope import public_chat_execution_scope

    with public_chat_execution_scope(context, user_id or _ctx(context, 'user_id', None), settings):
        resolver = _ctx(context, 'resolve_source_manifest', None)
        selection = selection_mode or _selection_mode(context)
        if callable(resolver):
            return list(resolver(ids) or [])

        from functions_analysis_access import resolve_analysis_source_manifest

        return list(resolve_analysis_source_manifest(
            ids,
            user_id or _ctx(context, 'user_id', None),
            selection_mode=selection,
            conversation_id=_ctx(context, 'conversation_id', None),
            active_group_ids=_ctx(context, 'active_group_ids', None),
            active_public_workspace_ids=_public_workspace_ids(context),
            doc_scope=_document_scope(context, {}),
            cancel_requested=cancel_requested,
            request_correlation_id=_ctx(context, 'request_correlation_id', None),
        ) or [])
