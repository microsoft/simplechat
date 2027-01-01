# functions_document_provenance.py
"""Server-owned provenance ("origin") for workspace documents.

Documents that a workflow or a chat creates carry a hidden, versioned ``origin``
record on each document version. The record is derived only from server-held
bindings: a generated artifact's source binding, its workflow or orchestration
producer, the publication receipt, and chat-upload metadata. Clients can never
set or edit it. Browsers receive at most the coarse ``origin_kind`` on document
responses, plus an access-checked ``origin_summary`` on single-document detail
reads that ask for one.

``functions_documents`` does not import this module: it stamps origins with
``functions_document_origin.apply_document_provenance``, and the personal document route passes
``remember_document_origin_summary`` to ``get_document`` when a read asks for a summary.
"""

import logging
import uuid
from collections.abc import Mapping
from importlib import import_module
from urllib.parse import quote

from flask import g, has_request_context, session

from functions_document_origin import (
    ORIGIN_KIND_CHAT,
    ORIGIN_KIND_WORKFLOW,
    ORIGIN_SCHEMA_VERSION,
    _CONTROL_CHARACTERS,
    _DIGEST,
    _SUMMARY_STASH,
    _TAG_ORIGINS_STASH,
    DocumentOriginError,
    _is_origin_text,
    document_origin_kind,
    stored_document_origin,
    validate_origin,
)
from functions_document_tag_filters import normalize_tag
from functions_document_tag_sources import (
    SOURCE_FILE_SYNC, SOURCE_PERSON, SOURCE_WORKFLOW, TAG_SOURCES_FIELD, workflow_added_tags,
)


ORIGIN_KINDS = frozenset({ORIGIN_KIND_WORKFLOW, ORIGIN_KIND_CHAT})
WORKFLOW_ORIGIN_TAG = "workflow"
ORIGIN_SUMMARY_PARAM = "origin_summary"
ORIGIN_WORKFLOW_FILTER_PARAM = "origin_workflow_id"
ORIGIN_RUN_FILTER_PARAM = "origin_run_id"
ORIGIN_CONVERSATION_FILTER_PARAM = "origin_conversation_id"
ORIGIN_FILTER_PARAMS = frozenset({
    ORIGIN_WORKFLOW_FILTER_PARAM,
    ORIGIN_RUN_FILTER_PARAM,
    ORIGIN_CONVERSATION_FILTER_PARAM,
})
WORKFLOW_FALLBACK_LABEL = "Created by a workflow"
CHAT_FALLBACK_LABEL = "Created in a chat"
UNTITLED_WORKFLOW_LABEL = "Untitled workflow"
UNTITLED_CONVERSATION_LABEL = "Untitled conversation"
ORIGIN_NOT_FOUND_MESSAGE = "Origin not found."

_MAX_LABEL_TEXT_LENGTH = 200
_MAX_TIMESTAMP_LENGTH = 64
_TRUE_VALUES = frozenset({"1", "true"})
_EXPECTED_ACCESS_ERRORS = (PermissionError, LookupError, ValueError)


def _log_event(message, **kwargs):
    """Log through ``functions_appinsights.log_event``.

    Imported lazily: ``content_screening.access`` loads this module on every document
    request path, and importing Azure Monitor there would make that path heavy to import.
    """
    import_module("functions_appinsights").log_event(message, **kwargs)


class DocumentOriginFilterError(ValueError):
    """Raised when document origin filter parameters are invalid or name an inaccessible origin."""

    def __init__(self, public_message, status_code=400):
        super().__init__(public_message)
        self.public_message = public_message
        self.status_code = status_code


def _id_text(value):
    return value if _is_origin_text(value) else None


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _is_not_found(exc):
    return getattr(exc, "status_code", None) == 404


def _present(fields):
    return {key: value for key, value in fields.items() if value is not None}


def build_workflow_origin(
    *, scope_type, scope_id, workflow_id, run_id=None, task_id=None, node_id=None,
    output_key=None, definition_revision=None,
):
    """Build a validated workflow origin; optional values that are None are omitted."""
    origin = {
        "version": ORIGIN_SCHEMA_VERSION,
        "kind": ORIGIN_KIND_WORKFLOW,
        "workflow_scope": {"type": scope_type, "id": scope_id},
        "workflow_id": workflow_id,
    }
    origin.update(_present({
        "run_id": run_id,
        "task_id": task_id,
        "node_id": node_id,
        "output_key": output_key,
        "definition_revision": definition_revision,
    }))
    return validate_origin(origin)


def build_chat_origin(
    *, conversation_id, message_id=None, orchestration_run_id=None, orchestration_step_id=None,
    collaboration_conversation_id=None,
):
    """Build a validated chat origin; an orchestration step is kept only with its run."""
    if orchestration_run_id is None:
        orchestration_step_id = None
    origin = {
        "version": ORIGIN_SCHEMA_VERSION,
        "kind": ORIGIN_KIND_CHAT,
        "conversation_id": conversation_id,
    }
    origin.update(_present({
        "message_id": message_id,
        "orchestration_run_id": orchestration_run_id,
        "orchestration_step_id": orchestration_step_id,
        "collaboration_conversation_id": collaboration_conversation_id,
    }))
    return validate_origin(origin)


def chat_upload_origin(*, conversation_id, message_id=None, collaboration_conversation_id=None):
    """Return the chat origin for a file uploaded into an authorized chat, or None if unprovable."""
    try:
        return build_chat_origin(
            conversation_id=conversation_id,
            message_id=_id_text(message_id),
            collaboration_conversation_id=_id_text(collaboration_conversation_id),
        )
    except DocumentOriginError as exc:
        _log_event(
            "[DocumentProvenance] A chat upload was saved without an origin because its conversation "
            "reference is not a valid origin value.",
            extra={"error": str(exc)},
            level=logging.WARNING,
        )
        return None


def _read_conversation(conversation_id):
    if not _is_origin_text(conversation_id):
        return None
    try:
        conversation = import_module("config").cosmos_conversations_container.read_item(
            item=conversation_id,
            partition_key=conversation_id,
        )
    except Exception as exc:
        if not _is_not_found(exc):
            _log_event(
                "[DocumentProvenance] A conversation could not be read for document provenance.",
                extra={"conversation_id": conversation_id, "error_type": type(exc).__name__},
                level=logging.WARNING,
            )
        return None
    return conversation if isinstance(conversation, Mapping) else None


def _read_collaboration_conversation(conversation_id):
    if not _is_origin_text(conversation_id):
        return None
    try:
        conversation = import_module("functions_collaboration").get_collaboration_conversation(conversation_id)
    except Exception as exc:
        if not _is_not_found(exc):
            _log_event(
                "[DocumentProvenance] A shared conversation could not be read for document provenance.",
                extra={"conversation_id": conversation_id, "error_type": type(exc).__name__},
                level=logging.WARNING,
            )
        return None
    return conversation if isinstance(conversation, Mapping) else None


def _load_scope_workflow(scope_type, scope_id, workflow_id):
    if not (_is_origin_text(scope_id) and _is_origin_text(workflow_id)):
        return None
    try:
        if scope_type == "group":
            workflow = import_module("functions_group_workflows").get_group_workflow(scope_id, workflow_id)
            if isinstance(workflow, Mapping) and workflow.get("group_id") != scope_id:
                return None
        elif scope_type == "personal":
            workflow = import_module("functions_personal_workflows").get_personal_workflow(scope_id, workflow_id)
        else:
            return None
    except Exception as exc:
        _log_event(
            "[DocumentProvenance] A workflow could not be read for document provenance.",
            extra={"workflow_id": workflow_id, "scope_type": scope_type, "error_type": type(exc).__name__},
            level=logging.WARNING,
        )
        return None
    return workflow if isinstance(workflow, Mapping) else None


def _proven_definition_revision(workflow, run_id):
    """Return the run's definition revision only when the runtime journal proves it."""
    if not isinstance(workflow, Mapping) or workflow.get("definition_version") != 3 or not run_id:
        return None
    try:
        store = import_module("functions_workflow_runtime_store").workflow_runtime_store(workflow, run_id)
        control = store.read()
    except Exception:
        return None
    revision = control.get("definition_revision") if isinstance(control, Mapping) else None
    return revision if isinstance(revision, str) and _DIGEST.match(revision) else None


def _receipt_output_key(receipt, workflow_id, run_id):
    producer = _mapping(_mapping(receipt).get("producer"))
    if not run_id or producer.get("workflow_id") != workflow_id or producer.get("run_id") != run_id:
        return None
    return _id_text(_mapping(receipt).get("output_name"))


def _is_run_conversation(conversation_id, workflow_id, run_id):
    expected = uuid.uuid5(uuid.NAMESPACE_URL, f"workflow-conversation:{workflow_id}:{run_id}")
    return str(expected) == conversation_id


def _latest_conversation_run_id(scope_type, scope_id, conversation_id, workflow_id):
    try:
        if scope_type == "group":
            run = import_module("functions_group_workflows").get_latest_group_workflow_run_for_conversation(
                scope_id, conversation_id, workflow_id=workflow_id,
            )
        else:
            run = import_module("functions_personal_workflows").get_latest_personal_workflow_run_for_conversation(
                scope_id, conversation_id, workflow_id=workflow_id,
            )
    except Exception as exc:
        _log_event(
            "[DocumentProvenance] The latest workflow run could not be read for document provenance.",
            extra={"conversation_id": conversation_id, "error_type": type(exc).__name__},
            level=logging.WARNING,
        )
        return None
    return _id_text(run.get("id")) if isinstance(run, Mapping) else None


def _conversation_scope(conversation):
    group_id = conversation.get("group_id")
    if group_id:
        return "group", group_id
    return "personal", conversation.get("user_id")


def _saved_output_origin(binding, receipt):
    scope = _mapping(binding.get("scope"))
    producer = _mapping(binding.get("producer"))
    scope_type, scope_id = scope.get("type"), scope.get("id")
    workflow_id = producer.get("workflow_id")
    run_id = _id_text(producer.get("run_id"))
    workflow = _load_scope_workflow(scope_type, scope_id, workflow_id)
    return build_workflow_origin(
        scope_type=scope_type,
        scope_id=scope_id,
        workflow_id=workflow_id,
        run_id=run_id,
        task_id=_id_text(producer.get("task_id")),
        node_id=_id_text(producer.get("node_id")),
        output_key=_receipt_output_key(receipt, workflow_id, run_id),
        definition_revision=_proven_definition_revision(workflow, run_id),
    )


def _producer_workflow_origin(conversation, producer, receipt):
    scope_type, scope_id = _conversation_scope(conversation)
    workflow_id = producer.get("workflow_id")
    run_id = _id_text(producer.get("run_id"))
    workflow = _load_scope_workflow(scope_type, scope_id, workflow_id)
    return build_workflow_origin(
        scope_type=scope_type,
        scope_id=scope_id,
        workflow_id=workflow_id,
        run_id=run_id,
        task_id=_id_text(producer.get("task_id")),
        node_id=_id_text(producer.get("node_id")),
        output_key=_receipt_output_key(receipt, workflow_id, run_id),
        definition_revision=_proven_definition_revision(workflow, run_id),
    )


def _conversation_workflow_origin(conversation, receipt):
    """Stamp an artifact published inside a workflow conversation as that workflow's output.

    The run is recorded only when the per-run conversation id proves it, so a reused
    conversation never attributes a document to the wrong run.
    """
    scope_type, scope_id = _conversation_scope(conversation)
    workflow_id = conversation.get("workflow_id")
    conversation_id = conversation.get("id")
    receipt_producer = _mapping(_mapping(receipt).get("producer"))
    candidate = None
    if _is_origin_text(workflow_id) and receipt_producer.get("workflow_id") == workflow_id:
        candidate = _id_text(receipt_producer.get("run_id"))
    if candidate is None and _is_origin_text(workflow_id) and _is_origin_text(scope_id):
        candidate = _latest_conversation_run_id(scope_type, scope_id, conversation_id, workflow_id)
    run_id = candidate if candidate and _is_run_conversation(conversation_id, workflow_id, candidate) else None
    workflow = _load_scope_workflow(scope_type, scope_id, workflow_id)
    return build_workflow_origin(
        scope_type=scope_type,
        scope_id=scope_id,
        workflow_id=workflow_id,
        run_id=run_id,
        output_key=_receipt_output_key(receipt, workflow_id, run_id),
        definition_revision=_proven_definition_revision(workflow, run_id),
    )


def derive_publication_origin(artifact, *, source_receipt=None):
    """Derive a published chat artifact's origin from server-held bindings only.

    Precedence: a workflow saved-output binding, then a workflow producer or a workflow
    conversation, then an orchestration producer, then the chat that holds the artifact.
    Returns None when the origin cannot be proven; raises DocumentOriginError when the
    server-held values are not valid origin values.
    """
    artifact = _mapping(artifact)
    metadata = _mapping(artifact.get("metadata"))
    binding = _mapping(metadata.get("generated_artifact_source"))
    receipt = source_receipt if isinstance(source_receipt, Mapping) else _mapping(binding.get("source_receipt"))
    if binding.get("kind") == "workflow_saved_output":
        return _saved_output_origin(binding, receipt)

    conversation_id = artifact.get("conversation_id")
    conversation = _read_conversation(conversation_id)
    if conversation is None:
        _log_event(
            "[DocumentProvenance] A published artifact was saved without an origin because its "
            "conversation could not be read.",
            extra={"conversation_id": conversation_id},
            level=logging.WARNING,
        )
        return None

    producer = _mapping(metadata.get("analysis_producer"))
    in_workflow_conversation = conversation.get("chat_type") == "workflow"
    if producer.get("kind") == "workflow":
        if not in_workflow_conversation:
            _log_event(
                "[DocumentProvenance] A published artifact was saved without an origin because its "
                "workflow producer is outside a workflow conversation.",
                extra={"conversation_id": conversation_id},
                level=logging.WARNING,
            )
            return None
        return _producer_workflow_origin(conversation, producer, receipt)
    if in_workflow_conversation:
        return _conversation_workflow_origin(conversation, receipt)

    orchestration = {}
    if binding.get("kind") == "orchestration_retained_output":
        orchestration = _mapping(binding.get("producer"))
    elif producer.get("kind") == "orchestration":
        orchestration = producer
    return build_chat_origin(
        conversation_id=conversation_id,
        message_id=_id_text(artifact.get("id")),
        orchestration_run_id=_id_text(orchestration.get("run_id")),
        orchestration_step_id=_id_text(orchestration.get("step_id")),
        collaboration_conversation_id=_id_text(conversation.get("collaboration_conversation_id")),
    )


def _workflow_tag_allowed(user_id, destination):
    """Create the destination's ``workflow`` tag definition when the actor may manage tags there."""
    destination = _mapping(destination)
    scope = destination.get("workspace_scope")
    tag_arguments = {"workspace_type": scope}
    try:
        if scope == "group":
            group_id = destination.get("group_id")
            import_module("functions_group_document_access").require_group_document_management_context(
                user_id, group_id, "manage_tags",
            )
            tag_arguments["group_id"] = group_id
        elif scope == "public":
            workspace_id = destination.get("public_workspace_id")
            import_module("functions_public_document_access").require_public_document_management_context(
                user_id, workspace_id, "manage_tags",
            )
            tag_arguments["public_workspace_id"] = workspace_id
        elif scope != "personal":
            return False
    except Exception as exc:
        _log_event(
            "[DocumentProvenance] The workflow tag was skipped because the publishing user cannot "
            "manage tags in the destination workspace. The origin is still recorded.",
            extra={"workspace_scope": scope, "error_type": type(exc).__name__},
            level=logging.INFO,
        )
        return False
    try:
        import_module("functions_documents").get_or_create_tag_definition(
            user_id, WORKFLOW_ORIGIN_TAG, **tag_arguments,
        )
    except Exception as exc:
        _log_event(
            "[DocumentProvenance] The workflow tag was skipped because its tag definition could not be saved.",
            extra={"workspace_scope": scope, "error_type": type(exc).__name__},
            level=logging.WARNING,
        )
        return False
    return True


def publication_origin_fields(user_id, artifact, *, source_receipt=None, destination=None):
    """Return ``create_document`` keyword arguments that stamp a published artifact's origin.

    Never raises: provenance must not block publication, so a failure is logged and the
    document is created without an origin. Only workflow origins receive the ``workflow`` tag.
    """
    try:
        origin = derive_publication_origin(artifact, source_receipt=source_receipt)
    except Exception as exc:
        _log_event(
            "[DocumentProvenance] A published artifact was saved without an origin because its "
            "origin could not be derived.",
            extra={"error_type": type(exc).__name__, "error": str(exc)},
            level=logging.WARNING,
        )
        return {}
    if origin is None:
        return {}
    fields = {"origin": origin}
    if origin["kind"] == ORIGIN_KIND_WORKFLOW and _workflow_tag_allowed(user_id, destination):
        fields["server_tags"] = [WORKFLOW_ORIGIN_TAG]
    return fields


def _session_user_roles():
    if not has_request_context():
        return []
    user = session.get("user")
    roles = user.get("roles") if isinstance(user, Mapping) else None
    return list(roles) if isinstance(roles, (list, tuple)) else []


def _current_settings():
    return import_module("functions_settings").get_settings() or {}


def _collaboration_enabled(settings):
    return bool(_mapping(settings).get("enable_collaborative_conversations", False))


def _display_text(value, fallback):
    if not isinstance(value, str):
        return fallback
    text = " ".join(_CONTROL_CHARACTERS.sub(" ", value).split())
    if not text:
        return fallback
    if len(text) > _MAX_LABEL_TEXT_LENGTH:
        text = text[:_MAX_LABEL_TEXT_LENGTH - 1].rstrip() + "\u2026"
    return text


def workflow_origin_href(scope_type, scope_id, workflow_id, run_id=None):
    """Return the V2 route that opens a workflow, and optionally one run, in its history."""
    query = f"workflow_id={quote(workflow_id, safe='')}"
    if run_id:
        query += f"&run_id={quote(run_id, safe='')}"
    if scope_type == "group":
        return f"/groups/{quote(scope_id, safe='')}/workflows?{query}"
    return f"/workspace/workflows?{query}"


def chat_origin_href(conversation_id):
    """Return the V2 route that opens a conversation on the chat page."""
    return f"/chat?conversationId={quote(conversation_id, safe='')}"


def _authorized_workflow(user_id, scope_type, scope_id, workflow_id, settings, user_roles):
    """Return the origin workflow only when this reader may open it in the workflow history."""
    settings_module = import_module("functions_settings")
    if scope_type == "personal":
        if not user_id or scope_id != user_id:
            return None
        if not settings_module.is_user_workflows_enabled_for_user(settings, user_roles=user_roles):
            return None
    elif scope_type == "group":
        if not _mapping(settings).get("enable_group_workspaces"):
            return None
        if not settings_module.is_group_workflows_enabled_for_group(settings, scope_id):
            return None
        member_roles = import_module("functions_group_workflow_policy").GROUP_WORKFLOW_MEMBER_ROLES
        try:
            import_module("functions_group").assert_group_role(user_id, scope_id, allowed_roles=member_roles)
        except (PermissionError, LookupError):
            return None
    else:
        return None
    return _load_scope_workflow(scope_type, scope_id, workflow_id)


def _authorized_run(scope_type, scope_id, workflow, workflow_id, run_id):
    """Return the origin run only when it belongs to the workflow this reader may open.

    A run takes its access from its workflow; the documents it used are not re-checked.
    """
    if not run_id or not isinstance(workflow, Mapping):
        return None
    try:
        if scope_type == "group":
            run = import_module("functions_group_workflows").get_group_workflow_run(scope_id, run_id)
        else:
            run = import_module("functions_personal_workflows").get_personal_workflow_run(scope_id, run_id)
        if not isinstance(run, Mapping) or run.get("workflow_id") != workflow_id:
            return None
    except _EXPECTED_ACCESS_ERRORS:
        return None
    except Exception as exc:
        _log_event(
            "[DocumentProvenance] A workflow run could not be authorized for a document origin.",
            extra={"workflow_id": workflow_id, "run_id": run_id, "error_type": type(exc).__name__},
            level=logging.WARNING,
        )
        return None
    return run


def _workflow_origin_summary(user_id, origin, settings, user_roles):
    scope = origin["workflow_scope"]
    workflow_id = origin["workflow_id"]
    workflow = _authorized_workflow(user_id, scope["type"], scope["id"], workflow_id, settings, user_roles)
    if workflow is None:
        return None
    summary = {
        "kind": ORIGIN_KIND_WORKFLOW,
        "label": f"Created by {_display_text(workflow.get('name'), UNTITLED_WORKFLOW_LABEL)}",
        "href": workflow_origin_href(scope["type"], scope["id"], workflow_id),
    }
    run_id = origin.get("run_id")
    run = _authorized_run(scope["type"], scope["id"], workflow, workflow_id, run_id)
    if run is not None:
        summary["href"] = workflow_origin_href(scope["type"], scope["id"], workflow_id, run_id)
        started_at = run.get("started_at")
        if _is_origin_text(started_at) and len(started_at) <= _MAX_TIMESTAMP_LENGTH:
            summary["run_started_at"] = started_at
    return summary


def _participating_collaboration(user_id, collaboration_id):
    collaboration = _read_collaboration_conversation(collaboration_id)
    if collaboration is None:
        return None
    try:
        import_module("functions_collaboration").assert_user_can_participate_in_collaboration_conversation(
            user_id, collaboration,
        )
    except _EXPECTED_ACCESS_ERRORS:
        return None
    return collaboration


def _chat_summary(conversation_id, title):
    return {
        "kind": ORIGIN_KIND_CHAT,
        "label": f"Created in chat \u00b7 {_display_text(title, UNTITLED_CONVERSATION_LABEL)}",
        "href": chat_origin_href(conversation_id),
    }


def _chat_origin_summary(user_id, origin, settings):
    conversation = _read_conversation(origin["conversation_id"])
    if conversation is None:
        return None
    try:
        context = import_module("functions_collaboration").build_conversation_participation_context(
            user_id, conversation,
        )
    except _EXPECTED_ACCESS_ERRORS:
        return None
    collaboration_id = (
        _id_text(_mapping(context).get("collaboration_conversation_id"))
        or origin.get("collaboration_conversation_id")
    )
    if collaboration_id and _collaboration_enabled(settings):
        collaboration = _participating_collaboration(user_id, collaboration_id)
        if collaboration is not None:
            return _chat_summary(collaboration_id, collaboration.get("title"))
    if _mapping(context).get("is_owner"):
        return _chat_summary(origin["conversation_id"], conversation.get("title"))
    return None


def _fallback_summary(kind):
    label = WORKFLOW_FALLBACK_LABEL if kind == ORIGIN_KIND_WORKFLOW else CHAT_FALLBACK_LABEL
    return {"kind": kind, "label": label}


def resolve_origin_summary(user_id, document, *, settings=None, user_roles=None):
    """Resolve a browser-safe summary of a document's origin for one reader.

    Readers who may open the origin get its name or title and a V2 link. Everyone else
    (including when the origin was deleted) gets plain text with no names, titles, or ids.
    """
    origin = stored_document_origin(document)
    if origin is None:
        return None
    summary = None
    try:
        if settings is None:
            settings = _current_settings()
        if user_roles is None:
            user_roles = _session_user_roles()
        if origin["kind"] == ORIGIN_KIND_WORKFLOW:
            summary = _workflow_origin_summary(user_id, origin, settings, user_roles)
        else:
            summary = _chat_origin_summary(user_id, origin, settings)
    except Exception as exc:
        _log_event(
            "[DocumentProvenance] A document origin summary could not be resolved; plain text is shown.",
            extra={"origin_kind": origin["kind"], "error_type": type(exc).__name__},
            level=logging.WARNING,
        )
        summary = None
    return summary or _fallback_summary(origin["kind"])


def summary_requested(args):
    """Return True when a detail read opted in with ``origin_summary=1`` or ``origin_summary=true``."""
    value = args.get(ORIGIN_SUMMARY_PARAM) if args is not None else None
    return isinstance(value, str) and value.strip().lower() in _TRUE_VALUES


def _group_people(group_id):
    group = _mapping(import_module("functions_group").find_group_by_id(group_id) if group_id else None)
    owner = _mapping(group.get("owner"))
    return [
        *({"userId": user.get("userId"), "name": user.get("displayName")} for user in group.get("users") or []),
        {"userId": owner.get("id"), "name": owner.get("displayName")},
    ]


def _person_name(user_id, person_id, people):
    if not any(person["userId"] == user_id for person in people):
        # The document is shared from a group this reader isn't in.
        return "a person"
    return _display_text(next((person["name"] for person in people if person["userId"] == person_id), None), "a person")


def resolve_tag_origins(user_id, document, *, settings=None, user_roles=None):
    """Who added each of a document's tags, for one reader.

    A workflow's name, link and reason are given only to a reader who may open the workflow. Tags with no
    record are left out.
    """
    settings = _current_settings() if settings is None else settings
    user_roles = _session_user_roles() if user_roles is None else user_roles
    group_id = _id_text(document.get("group_id"))
    scope_type, scope_id = ("group", group_id) if group_id else ("personal", _id_text(document.get("user_id")))
    entries = _mapping(_mapping(document.get(TAG_SOURCES_FIELD)).get("tags"))
    workflows, people, origins = {}, None, []
    for tag in document.get("tags") or []:
        entry = _mapping(entries.get(normalize_tag(tag)))
        added, person = _mapping(entry.get(SOURCE_WORKFLOW)), _mapping(entry.get(SOURCE_PERSON))
        if added:
            origin = {"tag": tag, "kind": SOURCE_WORKFLOW, "label": "Added by a workflow", "at": added.get("at")}
            workflow_id = _id_text(added.get("workflow_id"))
            if workflow_id and scope_id:
                if workflow_id not in workflows:
                    workflows[workflow_id] = _authorized_workflow(user_id, scope_type, scope_id, workflow_id, settings, user_roles)
                workflow = workflows[workflow_id]
                if workflow is not None:
                    origin.update(
                        label=f"Added by the workflow {_display_text(workflow.get('name'), UNTITLED_WORKFLOW_LABEL)}",
                        href=workflow_origin_href(scope_type, scope_id, workflow_id, _id_text(added.get("run_id")) or None),
                        why=added.get("why") or "",
                    )
        elif person:
            name = "you"
            if person.get("user_id") != user_id:
                # The group is read once for the document, however many tags people added.
                people = _group_people(group_id) if people is None else people
                name = _person_name(user_id, person.get("user_id"), people)
            origin = {"tag": tag, "kind": SOURCE_PERSON, "at": person.get("at"), "label": f"Added by {name}"}
        elif entry.get(SOURCE_FILE_SYNC):
            origin = {"tag": tag, "kind": SOURCE_FILE_SYNC, "label": "Added by File Sync", "at": None}
        else:
            continue
        origins.append(origin)
    return origins


def _remember_tag_origins(user_id, record):
    if not workflow_added_tags(record):
        return
    try:
        origins = resolve_tag_origins(user_id, record)
    except Exception as exc:
        _log_event(
            "[DocumentProvenance] Who added a document's tags could not be resolved; the tags show without it.",
            extra={"error_type": type(exc).__name__}, level=logging.WARNING,
        )
        return
    remembered = getattr(g, _TAG_ORIGINS_STASH, None)
    if not isinstance(remembered, dict):
        remembered = {}
        setattr(g, _TAG_ORIGINS_STASH, remembered)
    remembered[record["id"]] = origins


def remember_document_origin_summary(user_id, record):
    """Resolve what a detail read may say about the document's origin and tags, for the response guard to attach."""
    if not has_request_context():
        return None
    document_id = record.get("id")
    if not isinstance(document_id, str) or not document_id:
        return None
    _remember_tag_origins(user_id, record)
    if document_origin_kind(record) is None:
        return None
    summary = resolve_origin_summary(user_id, record)
    if summary is None:
        return None
    summaries = getattr(g, _SUMMARY_STASH, None)
    if not isinstance(summaries, dict):
        summaries = {}
        setattr(g, _SUMMARY_STASH, summaries)
    summaries[document_id] = summary
    return summary


def _single_filter_value(args, name):
    if args is None:
        return None
    values = args.getlist(name) if hasattr(args, "getlist") else (
        [] if args.get(name) is None else [args.get(name)]
    )
    values = [value for value in values if value != ""]
    if not values:
        return None
    if len(values) > 1:
        raise DocumentOriginFilterError(f"Provide {name} at most once.")
    if not _is_origin_text(values[0]):
        raise DocumentOriginFilterError(f"{name} is invalid.")
    return values[0]


def _workflow_filter(user_id, workflow_id, run_id, group_id, settings, user_roles):
    scope = None
    workflow = _authorized_workflow(user_id, "personal", user_id, workflow_id, settings, user_roles)
    if workflow is not None:
        scope = ("personal", user_id)
    elif group_id:
        workflow = _authorized_workflow(user_id, "group", group_id, workflow_id, settings, user_roles)
        if workflow is not None:
            scope = ("group", group_id)
    if scope is None:
        raise DocumentOriginFilterError(ORIGIN_NOT_FOUND_MESSAGE, 404)
    if run_id is not None and _authorized_run(scope[0], scope[1], workflow, workflow_id, run_id) is None:
        raise DocumentOriginFilterError(ORIGIN_NOT_FOUND_MESSAGE, 404)
    conditions = [
        "c.origin.kind = @origin_kind",
        "c.origin.workflow_scope.type = @origin_scope_type",
        "c.origin.workflow_scope.id = @origin_scope_id",
        "c.origin.workflow_id = @origin_workflow_id",
    ]
    parameters = [
        {"name": "@origin_kind", "value": ORIGIN_KIND_WORKFLOW},
        {"name": "@origin_scope_type", "value": scope[0]},
        {"name": "@origin_scope_id", "value": scope[1]},
        {"name": "@origin_workflow_id", "value": workflow_id},
    ]
    if run_id is not None:
        conditions.append("c.origin.run_id = @origin_run_id")
        parameters.append({"name": "@origin_run_id", "value": run_id})
    return conditions, parameters


def _conversation_filter_allowed(user_id, conversation_id, settings):
    try:
        conversation = _read_conversation(conversation_id)
        if conversation is not None:
            context = _mapping(import_module("functions_collaboration").build_conversation_participation_context(
                user_id, conversation,
            ))
            return bool(context.get("is_owner")) or (
                bool(context.get("collaboration_conversation_id")) and _collaboration_enabled(settings)
            )
        if not _collaboration_enabled(settings):
            return False
        return _participating_collaboration(user_id, conversation_id) is not None
    except _EXPECTED_ACCESS_ERRORS:
        return False
    except Exception as exc:
        _log_event(
            "[DocumentProvenance] A conversation origin filter could not be authorized.",
            extra={"error_type": type(exc).__name__},
            level=logging.WARNING,
        )
        return False


def origin_list_filter(user_id, args, *, group_id=None, settings=None, user_roles=None):
    """Return ``(conditions, parameters)`` for a document list origin filter, or None.

    The caller appends the conditions to its own scoped, parameterized Cosmos query, so the
    filter never widens the list's partition or access scope. Raises DocumentOriginFilterError
    (400 for malformed input, 404 when the reader cannot open the named origin).
    """
    workflow_id = _single_filter_value(args, ORIGIN_WORKFLOW_FILTER_PARAM)
    run_id = _single_filter_value(args, ORIGIN_RUN_FILTER_PARAM)
    conversation_id = _single_filter_value(args, ORIGIN_CONVERSATION_FILTER_PARAM)
    if workflow_id is None and run_id is None and conversation_id is None:
        return None
    if run_id is not None and workflow_id is None:
        raise DocumentOriginFilterError(f"{ORIGIN_RUN_FILTER_PARAM} requires {ORIGIN_WORKFLOW_FILTER_PARAM}.")
    if conversation_id is not None and workflow_id is not None:
        raise DocumentOriginFilterError("Filter documents by a workflow or by a conversation, not both.")
    if settings is None:
        settings = _current_settings()
    if user_roles is None:
        user_roles = _session_user_roles()
    if workflow_id is not None:
        conditions, parameters = _workflow_filter(user_id, workflow_id, run_id, group_id, settings, user_roles)
    else:
        if not _conversation_filter_allowed(user_id, conversation_id, settings):
            raise DocumentOriginFilterError(ORIGIN_NOT_FOUND_MESSAGE, 404)
        conditions = [
            "c.origin.kind = @origin_kind",
            ("(c.origin.conversation_id = @origin_conversation_id "
            "OR c.origin.collaboration_conversation_id = @origin_conversation_id)"),
        ]
        parameters = [
            {"name": "@origin_kind", "value": ORIGIN_KIND_CHAT},
            {"name": "@origin_conversation_id", "value": conversation_id},
        ]
    conditions.append("c.is_current_version = true")
    return conditions, parameters


def origin_filter_requested(args):
    """Return True when a list request names any origin filter parameter."""
    return args is not None and any(name in args for name in ORIGIN_FILTER_PARAMS)
