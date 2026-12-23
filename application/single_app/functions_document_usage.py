# functions_document_usage.py
"""Which conversations used a document: the reverse index behind "Used in".

A conversation already records the documents it used (``used_documents`` and the sources saved on
a user message). This module keeps the lookup in the other direction, in the ``document_usage``
container: one item per document and conversation, partitioned by document id, with the
conversation id as the item id.

Rules every item follows:

* It holds ids, kinds of use and times. It never holds a title, a file name or any content, so a
  conversation's title is always read, and access-checked, when a reader asks.
* It is an index, not a permission. ``functions_document_provenance.list_document_usage`` decides
  what one reader may see; nothing else may return these items to a browser.
* Writing it never fails or delays a chat turn. Writes run on a small background pool, and a
  failure is logged with ids only.

Recording starts when this module ships. An administrator can add the cited documents of older
conversations once, through ``functions_document_usage_backfill``.
"""

import logging
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from azure.core import MatchConditions
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)

import config
from functions_appinsights import log_event
from functions_citation_tracking import (
    build_used_documents,
    merge_cited_documents_into_conversation,
    rebuild_conversation_used_documents,
)


__all__ = [
    "DOCUMENT_USE_KINDS",
    "USE_KIND_ATTACHED",
    "USE_KIND_CITED",
    "USE_KIND_EDITED",
    "USE_KIND_SELECTED",
    "USE_KIND_SHOWN",
    "delete_usage_for_conversation",
    "delete_usage_for_document",
    "merge_cited_documents_and_record_usage",
    "rebuild_used_documents_and_reconcile_usage",
    "record_document_usage",
    "record_past_citations",
    "record_selected_sources",
    "selected_source_ids",
]

DOCUMENT_USAGE_SCHEMA_VERSION = 1
USE_KIND_CITED = "cited"
USE_KIND_SELECTED = "selected"
USE_KIND_ATTACHED = "attached"
# A workspace artifact, such as a map: a conversation displayed it, or an agent there changed it.
USE_KIND_SHOWN = "shown"
USE_KIND_EDITED = "edited"
DOCUMENT_USE_KINDS = (USE_KIND_CITED, USE_KIND_SELECTED, USE_KIND_ATTACHED, USE_KIND_SHOWN, USE_KIND_EDITED)

CONVERSATION_KIND_PERSONAL = "personal"
CONVERSATION_KIND_WORKFLOW = "workflow"

_WRITE_ATTEMPTS = 4
# "all" is the composer's value for "no single document", never a document id.
_NOT_DOCUMENT_IDS = frozenset({"", "all"})
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="document-usage")


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _utc_text(value=None):
    """An ISO time in UTC. Conversations store naive UTC times; an unreadable one becomes now."""
    parsed = None
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            parsed = None
    if parsed is None:
        parsed = datetime.now(timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _log_failure(message, error, **ids):
    log_event(
        "[DocumentUsage] A document usage update failed.",
        extra={**ids, "detail": message, "error_type": type(error).__name__},
        level=logging.WARNING,
    )


def _run(operation, arguments):
    try:
        operation(*arguments)
    except Exception as exc:
        _log_failure("The background update raised.", exc, operation=operation.__name__)


def _submit(operation, *arguments):
    """Run one index write in the background. Arguments are snapshots, never live records."""
    try:
        _executor.submit(_run, operation, arguments)
    except RuntimeError as exc:
        # The interpreter is shutting down; the turn itself is already saved.
        _log_failure("A document usage update was not started.", exc, operation=operation.__name__)


def _conversation_facts(conversation):
    """What an item keeps about the conversation, or None when it has no id."""
    conversation = _mapping(conversation)
    conversation_id = _text(conversation.get("id"))
    if not conversation_id:
        return None
    kind = _text(conversation.get("conversation_kind"))
    if not kind:
        kind = (
            CONVERSATION_KIND_WORKFLOW if conversation.get("chat_type") == "workflow"
            else CONVERSATION_KIND_PERSONAL
        )
    return {
        "conversation_id": conversation_id,
        "conversation_kind": kind,
        "collaboration_conversation_id": _text(conversation.get("collaboration_conversation_id")) or None,
        "user_id": _text(conversation.get("user_id")) or _text(conversation.get("created_by_user_id")) or None,
        "group_id": (
            _text(conversation.get("group_id"))
            or _text(_mapping(conversation.get("scope")).get("group_id"))
            or None
        ),
    }


def _document_refs(documents):
    """``{document_id: scope}`` from ids or records that carry ``document_id`` and ``scope``."""
    refs = {}
    for document in documents or ():
        record = _mapping(document)
        document_id = _text(record.get("document_id")) if record else _text(document)
        if document_id in _NOT_DOCUMENT_IDS:
            continue
        scope = _mapping(record.get("scope"))
        scope_type, scope_id = _text(scope.get("type")), _text(scope.get("id"))
        refs[document_id] = {"type": scope_type, "id": scope_id} if scope_type and scope_id else refs.get(document_id)
    return refs


def _read_item(document_id, conversation_id, **options):
    try:
        return config.cosmos_document_usage_container.read_item(
            item=conversation_id, partition_key=document_id, **options,
        )
    except CosmosResourceNotFoundError:
        return None


def _updated_item(existing, facts, document_id, scope, use_kind, message_id, used_at):
    """The item after one use, or None when the stored one already says it."""
    if existing is None:
        return {
            "id": facts["conversation_id"],
            "document_id": document_id,
            **facts,
            "document_scope": scope,
            "use_kinds": [use_kind],
            "first_used_at": used_at,
            "last_used_at": used_at,
            "last_message_id": message_id,
            "schema_version": DOCUMENT_USAGE_SCHEMA_VERSION,
        }
    updated = dict(existing)
    updated.update({key: value for key, value in facts.items() if value is not None})
    if scope:
        updated["document_scope"] = scope
    if use_kind not in (existing.get("use_kinds") or []):
        updated["use_kinds"] = [*(existing.get("use_kinds") or []), use_kind]
    # Times to the minute: a turn selects and then cites the same document within seconds.
    newer = used_at[:16] > str(existing.get("last_used_at") or "")[:16]
    if updated == existing and not newer:
        return None
    if used_at > str(existing.get("last_used_at") or ""):
        updated["last_used_at"] = used_at
        updated["last_message_id"] = message_id or existing.get("last_message_id")
    return updated


def _write_use(facts, document_id, scope, use_kind, message_id, used_at, **options):
    conversation_id = facts["conversation_id"]
    for _ in range(_WRITE_ATTEMPTS):
        existing = _read_item(document_id, conversation_id, **options)
        updated = _updated_item(existing, facts, document_id, scope, use_kind, message_id, used_at)
        if updated is None:
            return
        try:
            if existing is None:
                config.cosmos_document_usage_container.create_item(body=updated, **options)
            else:
                config.cosmos_document_usage_container.replace_item(
                    item=conversation_id, body=updated, etag=existing.get("_etag"),
                    match_condition=MatchConditions.IfNotModified, **options,
                )
            return
        except (CosmosResourceExistsError, CosmosAccessConditionFailedError, CosmosResourceNotFoundError):
            # Another write or a delete got there first; read it again.
            continue
    log_event(
        "[DocumentUsage] A document use was not recorded because its item kept changing.",
        extra={"document_id": document_id, "conversation_id": conversation_id},
        level=logging.WARNING,
    )


def _write_uses(facts, refs, use_kind, message_id, used_at):
    for document_id, scope in refs.items():
        try:
            _write_use(facts, document_id, scope, use_kind, message_id, used_at)
        except Exception as exc:
            _log_failure(
                "A document use could not be recorded.", exc,
                document_id=document_id, conversation_id=facts["conversation_id"],
            )


def record_document_usage(conversation, documents, use_kind, *, message_id=None, used_at=None):
    """Record that a conversation used some documents. Never raises into a turn.

    ``documents`` are ids, or records with ``document_id`` and an optional ``scope``.
    """
    if use_kind not in DOCUMENT_USE_KINDS:
        raise ValueError("Unknown document use kind.")
    facts, refs = _conversation_facts(conversation), _document_refs(documents)
    if facts is None or not refs:
        return
    _submit(_write_uses, facts, refs, use_kind, _text(message_id) or None, _utc_text(used_at))


def record_past_citations(conversation, documents, *, response_hook=None):
    """Index the documents an older conversation cited, dated by its last activity.

    Runs now and raises on a failure, unlike the writes of a chat turn. A later use that is already
    recorded keeps its own time.
    """
    facts = _conversation_facts(conversation)
    if facts is None:
        return
    used_at = _utc_text(
        conversation.get("last_updated") or conversation.get("updated_at") or conversation.get("created_at")
    )
    options = {"response_hook": response_hook} if response_hook else {}
    for document_id, scope in _document_refs(documents).items():
        _write_use(facts, document_id, scope, USE_KIND_CITED, None, used_at, **options)


def merge_cited_documents_and_record_usage(conversation, cited_hybrid_citations, *, message_id=None):
    """Merge an answer's cited documents into its conversation, and index each one.

    Every place that finalizes an answer calls this instead of
    ``merge_cited_documents_into_conversation``, so no citation can miss the index.
    """
    used_documents = merge_cited_documents_into_conversation(conversation, cited_hybrid_citations)
    cited_ids = {document["document_id"] for document in build_used_documents(cited_hybrid_citations)}
    record_document_usage(
        conversation,
        [document for document in used_documents if document.get("document_id") in cited_ids],
        USE_KIND_CITED, message_id=message_id,
    )
    return used_documents


def rebuild_used_documents_and_reconcile_usage(conversation, messages, rebuild_legacy=False):
    """Rebuild a conversation's cited documents, and make the index's cited uses match them.

    Runs after a message delete, a retry, a thread switch or a fork. A document that is no longer
    cited loses that kind of use, and its item when no other kind remains.
    """
    used_documents = rebuild_conversation_used_documents(conversation, messages, rebuild_legacy=rebuild_legacy)
    facts = _conversation_facts(conversation)
    if facts is not None:
        used_at = _utc_text(conversation.get("last_updated") or conversation.get("updated_at"))
        _submit(_reconcile_cited, facts, _document_refs(used_documents), used_at)
    return used_documents


def _reconcile_cited(facts, refs, used_at):
    conversation_id = facts["conversation_id"]
    already_cited = set()
    for item in _conversation_items(conversation_id):
        if USE_KIND_CITED not in (item.get("use_kinds") or []):
            continue
        if item["document_id"] in refs:
            already_cited.add(item["document_id"])
        else:
            _drop_cited(item["document_id"], conversation_id)
    missing = {document_id: scope for document_id, scope in refs.items() if document_id not in already_cited}
    _write_uses(facts, missing, USE_KIND_CITED, None, used_at)


def _drop_cited(document_id, conversation_id):
    for _ in range(_WRITE_ATTEMPTS):
        item = _read_item(document_id, conversation_id)
        if item is None or USE_KIND_CITED not in (item.get("use_kinds") or []):
            return
        remaining = [kind for kind in item["use_kinds"] if kind != USE_KIND_CITED]
        condition = {"etag": item.get("_etag"), "match_condition": MatchConditions.IfNotModified}
        try:
            if remaining:
                config.cosmos_document_usage_container.replace_item(
                    item=conversation_id, body={**item, "use_kinds": remaining}, **condition,
                )
            else:
                config.cosmos_document_usage_container.delete_item(
                    item=conversation_id, partition_key=document_id, **condition,
                )
            return
        except (CosmosAccessConditionFailedError, CosmosResourceNotFoundError):
            continue


def selected_source_ids(user_metadata, selected_document_ids=None):
    """The document ids a person selected for one question, from the message's saved source selection."""
    selected = selected_document_ids
    if selected is None:
        search = _mapping(_mapping(user_metadata).get("workspace_search"))
        selected = search.get("selected_document_ids") or []
        if "requested_document_ids" in search:
            requested = set(search.get("requested_document_ids") or [])
            selected = [document_id for document_id in selected if document_id in requested]
    return [document_id for document_id in selected if document_id not in _NOT_DOCUMENT_IDS]


def record_selected_sources(conversation, user_metadata, *, message_id=None, selected_document_ids=None):
    """Index the documents a person selected, or attached in the chat, for one question.

    Reads the source selection saved on the user message. A chat upload the turn picked up by
    itself counts as attached, not selected. Documents the server added, from an agent's assigned
    knowledge or an earlier answer, are not the person's selection and are left out: they are
    in ``selected_document_ids`` but not in ``requested_document_ids``.
    """
    search = _mapping(_mapping(user_metadata).get("workspace_search"))
    attached = list(search.get("auto_linked_chat_upload_document_ids") or [])
    selected = selected_source_ids(user_metadata, selected_document_ids)
    record_document_usage(conversation, attached, USE_KIND_ATTACHED, message_id=message_id)
    record_document_usage(
        conversation, [document_id for document_id in selected if document_id not in attached],
        USE_KIND_SELECTED, message_id=message_id,
    )


def _conversation_items(conversation_id):
    return list(config.cosmos_document_usage_container.query_items(
        query="SELECT c.id, c.document_id, c.use_kinds FROM c WHERE c.conversation_id = @conversation_id",
        parameters=[{"name": "@conversation_id", "value": conversation_id}],
        enable_cross_partition_query=True,
    ))


def _delete_items(items):
    for item in items:
        try:
            config.cosmos_document_usage_container.delete_item(item=item["id"], partition_key=item["document_id"])
        except CosmosResourceNotFoundError:
            continue


def delete_usage_for_conversation(conversation_id):
    """Remove a deleted conversation's items. A failure is logged; readers drop leftovers."""
    conversation_id = _text(conversation_id)
    if not conversation_id:
        return
    try:
        _delete_items(_conversation_items(conversation_id))
    except Exception as exc:
        _log_failure("A deleted conversation's usage could not be removed.", exc, conversation_id=conversation_id)


def delete_usage_for_document(document_id):
    """Remove a deleted document version's items. A failure is logged and changes nothing else."""
    document_id = _text(document_id)
    if not document_id:
        return
    try:
        _delete_items(list(config.cosmos_document_usage_container.query_items(
            query="SELECT c.id, c.document_id FROM c",
            partition_key=document_id,
        )))
    except Exception as exc:
        _log_failure("A deleted document's usage could not be removed.", exc, document_id=document_id)
