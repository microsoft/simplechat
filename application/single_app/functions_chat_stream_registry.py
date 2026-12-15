# functions_chat_stream_registry.py
"""The streams a reply is being written to, with their status, replay and cancellation.

Chat routes start and follow the streams. The content check and the workflow delivery worker look
one up, so the registry lives below all of them.
"""

import json
import logging
import threading
import time
from datetime import datetime

from azure.core.exceptions import AzureError

import app_settings_cache
from config import cosmos_conversation_handoffs_container, cosmos_messages_container, VERSION
from functions_appinsights import log_chat_execution_outcome, log_event
from functions_chat_checked_history import retracted_stream_payload
from functions_chat_content_checks import strip_private_chat_checks
from functions_chat_retry import ChatAttemptStore
from functions_chat_values import _safe_int, _truncate_log_text
from functions_person_wait import is_waiting_frame
from functions_personal_conversation_access import _authorize_personal_conversation_access
from functions_settings import get_settings
from functions_stream_replay_writer import STREAM_REPLAY_WRITER
from model_endpoint_clients import resolve_stream_disconnect_grace_seconds


STREAM_STATUS_NOT_FOUND = 'not_found'
STREAM_STATUS_STARTED = 'started'
STREAM_STATUS_STREAMING = 'streaming'
STREAM_REPLAY_UNCONFIRMED = 'stream_replay_unconfirmed'
STREAM_STATUS_DETACHED_RUNNING = 'detached_running'
STREAM_STATUS_CANCEL_REQUESTED = 'cancel_requested'
STREAM_STATUS_COMPLETED = 'completed'
STREAM_STATUS_ERROR = 'error'
STREAM_STATUS_CANCELED = 'canceled'
# A turn that stopped for the person: its stream ended on the waiting frame (from 1.0.194).
STREAM_STATUS_WAITING_ON_PERSON = 'waiting_on_person'
TERMINAL_STREAM_STATUSES = {
    STREAM_STATUS_COMPLETED, STREAM_STATUS_ERROR, STREAM_STATUS_CANCELED, STREAM_STATUS_WAITING_ON_PERSON,
}


def _utcnow_iso():
    return datetime.utcnow().isoformat()


def _parse_iso_datetime(value):
    normalized = str(value or '').strip()
    if not normalized:
        return None

    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def _build_stream_status_payload(metadata):
    snapshot = dict(metadata or {})
    snapshot.pop('analysis_message_id', None)
    snapshot.pop('replay_progress_finalized', None)
    snapshot.pop('cosmos_replay_excluded_text', None)
    if not snapshot:
        return {
            'active': False,
            'pending': False,
            'reattachable': False,
            'status': STREAM_STATUS_NOT_FOUND,
        }

    snapshot['active'] = bool(snapshot.get('active'))
    snapshot['pending'] = snapshot['active']
    snapshot['reattachable'] = snapshot['active']
    snapshot['status'] = str(snapshot.get('status') or STREAM_STATUS_STARTED)
    snapshot['consumer_detached'] = bool(snapshot.get('consumer_detached'))
    snapshot['detach_count'] = _safe_int(snapshot.get('detach_count'))
    snapshot['reattach_count'] = _safe_int(snapshot.get('reattach_count'))
    snapshot['event_count'] = _safe_int(snapshot.get('event_count'))
    snapshot['content_event_count'] = _safe_int(snapshot.get('content_event_count'))
    snapshot['content_chars'] = _safe_int(snapshot.get('content_chars'))
    snapshot['queue_backpressure_count'] = _safe_int(snapshot.get('queue_backpressure_count'))

    started_at = _parse_iso_datetime(snapshot.get('started_at'))
    updated_at = _parse_iso_datetime(snapshot.get('updated_at'))
    completed_at = _parse_iso_datetime(snapshot.get('completed_at'))
    reference_time = completed_at if snapshot['status'] in TERMINAL_STREAM_STATUSES and completed_at else datetime.utcnow()
    if started_at:
        snapshot['elapsed_seconds'] = round(max((reference_time - started_at).total_seconds(), 0.0), 1)
    if updated_at:
        snapshot['seconds_since_update'] = round(max((datetime.utcnow() - updated_at).total_seconds(), 0.0), 1)

    return snapshot


def _extract_sse_event_payload(event_text):
    """Parse JSON data lines from a raw SSE event string."""
    if not isinstance(event_text, str):
        return None

    data_lines = [
        line[5:].lstrip()
        for line in event_text.splitlines()
        if line.startswith('data:')
    ]
    if not data_lines:
        return None

    try:
        return json.loads('\n'.join(data_lines))
    except (TypeError, ValueError):
        return None


def _merge_replay_pieces(pieces):
    """Join queued answer pieces into replay text, one frame per run of matching fields.

    Each piece is ``(payload, content_chars, required)`` where the payload holds
    ``content`` and at most the attempt's ``submission_id``. A stream's pieces share
    their fields, so a save normally writes one frame carrying all of their text.
    """
    frames = []
    fields, parts = None, []
    for payload, _content_chars, _required in pieces:
        piece_fields = {key: value for key, value in payload.items() if key != 'content'}
        if parts and piece_fields != fields:
            frames.append(f"data: {json.dumps({'content': ''.join(parts), **fields})}\n\n")
            parts = []
        fields = piece_fields
        parts.append(payload['content'])
    frames.append(f"data: {json.dumps({'content': ''.join(parts), **fields})}\n\n")
    return ''.join(frames)


class ActiveConversationStreamSession:
    """Keep an in-flight stream replayable for reconnecting consumers."""

    HEARTBEAT_EVENT = ': keep-alive\n\n'

    def __init__(
        self,
        user_id,
        conversation_id,
        heartbeat_interval_seconds=15,
        session_ttl_seconds=600,
        analysis_message_id=None,
        disconnect_grace_seconds=60,
        submission_id=None,
        attempt_store=None,
        exclude_cosmos_replay_text=False,
        replay_writer=None,
    ):
        self.user_id = user_id
        self.conversation_id = conversation_id
        self.heartbeat_interval_seconds = heartbeat_interval_seconds
        self.session_ttl_seconds = session_ttl_seconds
        self.disconnect_grace_seconds = max(0, int(disconnect_grace_seconds if disconnect_grace_seconds is not None else 60))
        self.submission_id = submission_id
        self.attempt_store = attempt_store
        self._exclude_cosmos_replay_text = exclude_cosmos_replay_text
        self._discovery_key = f'{user_id}:{conversation_id}'
        self.cache_key = f'{self._discovery_key}:{submission_id}' if submission_id else self._discovery_key
        self._discovery_renewal_seconds = min(60, self.session_ttl_seconds / 3)
        self._next_discovery_renewal = time.monotonic() + self._discovery_renewal_seconds
        self._next_metadata_renewal = self._next_discovery_renewal
        self._last_control_check = 0.0
        self._durable_cancel_reason = None
        self._cached_cancel_reason = None
        self._stream_publication_closed = False
        self._first_content_recorded = False
        self._cosmos_progress_ready = False
        self._condition = threading.Condition()
        self._accepting_events = True
        self._analysis_message_id = analysis_message_id
        self._terminal_replacement = None
        self._producer_timing = None
        # Without Redis, streamed pieces wait here for a background save instead of
        # each waiting for its own Cosmos write before the reader receives it.
        self._replay_writer = replay_writer
        self._replay_lock = threading.Lock()
        self._replay_save_lock = threading.RLock()
        self._replay_pending = []
        self._replay_scheduled = False
        self._replay_failure = None
        self._owns_local_replay = False

    def _build_metadata(self, active, existing=None):
        metadata = dict(existing or {})
        metadata.update({
            'user_id': self.user_id,
            'conversation_id': self.conversation_id,
            'active': bool(active),
            'heartbeat_interval_seconds': self.heartbeat_interval_seconds,
            'updated_at': _utcnow_iso(),
            'submission_id': self.submission_id,
        })
        metadata.setdefault('disconnect_grace_seconds', self.disconnect_grace_seconds)
        metadata.setdefault('status', STREAM_STATUS_STARTED)
        metadata.setdefault('started_at', metadata['updated_at'])
        metadata.setdefault('event_count', 0)
        metadata.setdefault('content_event_count', 0)
        metadata.setdefault('content_chars', 0)
        metadata.setdefault('consumer_detached', False)
        metadata.setdefault('detach_count', 0)
        metadata.setdefault('reattach_count', 0)
        metadata.setdefault('cancel_requested', False)
        metadata.setdefault('cancel_reason', None)
        metadata.setdefault('cancel_requested_at', None)
        metadata.setdefault('canceled_at', None)
        metadata.setdefault('queue_backpressure_count', 0)
        metadata.setdefault('last_error', None)
        return metadata

    def _get_metadata(self):
        metadata = app_settings_cache.get_stream_session_meta(self.cache_key)
        if not isinstance(metadata, dict):
            return {}
        return dict(metadata)

    def _renew_cosmos_discovery(self, *, force=False, required=False):
        if not force and time.monotonic() < self._next_discovery_renewal:
            return
        with self._condition:
            now = time.monotonic()
            if not force and now < self._next_discovery_renewal:
                return
            retry_delay = min(5, self._discovery_renewal_seconds)
            try:
                result = app_settings_cache.renew_cosmos_stream_discovery(
                    self._discovery_key, self.submission_id, self.session_ttl_seconds,
                )
            except app_settings_cache.StreamDiscoveryUnavailable:
                self._next_discovery_renewal = time.monotonic() + retry_delay
                if required:
                    raise
                return
            delay = retry_delay if result == 'missing' else self._discovery_renewal_seconds
            self._next_discovery_renewal = time.monotonic() + delay
            if required and result != 'renewed':
                raise app_settings_cache.StreamDiscoveryUnavailable("The stream discovery pointer changed.")

    def _persist_metadata(self, metadata):
        if not metadata['active']:
            self._merge_cosmos_progress(metadata, finalize=True)
        persisted = app_settings_cache.set_stream_session_meta(
            self.cache_key,
            metadata,
            ttl_seconds=self.session_ttl_seconds,
        )
        if self.submission_id and app_settings_cache.app_cache_is_using_redis:
            current = app_settings_cache.get_stream_session_meta(self._discovery_key) or {}
            if current.get('submission_id') == self.submission_id:
                # Discovery only. A stale worker never owns the next attempt's replay key.
                app_settings_cache.set_stream_session_meta(
                    self._discovery_key, metadata,
                    ttl_seconds=self.session_ttl_seconds,
                )
        elif self.submission_id:
            self._cosmos_progress_ready = bool(persisted and metadata['active'] and metadata.get('first_content_at'))
            self._renew_cosmos_discovery(force=not metadata['active'])
        return metadata

    def _uses_cosmos_progress(self):
        return bool(self.submission_id and not app_settings_cache.app_cache_is_using_redis)

    def _merge_cosmos_progress(self, metadata, *, shared=False, finalize=False):
        if (
            not self._uses_cosmos_progress() or not metadata.get('first_content_at')
            or metadata.get('replay_progress_finalized')
        ):
            return
        progress = app_settings_cache.get_cosmos_stream_progress(self.cache_key, shared=shared)
        if progress is None:
            if finalize or shared:
                log_event('[STREAMING] Cosmos stream progress could not be confirmed.', level=logging.WARNING)
            if shared:
                raise AzureError("Stream progress could not be confirmed.")
            return
        if progress.event_count:
            # Attempt metadata counts only events published on the legacy/control path.
            metadata['event_count'] = _safe_int(metadata.get('event_count')) + progress.event_count
            metadata['content_event_count'] = _safe_int(metadata.get('content_event_count')) + progress.event_count
            metadata['content_chars'] = _safe_int(metadata.get('content_chars')) + progress.content_chars
            if progress.updated_at:
                for field in ('updated_at', 'last_event_at'):
                    metadata[field] = max(metadata.get(field) or '', progress.updated_at)
        if finalize:
            metadata['replay_progress_finalized'] = True

    def get_status_snapshot(self, *, shared_progress=False):
        metadata = self._get_metadata()
        self._merge_cosmos_progress(metadata, shared=shared_progress)
        return _build_stream_status_payload(metadata)

    def get_analysis_message_id(self):
        return self._get_metadata().get('analysis_message_id')

    def initialize(self):
        """Initialize the stream session cache state for a new live response."""
        initial_metadata = self._build_metadata(active=True)
        if self._exclude_cosmos_replay_text and self._uses_cosmos_progress():
            initial_metadata[app_settings_cache.COSMOS_REPLAY_PREFERENCE] = True
        if self._analysis_message_id:
            initial_metadata['analysis_message_id'] = self._analysis_message_id
        app_settings_cache.initialize_stream_session_cache(
            self.cache_key,
            initial_metadata,
            ttl_seconds=self.session_ttl_seconds,
        )
        if self.submission_id and app_settings_cache.app_cache_is_using_redis:
            app_settings_cache.set_stream_session_meta(
                self._discovery_key, initial_metadata,
                ttl_seconds=self.session_ttl_seconds,
            )
        elif self.submission_id:
            try:
                app_settings_cache.initialize_cosmos_stream_discovery(
                    self._discovery_key, self.submission_id, self.session_ttl_seconds,
                )
            except app_settings_cache.StreamDiscoveryUnavailable:
                initial_metadata.update(active=False, status=STREAM_STATUS_ERROR)
                app_settings_cache.set_stream_session_meta(
                    self.cache_key, initial_metadata, ttl_seconds=self.session_ttl_seconds,
                )
                raise
            self._next_discovery_renewal = time.monotonic() + self._discovery_renewal_seconds
            self._next_metadata_renewal = self._next_discovery_renewal
            # This worker writes the attempt's replay and keeps a copy of every save,
            # so its own reconnecting readers never read the document back.
            self._owns_local_replay = True
        log_event(
            '[STREAMING] Stream session started',
            extra={
                'conversation_id': self.conversation_id,
                'user_id': self.user_id,
                'status': initial_metadata.get('status'),
                'started_at': initial_metadata.get('started_at'),
                'heartbeat_interval_seconds': self.heartbeat_interval_seconds,
                'session_ttl_seconds': self.session_ttl_seconds,
            },
            level=logging.INFO,
        )

    def note_keepalive(self, source='unknown'):
        metadata = self._build_metadata(active=self.is_active(), existing=self._get_metadata())
        metadata['last_keepalive_at'] = _utcnow_iso()
        metadata['last_keepalive_source'] = str(source or 'unknown')
        self._persist_metadata(metadata)
        return self.get_status_snapshot()

    def note_queue_backpressure(self, queue_depth=0):
        metadata = self._build_metadata(active=self.is_active(), existing=self._get_metadata())
        metadata['queue_backpressure_count'] = _safe_int(metadata.get('queue_backpressure_count')) + 1
        metadata['last_queue_backpressure_at'] = _utcnow_iso()
        metadata['last_queue_depth'] = max(_safe_int(queue_depth), 0)
        self._persist_metadata(metadata)
        return self.get_status_snapshot()

    def _get_disconnect_grace_seconds(self, metadata=None):
        raw_grace = (metadata or {}).get('disconnect_grace_seconds')
        if raw_grace is None:
            return self.disconnect_grace_seconds
        return max(0, _safe_int(raw_grace))

    def _has_disconnect_grace_expired(self, metadata):
        if not isinstance(metadata, dict):
            return False
        if not metadata.get('consumer_detached') or not metadata.get('active'):
            return False
        if metadata.get('status') in TERMINAL_STREAM_STATUSES:
            return False
        grace_seconds = self._get_disconnect_grace_seconds(metadata)
        if grace_seconds <= 0:
            return True
        detached_at = _parse_iso_datetime(metadata.get('last_detached_at'))
        if detached_at is None:
            return False
        now_dt = _parse_iso_datetime(_utcnow_iso()) or datetime.utcnow()
        return (now_dt - detached_at).total_seconds() >= float(grace_seconds)

    def mark_consumer_detached(self, reason='client_disconnect'):
        metadata = self._build_metadata(active=self.is_active(), existing=self._get_metadata())
        if metadata.get('consumer_detached'):
            return self.get_status_snapshot()

        metadata['consumer_detached'] = True
        metadata['detach_count'] = _safe_int(metadata.get('detach_count')) + 1
        metadata['last_detached_at'] = _utcnow_iso()
        metadata['detach_reason'] = str(reason or 'client_disconnect')
        if metadata.get('active'):
            metadata['status'] = STREAM_STATUS_DETACHED_RUNNING
        self._persist_metadata(metadata)
        if metadata.get('active') and self._get_disconnect_grace_seconds(metadata) <= 0:
            return self.request_cancel(reason='client_disconnect')
        return self.get_status_snapshot()

    def mark_reattached(self, *, require_discovery=False):
        if require_discovery and self.submission_id and not app_settings_cache.app_cache_is_using_redis:
            self._renew_cosmos_discovery(force=True, required=True)
        metadata = self._build_metadata(active=self.is_active(), existing=self._get_metadata())
        metadata['consumer_detached'] = False
        metadata['reattach_count'] = _safe_int(metadata.get('reattach_count')) + 1
        metadata['last_reattach_at'] = _utcnow_iso()
        metadata['detach_reason'] = None
        if metadata.get('active'):
            metadata['status'] = STREAM_STATUS_STREAMING if metadata.get('first_content_at') else STREAM_STATUS_STARTED
        self._persist_metadata(metadata)
        return self.get_status_snapshot()

    def request_cancel(self, reason='user_requested'):
        if self.attempt_store:
            decision = self.attempt_store.cancel(reason)
            if decision['outcome'] != 'accepted':
                return {**self.get_status_snapshot(), **decision}
            self._durable_cancel_reason = reason
        metadata = self._build_metadata(active=self.is_active(), existing=self._get_metadata())
        if metadata.get('status') in TERMINAL_STREAM_STATUSES:
            return self.get_status_snapshot()

        normalized_reason = _truncate_log_text(reason, max_length=120) or 'user_requested'
        metadata['cancel_requested'] = True
        metadata['cancel_reason'] = normalized_reason
        metadata['cancel_requested_at'] = metadata.get('cancel_requested_at') or _utcnow_iso()
        metadata['status'] = STREAM_STATUS_CANCEL_REQUESTED
        self._persist_metadata(metadata)
        # Text the reader already has is saved now, so the stop's status counts it.
        self._flush_pending_replay()

        with self._condition:
            self._condition.notify_all()

        snapshot = self.get_status_snapshot()
        log_event(
            '[STREAMING] Stream cancellation requested',
            extra={
                'conversation_id': self.conversation_id,
                'user_id': self.user_id,
                'status': metadata.get('status'),
                'cancel_reason': normalized_reason,
                'event_count': snapshot.get('event_count'),
                'content_event_count': snapshot.get('content_event_count'),
            },
            level=logging.INFO,
        )
        return snapshot

    def is_cancel_requested(self, *, check_cache=True):
        if self._cached_cancel_reason:
            return True
        timing = self._producer_timing
        if self.attempt_store and time.monotonic() - self._last_control_check >= 1.0:
            record = (
                timing.call("cancel_attempt_read", self.attempt_store.read)
                if timing else self.attempt_store.read()
            )
            self._last_control_check = time.monotonic()
            self._durable_cancel_reason = (record or {}).get('cancel_reason')
            if (record or {}).get('state') == 'completed':
                return False
        if self._durable_cancel_reason:
            return True
        if not check_cache:
            return False
        metadata = timing.call("cancel_read", self._get_metadata) if timing else self._get_metadata()
        if not metadata or metadata.get('status') in TERMINAL_STREAM_STATUSES:
            return False
        if metadata.get('cancel_requested'):
            return True
        if self._has_disconnect_grace_expired(metadata):
            self.request_cancel(reason='client_disconnect_timeout')
            return True
        return False

    def get_cancel_reason(self):
        if self.attempt_store:
            record = self.attempt_store.read()
            return (record or {}).get('cancel_reason') or self._cached_cancel_reason or 'provider_interrupted'
        metadata = self._get_metadata()
        return str(metadata.get('cancel_reason') or 'user_requested')

    def get_terminal_replacement(self):
        return self._terminal_replacement or self._get_metadata().get("terminal_replacement")

    def _log_outcome(self, metadata):
        status = metadata.get("status")
        outcome = (
            "cancelled" if status == STREAM_STATUS_CANCELED
            else "failed" if status == STREAM_STATUS_ERROR
            else "waiting" if status == STREAM_STATUS_WAITING_ON_PERSON else "completed"
        )
        code = "user_cancelled" if outcome == "cancelled" else "stream_failed" if outcome == "failed" else None
        log_chat_execution_outcome(
            execution_path="direct", status=outcome, outcome=outcome,
            conversation_id=self.conversation_id,
            turn_id=metadata.get("user_message_id") or self._analysis_message_id,
            failure={"code": code}, application_version=VERSION,
        )

    def retract(self, payload):
        if not isinstance(payload, dict) or not payload.get("blocked"):
            raise ValueError("A terminal content replacement is required.")
        # Waits for a save already under way; text still waiting is removed, never saved.
        with self._replay_save_lock, self._condition:
            self._discard_pending_replay()
            was_terminal = self._get_metadata().get("status") in TERMINAL_STREAM_STATUSES
            self._terminal_replacement = strip_private_chat_checks(payload)
            self._accepting_events = False
            metadata = self._build_metadata(active=False, existing=self._get_metadata())
            metadata.update({
                "status": STREAM_STATUS_COMPLETED,
                "message_id": payload.get("message_id"), "completed_at": _utcnow_iso(),
                "terminal_replacement": self._terminal_replacement,
            })
            self._merge_cosmos_progress(metadata, finalize=True)
            app_settings_cache.initialize_stream_session_cache(
                self.cache_key, metadata, ttl_seconds=self.session_ttl_seconds,
            )
            app_settings_cache.append_stream_session_event(
                self.cache_key, f"data: {json.dumps(self._terminal_replacement)}\n\n",
                ttl_seconds=self.session_ttl_seconds,
            )
            self._condition.notify_all()
        if not was_terminal:
            self._log_outcome(metadata)
        return True

    def _finish_unconfirmed_replay(self, payload):
        with self._replay_save_lock, self._condition:
            # Text still waiting can no longer be confirmed, so it is not saved.
            self._discard_pending_replay()
            existing = self._get_metadata()
            self._terminal_replacement = existing.get("terminal_replacement")
            self._accepting_events = False
            self._stream_publication_closed = True
            if not self._terminal_replacement:
                self._terminal_replacement = strip_private_chat_checks(payload)
                metadata = self._build_metadata(active=False, existing=existing)
                metadata.update({
                    "status": STREAM_STATUS_ERROR,
                    "completed_at": _utcnow_iso(),
                    "last_error": payload["error"],
                    "terminal_replacement": self._terminal_replacement,
                })
                self._persist_metadata(metadata)
                self._log_outcome(metadata)
            self._condition.notify_all()
        return True

    def _publish_cosmos_content(self, payload, content_chars, existing, *, required):
        """Accept a piece of answer text and leave its Cosmos save to the replay writer.

        ``required`` marks pieces whose caller must know the replay can be confirmed
        (the direct model stream). A failed save of such a piece ends the stream at
        its next piece with ``StreamReplayUnconfirmed``, as an immediate save did.
        """
        timing = self._producer_timing
        with self._condition:
            if not self._accepting_events or existing.get('cancel_requested'):
                return False
            closed = existing.get('terminal_replacement') or existing.get('active') is False
            if not closed and time.monotonic() >= self._next_metadata_renewal:
                renew = app_settings_cache.renew_cosmos_stream_metadata
                args = (self.cache_key, self.submission_id, self.session_ttl_seconds)
                retry_delay = min(5, self._discovery_renewal_seconds)
                try:
                    result = timing.call("cosmos_metadata_renew", renew, *args) if timing else renew(*args)
                except app_settings_cache.StreamDiscoveryUnavailable:
                    self._next_metadata_renewal = time.monotonic() + retry_delay
                else:
                    if result == 'missing' and required:
                        raise app_settings_cache.StreamReplayUnconfirmed("Cosmos stream metadata is unavailable.")
                    # A piece the caller does not need confirmed keeps streaming; the
                    # stream's final metadata write recreates the record.
                    closed = result == 'superseded'
                    self._next_metadata_renewal = time.monotonic() + self._discovery_renewal_seconds
            if closed:
                self._stream_publication_closed = True
                self._accepting_events = False
                self._condition.notify_all()
                return False
            if required and not existing.get('active'):
                raise app_settings_cache.StreamReplayUnconfirmed("Cosmos stream metadata is unavailable.")
            if required:
                with self._replay_lock:
                    failure = self._replay_failure
                if failure is not None:
                    raise app_settings_cache.StreamReplayUnconfirmed(
                        "Cosmos stream publication could not be confirmed.",
                    ) from failure
            self._queue_replay_piece(payload, content_chars, required)
        self._renew_cosmos_discovery()
        return True

    def _replay_writer_for_session(self):
        return self._replay_writer or STREAM_REPLAY_WRITER

    def _queue_replay_piece(self, payload, content_chars, required):
        with self._replay_lock:
            self._replay_pending.append((payload, content_chars, required))
            if self._replay_scheduled:
                return
            self._replay_scheduled = True
        self._replay_writer_for_session().schedule(self)

    def write_pending_replay(self):
        """Save the pieces waiting for this stream. The replay writer calls this."""
        self._save_pending_replay()
        with self._replay_lock:
            again = bool(self._replay_pending) and self._replay_failure is None
            self._replay_scheduled = again
        if again:
            self._replay_writer_for_session().schedule(self)

    def _save_pending_replay(self):
        """Write every waiting piece as one replay element; record a failure, never raise."""
        with self._replay_save_lock:
            with self._replay_lock:
                pieces, self._replay_pending = self._replay_pending, []
            if not pieces:
                return True
            required = any(piece_required for _payload, _chars, piece_required in pieces)
            try:
                app_settings_cache.append_stream_session_event(
                    self.cache_key,
                    _merge_replay_pieces(pieces),
                    ttl_seconds=self.session_ttl_seconds,
                    require_shared=required,
                    progress_chars=sum(chars for _payload, chars, _required in pieces),
                    progress_events=len(pieces),
                )
            except Exception as error:
                log_event(
                    '[STREAMING] Stream replay save failed.',
                    extra={
                        'conversation_id': self.conversation_id,
                        'user_id': self.user_id,
                        'piece_count': len(pieces),
                        'confirmation_required': required,
                        'error_type': type(error).__name__,
                    },
                    level=logging.WARNING,
                )
                if required:
                    with self._replay_lock:
                        self._replay_failure = self._replay_failure or error
                return False
        with self._condition:
            self._condition.notify_all()
        return True

    def _flush_pending_replay(self):
        """Save waiting pieces now, after any save under way. Never raises."""
        if not self._uses_cosmos_progress():
            return
        with self._replay_save_lock:
            self._save_pending_replay()

    def _discard_pending_replay(self):
        with self._replay_lock:
            self._replay_pending = []

    def _read_replay_events(self, start_index):
        if self._owns_local_replay:
            events = app_settings_cache.get_local_stream_session_events(self.cache_key, start_index=start_index)
            if events is not None:
                return events
        return app_settings_cache.get_stream_session_events(self.cache_key, start_index=start_index) or []

    def publish(self, event_text, *, allow_redis_fast_path=False, require_shared=False):
        """Append an SSE event to the replay history and notify listeners."""
        if event_text is None:
            return False

        with self._condition:
            if not self._accepting_events:
                return False

        payload = _extract_sse_event_payload(event_text)
        if isinstance(payload, dict) and payload.get("blocked") and payload.get("role") == "safety":
            return self.retract(payload)
        if isinstance(payload, dict) and payload.get("error_code") == STREAM_REPLAY_UNCONFIRMED:
            return self._finish_unconfirmed_replay(payload)
        timing = self._producer_timing
        plain_content = (
            payload.get("content") if isinstance(payload, dict)
            and payload.keys() in ({"content"}, {"content", "submission_id"}) else None
        )
        if allow_redis_fast_path and isinstance(plain_content, str) and plain_content:
            publish_content = app_settings_cache.publish_stream_content
            if publish_content and self.can_publish_content_atomically():
                args = (
                    self.cache_key, self._discovery_key, self.submission_id,
                    event_text, _utcnow_iso(), len(plain_content), self.session_ttl_seconds,
                )
                with self._condition:
                    if not self._accepting_events:
                        return False
                    status = timing.call("redis_publish", publish_content, *args) if timing else publish_content(*args)
                    if isinstance(status, str):
                        self._cached_cancel_reason = status
                        return False
                    if status == -2:
                        self._stream_publication_closed = True
                        self._accepting_events = False
                        self._condition.notify_all()
                        return False
                    if status == 1:
                        self._condition.notify_all()
                        return True
            if self.is_cancel_requested():
                return False
        is_cancel_event = isinstance(payload, dict) and (
            payload.get('cancelled')
            or payload.get('canceled')
            or str(payload.get('type') or '').strip().lower() in {'cancelled', 'canceled'}
        )
        # A turn that stopped for the person ends on the waiting frame (from 1.0.194).
        is_waiting_event = is_waiting_frame(payload)
        is_terminal_event = isinstance(payload, dict) and (
            payload.get('done') or payload.get('error') or is_cancel_event or is_waiting_event
        )

        existing = timing.call("metadata_read", self._get_metadata) if timing else self._get_metadata()
        if (
            isinstance(plain_content, str) and plain_content
            and self._cosmos_progress_ready and self._uses_cosmos_progress()
        ):
            return self._publish_cosmos_content(
                payload, len(plain_content), existing, required=require_shared,
            )
        # Only the stream's producer queues text, so once the queue is saved this
        # event follows every piece the reader already has.
        if timing:
            timing.call("replay_flush", self._flush_pending_replay)
        else:
            self._flush_pending_replay()
        was_terminal = existing.get("status") in TERMINAL_STREAM_STATUSES
        metadata = self._build_metadata(active=not is_terminal_event, existing=existing)
        if isinstance(payload, dict) and payload.get('user_message_id'):
            metadata['user_message_id'] = payload['user_message_id']
        if isinstance(payload, dict) and payload.get("message_id") and payload.get("type") != "user_message_persisted":
            metadata["message_id"] = payload["message_id"]
        metadata['event_count'] = _safe_int(metadata.get('event_count')) + 1
        metadata['last_event_at'] = _utcnow_iso()

        content_value = payload.get('content') if isinstance(payload, dict) and payload.get('type') != 'thought' else None
        first_content_emitted = False
        if content_value:
            metadata['content_event_count'] = _safe_int(metadata.get('content_event_count')) + 1
            metadata['content_chars'] = _safe_int(metadata.get('content_chars')) + len(str(content_value))
            if not metadata.get('first_content_at'):
                metadata['first_content_at'] = metadata['last_event_at']
                first_content_emitted = True

        if is_terminal_event:
            metadata['completed_at'] = metadata['last_event_at']
            if is_cancel_event:
                metadata['status'] = STREAM_STATUS_CANCELED
                metadata['canceled_at'] = metadata['last_event_at']
                metadata['cancel_requested'] = True
            elif is_waiting_event:
                metadata['status'] = STREAM_STATUS_WAITING_ON_PERSON
                metadata['waiting'] = payload['waiting']
            else:
                metadata['status'] = STREAM_STATUS_ERROR if payload.get('error') else STREAM_STATUS_COMPLETED
            if payload.get('error'):
                metadata['last_error'] = str(payload.get('error'))
        elif metadata.get('consumer_detached'):
            metadata['status'] = STREAM_STATUS_DETACHED_RUNNING
        elif metadata.get('cancel_requested'):
            metadata['status'] = STREAM_STATUS_CANCEL_REQUESTED
        elif metadata.get('first_content_at'):
            metadata['status'] = STREAM_STATUS_STREAMING
        else:
            metadata['status'] = STREAM_STATUS_STARTED

        append_options = {"ttl_seconds": self.session_ttl_seconds}
        if require_shared:
            append_options["require_shared"] = True
        if timing is None:
            app_settings_cache.append_stream_session_event(
                self.cache_key,
                event_text,
                **append_options,
            )
            self._persist_metadata(metadata)
        else:
            timing.call(
                "replay_append",
                app_settings_cache.append_stream_session_event,
                self.cache_key,
                event_text,
                **append_options,
            )
            timing.call("metadata_write", self._persist_metadata, metadata)

        if first_content_emitted:
            log_event(
                '[STREAMING] First stream content emitted',
                extra={
                    'conversation_id': self.conversation_id,
                    'user_id': self.user_id,
                    'status': metadata.get('status'),
                    'first_content_at': metadata.get('first_content_at'),
                    'event_count': metadata.get('event_count'),
                },
                level=logging.INFO,
            )
        if content_value:
            self._first_content_recorded = True

        if is_terminal_event:
            if not was_terminal:
                self._log_outcome(metadata)
            cancelled = metadata.get('status') == STREAM_STATUS_CANCELED
            log_event(
                '[STREAMING] Stream session cancelled' if cancelled else (
                    '[STREAMING] Stream session completed' if metadata.get('status') == STREAM_STATUS_COMPLETED
                    else '[STREAMING] Stream session ended waiting on the person' if is_waiting_event
                    else '[STREAMING] Stream session failed'
                ),
                extra={
                    'conversation_id': self.conversation_id,
                    'user_id': self.user_id,
                    'status': metadata.get('status'),
                    'started_at': metadata.get('started_at'),
                    'completed_at': metadata.get('completed_at'),
                    'event_count': metadata.get('event_count'),
                    'content_event_count': metadata.get('content_event_count'),
                    'content_chars': metadata.get('content_chars'),
                    'detach_count': metadata.get('detach_count'),
                    'reattach_count': metadata.get('reattach_count'),
                    'last_error': metadata.get('last_error'),
                },
                level=(
                    logging.INFO if metadata.get('status') == STREAM_STATUS_COMPLETED or cancelled or is_waiting_event
                    else logging.ERROR
                ),
            )

        with self._condition:
            self._condition.notify_all()
            return True

    def can_publish_content_atomically(self):
        supported = app_settings_cache.can_publish_stream_content
        return bool(
            self._first_content_recorded and self.submission_id and self.session_ttl_seconds > 0
            and supported and supported()
        )

    def close(self):
        """Mark the session as closed once the worker has no more events."""
        with self._condition:
            self._accepting_events = False
            self._condition.notify_all()

        if self._stream_publication_closed:
            return
        # The final totals below count saved pieces, so text still waiting is saved first.
        self._flush_pending_replay()
        metadata = self._build_metadata(active=False, existing=self._get_metadata())
        if metadata.get('status') not in TERMINAL_STREAM_STATUSES:
            metadata['status'] = STREAM_STATUS_CANCELED if metadata.get('cancel_requested') else STREAM_STATUS_COMPLETED
            metadata['completed_at'] = metadata.get('completed_at') or _utcnow_iso()
            if metadata['status'] == STREAM_STATUS_CANCELED:
                metadata['canceled_at'] = metadata.get('canceled_at') or metadata['completed_at']
            self._persist_metadata(metadata)
            self._log_outcome(metadata)
            log_event(
                '[STREAMING] Stream session closed without explicit terminal event',
                extra={
                    'conversation_id': self.conversation_id,
                    'user_id': self.user_id,
                    'status': metadata.get('status'),
                    'started_at': metadata.get('started_at'),
                    'completed_at': metadata.get('completed_at'),
                    'event_count': metadata.get('event_count'),
                    'detach_count': metadata.get('detach_count'),
                },
                level=logging.WARNING,
            )
            return

        self._persist_metadata(metadata)

    def is_active(self):
        metadata = self._get_metadata()
        return bool(metadata.get('active'))

    def is_expired(self, ttl_seconds):
        metadata = app_settings_cache.get_stream_session_meta(self.cache_key)
        return metadata is None

    def iter_events(self, start_index=0):
        """Yield replayed and live SSE events, with heartbeat comments while idle."""
        next_index = max(int(start_index or 0), 0)
        last_heartbeat_at = time.time()

        while True:
            metadata = self._get_metadata()
            replacement = self.get_terminal_replacement()
            if replacement is None and metadata.get("message_id") and not metadata.get("active"):
                replacement = retracted_stream_payload(self.conversation_id, metadata["message_id"])
            if replacement is not None:
                yield f"data: {json.dumps(replacement)}\n\n"
                return
            pending_events = self._read_replay_events(next_index)
            if pending_events:
                for event_to_yield in pending_events:
                    next_index += 1
                    last_heartbeat_at = time.time()
                    yield event_to_yield
                continue

            metadata = app_settings_cache.get_stream_session_meta(self.cache_key)
            if not metadata:
                return

            heartbeat_interval_seconds = int(
                metadata.get('heartbeat_interval_seconds') or self.heartbeat_interval_seconds
            )
            if not metadata.get('active'):
                return

            remaining_heartbeat_seconds = max(
                heartbeat_interval_seconds - (time.time() - last_heartbeat_at),
                0.25,
            )
            with self._condition:
                self._condition.wait(timeout=min(1.0, remaining_heartbeat_seconds))

            if (time.time() - last_heartbeat_at) >= heartbeat_interval_seconds:
                last_heartbeat_at = time.time()
                self.note_keepalive(source='session')
                yield self.HEARTBEAT_EVENT


class ActiveConversationStreamRegistry:
    """Track live chat streams per user and conversation for reconnect support."""

    def __init__(self, completed_session_ttl_seconds=600, heartbeat_interval_seconds=15):
        self.completed_session_ttl_seconds = completed_session_ttl_seconds
        self.heartbeat_interval_seconds = heartbeat_interval_seconds
        self._sessions = {}
        self._lock = threading.Lock()

    def _cleanup_locked(self):
        expired_keys = [
            key for key, session in self._sessions.items()
            if session.is_expired(self.completed_session_ttl_seconds)
        ]
        for key in expired_keys:
            self._sessions.pop(key, None)

    def start_session(self, user_id, conversation_id, *, analysis_message_id=None, disconnect_grace_seconds=None,
                      submission_id=None, attempt_store=None, exclude_cosmos_replay_text=False):
        if not user_id or not conversation_id:
            return None

        if disconnect_grace_seconds is None:
            try:
                disconnect_grace_seconds = resolve_stream_disconnect_grace_seconds(get_settings())
            except Exception:
                disconnect_grace_seconds = 60

        with self._lock:
            self._cleanup_locked()
            key = (user_id, conversation_id)
            existing_session = self._sessions.get(key)
            if existing_session and existing_session.is_active():
                previous_analysis = existing_session.get_analysis_message_id()
                if previous_analysis:
                    # Stop the old real attempt before replacing its replay-cache entry.
                    from functions_workflow_result_store import cancel_chat_analysis_results

                    cancel_chat_analysis_results(user_id, conversation_id, previous_analysis)
                if existing_session.attempt_store and existing_session.submission_id != submission_id:
                    existing_session.request_cancel(reason='replaced')
                existing_session.close()

            session = ActiveConversationStreamSession(
                user_id=user_id,
                conversation_id=conversation_id,
                heartbeat_interval_seconds=self.heartbeat_interval_seconds,
                session_ttl_seconds=self.completed_session_ttl_seconds,
                analysis_message_id=analysis_message_id,
                disconnect_grace_seconds=disconnect_grace_seconds,
                submission_id=submission_id,
                attempt_store=attempt_store,
                exclude_cosmos_replay_text=exclude_cosmos_replay_text,
            )
            session.initialize()
            self._sessions[key] = session
            if submission_id:
                self._sessions[(user_id, conversation_id, submission_id)] = session
            return session

    def get_session(self, user_id, conversation_id, active_only=False, submission_id=None):
        if not user_id or not conversation_id:
            return None

        discovery = None
        if not submission_id and not app_settings_cache.app_cache_is_using_redis:
            discovery = app_settings_cache.get_cosmos_stream_discovery(f'{user_id}:{conversation_id}')
            if not discovery:
                return None
            submission_id = discovery.get('submission_id')

        with self._lock:
            self._cleanup_locked()
            key = (user_id, conversation_id, submission_id) if submission_id else (user_id, conversation_id)
            session = self._sessions.get(key)
            if discovery is not None and session and session.submission_id != submission_id:
                session = None
            if not session:
                cache_key = f'{user_id}:{conversation_id}' + (f':{submission_id}' if submission_id else '')
                metadata = discovery if discovery is not None and not submission_id else (
                    app_settings_cache.get_stream_session_meta(cache_key)
                )
                if not metadata:
                    return None
                selected_submission = submission_id or metadata.get('submission_id')
                authorized_destination = (
                    _authorize_personal_conversation_access(user_id, conversation_id)
                    if selected_submission else {}
                )
                attempt_store = ChatAttemptStore(
                    cosmos_conversation_handoffs_container, cosmos_messages_container,
                    actor_id=user_id, conversation_id=conversation_id, submission_id=selected_submission,
                    destination_id=authorized_destination.get('collaboration_conversation_id') or conversation_id,
                    authorize=lambda: _authorize_personal_conversation_access(user_id, conversation_id),
                ) if selected_submission else None
                session = ActiveConversationStreamSession(
                    user_id=user_id,
                    conversation_id=conversation_id,
                    heartbeat_interval_seconds=int(
                        metadata.get('heartbeat_interval_seconds') or self.heartbeat_interval_seconds
                    ),
                    session_ttl_seconds=self.completed_session_ttl_seconds,
                    submission_id=selected_submission,
                    attempt_store=attempt_store,
                )
                self._sessions[key] = session
            if active_only and not session.is_active():
                return None
            return session


CHAT_STREAM_REGISTRY = ActiveConversationStreamRegistry()
