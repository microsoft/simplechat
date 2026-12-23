# functions_map_artifacts.py
"""Shared maps as records in the documents list: creating the record, who may open the map through it,
and what renaming, deleting and selecting it does.

Every shared map has one documents record (``functions_workspace_artifacts`` describes the shape). Its
id is derived from the map id, so creating it twice finds the first one and nothing has to be looked
up. The record decides who can open the map from Documents: whoever can read the document can view
the map, and whoever could edit it as a document in the workspace that owns it can change it.

``resolve_map_access`` is the only way a route, an agent function or the chat gets the actor for a
map it was asked for by id. The scope sent to the map server always comes from a stored record, a
stored attachment or the conversation, never from the request.

The background work (search summary, duplicate, listing older maps) is in
``functions_map_artifact_jobs``.
"""

import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from azure.cosmos.exceptions import CosmosResourceExistsError, CosmosResourceNotFoundError

from config import (
    ALLOWED_EXTENSIONS,
    cosmos_conversations_container,
    cosmos_group_documents_container,
    cosmos_user_documents_container,
)
from functions_appinsights import log_event
from functions_document_access_index import sync_document_access_index_for_document_fail_open
from functions_document_provenance import chat_upload_origin
from functions_document_usage import USE_KIND_EDITED, USE_KIND_SHOWN, record_document_usage, selected_source_ids
from functions_group import find_group_by_id
from functions_group_document_access import (
    GroupDocumentReadError,
    _group_document_share_status,
    require_group_document_read_context,
)
from functions_notifications import create_notification
from functions_settings import get_settings
from functions_shared_maps import (
    GROUP_RESTORE_ROLES,
    GROUP_WRITE_ROLES,
    MAP_ID_PATTERN,
    VIA_CONVERSATION,
    VIA_DOCUMENT,
    VIA_SHARE,
    VIA_SYSTEM,
    MapActor,
    MapServerClient,
    SharedMapError,
    get_shared_map_server_config,
    require_shared_map_server_config,
    resolve_map_actor,
)
from functions_workspace_artifacts import (
    ARTIFACT_DOCUMENT_KIND,
    ARTIFACT_TYPE_MAP,
    ArtifactOperationError,
    build_artifact_file_name,
    is_artifact_document,
    register_artifact_handler,
)
from utils_cache import invalidate_document_cache


# Fixed for good: a record's id is derived from this and the map id.
MAP_ARTIFACT_NAMESPACE = uuid.UUID("5f1c2a54-0b0e-4f0f-9d3f-6a3f5d2c7b11")
MAP_SYSTEM_TAG = "map"
MAP_LISTED_NOTIFICATION_TYPE = "group_map_listed"
ATTACHED_MAPS_FIELD = "attached_artifacts"
MAX_ATTACHED_MAPS = 10
MAP_TITLE_MAX = 160
# How long a map stays unchanged before its search summary is rebuilt, so a burst of edits costs one.
SUMMARY_QUIET_SECONDS = 30
WORKSPACE_PERSONAL = "personal"
WORKSPACE_GROUP_PREFIX = "group:"

NOT_FOUND = (404, "not_found", "Map not found.")


@dataclass(frozen=True)
class MapAccess:
    """How one person may open one map.

    ``actor`` is who the map server is called for. ``via`` says how the person reached the map, and
    ``owner_scope`` whose map it is, which differ when it was shared or attached to a conversation.
    When ``live`` is false the person sees the version in ``pinned_version`` and nothing newer.
    """

    actor: MapActor
    via: str
    owner_scope: str
    live: bool = True
    pinned_version: Optional[int] = None
    frozen_reason: str = ""
    frozen_title: str = ""

    @property
    def can_write(self) -> bool:
        return self.live and self.actor.can_write

    @property
    def can_restore(self) -> bool:
        return self.can_write and self.actor.can_restore

    def version_to_show(self, requested: Optional[int]) -> Optional[int]:
        if self.live or self.pinned_version is None:
            return requested
        return min(requested, self.pinned_version) if requested else self.pinned_version

    def public_view(self) -> Dict[str, Any]:
        """What the browser needs to know. It holds no scope and no ids."""
        return {
            "via": self.via,
            "live": self.live,
            "can_write": self.can_write,
            "frozen_reason": self.frozen_reason,
        }


# --- The record -----------------------------------------------------------------------------------


def map_document_id(map_id: str) -> str:
    return str(uuid.uuid5(MAP_ARTIFACT_NAMESPACE, map_id))


def scope_parts(scope: str):
    kind, _, identifier = str(scope or "").partition(":")
    if kind not in ("user", "group") or not identifier:
        raise ValueError("Unknown map scope.")
    return kind, identifier


def documents_container(scope_kind: str):
    return cosmos_group_documents_container if scope_kind == "group" else cosmos_user_documents_container


def record_scope(document: Mapping) -> str:
    return f"group:{document['group_id']}" if document.get("group_id") else f"user:{document['user_id']}"


def record_container(document: Mapping):
    return documents_container("group" if document.get("group_id") else "user")


def record_map_id(document: Any) -> str:
    """The map a record stands for, or an empty string when it isn't a map's record."""
    if not is_artifact_document(document) or document.get("artifact_type") != ARTIFACT_TYPE_MAP:
        return ""
    map_id = str((document.get("artifact_ref") or {}).get("map_id") or "")
    return map_id if MAP_ID_PATTERN.fullmatch(map_id) else ""


def read_map_record(map_id: str, scope: str) -> Optional[Dict[str, Any]]:
    """The map's record, or None. A record in another scope's hands is never returned."""
    document_id = map_document_id(map_id)
    try:
        document = documents_container(scope_parts(scope)[0]).read_item(item=document_id, partition_key=document_id)
    except CosmosResourceNotFoundError:
        return None
    return document if record_map_id(document) == map_id and record_scope(document) == scope else None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def time_text(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def map_title_fields(title: Any) -> Dict[str, str]:
    title = str(title or "").strip()[:MAP_TITLE_MAX] or "Shared map"
    return {"title": title, "file_name": build_artifact_file_name(title, ALLOWED_EXTENSIONS)}


def build_map_record(
    map_id: str, scope: str, *, title: str, version: int, user_id: str,
    origin: Optional[Dict[str, Any]] = None, derived_from: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    kind, owner_id = scope_parts(scope)
    document_id = map_document_id(map_id)
    now = utc_now()
    record = {
        "id": document_id,
        "type": "document_metadata",
        "document_kind": ARTIFACT_DOCUMENT_KIND,
        "artifact_type": ARTIFACT_TYPE_MAP,
        "artifact_ref": {"kind": "shared_map", "map_id": map_id},
        "artifact_version": int(version),
        "artifact_indexed_version": 0,
        "artifact_refresh_after": time_text(now + timedelta(seconds=SUMMARY_QUIET_SECONDS)),
        **map_title_fields(title),
        "revision_family_id": document_id,
        "version": 1,
        "is_current_version": True,
        "search_visibility_state": "active",
        "status": "Processing complete",
        "percentage_complete": 100,
        "num_chunks": 1,
        "number_of_pages": 1,
        "tags": [MAP_SYSTEM_TAG],
        "system_tags": [MAP_SYSTEM_TAG],
        "authors": [],
        "keywords": [],
        "abstract": "",
        "document_classification": "None",
        "enhanced_citations": False,
        "upload_date": time_text(now),
        "last_updated": time_text(now),
        "user_id": user_id if kind == "group" else owner_id,
    }
    if kind == "group":
        record.update({"group_id": owner_id, "shared_group_ids": []})
    else:
        record["shared_user_ids"] = []
    if origin:
        record["origin"] = origin
    if derived_from:
        record["derived_from"] = derived_from
    return record


def save_new_map_record(record: Dict[str, Any]) -> bool:
    """Create the record. False when the map already has one."""
    try:
        saved = record_container(record).create_item(body=record)
    except CosmosResourceExistsError:
        return False
    sync_document_access_index_for_document_fail_open(saved if isinstance(saved, dict) else record, operation="upsert")
    invalidate_record_cache(record)
    return True


def invalidate_record_cache(record: Mapping) -> None:
    group_id = record.get("group_id")
    invalidate_document_cache(record["id"], user_id=None if group_id else record.get("user_id"), group_id=group_id)


def list_new_map(actor: MapActor, details: Mapping) -> None:
    """Give a map an agent just made its record, and tell the group. Never fails the map itself.

    A map missed here is listed by the daily job in ``functions_map_artifact_jobs``.
    """
    map_id = str(details.get("map_id") or "")
    try:
        conversation = actor.conversation or {}
        record = build_map_record(
            map_id, actor.scope, title=details.get("title"), version=int(details.get("version") or 1),
            user_id=actor.user_id,
            origin=chat_upload_origin(
                conversation_id=actor.conversation_id,
                message_id=actor.message_id or None,
                collaboration_conversation_id=conversation.get("collaboration_conversation_id"),
            ),
        )
        if save_new_map_record(record):
            notify_group_of_map(record, actor.display_name)
        record_map_use(conversation, record["id"], USE_KIND_EDITED, message_id=actor.message_id)
    except Exception as exc:
        log_event(
            "[MAP_ARTIFACTS] A new map couldn't be listed in Documents. The daily job lists it later.",
            extra={"map_id": map_id, "error_type": type(exc).__name__},
            level=logging.WARNING,
        )


def group_reviewer_ids(group_id: str) -> List[str]:
    """The group's Owner and Admins."""
    group = find_group_by_id(group_id) or {}
    candidates = [(group.get("owner") or {}).get("id"), *(group.get("admins") or [])]
    return list(dict.fromkeys(candidate for candidate in candidates if isinstance(candidate, str) and candidate))


def group_documents_link(group_id: str, document_id: str = "") -> str:
    link = f"/v2/groups/{quote(group_id, safe='')}/documents"
    return f"{link}?document_id={quote(document_id, safe='')}" if document_id else link


def notify_group_of_map(record: Mapping, made_by: str = "") -> None:
    """Tell a group's Owner and Admins, once each, that a map was added to its documents."""
    group_id = record.get("group_id")
    if not group_id:
        return
    group = find_group_by_id(group_id) or {}
    who = made_by or "Someone"
    for user_id in group_reviewer_ids(group_id):
        create_notification(
            user_id=user_id,
            notification_type=MAP_LISTED_NOTIFICATION_TYPE,
            title="Map added to group documents",
            message=f"{who} made the map \"{record['title']}\" in {group.get('name') or 'your group'}.",
            link_url=group_documents_link(group_id, record["id"]),
            link_context={"workspace_type": "group", "group_id": group_id, "document_id": record["id"]},
            metadata={"document_id": record["id"], "group_id": group_id},
            idempotency_key=f"{MAP_LISTED_NOTIFICATION_TYPE}:{record['id']}:{user_id}",
        )


def record_map_use(conversation: Any, document_id: str, use_kind: str, *, message_id: str = "") -> None:
    if isinstance(conversation, Mapping):
        record_document_usage(conversation, [document_id], use_kind, message_id=message_id or None)


def note_map_changed(actor: MapActor, map_id: str, version: int) -> None:
    """After an agent's write: the summary is behind, and this conversation edited the map."""
    document_id = map_document_id(map_id)
    now = utc_now()
    try:
        patch_map_record(actor.scope, document_id, {
            "artifact_version": int(version),
            "artifact_refresh_after": time_text(now + timedelta(seconds=SUMMARY_QUIET_SECONDS)),
            "last_updated": time_text(now),
        }, only_if=f"c.artifact_version < {int(version)}")
        record_map_use(actor.conversation, document_id, USE_KIND_EDITED, message_id=actor.message_id)
    except Exception as exc:
        log_event(
            "[MAP_ARTIFACTS] A map's record couldn't be marked as changed. The daily job corrects it.",
            extra={"document_id": document_id, "error_type": type(exc).__name__},
            level=logging.WARNING,
        )


def patch_map_record(scope: str, document_id: str, values: Dict[str, Any], *, only_if: str = "") -> bool:
    """Set a few fields without reading the record. False when it's gone or ``only_if`` doesn't hold."""
    try:
        documents_container(scope_parts(scope)[0]).patch_item(
            item=document_id, partition_key=document_id,
            patch_operations=[{"op": "set", "path": f"/{name}", "value": value} for name, value in values.items()],
            filter_predicate=f"FROM c WHERE {only_if or 'IS_DEFINED(c.id)'}",
        )
        return True
    except Exception as exc:
        if getattr(exc, "status_code", None) in (404, 412):
            return False
        raise


# --- Access ---------------------------------------------------------------------------------------


def _refuse(answer=NOT_FOUND):
    raise SharedMapError(*answer)


def _personal_access(user_id: str, document: Mapping) -> Optional[Dict[str, Any]]:
    if document.get("user_id") == user_id:
        return {"via": VIA_DOCUMENT, "can_write": True, "can_restore": True}
    if any(entry in (user_id, f"{user_id},approved") for entry in document.get("shared_user_ids") or []):
        return {"via": VIA_SHARE, "can_write": False}
    return None


def _group_access(user_id: str, document: Mapping, group_id: str) -> Optional[Dict[str, Any]]:
    try:
        group, role = require_group_document_read_context(user_id, group_id)
    except GroupDocumentReadError:
        return None
    status = _group_document_share_status(document, group_id)
    if status == "owner":
        can_write = role in GROUP_WRITE_ROLES and group.get("status", "active") == "active"
        return {"via": VIA_DOCUMENT, "can_write": can_write, "can_restore": can_write and role in GROUP_RESTORE_ROLES}
    return {"via": VIA_SHARE, "can_write": False} if status == "approved" else None


def _candidate_groups(document: Mapping) -> List[str]:
    shared = [str(entry).split(",", 1)[0] for entry in document.get("shared_group_ids") or []]
    return list(dict.fromkeys([document["group_id"], *(group_id for group_id in shared if group_id)]))


def document_map_access(user_id: str, document: Mapping, workspace: str = "") -> Optional[Dict[str, Any]]:
    """How a person can read a map's record: ``via``, ``can_write`` and the workspace, or None.

    ``workspace`` is ``personal`` or ``group:<id>``, and narrows the check to that workspace. Without
    it, any workspace that gives the person access counts, the one that owns the map first.
    """
    if not document.get("group_id"):
        if workspace not in ("", WORKSPACE_PERSONAL) or not get_settings().get("enable_user_workspace", False):
            return None
        access = _personal_access(user_id, document)
        return {**access, "workspace": WORKSPACE_PERSONAL} if access else None
    if workspace and not workspace.startswith(WORKSPACE_GROUP_PREFIX):
        return None
    groups = [workspace[len(WORKSPACE_GROUP_PREFIX):]] if workspace else _candidate_groups(document)
    for group_id in groups:
        access = _group_access(user_id, document, group_id)
        if access:
            return {**access, "workspace": f"{WORKSPACE_GROUP_PREFIX}{group_id}", "group_id": group_id}
    return None


def read_map_document(document_id: str, workspace: str = "") -> Optional[Dict[str, Any]]:
    """A map's record by document id. Reading it grants nothing: check ``document_map_access``."""
    containers = (
        [cosmos_user_documents_container] if workspace == WORKSPACE_PERSONAL
        else [cosmos_group_documents_container] if workspace
        else [cosmos_user_documents_container, cosmos_group_documents_container]
    )
    for container in containers:
        try:
            document = container.read_item(item=document_id, partition_key=document_id)
        except CosmosResourceNotFoundError:
            continue
        return document if record_map_id(document) else None
    return None


def attached_maps(conversation: Any) -> List[Dict[str, Any]]:
    """The maps from Documents that a conversation shows, as stored on it."""
    items = conversation.get(ATTACHED_MAPS_FIELD) if isinstance(conversation, Mapping) else None
    return [
        item for item in items or []
        if isinstance(item, Mapping) and item.get("artifact_type") == ARTIFACT_TYPE_MAP
        and MAP_ID_PATTERN.fullmatch(str(item.get("map_id") or ""))
    ]


def _attached_access(actor: MapActor, attachment: Mapping) -> MapAccess:
    """A map from another scope that a conversation shows.

    It stays live while the person can still read its record. After the map was deleted, or is no
    longer shared with them, they keep the version this conversation last showed.
    """
    scope = attachment["owner_scope"]
    reader = replace(actor, scope=scope, can_write=False, can_restore=False)
    record = read_map_record(attachment["map_id"], scope)
    if record is not None and document_map_access(actor.user_id, record):
        return MapAccess(actor=reader, via=VIA_CONVERSATION, owner_scope=scope)
    return MapAccess(
        actor=reader, via=VIA_CONVERSATION, owner_scope=scope, live=False,
        pinned_version=max(1, int(attachment.get("last_shown_version") or 1)),
        frozen_reason="unshared" if record is not None else "deleted",
        frozen_title=str(attachment.get("title") or "Shared map"),
    )


def conversation_map_access(actor: MapActor, map_id: str) -> MapAccess:
    """Access to a map asked for in a conversation the person can open."""
    attachment = next((item for item in attached_maps(actor.conversation) if item["map_id"] == map_id), None)
    if attachment is not None and attachment.get("owner_scope") != actor.scope:
        return _attached_access(actor, attachment)
    return MapAccess(actor=actor, via=VIA_CONVERSATION, owner_scope=actor.scope)


def resolve_map_access(
    user_id: str,
    map_id: str,
    *,
    conversation_id: str = "",
    document_id: str = "",
    workspace: str = "",
    display_name: str = "",
) -> MapAccess:
    """How a person may open a map, through a conversation or through its record. Raises SharedMapError."""
    user_id = str(user_id or "").strip()
    if not user_id:
        raise SharedMapError(401, "not_signed_in", "Sign in to use shared maps.")
    if not document_id:
        return conversation_map_access(
            resolve_map_actor(user_id, conversation_id, display_name=display_name), map_id,
        )
    document = read_map_document(document_id, workspace)
    # One answer for a missing record, another map's record and no access, so none is confirmed.
    if document is None or record_map_id(document) != map_id:
        _refuse()
    access = document_map_access(user_id, document, workspace)
    if access is None:
        _refuse()
    scope = record_scope(document)
    return MapAccess(
        actor=MapActor(
            user_id=user_id, scope=scope, can_write=access["can_write"], display_name=display_name, via=access["via"],
            can_restore=access.get("can_restore", False),
        ),
        via=access["via"], owner_scope=scope,
    )


def system_actor(scope: str) -> MapActor:
    """Reads for a background job. The map server refuses every write from it."""
    return MapActor(user_id="simplechat-background", scope=scope, can_write=False, via=VIA_SYSTEM)


# --- Maps in a conversation -----------------------------------------------------------------------


def _find_selected_map_records(document_ids: List[str]) -> List[Dict[str, Any]]:
    found = []
    for container in (cosmos_user_documents_container, cosmos_group_documents_container):
        found.extend(container.query_items(
            query=(
                "SELECT * FROM c WHERE ARRAY_CONTAINS(@document_ids, c.id) "
                "AND c.document_kind = @document_kind AND c.artifact_type = @artifact_type"
            ),
            parameters=[
                {"name": "@document_ids", "value": document_ids},
                {"name": "@document_kind", "value": ARTIFACT_DOCUMENT_KIND},
                {"name": "@artifact_type", "value": ARTIFACT_TYPE_MAP},
            ],
            enable_cross_partition_query=True,
        ))
    return [document for document in found if record_map_id(document)]


def _save_attachments(conversation: Dict[str, Any], attachments: List[Dict[str, Any]]) -> None:
    # The turn saves this same conversation record later, so the change has to be in both places.
    conversation[ATTACHED_MAPS_FIELD] = attachments
    try:
        cosmos_conversations_container.patch_item(
            item=conversation["id"], partition_key=conversation["id"],
            patch_operations=[{"op": "set", "path": f"/{ATTACHED_MAPS_FIELD}", "value": attachments}],
        )
    except CosmosResourceNotFoundError:
        # A new conversation is saved for the first time at the end of its turn.
        pass


def attach_selected_maps(
    conversation: Dict[str, Any], user_id: str, user_metadata: Any, *,
    message_id: str = "", selected_document_ids: Optional[List[str]] = None,
) -> None:
    """Show the maps a person selected for a question in the conversation. Never fails a turn.

    When the person can change the map and the conversation is in the map's own scope, the map server
    links the two, so an agent there adds to the same map. Otherwise the conversation shows it read-only.
    """
    try:
        document_ids = selected_source_ids(user_metadata, selected_document_ids)
        config = get_shared_map_server_config() if document_ids else None
        if config is None:
            return
        records = _find_selected_map_records(document_ids)
        if not records:
            return
        actor = resolve_map_actor(user_id, conversation.get("id"), message_id=message_id)
        client = MapServerClient(config)
        attachments = [dict(item) for item in attached_maps(conversation)]
        before = [dict(item) for item in attachments]
        for record in records:
            access = document_map_access(user_id, record)
            if access is None:
                continue
            map_id, scope = record_map_id(record), record_scope(record)
            record_map_use(conversation, record["id"], USE_KIND_SHOWN, message_id=message_id)
            if scope == actor.scope and actor.can_write and access["can_write"]:
                client.link_conversation(actor, map_id, actor.conversation_id)
                continue
            known = next((item for item in attachments if item["map_id"] == map_id), None)
            if known is None:
                if len(attachments) >= MAX_ATTACHED_MAPS:
                    continue
                known = {
                    "artifact_type": ARTIFACT_TYPE_MAP, "document_id": record["id"], "map_id": map_id,
                    "owner_scope": scope,
                }
                attachments.append(known)
            known.update({
                "title": record["title"],
                "last_shown_version": max(int(known.get("last_shown_version") or 1), int(record["artifact_version"] or 1)),
            })
        if attachments != before:
            _save_attachments(conversation, attachments)
    except Exception as exc:
        log_event(
            "[MAP_ARTIFACTS] The selected maps couldn't be attached to a conversation.",
            extra={"conversation_id": (conversation or {}).get("id"), "error_type": type(exc).__name__},
            level=logging.WARNING,
        )


def note_map_shown(access: MapAccess, map_id: str, version: int) -> None:
    """Remember the newest version a conversation showed of an attached map. That is the copy it keeps."""
    conversation = access.actor.conversation
    if not access.live or not isinstance(conversation, dict):
        return
    attachments = [dict(item) for item in attached_maps(conversation)]
    for item in attachments:
        if item["map_id"] == map_id and int(version) > int(item.get("last_shown_version") or 0):
            item["last_shown_version"] = int(version)
            try:
                _save_attachments(conversation, attachments)
            except Exception as exc:
                log_event(
                    "[MAP_ARTIFACTS] The version a conversation showed couldn't be saved.",
                    extra={"conversation_id": conversation.get("id"), "error_type": type(exc).__name__},
                    level=logging.WARNING,
                )
            return


def list_attached_maps(client: MapServerClient, actor: MapActor) -> List[Dict[str, Any]]:
    """The conversation's attached maps, in the shape of the map server's list items."""
    items = []
    for attachment in attached_maps(actor.conversation):
        if attachment.get("owner_scope") == actor.scope:
            access = MapAccess(actor=actor, via=VIA_CONVERSATION, owner_scope=actor.scope)
        else:
            access = _attached_access(actor, attachment)
        item = {
            "map_id": attachment["map_id"],
            "title": attachment.get("title") or "Shared map",
            "version": access.pinned_version or int(attachment.get("last_shown_version") or 1),
            "attached": True,
            "document_id": attachment["document_id"],
            "access": access.public_view(),
        }
        if access.live:
            try:
                details = client.get_map(access.actor, attachment["map_id"]) or {}
            except SharedMapError:
                continue
            current = next(
                (phase for phase in details.get("phases") or [] if phase.get("id") == details.get("current_phase_id")), {},
            )
            item.update({
                "title": details.get("title") or item["title"],
                "version": details.get("version"),
                "counts": details.get("counts") or {},
                "current_phase": {key: current.get(key) for key in ("id", "name", "color")},
                "updated_at": details.get("updated_at"),
                "archived": bool(details.get("archived")),
            })
        items.append(item)
    return items


# --- Renaming and deleting ------------------------------------------------------------------------


def _as_refusal(exc: SharedMapError, prefix: str) -> ArtifactOperationError:
    return ArtifactOperationError(f"{prefix} {exc.message}", status_code=exc.status, code=exc.code)


def _editor(document: Mapping, user_id: str) -> MapActor:
    """The person changing the record. The document route already checked that they may."""
    return MapActor(user_id=user_id, scope=record_scope(document), can_write=True, via=VIA_DOCUMENT)


def rename_map(document: Mapping, user_id: str, title: str) -> Dict[str, Any]:
    if not document.get("group_id") and document.get("user_id") != user_id:
        raise ArtifactOperationError("Only the map's owner can rename it.", status_code=403, code="read_only")
    if len(title) > MAP_TITLE_MAX:
        raise ArtifactOperationError(f"A map's title can have up to {MAP_TITLE_MAX} characters.")
    try:
        details = MapServerClient(require_shared_map_server_config()).update_map(
            _editor(document, user_id), record_map_id(document), {"title": title},
        )
    except SharedMapError as exc:
        raise _as_refusal(exc, "The map wasn't renamed.") from exc
    return {
        **map_title_fields(details.get("title")),
        "artifact_version": int(details.get("version") or document.get("artifact_version") or 1),
        "artifact_refresh_after": time_text(utc_now() + timedelta(seconds=SUMMARY_QUIET_SECONDS)),
    }


def archive_deleted_map(document: Mapping, user_id: str) -> None:
    """Stop the map before its record goes. Conversations that used it keep showing its last version."""
    try:
        MapServerClient(require_shared_map_server_config()).archive_map(
            _editor(document, user_id), record_map_id(document),
        )
    except SharedMapError as exc:
        if exc.status == 404:
            # The map is already gone from the map server, so only the record is left to remove.
            return
        raise _as_refusal(exc, "The map wasn't deleted.") from exc


register_artifact_handler(ARTIFACT_TYPE_MAP, on_delete=archive_deleted_map, on_rename=rename_map)
