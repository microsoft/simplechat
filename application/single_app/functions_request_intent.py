# functions_request_intent.py
"""What a chat turn asks the server to make on its own, read once as a typed record.

From 1.0.413 (request-intent-v2) one strict-schema model call reads each chat-route text turn and
returns the files the request asks for, in order and by format, and the background run, if any,
it asks for. The answer becomes the turn's record:

* it is bound for the turn (a context variable and a per-process registry keyed by the exact
  message), saved on the user message as ``metadata.request_intent``, and kept with an agent's
  form question so the form's continuation reads the same record;
* every chat-route consumer reads it: the files the turn owes (``owed_files``), the files the
  server writes after the reply, the file guidance the reply model gets, the agent's
  GeneratedFile tool, the saved file outcome, and whether a whole-dataset background run may
  start;
* a read that fails, after one repeat, leaves the record ``unavailable``: no file is owed and
  no run starts.

Nothing in this module reads the request's wording. Before 1.0.413 keyword patterns nominated
the files and runs, and a model check could only veto them, so a file the patterns missed was
never owed and two different "first formats" could be told and written in one turn.

Pattern detectors in ``functions_generated_file_exports`` and ``functions_tabular_orchestration``
remain for callers that have no chat turn (the workflow runner, document analysis): when a
record is bound for the exact message they answer from it instead.
"""

import hashlib
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar


def log_event(*args, **kwargs):
    """Log through functions_appinsights, imported on first use.

    Import exception: functions_generated_file_exports imports this module and must
    import without Azure packages or a network bootstrap, while functions_appinsights
    imports azure.monitor at module load.
    """
    try:
        from functions_appinsights import log_event as _log_event_impl
    except ImportError:
        return None
    return _log_event_impl(*args, **kwargs)


REQUEST_INTENT_CONTRACT_VERSION = "request-intent-v2"

ACTION_FILE_EXPORT = "file_export"
ACTION_BACKGROUND_RUN = "background_run"
REQUEST_INTENT_ACTIONS = (ACTION_FILE_EXPORT, ACTION_BACKGROUND_RUN)

# What a background run delivers.
BACKGROUND_RUN_KIND_FULL_EXPORT = "full_export"
BACKGROUND_RUN_KIND_FULL_ANALYSIS = "full_analysis"
BACKGROUND_RUN_KIND_PER_ROW_OUTPUT = "per_row_output"
BACKGROUND_RUN_KINDS = (
    BACKGROUND_RUN_KIND_FULL_EXPORT,
    BACKGROUND_RUN_KIND_FULL_ANALYSIS,
    BACKGROUND_RUN_KIND_PER_ROW_OUTPUT,
)

# The formats a request may name, and those a chat reply's file step writes. A Markdown file
# is recorded when asked for, but the chat route does not write one.
REQUEST_INTENT_FILE_FORMATS = ("csv", "json", "xml", "md", "docx", "pdf")
OWED_FILE_FORMATS = ("csv", "json", "xml", "docx", "pdf")

PERMISSION_ALLOWED = "allowed"
PERMISSION_WITHHELD = "withheld"

SOURCE_MODEL = "model"
SOURCE_USER_OVERRIDE = "user_override"
SOURCE_UNAVAILABLE = "unavailable"

STATUS_ANSWERED = "answered"
STATUS_UNAVAILABLE = "unavailable"

REQUEST_INTENT_READ_TOKENS = 400
REQUEST_INTENT_READ_TIMEOUT_SECONDS = 12.0
REQUEST_INTENT_READ_ATTEMPTS = 2
REQUEST_INTENT_PRIOR_ASSISTANT_MAX_CHARS = 1200
REQUEST_INTENT_USER_MESSAGE_MAX_CHARS = 12000
_TURN_DECISION_TTL_SECONDS = 30 * 60
_TURN_DECISION_MAX_ENTRIES = 2000

REQUEST_INTENT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["file_request", "background_run"],
    "properties": {
        "file_request": {
            "type": "object",
            "additionalProperties": False,
            "required": ["files", "continues_previous_file_request", "forbids_files"],
            "properties": {
                "files": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["format", "format_named"],
                        "properties": {
                            "format": {"type": "string", "enum": list(REQUEST_INTENT_FILE_FORMATS)},
                            "format_named": {"type": "boolean"},
                        },
                    },
                },
                "continues_previous_file_request": {"type": "boolean"},
                "forbids_files": {"type": "boolean"},
            },
        },
        "background_run": {
            "type": "object",
            "additionalProperties": False,
            "required": [*BACKGROUND_RUN_KINDS, "forbidden"],
            "properties": {
                **{kind: {"type": "boolean"} for kind in BACKGROUND_RUN_KINDS},
                "forbidden": {"type": "boolean"},
            },
        },
    },
}

REQUEST_INTENT_READ_INSTRUCTIONS = (
    "You read the latest message of a chat and report what the user asks the application to "
    "make, beyond the written reply.\n\n"
    "file_request.files lists the downloadable files the user asks to receive with this reply, "
    "in the order they asked, one entry per file. Formats: csv (also a spreadsheet or "
    "Excel-ready file), json, xml, md (Markdown file), docx (a Word document), pdf. Set "
    "format_named to true when the user named the format, and to false when they asked for a "
    "file without naming one; then choose the format that best fits what they asked for "
    "(csv for rows of a table). Leave files empty when the user only mentions a file they "
    "already have, describes a file for a later step or for someone else, asks for the answer "
    "in the chat, or forbids files. Set forbids_files to true when the user says not to make a "
    "file.\n"
    "Set continues_previous_file_request to true when the latest message answers the "
    "assistant's previous question about a file that was owed and not made (the previous file "
    "outcome says so); then list that file too.\n\n"
    "background_run says whether the user wants the complete result over every row of a "
    "dataset, which may continue after this reply: full_export for a file holding every row "
    "of a result or dataset (a request to export, convert or put rows into a file counts), "
    "full_analysis for an analysis or synthesis covering every row, per_row_output for one "
    "result per row. Set forbidden to true, and the others to false, when the user rules out "
    "background or later processing, or asks for the answer in the chat only.\n\n"
    "Judge the latest user message; use the previous assistant message and file outcome only to "
    "resolve references such as \"yes, do that\"."
)

_current_decision = ContextVar("request_intent_decision", default=None)
_turn_decisions = {}
_turn_decisions_lock = threading.Lock()
_executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="request-intent")


class RequestIntentWithheldError(Exception):
    """Raised when an action entry point is reached for an action the turn withheld."""

    def __init__(self, action):
        super().__init__(f"The request did not authorize the {action} action.")
        self.action = action


def _normalize_message(user_message):
    return re.sub(r"\s+", " ", str(user_message or "").strip().casefold())


def request_intent_message_key(user_message):
    """Return the stable key that ties a decision to one exact user message."""
    normalized = _normalize_message(user_message)
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def build_request_intent_read_messages(user_message, prior_assistant_text=None, prior_file_outcome=None):
    """The read's prompt: the latest message, and the previous reply and its file outcome."""
    parts = []
    prior_text = str(prior_assistant_text or "").strip()
    if prior_text:
        parts.append(
            "Previous assistant message (context only):\n"
            f"{prior_text[:REQUEST_INTENT_PRIOR_ASSISTANT_MAX_CHARS]}"
        )
    if isinstance(prior_file_outcome, dict) and prior_file_outcome.get("owed_file_format"):
        parts.append(
            "Previous file outcome (context only):\n"
            + json.dumps({
                "owed_file_format": prior_file_outcome.get("owed_file_format"),
                "file_created": bool(prior_file_outcome.get("file_created")),
            })
        )
    parts.append(
        "Latest user message:\n"
        f"{str(user_message or '')[:REQUEST_INTENT_USER_MESSAGE_MAX_CHARS]}"
    )
    return [
        {"role": "system", "content": REQUEST_INTENT_READ_INSTRUCTIONS},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def normalize_request_intent_read(reply):
    """The read's structured answer, checked against the schema; None when it does not match."""
    if not isinstance(reply, dict):
        return None
    file_request = reply.get("file_request")
    background_run = reply.get("background_run")
    if not isinstance(file_request, dict) or not isinstance(background_run, dict):
        return None
    files = file_request.get("files")
    if not isinstance(files, list):
        return None
    normalized_files = []
    for entry in files:
        if not isinstance(entry, dict):
            return None
        output_format = entry.get("format")
        if output_format not in REQUEST_INTENT_FILE_FORMATS or type(entry.get("format_named")) is not bool:
            return None
        normalized_files.append({"format": output_format, "format_named": entry["format_named"]})
    flags = {
        "continues_previous_file_request": file_request.get("continues_previous_file_request"),
        "forbids_files": file_request.get("forbids_files"),
        **{kind: background_run.get(kind) for kind in BACKGROUND_RUN_KINDS},
        "forbidden": background_run.get("forbidden"),
    }
    if any(type(value) is not bool for value in flags.values()):
        return None
    return {
        "file_request": {
            "files": normalized_files,
            "continues_previous_file_request": flags["continues_previous_file_request"],
            "forbids_files": flags["forbids_files"],
        },
        "background_run": {
            **{kind: flags[kind] for kind in BACKGROUND_RUN_KINDS},
            "forbidden": flags["forbidden"],
        },
    }


def read_request_intent(create_completion, model, user_message, prior_assistant_text=None, prior_file_outcome=None):
    """Ask what the request asks the server to make; the checked answer, or None.

    One strict-schema call, repeated once when it fails or its answer does not match the
    schema. None means the read is unavailable for the turn, which is logged.
    """
    message = str(user_message or "").strip()
    if not callable(create_completion) or not model or not message:
        return None
    started = time.monotonic()
    prior_text = prior_assistant_text() if callable(prior_assistant_text) else prior_assistant_text
    prior_outcome = prior_file_outcome() if callable(prior_file_outcome) else prior_file_outcome
    messages = build_request_intent_read_messages(message, prior_text, prior_outcome)
    error_type = None
    for attempt in range(1, REQUEST_INTENT_READ_ATTEMPTS + 1):
        try:
            response = create_completion(
                model=model,
                messages=messages,
                response_format={"type": "json_schema", "json_schema": {
                    "name": "request_intent", "strict": True, "schema": REQUEST_INTENT_SCHEMA,
                }},
                max_completion_tokens=REQUEST_INTENT_READ_TOKENS,
            )
            read = normalize_request_intent_read(json.loads(response.choices[0].message.content or ""))
        except Exception as error:
            read, error_type = None, type(error).__name__
        if read is not None:
            log_event(
                "[REQUEST_INTENT] Read what the request asks the server to make.",
                extra={
                    "file_count": len(read["file_request"]["files"]),
                    "file_formats": [entry["format"] for entry in read["file_request"]["files"]],
                    "formats_named": [entry["format_named"] for entry in read["file_request"]["files"]],
                    "continues_previous_file_request": read["file_request"]["continues_previous_file_request"],
                    "forbids_files": read["file_request"]["forbids_files"],
                    "background_kinds": [kind for kind in BACKGROUND_RUN_KINDS if read["background_run"][kind]],
                    "background_forbidden": read["background_run"]["forbidden"],
                    "attempts": attempt,
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                },
                level=logging.INFO,
            )
            return read
        error_type = error_type or "schema_mismatch"
    log_event(
        "[REQUEST_INTENT] The request could not be read; no file is owed and no run starts.",
        extra={
            "error_type": error_type,
            "attempts": REQUEST_INTENT_READ_ATTEMPTS,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        },
        level=logging.WARNING,
    )
    return None


def build_request_intent_record(user_message, read, suppressed_actions=()):
    """The turn's record from the read and the person's own override for the turn.

    ``read`` is ``normalize_request_intent_read``'s answer, or None when the read is
    unavailable. ``suppressed_actions`` come from the page's ``suppress_side_effects``.
    """
    suppressed = {action for action in suppressed_actions or () if action in REQUEST_INTENT_ACTIONS}
    status = STATUS_ANSWERED if isinstance(read, dict) else STATUS_UNAVAILABLE
    file_request = (read or {}).get("file_request") or {}
    background_run = (read or {}).get("background_run") or {}

    files = []
    for entry in file_request.get("files") or []:
        if entry["format"] not in [existing["format"] for existing in files]:
            files.append({"format": entry["format"], "format_named": entry["format_named"]})
    forbids_files = bool(file_request.get("forbids_files"))
    background_forbidden = bool(background_run.get("forbidden"))
    background_kinds = [kind for kind in BACKGROUND_RUN_KINDS if background_run.get(kind)]

    def decide(action, wanted, forbidden):
        if action in suppressed:
            return PERMISSION_WITHHELD, SOURCE_USER_OVERRIDE
        if status != STATUS_ANSWERED:
            return PERMISSION_WITHHELD, SOURCE_UNAVAILABLE
        return (PERMISSION_ALLOWED if wanted and not forbidden else PERMISSION_WITHHELD), SOURCE_MODEL

    file_permission, file_source = decide(ACTION_FILE_EXPORT, bool(files), forbids_files)
    background_permission, background_source = decide(
        ACTION_BACKGROUND_RUN, bool(background_kinds), background_forbidden,
    )
    return {
        "contract_version": REQUEST_INTENT_CONTRACT_VERSION,
        "message_key": request_intent_message_key(user_message),
        "status": status,
        "files": files if file_permission == PERMISSION_ALLOWED else [],
        "requested_files": files,
        "continues_previous_file_request": bool(file_request.get("continues_previous_file_request")),
        "forbids_files": forbids_files,
        "background_kinds": background_kinds if background_permission == PERMISSION_ALLOWED else [],
        "background_forbidden": background_forbidden,
        "permissions": {ACTION_FILE_EXPORT: file_permission, ACTION_BACKGROUND_RUN: background_permission},
        "sources": {ACTION_FILE_EXPORT: file_source, ACTION_BACKGROUND_RUN: background_source},
    }


def owed_files(decision):
    """The files the turn owes, in the order asked: formats the chat file step writes."""
    if not isinstance(decision, dict):
        return []
    return [
        entry["format"]
        for entry in decision.get("files") or []
        if isinstance(entry, dict) and entry.get("format") in OWED_FILE_FORMATS
    ]


def requested_file_formats(decision):
    """Every format the turn's record allows, Markdown included, in the order asked."""
    if not isinstance(decision, dict):
        return []
    return [entry["format"] for entry in decision.get("files") or [] if isinstance(entry, dict)]


def background_run_requested(decision, kind):
    """Whether the record allows a background run delivering ``kind``."""
    return isinstance(decision, dict) and kind in (decision.get("background_kinds") or [])


class RequestIntentRead:
    """The turn's read, started in the background; ``decision()`` collects it once.

    The first consumer that needs the record waits for the read; until then it runs alongside
    the turn's search. A read that is not ready within the timeout makes the record
    ``unavailable``.
    """

    def __init__(self, user_message, future=None, suppressed_actions=(),
                 timeout_seconds=REQUEST_INTENT_READ_TIMEOUT_SECONDS, read=None):
        self.message_key = request_intent_message_key(user_message)
        self._user_message = user_message
        self._future = future
        self._read = read
        self._suppressed_actions = tuple(suppressed_actions or ())
        self._timeout_seconds = timeout_seconds
        self._lock = threading.Lock()
        self._decision = None

    def decision(self):
        with self._lock:
            if self._decision is None:
                read = self._read
                if self._future is not None:
                    try:
                        read = self._future.result(timeout=self._timeout_seconds)
                    except Exception as error:
                        log_event(
                            "[REQUEST_INTENT] The request read was not ready in time.",
                            extra={"error_type": type(error).__name__},
                            level=logging.WARNING,
                        )
                        read = None
                self._decision = build_request_intent_record(
                    self._user_message, read, self._suppressed_actions,
                )
            return self._decision


def start_request_intent_read(create_completion, model, user_message, *, prior_assistant_text=None,
                              prior_file_outcome=None, suppressed_actions=()):
    """Start the turn's read now; the record is built when first needed."""
    if not callable(create_completion) or not model or not str(user_message or "").strip():
        return RequestIntentRead(user_message, suppressed_actions=suppressed_actions)
    future = _executor.submit(
        read_request_intent, create_completion, model, user_message,
        prior_assistant_text, prior_file_outcome,
    )
    return RequestIntentRead(user_message, future, suppressed_actions=suppressed_actions)


def _resolve(stored):
    return stored.decision() if isinstance(stored, RequestIntentRead) else stored


def _stored_message_key(stored):
    if isinstance(stored, RequestIntentRead):
        return stored.message_key
    return stored.get("message_key") if isinstance(stored, dict) else None


def _prune_turn_decisions(now):
    expired = [key for key, (stored_at, _) in _turn_decisions.items() if now - stored_at > _TURN_DECISION_TTL_SECONDS]
    for key in expired:
        _turn_decisions.pop(key, None)
    overflow = len(_turn_decisions) - _TURN_DECISION_MAX_ENTRIES
    if overflow > 0:
        for key, _ in sorted(_turn_decisions.items(), key=lambda item: item[1][0])[:overflow]:
            _turn_decisions.pop(key, None)


def bind_request_intent(decision, conversation_id=None):
    """Attach a record, or a read still running, to the execution context and its turn.

    The context variable serves code running in the same context. The turn registry serves
    the action entry points, which can run on another thread of the same request.
    """
    bindable = decision if isinstance(decision, (dict, RequestIntentRead)) else None
    _current_decision.set(bindable)
    normalized_conversation_id = str(conversation_id or "").strip()
    if bindable is None or not normalized_conversation_id:
        return decision
    now = time.monotonic()
    with _turn_decisions_lock:
        _prune_turn_decisions(now)
        _turn_decisions[(normalized_conversation_id, _stored_message_key(bindable))] = (now, bindable)
    return decision


def clear_request_intent(conversation_id=None, user_message=None):
    """Drop the record for the current context and, when identified, for its turn."""
    _current_decision.set(None)
    normalized_conversation_id = str(conversation_id or "").strip()
    message_key = request_intent_message_key(user_message)
    if normalized_conversation_id and message_key:
        with _turn_decisions_lock:
            _turn_decisions.pop((normalized_conversation_id, message_key), None)


def current_request_intent(user_message, conversation_id=None):
    """Return the record that applies to this exact message, if the turn has one."""
    message_key = request_intent_message_key(user_message)
    if not message_key:
        return None
    stored = _current_decision.get()
    if stored is not None and _stored_message_key(stored) == message_key:
        return _resolve(stored)
    normalized_conversation_id = str(conversation_id or "").strip()
    if not normalized_conversation_id:
        return None
    now = time.monotonic()
    with _turn_decisions_lock:
        entry = _turn_decisions.get((normalized_conversation_id, message_key))
        if not entry:
            return None
        stored_at, stored = entry
        if now - stored_at > _TURN_DECISION_TTL_SECONDS:
            _turn_decisions.pop((normalized_conversation_id, message_key), None)
            return None
    return _resolve(stored)


def action_withheld(user_message, action, conversation_id=None):
    """Return True when the turn's record for this message does not allow the action."""
    decision = current_request_intent(user_message, conversation_id=conversation_id)
    if not decision:
        return False
    return (decision.get("permissions") or {}).get(action) == PERMISSION_WITHHELD


def enforce_action_permitted(user_message, action, conversation_id=None):
    """Stop an action at its entry point when the turn's record does not allow it."""
    if action_withheld(user_message, action, conversation_id=conversation_id):
        log_event(
            "[REQUEST_INTENT] Blocked an action the request did not ask for",
            {"action": action, "conversation_id": str(conversation_id or "").strip()},
            level=logging.WARNING,
        )
        raise RequestIntentWithheldError(action)


def recorded_request_formats(user_message, conversation_id=None):
    """The formats the turn's record allows for this exact message, or None with no record.

    The keyword detectors call this first: a chat turn's record replaces them.
    """
    decision = current_request_intent(user_message, conversation_id=conversation_id)
    if not isinstance(decision, dict):
        return None
    return requested_file_formats(decision)


def recorded_background_run(user_message, kind, conversation_id=None):
    """Whether the turn's record asks for a background run of ``kind``; None with no record."""
    decision = current_request_intent(user_message, conversation_id=conversation_id)
    if not isinstance(decision, dict):
        return None
    return background_run_requested(decision, kind)


def build_request_intent_system_message(decision):
    """Tell the answering model what this turn will not make, when the user ruled it out.

    Said when the user forbade files or background processing, turned them off for the turn,
    or the read was unavailable. A turn that simply asked for neither gets no message.
    """
    if not isinstance(decision, dict):
        return None
    sources = decision.get("sources") or {}
    unavailable = decision.get("status") != STATUS_ANSWERED
    file_ruled_out = (
        unavailable or decision.get("forbids_files")
        or sources.get(ACTION_FILE_EXPORT) == SOURCE_USER_OVERRIDE
    )
    background_ruled_out = (
        unavailable or decision.get("background_forbidden")
        or sources.get(ACTION_BACKGROUND_RUN) == SOURCE_USER_OVERRIDE
    )
    if not file_ruled_out and not background_ruled_out:
        return None

    statements = []
    if file_ruled_out:
        statements.append("No file will be created or attached for this turn.")
    if background_ruled_out:
        statements.append("No background or follow-up processing will run for this turn.")
    statements.append(
        "Answer directly in this reply. Do not say that a file, export or later result is "
        "coming, and do not ask for permission to start the work: do it now."
    )
    if background_ruled_out:
        statements.append(
            "If you cannot cover the whole dataset in this reply, say exactly which part you "
            "covered. Never present partial coverage as complete."
        )
    return {"role": "system", "content": " ".join(statements)}


def summarize_request_intent(decision):
    """The record as it is saved on the user message and kept with an agent's question."""
    if not isinstance(decision, dict):
        return None
    return {
        "contract_version": decision.get("contract_version"),
        "status": decision.get("status"),
        "files": [dict(entry) for entry in decision.get("files") or []],
        "requested_files": [dict(entry) for entry in decision.get("requested_files") or []],
        "continues_previous_file_request": bool(decision.get("continues_previous_file_request")),
        "forbids_files": bool(decision.get("forbids_files")),
        "background_kinds": list(decision.get("background_kinds") or []),
        "background_forbidden": bool(decision.get("background_forbidden")),
        "permissions": dict(decision.get("permissions") or {}),
        "sources": dict(decision.get("sources") or {}),
    }


def restore_request_intent(user_message, saved_record):
    """A saved record, bound again to its message (a form's continuation reads it this way)."""
    if not isinstance(saved_record, dict) or saved_record.get("contract_version") != REQUEST_INTENT_CONTRACT_VERSION:
        return None
    return {**saved_record, "message_key": request_intent_message_key(user_message)}
