# functions_map_artifact_jobs.py
"""Background work for shared maps listed in Documents.

* **Summary.** A map is searchable through one chunk of text built from its title, description,
  phases and places. A change to the map marks its record as behind; once the map has been quiet for
  a moment the text is rebuilt, so a burst of edits costs one rebuild.
* **Duplicate.** The copy is a new map owned by whoever asked. It is filled in the background from
  what the source showed, and picks up where it left off if the process stops half way.
* **Reconcile.** Once a day every map on the map server is checked: one with no record gets one,
  which is how maps made before this feature are listed, and one that changed unnoticed is marked.

Reading a map for a job uses the map's own scope with ``via: system``, which can't write.
"""

import json
import logging
import uuid
from collections import Counter
from collections.abc import Mapping
from datetime import timedelta
from typing import Any, Dict, Iterator, List, Optional

from functions_appinsights import log_event
from functions_artifact_search import (
    SEARCH_EXCLUDED_FIELD,
    STILL_SEARCHABLE_CONDITION,
    SUMMARY_DUE_CONDITION,
    get_artifact_search_types,
)
from functions_document_provenance import chat_upload_origin
from functions_document_revisions import _upsert_document_and_sync_access_index
from functions_documents import delete_document_chunks, save_chunks
from functions_map_artifacts import (
    MAP_LISTED_NOTIFICATION_TYPE,
    MAP_TITLE_MAX,
    build_map_record,
    document_map_access,
    documents_container,
    group_documents_link,
    group_reviewer_ids,
    invalidate_record_cache,
    map_title_fields,
    patch_map_record,
    read_map_document,
    read_map_record,
    record_container,
    record_map_id,
    record_scope,
    save_new_map_record,
    scope_parts,
    system_actor,
    time_text,
    utc_now,
)
from functions_group import find_group_by_id
from functions_notifications import create_notification
from functions_map_layer_access import split_layers
from functions_settings import get_settings
from functions_shared_maps import (
    ARTIFACT_SERVER_VERSION,
    VIA_DOCUMENT,
    MapActor,
    MapServerClient,
    SharedMapError,
    get_shared_map_server_config,
    require_shared_map_server_config,
)
from functions_workspace_artifacts import ARTIFACT_DOCUMENT_KIND, ARTIFACT_TYPE_MAP, ArtifactOperationError
from map_layer_contract import LAYER_FIELDS


SUMMARY_FEATURE_LIMIT = 300
SUMMARY_TEXT_LIMIT = 12_000
SUMMARY_KEYWORD_LIMIT = 20
SUMMARY_ABSTRACT_LIMIT = 1_000
REFRESH_BATCH = 20
REFRESH_RETRY_MINUTES = 10
COPY_BATCH = 5
COPY_FEATURES_PER_CALL = 40
COPY_LEASE_MINUTES = 10
COPY_ATTEMPTS = 5
COPY_STATUS_RUNNING = "Copying the map"
COPY_STATUS_FAILED = "Error: the map couldn't be copied. Delete it and duplicate the original again."
COPIED_FEATURE_FIELDS = (
    "kind", "geometry", "label", "category", "description", "observed_at", "source", "media", "fields", "style",
)


# --- The search summary ---------------------------------------------------------------------------


def _iter_features(client: MapServerClient, actor: MapActor, map_id: str, *, status: str = "active") -> Iterator[Dict[str, Any]]:
    cursor = ""
    while True:
        page = client.list_features(actor, map_id, cursor=cursor, limit=200, status=status) or {}
        yield from page.get("items") or []
        cursor = str(page.get("next_cursor") or "")
        if not cursor:
            return


def _list_layers(client: MapServerClient, actor: MapActor, map_id: str) -> List[Dict[str, Any]]:
    return (client.list_layers(actor, map_id) or {}).get("items") or []


def _positions(coordinates: Any) -> Iterator[List[float]]:
    if isinstance(coordinates, list) and coordinates:
        if isinstance(coordinates[0], (int, float)):
            yield coordinates
        else:
            for part in coordinates:
                yield from _positions(part)


def _bounds_text(features: List[Mapping]) -> str:
    points = [point for feature in features for point in _positions((feature.get("geometry") or {}).get("coordinates"))]
    if not points:
        return ""
    longitudes, latitudes = [point[0] for point in points], [point[1] for point in points]
    return (
        f"Extent: latitude {min(latitudes):.3f} to {max(latitudes):.3f}, "
        f"longitude {min(longitudes):.3f} to {max(longitudes):.3f}."
    )


def _layer_text(layer: Mapping) -> str:
    title = str(layer.get("title") or "").strip()
    dates = [str(layer[name]) for name in ("acquired_at", "acquired_from", "acquired_to") if layer.get(name)]
    return f"- {title} ({' to '.join(dates)})" if title and dates else f"- {title}" if title else ""


def build_map_summary(details: Mapping, features: List[Mapping], total: int) -> str:
    """The text a map is found by. Places are listed until the text is full, then counted."""
    phases = {phase.get("id"): phase for phase in details.get("phases") or []}
    lines = [f"Map: {details.get('title')}"]
    if details.get("description"):
        lines.append(str(details["description"]))
    lines.append(f"{total} {'place, route or area' if total == 1 else 'places, routes and areas'} on the map.")
    if phases:
        lines.append("Phases:")
        for phase in phases.values():
            note = f": {phase['description']}" if phase.get("description") else ""
            lines.append(f"- {phase.get('name')}{note}")
    categories = Counter(feature["category"] for feature in features if feature.get("category"))
    if categories:
        lines.append("Categories: " + ", ".join(f"{name} ({count})" for name, count in categories.most_common(30)) + ".")
    bounds = _bounds_text(features)
    if bounds:
        lines.append(bounds)
    # Everyone who can find the map reads the same text, so it names only the layers that everyone may see.
    shown, _hidden = split_layers(details.get("layers"), "")
    layers = [text for text in (_layer_text(layer) for layer in shown if isinstance(layer, Mapping)) if text]
    if layers:
        lines.extend(["Imagery layers:", *layers])

    listed = 0
    length = sum(len(line) + 1 for line in lines)
    if features:
        lines.append("On the map:")
        length += 12
    for feature in features:
        parts = [str(feature.get("label") or "")]
        if feature.get("category"):
            parts.append(f"({feature['category']})")
        phase_name = (phases.get(feature.get("phase_id")) or {}).get("name")
        if phase_name and len(phases) > 1:
            parts.append(f"[{phase_name}]")
        line = f"- {' '.join(parts)}"
        if feature.get("description"):
            line += f": {' '.join(str(feature['description']).split())}"
        if length + len(line) + 1 > SUMMARY_TEXT_LIMIT - 60:
            break
        lines.append(line)
        length += len(line) + 1
        listed += 1
    if total > listed:
        lines.append(f"{total - listed} more on the map.")
    return "\n".join(lines)[:SUMMARY_TEXT_LIMIT]


def _described_fields(details: Mapping, record: Mapping) -> Dict[str, Any]:
    """The record's title, abstract and keywords from the map.

    The title is always the map's. A person can edit the abstract and keywords on the record, so those
    follow the map only while they still hold what the map last put there.
    """
    synced = record.get("artifact_synced") or {}
    from_map = {
        "abstract": str(details.get("description") or "")[:SUMMARY_ABSTRACT_LIMIT],
        "keywords": list(dict.fromkeys(
            str(phase["name"]) for phase in details.get("phases") or [] if phase.get("name")
        ))[:SUMMARY_KEYWORD_LIMIT],
    }
    fields = map_title_fields(details.get("title"))
    for name, value in from_map.items():
        if (record.get(name) or type(value)()) == (synced.get(name) or type(value)()):
            fields[name] = value
    fields["artifact_synced"] = from_map
    return fields


def refresh_map_record(client: MapServerClient, record: Mapping, *, searchable: bool = True) -> None:
    """Rebuild one map's summary, and its record's title and description.

    A map whose kind is left out of search keeps its title and description current and has no summary.
    """
    scope, map_id, document_id = record_scope(record), record_map_id(record), record["id"]
    actor = system_actor(scope)
    details = client.get_map(actor, map_id) or {}
    version = int(details.get("version") or 1)
    if details.get("layer_count"):
        details["layers"] = _list_layers(client, actor, map_id)
    page = client.list_features(actor, map_id, limit=SUMMARY_FEATURE_LIMIT) or {}
    text = build_map_summary(details, page.get("items") or [], int(page.get("total") or 0))

    fields = _described_fields(details, record)
    if any(record.get(name) != value for name, value in fields.items()):
        # Replaces the exact record that was read: an edit made meanwhile wins, and this runs again.
        saved = _upsert_document_and_sync_access_index(
            record_container(record), {**record, **fields}, "upsert", strict=True,
        )
        invalidate_record_cache(saved)
    group_id = record.get("group_id")
    if searchable:
        save_chunks(text, 1, fields["file_name"], record.get("user_id"), document_id, group_id=group_id)
    else:
        delete_document_chunks(document_id, group_id=group_id)
    # The chunk counts only once it is saved, so a failure before this line is tried again.
    if not patch_map_record(scope, document_id, {
        "artifact_version": version, "artifact_indexed_version": version, SEARCH_EXCLUDED_FIELD: not searchable,
    }, only_if=f"c.artifact_version <= {version}"):
        if read_map_record(map_id, scope) is None:
            # The map was deleted while its summary was being saved.
            delete_document_chunks(document_id, group_id=group_id)
            return
        patch_map_record(scope, document_id, {
            "artifact_indexed_version": version, SEARCH_EXCLUDED_FIELD: not searchable,
        })
    invalidate_record_cache(record)


def _due_records(condition: str, limit: int, *extra: Dict[str, Any]) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for kind in ("user", "group"):
        records.extend(documents_container(kind).query_items(
            query=(
                f"SELECT TOP {int(limit)} * FROM c WHERE c.document_kind = @document_kind "
                f"AND c.artifact_type = @artifact_type AND {condition}"
            ),
            parameters=[
                {"name": "@document_kind", "value": ARTIFACT_DOCUMENT_KIND},
                {"name": "@artifact_type", "value": ARTIFACT_TYPE_MAP},
                {"name": "@now", "value": time_text(utc_now())},
                *extra,
            ],
            enable_cross_partition_query=True,
        ))
    return [record for record in records if record_map_id(record)]


def remove_excluded_map_summaries() -> int:
    """Take maps out of search when the administrator left them out. Doesn't need the map server."""
    if ARTIFACT_TYPE_MAP in get_artifact_search_types(get_settings()):
        return 0
    removed = 0
    for record in _due_records(STILL_SEARCHABLE_CONDITION, REFRESH_BATCH):
        try:
            delete_document_chunks(record["id"], group_id=record.get("group_id"))
            patch_map_record(record_scope(record), record["id"], {SEARCH_EXCLUDED_FIELD: True})
            removed += 1
        except Exception as exc:
            log_event(
                "[MAP_ARTIFACTS] A map couldn't be taken out of search. It is tried again later.",
                extra={"document_id": record["id"], "error_type": type(exc).__name__},
                level=logging.WARNING,
            )
    return removed


def refresh_due_map_records() -> Dict[str, int]:
    """Rebuild the summaries of maps that changed and have been quiet since, and follow the search setting."""
    summary = {"due": 0, "refreshed": 0, "failed": 0}
    config = get_shared_map_server_config()
    if config is None:
        return summary
    client = MapServerClient(config)
    searchable_types = get_artifact_search_types(get_settings())
    due = _due_records(
        SUMMARY_DUE_CONDITION, REFRESH_BATCH, {"name": "@searchable_types", "value": searchable_types},
    )
    summary["due"] = len(due)
    for record in due:
        try:
            refresh_map_record(client, record, searchable=ARTIFACT_TYPE_MAP in searchable_types)
            summary["refreshed"] += 1
        except Exception as exc:
            summary["failed"] += 1
            log_event(
                "[MAP_ARTIFACTS] A map's search summary couldn't be rebuilt. It is tried again later.",
                extra={"document_id": record["id"], "error_type": type(exc).__name__},
                level=logging.WARNING,
            )
            _postpone(record)
    return summary


def _postpone(record: Mapping) -> None:
    try:
        patch_map_record(record_scope(record), record["id"], {
            "artifact_refresh_after": time_text(utc_now() + timedelta(minutes=REFRESH_RETRY_MINUTES)),
        })
    except Exception as exc:
        log_event(
            "[MAP_ARTIFACTS] A map's next summary attempt couldn't be scheduled.",
            extra={"document_id": record["id"], "error_type": type(exc).__name__},
            level=logging.WARNING,
        )


# --- Duplicate ------------------------------------------------------------------------------------


def _duplicate_scope(user_id: str, access: Mapping) -> str:
    """Where a copy goes: the group the person is working in, or their own documents."""
    group_id = access.get("group_id")
    if not group_id:
        return f"user:{user_id}"
    # A group's own map says whether the person can add to the group. For a map shared into the
    # group that right has to be checked on the group itself.
    from_group = {"group_id": group_id}
    own = document_map_access(user_id, from_group, f"group:{group_id}")
    if not own or not own["can_write"]:
        raise ArtifactOperationError(
            "Only a group Owner, Admin or Document Manager can add a copy to this group.",
            status_code=403, code="read_only",
        )
    return f"group:{group_id}"


def duplicate_map(user_id: str, document_id: str, workspace: str, *, display_name: str = "") -> Dict[str, Any]:
    """Start a copy of a map the person can view, in their own workspace. Returns the new record."""
    source = read_map_document(document_id, workspace)
    access = document_map_access(user_id, source, workspace) if source else None
    if access is None:
        raise ArtifactOperationError("Document not found or access denied.", status_code=404, code="not_found")
    if source.get("artifact_copy"):
        raise ArtifactOperationError("This map is still being copied. Try again when it's ready.", status_code=409)
    scope = _duplicate_scope(user_id, access)
    try:
        client = MapServerClient(require_shared_map_server_config())
        client.require_artifact_support()
        reader = system_actor(record_scope(source))
        details = client.get_map(reader, record_map_id(source)) or {}
        phases = details.get("phases") or [{}]
        created = client.create_map(
            MapActor(user_id=user_id, scope=scope, can_write=True, display_name=display_name, via=VIA_DOCUMENT),
            {
                "title": f"{str(details.get('title') or 'Shared map')[:MAP_TITLE_MAX - 7]} (copy)",
                "description": details.get("description") or "",
                "basemap": details.get("basemap") or "",
                "first_phase_name": phases[0].get("name") or "",
                "first_phase_description": phases[0].get("description") or "",
            },
        )
    except SharedMapError as exc:
        raise ArtifactOperationError(
            f"The map wasn't duplicated. {exc.message}", status_code=exc.status, code=exc.code,
        ) from exc

    record = build_map_record(
        created["map_id"], scope, title=created.get("title"), version=0, user_id=user_id,
        derived_from={"document_id": source["id"], "artifact_version": int(details.get("version") or 1)},
    )
    record.update({
        "status": COPY_STATUS_RUNNING,
        "percentage_complete": 10,
        "abstract": source.get("abstract") or "",
        "tags": list(dict.fromkeys([*record["tags"], *(source.get("tags") or [])])) if scope == record_scope(source)
        else record["tags"],
        "artifact_copy": {
            "source_map_id": record_map_id(source),
            "source_scope": record_scope(source),
            "user_id": user_id,
            "display_name": display_name,
            "attempts": 0,
            "lease_until": time_text(utc_now()),
        },
    })
    save_new_map_record(record)
    return record


def _copy_key(phase_order: int, feature: Mapping) -> str:
    return json.dumps([phase_order, {name: feature.get(name) for name in COPIED_FEATURE_FIELDS}], sort_keys=True)


def _phase_orders(details: Mapping) -> Dict[str, int]:
    return {phase.get("id"): order for order, phase in enumerate(details.get("phases") or [])}


def copy_map_contents(client: MapServerClient, record: Mapping, *, on_batch=None) -> int:
    """Fill a copy from its source: phases in order, each with its active places, then its layers. Returns the version.

    What the copy already holds is skipped, so running it again after a stop finishes the rest.
    """
    copy = record["artifact_copy"]
    target_id = record_map_id(record)
    writer = MapActor(
        user_id=copy["user_id"], scope=record_scope(record), can_write=True,
        display_name=copy.get("display_name") or "", via=VIA_DOCUMENT,
    )
    reader = system_actor(copy["source_scope"])
    source = client.get_map(reader, copy["source_map_id"]) or {}
    source_orders = _phase_orders(source)
    by_phase: Dict[int, List[Dict[str, Any]]] = {}
    for feature in _iter_features(client, reader, copy["source_map_id"]):
        by_phase.setdefault(source_orders.get(feature.get("phase_id"), 0), []).append(feature)

    target = client.get_map(writer, target_id) or {}
    target_orders = _phase_orders(target)
    present = Counter(
        _copy_key(target_orders.get(feature.get("phase_id"), 0), feature)
        for feature in _iter_features(client, writer, target_id)
    )
    phase_ids = [phase["id"] for phase in target.get("phases") or []]
    version = int(target.get("version") or 1)
    for order, phase in enumerate(source.get("phases") or []):
        if order >= len(phase_ids):
            started = client.start_phase(writer, target_id, {
                "name": phase.get("name") or f"Phase {order + 1}",
                "description": phase.get("description") or "",
                "color": phase.get("color") or "",
            })
            phase_ids.append((started.get("phase") or {}).get("id"))
            version = int(started.get("version") or version)
        missing = []
        for feature in by_phase.get(order, []):
            key = _copy_key(order, feature)
            if present[key] > 0:
                present[key] -= 1
            else:
                missing.append({name: feature[name] for name in COPIED_FEATURE_FIELDS if feature.get(name) is not None})
        for start in range(0, len(missing), COPY_FEATURES_PER_CALL):
            result = client.add_features(writer, target_id, {
                "features": missing[start:start + COPY_FEATURES_PER_CALL], "phase_id": phase_ids[order],
            })
            version = int(result.get("version") or version)
            if on_batch is not None:
                on_batch()
    if source.get("layer_count"):
        # The map server keeps one layer per source, so sending one the copy already has changes nothing.
        for layer in _list_layers(client, reader, copy["source_map_id"]):
            result = client.add_layer(writer, target_id, {name: layer[name] for name in LAYER_FIELDS if name in layer})
            version = int(result.get("version") or version)
    return version


def _copy_fields(record: Mapping, **values: Any) -> Dict[str, Any]:
    return {**record["artifact_copy"], **values}


def run_map_copy(client: MapServerClient, record: Mapping) -> bool:
    """Do one duplicate's copying, if no other worker has it. True when the copy is complete."""
    scope, document_id = record_scope(record), record["id"]
    attempts = int(record["artifact_copy"].get("attempts") or 0) + 1
    token = str(uuid.uuid4())

    def lease() -> str:
        return time_text(utc_now() + timedelta(minutes=COPY_LEASE_MINUTES))

    held = f"c.artifact_copy.token = '{token}'"
    claimed = patch_map_record(
        scope, document_id, {"artifact_copy": _copy_fields(record, attempts=attempts, lease_until=lease(), token=token)},
        only_if=f"IS_DEFINED(c.artifact_copy) AND c.artifact_copy.lease_until <= '{time_text(utc_now())}'",
    )
    if not claimed:
        return False

    def keep_lease() -> None:
        if not patch_map_record(
            scope, document_id,
            {"artifact_copy": _copy_fields(record, attempts=attempts, lease_until=lease(), token=token)}, only_if=held,
        ):
            raise RuntimeError("The copy's record was deleted or another worker took it over.")

    try:
        version = copy_map_contents(client, record, on_batch=keep_lease)
        _finish_copy(record, {
            "status": "Processing complete", "percentage_complete": 100, "artifact_version": version,
            "artifact_refresh_after": time_text(utc_now()),
        }, token)
        return True
    except Exception as exc:
        log_event(
            "[MAP_ARTIFACTS] A map copy stopped before it finished.",
            extra={"document_id": document_id, "attempts": attempts, "error_type": type(exc).__name__},
            level=logging.WARNING,
        )
        if attempts >= COPY_ATTEMPTS:
            _finish_copy(record, {"status": COPY_STATUS_FAILED, "percentage_complete": 0}, token)
        else:
            patch_map_record(
                scope, document_id,
                {"artifact_copy": _copy_fields(
                    record, attempts=attempts, lease_until=time_text(utc_now() + timedelta(minutes=attempts)), token=token,
                )},
                only_if=held,
            )
        return False


def _finish_copy(record: Mapping, fields: Dict[str, Any], token: str) -> None:
    """Close a copy on the record as it is now, so tags or shares added meanwhile stay."""
    current = read_map_record(record_map_id(record), record_scope(record))
    if current is None or (current.get("artifact_copy") or {}).get("token") != token:
        return
    updated = {key: value for key, value in current.items() if key != "artifact_copy"}
    updated.update({**fields, "last_updated": time_text(utc_now())})
    saved = _upsert_document_and_sync_access_index(record_container(current), updated, "upsert", strict=True)
    invalidate_record_cache(saved)


def run_map_copy_now(document_id: str, workspace: str) -> None:
    """Start a new copy straight away. The background loop finishes it if this process stops."""
    record = read_map_document(document_id, workspace)
    config = get_shared_map_server_config()
    if record and record.get("artifact_copy") and config is not None:
        run_map_copy(MapServerClient(config), record)


def run_due_map_copies() -> int:
    config = get_shared_map_server_config()
    if config is None:
        return 0
    due = _due_records("IS_DEFINED(c.artifact_copy) AND c.artifact_copy.lease_until <= @now", COPY_BATCH)
    return sum(1 for record in due if run_map_copy(MapServerClient(config), record))


# --- Reconcile ------------------------------------------------------------------------------------


def _created_origin(item: Mapping) -> Optional[Dict[str, Any]]:
    conversation_id = (item.get("created_by") or {}).get("conversation_id") or next(iter(item.get("links") or []), "")
    if not conversation_id:
        return None
    return chat_upload_origin(
        conversation_id=conversation_id, message_id=(item.get("created_by") or {}).get("message_id"),
    )


def _reconcile_item(client: MapServerClient, item: Mapping, added_to_groups: Counter) -> str:
    map_id, scope = str(item.get("map_id") or ""), str(item.get("owner_scope") or "")
    kind, owner_id = scope_parts(scope)
    if item.get("archived"):
        return "skipped"
    record = read_map_record(map_id, scope)
    version = int(item.get("version") or 1)
    if record is not None:
        if record.get("artifact_copy") or int(record.get("artifact_version") or 0) >= version:
            return "current"
        patch_map_record(scope, record["id"], {
            "artifact_version": version, "artifact_refresh_after": time_text(utc_now()),
        }, only_if=f"c.artifact_version < {version}")
        return "marked"
    if kind == "group" and not find_group_by_id(owner_id):
        return "skipped"
    # The page may be older than a delete. A map is archived before its record goes, so ask again.
    if (client.get_map(system_actor(scope), map_id) or {}).get("archived"):
        return "skipped"
    record = build_map_record(
        map_id, scope, title=item.get("title"), version=version,
        user_id=str((item.get("created_by") or {}).get("user_id") or owner_id), origin=_created_origin(item),
    )
    if not save_new_map_record(record):
        return "current"
    if kind == "group":
        added_to_groups[owner_id] += 1
    return "listed"


def _notify_group_of_maps(group_id: str, count: int, run_key: str) -> None:
    group = find_group_by_id(group_id) or {}
    maps = "1 map was" if count == 1 else f"{count} maps were"
    for user_id in group_reviewer_ids(group_id):
        create_notification(
            user_id=user_id,
            notification_type=MAP_LISTED_NOTIFICATION_TYPE,
            title="Maps added to group documents",
            message=f"{maps} added to {group.get('name') or 'your group'}'s documents.",
            link_url=group_documents_link(group_id),
            link_context={"workspace_type": "group", "group_id": group_id},
            metadata={"group_id": group_id, "map_count": count},
            idempotency_key=f"{MAP_LISTED_NOTIFICATION_TYPE}:{group_id}:{run_key}:{user_id}",
        )


def map_server_supports_artifacts() -> bool:
    config = get_shared_map_server_config()
    return config is not None and MapServerClient(config).server_version() >= ARTIFACT_SERVER_VERSION


def reconcile_map_records() -> Dict[str, int]:
    """List every map that has no record, and mark those whose record is behind. Safe to repeat."""
    client = MapServerClient(require_shared_map_server_config())
    totals: Counter = Counter()
    added_to_groups: Counter = Counter()
    cursor = ""
    while True:
        page = client.list_all_maps(system_actor("user:simplechat-background"), cursor=cursor) or {}
        for item in page.get("items") or []:
            try:
                totals[_reconcile_item(client, item, added_to_groups)] += 1
            except Exception as exc:
                totals["failed"] += 1
                log_event(
                    "[MAP_ARTIFACTS] A map couldn't be checked against its record.",
                    extra={"map_id": item.get("map_id"), "error_type": type(exc).__name__},
                    level=logging.WARNING,
                )
        cursor = str(page.get("next_cursor") or "")
        if not cursor:
            break
    run_key = str(uuid.uuid4())
    for group_id, count in added_to_groups.items():
        _notify_group_of_maps(group_id, count, run_key)
    return dict(totals)
