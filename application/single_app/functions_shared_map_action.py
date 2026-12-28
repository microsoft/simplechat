# functions_shared_map_action.py
"""The Azure Maps action's functions when its map source is SimpleChat's shared map server.

An agent keeps one persistent map per piece of work and adds to it over a conversation, phase by
phase, instead of drawing a new map in every message. The functions resolve the person and the
conversation from the invocation; the model can only name a conversation the person can open, and
never a person or a group.

Every write returns a small change result with ``render_type: "shared_map_change"``. The chat shows
it as a change card that opens the conversation's live map at that version. It carries no feature
data, so it stays small in the message's citations.
"""

import json
import logging
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from flask import g, has_request_context
from semantic_kernel.functions import kernel_function

from agent_execution_context import current_agent_execution
from functions_action_files import ActionFileError, action_file_name, save_action_file
from functions_appinsights import log_event
from functions_authentication import get_current_user_id, get_current_user_info
from functions_document_usage import USE_KIND_SHOWN
from functions_map_data_layers import build_document_layer, resolve_layer_changes
from functions_map_layer_access import HIDDEN_COUNT, may_see_layer, split_layers, visible_changes
from functions_map_layer_builder import LAYERS_OFF_MESSAGE, layer_from_reference
from functions_map_artifacts import (
    MapAccess,
    attached_maps,
    conversation_map_access,
    list_new_map,
    map_document_id,
    note_map_changed,
    note_map_shown,
    record_map_use,
)
from functions_planetary_computer import CatalogClient, CatalogError
from functions_settings import get_settings
from functions_published_files import GENERATED_FILE_KEY
from functions_shared_maps import (
    SHARED_MAP_CHANGE_RENDER_TYPE,
    MapActor,
    MapServerClient,
    SharedMapError,
    require_shared_map_server_config,
    resolve_map_actor,
)
from geospatial_settings import DATA_LAYERS_OFF_MESSAGE, is_map_data_layers_enabled, offers_map_data_layers
from map_layer_contract import LAYER_KIND_NAMES, LAYER_KINDS, RASTER_KIND, VECTOR_KIND
from planetary_computer_settings import is_map_compare_enabled, is_map_raster_layers_enabled
from semantic_kernel_plugins.plugin_invocation_logger import plugin_function_logger


# The formats the map server writes a map in.
MAP_EXPORT_FORMATS = ("geojson", "kml")
SHARED_MAP_FUNCTION_NAMES = (
    "open_map",
    "start_phase",
    "add_to_map",
    "update_map_feature",
    "retract_map_feature",
    "get_map_summary",
    "show_map",
    "export_map",
    "set_basemap",
    "add_map_layer",
    "update_map_layer",
    "remove_map_layer",
    "add_document_features_to_map",
    "compare_map_layers",
)
LAYER_SUMMARY_FIELDS = (
    "id", "kind", "title", "acquired_at", "acquired_from", "acquired_to", "opacity", "visible", "order",
    "feature_count", "label_property",
)
# The map server takes up to 40 features per call by default; larger sets are sent in parts.
FEATURES_PER_CALL = 40
MAX_FEATURES_PER_INVOCATION = 400
CHANGE_LABEL_LIMIT = 5
SUMMARY_RECENT_CHANGES = 10


def _parse_json(raw_value: Any, field_name: str, expected_type: type, default_value: Any) -> Any:
    if raw_value in (None, ""):
        return default_value
    if isinstance(raw_value, expected_type):
        return raw_value
    try:
        parsed_value = json.loads(str(raw_value))
    except json.JSONDecodeError as exc:
        raise SharedMapError(400, "invalid_json", f"{field_name} must be valid JSON.") from exc
    if not isinstance(parsed_value, expected_type):
        raise SharedMapError(400, "invalid_json", f"{field_name} must decode to a JSON {expected_type.__name__}.")
    return parsed_value


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def collect_feature_inputs(
    features_json: Any = "[]",
    locations_json: Any = "[]",
    paths_json: Any = "[]",
    areas_json: Any = "[]",
) -> List[Dict[str, Any]]:
    """Every feature to add, from the shared map's own list or the Azure Maps action's three lists.

    Paths and areas from the older lists get their kind, because the map server tells a path from an
    area by kind when it is given plain coordinates.
    """
    features: List[Dict[str, Any]] = []
    for item in _parse_json(features_json, "features_json", list, []):
        if isinstance(item, dict):
            features.append(dict(item))
    for item in _parse_json(locations_json, "locations_json", list, []):
        if isinstance(item, dict):
            features.append(dict(item))
    for kind, raw, name in (("path", paths_json, "paths_json"), ("area", areas_json, "areas_json")):
        for item in _parse_json(raw, name, list, []):
            if isinstance(item, dict):
                feature = dict(item)
                if feature.get("coordinates") is not None and not feature.get("geometry"):
                    feature.setdefault("kind", kind)
                features.append(feature)
    return features


def invocation_context() -> Tuple[str, str, str]:
    """The person and conversation this call runs for, from the agent run or the chat request."""
    frame = current_agent_execution()
    if frame is not None:
        user_id = str(frame.identity.user_id or "").strip()
        conversation_id = str(frame.identity.conversation_id or "").strip()
    else:
        user_id = str(get_current_user_id() or "").strip() if has_request_context() else ""
        conversation_id = str(getattr(g, "conversation_id", "") or "").strip() if has_request_context() else ""
    display_name = ""
    if has_request_context():
        try:
            display_name = str((get_current_user_info() or {}).get("displayName") or "").strip()
        except Exception:
            display_name = ""
    return user_id, conversation_id, display_name


def shared_map_functions() -> Tuple[str, ...]:
    """The shared map functions an agent is offered now."""
    settings = get_settings()
    imagery, data = is_map_raster_layers_enabled(settings), offers_map_data_layers(settings)
    # Each is offered only while an admin has a kind of layer on that it works with.
    offered = {
        "add_map_layer": imagery, "add_document_features_to_map": data,
        "compare_map_layers": is_map_compare_enabled(settings),
        "update_map_layer": imagery or data, "remove_map_layer": imagery or data,
    }
    return tuple(name for name in SHARED_MAP_FUNCTION_NAMES if offered.get(name, True))


def _layer_summary(layer: Dict[str, Any]) -> Dict[str, Any]:
    """A layer as an agent reads it: which it is and how it is shown, without its source or colors."""
    summary = {name: layer[name] for name in LAYER_SUMMARY_FIELDS if layer.get(name) is not None}
    color_by = (layer.get("style") or {}).get("color_by")
    return {**summary, "colored_by": color_by["property"]} if color_by else summary


def _phase_view(phase: Any) -> Dict[str, Any]:
    phase = phase if isinstance(phase, dict) else {}
    return {"id": phase.get("id"), "name": phase.get("name"), "color": phase.get("color")}


class SharedMapActionFunctions:
    """Kernel functions for the shared map source. Mixed into the Azure Maps action's plugin class."""

    _shared_map_client_factory: Optional[Callable[[Dict[str, str]], MapServerClient]] = None
    _catalog_client_factory: Callable[[Dict[str, Any]], CatalogClient] = CatalogClient

    # --- Plumbing ---------------------------------------------------------------------------------

    def _shared_map_client(self) -> MapServerClient:
        config = require_shared_map_server_config()
        factory = self._shared_map_client_factory or MapServerClient
        return factory(config)

    def _shared_map_actor(self, conversation_id: str = "") -> MapActor:
        user_id, invocation_conversation_id, display_name = invocation_context()
        target = str(conversation_id or "").strip() or invocation_conversation_id
        return resolve_map_actor(
            user_id,
            target,
            display_name=display_name,
            agent_name=str((self.manifest or {}).get("display_name") or (self.manifest or {}).get("name") or ""),
        )

    def _require_writer(self, actor: MapActor) -> None:
        if actor.can_write:
            return
        raise SharedMapError(
            403,
            "read_only",
            "You can view this group's maps but not change them. A group Owner, Admin or Document Manager can."
            if actor.scope.startswith("group:")
            else "You can view this conversation's maps but not change them. The person who owns the conversation can.",
        )

    @staticmethod
    def _open_items(client: MapServerClient, actor: MapActor) -> List[Dict[str, Any]]:
        """The conversation's own maps that can still change. A deleted map stays viewable but is not reopened."""
        items = (client.list_maps(actor, actor.conversation_id) or {}).get("items") or []
        return [item for item in items if not item.get("archived")]

    def _resolve_map(self, client: MapServerClient, actor: MapActor, map_id: str) -> Tuple[str, MapAccess]:
        """The map to act on, and how this person may use it.

        The map named; or the conversation's most recently updated map; or one attached from Documents.
        """
        target = str(map_id or "").strip()
        if not target:
            items = self._open_items(client, actor)
            attached = attached_maps(actor.conversation)
            if items:
                target = str(items[0].get("map_id") or "")
            elif attached:
                target = attached[-1]["map_id"]
            else:
                raise SharedMapError(
                    404,
                    "no_map",
                    "This conversation has no shared map yet. Call open_map first to create or open one.",
                )
        return target, conversation_map_access(actor, target)

    def _writable_map(self, client: MapServerClient, actor: MapActor, map_id: str) -> str:
        target, access = self._resolve_map(client, actor, map_id)
        if access.owner_scope != actor.scope:
            raise SharedMapError(
                403,
                "read_only",
                "This map was added to the conversation from Documents, so it can be viewed here but not changed. "
                "Duplicate it from Documents to get a copy you can change.",
            )
        self._require_writer(access.actor)
        return target

    def _map_details(self, client: MapServerClient, access: MapAccess, map_id: str) -> Dict[str, Any]:
        """The map as this person may see it: live, or the last version the conversation showed."""
        if access.live:
            details = client.get_map(access.actor, map_id) or {}
            note_map_shown(access, map_id, int(details.get("version") or 1))
            return details
        frozen = client.snapshot(access.actor, map_id, as_of_version=access.pinned_version) or {}
        phases = frozen.get("phases") or []
        return {
            "title": access.frozen_title,
            "version": access.pinned_version,
            "current_phase_id": phases[-1].get("id") if phases else None,
            "phases": phases,
            "layers": frozen.get("layers") or [],
            "counts": {"active": sum(len(frozen.get(kind) or []) for kind in ("markers", "paths", "areas"))},
        }

    def _run(self, operation: str, callback: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
        try:
            result = callback()
            result.setdefault("success", True)
            return result
        except SharedMapError as exc:
            return {"success": False, "error": exc.message, "error_type": exc.code}
        except ActionFileError as exc:
            return {"success": False, "error": exc.public_message, "error_type": "file_not_saved"}
        except Exception as exc:
            log_event(
                "[SHARED_MAPS] A shared map function failed.",
                extra={"operation": operation, "error_type": type(exc).__name__},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return {"success": False, "error": "The shared map couldn't be updated.", "error_type": "unexpected"}

    def _change_result(
        self,
        actor: MapActor,
        map_id: str,
        title: str,
        action: str,
        *,
        version: int,
        change_id: Optional[str],
        phase: Any,
        added: int = 0,
        updated: int = 0,
        retracted: int = 0,
        skipped: int = 0,
        layers: Optional[Dict[str, int]] = None,
        basemap: str = "",
        labels: Optional[List[str]] = None,
        summary: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        change = {
            "map_id": map_id,
            "title": title,
            "action": action,
            "version": version,
            "change_id": change_id,
            "phase": _phase_view(phase),
            "added": added,
            "updated": updated,
            "retracted": retracted,
            "skipped": skipped,
            "labels": [str(label) for label in (labels or [])][:CHANGE_LABEL_LIMIT],
            "conversation_id": actor.conversation_id,
            "source_action_name": str((self.manifest or {}).get("name") or ""),
        }
        changed = added + updated + retracted + sum((layers or {}).values())
        if action not in ("show", "create_map") and (changed or basemap or action == "start_phase"):
            note_map_changed(actor, map_id, version)
        result = {"success": True, "render_type": SHARED_MAP_CHANGE_RENDER_TYPE, "summary": summary, "shared_map": change}
        # Beside the change and not in it: a saved citation keeps only so many entries of one object.
        if layers:
            result["layer_changes"] = layers
        if basemap:
            result["basemap"] = basemap
        if extra:
            result.update(extra)
        return result

    # --- Functions --------------------------------------------------------------------------------

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Open the shared map for this conversation, creating it when there is none. Call this once before adding "
            "to a map. The map persists across the conversation, so later messages add to the same map instead of "
            "drawing a new one. conversation_id is only for a conversation you created in this run, such as with the "
            "Simple Chat action; leave it empty for this conversation."
        )
    )
    def open_map(
        self,
        title: str = "",
        description: str = "",
        first_phase_name: str = "",
        conversation_id: str = "",
        create_if_missing: bool = True,
    ) -> dict:
        def run() -> Dict[str, Any]:
            client = self._shared_map_client()
            actor = self._shared_map_actor(conversation_id)
            items = self._open_items(client, actor)
            wanted = str(title or "").strip().lower()
            chosen = next((item for item in items if wanted and str(item.get("title") or "").lower() == wanted), None)
            chosen = chosen or (items[0] if items else None)
            if chosen:
                return {
                    "map_id": chosen.get("map_id"),
                    "title": chosen.get("title"),
                    "version": chosen.get("version"),
                    "current_phase": chosen.get("current_phase"),
                    "counts": chosen.get("counts"),
                    "created": False,
                    "summary": f"Opened the shared map \"{chosen.get('title')}\" at version {chosen.get('version')}.",
                }
            attached = next(
                (item for item in reversed(attached_maps(actor.conversation))
                 if not wanted or str(item.get("title") or "").lower() == wanted), None,
            )
            if attached:
                target, access = self._resolve_map(client, actor, attached["map_id"])
                details = self._map_details(client, access, target)
                return {
                    "map_id": target,
                    "title": details.get("title"),
                    "version": details.get("version"),
                    "counts": details.get("counts"),
                    "created": False,
                    "read_only": True,
                    "summary": (
                        f"Opened \"{details.get('title')}\" from Documents. It can be viewed here but not changed; "
                        "to map something new, call open_map again with a different title."
                    ),
                }
            if not create_if_missing:
                return {"map_id": None, "created": False, "summary": "This conversation has no shared map."}
            self._require_writer(actor)
            created = client.create_map(actor, {
                "title": str(title or "").strip() or "Shared map",
                "description": str(description or "").strip(),
                "first_phase_name": str(first_phase_name or "").strip(),
                "conversation_id": actor.conversation_id,
            })
            phase = next(
                (item for item in created.get("phases") or [] if item.get("id") == created.get("current_phase_id")), {},
            )
            list_new_map(actor, created)
            return self._change_result(
                actor, created["map_id"], created.get("title") or "", "create_map",
                version=int(created.get("version") or 1), change_id=None, phase=phase,
                summary=f"Created the shared map \"{created.get('title')}\" with phase \"{phase.get('name')}\".",
                extra={"map_id": created["map_id"], "created": True, "current_phase": _phase_view(phase)},
            )

        return self._run("open_map", run)

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Start the next phase of the shared map when the work moves to a new stage, such as from initial "
            "enrichment to follow-up. Later additions are tagged with this phase, so people can see what each stage "
            "found. The previous phase closes."
        )
    )
    def start_phase(self, name: str, description: str = "", color: str = "", map_id: str = "") -> dict:
        def run() -> Dict[str, Any]:
            client = self._shared_map_client()
            actor = self._shared_map_actor()
            target = self._writable_map(client, actor, map_id)
            result = client.start_phase(actor, target, {
                "name": str(name or "").strip(),
                "description": str(description or "").strip(),
                "color": str(color or "").strip(),
            })
            title = (client.get_map(actor, target) or {}).get("title") or ""
            phase = result.get("phase") or {}
            return self._change_result(
                actor, target, title, "start_phase",
                version=int(result.get("version") or 0), change_id=result.get("change_id"), phase=phase,
                summary=f"Started phase {phase.get('id')} \"{phase.get('name')}\" on \"{title}\".",
            )

        return self._run("start_phase", run)

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Add points, paths and areas to the shared map in the current phase. Add each place once, with its source "
            "record (source: {system, record_id}) so a repeat is recognised: on_duplicate 'skip' leaves the existing "
            "feature, 'update' corrects it. features_json is a JSON array; a point has longitude and latitude, a path "
            "or area has kind 'path' or 'area' and coordinates as [longitude, latitude] pairs. Each feature takes a "
            "label, and optionally category, description, observed_at, image_url (https), image_caption, fields "
            "(a list of {label, value}) and color. locations_json, paths_json and areas_json accept the same shapes "
            "as create_map_visualization."
        )
    )
    def add_to_map(
        self,
        features_json: str = "[]",
        locations_json: str = "[]",
        paths_json: str = "[]",
        areas_json: str = "[]",
        phase_id: str = "",
        on_duplicate: str = "skip",
        map_id: str = "",
    ) -> dict:
        def run() -> Dict[str, Any]:
            features = collect_feature_inputs(features_json, locations_json, paths_json, areas_json)
            if not features:
                raise SharedMapError(400, "no_features", "Provide at least one point, path or area to add.")
            if len(features) > MAX_FEATURES_PER_INVOCATION:
                raise SharedMapError(
                    400, "too_many_features", f"Add up to {MAX_FEATURES_PER_INVOCATION} features per call.",
                )
            duplicate_mode = "update" if str(on_duplicate or "").strip().lower() == "update" else "skip"
            client = self._shared_map_client()
            actor = self._shared_map_actor()
            target = self._writable_map(client, actor, map_id)
            added: List[Dict[str, Any]] = []
            updated: List[Dict[str, Any]] = []
            skipped = 0
            images_dropped = 0
            last: Dict[str, Any] = {}
            first_change_id = None
            for start in range(0, len(features), FEATURES_PER_CALL):
                last = client.add_features(actor, target, {
                    "features": features[start:start + FEATURES_PER_CALL],
                    "phase_id": str(phase_id or "").strip(),
                    "on_duplicate": duplicate_mode,
                })
                added.extend(last.get("added") or [])
                updated.extend(last.get("updated") or [])
                skipped += len(last.get("skipped") or [])
                images_dropped += int(last.get("images_dropped") or 0)
                first_change_id = first_change_id or last.get("change_id")
            title = (client.get_map(actor, target) or {}).get("title") or ""
            phase = last.get("phase") or {}
            parts = [part for part in (
                _plural(len(added), "feature") + " added" if added else "",
                _plural(len(updated), "feature") + " updated" if updated else "",
                f"{skipped} already on the map" if skipped else "",
            ) if part]
            summary = f"{'; '.join(parts) or 'Nothing new'} on \"{title}\" in phase \"{phase.get('name')}\"."
            if images_dropped:
                summary += f" Left out {_plural(images_dropped, 'image link')} that weren't https."
            return self._change_result(
                actor, target, title, "add_features",
                version=int(last.get("version") or 0), change_id=last.get("change_id") or first_change_id,
                phase=phase, added=len(added), updated=len(updated), skipped=skipped,
                labels=[item.get("label") for item in [*added, *updated]],
                summary=summary,
                extra={
                    "added": [{"id": item.get("id"), "label": item.get("label")} for item in added],
                    "updated": [{"id": item.get("id"), "label": item.get("label")} for item in updated],
                },
            )

        return self._run("add_to_map", run)

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Correct a feature already on the shared map instead of adding it again. changes_json is a JSON object of "
            "the fields to change, such as label, description, category, fields, latitude and longitude, or coordinates. "
            "The earlier state stays in the map's history."
        )
    )
    def update_map_feature(self, feature_id: str, changes_json: str = "{}", map_id: str = "") -> dict:
        def run() -> Dict[str, Any]:
            changes = _parse_json(changes_json, "changes_json", dict, {})
            if not changes:
                raise SharedMapError(400, "no_changes", "Provide the fields to change in changes_json.")
            client = self._shared_map_client()
            actor = self._shared_map_actor()
            target = self._writable_map(client, actor, map_id)
            result = client.update_feature(actor, target, str(feature_id or "").strip(), {"changes": changes})
            title = (client.get_map(actor, target) or {}).get("title") or ""
            feature = result.get("feature") or {}
            label = feature.get("label") or str(feature_id)
            return self._change_result(
                actor, target, title, "update_feature",
                version=int(result.get("version") or 0), change_id=result.get("change_id"),
                phase=result.get("phase") or {}, updated=0 if result.get("unchanged") else 1, labels=[label],
                summary=f"{'No change to' if result.get('unchanged') else 'Updated'} \"{label}\" on \"{title}\".",
            )

        return self._run("update_map_feature", run)

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Retract a feature that turned out to be wrong or no longer matters, with the reason. Features are "
            "retracted rather than deleted, so earlier versions of the map still show them."
        )
    )
    def retract_map_feature(self, feature_id: str, reason: str, map_id: str = "") -> dict:
        def run() -> Dict[str, Any]:
            client = self._shared_map_client()
            actor = self._shared_map_actor()
            target = self._writable_map(client, actor, map_id)
            result = client.retract_feature(actor, target, str(feature_id or "").strip(), {"reason": str(reason or "").strip()})
            title = (client.get_map(actor, target) or {}).get("title") or ""
            retracted = result.get("retracted") or []
            label = (retracted[0].get("label") if retracted else "") or str(feature_id)
            return self._change_result(
                actor, target, title, "retract_feature",
                version=int(result.get("version") or 0), change_id=result.get("change_id"),
                phase=result.get("phase") or {}, retracted=0 if result.get("unchanged") else 1, labels=[label],
                summary=(
                    f"\"{label}\" was already retracted from \"{title}\"." if result.get("unchanged")
                    else f"Retracted \"{label}\" from \"{title}\"."
                ),
            )

        return self._run("retract_map_feature", run)

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Read the shared map's phases, counts, layers and most recent changes, so you know what is already on it before "
            "adding more."
        )
    )
    def get_map_summary(self, map_id: str = "") -> dict:
        def run() -> Dict[str, Any]:
            client = self._shared_map_client()
            actor = self._shared_map_actor()
            target, access = self._resolve_map(client, actor, map_id)
            details = self._map_details(client, access, target)
            version = int(details.get("version") or 0)
            layers = details.get("layers")
            if layers is None and client.supports_layers():
                layers = (client.list_layers(access.actor, target) or {}).get("items")
            layers, hidden = split_layers(layers, access.actor.user_id)
            changes = client.list_changes(
                access.actor, target, since_version=max(0, version - SUMMARY_RECENT_CHANGES), limit=SUMMARY_RECENT_CHANGES,
            )
            recent = visible_changes(client, access.actor, target, (changes or {}).get("items") or [])
            return {
                "map_id": target,
                "title": details.get("title"),
                "version": version,
                "current_phase_id": details.get("current_phase_id"),
                "phases": details.get("phases") or [],
                "counts": details.get("counts") or {},
                "layers": [
                    _layer_summary(layer) for layer in layers
                ],
                **({HIDDEN_COUNT: hidden} if hidden else {}),
                "recent_changes": [
                    {key: change.get(key) for key in ("version", "action", "phase_id", "added", "updated", "retracted", "labels", "at")}
                    for change in recent
                    if int(change.get("version") or 0) <= version
                ],
                "read_only": not access.can_write or access.owner_scope != actor.scope,
            }

        return self._run("get_map_summary", run)

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Point the conversation at the live shared map, optionally as it stood at an earlier version or for "
            "chosen phases (phases as IDs such as 'P1,P2'). Use this when someone asks to see the map."
        )
    )
    def show_map(self, map_id: str = "", as_of_version: int = 0, phases: str = "") -> dict:
        def run() -> Dict[str, Any]:
            client = self._shared_map_client()
            actor = self._shared_map_actor()
            target, access = self._resolve_map(client, actor, map_id)
            details = self._map_details(client, access, target)
            version = int(details.get("version") or 0)
            shown = int(as_of_version or 0)
            if shown and not 1 <= shown <= version:
                raise SharedMapError(400, "invalid_version", f"as_of_version must be between 1 and {version}.")
            current = next(
                (item for item in details.get("phases") or [] if item.get("id") == details.get("current_phase_id")), {},
            )
            counts = details.get("counts") or {}
            result = self._change_result(
                actor, target, details.get("title") or "", "show",
                version=shown or version, change_id=None, phase=current,
                summary=(
                    f"Showing \"{details.get('title')}\""
                    f"{f' as of version {shown}' if shown else ''}: {_plural(int(counts.get('active') or 0), 'feature')} "
                    f"in {_plural(len(details.get('phases') or []), 'phase')}."
                ),
            )
            record_map_use(actor.conversation, map_document_id(target), USE_KIND_SHOWN, message_id=actor.message_id)
            result["shared_map"]["phases_filter"] = str(phases or "").strip()
            return result

        return self._run("show_map", run)

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Save the shared map as a file the person can download and open in mapping software. file_format is "
            "geojson or kml. Leave map_id empty for this conversation's map. phases limits it to phase IDs such as "
            "P1,P2; leave it empty for the whole map. The file holds the map's points, paths and areas with their "
            "details, not its imagery or data layers, photos or background map. It is listed with the answer. "
            "Call it once for each format wanted, after the map is finished."
        )
    )
    def export_map(self, file_format: str = "geojson", phases: str = "", map_id: str = "") -> dict:
        def run() -> Dict[str, Any]:
            wanted = str(file_format or "").strip().lower().lstrip(".")
            if wanted not in MAP_EXPORT_FORMATS:
                raise SharedMapError(400, "invalid_request", "file_format must be geojson or kml.")
            client = self._shared_map_client()
            actor = self._shared_map_actor()
            target, access = self._resolve_map(client, actor, map_id)
            details = self._map_details(client, access, target)
            version = int(details.get("version") or 1)
            chosen = ",".join(part.strip() for part in str(phases or "").split(",") if part.strip())
            # The version and title this person may see, as the Download menu's export gives them.
            name, content = client.export(
                access.actor, target, wanted, as_of_version=version, phases=chosen,
                title="" if access.live else access.frozen_title,
            )
            title = str(details.get("title") or "")
            card = save_action_file(
                self, "export_map", file_name=action_file_name(name, wanted, "map"), content=content,
                file_format=wanted, user_id=access.actor.user_id, conversation_id=actor.conversation_id,
                summary=f"Version {version} of the map, without its layers or photos",
                # The file states when it was made, so its bytes differ each time.
                identity=f"{target}:{version}:{chosen}",
            )
            return {
                "file_name": card["file_name"], "title": title, "version": version,
                "summary": f"Saved \"{title}\" at version {version} as {card['file_name']}.",
                "left_out": "Imagery and data layers, photos and the background map are not in the file.",
                GENERATED_FILE_KEY: card,
            }

        return self._run("export_map", run)

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Show two imagery layers of the shared map side by side, with a divider people drag, such as the same place "
            "before and after a date. Put the earlier layer on the left. It changes nothing on the map. get_map_summary "
            "lists the layer ids and their dates; add the layers first if they aren't on the map."
        )
    )
    def compare_map_layers(self, left_layer_id: str, right_layer_id: str, map_id: str = "") -> dict:
        def run() -> Dict[str, Any]:
            if not is_map_compare_enabled(get_settings()):
                raise SharedMapError(403, "compare_off", "Comparing imagery layers is turned off, or imagery layers are.")
            left, right = str(left_layer_id or "").strip(), str(right_layer_id or "").strip()
            if left == right:
                raise SharedMapError(400, "same_layer", "Name two different layers to compare.")
            client = self._shared_map_client()
            client.require_layer_support()
            actor = self._shared_map_actor()
            target, access = self._resolve_map(client, actor, map_id)
            details = self._map_details(client, access, target)
            layers = details.get("layers")
            if layers is None:
                layers = (client.list_layers(access.actor, target) or {}).get("items")
            shown, _hidden = split_layers(layers, access.actor.user_id)
            titles = {layer.get("id"): str(layer.get("title") or "") for layer in shown if layer.get("kind") == RASTER_KIND}
            missing = [layer_id or "(empty)" for layer_id in (left, right) if layer_id not in titles]
            if missing:
                raise SharedMapError(
                    404, "layer_not_on_map",
                    f"Not an imagery layer on this map: {', '.join(missing)}. The map's imagery layers are: {', '.join(titles) or 'none'}.",
                )
            current = next(
                (item for item in details.get("phases") or [] if item.get("id") == details.get("current_phase_id")), {},
            )
            result = self._change_result(
                actor, target, details.get("title") or "", "compare_layers",
                version=int(details.get("version") or 0), change_id=None, phase=current, labels=[titles[left], titles[right]],
                summary=f"Comparing \"{titles[left]}\" on the left with \"{titles[right]}\" on the right on \"{details.get('title')}\".",
                extra={"compare": {"left": left, "right": right}},
            )
            record_map_use(actor.conversation, map_document_id(target), USE_KIND_SHOWN, message_id=actor.message_id)
            return result

        return self._run("compare_map_layers", run)

    @staticmethod
    def _layer_to_change(client: MapServerClient, actor: MapActor, map_id: str, layer_id: str) -> Optional[Dict[str, Any]]:
        """The layer with this ID, refused when this person may not see it. None when the map has no such layer now."""
        held = (client.list_layers(actor, map_id) or {}).get("items") or []
        layer = next((item for item in held if item.get("id") == str(layer_id or "").strip()), None)
        if layer is not None and not may_see_layer(layer, actor.user_id):
            raise SharedMapError(403, "layer_not_visible", "This person can't open the file behind that layer, so they can't change it.")
        return layer

    def _change_layer(
        self, operation: str, map_id: str, change: Callable[..., Tuple[Dict[str, Any], str, str]], *, kinds: Sequence[str] = LAYER_KINDS,
    ) -> Dict[str, Any]:
        """Run one change to a map's layers. ``change`` returns the server's reply, what was done and the verb for it.

        ``kinds`` are the kinds of layer it can be about; one of them must be turned on.
        """
        def run() -> Dict[str, Any]:
            settings = get_settings()
            turned_on = {RASTER_KIND: is_map_raster_layers_enabled(settings), VECTOR_KIND: is_map_data_layers_enabled(settings)}
            if not any(turned_on[kind] for kind in kinds):
                raise SharedMapError(403, "layers_off", DATA_LAYERS_OFF_MESSAGE if kinds == (VECTOR_KIND,) else LAYERS_OFF_MESSAGE)
            client = self._shared_map_client()
            client.require_layer_support()
            actor = self._shared_map_actor()
            target = self._writable_map(client, actor, map_id)
            result, kind, verb = change(client, actor, target, settings)
            title = (client.get_map(actor, target) or {}).get("title") or ""
            layer = result.get("layer") or {}
            named = f"{LAYER_KIND_NAMES.get(layer.get('kind'), 'layer')} \"{layer.get('title')}\" on \"{title}\""
            unchanged = bool(result.get("unchanged"))
            return self._change_result(
                actor, target, title, operation,
                version=int(result.get("version") or 0), change_id=result.get("change_id"),
                phase=result.get("phase") or {}, layers={} if unchanged else {kind: 1}, labels=[layer.get("title") or ""],
                summary=(
                    f"No change to the {named}." if unchanged else f"{verb} the {named}."
                ),
                extra={"layer": _layer_summary(layer)},
            )

        return self._run(operation, run)

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Add imagery, such as a satellite scene or a vegetation index, to the shared map under its features. "
            "layer_json is the layer that an imagery action's prepare_map_layer returned, unchanged. For an uploaded "
            "GeoTIFF it is {\"document_id\": \"...\"} instead, with optional bands (one band number, or three for red, "
            "green and blue), render (natural for three bands or class colors; grey, viridis, magma or terrain for one "
            "band) and title. People who can't open that file don't see its layer. A map holds up to "
            "8 layers; adding one that is already there changes nothing. Each new layer goes on top."
        )
    )
    def add_map_layer(self, layer_json: str, map_id: str = "") -> dict:
        def change(client: MapServerClient, actor: MapActor, target: str, settings: Dict[str, Any]):
            try:
                layer = layer_from_reference(
                    actor.user_id, layer_json, settings, client_factory=self._catalog_client_factory,
                )
            except ValueError as exc:
                raise SharedMapError(400, "invalid_layer", str(exc)) from exc
            except CatalogError as exc:
                raise SharedMapError(502, exc.error_type, exc.message) from exc
            return client.add_layer(actor, target, layer), "added", "Added"

        return self._change_layer("add_layer", map_id, change, kinds=(RASTER_KIND,))

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Draw every feature of an uploaded map file (GeoJSON, KML, KMZ, GPX, a shapefile or a GeoPackage in a "
            "workspace) on the shared map as a data layer, straight from the file. Use this instead of copying the "
            "file's features into add_to_map. A GeoJSON file saved in this conversation by create_geojson_file, such as "
            "computed cells with a score, is drawn the same way from its file_id (a saved file's artifact_message_id), in "
            "place of document_id. layer names one of the file's layers and is needed only when it has "
            "several. style_json is a JSON object with any of color (#rrggbb), fill_opacity (0 to 1), line_width (1 to 8) "
            "and color_by. color_by is a property's name, or an object with property, type (categories or range), "
            "categories (a list of values, or of {value, color}, up to 12), ramp (yellow_red, blue, viridis or "
            "purple_green), min, max, unit and other_color; what is left out comes from the values in the file, and the "
            "map shows a legend. label_property is the property that names each feature. A map holds up to 8 data layers. "
            "To color one that is already there differently, use update_map_layer."
        )
    )
    def add_document_features_to_map(
        self, document_id: str = "", layer: str = "", title: str = "", style_json: str = "", label_property: str = "",
        map_id: str = "", file_id: str = "",
    ) -> dict:
        def change(client: MapServerClient, actor: MapActor, target: str, settings: Dict[str, Any]):
            client.require_data_layer_support(saved_file=bool(str(file_id or "").strip()))
            try:
                record = build_document_layer(
                    actor.user_id, document_id, settings, file_id=file_id, layer=layer, title=title, style=style_json,
                    label_property=label_property, conversation_id=actor.conversation_id,
                )
            except ValueError as exc:
                raise SharedMapError(400, getattr(exc, "error_type", "invalid_layer"), str(exc)) from exc
            return client.add_layer(actor, target, record), "added", "Added"

        return self._change_layer("add_layer", map_id, change, kinds=(VECTOR_KIND,))

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Change how a layer already on the shared map is shown. changes_json is a JSON object with any of "
            "title, opacity (0 to 1), visible (true or false) and order (higher is on top). A data layer also takes "
            "style and label_property, as add_document_features_to_map does. To show other imagery or another file, add "
            "a new layer. get_map_summary lists the layer ids."
        )
    )
    def update_map_layer(self, layer_id: str, changes_json: str, map_id: str = "") -> dict:
        def change(client: MapServerClient, actor: MapActor, target: str, _settings: Dict[str, Any]):
            changes = _parse_json(changes_json, "changes_json", dict, {})
            layer = self._layer_to_change(client, actor, target, layer_id)
            if {"style", "label_property"} & set(changes):
                if layer and layer.get("kind") == VECTOR_KIND:
                    try:
                        changes = resolve_layer_changes(layer, changes, actor.user_id, conversation_id=actor.conversation_id)
                    except ValueError as exc:
                        raise SharedMapError(400, getattr(exc, "error_type", "invalid_layer"), str(exc)) from exc
            return client.update_layer(actor, target, str(layer_id or "").strip(), changes), "updated", "Updated"

        return self._change_layer("update_layer", map_id, change)

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Take a layer off the shared map, with the reason. Earlier versions of the map still show it."
        )
    )
    def remove_map_layer(self, layer_id: str, reason: str, map_id: str = "") -> dict:
        def change(client: MapServerClient, actor: MapActor, target: str, _settings: Dict[str, Any]):
            self._layer_to_change(client, actor, target, layer_id)
            result = client.remove_layer(actor, target, str(layer_id or "").strip(), str(reason or "").strip())
            return result, "removed", "Removed"

        return self._change_layer("remove_layer", map_id, change)

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Set the background of the shared map for everyone: microsoft.base.road for streets, microsoft.imagery for "
            "a satellite picture with no date, or none for a plain background. For imagery of a date, add a layer instead."
        )
    )
    def set_basemap(self, basemap: str, map_id: str = "") -> dict:
        def run() -> Dict[str, Any]:
            chosen = str(basemap or "").strip()
            client = self._shared_map_client()
            client.require_layer_support()
            actor = self._shared_map_actor()
            target = self._writable_map(client, actor, map_id)
            before = client.get_map(actor, target) or {}
            result = client.update_map(actor, target, {"basemap": chosen})
            title = before.get("title") or ""
            version = int(result.get("version") or 0)
            changed = version != int(before.get("version") or 0)
            return self._change_result(
                actor, target, title, "update_map",
                version=version, change_id=result.get("change_id"),
                phase=result.get("phase") or {}, basemap=chosen if changed else "",
                summary=f"{'Set' if changed else 'Kept'} the background of \"{title}\" as {chosen}.",
            )

        return self._run("set_basemap", run)
