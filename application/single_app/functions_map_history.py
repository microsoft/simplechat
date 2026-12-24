# functions_map_history.py
"""Restoring an earlier version of a shared map, and undoing one change to it.

Both are new changes on the map server, made as the person who asked. A group's Owner and Admins can do it on the
group's map, and a person on their own. SimpleChat checks that here and the map server checks it again. Agents have
no function for either, so nobody can go back further through an agent than they could themselves.
"""

import logging
import time
from typing import Any, Callable, Dict, Optional

from functions_appinsights import log_event
from functions_map_artifacts import MapAccess, note_map_changed
from functions_shared_maps import MapServerClient, SharedMapError


def restore_enabled(settings: Optional[Dict[str, Any]]) -> bool:
    return (settings or {}).get("enable_map_restore", True) is not False


def may_restore(access: MapAccess, client: MapServerClient, settings: Optional[Dict[str, Any]]) -> bool:
    """Whether to offer restore and undo. A map server that can't answer just doesn't get them offered."""
    if not (access.can_restore and restore_enabled(settings)):
        return False
    try:
        return client.supports_restore()
    except SharedMapError:
        return False


def _go_back(access: MapAccess, map_id: str, settings: Dict[str, Any], action: str, call: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    if not restore_enabled(settings):
        raise SharedMapError(404, "restore_turned_off", "Restoring maps is turned off.")
    if not access.can_restore:
        raise SharedMapError(
            403, "restore_not_allowed",
            "Only the map's owner, or an Owner or Admin of its group, can restore a version or undo a change.",
        )
    started = time.monotonic()
    result = call()
    if not result.get("unchanged"):
        note_map_changed(access.actor, map_id, int(result["version"]))
    log_event(
        "[SHARED_MAPS] A map was put back.",
        extra={
            "map_id": map_id, "action": action, "status": result.get("status"), "unchanged": bool(result.get("unchanged")),
            "items": sum((result.get("counts") or {}).values()), "refused": len(result.get("refused") or []),
            "duration_ms": int((time.monotonic() - started) * 1000),
        },
        level=logging.INFO,
    )
    return result


def restore_map_version(
    client: MapServerClient, access: MapAccess, map_id: str, to_version: int, seen_version: int, settings: Dict[str, Any],
) -> Dict[str, Any]:
    """Restore a version, unless the map moved on after ``seen_version``, the newest one the person was shown.

    Without that check, a change somebody else just made would be taken back unseen.
    """

    def call() -> Dict[str, Any]:
        current = client.get_map(access.actor, map_id)
        if not current.get("restoring") and int(current["version"]) != seen_version:
            raise SharedMapError(409, "map_changed", "The map changed since you opened it. Look at the change, then try again.")
        return client.restore_map(access.actor, map_id, to_version, if_match=str(current.get("etag") or ""))

    return _go_back(access, map_id, settings, "restore", call)


def undo_map_change(
    client: MapServerClient, access: MapAccess, map_id: str, change_id: str, settings: Dict[str, Any],
) -> Dict[str, Any]:
    return _go_back(access, map_id, settings, "undo", lambda: client.undo_change(access.actor, map_id, change_id))
