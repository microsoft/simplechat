# functions_azure_maps_lookup_limits.py
"""How many Azure Maps lookups a person and a conversation can make in a fixed window.

Each lookup is billed, and an agent can repeat one, so both counts are checked before the call. The
counters live in Cosmos, because the limit must hold across workers and instances. They use the same
store and compare-and-swap writes as the workflow assistant's limits (functions_workflow_assist_limits.py).

A counter document holds a SHA-256 of the person's or conversation's ID, a count and timestamps, and
never what was looked up. When the store can't be used the lookup is refused, so nothing is billed
without being counted.
"""

import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple

from functions_azure_maps_services import LocationLookupError
from functions_workflow_assist_limits import (
    AssistLimitConflict,
    AssistLimitStoreError,
    CosmosAssistLimitStore,
    assist_limit_document_id,
)


USER_LIMIT_DOCUMENT_TYPE = "azure_maps_lookup_user_limit"
CONVERSATION_LIMIT_DOCUMENT_TYPE = "azure_maps_lookup_conversation_limit"
LIMIT_WRITE_ATTEMPTS = 6

LOOKUP_LIMIT_DEFAULTS = {
    "azure_maps_lookup_limit_per_user": 60,
    "azure_maps_lookup_limit_per_conversation": 30,
    "azure_maps_lookup_limit_window_seconds": 600,
}
LOOKUP_LIMIT_RANGES = {
    "azure_maps_lookup_limit_per_user": (1, 10000),
    "azure_maps_lookup_limit_per_conversation": (1, 10000),
    "azure_maps_lookup_limit_window_seconds": (60, 86400),
}


def normalize_lookup_limit(key: str, value: Any) -> int:
    """A saved limit as a whole number in its range, or its default when it isn't a number."""
    minimum, maximum = LOOKUP_LIMIT_RANGES[key]
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return LOOKUP_LIMIT_DEFAULTS[key]
    return max(minimum, min(maximum, number))


def _unavailable() -> LocationLookupError:
    return LocationLookupError(
        "lookup_limit_unavailable", "Location lookups are paused because their usage limit couldn't be checked. Try again shortly.",
    )


class LookupLimiter:
    """Counts lookups in a store with ``read``, ``create`` and ``replace`` (see ``CosmosAssistLimitStore``)."""

    def __init__(self, store: Any, settings: Optional[Dict[str, Any]], *, clock: Callable[[], float] = time.time):
        settings = settings or {}
        self._store = store
        self._clock = clock
        limits = {key: normalize_lookup_limit(key, settings.get(key)) for key in LOOKUP_LIMIT_DEFAULTS}
        self._per_user = limits["azure_maps_lookup_limit_per_user"]
        self._per_conversation = limits["azure_maps_lookup_limit_per_conversation"]
        self._window_seconds = limits["azure_maps_lookup_limit_window_seconds"]

    def _state(self, document_id: str, now: int) -> Tuple[Optional[Dict[str, Any]], int, int]:
        """The counter's document, and its current window's start and count."""
        current = self._store.read(document_id)
        start, count = (current or {}).get("window_start_epoch"), (current or {}).get("count")
        if not isinstance(start, int) or not isinstance(count, int) or not 0 <= now - start < self._window_seconds:
            return current, now, 0
        return current, start, count

    def _refuse_when_full(self, count: int, maximum: int, start: int, now: int, whose: str) -> None:
        if count >= maximum:
            retry_after = max(1, start + self._window_seconds - now)
            raise LocationLookupError(
                "lookup_rate_limited",
                f"{whose} has used its location lookups for now. Try again in {retry_after} seconds.",
                retry_after_seconds=retry_after,
            )

    def _count(self, document_type: str, document_id: str, maximum: int, whose: str) -> None:
        for _attempt in range(LIMIT_WRITE_ATTEMPTS):
            now = int(self._clock())
            current, start, count = self._state(document_id, now)
            self._refuse_when_full(count, maximum, start, now, whose)
            document = {
                "id": document_id,
                "type": document_type,
                "window_start_epoch": start,
                "window_seconds": self._window_seconds,
                "count": count + 1,
                "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            }
            try:
                if current is None:
                    self._store.create(document)
                else:
                    self._store.replace(document, current.get("_etag"))
                return
            except AssistLimitConflict:
                continue
        raise _unavailable()

    def count_lookup(self, user_id: str, conversation_id: str) -> None:
        """Count one lookup for the person and the conversation, or raise ``LocationLookupError``."""
        if not user_id:
            raise LocationLookupError("not_signed_in", "Sign in to look places up.")
        counters = [(USER_LIMIT_DOCUMENT_TYPE, user_id, self._per_user, "This person")]
        if conversation_id:
            counters.append((CONVERSATION_LIMIT_DOCUMENT_TYPE, conversation_id, self._per_conversation, "This conversation"))
        counters = [
            (document_type, assist_limit_document_id(key, document_type), maximum, whose)
            for document_type, key, maximum, whose in counters
        ]
        try:
            # Both are read first, so a lookup one of them refuses isn't counted against the other.
            for _type, document_id, maximum, whose in counters:
                now = int(self._clock())
                _current, start, count = self._state(document_id, now)
                self._refuse_when_full(count, maximum, start, now, whose)
            for document_type, document_id, maximum, whose in counters:
                self._count(document_type, document_id, maximum, whose)
        except AssistLimitStoreError as exc:
            raise _unavailable() from exc


def build_lookup_limiter(settings: Optional[Dict[str, Any]]) -> LookupLimiter:
    # Imported here so the limiter can be tested without a Cosmos connection.
    from config import cosmos_settings_container

    return LookupLimiter(CosmosAssistLimitStore(cosmos_settings_container), settings)
