# shared_map_history.py
"""
A shared map with a history, for browser tests of the History and Ask AI tabs and the classic viewer.
Version: 1.0.384
Implemented in: 1.0.384

It keeps one map the way SimpleChat's shared-map routes answer for it: a snapshot of any version, the change log,
restore, undo and Ask AI. What Ask AI answers is set by the test. Everything is synthetic, and every write is recorded for the test to check.
"""

import copy
import struct
import zlib
from urllib.parse import parse_qs, urlsplit

MAP_ID = "map-0123456789abcdef0123"
MAP_TITLE = "Harbour survey"


def _tile(size=256, step=64):
    """A pale tile with a faint grid, so a picture of the map reads as a map and shows no real place."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(
        b"\0" + bytes(2 if x % step == 0 or y % step == 0 else 1 if (x // step + y // step) % 2 else 0 for x in range(size))
        for y in range(size)
    )
    palette = bytes((236, 240, 244, 230, 236, 241, 210, 219, 228))
    header = struct.pack(">IIBBBBB", size, size, 8, 3, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"PLTE", palette) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


TILE = _tile()
PLACES = {
    "F-0001": ("Pier", -122.345, 47.605),
    "F-0002": ("Lighthouse", -122.36, 47.62),
    "F-0003": ("Depot", -122.33, 47.612),
    "F-0004": ("Fuel dock", -122.35, 47.598),
}
ANALYST = {"display_name": "Avery Stone", "agent": {"name": "Field analyst"}}
AVERY = {"display_name": "Avery Stone"}


class SharedMapHistoryServer:
    def __init__(self, *, can_restore=True, parts=1):
        self.can_restore = can_restore
        self.can_ask = False
        self.can_write = True
        # The next answers of Ask AI: (status, body, the places on the map after it or None).
        self.answers = []
        # How many calls a restore takes. More than one stands for a map too large for one batch.
        self.parts = parts
        self.restoring = None
        self.refuse_undo = False
        self.writes = []
        self.states = {}
        self.changes = []
        self._add([], {"action": "create_map", "actor": ANALYST, "note": MAP_TITLE, "undoable": False})
        self._add(["F-0001", "F-0002"], {"added": ["F-0001", "F-0002"], "labels": ["Pier", "Lighthouse"], "actor": ANALYST})
        self._add(["F-0001", "F-0002", "F-0003"], {
            "added": ["F-0003"], "labels": ["Depot"], "actor": AVERY, "origin": "ask_ai", "note": "Add the depot by the pier",
        })
        self._add(["F-0002", "F-0003"], {
            "action": "retract_feature", "retracted": ["F-0001"], "labels": ["Pier"], "actor": ANALYST, "note": "Removed by mistake",
        })

    @property
    def version(self):
        return len(self.changes)

    def _add(self, places, change):
        version = self.version + 1
        self.states[version] = list(places)
        self.changes.append({
            "id": f"C-{version:06d}", "version": version, "action": "add_features", "phase_id": "P1", "added": [], "updated": [],
            "retracted": [], "reactivated": [], "layers_added": [], "layers_updated": [], "layers_removed": [],
            "layers_reactivated": [], "labels": [], "note": "", "origin": "", "undoable": True,
            "at": f"2026-12-20T10:{version:02d}:00Z", **change,
        })
        return version

    def snapshot(self, version=None):
        shown = version or self.version
        return {
            "map_id": MAP_ID, "title": MAP_TITLE, "summary": f"{len(self.states[shown])} places in 1 phase.",
            "tileset_id": "microsoft.base.road", "tile_attribution": "Synthetic tiles", "background_color": "#000000",
            "view": {"center": [-122.345, 47.61], "zoom": 13, "max_zoom": 15, "fit_to_features": True},
            "markers": [
                {
                    "id": place, "feature_id": place, "label": PLACES[place][0], "longitude": PLACES[place][1],
                    "latitude": PLACES[place][2], "color": "#0d6efd", "category": "location", "phase_id": "P1",
                    "phase_name": "Survey", "created_version": 2, "updated_version": 2,
                }
                for place in self.states[shown]
            ],
            "paths": [], "areas": [], "layers": [],
            "phases": [{"id": "P1", "name": "Survey", "color": "#0d6efd", "status": "open", "feature_count": len(self.states[shown])}],
            "archived": False, "restoring": copy.deepcopy(self.restoring), "version": self.version, "as_of_version": shown,
            "access": {"via": "document", "live": True, "can_write": self.can_write, "can_restore": self.can_restore, "can_ask": self.can_ask, "frozen_reason": ""},
        }

    def _rewind(self, action, to_version, undoes=None):
        target = {"action": action, "to_version": to_version, "undoes": undoes}
        first = self.restoring is None
        done = self.parts if first else self.restoring["left"]
        wanted = self.states[to_version]
        change = {**target, "operation_id": "R-1", "note": "", "actor": AVERY, "reactivated": ["F-0001"], "labels": ["Pier"]}
        if done > 1:
            self._add(self.states[self.version], change)
            self.restoring = {**target, "left": done - 1, "part": 1, "at": ""}
            return {"status": "in_progress", "version": self.version, "unchanged": False, "refused": []}
        self._add(wanted, change)
        self.restoring = None
        return {"status": "complete", "version": self.version, "unchanged": False, "refused": []}

    def answer(self, method, url, body=None):
        """The answer to one request as (status, JSON body), (200, bytes) for a tile, or None when it isn't this map's."""
        parts = urlsplit(url)
        path, query = parts.path, {name: values[0] for name, values in parse_qs(parts.query).items()}
        base = f"/api/shared-maps/{MAP_ID}/"
        if method == "GET" and path.startswith("/api/shared-maps/tiles/"):
            return 200, TILE
        if not path.startswith(base):
            return None
        rest = path[len(base):]
        if method == "GET" and rest == "snapshot":
            version = query.get("as_of_version")
            return 200, self.snapshot(int(version) if version else None)
        if method == "GET" and rest == "changes":
            since, limit = int(query["since_version"]), int(query["limit"])
            return 200, {"items": copy.deepcopy(self.changes[since:since + limit]), "version": self.version}
        if method != "POST":
            return None
        self.writes.append({"path": rest, "query": query, "body": body})
        if rest == "assist":
            status, answer, places = self.answers.pop(0)
            if places is not None:
                version = self._add(places, {
                    "action": "apply_operations", "origin": "ask_ai", "note": body["instruction"], "actor": AVERY,
                    "added": [place for place in places if place not in self.states[self.version]],
                    "labels": [PLACES[place][0] for place in places if place not in self.states[self.version]],
                })
                answer = {**answer, "version": version, "change_id": f"C-{version:06d}"}
            return status, answer
        if not self.can_restore:
            return 403, {"error": "Only the map's owner can do that.", "error_code": "restore_not_allowed"}
        if rest == "restore":
            if self.restoring is None and body["seen_version"] != self.version:
                return 409, {"error": "The map changed since you opened it.", "error_code": "map_changed"}
            return 200, self._rewind("restore", body["to_version"])
        change_id = rest.split("/")[1]
        if self.refuse_undo:
            return 200, {
                "status": "complete", "version": self.version, "unchanged": True,
                "refused": [{"id": "F-0003", "label": "Depot", "message": "A later change touched this, so it was left as it is."}],
            }
        return 200, self._rewind("undo", int(change_id[2:]) - 1, change_id)
