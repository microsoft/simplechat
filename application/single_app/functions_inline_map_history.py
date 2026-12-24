# functions_inline_map_history.py
"""The versions of a map inside an answer: reading them, adding one, and going back to one.

The records live in the conversation's own partition, beside the answer's stored tool result, wherever that is: the
person's messages or a shared conversation's. ``InlineMapClient`` gives Ask AI the same calls the shared map server's
client has, so one loop serves both kinds of map.
"""

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from azure.core import MatchConditions
from azure.cosmos.exceptions import CosmosAccessConditionFailedError, CosmosResourceExistsError

from functions_message_artifacts import build_artifact_documents, read_artifact_payloads
from functions_shared_maps import SharedMapError
from inline_map_payload import (
    INLINE_BASEMAPS,
    KIND_HISTORY,
    KIND_VERSION,
    SHAPES,
    apply_operations,
    editable_payload,
    map_result,
    read_features,
)
from map_operations import normalize_operations

ARTIFACT_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")
MAX_VERSIONS = 20
MAX_NOTE_LENGTH = 500
WRITE_ATTEMPTS = 4
ORIGIN_ORIGINAL = "original"
ORIGIN_AI = "ai"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _not_found() -> SharedMapError:
    return SharedMapError(404, "not_found", "Map not found.")


class InlineMapHistory:
    """One map's records in one conversation partition. ``load`` reads them again."""

    def __init__(self, container: Any, conversation_id: str, artifact_id: str):
        if not ARTIFACT_ID_PATTERN.fullmatch(artifact_id or ""):
            raise _not_found()
        self._container, self._conversation_id, self.artifact_id = container, conversation_id, artifact_id
        self._history_id = f"{artifact_id}_{KIND_HISTORY}"
        self._etag = ""
        self._message_id = ""
        self._original: Optional[Dict[str, Any]] = None
        self._payloads: Dict[str, Dict[str, Any]] = {}
        self.current = ""
        self.revisions: List[Dict[str, Any]] = []

    def load(self) -> bool:
        """Read the map and its versions. False when this partition doesn't hold the map."""
        rows = [dict(row) for row in self._container.query_items(
            query="SELECT * FROM c WHERE c.conversation_id = @conversation_id AND STARTSWITH(c.id, @artifact_id)",
            parameters=[{"name": "@conversation_id", "value": self._conversation_id}, {"name": "@artifact_id", "value": self.artifact_id}],
            partition_key=self._conversation_id,
        )]
        # The prefix also finds the tenth artifact when asked for the first.
        own = [
            row for row in rows
            if row["id"] == self.artifact_id or row["id"].startswith((f"{self.artifact_id}_map_", f"{self.artifact_id}_chunk_"))
        ]
        self._payloads = read_artifact_payloads(own)
        original = self._payloads.get(self.artifact_id)
        result = map_result((original or {}).get("citation"))
        if result is None:
            return False
        first = next(row for row in own if row["id"] == self.artifact_id)
        self._message_id = str(first.get("parent_message_id") or "")
        self._original = editable_payload(result["map_payload"])
        history = self._payloads.get(self._history_id) or {}
        self._etag = next((str(row.get("_etag") or "") for row in own if row["id"] == self._history_id), "")
        self.current = str(history.get("current") or "")
        self.revisions = history.get("revisions") or [{
            "id": "", "origin": ORIGIN_ORIGINAL, "author_id": "", "author_name": "", "note": "",
            "timestamp": str(first.get("timestamp") or ""),
        }]
        return True

    @property
    def message_id(self) -> str:
        return self._message_id

    def payload(self) -> Dict[str, Any]:
        """The kept version, ready to change."""
        version = self._payloads.get(self.current) if self.current else None
        return editable_payload(version["map_payload"]) if version else editable_payload(self._original)

    def public(self) -> Dict[str, Any]:
        """The versions as the browser may see them, oldest first."""
        return {
            "current": self.current,
            "revisions": [
                {name: revision.get(name, "") for name in ("id", "origin", "author_name", "note", "timestamp", "summary")}
                for revision in self.revisions
            ],
        }

    def _save_history(self) -> bool:
        """Write the list of versions. False when somebody else wrote it first."""
        [document] = build_artifact_documents(
            self._conversation_id, self._message_id, self._history_id, KIND_HISTORY,
            {"artifact_kind": KIND_HISTORY, "map_artifact_id": self.artifact_id, "current": self.current, "revisions": self.revisions},
            _now(),
        )
        try:
            if self._etag:
                self._container.replace_item(
                    item=self._history_id, body=document, etag=self._etag, match_condition=MatchConditions.IfNotModified,
                )
            else:
                self._container.create_item(body=document)
        except (CosmosAccessConditionFailedError, CosmosResourceExistsError):
            return False
        return True

    def _delete(self, version_id: str) -> None:
        for row_id in [version_id, *(f"{version_id}_chunk_{index}" for index in range(1, 10))]:
            try:
                self._container.delete_item(item=row_id, partition_key=self._conversation_id)
            except Exception:
                # A record nothing points at is harmless, and most versions have no further chunks.
                return

    def add(self, payload: Dict[str, Any], revision: Dict[str, Any]) -> bool:
        """Keep a new version. False when the list changed since it was read, and then nothing is kept."""
        version_id = f"{self.artifact_id}_map_{uuid.uuid4().hex}"
        for document in build_artifact_documents(
            self._conversation_id, self._message_id, version_id, KIND_VERSION,
            {"artifact_kind": KIND_VERSION, "map_artifact_id": self.artifact_id, "map_payload": payload}, _now(),
        ):
            self._container.create_item(body=document)
        revisions = [*self.revisions, {**revision, "id": version_id, "timestamp": _now()}]
        dropped = []
        while len(revisions) > MAX_VERSIONS:
            # The first entry is the map the answer was made with, and it always stays.
            dropped.append(revisions.pop(1)["id"])
        self.revisions, self.current = revisions, version_id
        if not self._save_history():
            self._delete(version_id)
            return False
        for old in dropped:
            self._delete(old)
        return True

    def restore(self, version_id: str) -> None:
        """Keep one of the stored versions. Nothing is removed, so going back can itself be gone back on."""
        for _attempt in range(WRITE_ATTEMPTS):
            if all(revision["id"] != version_id for revision in self.revisions):
                raise SharedMapError(404, "version_not_found", "That version no longer exists.")
            if self.current == version_id:
                return
            self.current = version_id
            if self._save_history():
                return
            self.load()
        raise SharedMapError(409, "map_busy", "The map kept changing while saving. Try again.")


class InlineMapClient:
    """A map in an answer, with the calls Ask AI makes to the shared map server."""

    def __init__(self, history: InlineMapHistory, author_name: str = ""):
        self._history = history
        self._author_name = author_name

    @property
    def _version(self) -> int:
        return len(self._history.revisions)

    def get_map(self, _actor: Any, _map_id: str) -> Dict[str, Any]:
        payload = self._history.payload()
        return {
            "title": payload.get("title", ""), "description": payload.get("summary", ""), "version": self._version,
            "basemap": payload.get("tileset_id", ""), "basemaps": list(INLINE_BASEMAPS), "current_phase_id": "", "phases": [],
            "counts": {kind: len(payload[name]) for name, kind in SHAPES},
        }

    def list_features(
        self, _actor: Any, _map_id: str, *, ids: Iterable[str] = (), limit: int = 200, cursor: str = "",
        phase_id: str = "", category: str = "", kind: str = "",
    ) -> Dict[str, Any]:
        wanted = set(ids)
        found = [
            feature for feature in read_features(self._history.payload())
            if (not wanted or feature["id"] in wanted) and (not category or feature["category"] == category)
            and (not kind or feature["kind"] == kind)
        ]
        start = int(cursor) if str(cursor).isdigit() else 0
        more = start + limit < len(found)
        return {"items": found[start:start + limit], "total": len(found), "next_cursor": str(start + limit) if more else None}

    def list_layers(self, _actor: Any, _map_id: str) -> Dict[str, Any]:
        return {"items": []}

    def list_changes(self, _actor: Any, _map_id: str, *, since_version: int = 0, limit: int = 100) -> Dict[str, Any]:
        return {"items": [
            {
                "id": revision["id"], "version": number, "action": revision["origin"], "at": revision["timestamp"],
                "note": revision["note"], "actor": {"display_name": revision["author_name"]},
                "request_id": revision.get("request_id", ""), **(revision.get("changes") or {}),
            }
            for number, revision in enumerate(self._history.revisions, start=1) if number > since_version
        ][:limit]}

    def apply_operations(
        self, actor: Any, _map_id: str, operations: List[Dict[str, Any]], *, note: str = "", origin: str = "", request_id: str = "",
    ) -> Dict[str, Any]:
        checked, findings = normalize_operations(operations)
        for _attempt in range(WRITE_ATTEMPTS):
            before = self._history.payload()
            payload, done, refused = apply_operations(before, checked) if not findings else ({}, {}, findings)
            if refused:
                raise SharedMapError(422, "operations_refused", "Nothing was changed, because some of it can't be done.", refused)
            if payload == before:
                return {"version": self._version, "change_id": None, "unchanged": True}
            revision = {
                "origin": ORIGIN_AI, "author_id": actor.user_id, "author_name": self._author_name, "note": note[:MAX_NOTE_LENGTH],
                "request_id": request_id, "changes": done, "summary": _describe(done),
            }
            if self._history.add(payload, revision):
                return {"version": self._version, "change_id": self._history.current, **done}
            self._history.load()
            made = next((item for item in self.list_changes(actor, "")["items"] if request_id and item["request_id"] == request_id), None)
            if made:
                return {**made, "change_id": made["id"], "replayed": True}
        raise SharedMapError(409, "map_busy", "The map kept changing while saving. Try again.")


def _describe(done: Dict[str, List[Dict[str, str]]]) -> str:
    parts = [
        f"{verb} {len(done[name])} feature{'' if len(done[name]) == 1 else 's'}"
        for name, verb in (("added", "added"), ("updated", "changed"), ("retracted", "removed")) if done[name]
    ]
    text = ", ".join(parts) or "changed the basemap"
    return f"{text[0].upper()}{text[1:]}"
