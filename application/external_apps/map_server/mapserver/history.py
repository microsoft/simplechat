# history.py
"""What it takes to put a map's items back to how they were at an earlier version.

An item is a feature or a layer, of imagery or of data. Going back is always a new version: something added since is taken off
the map, something taken off since comes back, and something changed since gets its earlier content again. The
versions in between stay as they were, and so does what each of them shows.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from . import validation
from .map_layer_contract import CHANGEABLE_FIELDS

# The map document and the change take one operation each of the hundred a batch holds.
BATCH_ROOM = 98
# The field that says from which version an item is off the map.
GONE_FIELD = {"feature": "retracted_version", "layer": "removed_version"}


def present_at(item: Dict[str, Any], version: int) -> bool:
    """Whether a feature or layer was on the map at a version. Every read of an earlier version goes by this."""
    gone = item.get(GONE_FIELD[item["type"]])
    if item["created_version"] > version or (gone is not None and gone <= version):
        return False
    return not any(start <= version <= end for start, end in item.get("absent_spans") or [])


def shown_since(item: Dict[str, Any], version: int, state_start: int) -> int:
    """The version from which the item has looked as it did at ``version``. Coming back counts as a change."""
    returned = [end + 1 for _, end in item.get("absent_spans") or [] if end < version]
    return max([state_start, *returned])


def last_touched(item: Dict[str, Any]) -> int:
    """The newest version that changed the item in any way."""
    spans = item.get("absent_spans") or []
    returned = spans[-1][1] + 1 if spans else 0
    return max(item["version_start"], item.get(GONE_FIELD[item["type"]]) or 0, returned)


@dataclass(frozen=True)
class Step:
    """One item to put back: to this content, or off the map when ``content`` is None."""

    item: Dict[str, Any]
    content: Optional[Dict[str, Any]]

    @property
    def comes_back(self) -> bool:
        return self.content is not None and self.item["status"] != "active"

    @property
    def cost(self) -> int:
        """Batch operations: new content also keeps a revision of the content it replaces."""
        return 2 if self.content is not None and _differs(self.item, self.content) else 1


@dataclass
class Rewind:
    """Everything one restore or undo has to do from where the map is now."""

    steps: List[Step]
    basemap: Optional[str] = None
    refused: List[Dict[str, Any]] = field(default_factory=list)


def _differs(item: Dict[str, Any], content: Dict[str, Any]) -> bool:
    return any(item.get(name) != value for name, value in content.items())


def _content(state: Dict[str, Any], item_type: str) -> Dict[str, Any]:
    if item_type == "layer":
        return {name: state[name] for name in CHANGEABLE_FIELDS[state["kind"]]}
    content = {name: state.get(name) for name in validation.CONTENT_FIELDS}
    # A kept revision leaves the key out, so it is made again from the source.
    content["dup_key"] = validation.duplicate_key(state["kind"], state.get("source"))
    return content


def steps_to(items: Iterable[Dict[str, Any]], states: Sequence[Dict[str, Any]]) -> List[Step]:
    """The steps from the items as they are to the states they had. An item without a state was not on the map."""
    wanted = {state["id"]: state for state in states}
    steps = []
    for item in items:
        state = wanted.get(item["id"])
        if state is None:
            if item["status"] == "active":
                steps.append(Step(item, None))
            continue
        content = _content(state, item["type"])
        if item["status"] != "active" or _differs(item, content):
            steps.append(Step(item, content))
    # What leaves goes first, so the map never counts more than it is allowed to on the way.
    return sorted(steps, key=lambda step: step.content is not None)


def in_batches(steps: Sequence[Step]) -> List[List[Step]]:
    """The steps in groups that each fit one batch. There is always one, even when it is empty."""
    groups: List[List[Step]] = [[]]
    room = BATCH_ROOM
    for step in steps:
        if step.cost > room:
            groups.append([])
            room = BATCH_ROOM
        groups[-1].append(step)
        room -= step.cost
    return groups


def refusal(item: Dict[str, Any], code: str, message: str) -> Dict[str, Any]:
    """Why an undo leaves one item as it is. Safe to show."""
    label = item["label"] if item["type"] == "feature" else item["title"]
    return {"id": item["id"], "kind": item["type"], "label": label, "code": code, "message": message}


def refuse_what_no_longer_fits(
    steps: List[Step], features: Sequence[Dict[str, Any]], layers: Sequence[Dict[str, Any]], *,
    max_features: int, layer_limits: Mapping[str, int],
) -> Rewind:
    """Leave out the steps that would repeat a source record on the map or go over one of its limits."""
    replaced = {step.item["id"] for step in steps}
    holders = {
        feature["dup_key"] for feature in features
        if feature["status"] == "active" and feature["id"] not in replaced and feature.get("dup_key")
    }
    room = {
        "feature": max_features - sum(feature["status"] == "active" for feature in features),
        **{
            kind: limit - sum(layer["status"] == "active" and layer["kind"] == kind for layer in layers)
            for kind, limit in layer_limits.items()
        },
    }
    rewind = Rewind([])
    for step in steps:
        counted = "feature" if step.item["type"] == "feature" else step.item["kind"]
        dup_key = (step.content or {}).get("dup_key")
        if dup_key and dup_key in holders:
            rewind.refused.append(refusal(step.item, "already_on_map", "Another feature now has the same source record."))
            continue
        if step.comes_back and room[counted] <= 0:
            rewind.refused.append(refusal(step.item, "limit", "The map is full."))
            continue
        if step.content is None:
            room[counted] += 1
        elif step.comes_back:
            room[counted] -= 1
        if dup_key:
            holders.add(dup_key)
        rewind.steps.append(step)
    return rewind
