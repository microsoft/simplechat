# functions_document_usage_backfill.py
"""Fill "Used in" for conversations that are older than the usage index.

The index in ``functions_document_usage`` starts with the release that added it. An older conversation still
lists the documents its answers cited (``used_documents``), so an administrator can add those once. Documents
that were only selected or attached back then were never listed, and can't be recovered.

Nothing runs by itself. The administrator first measures: that counts the conversations and uses, and reports
what the count cost and what the run should cost. Starting only sets a state item; a background loop does the
work in short passes, one conversation at a time, and saves its place after every page. A pass that is
interrupted repeats one page, which changes nothing because writing the same use twice is one use.
"""

import logging
import time
from collections.abc import Mapping
from datetime import datetime, timezone

import config
from functions_appinsights import log_event
from functions_document_usage import record_past_citations


STATE_ID = "document_usage_backfill"
STATE_TYPE = "document_usage_backfill"
STATUS_NOT_STARTED = "not_started"
STATUS_RUNNING = "running"
STATUS_STOPPED = "stopped"
STATUS_COMPLETE = "complete"
# Shared conversations keep their own record, so both containers are read, in this order.
SOURCES = ("cosmos_conversations_container", "cosmos_collaboration_conversations_container")
PAGE_SIZE = 50
PASS_SECONDS = 20
# One read and one small write. Only used for the estimate; the run reports its real charge.
ESTIMATED_UNITS_PER_USE = 10
_HAS_USES = "IS_ARRAY(c.used_documents) AND ARRAY_LENGTH(c.used_documents) > 0"
_RETRY_STATUS_CODES = frozenset({408, 410, 429, 449, 500, 502, 503, 504})
_PUBLIC_FIELDS = (
    "status", "measured_at", "conversations", "uses", "measure_request_units", "estimated_request_units",
    "started_at", "finished_at", "conversations_done", "uses_done", "uses_failed", "request_units",
)


class BackfillError(ValueError):
    """The requested step doesn't apply now. The message is safe to show."""

    def __init__(self, public_message):
        super().__init__(public_message)
        self.public_message = public_message


class _Charge:
    """Adds up the request units Cosmos reports."""

    def __init__(self):
        self.units = 0.0

    def __call__(self, headers, response):
        # A query also reports once before its first page, with the headers of an earlier request.
        if hasattr(response, "by_page"):
            return
        try:
            self.units += float((headers or {}).get("x-ms-request-charge") or 0)
        except (TypeError, ValueError):
            return


def _now():
    return datetime.now(timezone.utc).isoformat()


def _read_state():
    try:
        return dict(config.cosmos_settings_container.read_item(item=STATE_ID, partition_key=STATE_ID))
    except Exception as exc:
        if getattr(exc, "status_code", None) == 404:
            return {"id": STATE_ID, "type": STATE_TYPE, "status": STATUS_NOT_STARTED}
        raise


def _save_progress(values):
    """Save a running backfill's progress. False when an administrator stopped it meanwhile."""
    try:
        config.cosmos_settings_container.patch_item(
            item=STATE_ID, partition_key=STATE_ID,
            patch_operations=[{"op": "set", "path": f"/{name}", "value": value} for name, value in values.items()],
            filter_predicate=f"FROM c WHERE c.status = '{STATUS_RUNNING}'",
        )
        return True
    except Exception as exc:
        if getattr(exc, "status_code", None) in (404, 412):
            return False
        raise


def _public(state):
    return {name: state.get(name) for name in _PUBLIC_FIELDS}


def get_usage_backfill_status():
    """What an administrator sees: the last measurement and the run's progress."""
    return _public(_read_state())


def _total(container, value, charge):
    rows = list(container.query_items(
        query=f"SELECT VALUE {value} FROM c WHERE {_HAS_USES}",
        enable_cross_partition_query=True, response_hook=charge,
    ))
    return sum(int(row) for row in rows if isinstance(row, (int, float)))


def measure_usage_backfill():
    """Count what a run would read and write, before anything is written."""
    state = _read_state()
    if state["status"] == STATUS_RUNNING:
        raise BackfillError("Older conversations are being added now. Stop that first to measure again.")
    charge = _Charge()
    conversations = uses = 0
    for name in SOURCES:
        container = getattr(config, name)
        conversations += _total(container, "COUNT(1)", charge)
        uses += _total(container, "SUM(ARRAY_LENGTH(c.used_documents))", charge)
    state.update({
        "measured_at": _now(), "conversations": conversations, "uses": uses,
        "measure_request_units": round(charge.units, 1),
        "estimated_request_units": uses * ESTIMATED_UNITS_PER_USE,
    })
    config.cosmos_settings_container.upsert_item(state)
    return _public(state)


def start_usage_backfill():
    """Start, or carry on after a stop. The background loop does the work."""
    state = _read_state()
    if state["status"] == STATUS_RUNNING:
        return _public(state)
    if not state.get("measured_at"):
        raise BackfillError("Check the cost first.")
    if state["status"] != STATUS_STOPPED:
        state.update({
            "source_index": 0, "after_id": "", "started_at": _now(),
            "conversations_done": 0, "uses_done": 0, "uses_failed": 0, "request_units": 0,
        })
    state.update({"status": STATUS_RUNNING, "finished_at": None})
    config.cosmos_settings_container.upsert_item(state)
    return _public(state)


def stop_usage_backfill():
    """Stop after the current page. What was added stays, and starting again carries on."""
    if not _save_progress({"status": STATUS_STOPPED}):
        raise BackfillError("Older conversations are not being added now.")
    return get_usage_backfill_status()


def _page(source_index, after_id, charge):
    return list(getattr(config, SOURCES[source_index]).query_items(
        query=(
            f"SELECT TOP {PAGE_SIZE} c.id, c.conversation_kind, c.chat_type, c.collaboration_conversation_id, "
            "c.user_id, c.created_by_user_id, c.group_id, c.scope, c.used_documents, "
            "c.last_updated, c.updated_at, c.created_at "
            f"FROM c WHERE {_HAS_USES} AND c.id > @after_id ORDER BY c.id"
        ),
        parameters=[{"name": "@after_id", "value": after_id}],
        enable_cross_partition_query=True, response_hook=charge,
    ))


def _add_conversation(conversation, state, charge):
    for document in conversation.get("used_documents") or []:
        if not isinstance(document, Mapping):
            continue
        try:
            record_past_citations(conversation, [document], response_hook=charge)
            state["uses_done"] += 1
        except Exception as exc:
            if getattr(exc, "status_code", None) in _RETRY_STATUS_CODES:
                # The database is busy. The pass ends here and the page is repeated later.
                raise
            state["uses_failed"] += 1
            log_event(
                "[DocumentUsage] An older use of a document could not be added.",
                extra={"conversation_id": conversation.get("id"), "error_type": type(exc).__name__},
                level=logging.WARNING,
            )


def run_usage_backfill_pass(*, seconds=PASS_SECONDS, clock=time.monotonic):
    """Do some of a started backfill. Returns the public state, or None when none is running."""
    state = _read_state()
    if state["status"] != STATUS_RUNNING:
        return None
    ends_at = clock() + seconds
    while clock() < ends_at:
        charge = _Charge()
        rows = _page(state["source_index"], state["after_id"], charge)
        for conversation in rows:
            _add_conversation(conversation, state, charge)
        state["conversations_done"] += len(rows)
        state["request_units"] = round(state["request_units"] + charge.units, 1)
        if rows:
            state["after_id"] = rows[-1]["id"]
        elif state["source_index"] + 1 < len(SOURCES):
            state.update({"source_index": state["source_index"] + 1, "after_id": ""})
        else:
            state.update({"status": STATUS_COMPLETE, "finished_at": _now()})
        progress = {name: state[name] for name in (
            "status", "source_index", "after_id", "finished_at", "conversations_done", "uses_done",
            "uses_failed", "request_units",
        )}
        if not _save_progress(progress) or state["status"] == STATUS_COMPLETE:
            break
    return get_usage_backfill_status()
