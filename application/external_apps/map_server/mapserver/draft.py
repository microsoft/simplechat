# draft.py
"""The next version of a map while it is being put together: every write collects its changes here.

A draft starts from the map document and reads items as they are needed. Several steps can touch the same item, and
each sees what the ones before it did. ``plan`` then turns the difference into one batch: a new item is created, an
item whose content changed leaves a revision of what it was, and an item that only left the map is replaced.
Nothing is written until the engine commits that batch, so a draft that is given up changes nothing.
"""

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from . import validation
from .auth import Actor
from .errors import conflict, invalid, not_found
from .history import GONE_FIELD
from .map_layer_contract import LAYER_KIND_NAMES, MAX_LAYER_ORDER
from .settings import Settings
from .store import MAX_BATCH_OPERATIONS, MapStore

SCHEMA_VERSION = 1
MAX_PHASES = 50
MAX_BASEMAP_HISTORY = 500
PHASE_COLORS = ("#0d6efd", "#fd7e14", "#20c997", "#d63384", "#6f42c1", "#ffc107", "#198754", "#dc3545", "#0dcaf0", "#6610f2")
ZERO_COUNTS = {"active": 0, "retracted": 0, "point": 0, "path": 0, "area": 0}


@dataclass
class WritePlan:
    """What one write changes, besides the map document itself."""

    phase_id: str = ""
    creates: List[Dict[str, Any]] = field(default_factory=list)
    replaces: List[Dict[str, Any]] = field(default_factory=list)
    added: List[str] = field(default_factory=list)
    updated: List[str] = field(default_factory=list)
    retracted: List[str] = field(default_factory=list)
    reactivated: List[str] = field(default_factory=list)
    layers_added: List[str] = field(default_factory=list)
    layers_updated: List[str] = field(default_factory=list)
    layers_removed: List[str] = field(default_factory=list)
    layers_reactivated: List[str] = field(default_factory=list)
    skipped: int = 0
    labels: List[str] = field(default_factory=list)
    note: str = ""
    origin: str = ""
    request_id: str = ""
    # Which restore or undo a change belongs to. Only those two have it.
    rewind: Dict[str, Any] = field(default_factory=dict)
    no_op: bool = False
    result: Dict[str, Any] = field(default_factory=dict)


def find_phase(map_doc: Dict[str, Any], phase_id: Optional[str]) -> Optional[Dict[str, Any]]:
    return next((phase for phase in map_doc.get("phases", []) if phase["id"] == phase_id), None)


def new_phase(order: int, name: str, description: str, color: str, actor: Actor, now: str, version: int) -> Dict[str, Any]:
    return {
        "id": f"P{order}",
        "order": order,
        "name": name,
        "description": description,
        "color": color or PHASE_COLORS[(order - 1) % len(PHASE_COLORS)],
        "status": "open",
        "started_by": actor.summary(),
        "started_at": now,
        "started_version": version,
        "closed_at": None,
        "closed_version": None,
    }


def feature_content(content: Dict[str, Any]) -> Dict[str, Any]:
    return {name: copy.deepcopy(content.get(name)) for name in validation.CONTENT_FIELDS}


def revision_doc(item: Dict[str, Any], version: int) -> Dict[str, Any]:
    """An item's state up to this version, kept so the map can be shown as it was."""
    revision = copy.deepcopy(item)
    revision.update({
        "id": f"{item['id']}@r{item['revision']}",
        "type": f"{item['type']}_rev",
        f"{item['type']}_id": item["id"],
        "valid_from_version": item["version_start"],
        "valid_to_version": version - 1,
    })
    revision.pop("dup_key", None)
    return revision


@dataclass
class _Item:
    """An item as the map holds it, or None for a new one, and as the draft leaves it."""

    before: Optional[Dict[str, Any]]
    now: Dict[str, Any]


class MapDraft:
    def __init__(self, store: MapStore, settings: Settings, actor: Actor, map_doc: Dict[str, Any], version: int, now: str):
        self.map_doc = map_doc
        self.version = version
        self._store = store
        self._settings = settings
        self._actor = actor
        self.now = now
        self._items: Dict[str, _Item] = {}
        self._known_sources: Set[str] = set()
        self._layers_read = False
        self._map_changed = False
        map_doc["counts"] = dict(ZERO_COUNTS, **map_doc.get("counts", {}))

    # --- Reading ----------------------------------------------------------------------------------

    def keep(self, stored: Dict[str, Any]) -> Dict[str, Any]:
        """The draft's own copy of a stored item. One already in the draft is not read over."""
        return self._items.setdefault(stored["id"], _Item(stored, copy.deepcopy(stored))).now

    async def _read(self, item_id: str, item_type: str) -> Dict[str, Any]:
        if item_id in self._items:
            return self._items[item_id].now
        stored = await self._store.read_item(self.map_doc["map_id"], item_id)
        if not stored or stored.get("type") != item_type:
            raise not_found(f"{item_type}_not_found", f"{item_type.capitalize()} not found.")
        return self.keep(stored)

    async def feature(self, feature_id: str) -> Dict[str, Any]:
        return await self._read(feature_id, "feature")

    async def layer(self, layer_id: str) -> Dict[str, Any]:
        return await self._read(layer_id, "layer")

    async def active_layers(self) -> List[Dict[str, Any]]:
        if not self._layers_read:
            for stored in await self._store.query_layers(self.map_doc["map_id"]):
                self.keep(stored)
            self._layers_read = True
        return [item.now for item in self._items.values() if item.now["type"] == "layer" and item.now["status"] == "active"]

    async def read_sources(self, dup_keys: Iterable[str]) -> None:
        """Read the active features that hold any of these source records, in one query."""
        wanted = sorted(set(dup_keys) - self._known_sources)
        if wanted:
            for stored in await self._store.query_features(self.map_doc["map_id"], dup_keys=wanted):
                self.keep(stored)
            self._known_sources.update(wanted)

    async def source_holder(self, dup_key: Optional[str]) -> Optional[Dict[str, Any]]:
        """The active feature that has this source record, counting what the draft has already done."""
        if not dup_key:
            return None
        await self.read_sources([dup_key])
        return next(
            (
                item.now for item in self._items.values()
                if item.now["type"] == "feature" and item.now["status"] == "active" and item.now.get("dup_key") == dup_key
            ),
            None,
        )

    def is_new(self, item: Dict[str, Any]) -> bool:
        return self._items[item["id"]].before is None

    def is_changed(self, item: Dict[str, Any]) -> bool:
        return item["version_start"] == self.version

    def phase(self, phase_id: str = "") -> Dict[str, Any]:
        """The phase a change belongs to: the one named, while it is open, or the current one."""
        if not phase_id:
            return find_phase(self.map_doc, self.map_doc["current_phase_id"])
        validation.require_phase_id(phase_id)
        phase = find_phase(self.map_doc, phase_id)
        if phase is None:
            raise not_found("phase_not_found", "Phase not found.")
        if phase["status"] != "open":
            raise conflict("phase_closed", f"Phase {phase['id']} is closed. Use the current phase or start a new one.")
        return phase

    # --- Changing ---------------------------------------------------------------------------------

    def _stamp(self, item: Dict[str, Any]) -> None:
        item.update({"updated_by": self._actor.summary(), "updated_at": self.now})

    def _new_content(self, item: Dict[str, Any]) -> None:
        """Start a new state of an item, once per version however many steps change it."""
        if not self.is_changed(item):
            item.update({"revision": item["revision"] + 1, "version_start": self.version})
        self._stamp(item)

    def _count(self, kind: str, active: int, retracted: int) -> None:
        counts = self.map_doc["counts"]
        for name, change in (("active", active), (kind, active), ("retracted", retracted)):
            counts[name] = max(0, counts[name] + change)

    def _new_item(self, item_id: str, item_type: str) -> Dict[str, Any]:
        return {
            "id": item_id,
            "map_id": self.map_doc["map_id"],
            "type": item_type,
            "schema_version": SCHEMA_VERSION,
            "status": "active",
            "revision": 1,
            "created_version": self.version,
            "version_start": self.version,
            "created_by": self._actor.summary(),
            "created_at": self.now,
            "updated_by": self._actor.summary(),
            "updated_at": self.now,
        }

    def add_feature(self, content: Dict[str, Any], phase: Dict[str, Any]) -> Dict[str, Any]:
        if self.map_doc["counts"]["active"] >= self._settings.max_active_features:
            raise conflict(
                "map_full",
                f"A map holds up to {self._settings.max_active_features} active features. Retract ones that no longer matter.",
            )
        sequence = int(self.map_doc.get("feature_seq") or 0) + 1
        self.map_doc["feature_seq"] = sequence
        feature = {
            **self._new_item(f"F-{sequence:04d}", "feature"),
            "kind": content["kind"],
            **feature_content(content),
            "phase_id": phase["id"],
            "last_phase_id": phase["id"],
            "retracted_version": None,
            "retract_reason": None,
        }
        self._items[feature["id"]] = _Item(None, feature)
        self._count(feature["kind"], 1, 0)
        return feature

    def change_feature(self, feature: Dict[str, Any], content: Dict[str, Any], phase: Dict[str, Any]) -> bool:
        """Give a feature new content. False when it already has it."""
        if validation.content_equal(feature, content):
            return False
        feature.update(feature_content(content))
        feature["last_phase_id"] = phase["id"]
        self._new_content(feature)
        return True

    def retract_feature(self, feature: Dict[str, Any], reason: str, phase: Dict[str, Any]) -> None:
        feature.update({
            "status": "retracted", "retracted_version": self.version, "retract_reason": reason, "last_phase_id": phase["id"],
        })
        self._stamp(feature)
        self._count(feature["kind"], -1, 1)

    async def add_layer(self, content: Dict[str, Any]) -> Dict[str, Any]:
        active = await self.active_layers()
        limit = self._settings.layer_limits[content["kind"]]
        if sum(layer["kind"] == content["kind"] for layer in active) >= limit:
            raise conflict(
                "too_many_layers",
                f"A map holds up to {limit} {LAYER_KIND_NAMES[content['kind']]}s. Remove one that no longer matters.",
            )
        sequence = int(self.map_doc.get("layer_seq") or 0) + 1
        top = max((layer["order"] for layer in active), default=0)
        layer = {
            **self._new_item(f"L-{sequence:04d}", "layer"),
            **content,
            "order": min(top + 1, MAX_LAYER_ORDER) if content["order"] is None else content["order"],
            "removed_version": None,
            "remove_reason": None,
        }
        self._items[layer["id"]] = _Item(None, layer)
        self.map_doc["layer_seq"] = sequence
        self.map_doc["layer_count"] = len(active) + 1
        return layer

    def change_layer(self, layer: Dict[str, Any], changes: Dict[str, Any]) -> bool:
        """Change how a layer is shown. False when it is already shown that way."""
        if all(layer[name] == value for name, value in changes.items()):
            return False
        layer.update(changes)
        self._new_content(layer)
        return True

    def remove_layer(self, layer: Dict[str, Any], reason: str) -> None:
        layer.update({"status": "removed", "removed_version": self.version, "remove_reason": reason})
        self._stamp(layer)
        self.map_doc["layer_count"] = max(0, int(self.map_doc.get("layer_count") or 0) - 1)

    def bring_back(self, item: Dict[str, Any]) -> None:
        """Put a retracted feature or removed layer back on the map from this version on.

        The versions it was away for are kept on it, so an earlier version still shows the map without it.
        """
        gone = GONE_FIELD[item["type"]]
        item["absent_spans"] = [*(item.get("absent_spans") or []), [item[gone], self.version - 1]]
        reason = "retract_reason" if item["type"] == "feature" else "remove_reason"
        item.update({"status": "active", gone: None, reason: None})
        self._stamp(item)
        if item["type"] == "feature":
            self._count(item["kind"], 1, -1)
        else:
            self.map_doc["layer_count"] = int(self.map_doc.get("layer_count") or 0) + 1

    def set_restoring(self, progress: Optional[Dict[str, Any]]) -> None:
        """Mark the map as part way through a restore or undo, or clear the mark."""
        if progress is None:
            self.map_doc.pop("restoring", None)
        else:
            self.map_doc["restoring"] = progress
        self._map_changed = True

    def set_map_values(self, values: Dict[str, Any]) -> bool:
        """Set the title, description or basemap. False when the map already has them."""
        map_doc = self.map_doc
        if all(map_doc.get(name) == value for name, value in values.items()):
            return False
        if values.get("basemap", map_doc["basemap"]) != map_doc["basemap"]:
            # A map made before the history was kept is taken to have had one basemap until now.
            history = map_doc.get("basemap_history") or [{"version": 1, "basemap": map_doc["basemap"]}]
            earlier = [entry for entry in history if entry["version"] != self.version]
            map_doc["basemap_history"] = [*earlier, {"version": self.version, "basemap": values["basemap"]}][-MAX_BASEMAP_HISTORY:]
        map_doc.update(values)
        self._map_changed = True
        return True

    def start_phase(self, name: str, description: str = "", color: str = "") -> Dict[str, Any]:
        phases = self.map_doc.setdefault("phases", [])
        if len(phases) >= MAX_PHASES:
            raise conflict("too_many_phases", f"A map can have up to {MAX_PHASES} phases.")
        current = find_phase(self.map_doc, self.map_doc.get("current_phase_id"))
        if current and current["status"] == "open":
            current.update({"status": "closed", "closed_at": self.now, "closed_version": self.version})
        order = int(self.map_doc.get("phase_seq") or len(phases)) + 1
        phase = new_phase(order, name, description, color, self._actor, self.now, self.version)
        phases.append(phase)
        self.map_doc.update({"phase_seq": order, "current_phase_id": phase["id"]})
        self._map_changed = True
        return phase

    def change_phase(self, phase_id: str, changes: Dict[str, Any]) -> Dict[str, Any]:
        phase = find_phase(self.map_doc, phase_id)
        if phase is None:
            raise not_found("phase_not_found", "Phase not found.")
        if any(phase.get(name) != value for name, value in changes.items()):
            phase.update(changes)
            self._map_changed = True
        return phase

    # --- Finishing --------------------------------------------------------------------------------

    def items(self, ids: Sequence[str]) -> List[Dict[str, Any]]:
        return [self._items[item_id].now for item_id in ids]

    def plan(self, **details: Any) -> WritePlan:
        """Everything the draft changed, as one batch. ``no_op`` when that is nothing."""
        plan = WritePlan(**details)
        listed = {
            "feature": (plan.added, plan.updated, plan.retracted, plan.reactivated),
            "layer": (plan.layers_added, plan.layers_updated, plan.layers_removed, plan.layers_reactivated),
        }
        new_docs: List[Dict[str, Any]] = []
        changed_docs: List[Dict[str, Any]] = []
        for item_id, item in self._items.items():
            added, updated, removed, reactivated = listed[item.now["type"]]
            if item.before is None:
                new_docs.append(item.now)
                added.append(item_id)
            elif item.now == item.before:
                continue
            else:
                if self.is_changed(item.now):
                    plan.creates.append(revision_doc(item.before, self.version))
                plan.replaces.append(item.now)
                changed_docs.append(item.now)
                if item.now["status"] != "active":
                    removed.append(item_id)
                else:
                    (updated if item.before["status"] == "active" else reactivated).append(item_id)
        plan.creates.extend(new_docs)
        plan.labels = plan.labels or [doc["label" if doc["type"] == "feature" else "title"] for doc in [*new_docs, *changed_docs]]
        plan.no_op = not (plan.creates or plan.replaces or self._map_changed)
        # The map document and the change take one operation each.
        if 2 + len(plan.creates) + len(plan.replaces) > MAX_BATCH_OPERATIONS:
            raise invalid("Too many changes for one call. Send fewer.", code="too_many_changes")
        return plan
