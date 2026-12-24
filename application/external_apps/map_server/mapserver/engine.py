# engine.py
"""Map operations: who may do what, and how every change becomes one new, logged map version."""

import asyncio
import copy
import logging
import math
import random
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import validation
from .auth import Actor
from .draft import (
    PHASE_COLORS,
    SCHEMA_VERSION,
    ZERO_COUNTS,
    MapDraft,
    WritePlan,
    find_phase,
    new_phase,
)
from .errors import MapServerError, conflict, forbidden, invalid, not_found, precondition_failed, store_unavailable
from .export import file_stem, write_export
from .history import (
    Rewind,
    Step,
    in_batches,
    last_touched,
    present_at,
    refusal,
    refuse_what_no_longer_fits,
    shown_since,
    steps_to,
)
from .map_layer_contract import (
    LAYER_FIELDS,
    LAYER_KIND_NAMES,
    LayerContractError,
    normalize_layer,
    normalize_layer_changes,
)
from .map_operations import (
    ALREADY_ON_MAP,
    INVALID_VALUE,
    LIMIT,
    NOT_ACTIVE,
    NOT_AVAILABLE,
    NOT_ON_MAP,
    finding,
    normalize_operations,
)
from .models import (
    AddFeaturesRequest,
    AddLayerRequest,
    ApplyOperationsRequest,
    CreateMapRequest,
    RemoveLayerRequest,
    RetractFeatureRequest,
    StartPhaseRequest,
    UpdateFeatureRequest,
    UpdateLayerRequest,
    UpdateMapRequest,
    UpdatePhaseRequest,
)
from .settings import NO_BASEMAP, Settings
from .store import ConflictError, MapStore, StoreError

LOGGER = logging.getLogger("mapserver.engine")

MAX_WRITE_ATTEMPTS = 6
MAX_LINKS = 50
MAX_LISTED_MAPS = 200
MAX_CHANGE_LABELS = 5
DEFAULT_PAGE_SIZE = 200
MAX_PAGE_SIZE = 500
MAX_CHANGES_PAGE = 500
MAX_CURSOR = 10_000_000
DEFAULT_LINE_WIDTH = 4
# A file of this many positions is about 50 MB of GeoJSON.
MAX_EXPORT_POSITIONS = 2_000_000
TILE_ATTRIBUTION = "© Microsoft Corporation © OpenStreetMap contributors"
BACKGROUND_COLOR = "#000000"
STATUS_ARCHIVED = "archived"
PHASE_OUTPUT_FIELDS = (
    "id", "order", "name", "description", "color", "status",
    "started_at", "started_by", "started_version", "closed_at", "closed_version",
)
FEATURE_OUTPUT_FIELDS = (
    "id", "kind", "geometry", "label", "category", "description", "observed_at", "source", "media", "fields", "style",
    "status", "phase_id", "last_phase_id", "revision", "created_version", "retracted_version", "retract_reason",
    "created_by", "created_at", "updated_by", "updated_at",
)
CHANGE_OUTPUT_FIELDS = (
    "id", "version", "action", "phase_id", "added", "updated", "retracted", "skipped", "labels", "note", "actor", "at",
)
CHANGE_LAYER_FIELDS = ("layers_added", "layers_updated", "layers_removed", "layers_reactivated")
CHANGE_ITEM_FIELDS = ("added", "updated", "retracted", "reactivated", *CHANGE_LAYER_FIELDS)
# On a restore or an undo: the call it belongs to, the version the map was at, the one it goes back to, the change
# undone, its place among the parts of a large one, and how many items an undo left alone.
CHANGE_REWIND_FIELDS = ("operation_id", "from_version", "to_version", "undoes", "part", "parts", "refused")
REWIND_ACTIONS = ("restore", "undo")
# How long one call works on a large restore before it answers "in_progress".
REWIND_SECONDS = 20.0
# How far back a request that is sent again is looked for.
REQUEST_MEMORY_VERSIONS = 50
LAYER_OUTPUT_FIELDS = (
    "status", "revision", "created_version", "removed_version", "remove_reason",
    "created_by", "created_at", "updated_by", "updated_at",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# What an engine's own error means for one operation in a list: the finding's code and field.
OPERATION_FINDINGS = {
    "feature_not_found": (NOT_ON_MAP, "feature_id"),
    "layer_not_found": (NOT_ON_MAP, "layer_id"),
    "phase_not_found": (NOT_ON_MAP, "phase_id"),
    "feature_retracted": (NOT_ACTIVE, "feature_id"),
    "layer_removed": (NOT_ACTIVE, "layer_id"),
    "duplicate_source": (ALREADY_ON_MAP, "source"),
    "basemap_unavailable": (NOT_AVAILABLE, "basemap"),
    "invalid_style": (INVALID_VALUE, "style"),
    "map_full": (LIMIT, ""),
    "too_many_phases": (LIMIT, ""),
}

Build = Callable[[MapDraft, str], Awaitable[WritePlan]]


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _position_count(geometry: Dict[str, Any]) -> int:
    coordinates = geometry["coordinates"]
    if geometry["type"] == "Point":
        return 1
    return len(coordinates) if geometry["type"] == "LineString" else sum(len(ring) for ring in coordinates)


def _translucent(color: str) -> str:
    hex_digits = color.lstrip("#") if color.startswith("#") else ""
    if len(hex_digits) == 3:
        hex_digits = "".join(digit * 2 for digit in hex_digits)
    if len(hex_digits) in (6, 8):
        red, green, blue = (int(hex_digits[index:index + 2], 16) for index in (0, 2, 4))
        return f"rgba({red}, {green}, {blue}, 0.20)"
    return "rgba(13, 110, 253, 0.20)"


def _checked(normalize: Callable[[Any], Dict[str, Any]], raw: Any) -> Dict[str, Any]:
    """A layer or its changes in the contract's form, or the caller's mistake as a 400."""
    try:
        return normalize(raw)
    except LayerContractError as exc:
        raise invalid(str(exc), code="invalid_layer") from exc


def _who(summary: Optional[Dict[str, Any]]) -> str:
    summary = summary or {}
    return str((summary.get("agent") or {}).get("name") or summary.get("display_name") or "")


class _MapMoved(Exception):
    """Another change landed after a restore or undo was worked out, so it has to be worked out again."""


class MapEngine:
    def __init__(
        self, store: MapStore, settings: Settings, *, clock: Callable[[], str] = utc_now, rewind_seconds: float = REWIND_SECONDS,
    ):
        self._rewind_seconds = rewind_seconds
        self._store = store
        self._settings = settings
        self._clock = clock

    # ------------------------------------------------------------------------------------------
    # Access and writes
    # ------------------------------------------------------------------------------------------

    async def _guard(self, awaitable: Awaitable[Any]) -> Any:
        try:
            return await awaitable
        except StoreError as exc:
            LOGGER.error(f"[MAP_SERVER_STORE] A store call failed ({type(exc).__name__}).")
            raise store_unavailable() from exc

    async def _load(self, actor: Actor, map_id: str, *, write: bool = False) -> Tuple[Dict[str, Any], str]:
        """The map, if the actor's scope owns it. Other scopes get the same answer as a missing map."""
        validation.require_map_id(map_id)
        loaded = await self._guard(self._store.read_map(map_id))
        if loaded is None or loaded[0].get("owner_scope") != actor.scope:
            raise not_found()
        if write and not actor.can_write:
            raise forbidden("read_only", "This request can only read the map.")
        return loaded

    @staticmethod
    def _is_archived(map_doc: Dict[str, Any]) -> bool:
        return map_doc.get("status") == STATUS_ARCHIVED

    def _require_open(self, map_doc: Dict[str, Any]) -> None:
        """An archived map stays exactly as it was: conversations that showed it keep that copy."""
        if self._is_archived(map_doc):
            raise conflict("map_archived", "This map was deleted and can't be changed.")

    async def _commit(
        self,
        map_id: str,
        map_doc: Dict[str, Any],
        etag: Optional[str],
        creates: Sequence[Dict[str, Any]],
        replaces: Sequence[Dict[str, Any]],
    ) -> str:
        try:
            return await self._store.commit(map_id, map_doc, etag, creates, replaces)
        except StoreError as exc:
            LOGGER.error(f"[MAP_SERVER_STORE] A map write failed ({type(exc).__name__}).")
            raise store_unavailable() from exc

    async def _write(self, actor: Actor, map_id: str, action: str, build: Build) -> Dict[str, Any]:
        """Apply one change as the next map version, retrying from a fresh read when another write lands first."""
        for attempt in range(MAX_WRITE_ATTEMPTS):
            map_doc, etag = await self._load(actor, map_id, write=True)
            if action != "archive_map":
                self._require_open(map_doc)
                if action not in REWIND_ACTIONS and map_doc.get("restoring"):
                    raise conflict("map_restoring", "The map is being put back to an earlier version. Try again shortly.")
            version = int(map_doc.get("version") or 0) + 1
            now = self._clock()
            draft = MapDraft(self._store, self._settings, actor, map_doc, version, now)
            plan = await self._guard(build(draft, etag))
            if plan.no_op:
                return {"map_id": map_id, "version": map_doc["version"], "change_id": None, "unchanged": True, **plan.result}
            change = self._change_doc(map_id, version, action, actor, now, plan, map_doc)
            map_doc["version"] = version
            map_doc["updated_at"] = now
            map_doc["updated_by"] = actor.summary()
            try:
                await self._commit(map_id, map_doc, etag, [*plan.creates, change], plan.replaces)
            except ConflictError:
                await asyncio.sleep(random.uniform(0.005, 0.02) * (attempt + 1))
                continue
            return {"map_id": map_id, "version": version, "change_id": change["id"], **plan.result}
        # The action is one of the engine's own names; the map ID comes from the request path, so it stays out of the log.
        LOGGER.warning("[MAP_SERVER] A write kept conflicting and gave up (action %s).", action)
        raise conflict("map_busy", "The map kept changing while saving. Try again.")

    def _change_doc(
        self, map_id: str, version: int, action: str, actor: Actor, now: str, plan: WritePlan, map_doc: Dict[str, Any]
    ) -> Dict[str, Any]:
        return {
            "id": f"C-{version:06d}",
            "map_id": map_id,
            "type": "change",
            "schema_version": SCHEMA_VERSION,
            "version": version,
            "action": action,
            "phase_id": plan.phase_id or map_doc.get("current_phase_id", ""),
            "added": plan.added,
            "updated": plan.updated,
            "retracted": plan.retracted,
            "reactivated": plan.reactivated,
            **{name: getattr(plan, name) for name in CHANGE_LAYER_FIELDS},
            **plan.rewind,
            "skipped": plan.skipped,
            "labels": plan.labels[:MAX_CHANGE_LABELS],
            "note": plan.note,
            "origin": plan.origin,
            "request_id": plan.request_id,
            "actor": actor.summary(),
            "at": now,
        }

    async def _index(self, map_id: str, scope_key: str, now: str) -> None:
        # The index is written before the map, so a failed write leaves a row that reads ignore, never a hidden map.
        await self._guard(self._store.upsert_link({"id": map_id, "scope_key": scope_key, "map_id": map_id, "at": now}))

    # ------------------------------------------------------------------------------------------
    # Shapes returned to callers
    # ------------------------------------------------------------------------------------------

    @staticmethod
    def _public_phase(phase: Dict[str, Any]) -> Dict[str, Any]:
        return {name: phase.get(name) for name in PHASE_OUTPUT_FIELDS}

    @staticmethod
    def _linked_ids(map_doc: Dict[str, Any]) -> List[str]:
        return [link["conversation_id"] for link in map_doc.get("links", [])]

    def _map_view(self, map_doc: Dict[str, Any], etag: str) -> Dict[str, Any]:
        return {
            "map_id": map_doc["map_id"],
            "title": map_doc["title"],
            "description": map_doc.get("description", ""),
            "owner_scope": map_doc["owner_scope"],
            "basemap": self._basemap_at(map_doc, map_doc["version"]),
            "basemaps": list(self._settings.basemaps),
            "layer_count": int(map_doc.get("layer_count") or 0),
            "version": map_doc["version"],
            "current_phase_id": map_doc["current_phase_id"],
            "phases": [self._public_phase(phase) for phase in map_doc.get("phases", [])],
            "counts": dict(ZERO_COUNTS, **map_doc.get("counts", {})),
            "links": self._linked_ids(map_doc),
            "archived": self._is_archived(map_doc),
            "archived_at": map_doc.get("archived_at"),
            "restoring": self._public_progress(map_doc),
            "created_at": map_doc.get("created_at"),
            "created_by": map_doc.get("created_by"),
            "updated_at": map_doc.get("updated_at"),
            "updated_by": map_doc.get("updated_by"),
            "etag": etag,
        }

    def _map_summary(self, map_doc: Dict[str, Any]) -> Dict[str, Any]:
        current = find_phase(map_doc, map_doc.get("current_phase_id")) or {}
        return {
            "map_id": map_doc["map_id"],
            "title": map_doc["title"],
            "version": map_doc["version"],
            "counts": dict(ZERO_COUNTS, **map_doc.get("counts", {})),
            "current_phase": {"id": current.get("id"), "name": current.get("name"), "color": current.get("color")},
            "updated_at": map_doc.get("updated_at"),
            "archived": self._is_archived(map_doc),
        }

    @staticmethod
    def _public_feature(feature: Dict[str, Any], phases_by_id: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        output = {name: copy.deepcopy(feature.get(name)) for name in FEATURE_OUTPUT_FIELDS}
        output["updated_version"] = feature.get("version_start")
        output["phase_name"] = (phases_by_id.get(feature.get("phase_id")) or {}).get("name", "")
        return output

    @staticmethod
    def _public_change(change: Dict[str, Any]) -> Dict[str, Any]:
        output = {name: copy.deepcopy(change.get(name)) for name in CHANGE_OUTPUT_FIELDS}
        # Changes written by an earlier map server don't carry these.
        output.update({name: list(change.get(name) or []) for name in ("reactivated", *CHANGE_LAYER_FIELDS)})
        output.update({name: change[name] for name in CHANGE_REWIND_FIELDS if name in change})
        output["origin"] = change.get("origin") or ""
        output["request_id"] = change.get("request_id") or ""
        return output

    @staticmethod
    def _layer_view(layer: Dict[str, Any]) -> Dict[str, Any]:
        """The contract's own fields and the ID. A layer without a date has no date key."""
        return {"id": layer["id"], **{name: copy.deepcopy(layer[name]) for name in LAYER_FIELDS if name in layer}}

    @classmethod
    def _public_layer(cls, layer: Dict[str, Any]) -> Dict[str, Any]:
        return {
            **cls._layer_view(layer),
            **{name: copy.deepcopy(layer.get(name)) for name in LAYER_OUTPUT_FIELDS},
            "updated_version": layer["version_start"],
        }

    @staticmethod
    def _public_progress(map_doc: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        progress = map_doc.get("restoring")
        return {name: progress[name] for name in ("action", "to_version", "undoes", "part", "at")} if progress else None

    @staticmethod
    def _stored_basemap_at(map_doc: Dict[str, Any], version: int) -> str:
        history = map_doc.get("basemap_history") or []
        if not history:
            return map_doc["basemap"]
        return next((entry["basemap"] for entry in reversed(history) if entry["version"] <= version), history[0]["basemap"])

    def _basemap_at(self, map_doc: Dict[str, Any], version: int) -> str:
        """The basemap a map had at a version. One this server no longer offers is shown as the default."""
        basemap = self._stored_basemap_at(map_doc, version)
        return basemap if basemap == NO_BASEMAP or basemap in self._settings.basemaps else self._settings.default_basemap

    @staticmethod
    def _brief(feature: Dict[str, Any]) -> Dict[str, Any]:
        return {"id": feature["id"], "label": feature["label"], "kind": feature["kind"]}

    @classmethod
    def _briefs(cls, draft: MapDraft, feature_ids: Sequence[str]) -> List[Dict[str, Any]]:
        return [cls._brief(feature) for feature in draft.items(feature_ids)]

    # ------------------------------------------------------------------------------------------
    # Maps and links
    # ------------------------------------------------------------------------------------------

    async def create_map(self, actor: Actor, request: CreateMapRequest) -> Dict[str, Any]:
        if not actor.can_write:
            raise forbidden("read_only", "This request can only read maps.")
        title = validation.require_text(request.title, validation.TITLE_MAX, "A map needs a title.")
        description = validation.normalize_text(request.description, validation.MAP_DESCRIPTION_MAX, multiline=True)
        basemap = validation.normalize_basemap(
            request.basemap or self._settings.default_basemap, self._settings.basemaps,
        )
        phase_name = validation.normalize_text(request.first_phase_name, validation.PHASE_NAME_MAX) or "Phase 1"
        phase_description = validation.normalize_text(
            request.first_phase_description, validation.PHASE_DESCRIPTION_MAX, multiline=True,
        )
        conversation_id = validation.normalize_conversation_id(request.conversation_id)

        now = self._clock()
        map_id = f"map-{secrets.token_hex(10)}"
        phase = new_phase(1, phase_name, phase_description, "", actor, now, 1)
        links = [{"conversation_id": conversation_id, "linked_at": now, "linked_by": actor.summary()}] if conversation_id else []
        map_doc = {
            "id": map_id,
            "map_id": map_id,
            "type": "map",
            "schema_version": SCHEMA_VERSION,
            "title": title,
            "description": description,
            "owner_scope": actor.scope,
            "basemap": basemap,
            "basemap_history": [{"version": 1, "basemap": basemap}],
            "layer_seq": 0,
            "layer_count": 0,
            "version": 1,
            "phases": [phase],
            "current_phase_id": phase["id"],
            "phase_seq": 1,
            "feature_seq": 0,
            "counts": dict(ZERO_COUNTS),
            "links": links,
            "created_by": actor.summary(),
            "created_at": now,
            "updated_by": actor.summary(),
            "updated_at": now,
        }
        change = self._change_doc(map_id, 1, "create_map", actor, now, WritePlan(phase_id=phase["id"], note=title), map_doc)
        await self._index(map_id, actor.scope, now)
        if conversation_id:
            await self._index(map_id, f"conversation:{conversation_id}", now)
        try:
            etag = await self._commit(map_id, map_doc, None, [change], [])
        except ConflictError as exc:
            raise conflict("map_exists", "Couldn't create the map. Try again.") from exc
        return self._map_view(map_doc, etag)

    async def list_maps(self, actor: Actor, conversation_id: str = "") -> Dict[str, Any]:
        conversation_id = validation.normalize_conversation_id(conversation_id)
        scope_key = f"conversation:{conversation_id}" if conversation_id else actor.scope
        rows = await self._guard(self._store.list_links(scope_key))
        items = []
        for row in rows[:MAX_LISTED_MAPS]:
            map_id = str(row.get("map_id") or "")
            if not validation.MAP_ID_PATTERN.fullmatch(map_id):
                continue
            loaded = await self._guard(self._store.read_map(map_id))
            if loaded is None or loaded[0].get("owner_scope") != actor.scope:
                continue
            if conversation_id and conversation_id not in self._linked_ids(loaded[0]):
                continue
            # A conversation keeps the maps it showed. A scope's own list holds only live ones.
            if not conversation_id and self._is_archived(loaded[0]):
                continue
            items.append(self._map_summary(loaded[0]))
        items.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
        return {"items": items}

    async def list_all_maps(self, actor: Actor, *, cursor: str = "", limit: int = 100) -> Dict[str, Any]:
        """Maps of every scope, one page at a time. The actor's own scope isn't used."""
        if actor.via != "system":
            raise forbidden("system_only", "Only a background job can list every map.")
        if cursor and not validation.MAP_ID_PATTERN.fullmatch(cursor):
            raise invalid("cursor isn't valid.")
        page_size = max(1, min(MAX_LISTED_MAPS, int(limit)))
        docs = await self._guard(self._store.list_all_maps(cursor, page_size + 1))
        page = docs[:page_size]
        return {
            "items": [
                {
                    **self._map_summary(doc),
                    "owner_scope": doc["owner_scope"],
                    "description": doc.get("description", ""),
                    "links": self._linked_ids(doc),
                    "created_by": doc.get("created_by"),
                    "created_at": doc.get("created_at"),
                }
                for doc in page
            ],
            "next_cursor": page[-1]["map_id"] if len(docs) > page_size else None,
        }

    async def archive_map(self, actor: Actor, map_id: str) -> Dict[str, Any]:
        """Stop a map for good. Reads, earlier versions and events keep working; every later write is refused."""

        async def build(draft: MapDraft, etag: str) -> WritePlan:
            if self._is_archived(draft.map_doc):
                return WritePlan(no_op=True)
            draft.map_doc.pop("restoring", None)
            draft.map_doc.update({"status": STATUS_ARCHIVED, "archived_at": draft.now, "archived_by": actor.summary()})
            return WritePlan()

        await self._write(actor, map_id, "archive_map", build)
        return await self.get_map(actor, map_id)

    async def get_map(self, actor: Actor, map_id: str) -> Dict[str, Any]:
        map_doc, etag = await self._load(actor, map_id)
        return self._map_view(map_doc, etag)

    async def update_map(self, actor: Actor, map_id: str, request: UpdateMapRequest, if_match: str = "") -> Dict[str, Any]:
        changes: Dict[str, Any] = {}
        if request.title is not None:
            changes["title"] = validation.require_text(request.title, validation.TITLE_MAX, "A map needs a title.")
        if request.description is not None:
            changes["description"] = validation.normalize_text(
                request.description, validation.MAP_DESCRIPTION_MAX, multiline=True,
            )
        if request.basemap is not None:
            changes["basemap"] = validation.normalize_basemap(request.basemap, self._settings.basemaps)
        if not changes:
            raise invalid("Send a title, description or basemap to change.")

        async def build(draft: MapDraft, etag: str) -> WritePlan:
            if if_match and if_match != etag:
                raise precondition_failed("map_changed", "The map changed since you read it.")
            draft.set_map_values(changes)
            return draft.plan(note=", ".join(sorted(changes)))

        await self._write(actor, map_id, "update_map", build)
        return await self.get_map(actor, map_id)

    async def link_conversation(self, actor: Actor, map_id: str, conversation_id: str) -> Dict[str, Any]:
        conversation_id = validation.normalize_conversation_id(conversation_id)
        if not conversation_id:
            raise invalid("conversation_id is required.")
        for attempt in range(MAX_WRITE_ATTEMPTS):
            map_doc, etag = await self._load(actor, map_id, write=True)
            self._require_open(map_doc)
            if conversation_id in self._linked_ids(map_doc):
                return {"map_id": map_id, "conversation_id": conversation_id, "links": self._linked_ids(map_doc)}
            if len(map_doc.get("links", [])) >= MAX_LINKS:
                raise conflict("too_many_links", f"A map can be linked to up to {MAX_LINKS} conversations.")
            now = self._clock()
            await self._index(map_id, f"conversation:{conversation_id}", now)
            map_doc.setdefault("links", []).append(
                {"conversation_id": conversation_id, "linked_at": now, "linked_by": actor.summary()}
            )
            try:
                await self._commit(map_id, map_doc, etag, [], [])
            except ConflictError:
                await asyncio.sleep(random.uniform(0.005, 0.02) * (attempt + 1))
                continue
            return {"map_id": map_id, "conversation_id": conversation_id, "links": self._linked_ids(map_doc)}
        raise conflict("map_busy", "The map kept changing while saving. Try again.")

    async def unlink_conversation(self, actor: Actor, map_id: str, conversation_id: str) -> Dict[str, Any]:
        conversation_id = validation.normalize_conversation_id(conversation_id)
        if not conversation_id:
            raise invalid("conversation_id is required.")
        for attempt in range(MAX_WRITE_ATTEMPTS):
            map_doc, etag = await self._load(actor, map_id, write=True)
            self._require_open(map_doc)
            remaining = [link for link in map_doc.get("links", []) if link["conversation_id"] != conversation_id]
            if len(remaining) == len(map_doc.get("links", [])):
                break
            map_doc["links"] = remaining
            try:
                await self._commit(map_id, map_doc, etag, [], [])
            except ConflictError:
                await asyncio.sleep(random.uniform(0.005, 0.02) * (attempt + 1))
                continue
            break
        else:
            raise conflict("map_busy", "The map kept changing while saving. Try again.")
        await self._guard(self._store.delete_link(f"conversation:{conversation_id}", map_id))
        return {"map_id": map_id, "conversation_id": conversation_id, "links": self._linked_ids(map_doc)}

    # ------------------------------------------------------------------------------------------
    # Phases
    # ------------------------------------------------------------------------------------------

    async def start_phase(self, actor: Actor, map_id: str, request: StartPhaseRequest) -> Dict[str, Any]:
        name = validation.require_text(request.name, validation.PHASE_NAME_MAX, "A phase needs a name.")
        description = validation.normalize_text(request.description, validation.PHASE_DESCRIPTION_MAX, multiline=True)
        color = validation.normalize_color(request.color)
        if request.color and not color:
            raise invalid("color must be a hex or rgba color, such as #0d6efd.")

        async def build(draft: MapDraft, etag: str) -> WritePlan:
            phase = draft.start_phase(name, description, color)
            return draft.plan(phase_id=phase["id"], note=name, result={"phase": self._public_phase(phase)})

        return await self._write(actor, map_id, "start_phase", build)

    async def update_phase(self, actor: Actor, map_id: str, phase_id: str, request: UpdatePhaseRequest) -> Dict[str, Any]:
        validation.require_phase_id(phase_id)
        changes: Dict[str, Any] = {}
        if request.name is not None:
            changes["name"] = validation.require_text(request.name, validation.PHASE_NAME_MAX, "A phase needs a name.")
        if request.description is not None:
            changes["description"] = validation.normalize_text(
                request.description, validation.PHASE_DESCRIPTION_MAX, multiline=True,
            )
        if request.color is not None:
            changes["color"] = validation.normalize_color(request.color)
            if not changes["color"]:
                raise invalid("color must be a hex or rgba color, such as #0d6efd.")
        if not changes:
            raise invalid("Send a name, description or color to change.")

        async def build(draft: MapDraft, etag: str) -> WritePlan:
            phase = draft.change_phase(phase_id, changes)
            return draft.plan(phase_id=phase_id, note=phase["name"], result={"phase": self._public_phase(phase)})

        return await self._write(actor, map_id, "update_phase", build)

    # ------------------------------------------------------------------------------------------
    # Features
    # ------------------------------------------------------------------------------------------

    async def add_features(self, actor: Actor, map_id: str, request: AddFeaturesRequest) -> Dict[str, Any]:
        limit = self._settings.max_features_per_call
        if len(request.features) > limit:
            raise invalid(f"Send up to {limit} features per call, and split larger sets.", code="too_many_features")
        normalized = [validation.normalize_feature(raw, index) for index, raw in enumerate(request.features)]
        contents = [content for content, _ in normalized]
        images_dropped = sum(1 for _, dropped in normalized if dropped)
        update_duplicates = request.on_duplicate == "update"

        async def build(draft: MapDraft, etag: str) -> WritePlan:
            phase = draft.phase(request.phase_id)
            await draft.read_sources(content["dup_key"] for content in contents if content["dup_key"])
            repeated: Dict[str, Dict[str, Any]] = {}
            for content in contents:
                existing = await draft.source_holder(content["dup_key"])
                if existing is None:
                    draft.add_feature(content, phase)
                elif not (update_duplicates and draft.change_feature(existing, content, phase)):
                    repeated[existing["id"]] = existing
            # A repeat of something this call also added or updated is counted there, unless it was to be left alone.
            skipped = [
                feature for feature in repeated.values()
                if not draft.is_changed(feature) or (draft.is_new(feature) and not update_duplicates)
            ]
            plan = draft.plan(phase_id=phase["id"], skipped=len(skipped))
            plan.result = {
                "phase": self._public_phase(phase),
                "added": self._briefs(draft, plan.added),
                "updated": self._briefs(draft, plan.updated),
                "skipped": [self._brief(feature) for feature in skipped],
                "images_dropped": images_dropped,
                "counts": draft.map_doc["counts"],
            }
            return plan

        return await self._write(actor, map_id, "add_features", build)

    @staticmethod
    async def _active_feature(draft: MapDraft, feature_id: str) -> Dict[str, Any]:
        feature = await draft.feature(feature_id)
        if feature["status"] != "active":
            raise conflict("feature_retracted", "This feature was retracted and can't be changed.")
        return feature

    @staticmethod
    async def _change_feature(draft: MapDraft, feature: Dict[str, Any], changes: Dict[str, Any], phase: Dict[str, Any]) -> bool:
        """Apply checked changes to a feature. True when its photo link had to be left out."""
        content, image_dropped = validation.apply_changes(feature, changes)
        if content["dup_key"] != feature.get("dup_key") and await draft.source_holder(content["dup_key"]):
            raise conflict("duplicate_source", "Another feature on this map already has that source record.")
        draft.change_feature(feature, content, phase)
        return image_dropped

    async def update_feature(
        self, actor: Actor, map_id: str, feature_id: str, request: UpdateFeatureRequest
    ) -> Dict[str, Any]:
        validation.require_feature_id(feature_id)

        async def build(draft: MapDraft, etag: str) -> WritePlan:
            phase = draft.phase(request.phase_id)
            feature = await self._active_feature(draft, feature_id)
            if request.expected_revision is not None and request.expected_revision != feature["revision"]:
                raise precondition_failed("revision_mismatch", "The feature changed since you read it.")
            image_dropped = await self._change_feature(draft, feature, request.changes, phase)
            plan = draft.plan(phase_id=phase["id"])
            phases_by_id = {item["id"]: item for item in draft.map_doc.get("phases", [])}
            plan.result = {
                "phase": self._public_phase(phase),
                "updated": self._briefs(draft, plan.updated),
                "feature": self._public_feature(feature, phases_by_id),
                "images_dropped": int(image_dropped),
            }
            return plan

        return await self._write(actor, map_id, "update_feature", build)

    async def retract_feature(
        self, actor: Actor, map_id: str, feature_id: str, request: RetractFeatureRequest
    ) -> Dict[str, Any]:
        validation.require_feature_id(feature_id)
        reason = validation.require_text(request.reason, validation.REASON_MAX, "Say why the feature is being retracted.")

        async def build(draft: MapDraft, etag: str) -> WritePlan:
            phase = draft.phase(request.phase_id)
            feature = await draft.feature(feature_id)
            if feature["status"] == "active":
                draft.retract_feature(feature, reason, phase)
            plan = draft.plan(phase_id=phase["id"], note=reason)
            plan.result = {
                "phase": self._public_phase(phase),
                "retracted": self._briefs(draft, plan.retracted),
                "counts": draft.map_doc["counts"],
            }
            return plan

        return await self._write(actor, map_id, "retract_feature", build)

    # ------------------------------------------------------------------------------------------
    # Layers of imagery and of data. The map server keeps the record and never reads the imagery or the file.
    # ------------------------------------------------------------------------------------------

    async def _active_layers(self, map_id: str) -> List[Dict[str, Any]]:
        return [layer for layer in await self._guard(self._store.query_layers(map_id)) if layer["status"] == "active"]

    @staticmethod
    async def _active_layer(draft: MapDraft, layer_id: str) -> Dict[str, Any]:
        layer = await draft.layer(layer_id)
        if layer["status"] != "active":
            raise conflict("layer_removed", "This layer was removed and can't be changed.")
        return layer

    async def add_layer(self, actor: Actor, map_id: str, request: AddLayerRequest) -> Dict[str, Any]:
        content = _checked(normalize_layer, request.layer)

        async def build(draft: MapDraft, etag: str) -> WritePlan:
            layer = next((item for item in await draft.active_layers() if item["source"] == content["source"]), None)
            if layer is None:
                layer = await draft.add_layer(content)
            return draft.plan(result={"layer": self._public_layer(layer)})

        return await self._write(actor, map_id, "add_layer", build)

    async def update_layer(self, actor: Actor, map_id: str, layer_id: str, request: UpdateLayerRequest) -> Dict[str, Any]:
        validation.require_layer_id(layer_id)
        async def build(draft: MapDraft, etag: str) -> WritePlan:
            layer = await self._active_layer(draft, layer_id)
            if request.expected_revision is not None and request.expected_revision != layer["revision"]:
                raise precondition_failed("revision_mismatch", "The layer changed since you read it.")
            changes = _checked(lambda raw: normalize_layer_changes(raw, layer["kind"]), request.changes)
            draft.change_layer(layer, changes)
            return draft.plan(note=", ".join(sorted(changes)), result={"layer": self._public_layer(layer)})

        return await self._write(actor, map_id, "update_layer", build)

    async def remove_layer(self, actor: Actor, map_id: str, layer_id: str, request: RemoveLayerRequest) -> Dict[str, Any]:
        """Take a layer off the map from this version on. Earlier versions still show it."""
        validation.require_layer_id(layer_id)
        reason = validation.require_text(request.reason, validation.REASON_MAX, "Say why the layer is being removed.")

        async def build(draft: MapDraft, etag: str) -> WritePlan:
            layer = await draft.layer(layer_id)
            if layer["status"] == "active":
                draft.remove_layer(layer, reason)
            return draft.plan(note=reason, result={"layer": self._public_layer(layer)})

        return await self._write(actor, map_id, "remove_layer", build)

    async def list_layers(self, actor: Actor, map_id: str, *, include_removed: bool = False) -> Dict[str, Any]:
        """The layers on the map now, from the bottom one up, and on request the ones taken off it."""
        map_doc, _ = await self._load(actor, map_id)
        held = await self._guard(self._store.query_layers(map_id)) if include_removed else await self._active_layers(map_id)
        layers = sorted(held, key=lambda layer: (layer["order"], layer["id"]))
        return {"items": [self._public_layer(layer) for layer in layers], "version": map_doc["version"]}

    async def _features_at(self, map_id: str, version: int, features: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The ones of these features that were on the map at a version, each in the state it had then."""
        return await self._states_at(map_id, version, [feature for feature in features if present_at(feature, version)])

    async def _states_at(self, map_id: str, version: int, features: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Each of these features in the state it had at a version, on the map then or not."""
        stale_ids = [feature["id"] for feature in features if feature["version_start"] > version]
        if not stale_ids:
            return list(features)
        revisions = await self._guard(self._store.query_feature_revisions(map_id, stale_ids, version))
        by_feature = {revision["feature_id"]: revision for revision in revisions}
        return [self._as_of(feature, by_feature.get(feature["id"])) for feature in features]

    async def _layers_at(self, map_id: str, version: int) -> List[Dict[str, Any]]:
        """The layers on the map at a version, each in the state it had then, from the bottom one up."""
        layers = [layer for layer in await self._guard(self._store.query_layers(map_id)) if present_at(layer, version)]
        stale_ids = [layer["id"] for layer in layers if layer["version_start"] > version]
        if stale_ids:
            revisions = await self._guard(self._store.query_layer_revisions(map_id, stale_ids, version))
            earlier = {
                revision["layer_id"]: {**revision, "id": revision["layer_id"], "version_start": revision["valid_from_version"]}
                for revision in revisions
            }
            layers = [earlier.get(layer["id"], layer) for layer in layers]
        return sorted(layers, key=lambda layer: (layer["order"], layer["id"]))

    # ------------------------------------------------------------------------------------------
    # A list of typed operations, applied together
    # ------------------------------------------------------------------------------------------

    async def _apply_one(self, draft: MapDraft, operation: Dict[str, Any]) -> None:
        kind = operation["type"]
        if kind == "add_feature":
            content, _ = validation.normalize_feature(operation, 0, where=kind)
            if await draft.source_holder(content["dup_key"]):
                raise conflict("duplicate_source", "Another feature on this map already has that source record.")
            draft.add_feature(content, draft.phase())
        elif kind == "update_feature":
            feature = await self._active_feature(draft, operation["feature_id"])
            await self._change_feature(draft, feature, operation["changes"], draft.phase())
            if set(operation["changes"].get("style") or {}) - set(feature["style"]):
                raise invalid(f"A {feature['kind']} can't have that style.", code="invalid_style")
        elif kind == "retract_feature":
            draft.retract_feature(await self._active_feature(draft, operation["feature_id"]), operation["reason"], draft.phase())
        elif kind == "set_basemap":
            draft.set_map_values({"basemap": validation.normalize_basemap(operation["basemap"], self._settings.basemaps)})
        elif kind == "set_layer_visibility":
            draft.change_layer(await self._active_layer(draft, operation["layer_id"]), {"visible": operation["visible"]})
        elif kind == "set_layer_opacity":
            draft.change_layer(await self._active_layer(draft, operation["layer_id"]), {"opacity": operation["opacity"]})
        elif kind == "remove_layer":
            draft.remove_layer(await self._active_layer(draft, operation["layer_id"]), operation["reason"])
        elif kind == "reorder_layers":
            layers = {layer["id"]: layer for layer in await draft.active_layers()}
            if set(operation["order"]) != set(layers):
                raise invalid("order must list every layer on the map once, from the bottom one up.")
            for position, layer_id in enumerate(operation["order"], start=1):
                draft.change_layer(layers[layer_id], {"order": position})
        elif kind == "start_phase":
            draft.start_phase(operation["name"], operation.get("description", ""), operation.get("color", ""))
        else:
            draft.change_phase(operation["phase_id"], {"name": operation["name"]})

    async def apply_operations(
        self, actor: Actor, map_id: str, request: ApplyOperationsRequest, if_match: str = ""
    ) -> Dict[str, Any]:
        """Apply a list of operations as one version and one change, or none of it and say what is wrong."""
        operations, problems = normalize_operations(request.operations)
        note = validation.normalize_text(request.note, validation.REASON_MAX)

        async def build(draft: MapDraft, etag: str) -> WritePlan:
            if if_match and if_match != etag:
                raise precondition_failed("map_changed", "The map changed since you read it.")
            if problems:
                raise self._refused(problems)
            made = await self._made_by(draft, request.request_id)
            if made:
                # Read under the same ETag this write would need, so two copies of a request can't both get past here.
                return WritePlan(no_op=True, result={**made, "replayed": True, "unchanged": False})
            findings = []
            for index, operation in enumerate(operations):
                try:
                    await self._apply_one(draft, operation)
                except MapServerError as exc:
                    if exc.status_code >= 500:
                        raise
                    code, field = OPERATION_FINDINGS.get(exc.code, (INVALID_VALUE, ""))
                    findings.append(finding(index, operation["type"], field, code, exc.message))
            if findings:
                raise self._refused(findings)
            try:
                plan = draft.plan(note=note, origin=request.origin, request_id=request.request_id)
            except MapServerError as exc:
                raise self._refused([finding(None, "", "operations", LIMIT, exc.message)]) from exc
            plan.result = {
                "phase": self._public_phase(draft.phase()),
                **{name: self._briefs(draft, getattr(plan, name)) for name in ("added", "updated", "retracted")},
                **{
                    name: [{"id": layer["id"], "title": layer["title"]} for layer in draft.items(getattr(plan, name))]
                    for name in CHANGE_LAYER_FIELDS
                },
                "basemap": self._basemap_at(draft.map_doc, draft.version),
                "counts": draft.map_doc["counts"],
            }
            return plan

        return await self._write(actor, map_id, "apply_operations", build)

    async def _made_by(self, draft: MapDraft, request_id: str) -> Optional[Dict[str, Any]]:
        """The recent change this request already made, in the shape its first answer had, or None."""
        if not request_id:
            return None
        since = max(0, draft.version - 1 - REQUEST_MEMORY_VERSIONS)
        changes = await self._store.query_changes(draft.map_doc["map_id"], since, REQUEST_MEMORY_VERSIONS)
        change = next((item for item in changes if item.get("request_id") == request_id), None)
        if change is None:
            return None
        briefs = {name: [{"id": item_id} for item_id in change.get(name) or []] for name in CHANGE_ITEM_FIELDS}
        return {"version": change["version"], "change_id": change["id"], **briefs}

    @staticmethod
    def _refused(findings: List[Dict[str, Any]]) -> MapServerError:
        return MapServerError(422, "operations_refused", "Nothing was changed, because some of it can't be done.", findings)

    # ------------------------------------------------------------------------------------------
    # Going back: restore a version, or undo a change. Both are new changes; nothing in the log is rewritten.
    # ------------------------------------------------------------------------------------------

    @staticmethod
    def _basemap_changed_in(map_doc: Dict[str, Any], first: int, last: int) -> bool:
        return any(first <= entry["version"] <= last for entry in (map_doc.get("basemap_history") or [])[1:])

    @classmethod
    def _is_undoable(cls, map_doc: Dict[str, Any], change: Dict[str, Any]) -> bool:
        """Whether a change did anything that is kept per version. Phases, titles and links are not."""
        if any(change.get(name) for name in CHANGE_ITEM_FIELDS):
            return True
        return cls._basemap_changed_in(map_doc, change["version"], change["version"])

    async def restore_map(self, actor: Actor, map_id: str, to_version: int, if_match: str = "") -> Dict[str, Any]:
        """Make the map's features, layers and basemap what they were at a version."""

        async def survey(map_doc: Dict[str, Any], from_version: int) -> Rewind:
            if to_version > from_version:
                raise invalid(f"to_version must be between 1 and {from_version}.")
            features = await self._guard(self._store.query_features(map_id))
            layers = await self._guard(self._store.query_layers(map_id))
            states = [*await self._features_at(map_id, to_version, features), *await self._layers_at(map_id, to_version)]
            basemap = self._stored_basemap_at(map_doc, to_version)
            return Rewind(steps_to([*features, *layers], states), basemap if basemap != map_doc["basemap"] else None)

        target = {"action": "restore", "to_version": to_version, "undoes": None}
        return await self._rewind(actor, map_id, target, f"Restored to version {to_version}", survey, if_match)

    async def _operation_span(self, map_id: str, change: Dict[str, Any]) -> Tuple[int, int, List[Dict[str, Any]]]:
        """The first and last version of what a change belongs to, and its changes: one, or every part of a restore."""
        if not change.get("operation_id"):
            return change["version"], change["version"], [change]
        parts = []
        for item in await self._guard(self._store.query_changes(map_id, change["from_version"], 1000)):
            if item.get("operation_id") != change["operation_id"]:
                break
            parts.append(item)
        return parts[0]["version"], parts[-1]["version"], parts

    async def undo_change(self, actor: Actor, map_id: str, change_id: str) -> Dict[str, Any]:
        """Take back what one change did, except where a later change has touched the same item."""
        validation.require_change_id(change_id)
        await self._load(actor, map_id)
        change = await self._guard(self._store.read_item(map_id, change_id))
        if not change or change.get("type") != "change":
            raise not_found("change_not_found", "Change not found.")
        first, last, parts = await self._operation_span(map_id, change)
        ids = {item_id for part in parts for name in CHANGE_ITEM_FIELDS for item_id in part.get(name) or []}

        async def survey(map_doc: Dict[str, Any], from_version: int) -> Rewind:
            changed_basemap = self._basemap_changed_in(map_doc, first, last)
            if not ids and not changed_basemap:
                raise conflict("not_undoable", "This change can't be undone. Phases and titles have no earlier versions to go back to.")
            features = await self._guard(self._store.query_features(map_id))
            layers = await self._guard(self._store.query_layers(map_id))
            touched = {item["id"]: last_touched(item) for item in [*features, *layers] if item["id"] in ids}
            # Past from_version is this undo's own work, when it carries on after stopping part way.
            mine = {item_id for item_id, version in touched.items() if version <= last}
            states = [*await self._features_at(map_id, first - 1, features), *await self._layers_at(map_id, first - 1)]
            rewind = refuse_what_no_longer_fits(
                steps_to([item for item in [*features, *layers] if item["id"] in mine], states),
                features, layers,
                max_features=self._settings.max_active_features, layer_limits=self._settings.layer_limits,
            )
            rewind.refused.extend(
                refusal(item, "changed_since", "A later change touched this, so it was left as it is.")
                for item in [*features, *layers] if last < touched.get(item["id"], 0) <= from_version
            )
            if changed_basemap and self._basemap_changed_in(map_doc, last + 1, from_version):
                rewind.refused.append({
                    "id": "", "kind": "basemap", "label": "Basemap", "code": "changed_since",
                    "message": "A later change set another basemap, so it was left as it is.",
                })
            elif changed_basemap and self._stored_basemap_at(map_doc, first - 1) != map_doc["basemap"]:
                rewind.basemap = self._stored_basemap_at(map_doc, first - 1)
            return rewind

        target = {"action": "undo", "to_version": first - 1, "undoes": change_id}
        return await self._rewind(actor, map_id, target, f"Undid change {change_id}", survey)

    async def _rewind(
        self, actor: Actor, map_id: str, target: Dict[str, Any], reason: str,
        survey: Callable[[Dict[str, Any], int], Awaitable[Rewind]], if_match: str = "",
    ) -> Dict[str, Any]:
        """Work out what has to go back and do it, as one change when it fits a batch and as several when it doesn't.

        While it takes several, the map says it is restoring and refuses every other change, so nobody takes a half
        way state for the result. What is left is always worked out from the map itself, so the same call again
        carries on after a stop.
        """
        for attempt in range(MAX_WRITE_ATTEMPTS):
            map_doc, etag = await self._load(actor, map_id, write=True)
            if not actor.can_restore:
                raise forbidden("restore_not_allowed", "This person can't restore the map or undo a change.")
            self._require_open(map_doc)
            running = map_doc.get("restoring")
            if running and any(running[name] != value for name, value in target.items()):
                raise conflict("map_restoring", "The map is already being put back to an earlier version.")
            if if_match and not running and if_match != etag:
                raise precondition_failed("map_changed", "The map changed since you read it.")
            rewind = await survey(map_doc, running["from_version"] if running else map_doc["version"])
            if not (rewind.steps or rewind.basemap or running):
                return self._rewound(map_id, map_doc["version"], target, "complete", rewind, {}, unchanged=True)
            try:
                return await self._rewind_batches(actor, map_id, map_doc, target, reason, rewind)
            except _MapMoved:
                await asyncio.sleep(random.uniform(0.005, 0.02) * (attempt + 1))
        raise conflict("map_busy", "The map kept changing while saving. Try again.")

    async def _rewind_batches(
        self, actor: Actor, map_id: str, map_doc: Dict[str, Any], target: Dict[str, Any], reason: str, rewind: Rewind,
    ) -> Dict[str, Any]:
        running = map_doc.get("restoring") or {}
        version = map_doc["version"]
        operation = {
            "operation_id": running.get("operation_id") or f"R-{version + 1:06d}",
            "from_version": running.get("from_version") or version,
        }
        groups = in_batches(rewind.steps)
        parts = int(running.get("part") or 0) + len(groups)
        stop_at = time.monotonic() + self._rewind_seconds
        counts = {name: 0 for name in CHANGE_ITEM_FIELDS}
        for left, group in zip(range(len(groups) - 1, -1, -1), groups):

            async def build(draft: MapDraft, etag: str, group=group, left=left, expected=version) -> WritePlan:
                if draft.version != expected + 1:
                    raise _MapMoved()
                for step in group:
                    self._put_back(draft, step, reason)
                if not left and rewind.basemap:
                    draft.set_map_values({"basemap": rewind.basemap})
                if left or draft.map_doc.get("restoring"):
                    draft.set_restoring(
                        {**target, **operation, "part": parts - left, "by": actor.summary(), "at": draft.now} if left else None
                    )
                return draft.plan(note=reason, rewind={
                    **operation, "to_version": target["to_version"], "undoes": target["undoes"],
                    "part": parts - left, "parts": parts, "refused": len(rewind.refused),
                })

            written = await self._write(actor, map_id, target["action"], build)
            version = written["version"]
            for step in group:
                counts[self._step_name(step)] += 1
            if left and time.monotonic() >= stop_at:
                return self._rewound(map_id, version, target, "in_progress", rewind, counts)
        return self._rewound(map_id, version, target, "complete", rewind, counts)

    @staticmethod
    def _step_name(step: Step) -> str:
        """The list of a change that a step's item goes in."""
        outcome = "removed" if step.content is None else "reactivated" if step.comes_back else "updated"
        if step.item["type"] == "layer":
            return f"layers_{outcome}"
        return "retracted" if outcome == "removed" else outcome

    @staticmethod
    def _put_back(draft: MapDraft, step: Step, reason: str) -> None:
        item = draft.keep(step.item)
        is_feature = item["type"] == "feature"
        if step.content is None:
            if is_feature:
                draft.retract_feature(item, reason, draft.phase())
            else:
                draft.remove_layer(item, reason)
            return
        if step.comes_back:
            draft.bring_back(item)
        if is_feature:
            draft.change_feature(item, step.content, draft.phase())
        else:
            draft.change_layer(item, step.content)

    @staticmethod
    def _rewound(
        map_id: str, version: int, target: Dict[str, Any], status: str, rewind: Rewind, counts: Dict[str, int], *, unchanged: bool = False,
    ) -> Dict[str, Any]:
        return {
            "map_id": map_id, "version": version, "status": status, "unchanged": unchanged, **target,
            "counts": {name: count for name, count in counts.items() if count}, "refused": rewind.refused,
        }

    # ------------------------------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------------------------------

    @staticmethod
    def _cursor_offset(cursor: str) -> int:
        if not cursor:
            return 0
        if not cursor.isdigit() or int(cursor) > MAX_CURSOR:
            raise invalid("cursor isn't valid.")
        return int(cursor)

    @staticmethod
    def _intersects(geometry: Dict[str, Any], box: Tuple[float, float, float, float]) -> bool:
        points = validation.feature_points(geometry)
        if not points:
            return False
        longitudes = [point[0] for point in points]
        latitudes = [point[1] for point in points]
        west, south, east, north = box
        return min(longitudes) <= east and max(longitudes) >= west and min(latitudes) <= north and max(latitudes) >= south

    async def list_features(
        self,
        actor: Actor,
        map_id: str,
        *,
        ids: Iterable[str] = (),
        phase_id: str = "",
        category: str = "",
        kind: str = "",
        status: str = "active",
        since_version: Optional[int] = None,
        bbox: str = "",
        limit: int = DEFAULT_PAGE_SIZE,
        cursor: str = "",
    ) -> Dict[str, Any]:
        map_doc, _ = await self._load(actor, map_id)
        if status not in ("active", "retracted", "all"):
            raise invalid("status must be active, retracted or all.")
        if kind and kind not in validation.FEATURE_KINDS:
            raise invalid("kind must be point, path or area.")
        if phase_id and not validation.PHASE_ID_PATTERN.fullmatch(phase_id):
            raise invalid("phase_id must be a phase ID such as P1.")
        wanted_category = validation.normalize_category(category) if category else ""
        wanted_ids = {validation.require_feature_id(feature_id) for feature_id in ids}
        box = validation.parse_bbox(bbox)
        page_size = max(1, min(MAX_PAGE_SIZE, int(limit)))
        offset = self._cursor_offset(cursor)

        selected = []
        for feature in await self._guard(self._store.query_features(map_id)):
            if status != "all" and feature["status"] != status:
                continue
            if wanted_ids and feature["id"] not in wanted_ids:
                continue
            if phase_id and feature["phase_id"] != phase_id:
                continue
            if wanted_category and feature["category"] != wanted_category:
                continue
            if kind and feature["kind"] != kind:
                continue
            if since_version is not None and last_touched(feature) <= since_version:
                continue
            if box and not self._intersects(feature["geometry"], box):
                continue
            selected.append(feature)
        selected.sort(key=lambda feature: (feature["created_version"], feature["id"]))
        page = selected[offset:offset + page_size]
        phases_by_id = {phase["id"]: phase for phase in map_doc.get("phases", [])}
        return {
            "items": [self._public_feature(feature, phases_by_id) for feature in page],
            "next_cursor": str(offset + page_size) if offset + page_size < len(selected) else None,
            "total": len(selected),
            "version": map_doc["version"],
        }

    @staticmethod
    def _as_of(feature: Dict[str, Any], revision: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if revision is None:
            return feature
        restored = dict(feature)
        for name in (*validation.CONTENT_FIELDS, "revision", "last_phase_id", "updated_by", "updated_at"):
            restored[name] = revision.get(name)
        restored["version_start"] = revision["valid_from_version"]
        return restored

    def _render_entry(self, feature: Dict[str, Any], phase: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        """One feature in the marker, path and area shapes the chat's inline map renderers already draw."""
        style = feature.get("style") or {}
        color = style.get("color") or phase.get("color") or PHASE_COLORS[0]
        entry: Dict[str, Any] = {
            "id": feature["id"],
            "feature_id": feature["id"],
            "label": feature["label"],
            "description": feature.get("description") or "",
            "category": feature.get("category"),
            "phase_id": feature["phase_id"],
            "phase_name": phase.get("name", ""),
            "observed_at": feature.get("observed_at"),
            "source": feature.get("source"),
            "added_by": _who(feature.get("created_by")),
            "created_version": feature["created_version"],
            "updated_version": feature["version_start"],
        }
        if feature.get("fields"):
            entry["fields"] = feature["fields"]
        geometry = feature["geometry"]
        if feature["kind"] == "point":
            longitude, latitude = geometry["coordinates"]
            entry.update({"latitude": latitude, "longitude": longitude, "color": color, "icon_name": ""})
            media = feature.get("media") or {}
            if media.get("image_url"):
                entry["image_url"] = media["image_url"]
                if media.get("caption"):
                    entry["image_caption"] = media["caption"]
            return "markers", entry
        if feature["kind"] == "path":
            entry.update({
                "coordinates": geometry["coordinates"],
                "stroke_color": color,
                "line_width": style.get("line_width") or DEFAULT_LINE_WIDTH,
            })
            return "paths", entry
        entry.update({
            "coordinates": geometry["coordinates"][0],
            "stroke_color": color,
            "fill_color": style.get("fill_color") or _translucent(color),
        })
        return "areas", entry

    @staticmethod
    def _view(
        markers: List[Dict[str, Any]], paths: List[Dict[str, Any]], areas: List[Dict[str, Any]], layers: Sequence[Dict[str, Any]] = ()
    ) -> Dict[str, Any]:
        points: List[Tuple[float, float]] = [(marker["longitude"], marker["latitude"]) for marker in markers]
        for shape in [*paths, *areas]:
            points.extend((point[0], point[1]) for point in shape["coordinates"])
        shown = [layer["bounds"] for layer in layers if layer["visible"]]
        if not points and shown:
            # Only layers: center on them, at the zoom where their whole width or height fits a 512-pixel map.
            west, south = min(box[0] for box in shown), min(box[1] for box in shown)
            east, north = max(box[2] for box in shown), max(box[3] for box in shown)
            zoom = int(math.log2(720 / max(east - west, 2 * (north - south))))
            return {
                "center": [round((west + east) / 2, 6), round((south + north) / 2, 6)],
                "zoom": max(1, min(15, zoom)), "max_zoom": 15, "fit_to_features": False,
            }
        if not points:
            return {"center": [0.0, 20.0], "zoom": 2, "max_zoom": 15, "fit_to_features": False}
        center = [round(sum(point[0] for point in points) / len(points), 6), round(sum(point[1] for point in points) / len(points), 6)]
        zoom = 14 if len(markers) == 1 and not paths and not areas else 10
        return {"center": center, "zoom": zoom, "max_zoom": 15, "fit_to_features": True}

    @staticmethod
    def _summary_text(
        markers: Sequence[Any], paths: Sequence[Any], areas: Sequence[Any], layers: Sequence[Any],
        phase_count: int, target: int, current: int,
    ) -> str:
        parts = [
            _plural(len(items), noun)
            for items, noun in ((markers, "place"), (paths, "route"), (areas, "area"))
            if items
        ]
        if not parts:
            text = "No features yet"
        elif len(parts) == 1:
            text = parts[0]
        else:
            text = f"{', '.join(parts[:-1])} and {parts[-1]}"
        text = f"{text} in {_plural(phase_count, 'phase')}"
        held = [
            _plural(count, name) for kind, name in LAYER_KIND_NAMES.items()
            if (count := sum(layer["kind"] == kind for layer in layers))
        ]
        if held:
            text = f"{text}, with {' and '.join(held)}"
        if target != current:
            text = f"{text}, as of version {target}"
        return f"{text}."

    @staticmethod
    def _requested(map_doc: Dict[str, Any], as_of_version: Optional[int], phase_ids: Iterable[str]) -> Tuple[int, Set[str]]:
        """The version and the phases a read asks for, checked."""
        current_version = int(map_doc["version"])
        target = current_version if as_of_version is None else int(as_of_version)
        if not 1 <= target <= current_version:
            raise invalid(f"as_of_version must be between 1 and {current_version}.")
        wanted = {phase_id for phase_id in phase_ids if phase_id}
        for phase_id in wanted:
            if not validation.PHASE_ID_PATTERN.fullmatch(phase_id):
                raise invalid("phases must be phase IDs such as P1,P2.")
        return target, wanted

    async def _requested_features(
        self, map_id: str, target: int, wanted: Set[str], *, include_retracted: bool = False
    ) -> List[Dict[str, Any]]:
        """The features on the map at a version in the phases asked for, in the order they were added."""
        features = await self._guard(self._store.query_features(map_id))
        if include_retracted:
            known = [feature for feature in features if feature["created_version"] <= target]
            visible = await self._states_at(map_id, target, known)
        else:
            visible = await self._features_at(map_id, target, features)
        if wanted:
            visible = [feature for feature in visible if feature["phase_id"] in wanted]
        return sorted(visible, key=lambda feature: (feature["created_version"], feature["id"]))

    async def export(
        self, actor: Actor, map_id: str, file_format: str, *, as_of_version: Optional[int] = None,
        phase_ids: Iterable[str] = (), include_retracted: bool = False, title: str = "",
    ) -> Tuple[str, bytes]:
        """The map's features at a version as a GeoJSON or KML file, with a name for it.

        ``title`` stands in for the map's own, for a reader who may only see an earlier version of it.
        """
        map_doc, _ = await self._load(actor, map_id)
        target, wanted = self._requested(map_doc, as_of_version, phase_ids)
        features = await self._requested_features(map_id, target, wanted, include_retracted=include_retracted)
        positions = sum(_position_count(feature["geometry"]) for feature in features)
        if positions > MAX_EXPORT_POSITIONS:
            raise invalid(
                f"This map has more than {MAX_EXPORT_POSITIONS:,} positions to export. Export fewer phases at a time.",
                "export_too_large",
            )
        phases = {phase["id"]: phase for phase in map_doc.get("phases", []) if phase["started_version"] <= target}
        rows = []
        for feature in features:
            phase = phases.get(feature["phase_id"]) or {}
            rows.append((
                {**feature, "status": "active" if present_at(feature, target) else "retracted"}, phase, self._render_entry(feature, phase)[1],
            ))
        about = {
            "map_id": map_id,
            "title": title or map_doc["title"],
            "version": target,
            "exported_at": utc_now(),
            "feature_count": len(rows),
            "phases": sorted(wanted),
            "includes_retracted": include_retracted,
            # A count: whoever opens the file may not be allowed to know of every layer.
            "left_out_layers": len(await self._layers_at(map_id, target)),
            "left_out_photos": sum(1 for feature in features if (feature.get("media") or {}).get("image_url")),
        }
        content = await asyncio.to_thread(write_export, file_format, rows, about)
        return f"{file_stem(about['title'], target)}.{file_format}", content

    async def snapshot(
        self, actor: Actor, map_id: str, *, as_of_version: Optional[int] = None, phase_ids: Iterable[str] = ()
    ) -> Dict[str, Any]:
        """The map as it stood at a version, in the shape today's inline map renderers draw."""
        map_doc, _ = await self._load(actor, map_id)
        current_version = int(map_doc["version"])
        target, wanted = self._requested(map_doc, as_of_version, phase_ids)
        visible = await self._requested_features(map_id, target, wanted)

        phases = [phase for phase in map_doc.get("phases", []) if phase["started_version"] <= target]
        phases_by_id = {phase["id"]: phase for phase in phases}
        shapes: Dict[str, List[Dict[str, Any]]] = {"markers": [], "paths": [], "areas": []}
        phase_counts: Dict[str, int] = {}
        for feature in visible:
            bucket, entry = self._render_entry(feature, phases_by_id.get(feature["phase_id"]) or {})
            entry["updated_version"] = shown_since(feature, target, feature["version_start"])
            shapes[bucket].append(entry)
            phase_counts[feature["phase_id"]] = phase_counts.get(feature["phase_id"], 0) + 1

        layers = await self._layers_at(map_id, target)
        layer_views = [
            {
                **self._layer_view(layer),
                "created_version": layer["created_version"],
                "updated_version": shown_since(layer, target, layer["version_start"]),
                "added_by": _who(layer.get("created_by")),
            }
            for layer in layers
        ]

        public_phases = []
        for phase in phases:
            public = self._public_phase(phase)
            closed = phase.get("closed_version") is not None and phase["closed_version"] <= target
            public["status"] = "closed" if closed else "open"
            public["feature_count"] = phase_counts.get(phase["id"], 0)
            public_phases.append(public)

        return {
            "map_id": map_id,
            "title": map_doc["title"],
            "summary": self._summary_text(
                shapes["markers"], shapes["paths"], shapes["areas"], layers, len(phases), target, current_version,
            ),
            "map_provider": "azure_maps",
            "map_library": "openlayers",
            "tileset_id": self._basemap_at(map_doc, target),
            "basemaps": list(self._settings.basemaps),
            "tile_attribution": TILE_ATTRIBUTION,
            "background_color": BACKGROUND_COLOR,
            "view": self._view(shapes["markers"], shapes["paths"], shapes["areas"], layers),
            "markers": shapes["markers"],
            "paths": shapes["paths"],
            "areas": shapes["areas"],
            "layers": layer_views,
            "phases": public_phases,
            "archived": self._is_archived(map_doc),
            "restoring": self._public_progress(map_doc),
            "version": current_version,
            "as_of_version": target,
        }

    async def list_changes(self, actor: Actor, map_id: str, *, since_version: int = 0, limit: int = 100) -> Dict[str, Any]:
        map_doc, _ = await self._load(actor, map_id)
        since = max(0, int(since_version))
        page_size = max(1, min(MAX_CHANGES_PAGE, int(limit)))
        changes = await self._guard(self._store.query_changes(map_id, since, page_size + 1))
        more = len(changes) > page_size
        changes = changes[:page_size]
        return {
            "items": [{**self._public_change(change), "undoable": self._is_undoable(map_doc, change)} for change in changes],
            "version": map_doc["version"],
            "next_since_version": changes[-1]["version"] if more else None,
        }

    async def current_version(self, actor: Actor, map_id: str) -> int:
        map_doc, _ = await self._load(actor, map_id)
        return int(map_doc["version"])
